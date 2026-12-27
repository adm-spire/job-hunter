from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from jobhunter import runtime
from jobhunter.ui import SilentUI
from tests.fakes import (
    FakeMcpTools,
    ScriptedModel,
    FinalTextModel,
    last_tool_message,
    message_text,
    tool_call_message,
)


@pytest.fixture
def mcp(monkeypatch: pytest.MonkeyPatch) -> FakeMcpTools:
    fake = FakeMcpTools()

    @asynccontextmanager
    async def fake_open(connection=None):
        yield fake.playwright_tools()

    monkeypatch.setattr(runtime, "open_playwright_tools", fake_open)
    return fake


async def test_readonly_tools_auto_run_and_mutation_requires_approval(
    workspace: Path, mcp: FakeMcpTools
) -> None:
    model = ScriptedModel(
        script=[
            tool_call_message("browser_snapshot", {}, "call_1"),
            tool_call_message("browser_click", {"target": "e1", "element": "Button"}, "call_2"),
            AIMessage(content="Finished."),
        ]
    )
    ui = SilentUI(auto_approve=True)
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
    )
    assert code == 0
    # Read-only browser_snapshot ran without an approval prompt; only the click was gated.
    assert [name for name, _ in ui.tool_calls] == ["browser_click"]
    assert "browser_snapshot" in mcp.called_names()
    assert "browser_click" in mcp.called_names()
    assert ui.final_messages[-1] == "Finished."


async def test_rejecting_mutation_does_not_execute_tool(
    workspace: Path, mcp: FakeMcpTools
) -> None:
    def echo_last(messages: Any) -> AIMessage:
        last = last_tool_message(messages)
        return AIMessage(content="Last tool: " + (message_text(last) if last else "none"))

    model = ScriptedModel(
        script=[
            tool_call_message("browser_click", {"target": "e1", "element": "Button"}, "call_1"),
            echo_last,
        ]
    )
    ui = SilentUI(decisions=[{"type": "reject", "message": "do not click"}])
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
    )
    assert code == 0
    assert "browser_click" not in mcp.called_names()
    assert [name for name, _ in ui.tool_calls] == ["browser_click"]
    assert "do not click" in ui.final_messages[-1]


async def test_edit_decision_replaces_tool_args(
    workspace: Path, mcp: FakeMcpTools
) -> None:
    model = ScriptedModel(
        script=[
            tool_call_message("browser_type", {"target": "e1", "text": "Original"}, "call_1"),
            AIMessage(content="Typed."),
        ]
    )
    edit = {
        "type": "edit",
        "edited_action": {"name": "browser_type", "args": {"target": "e1", "text": "Edited"}},
    }
    ui = SilentUI(decisions=[edit])
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
    )
    assert code == 0
    typed = [args for name, args in mcp.calls if name == "browser_type"]
    assert typed and typed[0]["target"] == "e1" and typed[0]["text"] == "Edited"


async def test_ask_user_returns_human_answer_to_agent(
    workspace: Path, mcp: FakeMcpTools
) -> None:
    def final_with_answer(messages: Any) -> AIMessage:
        last = last_tool_message(messages)
        return AIMessage(content="Got answer: " + (message_text(last) if last else ""))

    model = ScriptedModel(
        script=[
            tool_call_message("ask_user", {"question": "What is your start date?"}, "call_1"),
            final_with_answer,
        ]
    )
    ui = SilentUI(answers=["2027-01-09"])
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
    )
    assert code == 0
    assert ui.questions == ["What is your start date?"]
    assert "2027-01-09" in ui.final_messages[-1]
    # ask_user is answered by the human, never executed as a browser/tool action.
    assert mcp.called_names() == []


async def test_dry_run_allows_reads_but_rejects_mutations(
    workspace: Path, mcp: FakeMcpTools
) -> None:
    def echo_last(messages: Any) -> AIMessage:
        last = last_tool_message(messages)
        return AIMessage(content=(message_text(last) if last else ""))

    model = ScriptedModel(
        script=[
            tool_call_message("browser_snapshot", {}, "call_1"),
            tool_call_message("browser_click", {"target": "e1", "element": "Button"}, "call_2"),
            echo_last,
        ]
    )
    ui = SilentUI(auto_approve=True)
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
        dry_run=True,
    )
    assert code == 0
    assert "browser_snapshot" in mcp.called_names()
    assert "browser_click" not in mcp.called_names()
    assert ui.tool_calls == []
    assert "Dry run" in ui.final_messages[-1]


async def test_yes_auto_approves_mutations(workspace: Path, mcp: FakeMcpTools) -> None:
    model = ScriptedModel(
        script=[
            tool_call_message("browser_click", {"target": "e1", "element": "Button"}, "call_1"),
            AIMessage(content="Done."),
        ]
    )
    ui = SilentUI(auto_approve=False)
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
        yes=True,
    )
    assert code == 0
    assert "browser_click" in mcp.called_names()
    assert ui.tool_calls == []


async def test_step_limit_stops_agent_loop(
    workspace: Path, mcp: FakeMcpTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "recursion_limit", lambda: 20)
    model = ScriptedModel(
        script=[
            tool_call_message("browser_snapshot", {}, f"call_{i}") for i in range(40)
        ]
    )
    ui = SilentUI(auto_approve=True)
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
    )
    assert code == 1
    assert any("step limit" in message for message in ui.messages)


async def test_agent_final_text_without_tools(workspace: Path, mcp: FakeMcpTools) -> None:
    ui = SilentUI()
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=FinalTextModel(text="Nothing to fill here."),
    )
    assert code == 0
    assert ui.final_messages[-1] == "Nothing to fill here."
