from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from .mcp_client import BrowserHands
from .policy import parse_bool, validate_click_target, validate_type_target
from .schemas import FieldCheck, FieldMapping, FillPlan, VerificationReport
from .snapshot import (
    field_context,
    field_label,
    field_states,
    page_alerts,
    parse_snapshot,
    still_required,
)


def _candidate_upload_refs(raw_snapshot: str, exclude: str) -> list[str]:
    """Find alternative visible upload buttons in resume/CV sections."""
    if not raw_snapshot:
        return []
    try:
        doc = parse_snapshot(raw_snapshot)
    except Exception:  # noqa: BLE001
        return []
    resume_words = re.compile(r"(resume|résumé|\bcv\b)", re.I)
    action_words = re.compile(r"(upload|choose\s*file|select\s*file|attach|browse)", re.I)
    candidates: list[tuple[int, str]] = []
    for node in doc.nodes():
        if node.role != "button" or not node.ref or node.ref == exclude or not node.name:
            continue
        context = field_context(doc, node.ref)
        text = f"{node.name} {context}"
        if not resume_words.search(text) or not action_words.search(node.name):
            continue
        priority = 1 if "autofill" in text.casefold() else 0
        candidates.append((priority, node.ref))
    candidates.sort()
    seen: set[str] = set()
    ordered: list[str] = []
    for _, ref in candidates:
        if ref not in seen:
            seen.add(ref)
            ordered.append(ref)
    return ordered


def _norm(text: Any) -> str:
    return " ".join(str(text or "").casefold().split())


def _same_text(left: Any, right: Any) -> bool:
    return " ".join(str(left or "").split()).strip() == " ".join(str(right or "").split()).strip()


def _error_text(result: str) -> str | None:
    text = (result or "").strip()
    if not text:
        return None
    if "### Error" in text:
        body = text.split("### Error", 1)[1].strip()
        return (body or text)[:600]
    if text.startswith("Error:") or text.startswith("Error\n"):
        return text[:600]
    return None


async def execute_plan(
    plan: FillPlan,
    hands: BrowserHands,
    *,
    workspace: Path | None = None,
) -> list[str]:
    """Execute the approved fill plan using only the allowlisted MCP tools.

    Returns a list of human-readable errors from tool calls (empty on success).
    """
    errors: list[str] = []
    doc = parse_snapshot(hands.raw_snapshot) if hands.raw_snapshot else None
    labels = {}
    if doc is not None:
        for state in field_states(doc).values():
            labels[state.ref] = state.label

    form_fields: list[dict[str, Any]] = []
    selects: list[FieldMapping] = []
    file_mappings: list[FieldMapping] = []
    for mapping in plan.fill:
        if mapping.kind == "text":
            form_fields.append(
                {
                    "target": mapping.ref,
                    "name": labels.get(mapping.ref) or mapping.ref,
                    "type": "textbox",
                    "value": str(mapping.value) if mapping.value is not None else "",
                }
            )
        elif mapping.kind == "radio":
            if parse_bool(mapping.value) is False:
                continue
            form_fields.append(
                {
                    "target": mapping.ref,
                    "name": labels.get(mapping.ref) or mapping.ref,
                    "type": "radio",
                    "value": "true",
                }
            )
        elif mapping.kind == "checkbox":
            truthy = parse_bool(mapping.value)
            form_fields.append(
                {
                    "target": mapping.ref,
                    "name": labels.get(mapping.ref) or mapping.ref,
                    "type": "checkbox",
                    "value": "true" if truthy else "false",
                }
            )
        elif mapping.kind == "select":
            selects.append(mapping)
        elif mapping.kind == "file":
            file_mappings.append(mapping)

    if form_fields:
        result = await hands.fill_form(form_fields)
        error = _error_text(result)
        if error and len(form_fields) > 1:
            # Retry one field at a time so one bad widget does not block the rest.
            errors = [e for e in errors if not e.startswith("Refusing file")]
            for field in form_fields:
                single_result = await hands.fill_form([field])
                single_error = _error_text(single_result)
                if single_error:
                    errors.append(f"fill_form [{field['name']} {field['target']}]: {single_error}")
        elif error:
            errors.append(f"fill_form: {error}")

    for mapping in selects:
        option = mapping.option_label or (str(mapping.value) if mapping.value is not None else "")
        result = await hands.select_option(mapping.ref, [option])
        error = _error_text(result)
        if error:
            errors.append(f"select_option [{labels.get(mapping.ref) or mapping.ref}]: {error}")

    # Planned custom interactions (clicks/typing on custom widgets) run after the
    # standard fills; refs were validated in the snapshot taken before approval.
    for action in plan.actions:
        label = action.label or action.ref
        try:
            if action.kind == "click":
                node, error = validate_click_target(hands.raw_snapshot, action.ref)
                if node is None:
                    errors.append(f"action[{label}]: {error}")
                    continue
                result = await hands.click_element(action.ref)
            elif action.kind == "type":
                node, error = validate_type_target(hands.raw_snapshot, action.ref)
                if node is None:
                    errors.append(f"action[{label}]: {error}")
                    continue
                result = await hands.type_text(action.ref, str(action.value or ""))
            else:
                errors.append(f"action[{label}]: unsupported action kind {action.kind}")
                continue
        except Exception as exc:  # noqa: BLE001
            errors.append(f"action[{label}]: {exc}")
            continue
        error = _error_text(result)
        if error:
            errors.append(f"action[{label}]: {error}")
        else:
            await asyncio.sleep(0.2)

    # Resume/file uploads run last: clicking an upload control can re-render the
    # form and expire refs used by the text/select fills above.
    root = Path(workspace or Path.cwd()).resolve()
    for mapping in file_mappings:
        label = (
            labels.get(mapping.ref)
            or (field_label(hands.raw_snapshot, mapping.ref) if hands.raw_snapshot else "")
            or mapping.ref
        )
        raw_value = str(mapping.value or "").strip()
        candidate = Path(raw_value).expanduser()
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            errors.append(f"upload_resume [{label}]: path is outside the workspace")
            continue
        if not raw_value or not resolved.is_file():
            errors.append(f"upload_resume [{label}]: file not found ({raw_value})")
            continue
        targets = [mapping.ref] + _candidate_upload_refs(hands.raw_snapshot, mapping.ref)
        attempt_errors: list[str] = []
        uploaded = False
        for target in targets:
            try:
                result = await hands.upload_file(target, resolved)
            except Exception as exc:  # noqa: BLE001
                attempt_errors.append(f"{target}: {exc}")
                continue
            error = _error_text(result)
            if error:
                attempt_errors.append(f"{target}: {error}")
                continue
            uploaded = True
            break
        if not uploaded:
            errors.append(
                f"upload_resume [{label}]: "
                + ("; ".join(attempt_errors[-2:]) if attempt_errors else "upload failed")
            )
        else:
            # Give client-side uploaders a moment to register the chosen file before
            # the verification snapshot is taken.
            await asyncio.sleep(0.8)

    return errors


def verify_plan(
    plan: FillPlan,
    fresh_snapshot: str,
    *,
    pre_snapshot: str = "",
    fill_errors: list[str] | None = None,
) -> VerificationReport:
    doc = parse_snapshot(fresh_snapshot)
    states = field_states(doc)
    pre_doc = parse_snapshot(pre_snapshot) if pre_snapshot else None

    checks: list[FieldCheck] = []
    for mapping in plan.fill:
        if mapping.kind == "file":
            pre_node = pre_doc.find_ref(mapping.ref) if pre_doc is not None else None
            fresh_node = doc.find_ref(mapping.ref)
            label = (pre_node.label if pre_node is not None else "") or (
                fresh_node.label if fresh_node is not None else ""
            ) or mapping.ref
            filename = Path(str(mapping.value or "")).name
            uploaded = bool(filename) and filename in fresh_snapshot
            checks.append(
                FieldCheck(
                    ref=mapping.ref,
                    label=label,
                    kind="file",
                    expected=filename,
                    status="verified" if uploaded else "unverified",
                    detail=""
                    if uploaded
                    else "Upload command sent; confirm the resume filename is shown on the page.",
                )
            )
            continue
        state = states.get(mapping.ref)
        label = (state.label if state else "") or mapping.ref
        expected_display = mapping.option_label or (
            "" if mapping.value is None else str(mapping.value)
        )
        if state is None:
            checks.append(
                FieldCheck(
                    ref=mapping.ref,
                    label=label,
                    kind=mapping.kind,
                    expected=expected_display,
                    status="missing",
                    detail="Field ref not found in the fresh snapshot",
                )
            )
            continue
        if mapping.kind == "text":
            expected = str(mapping.value) if mapping.value is not None else ""
            ok = _same_text(state.value, expected)
            checks.append(
                FieldCheck(
                    ref=mapping.ref,
                    label=label,
                    kind="text",
                    expected=expected,
                    status="verified" if ok else "mismatch",
                    detail="" if ok else f"page shows: {state.value!r}",
                )
            )
        elif mapping.kind == "select":
            expected = mapping.option_label or (
                str(mapping.value) if mapping.value is not None else ""
            )
            ok = any(_norm(selected) == _norm(expected) for selected in state.selected_options)
            checks.append(
                FieldCheck(
                    ref=mapping.ref,
                    label=label,
                    kind="select",
                    expected=expected,
                    status="verified" if ok else "mismatch",
                    detail=(
                        ""
                        if ok
                        else f"selected: {', '.join(state.selected_options) or '(none)'}"
                    ),
                )
            )
        elif mapping.kind in ("radio", "checkbox"):
            expected_bool = bool(parse_bool(mapping.value))
            ok = state.checked == expected_bool
            checks.append(
                FieldCheck(
                    ref=mapping.ref,
                    label=label,
                    kind=mapping.kind,
                    expected="true" if expected_bool else "false",
                    status="verified" if ok else "mismatch",
                    detail="" if ok else f"page shows checked={state.checked}",
                )
            )
        else:
            checks.append(
                FieldCheck(
                    ref=mapping.ref,
                    label=label,
                    kind=mapping.kind,
                    expected=expected_display,
                    status="missing",
                    detail="Unsupported kind not executed",
                )
            )

    for action in plan.actions:
        fresh_node = doc.find_ref(action.ref)
        label = action.label or (fresh_node.name if fresh_node is not None else action.ref)
        if action.kind == "click":
            flags = fresh_node.flag_set if fresh_node is not None else set()
            pressed = bool(flags & {"pressed", "checked", "selected"})
            checks.append(
                FieldCheck(
                    ref=action.ref,
                    label=label,
                    kind="click",
                    expected=action.value or (fresh_node.name if fresh_node is not None else ""),
                    status="verified" if pressed else "unverified",
                    detail=""
                    if pressed
                    else "Click performed; confirm the selected option on the page.",
                )
            )
        elif action.kind == "type":
            state = states.get(action.ref)
            expected = str(action.value or "")
            ok = bool(
                state is not None
                and expected.strip()
                and expected.strip().casefold() in state.value.casefold()
            )
            checks.append(
                FieldCheck(
                    ref=action.ref,
                    label=label,
                    kind="type",
                    expected=expected,
                    status="verified" if ok else "unverified",
                    detail=""
                    if ok
                    else "Typed; confirm the value on the page.",
                )
            )

    pre_alerts = set(page_alerts(pre_doc)) if pre_doc else set()
    new_alerts = [alert for alert in page_alerts(doc) if alert not in pre_alerts]

    return VerificationReport(
        checks=checks,
        still_required=still_required(doc),
        page_errors=new_alerts,
        skipped=list(plan.skipped),
        questions=list(plan.questions),
        fill_errors=list(fill_errors or []),
    )


async def execute_and_verify(
    plan: FillPlan,
    hands: BrowserHands,
    *,
    workspace: Path | None = None,
) -> VerificationReport:
    pre_snapshot = hands.raw_snapshot
    fill_errors = await execute_plan(plan, hands, workspace=workspace)
    await hands.snapshot()  # fresh snapshot for verification
    report = verify_plan(
        plan,
        hands.raw_snapshot,
        pre_snapshot=pre_snapshot,
        fill_errors=fill_errors,
    )
    hands.last_plan = plan
    hands.last_report = report
    return report
