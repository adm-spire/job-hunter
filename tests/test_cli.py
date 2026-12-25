from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

import jobhunter.cli as cli
from jobhunter.cli import app
from jobhunter.mcp_client import McpError
from jobhunter.profile import load_answers

runner = CliRunner()


def test_profile_check_valid(workspace: Path) -> None:
    result = runner.invoke(
        app, ["profile", "check", "--data-dir", str(workspace / "data")]
    )
    assert result.exit_code == 0, result.output
    assert "Profile OK" in result.output
    assert "Ada" in result.output
    assert "All core fields are filled" in result.output


def test_profile_check_missing_profile(tmp_path: Path) -> None:
    result = runner.invoke(app, ["profile", "check", "--data-dir", str(tmp_path / "missing")])
    assert result.exit_code == 1
    assert "File not found" in result.output


def test_profile_check_invalid_profile(workspace: Path) -> None:
    (workspace / "data" / "profile.yaml").write_text("identity: [bad]\n", encoding="utf-8")
    result = runner.invoke(
        app, ["profile", "check", "--data-dir", str(workspace / "data")]
    )
    assert result.exit_code == 1
    assert "Invalid profile" in result.output


def test_answers_add_cli(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(workspace)
    result = runner.invoke(app, ["answers", "add", "Notice period?", "30 days"])
    assert result.exit_code == 0, result.output
    assert "Saved fixed answer" in result.output
    assert load_answers(workspace / "data" / "answers.yaml").answers[-1].answer == "30 days"

    result = runner.invoke(
        app, ["answers", "add", "Notice period?", "60 days", "--mode", "draft"]
    )
    assert result.exit_code == 0, result.output
    answers = load_answers(workspace / "data" / "answers.yaml")
    assert len([a for a in answers.answers if a.question == "Notice period?"]) == 1
    assert answers.answers[-1].mode == "draft"


def test_answers_add_invalid_mode(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(workspace)
    result = runner.invoke(app, ["answers", "add", "Q?", "A", "--mode", "nonsense"])
    assert result.exit_code == 1
    assert "mode must be" in result.output


def test_fill_without_api_key_fails_before_browser(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")

    def fail_if_called(connection=None):
        raise AssertionError("browser should not start without an API key")

    monkeypatch.setattr(cli, "open_playwright_session", fail_if_called)
    result = runner.invoke(app, ["fill"])
    assert result.exit_code == 1
    assert "DEEPSEEK_API_KEY is not set" in result.output


def test_fill_invalid_profile_fails_before_browser(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(workspace)
    (workspace / "data" / "profile.yaml").write_text("identity: [bad]\n", encoding="utf-8")
    result = runner.invoke(app, ["fill"])
    assert result.exit_code == 1
    assert "Invalid profile" in result.output


def test_snapshot_reports_mcp_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(connection=None):
        raise McpError("Bridge not available")

    monkeypatch.setattr(cli, "open_playwright_session", boom)
    result = runner.invoke(app, ["snapshot"])
    assert result.exit_code == 1
    assert "Bridge not available" in result.output


def test_profile_check_warns_on_missing_resume(workspace: Path) -> None:
    profile_path = workspace / "data" / "profile.yaml"
    text = profile_path.read_text(encoding="utf-8")
    text = text.replace("resume.pdf", "does-not-exist.pdf")
    profile_path.write_text(text, encoding="utf-8")
    result = runner.invoke(
        app, ["profile", "check", "--data-dir", str(workspace / "data")]
    )
    assert result.exit_code == 0, result.output
    assert "Resume path warnings" in result.output
    assert "does-not-exist.pdf" in result.output


class _FakeCM:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *args):
        return False


def test_attach_command_shows_attached_page(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.fakes import FakeHands

    monkeypatch.setattr(cli, "open_playwright_session", lambda: _FakeCM())
    monkeypatch.setattr(cli, "BrowserHands", lambda toolset: FakeHands())
    result = runner.invoke(app, ["attach"])
    assert result.exit_code == 0, result.output
    assert "Playwright Extension tab picker" in result.output
    assert "Attached to tab" in result.output
    assert "Software Engineer - Application" in result.output
    assert "Fillable fields: 19" in result.output
    assert "JobHunter" in result.output


def test_attach_command_guides_on_blank_page(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.fakes import FakeHands

    blank = "### Page\n- Page URL: about:blank\n- Page Title: \n### Snapshot r1\n```yaml\n\n```\n"
    monkeypatch.setattr(cli, "open_playwright_session", lambda: _FakeCM())
    monkeypatch.setattr(cli, "BrowserHands", lambda toolset: FakeHands(raw_snapshot=blank))
    result = runner.invoke(app, ["attach"])
    assert result.exit_code == 1
    assert "Not attached to a form" in result.output
    assert "No usable job form page detected" in result.output
    assert "JobHunter" in result.output
