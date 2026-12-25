from __future__ import annotations

import asyncio
import os
import re
import shlex
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from . import policy
from .schemas import FillPlan, VerificationReport
from .snapshot import compact_snapshot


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

# Environment variables forwarded to the Playwright MCP subprocess when we use
# the default extension connection. Keep secrets like DEEPSEEK_API_KEY out of it.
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
    """Safe environment for the Playwright MCP subprocess.

    Forwards baseline OS variables plus PLAYWRIGHT_* options (including
    PLAYWRIGHT_MCP_EXTENSION_TOKEN / PLAYWRIGHT_MCP_SESSION_NAME) from .env,
    without leaking DEEPSEEK_API_KEY or other unrelated secrets.
    """
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if key in _SAFE_MCP_ENV_KEYS or key.startswith("PLAYWRIGHT_"):
            env[key] = value
    return env


def session_name() -> str:
    return os.getenv("JOBHUNTER_SESSION_NAME", DEFAULT_SESSION_NAME).strip() or DEFAULT_SESSION_NAME


def playwright_connection() -> dict[str, Any]:
    """Build the Playwright MCP stdio connection config.

    Defaults to `npx @playwright/mcp@latest --extension --session-name JobHunter`
    (attach to the user's real browser tab via the Playwright extension).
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


class McpToolset:
    """Policy-filtered view of Playwright MCP tools.

    Only allowlisted tools are retained. Every call is re-checked against the
    policy allowlist and blocked-name patterns.
    """

    def __init__(
        self,
        allowed_tools: list[Any],
        available_names: list[str] | None = None,
        executor_tools: list[Any] | None = None,
    ):
        self._tools: dict[str, Any] = {}
        for tool in allowed_tools:
            name = getattr(tool, "name", "")
            if policy.is_tool_allowed(name):
                self._tools[name] = tool
        self._executor_tools: dict[str, Any] = {}
        for tool in executor_tools or []:
            name = getattr(tool, "name", "")
            if name in policy.EXECUTOR_ONLY_TOOL_NAMES:
                self._executor_tools[name] = tool
        self.available_names = available_names or sorted(self._tools)
        self.allowed_names = sorted(self._tools)

    def has(self, name: str) -> bool:
        return policy.is_tool_allowed(name) and name in self._tools

    async def call(self, name: str, args: dict[str, Any] | None = None) -> str:
        policy.assert_tool_allowed(name)
        tool = self._tools.get(name)
        if tool is None:
            raise McpError(
                f"Allowed tool '{name}' is not provided by the installed Playwright MCP. "
                f"Available tools: {', '.join(self.available_names) or '(none)'}. "
                "Tool names change between @playwright/mcp versions; update policy.py "
                "and AGENTS.md if needed."
            )
        result = await tool.ainvoke(args or {})
        return extract_text(result)

    async def call_executor(self, name: str, args: dict[str, Any] | None = None) -> str:
        """Call an executor-only tool (browser_click/browser_file_upload for resume upload).

        These tools are never bound to the LLM; only the policy executor calls them.
        """
        policy.assert_executor_tool_allowed(name)
        tool = self._tools.get(name) or self._executor_tools.get(name)
        if tool is None:
            raise McpError(
                f"Executor tool '{name}' is not provided by the installed Playwright MCP. "
                f"Available tools: {', '.join(self.available_names) or '(none)'}."
            )
        result = await tool.ainvoke(args or {})
        return extract_text(result)


@asynccontextmanager
async def open_playwright_session(connection: dict[str, Any] | None = None) -> AsyncIterator[McpToolset]:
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
        allowed = policy.filter_tools(raw_tools)
        executor = policy.filter_executor_tools(raw_tools)
        available_names = sorted(
            {getattr(tool, "name", "") for tool in raw_tools if getattr(tool, "name", "")}
        )
        missing = sorted(policy.REQUIRED_FILL_TOOLS - {getattr(t, "name", "") for t in allowed})
        if missing:
            raise McpError(
                f"Playwright MCP is missing required allowed tools: {', '.join(missing)}. "
                f"Available tools: {', '.join(available_names)}. "
                "Tool names change between @playwright/mcp versions; check the live tool list "
                "and update policy.ALLOWED_TOOL_NAMES if needed."
            )
        yield McpToolset(allowed, available_names, executor)
    finally:
        try:
            await manager.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass


class BrowserHands:
    """High-level browser operations through the allowlisted MCP tools.

    Owns the latest raw snapshot so the mapper sees a compact version while
    verification and plan sanitisation use the full tree.
    """

    def __init__(self, toolset: McpToolset):
        self.toolset = toolset
        self.raw_snapshot: str = ""
        self.compact_snapshot: str = ""
        self.last_plan: FillPlan | None = None
        self.last_report: VerificationReport | None = None
        self._snapshot_lock = asyncio.Lock()

    async def snapshot(self) -> str:
        async with self._snapshot_lock:
            raw = await self.toolset.call("browser_snapshot", {})
            raw = self._inline_snapshot_file(raw)
            self.raw_snapshot = raw
            self.compact_snapshot = compact_snapshot(raw)
            return self.compact_snapshot

    async def fresh_snapshot(self) -> str:
        return await self.snapshot()

    async def fill_form(self, fields: list[dict[str, Any]]) -> str:
        return await self.toolset.call("browser_fill_form", {"fields": fields})

    async def select_option(self, target: str, values: list[str]) -> str:
        return await self.toolset.call(
            "browser_select_option", {"target": target, "values": values}
        )

    async def upload_file(self, target: str, path: str | Path) -> str:
        """Upload a file by clicking an upload control, then handling the file chooser.

        Uses executor-only tools (never bound to the LLM) after HITL plan approval.
        Returns an error string (starting with Error/### Error) on failure, else the
        upload tool result.
        """
        click_result = await self.toolset.call_executor(
            "browser_click",
            {"target": target, "element": f"Resume upload control ({target})"},
        )
        if self._is_tool_error(click_result):
            return click_result
        return await self.toolset.call_executor(
            "browser_file_upload", {"paths": [str(Path(path).resolve())]}
        )

    @staticmethod
    def _is_tool_error(result: str) -> bool:
        text = (result or "").strip()
        return "### Error" in text or text.startswith("Error:") or text.startswith("Error\n")

    async def hover_element(self, target: str) -> str:
        return await self.toolset.call_executor(
            "browser_hover",
            {"target": target, "element": f"Element {target}"},
        )

    async def click_element(self, target: str) -> str:
        return await self.toolset.call_executor(
            "browser_click",
            {"target": target, "element": f"Control {target}"},
        )

    async def type_text(self, target: str, text: str) -> str:
        return await self.toolset.call_executor(
            "browser_type",
            {"target": target, "text": text, "submit": False},
        )

    async def inspect_page(self, ref: str | None = None) -> str:
        """Rich read-only DOM inspection (labels, context, buttons, hidden inputs, options).

        This is the only way agents can use browser_evaluate: a fixed, read-only
        inspector, not arbitrary JS.
        """
        if ref:
            function = _INSPECT_REF_JS
            args: dict[str, Any] = {
                "target": ref,
                "element": f"Inspect element {ref}",
                "function": function,
                "format": "json",
            }
        else:
            function = _INSPECT_PAGE_JS
            args = {"function": function, "format": "json"}
        return await self.toolset.call_executor("browser_evaluate", args)


    @staticmethod
    def _inline_snapshot_file(raw: str) -> str:
        if "```yaml" in raw or "```yml" in raw:
            return raw
        match = re.search(r"- \[Snapshot\]\(([^)]+)\)", raw)
        if not match:
            return raw
        path = Path(match.group(1))
        if not path.is_absolute():
            path = Path.cwd() / path
        if path.exists() and path.is_file():
            try:
                return raw + "\n```yaml\n" + path.read_text(encoding="utf-8") + "\n```"
            except OSError:
                return raw
        return raw

_INSPECT_REF_JS = r"""(el) => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const labels = [];
  if (el.labels) for (const l of el.labels) { const t = clean(l.innerText || l.textContent); if (t) labels.push(t); }
  const al = el.getAttribute('aria-label'); if (al) labels.push(clean(al));
  const lb = el.getAttribute('aria-labelledby'); if (lb) for (const id of lb.split(/\s+/)) { const n = document.getElementById(id); if (n) labels.push(clean(n.innerText || n.textContent)); }
  const context = [];
  let cur = el;
  for (let i = 0; i < 5 && cur; i++) {
    const parent = cur.parentElement; if (!parent) break;
    for (const sib of [...parent.children].reverse()) {
      if (sib === cur || sib.contains(cur)) continue;
      const tag = sib.tagName; const role = sib.getAttribute('role');
      if (['INPUT','SELECT','TEXTAREA'].includes(tag) || ['combobox','textbox','checkbox','radio'].includes(role)) break;
      const t = clean(sib.innerText || sib.textContent);
      if (t && t.length < 300) { context.unshift(t); break; }
    }
    if (context.length) break;
    cur = parent;
    if (cur.tagName === 'FORM' || cur.tagName === 'BODY') break;
  }
  const opts = [];
  if (el.tagName === 'SELECT') for (const o of el.options) opts.push(clean(o.textContent));
  for (const o of el.querySelectorAll('[role=option], option')) opts.push(clean(o.textContent));
  return {
    tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '', role: el.getAttribute('role') || '',
    name: el.getAttribute('name') || el.id || '', labels: [...new Set(labels)],
    context: context.join(' | ').slice(0, 400),
    value: clean(el.value || el.getAttribute('aria-valuetext') || '').slice(0, 250),
    checked: el.checked === undefined ? null : el.checked,
    pressed: el.getAttribute('aria-pressed'), expanded: el.getAttribute('aria-expanded'),
    disabled: !!el.disabled, required: !!el.required || el.getAttribute('aria-required') === 'true',
    options: [...new Set(opts.filter(Boolean))].slice(0, 60),
    text: clean(el.innerText || el.textContent).slice(0, 200),
    html: (el.outerHTML || '').slice(0, 400),
    parent_text: clean(el.parentElement ? el.parentElement.innerText : '').slice(0, 400),
  };
}"""


_INSPECT_PAGE_JS = r"""() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'; };
  const labelsFor = (el) => {
    const out = [];
    if (el.labels) for (const l of el.labels) { const t = clean(l.innerText || l.textContent); if (t) out.push(t); }
    const al = el.getAttribute('aria-label'); if (al) out.push(clean(al));
    const lb = el.getAttribute('aria-labelledby'); if (lb) for (const id of lb.split(/\s+/)) { const n = document.getElementById(id); if (n) out.push(clean(n.innerText || n.textContent)); }
    const ph = el.getAttribute('placeholder'); if (ph) out.push('placeholder: ' + clean(ph));
    return [...new Set(out.filter(Boolean))].slice(0, 5);
  };
  const contextFor = (el) => {
    const parts = [];
    let cur = el;
    for (let i = 0; i < 5 && cur; i++) {
      const parent = cur.parentElement; if (!parent) break;
      for (const sib of [...parent.children].reverse()) {
        if (sib === cur || sib.contains(cur)) continue;
        const tag = sib.tagName; const role = sib.getAttribute('role');
        if (['INPUT','SELECT','TEXTAREA'].includes(tag) || ['combobox','textbox','checkbox','radio'].includes(role)) break;
        const t = clean(sib.innerText || sib.textContent);
        if (t && t.length < 280) { parts.unshift(t); break; }
      }
      if (parts.length) break;
      cur = parent;
      if (cur.tagName === 'FORM' || cur.tagName === 'BODY') break;
    }
    const legend = el.closest('fieldset')?.querySelector('legend');
    if (legend) parts.unshift(clean(legend.innerText || legend.textContent));
    return parts.join(' | ').slice(0, 350);
  };
  const controls = [];
  const els = [...document.querySelectorAll('input, select, textarea, button, [role=combobox], [role=radio], [role=checkbox], [role=button], [role=group], [role=tab], [contenteditable=true]')];
  for (const el of els) {
    const tag = el.tagName.toLowerCase(); const type = el.getAttribute('type') || '';
    if (tag === 'input' && type === 'hidden') continue;
    if (tag === 'input' && type === 'file') {
      controls.push({ tag, type, role: el.getAttribute('role') || '', name: el.getAttribute('name') || el.id || '', labels: labelsFor(el), context: contextFor(el), visible: visible(el), html: (el.outerHTML || '').slice(0, 220) });
      continue;
    }
    if (el.getAttribute('role') === 'group' || tag === 'fieldset') {
      const buttons = [...el.querySelectorAll('button, [role=button], [role=radio], [role=checkbox]')].slice(0, 12).map(b => ({ text: clean(b.innerText || b.textContent).slice(0, 80), role: b.getAttribute('role') || b.tagName.toLowerCase(), pressed: b.getAttribute('aria-pressed'), checked: b.checked === undefined ? null : b.checked }));
      const hidden = [...el.querySelectorAll('input[type=checkbox], input[type=hidden]')].slice(0, 6).map(i => ({ type: i.type, name: i.name || i.id, checked: i.checked, html: (i.outerHTML || '').slice(0, 200) }));
      if (buttons.length || hidden.length) controls.push({ tag, role: el.getAttribute('role') || tag, labels: labelsFor(el), context: contextFor(el), group_buttons: buttons, hidden_inputs: hidden, html: (el.outerHTML || '').slice(0, 300) });
      continue;
    }
    const opts = [];
    if (tag === 'select') for (const o of el.options) opts.push(clean(o.textContent));
    for (const o of el.querySelectorAll('[role=option], option')) opts.push(clean(o.textContent));
    controls.push({
      tag, type, role: el.getAttribute('role') || '', name: el.getAttribute('name') || el.id || '',
      labels: labelsFor(el), context: contextFor(el), visible: visible(el), disabled: !!el.disabled,
      required: !!el.required || el.getAttribute('aria-required') === 'true',
      value: (['checkbox','radio'].includes(type) ? '' : clean(el.value || el.getAttribute('aria-valuetext') || '').slice(0, 160)),
      checked: el.checked === undefined ? null : el.checked,
      pressed: el.getAttribute('aria-pressed'), expanded: el.getAttribute('aria-expanded'),
      options: [...new Set(opts.filter(Boolean))].slice(0, 50),
      text: (tag === 'button' || el.getAttribute('role') === 'button') ? clean(el.innerText || el.textContent).slice(0, 120) : '',
      html: (el.outerHTML || '').slice(0, 220),
    });
    if (controls.length >= 140) break;
  }
  const hiddenInputs = [...document.querySelectorAll('input[type=hidden], input[tabindex="-1"]')].slice(0, 25).map(i => ({ type: i.type, name: i.name || i.id, value: i.type === 'file' ? '' : clean(i.value).slice(0, 80), checked: i.checked, html: (i.outerHTML || '').slice(0, 180) }));
  return { url: location.href, title: document.title, controls, hidden_inputs: hiddenInputs };
}"""
