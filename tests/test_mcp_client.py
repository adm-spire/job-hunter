from __future__ import annotations

import os

import pytest

from jobhunter.mcp_client import (
    McpError,
    PlaywrightTools,
    extract_text,
    playwright_connection,
    session_name,
    uses_browser_extension,
)
from tests.fakes import FakeMcpTools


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


def test_mcp_args_override(monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_extract_text_variants() -> None:
    assert extract_text("hello") == "hello"
    assert extract_text([{"type": "text", "text": "a"}, {"text": "b"}]) == "a\nb"
    assert extract_text({"text": "c"}) == "c"


async def test_playwright_tools_exposes_all_raw_tools_unfiltered() -> None:
    mcp = FakeMcpTools()
    tools = mcp.playwright_tools()
    assert isinstance(tools, PlaywrightTools)
    names = {getattr(t, "name", "") for t in tools.list_tools()}
    assert names == set(tools.available_names)
    assert {"browser_click", "browser_run_code_unsafe", "browser_navigate", "browser_file_upload"} <= names
    result = await tools.call("browser_click", {"target": "e1"})
    assert "browser_click" in result
    assert mcp.calls[0][0] == "browser_click"
    assert mcp.calls[0][1]["target"] == "e1"
    with pytest.raises(McpError, match="not available"):
        await tools.call("does_not_exist", {})
