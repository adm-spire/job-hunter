from __future__ import annotations

import pytest
from pydantic import ValidationError

from jobhunter.schemas import (
    FieldCheck,
    FieldMapping,
    FillPlan,
    Profile,
    Question,
    Skipped,
    VerificationReport,
)


def test_fill_plan_roundtrip() -> None:
    plan = FillPlan(
        fill=[
            FieldMapping(
                ref="e20",
                kind="text",
                value="Ada",
                confidence=0.98,
                source="profile.identity.first_name",
            ),
            FieldMapping(
                ref="e26",
                kind="select",
                value="India",
                option_label="India",
                confidence=0.9,
                source="profile.identity.address.country",
            ),
        ],
        questions=[Question(ref="e33", label="DOB", question="DOB?", why="sensitive")],
        skipped=[Skipped(ref=None, label="Resume", reason="Manual file upload")],
    )
    dumped = plan.model_dump_json()
    restored = FillPlan.model_validate_json(dumped)
    assert restored == plan


@pytest.mark.parametrize(
    "kwargs",
    [
        {"ref": "e1", "kind": "text", "value": "x", "confidence": 1.5, "source": "s"},
        {"ref": "e1", "kind": "text", "value": "x", "confidence": -0.1, "source": "s"},
        {"ref": "e1", "kind": "banana", "value": "x", "confidence": 0.5, "source": "s"},
        {"ref": "e1", "kind": "text", "value": "x", "confidence": 0.5},
        {"kind": "text", "value": "x", "confidence": 0.5, "source": "s"},
    ],
)
def test_field_mapping_validation(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        FieldMapping(**kwargs)


def test_question_why_validation() -> None:
    with pytest.raises(ValidationError):
        Question(question="x", why="other")


def test_fill_plan_defaults() -> None:
    plan = FillPlan()
    assert plan.fill == [] and plan.questions == [] and plan.skipped == []
    assert FillPlan.model_validate({"fill": []}).fill == []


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
            },
            "documents": {"default_resume": None, "resumes": []},
        }
    )
    assert profile.identity.first_name is None
    assert profile.defaults.salary_expectation.amount is None


def test_verification_report_counts() -> None:
    report = VerificationReport(
        checks=[
            FieldCheck(ref="e1", status="verified"),
            FieldCheck(ref="e2", status="mismatch"),
            FieldCheck(ref="e3", status="missing"),
        ]
    )
    assert report.verified_count == 1
    assert report.problem_count == 2
