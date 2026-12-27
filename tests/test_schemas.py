from __future__ import annotations

import pytest
from pydantic import ValidationError

from jobhunter.schemas import Profile


def test_profile_allows_blank_yaml_values() -> None:
    profile = Profile.model_validate(
        {
            "identity": {
                "first_name": None,
                "last_name": None,
                "email": None,
                "phone": None,
                "address": {"line1": "", "line2": None, "city": None},
                "links": {"github": "", "linkedin": None, "portfolio": None},
            },
            "education": [],
            "experience": [],
            "skills": [],
            "defaults": {
                "work_authorization": None,
                "requires_sponsorship": None,
                "notice_period": None,
                "earliest_start": None,
                "salary_expectation": {"amount": None, "currency": "", "period": ""},
                "willing_to_relocate": None,
                "marketing_opt_in": False,
                "eeo_preference": "Prefer not to say",
                "phone_country_code": "+91",
            },
            "documents": {"default_resume": None, "resumes": []},
        }
    )
    assert profile.identity.first_name is None
    assert profile.defaults.phone_country_code == "+91"
    assert profile.defaults.eeo_preference == "Prefer not to say"


def test_profile_normalises_skill_dicts_and_numeric_phone() -> None:
    profile = Profile.model_validate(
        {
            "identity": {"phone": 9000000000},
            "skills": [{"name": "Python"}, "SQL"],
            "languages": ["English", {"name": "Hindi"}],
        }
    )
    assert profile.identity.phone == "9000000000"
    assert profile.skills == ["Python", "SQL"]
    assert [lang.name for lang in profile.languages] == ["English", "Hindi"]


def test_profile_invalid_type_rejected() -> None:
    with pytest.raises(ValidationError):
        Profile.model_validate({"education": "not-a-list"})
