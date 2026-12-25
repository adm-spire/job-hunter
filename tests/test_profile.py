from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from jobhunter.schemas import ResumeDocument
from jobhunter.profile import (
    ProfileError,
    add_answer,
    add_portal_note,
    append_application_log,
    filter_profile_for_mapping,
    load_answers,
    load_profile,
    missing_core_fields,
    resume_path_issues,
)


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


def test_filter_profile_for_contact_only_page(workspace: Path) -> None:
    profile = load_profile(workspace / "data" / "profile.yaml")
    answers = load_answers(workspace / "data" / "answers.yaml")
    payload = filter_profile_for_mapping(
        profile, answers, "First Name\nEmail\nPhone\nGitHub Profile"
    )
    assert payload["today"] == date.today().isoformat()
    assert list(payload["profile"].keys()) == ["identity"]
    assert payload["profile"]["identity"]["email"] == "ada@example.com"
    assert "education" not in payload["profile"]
    # fixed answers only; drafts and portal notes for other portals are omitted
    assert payload["fixed_answers"] == [
        {"question": "Why do you want to work here?", "answer": "Excited about the mission."}
    ]
    assert "portal_notes" not in payload


def test_filter_profile_sections_by_keywords(workspace: Path) -> None:
    profile = load_profile(workspace / "data" / "profile.yaml")
    answers = load_answers(workspace / "data" / "answers.yaml")
    snapshot = (
        "Page URL: https://www.naukri.com/apply\n"
        "University Degree GPA\n"
        "Work Authorization Sponsorship\n"
        "Company Job Title Experience\n"
    )
    payload = filter_profile_for_mapping(profile, answers, snapshot)
    sections = set(payload["profile"].keys())
    assert {"identity", "education", "experience", "defaults"} <= sections
    assert "projects" not in sections
    assert payload["portal_notes"] == [
        {"portal": "naukri", "note": "Company-apply opens in a new tab."}
    ]


def test_filter_profile_never_reads_sensitive_or_documents(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sensitive = workspace / "data" / "sensitive.yaml"
    original_read_text = Path.read_text

    def guarded_read_text(self: Path, *args, **kwargs):
        if self.resolve() == sensitive.resolve():
            raise AssertionError("sensitive.yaml was read!")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded_read_text)

    profile = load_profile(workspace / "data" / "profile.yaml")
    answers = load_answers(workspace / "data" / "answers.yaml")
    payload = filter_profile_for_mapping(
        profile,
        answers,
        "Resume University Degree Company Work Authorization",
    )
    serialised = json.dumps(payload)
    assert "SENTINEL-SECRET-123" not in serialised
    assert "documents" not in payload["profile"]
    # Only resume names/tags/availability metadata goes to the mapper, never paths.
    assert "data/resumes/resume.pdf" not in serialised
    assert payload["documents"]["default_resume_available"] is True
    assert payload["documents"]["default_resume_name"] == "resume.pdf"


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
    add_portal_note(path, "naukri", "Workday-style widgets need manual pick")
    add_portal_note(path, "naukri", "Workday-style widgets need manual pick")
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


def test_answers_yaml_roundtrip_preserves_note_format(tmp_path: Path) -> None:
    path = tmp_path / "answers.yaml"
    path.write_text(
        yaml.safe_dump({"answers": [], "portal_notes": [{"portal": "indeed", "note": "x"}]}),
        encoding="utf-8",
    )
    assert load_answers(path).portal_notes[0].portal == "indeed"


def test_resume_path_issues(workspace: Path) -> None:
    profile = load_profile(workspace / "data" / "profile.yaml")
    assert resume_path_issues(profile, workspace) == []

    profile.documents.default_resume = "data/resumes/missing.pdf"
    profile.documents.resumes = [
        ResumeDocument(name="Outside", path="/tmp/outside.pdf", tags=[]),
        ResumeDocument(name="No path", path="", tags=[]),
    ]
    issues = resume_path_issues(profile, workspace)
    assert any("not found" in issue and "missing.pdf" in issue for issue in issues)
    assert any("outside the workspace" in issue for issue in issues)
    assert any("no path set" in issue for issue in issues)


def test_resume_path_issues_hints_missing_leading_slash(workspace: Path) -> None:
    outside = workspace.parent / (workspace.name + "-resume.pdf")
    outside.write_bytes(b"%PDF")
    try:
        raw = str(outside).lstrip("/")  # looks absolute but lacks the leading slash
        profile = load_profile(workspace / "data" / "profile.yaml")
        profile.documents.default_resume = None
        profile.documents.resumes = [
            ResumeDocument(name="Test", path=raw, tags=[])
        ]
        issues = resume_path_issues(profile, workspace)
        assert any("not found" in issue for issue in issues)
        assert any("leading '/'" in issue for issue in issues)
    finally:
        outside.unlink(missing_ok=True)


def test_resolve_resume_path_aliases_and_errors(workspace: Path) -> None:
    from jobhunter.profile import resolve_resume_path
    from jobhunter.schemas import ResumeDocument

    profile = load_profile(workspace / "data" / "profile.yaml")
    path, err = resolve_resume_path(profile, workspace, "default_resume")
    assert err == "" and path == (workspace / "data" / "resumes" / "resume.pdf").resolve()
    path2, err2 = resolve_resume_path(profile, workspace, "")
    assert err2 == "" and path2 == path

    profile.documents.resumes = [
        ResumeDocument(name="Backend", path="data/resumes/resume.pdf", tags=["backend"])
    ]
    path3, err3 = resolve_resume_path(profile, workspace, "backend")
    assert err3 == "" and path3 == path
    path4, err4 = resolve_resume_path(profile, workspace, "Missing")
    assert path4 is None and "not configured" in err4

    profile.documents.default_resume = "/etc/passwd"
    profile.documents.resumes = []
    bad, bad_err = resolve_resume_path(profile, workspace, "default_resume")
    assert bad is None and "No valid resume" in bad_err
