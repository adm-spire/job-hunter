from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import FilesystemBackend
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import tool
from langchain_deepseek import ChatDeepSeek
from langgraph.checkpoint.memory import InMemorySaver

from .mcp_client import PlaywrightTools
from .profile import (
    add_answer,
    append_application_log,
    load_answers,
    load_profile as _load_profile_data,
    profile_context_payload,
)

_PROMPTS_DIR = Path(__file__).parent / "prompts"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_BASE_URL = "https://api.deepseek.com"

# Read-only Playwright MCP tools run without an approval prompt. Every other
# browser tool mutates/risks the page or process and requires per-call approval.
READ_ONLY_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "browser_snapshot",
        "browser_find",
        "browser_wait_for",
        "browser_take_screenshot",
        "browser_console_messages",
        "browser_network_requests",
        "browser_network_request",
        "browser_hover",
    }
)


class MissingAPIKeyError(Exception):
    """Raised when DEEPSEEK_API_KEY is not configured."""


def read_prompt(name: str) -> str:
    return (_PROMPTS_DIR / name).read_text(encoding="utf-8").strip()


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


def recursion_limit() -> int:
    raw = os.getenv("JOBHUNTER_MAX_STEPS", "").strip()
    try:
        return max(20, int(raw)) if raw else 200
    except ValueError:
        return 200


def workspace_permissions() -> list[FilesystemPermission]:
    """Mechanical filesystem limits: secrets denied, built-in writes denied."""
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


def build_operator_tools(
    *,
    profile_path: Path,
    answers_path: Path,
    workspace: Path,
) -> dict[str, Any]:
    """Custom non-browser tools for the browser-operator agent."""

    @tool
    def load_profile() -> str:
        """Return my complete local profile, saved answers, today's date, and resume file absolute paths (never sensitive.yaml/.env). Call this first."""
        profile = _load_profile_data(profile_path)
        answers = load_answers(answers_path)
        payload = profile_context_payload(profile, answers, workspace)
        return json.dumps(payload, ensure_ascii=False)

    @tool
    def ask_user(question: str) -> str:
        """Ask the human for a missing, ambiguous, sensitive, legal, or EEO value and wait for their reply. Always use this instead of guessing."""
        # Execution is skipped: the HITL middleware answers this tool call with
        # the human's response (allowed decision: "respond").
        return "The user did not provide an answer; leave this field for manual entry."

    @tool
    def remember_answer(
        question: str,
        answer: str,
        mode: Literal["fixed", "draft"] = "fixed",
    ) -> str:
        """Save a reusable answer to data/answers.yaml. Only call when the user explicitly asks to save an answer."""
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
        """Append an application log entry to data/applications.md. Only call when the user explicitly asks to log an application."""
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
        "load_profile": load_profile,
        "ask_user": ask_user,
        "remember_answer": remember_answer,
        "log_application": log_application,
    }


def build_operator_agent(
    *,
    model: BaseChatModel,
    mcp_tools: PlaywrightTools,
    workspace: Path,
    profile_path: Path | None = None,
    answers_path: Path | None = None,
    checkpointer: Any | None = None,
) -> Any:
    """Build the single browser-operator Deep Agent with full raw Playwright MCP tools."""
    workspace = Path(workspace)
    profile_path = profile_path or workspace / "data" / "profile.yaml"
    answers_path = answers_path or workspace / "data" / "answers.yaml"
    custom = build_operator_tools(
        profile_path=profile_path,
        answers_path=answers_path,
        workspace=workspace,
    )
    raw_tools = mcp_tools.list_tools()
    all_tools = [*raw_tools, *custom.values()]

    interrupt_on: dict[str, Any] = {}
    for tool in raw_tools:
        name = getattr(tool, "name", "")
        if name and name not in READ_ONLY_TOOL_NAMES:
            interrupt_on[name] = {"allowed_decisions": ["approve", "edit", "reject"]}
    interrupt_on["ask_user"] = {"allowed_decisions": ["respond"]}
    interrupt_on["remember_answer"] = {"allowed_decisions": ["approve", "reject"]}
    interrupt_on["log_application"] = {"allowed_decisions": ["approve", "reject"]}

    return create_deep_agent(
        model=model,
        tools=all_tools,
        system_prompt=read_prompt("operator.md"),
        backend=FilesystemBackend(root_dir=str(workspace), virtual_mode=True),
        permissions=workspace_permissions(),
        interrupt_on=interrupt_on,
        checkpointer=checkpointer or InMemorySaver(),
        name="jobhunter",
    )
