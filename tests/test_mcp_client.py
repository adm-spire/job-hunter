from __future__ import annotations

import os

import pytest

from jobhunter.mcp_client import (
    playwright_connection,
    session_name,
    uses_browser_extension,
)


def test_default_connection_uses_extension_with_session_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JOBHUNTER_MCP_ARGS", raising=False)
    monkeypatch.delenv("JOBHUNTER_MCP_COMMAND", raising=False)
    monkeypatch.delenv("JOBHUNTER_SESSION_COLOR", raising=False)
    monkeypatch.setenv("JOBHUNTER_SESSION_NAME", "MyGroup")
    monkeypatch.setenv("PLAYWRIGHT_MCP_EXTENSION_TOKEN", "tok-123")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "should-not-leak")
    conn = playwright_connection()
    assert conn["transport"] == "stdio"
    assert conn["command"] == "npx"
    assert conn["args"][:2] == ["@playwright/mcp@latest", "--extension"]
    assert "--session-name" in conn["args"]
    assert conn["args"][conn["args"].index("--session-name") + 1] == "MyGroup"
    assert uses_browser_extension(conn) is True
    assert session_name() == "MyGroup"
    env = conn["env"]
    assert env["PLAYWRIGHT_MCP_EXTENSION_TOKEN"] == "tok-123"
    assert env["PATH"] == os.environ["PATH"]
    assert "DEEPSEEK_API_KEY" not in env


def test_session_color_and_resume_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JOBHUNTER_MCP_ARGS", raising=False)
    monkeypatch.setenv("JOBHUNTER_SESSION_NAME", "JobHunter")
    monkeypatch.setenv("JOBHUNTER_SESSION_COLOR", "blue")
    monkeypatch.setenv("JOBHUNTER_RESUME_SESSION", "1")
    monkeypatch.setenv("PLAYWRIGHT_MCP_EXTENSION_TOKEN", "tok")
    args = playwright_connection()["args"]
    assert args[args.index("--session-color") + 1] == "blue"
    assert "--resume-session" in args


def test_resume_session_requires_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JOBHUNTER_MCP_ARGS", raising=False)
    monkeypatch.setenv("JOBHUNTER_SESSION_NAME", "JobHunter")
    monkeypatch.delenv("PLAYWRIGHT_MCP_EXTENSION_TOKEN", raising=False)
    monkeypatch.setenv("JOBHUNTER_RESUME_SESSION", "1")
    assert "--resume-session" not in playwright_connection()["args"]


def test_mcp_args_override_skips_extension_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOBHUNTER_MCP_ARGS", "@playwright/mcp@latest --headless --isolated")
    conn = playwright_connection()
    assert conn["args"] == ["@playwright/mcp@latest", "--headless", "--isolated"]
    assert "env" not in conn
    assert uses_browser_extension(conn) is False


def test_playwright_connection_env_does_not_forward_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JOBHUNTER_MCP_ARGS", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    monkeypatch.setenv("PLAYWRIGHT_MCP_BACKGROUND", "1")
    env = playwright_connection()["env"]
    assert "DEEPSEEK_API_KEY" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert env["PLAYWRIGHT_MCP_BACKGROUND"] == "1"


class _DummyTool:
    def __init__(self, name: str):
        self.name = name
        self.calls: list[dict] = []

    async def ainvoke(self, args: dict) -> str:
        self.calls.append(args)
        return f"ok:{self.name}"


async def test_toolset_separates_llm_tools_from_executor_only_tools() -> None:
    from jobhunter.mcp_client import McpToolset

    snapshot = _DummyTool("browser_snapshot")
    click = _DummyTool("browser_click")
    upload = _DummyTool("browser_file_upload")
    evaluate = _DummyTool("browser_evaluate")
    toolset = McpToolset(
        [snapshot, click],
        ["browser_snapshot", "browser_click", "browser_file_upload", "browser_evaluate"],
        [click, upload, evaluate],
    )
    assert toolset.allowed_names == ["browser_snapshot"]
    assert await toolset.call("browser_snapshot") == "ok:browser_snapshot"
    with pytest.raises(PermissionError):
        await toolset.call("browser_click")
    assert await toolset.call_executor("browser_click", {"target": "e1"}) == "ok:browser_click"
    assert await toolset.call_executor("browser_file_upload", {"paths": ["x"]}) == "ok:browser_file_upload"
    assert (
        await toolset.call_executor("browser_evaluate", {"function": "() => 1"})
        == "ok:browser_evaluate"
    )
    navigate = _DummyTool("browser_navigate")
    toolset2 = McpToolset([snapshot], ["browser_snapshot", "browser_navigate"], [navigate])
    with pytest.raises(PermissionError):
        await toolset2.call_executor("browser_navigate")
