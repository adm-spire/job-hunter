from __future__ import annotations

from pathlib import Path

import pytest
from deepagents.middleware.filesystem import _check_fs_permission

from jobhunter import agent, policy
from tests.fakes import FakeHands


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
    assert _check_fs_permission(rules, "read", "/.venv/lib/python3.12/site-packages/x.py") == "deny"
    assert _check_fs_permission(rules, "read", "/data/profile.yaml") == "allow"
    assert _check_fs_permission(rules, "write", "/data/profile.yaml") == "deny"
    assert _check_fs_permission(rules, "write", "/data/answers.yaml") == "deny"
    assert _check_fs_permission(rules, "write", "/.env") == "deny"


def test_mapper_permissions_deny_all_filesystem_access() -> None:
    rules = agent.mapper_permissions()
    for path in ["/data/profile.yaml", "/data/answers.yaml", "/data/sensitive.yaml", "/.env", "/skills/autofill/SKILL.md"]:
        assert _check_fs_permission(rules, "read", path) == "deny"
        assert _check_fs_permission(rules, "write", path) == "deny"


def test_agent_tools_have_no_blocked_tool_names(workspace: Path) -> None:
    tools = agent.build_tools(
        hands=FakeHands(),
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
    )
    expected = {
        "browser_snapshot",
        "load_profile_slice",
        "inspect_page",
        "probe_element",
        "open_control",
        "present_fill_plan",
        "remember_answer",
        "log_application",
    }
    assert set(tools) == expected
    spec = agent.build_field_mapper_spec(tools)
    assert spec["name"] == "field-mapper"
    assert spec["response_format"] is not None
    names = [t.name for t in tools.values()] + [t.name for t in spec["tools"]]
    for name in names:
        assert not policy.is_blocked_tool_name(name)
    assert "browser_snapshot" in [t.name for t in spec["tools"]]
    assert "load_profile_slice" in [t.name for t in spec["tools"]]
    # Fill tools are executed internally after HITL approval, not handed to the model.
    assert "browser_fill_form" not in names
    assert "browser_select_option" not in names


def test_prompts_and_skill_contain_guardrails() -> None:
    main_prompt = agent.read_prompt("main.md")
    mapper_prompt = agent.read_prompt("field_mapper.md")
    assert "present_fill_plan" in main_prompt
    assert "Never click" in main_prompt or "Never click" in agent.read_prompt("main.md")
    assert "sensitive" in mapper_prompt.lower()
    assert "file" in mapper_prompt.lower()
    skill = (Path(__file__).resolve().parents[1] / "skills" / "autofill" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "name: autofill" in skill
    assert "Never click" in skill
    assert "sensitive" in skill.lower()


async def test_profile_slice_fetches_snapshot_if_called_first(workspace: Path) -> None:
    import json

    from tests.fakes import LazyHands

    hands = LazyHands()
    assert hands.raw_snapshot == ""
    tools = agent.build_tools(
        hands=hands,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
    )
    raw = await tools["load_profile_slice"].ainvoke({})
    payload = json.loads(raw)
    assert hands.snapshots == 1
    assert "education" in payload["profile"]
    assert "experience" in payload["profile"]
    assert "defaults" in payload["profile"]
    assert payload["profile"]["identity"]["email"] == "ada@example.com"


def test_mapper_prompt_allows_traceable_conversions() -> None:
    prompt = agent.read_prompt("field_mapper.md")
    assert "90 days" in prompt and "3 months" in prompt
    assert "10 LPA" in prompt and "1000000" in prompt
    assert "Bachelor" in prompt
    assert "today" in prompt
    assert "never invent" in prompt.lower() or "never use reasoning to" in prompt.lower() or "inventing facts" in prompt.lower()


def test_mapper_prompt_covers_eeo_marketing_and_resume_uploads() -> None:
    prompt = agent.read_prompt("field_mapper.md")
    assert "profile.defaults.eeo_preference" in prompt
    assert "Prefer not to say" in prompt
    assert "profile.defaults.marketing_opt_in" in prompt
    assert "default_resume_available" in prompt
    assert "fixed_answers" in prompt
    assert 'kind`: `"file"' in prompt or 'kind: "file"' in prompt or '"file"' in prompt


def test_subagent_specs_for_explorer_mapper_and_interpreter(workspace: Path) -> None:
    from jobhunter.schemas import ExplorationReport, FillPlan

    tools = agent.build_tools(
        hands=FakeHands(),
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        workspace=workspace,
    )
    explorer = agent.build_page_explorer_spec(tools)
    assert explorer["name"] == "page-explorer"
    assert explorer["response_format"] is ExplorationReport
    assert {t.name for t in explorer["tools"]} == {
        "browser_snapshot",
        "inspect_page",
        "probe_element",
        "open_control",
    }
    mapper = agent.build_field_mapper_spec(tools)
    assert "inspect_page" in {t.name for t in mapper["tools"]}
    interpreter = agent.build_answer_interpreter_spec(tools)
    assert interpreter["name"] == "answer-interpreter"
    assert interpreter["response_format"] is FillPlan
    assert {t.name for t in interpreter["tools"]} == {
        "browser_snapshot",
        "inspect_page",
        "load_profile_slice",
    }
    for spec in (explorer, mapper, interpreter):
        names = [t.name for t in spec["tools"]]
        assert not any(policy.is_blocked_tool_name(n) for n in names)
        permissions = spec["permissions"]
        from deepagents.middleware.filesystem import _check_fs_permission

        assert _check_fs_permission(permissions, "read", "/data/sensitive.yaml") == "deny"


def test_prompts_cover_explorer_replies_and_country_code() -> None:
    explorer = agent.read_prompt("page_explorer.md")
    interpreter = agent.read_prompt("answer_interpreter.md")
    main = agent.read_prompt("main.md")
    mapper = agent.read_prompt("field_mapper.md")
    assert "ExaminationReport" not in explorer and "ExplorationReport" in explorer
    assert "inspect_page" in explorer and "probe_element" in explorer and "open_control" in explorer
    assert "answers" in interpreter.lower() and "actions" in interpreter
    assert "answer-interpreter" in interpreter or "answer-interpreter" in main
    assert "page-explorer" in main and "ExplorationReport" in main
    assert "+91" in mapper and "phone_country_code" in mapper
    assert "actions" in mapper
