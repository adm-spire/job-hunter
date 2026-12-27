from __future__ import annotations

import json
from pathlib import Path

import pytest
from deepagents.middleware.filesystem import _check_fs_permission

from jobhunter import agent
from tests.fakes import FakeMcpTools, FinalTextModel


def test_missing_api_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    with pytest.raises(agent.MissingAPIKeyError, match="DEEPSEEK_API_KEY"):
        agent.load_model()


def test_load_model_uses_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-key")
    monkeypatch.setenv("JOBHUNTER_MODEL", "deepseek-chat")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    model = agent.load_model()
    assert model.model_name == "deepseek-chat"
    assert model.openai_api_key.get_secret_value() == "dummy-key"


def test_workspace_permissions_deny_secrets_and_writes() -> None:
    rules = agent.workspace_permissions()
    assert _check_fs_permission(rules, "read", "/data/sensitive.yaml") == "deny"
    assert _check_fs_permission(rules, "read", "/.env") == "deny"
    assert _check_fs_permission(rules, "read", "/.git/config") == "deny"
    assert _check_fs_permission(rules, "read", "/data/profile.yaml") == "allow"
    assert _check_fs_permission(rules, "write", "/data/profile.yaml") == "deny"


async def test_load_profile_tool_returns_full_context(workspace: Path) -> None:
    tools = agent.build_operator_tools(
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        workspace=workspace,
    )
    payload = json.loads(await tools["load_profile"].ainvoke({}))
    assert payload["profile"]["identity"]["email"] == "ada@example.com"
    assert payload["profile"]["education"][0]["school"] == "IIT Bombay"
    assert payload["answers"]["answers"][0]["question"] == "Why do you want to work here?"
    assert payload["resumes"][0]["path"] == "data/resumes/resume.pdf"
    assert Path(payload["resumes"][0]["absolute_path"]).is_file()
    assert "SENTINEL-SECRET-123" not in json.dumps(payload)
    assert payload["today"]


async def test_operator_agent_binds_all_raw_mcp_tools(workspace: Path) -> None:
    mcp = FakeMcpTools()
    model = FinalTextModel(text="ok")
    graph = agent.build_operator_agent(
        model=model,
        mcp_tools=mcp.playwright_tools(),
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
    )
    await graph.ainvoke(
        {"messages": [{"role": "user", "content": "hi"}]},
        config={"configurable": {"thread_id": "tools"}},
        version="v2",
    )
    bound = set(model.bound_tools[0])
    raw_names = {getattr(t, "name", "") for t in mcp.tools}
    assert raw_names <= bound
    assert {"load_profile", "ask_user", "remember_answer", "log_application"} <= bound
    # Every raw tool name is present unchanged (no regex/wrapper renaming/filtering).
    for name in raw_names:
        assert name in bound


def test_operator_prompt_has_key_rules() -> None:
    prompt = agent.read_prompt("operator.md")
    assert "load_profile" in prompt
    assert "ask_user" in prompt
    assert "browser_snapshot" in prompt and "browser_file_upload" in prompt
    assert "Submit" in prompt and "Next" in prompt
    assert "consent" in prompt.lower()
    assert "passwords" in prompt.lower()
    assert "find every relevant field" in prompt or "explore" in prompt.lower()
    assert "read-only" in prompt.lower() or "approval" in prompt.lower()
