from __future__ import annotations

import os
import shlex
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools


class McpError(Exception):
    """Raised when Playwright MCP cannot be started or is missing tools."""


def browser_error_hint(exc: BaseException) -> str:
    """Add actionable troubleshooting text for Playwright extension connection errors."""
    text = str(exc).strip() or exc.__class__.__name__
    lowered = text.lower()
    if "websocket" not in lowered and "extension" not in lowered and "connect" not in lowered:
        return text
    session = session_name()
    return (
        f"{text}\n\n"
        "Playwright Extension connection failed. Try:\n"
        "  1. chrome://extensions: make sure Playwright Extension "
        "(mmlmfjhmonkocbjadbfplnigmagldckm) is installed, enabled and pinned in the Chrome profile you use.\n"
        "  2. Click the extension icon -> Manage clients -> disconnect stale clients; close old Playwright "
        "connect/status tabs. Reload the extension if needed.\n"
        "  3. Make sure no other jobhunter/MCP process is still running, then retry: uv run jobhunter attach\n"
        f"  4. If you use a non-Default Chrome profile, pass --profile-dir-name via JOBHUNTER_MCP_ARGS "
        "(see chrome://version -> Profile Path).\n"
        f"  5. On the Playwright connect page, approve the connection and select your application tab "
        f"(it becomes the '{session}' tab group).\n"
        "  6. If it still fails, restart Chrome and run: JOBHUNTER_DEBUG=1 uv run jobhunter attach"
    )


DEFAULT_SESSION_NAME = "JobHunter"

# Baseline env vars forwarded to the Playwright MCP subprocess when we use the
# default extension connection. Secrets like DEEPSEEK_API_KEY are not forwarded.
_SAFE_MCP_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "TMPDIR",
        "TMP",
        "TEMP",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XDG_RUNTIME_DIR",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "NODE_OPTIONS",
        "NODE_PATH",
        "NVM_DIR",
        "NVM_BIN",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "SystemRoot",
        "COMSPEC",
        "PATHEXT",
        "PROGRAMFILES",
    }
)


def playwright_env() -> dict[str, str]:
    """Safe environment for the Playwright MCP subprocess."""
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if key in _SAFE_MCP_ENV_KEYS or key.startswith("PLAYWRIGHT_"):
            env[key] = value
    return env


def session_name() -> str:
    return os.getenv("JOBHUNTER_SESSION_NAME", DEFAULT_SESSION_NAME).strip() or DEFAULT_SESSION_NAME


def playwright_connection() -> dict[str, Any]:
    """Build the Playwright MCP stdio connection config.

    Defaults to `npx @playwright/mcp@latest --extension --session-name JobHunter`.
    Override with JOBHUNTER_MCP_COMMAND / JOBHUNTER_MCP_ARGS for testing or a
    persistent profile fallback.
    """
    command = os.getenv("JOBHUNTER_MCP_COMMAND", "npx")
    raw_args = os.getenv("JOBHUNTER_MCP_ARGS")
    env: dict[str, str] | None = None
    if raw_args:
        args = shlex.split(raw_args)
    else:
        args = ["@playwright/mcp@latest", "--extension", "--session-name", session_name()]
        color = os.getenv("JOBHUNTER_SESSION_COLOR", "").strip()
        if color:
            args.extend(["--session-color", color])
        if os.getenv("JOBHUNTER_RESUME_SESSION") == "1" and os.getenv("PLAYWRIGHT_MCP_EXTENSION_TOKEN"):
            args.append("--resume-session")
        env = playwright_env()
    connection: dict[str, Any] = {"command": command, "args": args, "transport": "stdio"}
    if env is not None:
        connection["env"] = env
    return connection


def uses_browser_extension(connection: dict[str, Any] | None = None) -> bool:
    conn = connection or playwright_connection()
    return "--extension" in list(conn.get("args", []))


def extract_text(result: Any) -> str:
    """Flatten langchain-mcp-adapters tool output into plain text."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        parts: list[str] = []
        for block in result:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if "text" in block:
                    parts.append(str(block.get("text") or ""))
                else:
                    parts.append(str(block))
            else:
                text = getattr(block, "text", None)
                parts.append(str(text) if text is not None else str(block))
        return "\n".join(part for part in parts if part)
    if isinstance(result, dict):
        if "text" in result:
            return str(result.get("text") or "")
        return str(result)
    text = getattr(result, "text", None)
    if text is not None:
        return str(text)
    return str(result)


class PlaywrightTools:
    """All raw Playwright MCP tools, unfiltered, for direct LLM use."""

    def __init__(self, tools: list[Any], available_names: list[str]):
        self._tools: dict[str, Any] = {}
        for tool in tools:
            name = getattr(tool, "name", "")
            if name:
                self._tools[name] = tool
        self.available_names = sorted(available_names)

    def list_tools(self) -> list[Any]:
        return list(self._tools.values())

    def has(self, name: str) -> bool:
        return name in self._tools

    async def call(self, name: str, args: dict[str, Any] | None = None) -> str:
        tool = self._tools.get(name)
        if tool is None:
            raise McpError(
                f"Playwright MCP tool '{name}' is not available. "
                f"Available tools: {', '.join(self.available_names) or '(none)'}."
            )
        return extract_text(await tool.ainvoke(args or {}))


@asynccontextmanager
async def open_playwright_tools(
    connection: dict[str, Any] | None = None,
) -> AsyncIterator[PlaywrightTools]:
    """Start Playwright MCP and yield every raw tool it exposes."""
    conn = connection or playwright_connection()
    client = MultiServerMCPClient({"playwright": conn})
    manager = client.session("playwright")
    try:
        session = await manager.__aenter__()
    except Exception as exc:  # noqa: BLE001
        raise McpError(
            "Could not start Playwright MCP. Check that Node 20+ and the "
            "Playwright MCP Bridge extension are installed and that the tab is open. "
            f"Underlying error: {exc}"
        ) from exc
    try:
        try:
            raw_tools = await load_mcp_tools(session)
        except Exception as exc:  # noqa: BLE001
            raise McpError(f"Could not load Playwright MCP tools: {exc}") from exc
        if not raw_tools:
            raise McpError("Playwright MCP returned no tools.")
        names = sorted({getattr(t, "name", "") for t in raw_tools if getattr(t, "name", "")})
        yield PlaywrightTools(list(raw_tools), names)
    finally:
        try:
            await manager.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass


# Backwards-compatible alias
open_playwright_session = open_playwright_tools
