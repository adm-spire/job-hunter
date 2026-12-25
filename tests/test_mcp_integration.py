from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from jobhunter import runtime
from jobhunter.ui import SilentUI
from tests.fakes import message_text

pytestmark = pytest.mark.skipif(
    os.getenv("JOBHUNTER_RUN_MCP_TESTS") != "1",
    reason="Set JOBHUNTER_RUN_MCP_TESTS=1 to run the live Playwright MCP integration test",
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _find_ref(compact: str, role: str, name: str) -> str:
    pattern = re.compile(
        rf'-\s+{re.escape(role)} "{re.escape(name)}"(?: [^\n]*?)?\[ref=([^\]]+)\]'
    )
    match = pattern.search(compact)
    if not match:
        raise AssertionError(f"Could not find {role} {name!r} in snapshot:\n{compact[:2000]}")
    return match.group(1)


class DynamicFlowModel(BaseChatModel):
    """Scripted model for the live MCP test: derives refs from the real snapshot."""

    counter: int = 0
    plan: dict = {}
    last_tool_names: list = []
    mapper_tool_names: list = []
    explorer_tool_names: list = []
    interpreter_tool_names: list = []

    @property
    def _llm_type(self) -> str:
        return "dynamic-flow"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "DynamicFlowModel":
        self.last_tool_names = [getattr(tool, "name", str(tool)) for tool in tools]
        return self

    def _next_id(self) -> str:
        self.counter += 1
        return f"call_{self.counter}"

    def _result(self, message: AIMessage) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _build_plan(self, compact: str) -> dict:
        ref = lambda role, name: _find_ref(compact, role, name)  # noqa: E731
        return {
            "fill": [
                {"ref": ref("textbox", "First Name *"), "kind": "text", "value": "Ada", "confidence": 0.99, "source": "profile.identity.first_name"},
                {"ref": ref("textbox", "Email"), "kind": "text", "value": "ada@example.com", "confidence": 0.95, "source": "profile.identity.email"},
                {"ref": ref("combobox", "Country"), "kind": "select", "value": "India", "option_label": "India", "confidence": 0.9, "source": "profile.identity.address.country"},
                {"ref": ref("radio", "Yes, authorized"), "kind": "radio", "value": True, "confidence": 0.9, "source": "profile.defaults.work_authorization"},
                {"ref": ref("checkbox", "Willing to relocate"), "kind": "checkbox", "value": True, "confidence": 0.9, "source": "profile.defaults.willing_to_relocate"},
                {"ref": ref("textbox", "Date of Birth"), "kind": "text", "value": "1990-01-01", "confidence": 0.9, "source": "profile.sensitive.dob"},
                {"ref": ref("textbox", "University"), "kind": "text", "value": "IIT Bombay", "confidence": 0.9, "source": "profile.education[0].school"},
                {"ref": ref("combobox", "Degree"), "kind": "select", "value": "Bachelor's", "option_label": "Bachelor's", "confidence": 0.9, "source": "profile.education[0].degree"},
                {"ref": ref("textbox", "Start Date"), "kind": "text", "value": "08/2021", "confidence": 0.85, "source": "profile.education[0].start"},
                {"ref": ref("textbox", "Current CTC"), "kind": "text", "value": "1000000", "confidence": 0.9, "source": "profile.current_ctc"},
                {"ref": ref("checkbox", "I agree to the terms and privacy policy"), "kind": "checkbox", "value": True, "confidence": 0.9, "source": "profile.terms"},
                {"ref": ref("button", "Resume"), "kind": "file", "value": "default_resume", "confidence": 0.95, "source": "profile.documents.default_resume", "reason": "Attach resume: resume.pdf"},
            ],
            "questions": [],
            "skipped": [],
        }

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
                "page_summary": "Application form",
                "fields": [],
                "custom_controls": [],
                "upload_controls": [{"ref": "e42", "label": "Resume", "context": "Resume", "visible": True}],
                "hazards": ["Submit application", "terms checkbox"],
                "notes": ["Explored via scripted test"],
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
                    fills = [m for m in fills if m.get("ref") != ref]
                    fills.append(
                        {
                            "ref": ref,
                            "kind": "text",
                            "value": str(reply.get("answer", "")),
                            "confidence": 1.0,
                            "source": "user_reply",
                            "reason": "User reply",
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
                compact = message_text(tool_messages[-1])
                self.plan = self._build_plan(compact)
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
            return self._result(
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {
                                "description": "Map the current page.\nExplorationReport:\n" + message_text(last),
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


async def test_live_playwright_mcp_fill_flow(workspace: Path, tmp_path: Path) -> None:
    port = _free_port()
    server = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"],
        cwd=str(FIXTURES),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    init_page = tmp_path / "init_page.ts"
    init_page.write_text(
        "import type { Page } from '@playwright/test';\n"
        "export default async ({ page }: { page: Page }) => {\n"
        f"  await page.goto('http://127.0.0.1:{port}/application_form.html');\n"
        "};\n",
        encoding="utf-8",
    )
    output_dir = tmp_path / "mcp-out"
    connection = {
        "command": "npx",
        "args": [
            "@playwright/mcp@latest",
            "--headless",
            "--isolated",
            "--init-page",
            str(init_page),
            "--output-dir",
            str(output_dir),
        ],
        "transport": "stdio",
        "cwd": str(workspace),
    }
    ui = SilentUI(approve=True, question_answers={"Date of Birth": "01/01/1990"})
    model = DynamicFlowModel()
    try:
        code = await runtime.run_fill(
            workspace=workspace,
            profile_path=workspace / "data" / "profile.yaml",
            answers_path=workspace / "data" / "answers.yaml",
            ui=ui,
            model=model,
            connection=connection,
            thread_id="mcp-integration",
        )
    finally:
        server.terminate()
        server.wait(timeout=10)

    assert code == 0
    assert len(ui.reports) == 1
    report = ui.reports[0]
    assert report.verified_count == len(report.checks) >= 10
    assert report.problem_count == 0
    assert report.fill_errors == []
    assert report.page_errors == []
    assert report.still_required == []
    # sensitive + consent fields were not filled automatically
    answered_refs = {check.ref for check in report.checks}
    assert len(answered_refs) >= 10
    assert any(q.label == "Current CTC" and q.why == "sensitive" for q in report.questions)
    assert any("terms and privacy" in q.label.lower() for q in report.questions)
    # resume was uploaded and verified via the filename shown on the page
    file_checks = [check for check in report.checks if check.kind == "file"]
    assert len(file_checks) == 1
    assert file_checks[0].status == "verified"
    assert file_checks[0].expected == "resume.pdf"
    assert model.explorer_tool_names
    assert "inspect_page" in model.explorer_tool_names
    assert model.interpreter_tool_names
    assert "inspect_page" in model.interpreter_tool_names
    assert not any("Answer interpreter failed" in m for m in ui.messages)
