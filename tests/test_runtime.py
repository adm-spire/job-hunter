from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jobhunter import runtime
from jobhunter.schemas import FieldMapping
from jobhunter.ui import SilentUI
from tests.fakes import FakeHands, FinalTextModel, FlowModel, default_plan


class _FakeSessionCM:
    async def __aenter__(self) -> Any:
        return object()

    async def __aexit__(self, *args: Any) -> bool:
        return False


@pytest.fixture
def patched_runtime(monkeypatch: pytest.MonkeyPatch):
    hands = FakeHands()
    monkeypatch.setattr(runtime, "open_playwright_session", lambda connection=None: _FakeSessionCM())
    monkeypatch.setattr(runtime, "BrowserHands", lambda toolset: hands)
    return hands


async def test_full_fill_flow_with_hitl_edit(workspace: Path, patched_runtime: FakeHands) -> None:
    model = FlowModel(plan=default_plan())
    ui = SilentUI(approve=True, question_answers={"Date of Birth": "01/01/1990"})
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
    )
    assert code == 0
    assert len(ui.reports) == 1
    report = ui.reports[0]
    assert report.verified_count == len(report.checks)
    assert report.problem_count == 0
    assert report.still_required == []
    assert report.fill_errors == []

    # mapper output went through policy: DOB/Current CTC/terms demoted to questions
    final_plan = ui.plans[-1]
    fill_refs = [m.ref for m in final_plan.fill]
    assert "e33" in fill_refs  # answered inline as DOB
    assert [m for m in final_plan.fill if m.ref == "e33"][0].source == "user_reply"
    assert "e33" not in [m.ref for m in ui.plans[0].fill]  # was a sensitive question initially
    assert any(r.ref == "e33" and r.answer == "01/01/1990" for r in ui.replies)
    assert not any("Answer interpreter failed" in m for m in ui.messages)
    assert "e44" not in fill_refs  # Current CTC still a question
    assert "e35" not in fill_refs  # terms/privacy checkbox never checked
    assert any(q.ref == "e44" and q.why == "sensitive" for q in report.questions)
    assert any(q.ref == "e35" for q in report.questions)
    assert any(s.label == "Resume" for s in report.skipped)

    filled_targets = {field["target"] for field in patched_runtime.filled}
    assert "e33" in filled_targets
    assert "e44" not in filled_targets
    assert "e35" not in filled_targets
    assert {"e20", "e22", "e26", "e29", "e32", "e37", "e38", "e39", "e33"} == filled_targets | {
        target for target, _ in patched_runtime.selected
    }
    assert ("e26", ["India"]) in patched_runtime.selected
    assert ("e38", ["Bachelor's"]) in patched_runtime.selected

    # Deep Agents tool surface: no blocked tools bound anywhere.
    from jobhunter import policy

    all_bound = model.bound_tools
    assert all_bound
    for names in all_bound:
        assert not any(policy.is_blocked_tool_name(name) for name in names)
        assert "browser_fill_form" not in names
        assert "browser_select_option" not in names
    assert {"task", "present_fill_plan", "browser_snapshot"} <= set(model.main_tool_names)
    assert {"browser_snapshot", "load_profile_slice", "FillPlan"} <= set(model.mapper_tool_names)
    assert {"browser_snapshot", "inspect_page", "probe_element", "open_control", "ExplorationReport"} <= set(model.explorer_tool_names)
    assert {"browser_snapshot", "inspect_page", "load_profile_slice", "FillPlan"} <= set(model.interpreter_tool_names)


async def test_dry_run_stops_before_fill(workspace: Path, patched_runtime: FakeHands) -> None:
    model = FlowModel(plan=default_plan())
    ui = SilentUI(approve=True)
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
        dry_run=True,
    )
    assert code == 0
    assert patched_runtime.filled == []
    assert patched_runtime.selected == []
    assert len(ui.plans) == 1
    assert ui.reports == []
    assert any("Dry run complete" in message for message in ui.messages)


async def test_declined_approval_performs_no_fill(workspace: Path, patched_runtime: FakeHands) -> None:
    model = FlowModel(plan=default_plan())
    ui = SilentUI(approve=False)
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
    )
    assert code == 0
    assert patched_runtime.filled == []
    assert patched_runtime.selected == []
    assert ui.reports == []
    assert any("No fields were filled" in message for message in ui.messages)


async def test_yes_mode_skips_prompts_and_keeps_questions_manual(
    workspace: Path, patched_runtime: FakeHands
) -> None:
    model = FlowModel(plan=default_plan())
    ui = SilentUI(approve=False)
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
        yes=True,
    )
    assert code == 0
    filled_targets = {field["target"] for field in patched_runtime.filled}
    assert "e20" in filled_targets
    assert "e33" not in filled_targets  # unanswered sensitive question stays manual
    assert len(ui.reports) == 1
    assert any(q.ref == "e33" and q.why == "sensitive" for q in ui.reports[0].questions)
    assert any(q.ref == "e44" and q.why == "sensitive" for q in ui.reports[0].questions)


async def test_agent_without_plan_returns_error(workspace: Path, patched_runtime: FakeHands) -> None:
    ui = SilentUI(approve=True)
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=FinalTextModel(),
    )
    assert code == 1
    assert patched_runtime.filled == []
    assert any("without presenting a fill plan" in message for message in ui.messages)


async def test_preflight_rejects_blank_page_without_calling_model(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blank = "### Page\n- Page URL: about:blank\n- Page Title: \n### Snapshot r1\n```yaml\n\n```\n"
    hands = FakeHands(raw_snapshot=blank)
    monkeypatch.setattr(runtime, "open_playwright_session", lambda connection=None: _FakeSessionCM())
    monkeypatch.setattr(runtime, "BrowserHands", lambda toolset: hands)
    model = FlowModel(plan=default_plan())
    ui = SilentUI(approve=True)
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
    )
    assert code == 1
    assert hands.filled == []
    assert model.calls == []
    assert any("no fillable form fields" in message for message in ui.messages)


async def test_interpreter_failure_falls_back_deterministically(
    workspace: Path, patched_runtime: FakeHands
) -> None:
    def broken_interpreter(plan, replies):
        raise RuntimeError("simulated interpreter failure")

    model = FlowModel(plan=default_plan())
    ui = SilentUI(approve=True, question_answers={"Date of Birth": "01/01/1990"})
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
        interpreter=broken_interpreter,
    )
    assert code == 0
    assert any("Answer interpreter failed" in m for m in ui.messages)
    final_plan = ui.plans[-1]
    e33 = [m for m in final_plan.fill if m.ref == "e33"]
    assert e33 and e33[0].source == "user_inline"
    assert ui.reports and ui.reports[0].problem_count == 0


async def test_injected_interpreter_receives_replies_and_extra_instruction(
    workspace: Path, patched_runtime: FakeHands
) -> None:
    captured: dict[str, Any] = {}

    def fake_interpreter(plan, replies):
        captured["replies"] = replies
        updated = plan.model_copy(deep=True)
        updated.questions = [q for q in updated.questions if q.ref != "e33"]
        updated.fill = [m for m in updated.fill if m.ref != "e33"]
        updated.fill.append(
            FieldMapping(
                ref="e33",
                kind="text",
                value="01/01/1990",
                confidence=1.0,
                source="user_reply",
                reason="From human reply",
            )
        )
        return updated

    model = FlowModel(plan=default_plan())
    ui = SilentUI(
        approve=True,
        question_answers={"Date of Birth": "01/01/1990"},
        additional_instruction="Use the AI Engineer resume and skip cover letter",
    )
    code = await runtime.run_fill(
        workspace=workspace,
        profile_path=workspace / "data" / "profile.yaml",
        answers_path=workspace / "data" / "answers.yaml",
        ui=ui,
        model=model,
        interpreter=fake_interpreter,
    )
    assert code == 0
    replies = captured["replies"]
    assert any(r.ref == "e33" and r.answer == "01/01/1990" for r in replies)
    assert any(
        r.label == "Additional instruction" and "AI Engineer resume" in r.answer for r in replies
    )
    assert [m for m in ui.reports[0].checks if m.ref == "e33"][0].status == "verified"
