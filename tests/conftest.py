from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from tests.fakes import FIXTURES, REPO_ROOT


@pytest.fixture
def snapshot_text() -> str:
    return (FIXTURES / "snapshot_form.txt").read_text(encoding="utf-8")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    (data / "profile.yaml").write_text(
        yaml.safe_dump(
            {
                "identity": {
                    "first_name": "Ada",
                    "last_name": "Lovelace",
                    "email": "ada@example.com",
                    "phone": "+91 90000 00000",
                    "address": {"city": "Pune", "country": "India"},
                    "links": {
                        "github": "https://github.com/ada",
                        "linkedin": "https://linkedin.com/in/ada",
                        "portfolio": "https://ada.example.com",
                    },
                },
                "education": [
                    {
                        "school": "IIT Bombay",
                        "degree": "Bachelor's",
                        "major": "Computer Science",
                        "start": "08/2021",
                        "end": "05/2025",
                    }
                ],
                "experience": [
                    {
                        "company": "Example Corp",
                        "title": "Software Engineer",
                        "start": "06/2025",
                        "current": True,
                        "highlights": ["Built things"],
                    }
                ],
                "skills": ["Python", "TypeScript"],
                "defaults": {
                    "work_authorization": "Yes, authorized",
                    "requires_sponsorship": False,
                    "willing_to_relocate": True,
                    "marketing_opt_in": False,
                    "eeo_preference": "Prefer not to say",
                    "phone_country_code": "+91",
                },
                "documents": {"default_resume": "data/resumes/resume.pdf", "resumes": []},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (data / "answers.yaml").write_text(
        yaml.safe_dump(
            {
                "answers": [
                    {"question": "Why do you want to work here?", "mode": "fixed", "answer": "Excited about the mission."},
                    {"question": "Describe a hard bug.", "mode": "draft", "answer": "Draft only."},
                ],
                "portal_notes": [{"portal": "naukri", "note": "Company-apply opens in a new tab."}],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (data / "sensitive.yaml").write_text(
        "ssn: SENTINEL-SECRET-123\ndate_of_birth: 1990-01-01\n", encoding="utf-8"
    )
    (data / "applications.md").write_text("# Applications\n\n", encoding="utf-8")
    (data / "resumes").mkdir()
    (data / "resumes" / "resume.pdf").write_bytes(b"%PDF-1.4\n")
    skills_src = REPO_ROOT / "skills"
    if skills_src.exists():
        shutil.copytree(skills_src, tmp_path / "skills")
    return tmp_path
