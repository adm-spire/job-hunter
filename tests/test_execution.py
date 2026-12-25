from __future__ import annotations

from jobhunter import policy
from jobhunter.execution import execute_and_verify, execute_plan, verify_plan
from jobhunter.schemas import FieldMapping, FillPlan
from tests.fakes import FakeHands


def _exec_plan() -> FillPlan:
    return FillPlan(
        fill=[
            FieldMapping(ref="e20", kind="text", value="Ada", confidence=0.99, source="profile.identity.first_name"),
            FieldMapping(ref="e22", kind="text", value="ada@example.com", confidence=0.95, source="profile.identity.email"),
            FieldMapping(ref="e26", kind="select", option_label="India", value="India", confidence=0.9, source="profile.identity.address.country"),
            FieldMapping(ref="e29", kind="radio", value=True, confidence=0.9, source="profile.defaults.work_authorization"),
            FieldMapping(ref="e32", kind="checkbox", value=True, confidence=0.9, source="profile.defaults.willing_to_relocate"),
            FieldMapping(ref="e38", kind="select", option_label="Bachelor's", value="Bachelor's", confidence=0.9, source="profile.education[0].degree"),
        ]
    )


async def test_execute_and_verify_success(snapshot_text: str) -> None:
    hands = FakeHands()
    await hands.snapshot()
    plan = policy.sanitize_plan(_exec_plan(), hands.raw_snapshot)
    report = await execute_and_verify(plan, hands)

    assert report.checks and all(check.status == "verified" for check in report.checks)
    assert report.verified_count == 6
    assert report.still_required == []
    assert report.fill_errors == []
    assert report.page_errors == []

    # text/radio/checkbox are batched into browser_fill_form
    by_target = {field["target"]: field for field in hands.filled}
    assert by_target["e20"]["type"] == "textbox" and by_target["e20"]["value"] == "Ada"
    assert by_target["e29"]["type"] == "radio" and by_target["e29"]["value"] == "true"
    assert by_target["e32"]["type"] == "checkbox" and by_target["e32"]["value"] == "true"
    # selects use browser_select_option
    assert hands.selected == [("e26", ["India"]), ("e38", ["Bachelor's"])]
    assert hands.last_plan == plan
    assert hands.last_report == report


async def test_execute_falls_back_to_per_field_after_batch_error(snapshot_text: str) -> None:
    hands = FakeHands(fail_batch=True)
    await hands.snapshot()
    plan = FillPlan(
        fill=[
            FieldMapping(ref="e20", kind="text", value="Ada", confidence=0.99, source="profile.identity.first_name"),
            FieldMapping(ref="e21", kind="text", value="Lovelace", confidence=0.99, source="profile.identity.last_name"),
        ]
    )
    errors = await execute_plan(plan, hands)
    assert errors == []
    assert {field["target"] for field in hands.filled} == {"e20", "e21"}


async def test_execute_uploads_resume_file(workspace, snapshot_text: str) -> None:
    hands = FakeHands()
    await hands.snapshot()
    plan = FillPlan(
        fill=[
            FieldMapping(
                ref="e47",
                kind="file",
                value="data/resumes/resume.pdf",
                confidence=0.95,
                source="profile.documents.default_resume",
            )
        ]
    )
    errors = await execute_plan(plan, hands, workspace=workspace)
    assert errors == []
    assert hands.uploaded == [("e47", (workspace / "data" / "resumes" / "resume.pdf").resolve())]
    assert hands.filled == []


async def test_execute_file_upload_errors(workspace, snapshot_text: str) -> None:
    hands = FakeHands()
    await hands.snapshot()
    missing = FillPlan(
        fill=[FieldMapping(ref="e47", kind="file", value="data/resumes/nope.pdf", confidence=0.9, source="s")]
    )
    errors = await execute_plan(missing, hands, workspace=workspace)
    assert any("file not found" in error for error in errors)
    outside = FillPlan(
        fill=[FieldMapping(ref="e47", kind="file", value="../outside.pdf", confidence=0.9, source="s")]
    )
    errors = await execute_plan(outside, hands, workspace=workspace)
    assert any("outside the workspace" in error for error in errors)


def test_verify_file_upload_verified_when_filename_appears() -> None:
    plan = FillPlan(
        fill=[
            FieldMapping(
                ref="e47",
                kind="file",
                value="data/resumes/example_resume.pdf",
                confidence=0.95,
                source="profile.documents.default_resume",
            )
        ]
    )
    fresh = (
        "### Snapshot r2\n```yaml\n- main:\n"
        '  - button "Resume*" [ref=e47]\n'
        '  - text: "example_resume.pdf"\n'
        "```\n"
    )
    report = verify_plan(plan, fresh)
    assert report.checks[0].kind == "file"
    assert report.checks[0].status == "verified"

    report_unverified = verify_plan(plan, "### Snapshot r2\n```yaml\n- main:\n```\n")
    assert report_unverified.checks[0].status == "unverified"


def test_verify_plan_detects_mismatch_and_missing(snapshot_text: str) -> None:
    plan = FillPlan(
        fill=[
            FieldMapping(ref="e20", kind="text", value="Ada", confidence=0.99, source="s"),
            FieldMapping(ref="e22", kind="text", value="new@example.com", confidence=0.99, source="s"),
            FieldMapping(ref="e26", kind="select", option_label="India", value="India", confidence=0.9, source="s"),
            FieldMapping(ref="e999", kind="text", value="x", confidence=0.9, source="s"),
        ]
    )
    report = verify_plan(plan, snapshot_text)
    statuses = {check.ref: check.status for check in report.checks}
    assert statuses == {
        "e20": "mismatch",  # empty on page
        "e22": "mismatch",  # page still has old@example.com
        "e26": "mismatch",  # page still has Select selected
        "e999": "missing",
    }
    assert any("First Name *" in item for item in report.still_required)


def test_verify_plan_page_errors_only_new_alerts() -> None:
    before = (
        "### Snapshot r1\n```yaml\n- main:\n"
        '  - textbox "Name" [required] [ref=e1]\n'
        "```\n"
    )
    after = (
        "### Snapshot r2\n```yaml\n- main:\n"
        '  - textbox "Name" [required] [ref=e1]\n'
        '  - alert [ref=e2]:\n'
        "    - text: This field is required\n"
        '  - status [ref=e3]:\n'
        "    - text: Draft saved\n"
        "```\n"
    )
    plan = FillPlan(
        fill=[FieldMapping(ref="e1", kind="text", value="Ada", confidence=0.99, source="s")]
    )
    report = verify_plan(plan, after, pre_snapshot=before)
    assert report.page_errors == ["This field is required", "Draft saved"]
    assert report.checks[0].status == "mismatch"


def test_verify_plan_select_and_boolean_checks() -> None:
    after = (
        "### Snapshot r1\n```yaml\n- main:\n"
        '  - combobox "Country" [ref=e1]:\n'
        '    - option "India" [selected]\n'
        '  - radio "Yes" [checked] [ref=e2]\n'
        '  - checkbox "Agree" [ref=e3]\n'
        "```\n"
    )
    plan = FillPlan(
        fill=[
            FieldMapping(ref="e1", kind="select", option_label="India", value="India", confidence=0.9, source="s"),
            FieldMapping(ref="e2", kind="radio", value=True, confidence=0.9, source="s"),
            FieldMapping(ref="e3", kind="checkbox", value=False, confidence=0.9, source="s"),
        ]
    )
    report = verify_plan(plan, after)
    assert [check.status for check in report.checks] == ["verified", "verified", "verified"]


def test_candidate_upload_refs_prefers_resume_upload_button() -> None:
    raw = (
        "### Snapshot r1\n```yaml\n"
        "- main:\n"
        "  - generic:\n"
        "    - heading \"Autofill from resume\"\n"
        '    - button "Upload file" [ref=e2]\n'
        "  - generic:\n"
        "    - generic: Resume*\n"
        '    - button "Resume*" [ref=e1]\n'
        "    - generic:\n"
        '      - button "Upload File" [ref=e3]\n'
        "```\n"
    )
    from jobhunter.execution import _candidate_upload_refs

    refs = _candidate_upload_refs(raw, exclude="e1")
    assert refs
    assert refs[0] == "e3"
    assert "e2" in refs
    assert "e1" not in refs


async def test_execute_actions_click_and_type(workspace) -> None:
    from jobhunter.schemas import PlannedAction

    raw = (
        "### Snapshot r1\n```yaml\n- generic:\n"
        "  - text: Authorized?\n"
        "  - group [ref=e10]:\n"
        '    - button "Yes" [ref=e11]\n'
        '    - button "No" [ref=e12]\n'
        "  - text: Start date\n"
        '  - textbox "Start date" [ref=e14]\n'
        "```\n"
    )
    hands = FakeHands(raw_snapshot=raw)
    await hands.snapshot()
    plan = FillPlan(
        fill=[],
        actions=[
            PlannedAction(kind="click", ref="e11", value="Yes", label="Authorized?", source="user_reply"),
            PlannedAction(kind="type", ref="e14", value="2026-03-01", label="Start date", source="user_reply"),
        ],
    )
    errors = await execute_plan(plan, hands, workspace=workspace)
    assert errors == []
    assert hands.clicked == ["e11"]
    assert hands.typed == [("e14", "2026-03-01")]


def test_verify_plan_actions_statuses() -> None:
    from jobhunter.schemas import PlannedAction

    plan = FillPlan(
        fill=[],
        actions=[
            PlannedAction(kind="click", ref="e11", value="Yes", label="Authorized?", source="user_reply"),
            PlannedAction(kind="type", ref="e14", value="2026-03-01", label="Start date", source="user_reply"),
        ],
    )
    fresh = (
        "### Snapshot r2\n```yaml\n- generic:\n"
        '  - button "Yes" [pressed] [ref=e11]\n'
        '  - textbox "Start date" [ref=e14]: 2026-03-01\n'
        "```\n"
    )
    report = verify_plan(plan, fresh)
    assert [(c.kind, c.status) for c in report.checks] == [
        ("click", "verified"),
        ("type", "verified"),
    ]
    report2 = verify_plan(plan, "### Snapshot r2\n```yaml\n- generic:\n```\n")
    assert [c.status for c in report2.checks] == ["unverified", "unverified"]
