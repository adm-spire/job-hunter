from __future__ import annotations

from pathlib import Path

from jobhunter.profile import load_answers, load_profile
from jobhunter.runner_client import prepare_run_workspace


def test_prepare_run_workspace_writes_profile_answers_and_resumes(tmp_path: Path) -> None:
    r1 = tmp_path / "downloads" / "ai.pdf"
    r2 = tmp_path / "downloads" / "ml.pdf"
    r1.parent.mkdir(parents=True)
    r1.write_bytes(b"%PDF ai")
    r2.write_bytes(b"%PDF ml")
    run_dir = tmp_path / ".jobhunter_runs" / "run1"
    profile_path, answers_path = prepare_run_workspace(
        run_dir=run_dir,
        profile={
            "identity": {"first_name": "Ada", "email": "ada@example.com"},
            "documents": {"default_resume": "old/path.pdf", "resumes": [{"name": "Old", "path": "old.pdf"}]},
        },
        answers={"answers": [{"question": "Notice?", "mode": "fixed", "answer": "3 months"}], "portal_notes": []},
        resumes=[
            {"id": "r1", "name": "AI Engineer", "filename": "ai.pdf", "is_default": True, "tags": ["ai"]},
            {"id": "r2", "name": "ML", "filename": "ml.pdf", "is_default": False, "tags": []},
        ],
        downloaded_files={"r1": r1, "r2": r2},
    )
    profile = load_profile(profile_path)
    answers = load_answers(answers_path)
    assert profile.identity.first_name == "Ada"
    assert profile.documents.default_resume == str(r1.resolve())
    paths = [d.path for d in profile.documents.resumes]
    assert paths == [str(r1.resolve()), str(r2.resolve())]
    assert [d.name for d in profile.documents.resumes] == ["AI Engineer", "ML"]
    assert answers.answers[0].answer == "3 months"
    assert profile_path.read_text(encoding="utf-8").find("old/path.pdf") == -1
