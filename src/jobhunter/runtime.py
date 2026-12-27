from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from .agent import build_operator_agent, load_model, recursion_limit
from .mcp_client import McpError, open_playwright_tools
from .profile import load_answers, load_profile
from .session import AgentSession, _result_interrupts, _result_state, last_assistant_text as _last_assistant_text
from .ui import FillUI, TerminalUI

INITIAL_TASK = (
    "Fill the visible job application form on the current page using my profile and resume. "
    "Explore the page dynamically (tabs, dropdowns/custom widgets, conditional sections), fill or "
    "select everything appropriate, upload my resume, and use ask_user for anything unknown, "
    "ambiguous, sensitive, legal, or EEO. Do not click Submit, Next, or Apply. "
    "Finish with a concise summary of what you filled, uploaded, and left for me."
)

DRY_RUN_PREFIX = (
    "DRY RUN: do not change the page. You may use read-only tools to inspect and explore, "
    "then report what you would fill, upload, select, or ask. Do not call mutating tools. "
)

MAX_HITL_ROUNDS = 240


def _handle_approval_request(
    action_requests: list[dict[str, Any]],
    *,
    ui: FillUI,
    yes: bool,
    dry_run: bool,
) -> list[dict[str, Any]]:
    decisions: list[dict[str, Any]] = []
    for action in action_requests:
        name = str(action.get("name", ""))
        args = action.get("args") or {}
        if name == "ask_user":
            question = str(args.get("question") or args.get("message") or "").strip()
            if dry_run:
                # Questions are read-only and helpful in dry-run too.
                answer = ui.ask_user(question or "The agent asked a question.")
            elif yes:
                answer = ui.ask_user(question or "The agent asked a question.")
            else:
                answer = ui.ask_user(question or "The agent asked a question.")
            decisions.append({"type": "respond", "message": answer})
            continue
        if dry_run:
            decisions.append(
                {
                    "type": "reject",
                    "message": (
                        "Dry run: page mutations are disabled. Inspect only with read-only tools, "
                        "then summarize what you would fill/upload and any questions."
                    ),
                }
            )
            continue
        if yes:
            decisions.append({"type": "approve"})
            continue
        decisions.append(ui.decide_tool_call(name, args))
    return decisions


async def run_fill(
    *,
    workspace: Path | None = None,
    profile_path: Path | None = None,
    answers_path: Path | None = None,
    dry_run: bool = False,
    yes: bool = False,
    ui: FillUI | None = None,
    model: BaseChatModel | None = None,
    connection: dict[str, Any] | None = None,
    thread_id: str | None = None,
) -> int:
    """Run the browser-operator agent; return a process exit code.

    All raw Playwright MCP tools are available. Read-only calls run automatically;
    every mutating/risky tool call is approved/edited/rejected in the terminal.
    """
    workspace = Path(workspace or Path.cwd())
    profile_path = profile_path or workspace / "data" / "profile.yaml"
    answers_path = answers_path or workspace / "data" / "answers.yaml"
    ui = ui or TerminalUI()

    # Validate local profile/answers and API key before opening the browser.
    load_profile(profile_path)
    load_answers(answers_path)
    if model is None:
        model = load_model()

    async with open_playwright_tools(connection) as mcp_tools:
        agent = build_operator_agent(
            model=model,
            mcp_tools=mcp_tools,
            workspace=workspace,
            profile_path=profile_path,
            answers_path=answers_path,
        )
        config = {
            "configurable": {"thread_id": thread_id or uuid.uuid4().hex},
            "recursion_limit": recursion_limit(),
        }
        session = AgentSession(agent=agent, config=config, run_id=thread_id or uuid.uuid4().hex)
        task = (DRY_RUN_PREFIX if dry_run else "") + INITIAL_TASK
        try:
            events = await session.begin(task)
        except GraphRecursionError:
            ui.error(
                f"The agent stopped after reaching the step limit ({recursion_limit()}). "
                "Increase JOBHUNTER_MAX_STEPS if needed or simplify the task."
            )
            return 1

        for _ in range(MAX_HITL_ROUNDS):
            approvals = [e for e in events if e.get("type") == "approval_request"]
            if approvals:
                action_requests = approvals[0].get("actions") or []
                if not action_requests:
                    ui.error("Approval request had no actions; stopping.")
                    return 1
                decisions = _handle_approval_request(
                    action_requests, ui=ui, yes=yes, dry_run=dry_run
                )
                try:
                    events = await session.resume(decisions)
                except GraphRecursionError:
                    ui.error(
                        f"The agent stopped after reaching the step limit ({recursion_limit()})."
                    )
                    return 1
                continue
            finished = [e for e in events if e.get("type") == "run_finished"]
            if finished:
                ui.show_final(str(finished[-1].get("final_text") or ""))
                return 0
            # No approval and no finish event (unexpected empty response).
            events = [{"type": "run_finished", "status": "completed", "final_text": ""}]
        ui.error("Stopped after too many approval rounds.")
        return 1
