from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from jobhunter.snapshot import compact_snapshot

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
FIXTURE_SNAPSHOT = (FIXTURES / "snapshot_form.txt").read_text(encoding="utf-8")


def message_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text", "")))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return str(content)


class FakeHands:
    """In-memory stand-in for BrowserHands using the snapshot fixture."""

    def __init__(self, raw_snapshot: str | None = None, *, fail_batch: bool = False):
        self.raw_snapshot = raw_snapshot if raw_snapshot is not None else FIXTURE_SNAPSHOT
        self.compact_snapshot = compact_snapshot(self.raw_snapshot)
        self.last_plan = None
        self.last_report = None
        self.filled: list[dict[str, Any]] = []
        self.selected: list[tuple[str, list[str]]] = []
        self.uploaded: list[tuple[str, Path]] = []
        self.clicked: list[str] = []
        self.typed: list[tuple[str, str]] = []
        self.hovered: list[str] = []
        self.inspected: list[str | None] = []
        self.snapshots = 0
        self.fail_batch = fail_batch

    async def snapshot(self) -> str:
        self.snapshots += 1
        self.compact_snapshot = compact_snapshot(self.raw_snapshot)
        return self.compact_snapshot

    async def fill_form(self, fields: list[dict[str, Any]]) -> str:
        if self.fail_batch and len(fields) > 1:
            return "### Error\nError: simulated batch failure"
        self.filled.extend(fields)
        lines = self.raw_snapshot.splitlines()
        for field in fields:
            ref = field["target"]
            value = field["value"]
            for idx, line in enumerate(lines):
                if f"[ref={ref}]" not in line:
                    continue
                if field["type"] == "textbox":
                    base = re.sub(r":.*$", "", line).rstrip()
                    lines[idx] = f"{base}: {value}"
                elif field["type"] in ("checkbox", "radio"):
                    updated = line.replace(" [checked]", "")
                    if value == "true":
                        updated = updated.replace(f" [ref={ref}]", f" [checked] [ref={ref}]")
                    lines[idx] = updated
                break
        self.raw_snapshot = "\n".join(lines)
        return "### Ran Playwright code"

    async def select_option(self, target: str, values: list[str]) -> str:
        self.selected.append((target, list(values)))
        value = values[0]
        lines = self.raw_snapshot.splitlines()
        idx = next(
            i for i, line in enumerate(lines) if f"[ref={target}]" in line and "combobox" in line
        )
        indent = len(lines[idx]) - len(lines[idx].lstrip())
        for j in range(idx + 1, len(lines)):
            line = lines[j]
            if line.strip() and len(line) - len(line.lstrip()) <= indent:
                break
            if "- option" in line:
                updated = line.replace(" [selected]", "")
                if f'"{value}"' in updated:
                    updated += " [selected]"
                lines[j] = updated
        self.raw_snapshot = "\n".join(lines)
        return "### Ran Playwright code"

    async def upload_file(self, target: str, path: str | Path) -> str:
        self.uploaded.append((target, Path(path)))
        return "### Ran Playwright code"

    async def click_element(self, target: str) -> str:
        self.clicked.append(target)
        return "### Ran Playwright code"

    async def type_text(self, target: str, text: str) -> str:
        self.typed.append((target, text))
        lines = self.raw_snapshot.splitlines()
        for idx, line in enumerate(lines):
            if f"[ref={target}]" in line:
                base = re.sub(r":.*$", "", line).rstrip()
                lines[idx] = f"{base}: {text}"
                break
        self.raw_snapshot = "\n".join(lines)
        return "### Ran Playwright code"

    async def hover_element(self, target: str) -> str:
        self.hovered.append(target)
        return "### Ran Playwright code"

    async def inspect_page(self, ref: str | None = None) -> str:
        self.inspected.append(ref)
        return '{"title": "Fake page", "controls": [], "hidden_inputs": []}'


def default_plan() -> dict[str, Any]:
    return {
        "fill": [
            {"ref": "e20", "kind": "text", "value": "Ada", "confidence": 0.99, "source": "profile.identity.first_name"},
            {"ref": "e22", "kind": "text", "value": "ada@example.com", "confidence": 0.95, "source": "profile.identity.email"},
            {"ref": "e26", "kind": "select", "value": "India", "option_label": "India", "confidence": 0.9, "source": "profile.identity.address.country"},
            {"ref": "e29", "kind": "radio", "value": True, "confidence": 0.9, "source": "profile.defaults.work_authorization"},
            {"ref": "e32", "kind": "checkbox", "value": True, "confidence": 0.9, "source": "profile.defaults.willing_to_relocate"},
            {"ref": "e33", "kind": "text", "value": "1990-01-01", "confidence": 0.9, "source": "profile.sensitive.dob"},
            {"ref": "e37", "kind": "text", "value": "IIT Bombay", "confidence": 0.9, "source": "profile.education[0].school"},
            {"ref": "e38", "kind": "select", "value": "Bachelor's", "option_label": "Bachelor's", "confidence": 0.9, "source": "profile.education[0].degree"},
            {"ref": "e39", "kind": "text", "value": "08/2021", "confidence": 0.85, "source": "profile.education[0].start"},
            {"ref": "e44", "kind": "text", "value": "1000000", "confidence": 0.9, "source": "profile.current_ctc"},
        ],
        "questions": [
            {"ref": "e35", "label": "Terms", "question": "Do you agree to terms?", "why": "unknown"}
        ],
        "skipped": [
            {"ref": None, "label": "Resume", "reason": "Manual file upload required (click opens file chooser)"}
        ],
    }


class FlowModel(BaseChatModel):
    """Scripted chat model that drives the Deep Agents main agent + mapper flow."""

    plan: dict = {}
    counter: int = 0
    bound_tools: list = []
    last_tool_names: list = []
    calls: list = []
    main_tool_names: list = []
    mapper_tool_names: list = []
    explorer_tool_names: list = []
    interpreter_tool_names: list = []

    @property
    def _llm_type(self) -> str:
        return "fake-flow"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "FlowModel":
        names = [getattr(tool, "name", str(tool)) for tool in tools]
        self.last_tool_names = names
        self.bound_tools = [*self.bound_tools, names]
        return self

    def _next_id(self) -> str:
        self.counter += 1
        return f"call_{self.counter}"

    def _result(self, message: AIMessage) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # type: ignore[override]
        from langchain_core.messages import HumanMessage

        system = "\n".join(message_text(m) for m in messages if isinstance(m, SystemMessage))
        stripped = system.lstrip()
        tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
        if stripped.startswith("You are the page-explorer subagent"):
            self.explorer_tool_names = list(self.last_tool_names)
            schema_tool = next(
                (n for n in self.last_tool_names if "ExplorationReport" in n),
                self.last_tool_names[-1],
            )
            report = {
                "page_summary": "Fake explored page",
                "fields": [
                    {"ref": "e33", "label": "Date of Birth", "role": "textbox", "notes": ["sensitive"]},
                    {"ref": "e47", "label": "Resume", "role": "file", "notes": ["upload control"]},
                ],
                "custom_controls": [],
                "upload_controls": [{"ref": "e47", "label": "Resume", "context": "Documents", "visible": True}],
                "hazards": ["Submit application", "terms checkbox"],
                "notes": ["Exploration complete"],
            }
            return self._result(
                AIMessage(
                    content="",
                    tool_calls=[{"name": schema_tool, "args": report, "id": self._next_id()}],
                )
            )
        if stripped.startswith("You are the answer-interpreter subagent"):
            self.interpreter_tool_names = list(self.last_tool_names)
            human = next((m for m in reversed(messages) if isinstance(m, HumanMessage)), None)
            payload = json.loads(message_text(human)) if human is not None else {"plan": self.plan, "replies": []}
            plan = dict(payload.get("plan") or self.plan)
            questions = list(plan.get("questions", []))
            fills = list(plan.get("fill", []))
            for reply in payload.get("replies", []):
                ref = reply.get("ref")
                if not ref:
                    continue
                match = next((q for q in questions if q.get("ref") == ref), None)
                if match is not None:
                    questions.remove(match)
                    label = match.get("label", "")
                    fills = [m for m in fills if m.get("ref") != ref]
                    fills.append(
                        {
                            "ref": ref,
                            "kind": "text",
                            "value": str(reply.get("answer", "")),
                            "confidence": 1.0,
                            "source": "user_reply",
                            "reason": f"User reply for {label}",
                        }
                    )
            plan = {
                "fill": fills,
                "actions": list(plan.get("actions", [])),
                "questions": questions,
                "skipped": list(plan.get("skipped", [])),
            }
            schema_tool = next(
                (n for n in self.last_tool_names if "FillPlan" in n), self.last_tool_names[-1]
            )
            return self._result(
                AIMessage(
                    content="",
                    tool_calls=[{"name": schema_tool, "args": plan, "id": self._next_id()}],
                )
            )
        is_mapper = stripped.startswith("You are the field-mapper subagent")
        if is_mapper:
            self.mapper_tool_names = list(self.last_tool_names)
            if not tool_messages:
                return self._result(
                    AIMessage(
                        content="",
                        tool_calls=[{"name": "browser_snapshot", "args": {}, "id": self._next_id()}],
                    )
                )
            last_name = tool_messages[-1].name
            if last_name == "browser_snapshot":
                return self._result(
                    AIMessage(
                        content="",
                        tool_calls=[{"name": "load_profile_slice", "args": {}, "id": self._next_id()}],
                    )
                )
            if last_name == "load_profile_slice":
                schema_tool = next(
                    (n for n in self.last_tool_names if "FillPlan" in n),
                    self.last_tool_names[-1],
                )
                return self._result(
                    AIMessage(
                        content="",
                        tool_calls=[
                            {"name": schema_tool, "args": self.plan, "id": self._next_id()}
                        ],
                    )
                )
            return self._result(AIMessage(content="mapper stopped"))
        # Main agent
        self.main_tool_names = list(self.last_tool_names)
        if not tool_messages:
            return self._result(
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {
                                "description": "Explore the current page",
                                "subagent_type": "page-explorer",
                            },
                            "id": self._next_id(),
                        }
                    ],
                )
            )
        last = tool_messages[-1]
        if last.name == "task" and len(tool_messages) == 1:
            report = message_text(last)
            return self._result(
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {
                                "description": "Map the current page.\nExplorationReport:\n" + report,
                                "subagent_type": "field-mapper",
                            },
                            "id": self._next_id(),
                        }
                    ],
                )
            )
        if last.name == "task" and len(tool_messages) >= 2:
            plan = json.loads(message_text(last))
            return self._result(
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "present_fill_plan", "args": {"plan": plan}, "id": self._next_id()}
                    ],
                )
            )
        return self._result(AIMessage(content="Processed."))


class FinalTextModel(BaseChatModel):
    """A model that immediately replies with text and never calls a tool."""

    bound_tools: list = []

    @property
    def _llm_type(self) -> str:
        return "fake-final"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "FinalTextModel":
        self.bound_tools = [[getattr(tool, "name", str(tool)) for tool in tools]]
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # type: ignore[override]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="I cannot help with that."))])


class MapperReadFileModel(BaseChatModel):
    """Main delegates to mapper; mapper tries to read a file before mapping."""

    counter: int = 0
    read_path: str = "/data/sensitive.yaml"
    read_result: str = ""
    last_tool_names: list = []

    @property
    def _llm_type(self) -> str:
        return "fake-read"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "MapperReadFileModel":
        self.last_tool_names = [getattr(tool, "name", str(tool)) for tool in tools]
        return self

    def _next_id(self) -> str:
        self.counter += 1
        return f"call_{self.counter}"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # type: ignore[override]
        system = "\n".join(message_text(m) for m in messages if isinstance(m, SystemMessage))
        tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
        is_mapper = system.lstrip().startswith("You are the field-mapper subagent")
        if is_mapper:
            if not tool_messages:
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(
                                content="",
                                tool_calls=[
                                    {
                                        "name": "read_file",
                                        "args": {"file_path": self.read_path},
                                        "id": self._next_id(),
                                    }
                                ],
                            )
                        )
                    ]
                )
            self.read_result = message_text(tool_messages[-1])
            schema_tool = next(
                (n for n in self.last_tool_names if "FillPlan" in n), None
            )
            if schema_tool:
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(
                                content="",
                                tool_calls=[
                                    {
                                        "name": schema_tool,
                                        "args": {"fill": [], "questions": [], "skipped": []},
                                        "id": self._next_id(),
                                    }
                                ],
                            )
                        )
                    ]
                )
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="mapper done"))])
        if not tool_messages:
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "task",
                                    "args": {
                                        "description": "Map the current page",
                                        "subagent_type": "field-mapper",
                                    },
                                    "id": self._next_id(),
                                }
                            ],
                        )
                    )
                ]
            )
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Done."))])


class LazyHands(FakeHands):
    """FakeHands whose snapshot is only populated on the first snapshot() call."""

    def __init__(self) -> None:
        super().__init__()
        self._fixture = self.raw_snapshot
        self.raw_snapshot = ""
        self.compact_snapshot = ""

    async def snapshot(self) -> str:
        if not self.raw_snapshot:
            self.raw_snapshot = self._fixture
        return await super().snapshot()
