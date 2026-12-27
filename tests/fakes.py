from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

from jobhunter.mcp_client import PlaywrightTools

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


class FakeMcpTools:
    """Raw Playwright MCP-like tools that record calls for tests."""

    def __init__(self, snapshot_text: str | None = None):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.snapshot_text = snapshot_text if snapshot_text is not None else FIXTURE_SNAPSHOT
        self.tools = self._build_tools()

    def _record(self, name: str, args: dict[str, Any]) -> str:
        self.calls.append((name, args))
        return f"### Ran Playwright code\n{name}: {json.dumps(args, default=str)[:400]}"

    def _build_tools(self) -> list[Any]:
        recorded = self._record

        @tool
        async def browser_snapshot() -> str:
            """Capture accessibility snapshot of the current page."""
            self.calls.append(("browser_snapshot", {}))
            return self.snapshot_text

        @tool
        async def browser_find(text: str = "", regex: str = "", maxResults: int = 20) -> str:
            """Search the accessibility snapshot."""
            return recorded("browser_find", {"text": text, "regex": regex, "maxResults": maxResults})

        @tool
        async def browser_wait_for(
            time: float | None = None, text: str = "", textGone: str = ""
        ) -> str:
            """Wait for text/time."""
            return recorded("browser_wait_for", {"time": time, "text": text, "textGone": textGone})

        @tool
        async def browser_click(target: str, element: str = "", button: str = "left") -> str:
            """Click an element."""
            return recorded("browser_click", {"target": target, "element": element, "button": button})

        @tool
        async def browser_type(target: str, text: str, submit: bool = False, slowly: bool = False) -> str:
            """Type into an element."""
            return recorded("browser_type", {"target": target, "text": text, "submit": submit})

        @tool
        async def browser_fill_form(fields: list[dict[str, Any]]) -> str:
            """Fill multiple fields."""
            return recorded("browser_fill_form", {"fields": fields})

        @tool
        async def browser_select_option(target: str, values: list[str]) -> str:
            """Select dropdown options."""
            return recorded("browser_select_option", {"target": target, "values": values})

        @tool
        async def browser_file_upload(paths: list[str]) -> str:
            """Upload files to an open file chooser."""
            return recorded("browser_file_upload", {"paths": paths})

        @tool
        async def browser_evaluate(function: str, target: str = "", element: str = "") -> str:
            """Evaluate JavaScript in the page."""
            return recorded("browser_evaluate", {"function": function, "target": target})

        @tool
        async def browser_press_key(key: str) -> str:
            """Press a key."""
            return recorded("browser_press_key", {"key": key})

        @tool
        async def browser_hover(target: str, element: str = "") -> str:
            """Hover an element."""
            return recorded("browser_hover", {"target": target, "element": element})

        @tool
        async def browser_drag(startTarget: str, endTarget: str) -> str:
            """Drag between elements."""
            return recorded("browser_drag", {"startTarget": startTarget, "endTarget": endTarget})

        @tool
        async def browser_drop(target: str, paths: list[str] | None = None) -> str:
            """Drop files on an element."""
            return recorded("browser_drop", {"target": target, "paths": paths})

        @tool
        async def browser_take_screenshot(filename: str = "") -> str:
            """Take a screenshot."""
            return recorded("browser_take_screenshot", {"filename": filename})

        @tool
        async def browser_console_messages(level: str = "info") -> str:
            """Read console messages."""
            return recorded("browser_console_messages", {"level": level})

        @tool
        async def browser_network_requests() -> str:
            """List network requests."""
            return recorded("browser_network_requests", {})

        @tool
        async def browser_navigate(url: str) -> str:
            """Navigate to URL."""
            return recorded("browser_navigate", {"url": url})

        @tool
        async def browser_tabs(action: str, index: int | None = None, url: str = "") -> str:
            """Manage tabs."""
            return recorded("browser_tabs", {"action": action, "index": index, "url": url})

        @tool
        async def browser_handle_dialog(accept: bool, promptText: str = "") -> str:
            """Handle a dialog."""
            return recorded("browser_handle_dialog", {"accept": accept, "promptText": promptText})

        @tool
        async def browser_run_code_unsafe(code: str) -> str:
            """Run Playwright code (fake)."""
            return recorded("browser_run_code_unsafe", {"code": code})

        return [
            browser_snapshot,
            browser_find,
            browser_wait_for,
            browser_click,
            browser_type,
            browser_fill_form,
            browser_select_option,
            browser_file_upload,
            browser_evaluate,
            browser_press_key,
            browser_hover,
            browser_drag,
            browser_drop,
            browser_take_screenshot,
            browser_console_messages,
            browser_network_requests,
            browser_navigate,
            browser_tabs,
            browser_handle_dialog,
            browser_run_code_unsafe,
        ]

    def playwright_tools(self) -> PlaywrightTools:
        names = sorted({getattr(tool, "name", "") for tool in self.tools})
        return PlaywrightTools(list(self.tools), names)

    def called_names(self) -> list[str]:
        return [name for name, _ in self.calls]


def tool_call_message(name: str, args: dict[str, Any], call_id: str = "call_1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


class ScriptedModel(BaseChatModel):
    """Chat model that returns a fixed list of AIMessages/callables in order."""

    script: list[Any] = []
    calls: list = []
    bound_tools: list = []
    counter: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedModel":
        names = [getattr(t, "name", str(t)) for t in tools]
        self.bound_tools = [*self.bound_tools, names]
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # type: ignore[override]
        self.calls.append(messages)
        if not self.script:
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Done."))])
        item = self.script.pop(0)
        if callable(item):
            item = item(messages)
        return ChatResult(generations=[ChatGeneration(message=item)])


class FinalTextModel(BaseChatModel):
    """Model that immediately returns a final text reply and never calls a tool."""

    text: str = "I cannot help with that."
    bound_tools: list = []

    @property
    def _llm_type(self) -> str:
        return "final-text"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "FinalTextModel":
        self.bound_tools = [[getattr(t, "name", str(t)) for t in tools]]
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # type: ignore[override]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.text))])


def last_tool_message(messages: Any) -> ToolMessage | None:
    for message in reversed(messages):
        if isinstance(message, ToolMessage):
            return message
    return None


def last_system_text(messages: Any) -> str:
    return "\n".join(message_text(m) for m in messages if isinstance(m, SystemMessage))
