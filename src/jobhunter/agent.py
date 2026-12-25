from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from deepagents import FilesystemPermission, SubAgent, create_deep_agent
from deepagents.backends import FilesystemBackend
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import tool
from langchain_deepseek import ChatDeepSeek
from langgraph.checkpoint.memory import InMemorySaver

from . import policy
from .execution import execute_and_verify
from .mcp_client import BrowserHands
from .profile import add_answer, append_application_log, filter_profile_for_mapping, load_answers, load_profile
from .snapshot import parse_snapshot
from .schemas import ExplorationReport, FillPlan

_PROMPTS_DIR = Path(__file__).parent / "prompts"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_BASE_URL = "https://api.deepseek.com"


class MissingAPIKeyError(Exception):
    """Raised when DEEPSEEK_API_KEY is not configured."""


def read_prompt(name: str) -> str:
    path = _PROMPTS_DIR / name
    return path.read_text(encoding="utf-8").strip()


def load_model(model_override: str | None = None) -> ChatDeepSeek:
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise MissingAPIKeyError(
            "DEEPSEEK_API_KEY is not set. Put it in .env (see AGENTS.md)."
        )
    model_name = model_override or os.getenv("JOBHUNTER_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    base_url = os.getenv("DEEPSEEK_BASE_URL", "").strip() or DEFAULT_BASE_URL
    return ChatDeepSeek(
        model=model_name,
        api_key=api_key,
        base_url=base_url,
        temperature=0,
    )


def workspace_permissions() -> list[FilesystemPermission]:
    """Filesystem rules for the main agent.

    Reads are allowed inside the workspace except for secrets and large/noisy
    directories. Built-in filesystem writes are denied; the only writes go
    through the approval-gated remember_answer / log_application tools.
    """
    return [
        FilesystemPermission(
            operations=["read", "write"],
            paths=[
                "/.env",
                "/data/sensitive.yaml",
                "/.git/**",
                "/.venv/**",
                "/.playwright-mcp/**",
                "/**/__pycache__/**",
            ],
            mode="deny",
        ),
        FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"),
    ]


def mapper_permissions() -> list[FilesystemPermission]:
    """The field-mapper has no filesystem access at all.

    It gets the compact snapshot and filtered profile slice through its own
    tools; sensitive files are unreachable even if it tries to read them.
    """
    return [FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny")]


_TOOL_BUDGET_MESSAGE = (
    "Tool budget exhausted. Do not call any more browser/inspection tools. "
    "Immediately return your final structured response now using the structured "
    "response tool with what you have learned so far."
)


def build_tools(
    *,
    hands: BrowserHands,
    profile_path: Path,
    answers_path: Path,
    workspace: Path | None = None,
    tool_budget: int | None = None,
) -> dict[str, Any]:
    """Create the policy-wrapped tool set for the main agent and subagents."""
    workspace = Path(workspace) if workspace is not None else profile_path.parent.parent
    inspected_refs: set[str] = set()
    usage = {"calls": 0}

    def _consume_budget() -> bool:
        if tool_budget is None:
            return True
        if usage["calls"] >= tool_budget:
            return False
        usage["calls"] += 1
        return True

    @tool
    async def browser_snapshot() -> str:
        """Capture a compact accessibility snapshot of the current page. Refs are valid only for the next fill call."""
        if not _consume_budget():
            return _TOOL_BUDGET_MESSAGE
        inspected_refs.clear()
        return await hands.snapshot()

    @tool
    async def load_profile_slice() -> str:
        """Return only the local profile sections and fixed saved answers relevant to the current page. Never includes sensitive data."""
        if not _consume_budget():
            return _TOOL_BUDGET_MESSAGE
        if not hands.raw_snapshot:
            # Models may call this in parallel with browser_snapshot. Fetch the
            # snapshot here so section filtering never runs against an empty page.
            await hands.snapshot()
        profile = load_profile(profile_path)
        answers = load_answers(answers_path)
        snapshot_text = hands.raw_snapshot or hands.compact_snapshot
        payload = filter_profile_for_mapping(profile, answers, snapshot_text)
        return json.dumps(payload, ensure_ascii=False)

    @tool
    async def inspect_page(ref: str = "") -> str:
        """Read-only DOM inspection of the current page: labels, nearby question text, options, buttons, button groups, hidden inputs and file inputs. Pass a snapshot ref to inspect one element; leave empty for full-page inspection. Inspect each ref at most once per snapshot."""
        if not _consume_budget():
            return _TOOL_BUDGET_MESSAGE
        if not hands.raw_snapshot:
            await hands.snapshot()
        key = ref or "__page__"
        if key in inspected_refs:
            return (
                "Already inspected this without any page change. Reuse the inspection "
                "result you already have and finish your task instead of calling again."
            )
        if ref:
            doc = parse_snapshot(hands.raw_snapshot)
            if doc.find_ref(ref) is None:
                return f"Error: ref {ref} not found in the current snapshot. Call browser_snapshot first."
        inspected_refs.add(key)
        return await hands.inspect_page(ref or None)

    @tool
    async def probe_element(ref: str) -> str:
        """Hover a page element (safe, read-only-like) to reveal tooltips or hover-only labels. Use a ref from the latest snapshot."""
        if not _consume_budget():
            return _TOOL_BUDGET_MESSAGE
        if not hands.raw_snapshot:
            await hands.snapshot()
        node = parse_snapshot(hands.raw_snapshot).find_ref(ref)
        if node is None:
            return f"Error: ref {ref} not found in the current snapshot. Call browser_snapshot first."
        return await hands.hover_element(ref)

    @tool
    async def open_control(ref: str) -> str:
        """Safely click a disclosure/dropdown/toggle control to reveal useful labels or options. Blocks submit/navigation/upload/consent controls and answer-option buttons. Call browser_snapshot afterwards."""
        if not _consume_budget():
            return _TOOL_BUDGET_MESSAGE
        if not hands.raw_snapshot:
            await hands.snapshot()
        node, error = policy.validate_click_target(hands.raw_snapshot, ref, explorer=True)
        if node is None:
            return f"Blocked: {error}"
        return await hands.click_element(ref)

    @tool
    async def present_fill_plan(plan: FillPlan) -> str:
        """Present a FillPlan for human approval, then fill only the approved fields and return a VerificationReport JSON. Call once after field-mapper returns its plan."""
        if not hands.raw_snapshot:
            return json.dumps(
                {"error": "No page snapshot exists yet. The field-mapper must call browser_snapshot first."}
            )
        profile = load_profile(profile_path)
        safe_plan = policy.sanitize_plan(
            plan,
            hands.raw_snapshot,
            profile=profile,
            workspace=workspace,
        )
        report = await execute_and_verify(safe_plan, hands, workspace=workspace)
        payload = {
            "plan_used": safe_plan.model_dump(mode="json"),
            "report": report.model_dump(mode="json"),
        }
        return json.dumps(payload, ensure_ascii=False)

    @tool
    def remember_answer(
        question: str,
        answer: str,
        mode: Literal["fixed", "draft"] = "fixed",
    ) -> str:
        """Save an answer to data/answers.yaml for reuse. Only call when the user explicitly asks to save an answer."""
        entry = add_answer(answers_path, question, answer, mode=mode)
        return f"Saved {entry.mode} answer for question: {entry.question}"

    @tool
    def log_application(
        company: str,
        role: str,
        url: str = "",
        status: str = "filled",
        notes: str = "",
    ) -> str:
        """Append an entry to data/applications.md. Only call when the user explicitly asks to log an application."""
        line = append_application_log(
            answers_path.parent / "applications.md",
            company=company,
            role=role,
            url=url,
            status=status,
            notes=notes,
        )
        return f"Logged: {line}"

    return {
        "browser_snapshot": browser_snapshot,
        "load_profile_slice": load_profile_slice,
        "inspect_page": inspect_page,
        "probe_element": probe_element,
        "open_control": open_control,
        "present_fill_plan": present_fill_plan,
        "remember_answer": remember_answer,
        "log_application": log_application,
    }


def build_field_mapper_spec(tools: dict[str, Any]) -> SubAgent:
    return {
        "name": "field-mapper",
        "description": (
            "Maps the visible job application form fields to the user's profile. "
            "It calls browser_snapshot, load_profile_slice and optionally inspect_page, "
            "then returns a FillPlan JSON with fill, actions, questions, and skipped. "
            "Use it for every fill request after page-explorer."
        ),
        "system_prompt": read_prompt("field_mapper.md"),
        "tools": [tools["browser_snapshot"], tools["load_profile_slice"], tools["inspect_page"]],
        "response_format": FillPlan,
        "permissions": mapper_permissions(),
    }


def build_page_explorer_spec(tools: dict[str, Any]) -> SubAgent:
    return {
        "name": "page-explorer",
        "description": (
            "Explores the current page beyond one compact snapshot: inspects DOM/context "
            "with inspect_page, hovers elements, safely opens disclosure controls, and "
            "returns an ExplorationReport JSON with labels, options, custom widgets, "
            "upload controls, and hazards. Call before field-mapper."
        ),
        "system_prompt": read_prompt("page_explorer.md"),
        "tools": [
            tools["browser_snapshot"],
            tools["inspect_page"],
            tools["probe_element"],
            tools["open_control"],
        ],
        "response_format": ExplorationReport,
        "permissions": mapper_permissions(),
    }


def build_answer_interpreter_spec(tools: dict[str, Any]) -> SubAgent:
    return {
        "name": "answer-interpreter",
        "description": (
            "Evaluates human inline replies/instructions for a FillPlan and returns an "
            "updated FillPlan (mappings, click/type actions, remaining questions)."
        ),
        "system_prompt": read_prompt("answer_interpreter.md"),
        "tools": [tools["browser_snapshot"], tools["inspect_page"], tools["load_profile_slice"]],
        "response_format": FillPlan,
        "permissions": mapper_permissions(),
    }


def build_jobhunter_agent(
    *,
    model: BaseChatModel,
    hands: BrowserHands,
    workspace: Path,
    profile_path: Path | None = None,
    answers_path: Path | None = None,
    checkpointer: Any | None = None,
) -> Any:
    """Build the Deep Agents harness: skill, field-mapper subagent, HITL gates."""
    workspace = Path(workspace)
    profile_path = profile_path or workspace / "data" / "profile.yaml"
    answers_path = answers_path or workspace / "data" / "answers.yaml"
    main_toolsets = build_tools(
        hands=hands,
        profile_path=profile_path,
        answers_path=answers_path,
        workspace=workspace,
    )
    explorer_tools = build_tools(
        hands=hands,
        profile_path=profile_path,
        answers_path=answers_path,
        workspace=workspace,
        tool_budget=7,
    )
    mapper_tools = build_tools(
        hands=hands,
        profile_path=profile_path,
        answers_path=answers_path,
        workspace=workspace,
        tool_budget=12,
    )
    interpreter_tools = build_tools(
        hands=hands,
        profile_path=profile_path,
        answers_path=answers_path,
        workspace=workspace,
        tool_budget=8,
    )
    main_tools = [
        main_toolsets["browser_snapshot"],
        main_toolsets["present_fill_plan"],
        main_toolsets["remember_answer"],
        main_toolsets["log_application"],
    ]
    subagents = [
        build_page_explorer_spec(explorer_tools),
        build_field_mapper_spec(mapper_tools),
        build_answer_interpreter_spec(interpreter_tools),
    ]
    skills = ["/skills/"] if (workspace / "skills").exists() else None
    return create_deep_agent(
        model=model,
        tools=main_tools,
        system_prompt=read_prompt("main.md"),
        subagents=subagents,
        skills=skills,
        backend=FilesystemBackend(root_dir=str(workspace), virtual_mode=True),
        permissions=workspace_permissions(),
        interrupt_on={
            "present_fill_plan": True,
            "remember_answer": True,
            "log_application": True,
        },
        checkpointer=checkpointer or InMemorySaver(),
        name="jobhunter",
    )



def build_answer_interpreter_agent(
    *,
    model: BaseChatModel,
    hands: BrowserHands,
    profile_path: Path,
    answers_path: Path,
    workspace: Path | None = None,
) -> Any:
    """Standalone Deep Agents graph for evaluating HITL replies (same prompt as subagent)."""
    workspace = Path(workspace) if workspace is not None else profile_path.parent.parent
    tools = build_tools(
        hands=hands,
        profile_path=profile_path,
        answers_path=answers_path,
        workspace=workspace,
        tool_budget=8,
    )
    spec = build_answer_interpreter_spec(tools)
    return create_deep_agent(
        model=model,
        tools=spec["tools"],
        system_prompt=spec["system_prompt"],
        response_format=FillPlan,
        permissions=mapper_permissions(),
        name="answer-interpreter",
    )
