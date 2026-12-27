from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import websockets
import yaml
from langchain_deepseek import ChatDeepSeek

from .agent import build_operator_agent, recursion_limit
from .mcp_client import open_playwright_tools
from .runtime import DRY_RUN_PREFIX, INITIAL_TASK
from .session import AgentSession

DRY_RUN_REJECT_MESSAGE = (
    "Dry run: page mutations are disabled. Inspect only with read-only tools, "
    "then summarize what you would fill/upload and any questions."
)


def prepare_run_workspace(
    *,
    run_dir: Path,
    profile: dict[str, Any],
    answers: dict[str, Any],
    resumes: list[dict[str, Any]],
    downloaded_files: dict[str, Path],
) -> tuple[Path, Path]:
    """Write a run-local profile/answers YAML and wire downloaded resume paths.

    Returns (profile_path, answers_path). Resume files live inside the runner
    workspace so Playwright MCP file upload access permits them.
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    data_dir = run_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    profile_copy = json.loads(json.dumps(profile or {}))
    docs = {"default_resume": "", "resumes": []}
    default_path = ""
    for item in resumes:
        file_path = downloaded_files.get(item["id"])
        if file_path is None:
            continue
        entry = {
            "name": item.get("name") or item.get("filename") or "resume",
            "path": str(file_path.resolve()),
            "tags": list(item.get("tags") or []),
        }
        docs["resumes"].append(entry)
        if item.get("is_default") and not default_path:
            default_path = str(file_path.resolve())
    if not default_path and docs["resumes"]:
        default_path = docs["resumes"][0]["path"]
    docs["default_resume"] = default_path
    profile_copy["documents"] = docs
    profile_path = data_dir / "profile.yaml"
    answers_path = data_dir / "answers.yaml"
    profile_path.write_text(yaml.safe_dump(profile_copy, sort_keys=False), encoding="utf-8")
    answers_path.write_text(yaml.safe_dump(answers or {"answers": [], "portal_notes": []}, sort_keys=False), encoding="utf-8")
    return profile_path, answers_path


@dataclass
class ActiveRun:
    run_id: str
    payload: dict[str, Any]
    decision_queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    task: asyncio.Task | None = None


class RunnerClient:
    """Local browser runner: connects outbound to the Azure backend over WebSocket."""

    def __init__(self, *, server: str, token: str, workspace: Path | None = None):
        self.server = server.rstrip("/")
        if self.server.startswith("https://"):
            self.ws_base = "wss://" + self.server[len("https://") :]
        elif self.server.startswith("http://"):
            self.ws_base = "ws://" + self.server[len("http://") :]
        else:
            self.ws_base = self.server
        self.token = token.strip()
        self.workspace = Path(workspace or Path.cwd()).resolve()
        self.ws: Any | None = None
        self.ws_lock = asyncio.Lock()
        self.connected_event = asyncio.Event()
        self.active: ActiveRun | None = None
        self.pending_runs: list[dict[str, Any]] = []
        self.pending_decisions: dict[str, list[dict[str, Any]]] = {}

    async def send(self, message: dict[str, Any]) -> bool:
        while True:
            await self.connected_event.wait()
            ws = self.ws
            if ws is None:
                await asyncio.sleep(0.5)
                continue
            try:
                async with self.ws_lock:
                    await ws.send(json.dumps(message, ensure_ascii=False, default=str))
                return True
            except Exception:  # noqa: BLE001
                self.ws = None
                self.connected_event.clear()
                await asyncio.sleep(1)

    async def send_event(self, run_id: str, event: dict[str, Any]) -> None:
        await self.send({"type": "run.event", "run_id": run_id, "event": event})

    async def run_forever(self) -> None:
        url = f"{self.ws_base}/ws/runner?token={quote(self.token)}"
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(url, max_size=32 * 1024 * 1024) as ws:
                    self.ws = ws
                    self.connected_event.set()
                    backoff = 1.0
                    active_ids = [self.active.run_id] if self.active else []
                    await ws.send(json.dumps({"type": "runner.hello", "active_runs": active_ids}))
                    print("Connected to backend runner socket. Open the job application tab in Chrome.", flush=True)
                    async for raw in ws:
                        try:
                            message = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(message, dict):
                            await self.handle_message(message)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                print(f"Runner connection lost: {exc}. Reconnecting in {backoff:.0f}s...", flush=True)
            finally:
                self.ws = None
                self.connected_event.clear()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10.0)

    def _start_run(self, run_payload: dict[str, Any]) -> None:
        run_id = str(run_payload.get("id") or "")
        if not run_id:
            return
        active = ActiveRun(run_id=run_id, payload=run_payload)
        self.active = active
        active.task = asyncio.create_task(self._execute_run(active))

    async def handle_message(self, message: dict[str, Any]) -> None:
        mtype = message.get("type")
        if mtype == "run.start":
            run_payload = message.get("run") or {}
            run_id = str(run_payload.get("id") or "")
            if not run_id:
                return
            if self.active is not None:
                self.pending_runs.append(run_payload)
                return
            self._start_run(run_payload)
            return
        if mtype == "decision":
            run_id = str(message.get("run_id") or "")
            decisions = message.get("decisions") or []
            if self.active is not None and self.active.run_id == run_id:
                await self.active.decision_queue.put(decisions)
            else:
                self.pending_decisions[run_id] = decisions
            return
        if mtype == "run.cancel":
            run_id = str(message.get("run_id") or "")
            if self.active is not None and self.active.run_id == run_id and self.active.task is not None:
                self.active.task.cancel()

    async def _download_resume(self, path: str, destination_dir: Path, filename: str) -> Path:
        destination_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(filename or "resume.pdf").name or "resume.pdf"
        target = destination_dir / f"{uuid.uuid4().hex[:8]}_{safe_name}"
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.get(
                self.server + path,
                headers={"X-JobHunter-Runner-Token": self.token},
            )
        if response.status_code != 200:
            raise RuntimeError(f"Could not download resume {filename}: HTTP {response.status_code}")
        target.write_bytes(response.content)
        return target

    async def _execute_run(self, active: ActiveRun) -> None:
        run = active.payload
        run_id = active.run_id
        workspace = self.workspace
        run_dir = workspace / ".jobhunter_runs" / run_id
        try:
            downloaded: dict[str, Path] = {}
            resumes = run.get("resumes") or []
            for meta in resumes:
                path = meta.get("download_path") or f"/api/resumes/{meta.get('id')}/download"
                downloaded[meta["id"]] = await self._download_resume(
                    path, run_dir / "data" / "resumes", meta.get("filename") or "resume.pdf"
                )
            profile_path, answers_path = prepare_run_workspace(
                run_dir=run_dir,
                profile=run.get("profile") or {},
                answers=run.get("answers") or {},
                resumes=resumes,
                downloaded_files=downloaded,
            )
            model_obj = ChatDeepSeek(
                model=run.get("model") or "deepseek-chat",
                api_key=run.get("llm_token") or "",
                base_url=self.server + "/v1/llm",
                temperature=0,
            )
            task_text = (run.get("prompt") or "").strip() or INITIAL_TASK
            if run.get("dry_run"):
                task_text = DRY_RUN_PREFIX + task_text
            from rich.console import Console
            from rich.panel import Panel

            Console().print(
                Panel(
                    "When the run starts, a Playwright Extension connect page opens in Chrome/Edge.\n"
                    "Approve the connection and select the tab (or tab group) with your job application form.\n"
                    "The controlled tab group is named 'JobHunter'.",
                    title="Attach to browser",
                )
            )
            async with open_playwright_tools() as mcp_tools:
                agent = build_operator_agent(
                    model=model_obj,
                    mcp_tools=mcp_tools,
                    workspace=workspace,
                    profile_path=profile_path,
                    answers_path=answers_path,
                )
                config = {
                    "configurable": {"thread_id": run_id},
                    "recursion_limit": int(run.get("max_steps") or recursion_limit()),
                }
                session = AgentSession(agent=agent, config=config, run_id=run_id)
                try:
                    events = await session.begin(task_text)
                except Exception as exc:  # noqa: BLE001
                    await self.send_event(
                        run_id,
                        {
                            "type": "run_finished",
                            "status": "failed",
                            "error": str(exc),
                            "final_text": f"Run failed: {exc}",
                        },
                    )
                    return
                while True:
                    approvals = [e for e in events if e.get("type") == "approval_request"]
                    for event in events:
                        if event.get("type") == "approval_request" and run.get("dry_run"):
                            # Handle dry-run approvals below; send only ask_user/read notifications.
                            continue
                        await self.send_event(run_id, event)
                    if approvals:
                        actions = approvals[0].get("actions") or []
                        if run.get("dry_run"):
                            decisions: list[dict[str, Any]] = []
                            ask_indices = []
                            ui_actions = []
                            for idx, action in enumerate(actions):
                                if action.get("name") == "ask_user":
                                    ask_indices.append(idx)
                                    ui_actions.append(action)
                                    decisions.append({"type": "respond", "message": ""})
                                else:
                                    decisions.append({"type": "reject", "message": DRY_RUN_REJECT_MESSAGE})
                            if ui_actions:
                                selection_id = f"{approvals[0].get('request_id') or run_id}-ask"
                                await self.send_event(
                                    run_id,
                                    {
                                        "type": "approval_request",
                                        "request_id": selection_id,
                                        "actions": ui_actions,
                                    },
                                )
                                answer_decisions = await active.decision_queue.get()
                                for pos, idx in enumerate(ask_indices):
                                    if pos < len(answer_decisions):
                                        decisions[idx] = answer_decisions[pos]
                        else:
                            decisions = await active.decision_queue.get()
                        events = await session.resume(decisions)
                        continue
                    # Final event(s) already sent (run_finished included).
                    break
        except asyncio.CancelledError:
            await self.send_event(
                run_id,
                {"type": "run_finished", "status": "cancelled", "final_text": "Run cancelled."},
            )
            raise
        except Exception as exc:  # noqa: BLE001
            await self.send_event(
                run_id,
                {
                    "type": "run_finished",
                    "status": "failed",
                    "error": str(exc),
                    "final_text": f"Run failed: {exc}",
                },
            )
        finally:
            self.active = None
            self.pending_decisions.pop(run_id, None)
            shutil.rmtree(run_dir, ignore_errors=True)
            if self.pending_runs:
                self._start_run(self.pending_runs.pop(0))
