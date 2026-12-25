from __future__ import annotations

from types import SimpleNamespace

import pytest

from jobhunter import policy
from jobhunter.schemas import FieldMapping, FillPlan, Question, Skipped


def test_allowlist_excludes_every_dangerous_tool() -> None:
    all_names = [
        "browser_snapshot",
        "browser_fill_form",
        "browser_select_option",
        "browser_click",
        "browser_navigate",
        "browser_navigate_back",
        "browser_type",
        "browser_press_key",
        "browser_hover",
        "browser_drag",
        "browser_drop",
        "browser_evaluate",
        "browser_run_code_unsafe",
        "browser_run_code",
        "browser_handle_dialog",
        "browser_tabs",
        "browser_close",
        "browser_resize",
        "browser_take_screenshot",
        "browser_console_messages",
        "browser_network_requests",
        "browser_network_request",
        "browser_wait_for",
        "browser_emulate_media",
        "browser_file_upload",
        "browser_find",
    ]
    tools = [SimpleNamespace(name=name) for name in all_names]
    filtered = policy.filter_tools(tools)
    assert [tool.name for tool in filtered] == [
        "browser_snapshot",
        "browser_fill_form",
        "browser_select_option",
    ]
    assert policy.REQUIRED_FILL_TOOLS <= {tool.name for tool in filtered}

    for dangerous in [
        "browser_click",
        "browser_navigate",
        "browser_navigate_back",
        "browser_type",
        "browser_press_key",
        "browser_hover",
        "browser_drag",
        "browser_drop",
        "browser_evaluate",
        "browser_run_code_unsafe",
        "browser_run_code",
        "browser_handle_dialog",
        "browser_tabs",
        "browser_file_upload",
        "browser_find",
    ]:
        assert not policy.is_tool_allowed(dangerous)
        assert policy.is_blocked_tool_name(dangerous) or dangerous not in policy.ALLOWED_TOOL_NAMES
        with pytest.raises(PermissionError):
            policy.assert_tool_allowed(dangerous)

    for allowed in policy.ALLOWED_TOOL_NAMES:
        assert policy.is_tool_allowed(allowed)
        assert not policy.is_blocked_tool_name(allowed)


def test_filter_tools_rejects_blocked_even_if_allowlisted(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = [SimpleNamespace(name="browser_click"), SimpleNamespace(name="browser_snapshot")]
    assert [tool.name for tool in policy.filter_tools(tools)] == ["browser_snapshot"]
    # Invariant: none of the allowlisted names match a blocked pattern.
    assert not any(policy.is_blocked_tool_name(name) for name in policy.ALLOWED_TOOL_NAMES)


def test_approval_gate_blocks_without_approval() -> None:
    plan = FillPlan()
    with pytest.raises(PermissionError):
        policy.ApprovalGate().approve_fill(plan)
    assert policy.ApprovalGate(dry_run=True, confirm=lambda p: True).approve_fill(plan) is False
    assert policy.ApprovalGate(assume_yes=True).approve_fill(plan) is True
    calls: list[FillPlan] = []
    gate = policy.ApprovalGate(confirm=lambda p: calls.append(p) or False)
    assert gate.approve_fill(plan) is False
    assert calls == [plan]
    with pytest.raises(PermissionError):
        policy.ApprovalGate.assert_approved(False)
    policy.ApprovalGate.assert_approved(True)


def test_sanitize_plan_enforces_invariants(snapshot_text: str) -> None:
    plan = FillPlan(
        fill=[
            FieldMapping(ref="e20", kind="text", value="Ada", confidence=0.99, source="profile.identity.first_name"),
            FieldMapping(ref="e21", kind="text", value="Lovelace", confidence=0.3, source="profile.identity.last_name"),
            FieldMapping(ref="e26", kind="select", option_label="india", confidence=0.9, source="profile.identity.address.country"),
            FieldMapping(ref="e38", kind="select", option_label="Doctorate", confidence=0.9, source="profile.education[0].degree"),
            FieldMapping(ref="e29", kind="radio", value=True, confidence=0.9, source="profile.defaults.work_authorization"),
            FieldMapping(ref="e32", kind="checkbox", value="yes", confidence=0.9, source="profile.defaults.willing_to_relocate"),
            FieldMapping(ref="e33", kind="text", value="1990-01-01", confidence=0.99, source="user"),
            FieldMapping(ref="e35", kind="checkbox", value=True, confidence=0.95, source="profile.consent"),
            FieldMapping(ref="e44", kind="text", value="1000000", confidence=0.9, source="profile.current_ctc"),
            FieldMapping(ref="e45", kind="text", value="1200000", confidence=0.9, source="profile.defaults.salary_expectation"),
            FieldMapping(ref="e37", kind="select", option_label="IIT", confidence=0.9, source="profile.education[0].school"),
            FieldMapping(ref="e47", kind="file", value="resume.pdf", confidence=0.9, source="profile.documents"),
            FieldMapping(ref="e99", kind="text", value="x", confidence=0.9, source="profile.identity"),
            FieldMapping(ref="e26", kind="select", option_label="Germany", confidence=0.9, source="profile.identity.address.country"),
            FieldMapping(ref="e23", kind="text", value="", confidence=0.9, source="profile.identity.phone"),
            FieldMapping(ref="e34", kind="text", value="secret", confidence=0.9, source="profile.password"),
        ],
        questions=[Question(ref="e31", label="Relocation", question="Are you willing?", why="ambiguous")],
        skipped=[Skipped(ref=None, label="Portfolio", reason="No matching profile value")],
    )

    safe = policy.sanitize_plan(plan, snapshot_text)
    fill_refs = [m.ref for m in safe.fill]
    assert fill_refs == ["e20", "e26", "e29", "e32", "e45"]
    assert len(fill_refs) == len(set(fill_refs))
    assert safe.fill[1].option_label == "India" and safe.fill[1].value == "India"
    assert safe.fill[3].value is True

    questions_by_ref = {q.ref: q for q in safe.questions}
    assert questions_by_ref["e21"].why == "ambiguous"
    assert questions_by_ref["e38"].why == "ambiguous"
    assert questions_by_ref["e33"].why == "sensitive"  # spoofed source="user" cannot bypass
    assert questions_by_ref["e35"].why == "sensitive"
    assert questions_by_ref["e44"].why == "sensitive"
    assert questions_by_ref["e34"].why == "sensitive"
    assert questions_by_ref["e31"].why == "ambiguous"  # mapper question preserved

    skipped_reasons = {(s.ref, s.reason) for s in safe.skipped}
    assert any(ref == "e37" and "type mismatch" in reason for ref, reason in skipped_reasons)
    assert any(ref == "e47" and "Resume upload" in reason for ref, reason in skipped_reasons)
    assert any(ref == "e99" and "not found" in reason for ref, reason in skipped_reasons)
    assert any(ref == "e26" and "Duplicate" in reason for ref, reason in skipped_reasons)
    assert any(ref == "e23" and "No text value" in reason for ref, reason in skipped_reasons)
    assert any(label == "Portfolio" and reason == "No matching profile value" for _, label, reason in [
        (s.ref, s.label, s.reason) for s in safe.skipped
    ])


def test_sanitize_plan_allows_explicit_inline_user_answer(snapshot_text: str) -> None:
    plan = FillPlan(
        fill=[
            FieldMapping(
                ref="e33",
                kind="text",
                value="01/01/1990",
                confidence=1.0,
                source="user_inline",
                reason="Answered inline by user",
            )
        ]
    )
    safe = policy.sanitize_plan(plan, snapshot_text)
    assert [m.ref for m in safe.fill] == ["e33"]
    assert all(q.ref != "e33" for q in safe.questions)


def test_sanitize_plan_radio_false_and_bad_checkbox(snapshot_text: str) -> None:
    plan = FillPlan(
        fill=[
            FieldMapping(ref="e29", kind="radio", value=False, confidence=0.9, source="s"),
            FieldMapping(ref="e32", kind="checkbox", value="maybe", confidence=0.9, source="s"),
        ]
    )
    safe = policy.sanitize_plan(plan, snapshot_text)
    assert safe.fill == []
    assert len(safe.skipped) == 2


def test_apply_inline_answer_text(snapshot_text: str) -> None:
    question = Question(ref="e37", label="University", question="Which university?", why="unknown")
    plan = FillPlan(questions=[question])
    updated, ok, message = policy.apply_inline_answer(plan, question, "IIT Bombay", snapshot_text)
    assert ok and "IIT Bombay" in message
    assert updated.questions == []
    mapping = updated.fill[0]
    assert (mapping.ref, mapping.kind, mapping.value, mapping.source) == (
        "e37",
        "text",
        "IIT Bombay",
        "user_inline",
    )


def test_apply_inline_answer_select(snapshot_text: str) -> None:
    question = Question(ref="e26", label="Country", question="Country?", why="unknown")
    plan = FillPlan(questions=[question])
    updated, ok, _ = policy.apply_inline_answer(plan, question, "india", snapshot_text)
    assert ok
    mapping = updated.fill[0]
    assert mapping.kind == "select"
    assert mapping.option_label == "India" and mapping.value == "India"

    bad_question = Question(ref="e26", label="Country", question="Country?", why="unknown")
    bad_plan = FillPlan(questions=[bad_question])
    updated_bad, ok_bad, _ = policy.apply_inline_answer(bad_plan, bad_question, "Atlantis", snapshot_text)
    assert not ok_bad
    assert updated_bad.fill == []
    assert updated_bad.questions == []
    assert updated_bad.skipped[0].ref == "e26"


def test_apply_inline_answer_checkbox_and_radio(snapshot_text: str) -> None:
    cb_q = Question(ref="e32", label="Willing to relocate", question="Relocate?", why="unknown")
    updated, ok, _ = policy.apply_inline_answer(FillPlan(questions=[cb_q]), cb_q, "yes", snapshot_text)
    assert ok and updated.fill[0].kind == "checkbox" and updated.fill[0].value is True

    bad_cb = Question(ref="e32", label="Willing to relocate", question="Relocate?", why="unknown")
    updated, ok, _ = policy.apply_inline_answer(FillPlan(questions=[bad_cb]), bad_cb, "maybe", snapshot_text)
    assert not ok and updated.skipped

    group_q = Question(ref="e27", label="Work Authorization", question="Authorized?", why="unknown")
    updated, ok, _ = policy.apply_inline_answer(FillPlan(questions=[group_q]), group_q, "yes", snapshot_text)
    assert ok
    assert updated.fill[0].ref == "e29"
    assert updated.fill[0].kind == "radio" and updated.fill[0].value is True

    radio_q = Question(ref="e29", label="Work Authorization", question="Authorized?", why="sensitive")
    updated, ok, _ = policy.apply_inline_answer(FillPlan(questions=[radio_q]), radio_q, "No", snapshot_text)
    assert ok and updated.fill[0].ref == "e31"


def test_apply_inline_answer_sensitive_then_sanitize_keeps_it(snapshot_text: str) -> None:
    question = Question(ref="e33", label="Date of Birth", question="DOB?", why="sensitive")
    plan = FillPlan(questions=[question])
    updated, ok, _ = policy.apply_inline_answer(plan, question, "01/01/1990", snapshot_text)
    assert ok
    assert updated.fill[0].source == "user_inline"
    safe = policy.sanitize_plan(updated, snapshot_text)
    assert [m.ref for m in safe.fill] == ["e33"]


def test_apply_inline_answer_failure_modes(snapshot_text: str) -> None:
    no_ref = Question(ref=None, label="Cover letter", question="Anything else?", why="unknown")
    updated, ok, _ = policy.apply_inline_answer(FillPlan(questions=[no_ref]), no_ref, "Hello", snapshot_text)
    assert not ok
    assert updated.skipped[0].ref is None

    button = Question(ref="e47", label="Resume", question="Upload?", why="unknown")
    updated, ok, _ = policy.apply_inline_answer(FillPlan(questions=[button]), button, "resume.pdf", snapshot_text)
    assert not ok
    assert "manual click" in updated.skipped[0].reason

    empty = Question(ref="e37", label="University", question="Which?", why="unknown")
    updated, ok, _ = policy.apply_inline_answer(FillPlan(questions=[empty]), empty, "   ", snapshot_text)
    assert not ok
    assert updated.questions == [empty]

    missing_ref = Question(ref="e999", label="X", question="X?", why="unknown")
    updated, ok, _ = policy.apply_inline_answer(FillPlan(questions=[missing_ref]), missing_ref, "x", snapshot_text)
    assert not ok


async def test_mapper_cannot_read_sensitive_file(workspace) -> None:
    from langchain_core.messages import HumanMessage

    from jobhunter.agent import build_jobhunter_agent
    from tests.fakes import FakeHands, MapperReadFileModel

    model = MapperReadFileModel()
    hands = FakeHands()
    graph = build_jobhunter_agent(
        model=model,
        hands=hands,
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
    )
    await graph.ainvoke(
        {"messages": [HumanMessage(content="Fill the page")]},
        config={"configurable": {"thread_id": "sensitive-read-test"}},
        version="v2",
    )
    assert model.read_result, "mapper's read_file call was not executed/recorded"
    assert "SENTINEL-SECRET-123" not in model.read_result
    lowered = model.read_result.lower()
    assert any(word in lowered for word in ("permission", "denied", "not allowed", "error"))


def test_sanitize_skips_custom_combobox_without_options() -> None:
    raw = (
        "### Snapshot r1\n```yaml\n"
        "- generic:\n"
        "  - text: Where are you currently located?*\n"
        '  - combobox "Start typing..." [ref=e9]\n'
        "```\n"
    )
    plan = FillPlan(
        fill=[
            FieldMapping(
                ref="e9",
                kind="select",
                value="Lucknow, India",
                option_label="Lucknow, India",
                confidence=0.9,
                source="profile.identity.address.city",
            )
        ]
    )
    safe = policy.sanitize_plan(plan, raw)
    assert safe.fill == []
    assert any("Custom dropdown" in s.reason for s in safe.skipped)


def test_sensitive_pattern_matches_consent_phrases_without_common_fields() -> None:
    for label in [
        "I confirm I have read the above.",
        "I hereby certify that the information is true",
        "I agree to the terms and conditions",
    ]:
        assert policy.is_sensitive_label(label), label
    for label in ["Confirm Email", "Certifications", "Expected Salary", "Where are you currently located?"]:
        assert not policy.is_sensitive_label(label), label


def test_sanitize_accepts_derived_select_option_present_in_snapshot() -> None:
    raw = (
        "### Snapshot r1\n```yaml\n"
        "- generic:\n"
        "  - text: Notice Period*\n"
        '  - combobox "Notice Period*" [ref=e1]:\n'
        '    - option "Immediately"\n'
        '    - option "1 month"\n'
        '    - option "2 months"\n'
        '    - option "3 months"\n'
        '    - option "More than 3 months"\n'
        "```\n"
    )
    derived = FillPlan(
        fill=[
            FieldMapping(
                ref="e1",
                kind="select",
                value="3 months",
                option_label="3 months",
                confidence=0.9,
                source="profile.defaults.notice_period",
                reason="Converted 90 days notice period to 3 months; matches option '3 months'",
            )
        ]
    )
    safe = policy.sanitize_plan(derived, raw)
    assert [m.option_label for m in safe.fill] == ["3 months"]

    unavailable = FillPlan(
        fill=[
            FieldMapping(
                ref="e1",
                kind="select",
                value="4 months",
                option_label="4 months",
                confidence=0.9,
                source="profile.defaults.notice_period",
            )
        ]
    )
    rejected = policy.sanitize_plan(unavailable, raw)
    assert rejected.fill == []
    assert any(q.ref == "e1" and q.why == "ambiguous" for q in rejected.questions)


EEO_SNAPSHOT = """### Snapshot r1
```yaml
- generic:
  - text: Gender
  - combobox "Gender" [ref=e1]:
    - option "Select"
    - option "Male"
    - option "Female"
    - option "Prefer not to say"
  - text: Race / Ethnicity
  - combobox "Race / Ethnicity" [ref=e2]:
    - option "Asian"
    - option "White"
    - option "Decline to self-identify"
  - group "Protected Veteran Status" [ref=e3]:
    - radio "Yes" [ref=e4]
    - radio "No" [ref=e5]
    - radio "Prefer not to say" [ref=e6]
  - group "Disability Status" [ref=e7]:
    - radio "Yes" [ref=e8]
    - radio "No" [ref=e9]
  - checkbox "Subscribe to our newsletter" [ref=e10]
  - checkbox "I agree to the terms and privacy policy" [ref=e11]
```
"""


def test_eeo_decline_mapping_and_newsletter_opt_out() -> None:
    plan = FillPlan(
        fill=[
            FieldMapping(
                ref="e1",
                kind="select",
                value="Prefer not to say",
                option_label="Prefer not to say",
                confidence=0.9,
                source="profile.defaults.eeo_preference",
            ),
            FieldMapping(
                ref="e2",
                kind="select",
                value="Decline to self-identify",
                option_label="Decline to self-identify",
                confidence=0.9,
                source="profile.defaults.eeo_preference",
            ),
            FieldMapping(
                ref="e6",
                kind="radio",
                value=True,
                confidence=0.9,
                source="profile.defaults.eeo_preference",
            ),
            FieldMapping(
                ref="e4",
                kind="radio",
                value=True,
                confidence=0.9,
                source="profile.defaults.eeo_preference",
            ),
            FieldMapping(
                ref="e8",
                kind="radio",
                value=True,
                confidence=0.9,
                source="profile.defaults.eeo_preference",
            ),
            FieldMapping(
                ref="e10",
                kind="checkbox",
                value=False,
                confidence=0.9,
                source="profile.defaults.marketing_opt_in",
            ),
            FieldMapping(
                ref="e11",
                kind="checkbox",
                value=True,
                confidence=0.95,
                source="profile.defaults.marketing_opt_in",
            ),
        ]
    )
    safe = policy.sanitize_plan(plan, EEO_SNAPSHOT)
    assert [m.ref for m in safe.fill] == ["e1", "e2", "e6", "e10"]
    assert safe.fill[-1].value is False
    q_refs = {q.ref: q for q in safe.questions}
    assert "e4" in q_refs and q_refs["e4"].why == "sensitive"
    assert "e8" in q_refs and q_refs["e8"].why == "sensitive"
    assert "e11" in q_refs and q_refs["e11"].why == "sensitive"
    # No non-decline EEO choices slipped through.
    assert "e4" not in [m.ref for m in safe.fill]
    assert "e8" not in [m.ref for m in safe.fill]


def test_eeo_non_decline_choice_is_rejected() -> None:
    plan = FillPlan(
        fill=[
            FieldMapping(
                ref="e1",
                kind="select",
                value="Male",
                option_label="Male",
                confidence=0.9,
                source="profile.defaults.eeo_preference",
            )
        ]
    )
    safe = policy.sanitize_plan(plan, EEO_SNAPSHOT)
    assert safe.fill == []
    assert any(q.ref == "e1" and q.why == "sensitive" for q in safe.questions)


def test_eeo_decline_option_requires_the_profile_preference_source() -> None:
    plan = FillPlan(
        fill=[
            FieldMapping(
                ref="e1",
                kind="select",
                value="Prefer not to say",
                option_label="Prefer not to say",
                confidence=0.9,
                source="profile.identity.first_name",
            )
        ]
    )
    safe = policy.sanitize_plan(plan, EEO_SNAPSHOT)
    assert safe.fill == []
    assert any(q.ref == "e1" and q.why == "sensitive" for q in safe.questions)


def test_marketing_opt_in_checkbox_is_not_sensitive() -> None:
    assert not policy.is_sensitive_label("Subscribe to our newsletter")
    assert not policy.is_sensitive_label("I agree to receive marketing emails")
    assert policy.is_sensitive_label("I agree to the terms and privacy policy")
    assert policy.is_eeo_label("Gender")
    assert policy.is_eeo_label("Race / Ethnicity")
    assert policy.is_eeo_label("Protected Veteran Status")


def test_sanitize_plan_allows_resume_upload_with_profile(workspace, snapshot_text: str) -> None:
    from jobhunter.profile import load_profile

    profile = load_profile(workspace / "data" / "profile.yaml")
    plan = FillPlan(
        fill=[
            FieldMapping(
                ref="e47",
                kind="file",
                value="default_resume",
                confidence=0.95,
                source="profile.documents.default_resume",
                reason="Attach resume: resume.pdf",
            )
        ]
    )
    safe = policy.sanitize_plan(plan, snapshot_text, profile=profile, workspace=workspace)
    assert [m.kind for m in safe.fill] == ["file"]
    assert safe.fill[0].ref == "e47"
    assert safe.fill[0].value == "data/resumes/resume.pdf"

    # Non-upload target is rejected.
    wrong_target = FillPlan(
        fill=[FieldMapping(ref="e48", kind="file", value="default_resume", confidence=0.9, source="profile.documents.default_resume")]
    )
    safe_wrong = policy.sanitize_plan(
        wrong_target, snapshot_text, profile=profile, workspace=workspace
    )
    assert safe_wrong.fill == []
    assert any("Not an upload control" in s.reason for s in safe_wrong.skipped)

    # Source must cite profile.documents.
    wrong_source = FillPlan(
        fill=[FieldMapping(ref="e47", kind="file", value="default_resume", confidence=0.9, source="profile.identity.first_name")]
    )
    safe_source = policy.sanitize_plan(
        wrong_source, snapshot_text, profile=profile, workspace=workspace
    )
    assert safe_source.fill == []
    assert any("profile.documents" in s.reason for s in safe_source.skipped)


def test_sanitize_plan_rejects_non_resume_or_id_uploads(workspace) -> None:
    from jobhunter.profile import load_profile

    profile = load_profile(workspace / "data" / "profile.yaml")
    raw = (
        "### Snapshot r1\n```yaml\n- generic:\n"
        '  - text: Passport upload\n'
        '  - button "Upload passport" [ref=e1]\n'
        '  - text: Cover letter\n'
        '  - button "Upload cover letter" [ref=e2]\n'
        "```\n"
    )
    plan = FillPlan(
        fill=[
            FieldMapping(ref="e1", kind="file", value="default_resume", confidence=0.9, source="profile.documents.default_resume"),
            FieldMapping(ref="e2", kind="file", value="default_resume", confidence=0.9, source="profile.documents.default_resume"),
        ]
    )
    safe = policy.sanitize_plan(plan, raw, profile=profile, workspace=workspace)
    assert safe.fill == []
    assert any(q.ref == "e1" and q.why == "sensitive" for q in safe.questions)
    assert any(s.ref == "e2" and "resume/CV" in s.reason for s in safe.skipped)


def test_executor_only_tools_are_not_llm_allowlisted() -> None:
    for name in ("browser_click", "browser_file_upload", "browser_evaluate", "browser_hover", "browser_type"):
        assert name in policy.EXECUTOR_ONLY_TOOL_NAMES
        assert not policy.is_tool_allowed(name)
        assert policy.is_executor_tool_allowed(name)
    assert policy.is_executor_tool_allowed("browser_snapshot")
    assert not policy.is_executor_tool_allowed("browser_navigate")
    assert not policy.is_executor_tool_allowed("browser_run_code_unsafe")
    tools = [
        SimpleNamespace(name="browser_click"),
        SimpleNamespace(name="browser_file_upload"),
        SimpleNamespace(name="browser_snapshot"),
        SimpleNamespace(name="browser_evaluate"),
        SimpleNamespace(name="browser_hover"),
        SimpleNamespace(name="browser_type"),
        SimpleNamespace(name="browser_navigate"),
    ]
    assert [t.name for t in policy.filter_executor_tools(tools)] == [
        "browser_click",
        "browser_file_upload",
        "browser_evaluate",
        "browser_hover",
        "browser_type",
    ]
    assert [t.name for t in policy.filter_tools(tools)] == ["browser_snapshot"]
    with pytest.raises(PermissionError):
        policy.assert_executor_tool_allowed("browser_navigate")


ACTIONS_SNAPSHOT = """### Snapshot r1
```yaml
- generic:
  - text: Are you authorized to work?
  - group [ref=e10]:
    - button "Yes" [ref=e11]
    - button "No" [ref=e12]
  - button "Submit Application" [ref=e13]
  - text: Start date
  - textbox "Start date" [ref=e14]
  - text: Password
  - textbox "Password" [ref=e15]
  - text: Gender
  - group "Gender" [ref=e16]:
    - button "Male" [ref=e17]
    - button "Prefer not to say" [ref=e18]
  - text: Date of Birth
  - textbox "Date of Birth" [ref=e19]
```
"""


def test_action_sanitize_allows_safe_actions_and_blocks_dangerous() -> None:
    from jobhunter.schemas import PlannedAction

    plan = FillPlan(
        fill=[],
        actions=[
            PlannedAction(kind="click", ref="e11", label="Authorized?", source="profile.defaults.work_authorization"),
            PlannedAction(kind="click", ref="e13", label="Submit Application"),
            PlannedAction(kind="type", ref="e14", value="2026-03-01", label="Start date", source="user_reply"),
            PlannedAction(kind="type", ref="e15", value="secret", label="Password", source="user_reply"),
            PlannedAction(kind="click", ref="e17", value="Male", label="Gender", source="profile.defaults.eeo_preference"),
            PlannedAction(kind="click", ref="e18", value="Prefer not to say", label="Gender", source="profile.defaults.eeo_preference"),
            PlannedAction(kind="type", ref="e19", value="1990-01-01", label="Date of Birth", source="profile.defaults.eeo_preference"),
            PlannedAction(kind="type", ref="e19", value="1990-01-01", label="Date of Birth", source="user_reply"),
        ]
    )
    safe = policy.sanitize_plan(plan, ACTIONS_SNAPSHOT)
    assert [(a.kind, a.ref) for a in safe.actions] == [
        ("click", "e11"),
        ("type", "e14"),
        ("click", "e18"),
        ("type", "e19"),
    ]
    assert any(s.ref == "e13" and "Action blocked" in s.reason for s in safe.skipped)
    assert any(s.ref == "e15" and "Action blocked" in s.reason for s in safe.skipped)
    # Male click on Gender is sensitive without user reply/decline preference
    assert any(q.ref == "e17" and q.why == "sensitive" for q in safe.questions)
    # Without user_reply, typing DOB is blocked; the user_reply duplicate was kept.
    assert any(q.ref == "e19" and q.why == "sensitive" for q in safe.questions)
    assert [a for a in safe.actions if a.ref == "e19"][0].source == "user_reply"


def test_click_and_type_target_validators() -> None:
    node, err = policy.validate_click_target(ACTIONS_SNAPSHOT, "e11")
    assert node is not None and err == ""
    node, err = policy.validate_click_target(ACTIONS_SNAPSHOT, "e11", explorer=True)
    assert node is None and "answer option" in err
    node, err = policy.validate_click_target(ACTIONS_SNAPSHOT, "e13")
    assert node is None and "blocked" in err
    node, err = policy.validate_click_target(ACTIONS_SNAPSHOT, "e14")
    assert node is None and "not a button" in err
    node, err = policy.validate_click_target(ACTIONS_SNAPSHOT, "e999")
    assert node is None and "not found" in err

    node, err = policy.validate_type_target(ACTIONS_SNAPSHOT, "e14")
    assert node is not None and err == ""
    node, err = policy.validate_type_target(ACTIONS_SNAPSHOT, "e15")
    assert node is None and "password" in err.lower()
    node, err = policy.validate_type_target(ACTIONS_SNAPSHOT, "e11")
    assert node is None and "not a text field" in err
