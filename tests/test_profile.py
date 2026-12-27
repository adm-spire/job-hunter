from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from jobhunter.profile import (
    ProfileError,
    add_answer,
    add_portal_note,
    append_application_log,
    available_resume_files,
    load_answers,
    load_profile,
    missing_core_fields,
    profile_context_payload,
    resume_path_issues,
)
from jobhunter.schemas import ResumeDocument


def test_load_profile_and_answers(workspace: Path) -> None:
    profile = load_profile(workspace / "data" / "profile.yaml")
    answers = load_answers(workspace / "data" / "answers.yaml")
    assert profile.identity.first_name == "Ada"
    assert profile.education[0].school == "IIT Bombay"
    assert answers.answers[0].question == "Why do you want to work here?"
    assert answers.portal_notes[0].portal == "naukri"


def test_missing_or_invalid_profile_raises(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="File not found"):
        load_profile(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("identity: [not, a, mapping]\n", encoding="utf-8")
    with pytest.raises(ProfileError, match="Invalid profile"):
        load_profile(bad)
    broken = tmp_path / "broken.yaml"
    broken.write_text("identity: [unclosed\n", encoding="utf-8")
    with pytest.raises(ProfileError, match="Invalid YAML"):
        load_profile(broken)


def test_missing_answers_returns_empty(tmp_path: Path) -> None:
    answers = load_answers(tmp_path / "answers.yaml")
    assert answers.answers == []
    assert answers.portal_notes == []


def test_profile_context_payload_contains_full_profile_and_resumes(workspace: Path) -> None:
    profile = load_profile(workspace / "data" / "profile.yaml")
    answers = load_answers(workspace / "data" / "answers.yaml")
    payload = profile_context_payload(profile, answers, workspace)
    assert payload["today"] == date.today().isoformat()
    assert payload["profile"]["identity"]["email"] == "ada@example.com"
    assert payload["profile"]["education"][0]["school"] == "IIT Bombay"
    assert payload["profile"]["experience"][0]["company"] == "Example Corp"
    assert payload["profile"]["defaults"]["phone_country_code"] == "+91"
    assert payload["answers"]["answers"][0]["answer"] == "Excited about the mission."
    resumes = payload["resumes"]
    assert resumes[0]["name"] == "default_resume"
    assert resumes[0]["default"] is True
    assert resumes[0]["path"] == "data/resumes/resume.pdf"
    assert Path(resumes[0]["absolute_path"]).is_file()
    assert "SENTINEL-SECRET-123" not in json.dumps(payload)


def test_available_resume_files_only_inside_workspace(workspace: Path) -> None:
    profile = load_profile(workspace / "data" / "profile.yaml")
    profile.documents.resumes = [
        ResumeDocument(name="Backend", path="data/resumes/resume.pdf", tags=["backend"]),
        ResumeDocument(name="Outside", path="/etc/passwd", tags=[]),
        ResumeDocument(name="Missing", path="data/resumes/nope.pdf", tags=[]),
    ]
    files = available_resume_files(profile, workspace)
    names = [f["name"] for f in files]
    assert "default_resume" in names
    assert "Backend" in names
    assert "Outside" not in names and "Missing" not in names


def test_add_answer_creates_and_updates(tmp_path: Path) -> None:
    path = tmp_path / "answers.yaml"
    entry = add_answer(path, "Notice period?", "30 days")
    assert entry.mode == "fixed"
    assert load_answers(path).answers[0].answer == "30 days"
    add_answer(path, "notice period?", "60 days", mode="draft")
    answers = load_answers(path)
    assert len(answers.answers) == 1
    assert answers.answers[0].answer == "60 days"
    assert answers.answers[0].mode == "draft"
    with pytest.raises(ProfileError):
        add_answer(path, "   ", "x")
    with pytest.raises(ProfileError):
        add_answer(path, "Q", "A", mode="bad")


def test_add_portal_note(tmp_path: Path) -> None:
    path = tmp_path / "answers.yaml"
    add_portal_note(path, "naukri", "note one")
    add_portal_note(path, "naukri", "note one")
    assert len(load_answers(path).portal_notes) == 1


def test_append_application_log(tmp_path: Path) -> None:
    path = tmp_path / "applications.md"
    line = append_application_log(path, company="Acme", role="SWE", url="https://acme.test")
    assert "Acme" in line and "SWE" in line and "filled" in line
    append_application_log(path, company="Beta", role="Dev")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Applications")
    assert text.count("\n- ") == 2


def test_missing_core_fields(workspace: Path) -> None:
    profile = load_profile(workspace / "data" / "profile.yaml")
    profile.identity.phone = None
    profile.identity.last_name = ""
    missing = missing_core_fields(profile)
    assert "identity.phone" in missing
    assert "identity.last_name" in missing
    assert "identity.email" not in missing


def test_resume_path_issues(workspace: Path) -> None:
    profile = load_profile(workspace / "data" / "profile.yaml")
    assert resume_path_issues(profile, workspace) == []
    profile.documents.default_resume = "data/resumes/missing.pdf"
    issues = resume_path_issues(profile, workspace)
    assert any("not found" in issue for issue in issues)


def test_resume_path_issues_hints_missing_leading_slash(workspace: Path) -> None:
    outside = workspace.parent / (workspace.name + "-resume.pdf")
    outside.write_bytes(b"%PDF")
    try:
        raw = str(outside).lstrip("/")
        profile = load_profile(workspace / "data" / "profile.yaml")
        profile.documents.default_resume = None
        profile.documents.resumes = [ResumeDocument(name="Test", path=raw, tags=[])]
        issues = resume_path_issues(profile, workspace)
        assert any("not found" in issue for issue in issues)
        assert any("leading '/'" in issue for issue in issues)
    finally:
        outside.unlink(missing_ok=True)
