from __future__ import annotations

import inspect
import json
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.errors import GraphRecursionError
from langgraph.types import Command
from pydantic import ValidationError

from . import policy
from .agent import build_answer_interpreter_agent, build_jobhunter_agent, load_model
from .mcp_client import BrowserHands, open_playwright_session, session_name
from .profile import load_answers, load_profile
from .schemas import FillPlan, InlineReply
from .snapshot import field_states, parse_snapshot
from .ui import FillUI, TerminalUI

MAX_INTERRUPT_ROUNDS = 12
INITIAL_TASK = "Fill the visible job application form on the current page."


def _result_interrupts(result: Any) -> tuple[Any, ...]:
    interrupts = getattr(result, "interrupts", None)
    if interrupts:
        return tuple(interrupts)
    if isinstance(result, dict):
        return tuple(result.get("__interrupt__") or ())
    return ()


def _result_state(result: Any) -> dict[str, Any]:
    value = getattr(result, "value", None)
    if isinstance(value, dict):
        return value
    if isinstance(result, dict):
        return result
    return {}


def _last_assistant_text(result: Any) -> str:
    state = _result_state(result)
    for message in reversed(state.get("messages", [])):
        if isinstance(message, AIMessage):
            content = message.content
            if isinstance(content, str) and content.strip():
                return content.strip()
            if isinstance(content, list):
                parts = [
                    str(block.get("text", "")) if isinstance(block, dict) else str(block)
                    for block in content
                ]
                text = " ".join(part for part in parts if part).strip()
                if text:
                    return text
    return ""


async def _preflight_attach(hands: BrowserHands, ui: FillUI) -> bool:
    """Attach to the page and make sure it actually has fillable form fields."""
    await hands.snapshot()
    doc = parse_snapshot(hands.raw_snapshot)
    states = field_states(doc)
    url = doc.page_url.strip()
    title = doc.page_title.strip()
    blocked_prefixes = ("about:", "chrome://", "edge://", "devtools://", "chrome-extension://")
    if not url or url.startswith(blocked_prefixes) or not states:
        page = f"{title or '(untitled)'} — {url or 'no URL'}"
        ui.error(
            f"Attached page has no fillable form fields ({page}). "
            "On the Playwright connect page, select the tab with the job application form "
            f"(or drag that tab into the '{session_name()}' tab group), then run again."
        )
        return False
    return True


def _fallback_apply_replies(
    plan: FillPlan, replies: list[InlineReply], raw_snapshot: str
) -> FillPlan:
    """Deterministic fallback if the answer-interpreter LLM call fails."""
    updated = plan.model_copy(deep=True)
    for reply in replies:
        match = None
        if reply.ref:
            match = next((q for q in updated.questions if q.ref == reply.ref), None)
        if match is None and reply.question:
            match = next((q for q in updated.questions if q.question == reply.question), None)
        if match is None and reply.label:
            match = next((q for q in updated.questions if q.label == reply.label), None)
        if match is not None and reply.answer.strip():
            updated, _, _ = policy.apply_inline_answer(
                updated, match, reply.answer, raw_snapshot
            )
    return updated


async def _invoke_reply_interpreter(
    *,
    model: BaseChatModel,
    hands: BrowserHands,
    profile_path: Path,
    answers_path: Path,
    workspace: Path,
    plan: FillPlan,
    replies: list[InlineReply],
    interpreter: Callable[[FillPlan, list[InlineReply]], Any] | None = None,
) -> FillPlan:
    if interpreter is not None:
        result = interpreter(plan, replies)
        if inspect.isawaitable(result):
            result = await result
    else:
        agent = build_answer_interpreter_agent(
            model=model,
            hands=hands,
            profile_path=profile_path,
            answers_path=answers_path,
            workspace=workspace,
        )
        payload = json.dumps(
            {
                "plan": plan.model_dump(mode="json"),
                "replies": [reply.model_dump(mode="json") for reply in replies],
            },
            ensure_ascii=False,
        )
        result = await agent.ainvoke(
            {"messages": [HumanMessage(content=payload)]},
            config={
                "configurable": {"thread_id": f"reply-{uuid.uuid4().hex}"},
                "recursion_limit": 24,
            },
            version="v2",
        )
        state = _result_state(result)
        result = state.get("structured_response")
    if isinstance(result, dict):
        result = FillPlan.model_validate(result)
    if not isinstance(result, FillPlan):
        raise ValueError("answer interpreter did not return a valid FillPlan")
    return result


def _plan_from_args(args: dict[str, Any]) -> FillPlan:
    raw = args.get("plan")
    if isinstance(raw, dict):
        return FillPlan.model_validate(raw)
    raise ValueError("present_fill_plan was called without a plan object")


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
    interpreter: Callable[[FillPlan, list[InlineReply]], Any] | None = None,
) -> int:
    """Run one fill step: map, approve, fill, verify.

    Returns a process exit code. No clicks or submissions are ever performed.
    """
    workspace = Path(workspace or Path.cwd())
    profile_path = profile_path or workspace / "data" / "profile.yaml"
    answers_path = answers_path or workspace / "data" / "answers.yaml"
    ui = ui or TerminalUI()

    # Fail early on invalid local data / missing key before starting browser work.
    profile = load_profile(profile_path)
    load_answers(answers_path)
    if model is None:
        model = load_model()

    async with open_playwright_session(connection) as toolset:
        hands = BrowserHands(toolset)
        if not await _preflight_attach(hands, ui):
            return 1
        agent = build_jobhunter_agent(
            model=model,
            hands=hands,
            workspace=workspace,
            profile_path=profile_path,
            answers_path=answers_path,
        )
        config = {"configurable": {"thread_id": thread_id or uuid.uuid4().hex}}
        config["recursion_limit"] = 60
        try:
            result = await agent.ainvoke(
                {"messages": [HumanMessage(content=INITIAL_TASK)]},
                config=config,
                version="v2",
            )
        except GraphRecursionError:
            ui.error(
                "The agent stopped after too many exploration/mapping steps without producing a fill plan. "
                "Try again or simplify the page."
            )
            return 1
        plan_seen = False
        declined = False
        invalid_plan_attempts = 0

        for _ in range(MAX_INTERRUPT_ROUNDS):
            interrupts = _result_interrupts(result)
            if not interrupts:
                break
            if len(interrupts) > 1:
                ui.error(
                    "Unexpected multiple simultaneous approval requests; stopping without filling."
                )
                return 1
            value = interrupts[0].value
            action_requests = value.get("action_requests", []) if isinstance(value, dict) else []
            if not action_requests:
                ui.error("Approval request had no actions; stopping without filling.")
                return 1

            decisions: list[dict[str, Any]] = []
            for action in action_requests:
                name = action.get("name", "")
                args = action.get("args") or {}
                if name == "present_fill_plan":
                    plan_seen = True
                    try:
                        raw_plan = _plan_from_args(args)
                    except (ValidationError, ValueError) as exc:
                        invalid_plan_attempts += 1
                        if invalid_plan_attempts <= 1:
                            decisions.append(
                                {
                                    "type": "reject",
                                    "message": (
                                        f"Invalid FillPlan: {exc}. Ask the field-mapper to return a "
                                        "corrected plan and call present_fill_plan again once."
                                    ),
                                }
                            )
                        else:
                            ui.error(
                                "The field-mapper returned an invalid FillPlan twice; stopping without filling."
                            )
                            decisions.append(
                                {
                                    "type": "reject",
                                    "message": "Invalid FillPlan twice; stop and report the error.",
                                }
                            )
                        continue

                    sanitized = policy.sanitize_plan(
                        raw_plan,
                        hands.raw_snapshot,
                        profile=profile,
                        workspace=workspace,
                    )
                    ui.show_plan(sanitized, hands.raw_snapshot)
                    if dry_run:
                        ui.info("Dry run complete: nothing was filled.")
                        return 0

                    edited = sanitized
                    if not yes:
                        replies = ui.collect_answers(sanitized, hands.raw_snapshot)
                        if replies:
                            try:
                                updated = await _invoke_reply_interpreter(
                                    model=model,
                                    hands=hands,
                                    profile_path=profile_path,
                                    answers_path=answers_path,
                                    workspace=workspace,
                                    plan=sanitized,
                                    replies=replies,
                                    interpreter=interpreter,
                                )
                                edited = policy.sanitize_plan(
                                    updated,
                                    hands.raw_snapshot,
                                    profile=profile,
                                    workspace=workspace,
                                )
                            except Exception as exc:  # noqa: BLE001
                                ui.error(
                                    f"Answer interpreter failed ({exc}); using deterministic fallback."
                                )
                                edited = _fallback_apply_replies(
                                    sanitized, replies, hands.raw_snapshot
                                )
                                edited = policy.sanitize_plan(
                                    edited,
                                    hands.raw_snapshot,
                                    profile=profile,
                                    workspace=workspace,
                                )
                        if edited.model_dump(mode="json") != sanitized.model_dump(mode="json"):
                            ui.show_plan(edited, hands.raw_snapshot)
                    gate = policy.ApprovalGate(
                        dry_run=dry_run,
                        assume_yes=yes,
                        confirm=ui.approve_fill,
                    )
                    approved = gate.approve_fill(edited)
                    if not approved:
                        declined = True
                        decisions.append(
                            {
                                "type": "reject",
                                "message": "User declined to fill. Do not call present_fill_plan again; stop.",
                            }
                        )
                        continue
                    edited_dump = edited.model_dump(mode="json")
                    if edited_dump == raw_plan.model_dump(mode="json"):
                        decisions.append({"type": "approve"})
                    else:
                        decisions.append(
                            {
                                "type": "edit",
                                "edited_action": {
                                    "name": "present_fill_plan",
                                    "args": {"plan": edited_dump},
                                },
                            }
                        )
                elif name in ("remember_answer", "log_application"):
                    approved_action = True if yes else ui.approve_action(name, args)
                    if approved_action:
                        decisions.append({"type": "approve"})
                    else:
                        decisions.append(
                            {"type": "reject", "message": f"User declined {name}."}
                        )
                else:
                    decisions.append(
                        {
                            "type": "reject",
                            "message": f"Tool '{name}' is not allowed in this flow.",
                        }
                    )

            try:
                result = await agent.ainvoke(
                    Command(resume={"decisions": decisions}),
                    config=config,
                    version="v2",
                )
            except GraphRecursionError:
                ui.error("The agent stopped after too many steps while continuing.")
                return 1
        else:
            ui.error("Stopped after too many approval steps without finishing.")
            return 1

        if hands.last_report is not None:
            ui.show_report(hands.last_report)
            return 0
        if plan_seen and declined:
            ui.info("No fields were filled.")
            return 0
        if dry_run:
            ui.error("The dry run ended before a fill plan was presented.")
            return 1
        final_text = _last_assistant_text(result)
        ui.error(
            "The agent finished without presenting a fill plan."
            + (f" Agent said: {final_text}" if final_text else "")
        )
        return 1
