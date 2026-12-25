from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .profile import resolve_resume_path
from .schemas import FieldMapping, FillPlan, PlannedAction, Question, Skipped
from .snapshot import (
    SnapshotDoc,
    compact_snapshot,  # noqa: F401  (re-exported convenience for callers)
    field_context,
    field_states,
    parse_snapshot,
    radio_options,
    select_option_names,
)

ALLOWED_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "browser_snapshot",
        "browser_fill_form",
        "browser_select_option",
    }
)

# Defense in depth: even if an allowlist entry is added carelessly, these
# substrings must never be bound to an agent. Refs are per-snapshot, so no
# click, navigation, typing, key press, JS evaluation, or shell-like tool is
# needed for fill-only autofill.
BLOCKED_TOOL_PATTERNS: tuple[str, ...] = (
    r"click",
    r"navigate",
    r"press",
    r"key",
    r"hover",
    r"drag",
    r"drop",
    r"evaluate",
    r"run_code",
    r"handle_dialog",
    r"tabs",
    r"close",
    r"resize",
    r"screenshot",
    r"console",
    r"network",
    r"emulate",
    r"wait_for",
    r"browser_find",
    r"(^|_)type(_|$)",
)
_BLOCKED_TOOL_REGEXES = tuple(re.compile(pattern) for pattern in BLOCKED_TOOL_PATTERNS)

REQUIRED_FILL_TOOLS: frozenset[str] = frozenset(
    {"browser_snapshot", "browser_fill_form", "browser_select_option"}
)

# Internal-only tools the policy executor uses for the approved resume upload
# step (click upload control -> file chooser modal -> upload). They are never
# bound to the LLM and are not in ALLOWED_TOOL_NAMES.
EXECUTOR_ONLY_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "browser_click",
        "browser_file_upload",
        "browser_evaluate",
        "browser_hover",
        "browser_type",
    }
)

UPLOAD_CONTROL_PATTERN = re.compile(
    r"(upload|choose\s*file|select\s*file|attach|browse|resume|résumé|\bcv\b)",
    re.IGNORECASE,
)
RESUME_UPLOAD_PATTERN = re.compile(r"(resume|résumé|\bcv\b)", re.IGNORECASE)

LOW_CONFIDENCE_THRESHOLD = 0.4

# Fields that must be asked by default, never guessed or auto-filled.
SENSITIVE_LABEL_PATTERN = re.compile(
    r"("
    r"date\s*of\s*birth|\bdob\b|birth\s*date|birthdate|"
    r"social\s*security|\bssn\b|national\s*(id|identity|insurance)|"
    r"passport|aadha?ar|\bpan\b|taxpayer|\btax\s*id\b|driver'?s?\s*licen[cs]e|"
    r"criminal|legal\s*declaration|"
    r"salary\s*history|current\s*salary|current\s*ctc|previous\s*salary|"
    r"past\s*salary|last\s*drawn|current\s*compensation|present\s*salary|"
    r"\bpassword\b|passcode|\botp\b|one[- ]time|credit\s*card|bank\s*account|"
    r"\bifsc\b|routing\s*number|\biban\b|"
    r"terms\s*(and|&)\s*conditions|terms\s+of\s+(service|use)|privacy|\bconsent\b|"
    r"i\s+confirm|i\s+certify|hereby\s+certify|i\s+declare|i\s+acknowledge|i\s+understand|"
    r"i\s+agree\s+to\s+the\s+(terms|privacy|conditions|certification)|"
    r"acknowledg|signature|initials"
    r")",
    re.IGNORECASE,
)

# Demographic / EEO questions. These are sensitive by default, but the user may
# authorize a "Prefer not to say / decline" option via profile.defaults.eeo_preference.
EEO_LABEL_PATTERN = re.compile(
    r"\b("
    r"gender|sex|race|racial|ethnicity|ethnic|veteran|protected\s+veteran|"
    r"disabilit(?:y|ies)|disabled|sexual\s*orientation|lgbtq?|religion|"
    r"marital\s*status|caste|demographic|self[- ]?identify"
    r")\b",
    re.IGNORECASE,
)

NON_DISCLOSURE_PATTERN = re.compile(
    r"("
    r"prefer\s+not|rather\s+not|decline|don'?t\s+wish|do\s+not\s+wish|"
    r"not\s+to\s+(?:disclose|answer|say|self[- ]?identify)|choose\s+not|"
    r"wish\s+not|no\s+answer|not\s+specified|not\s+disclos|"
    r"will\s+not\s+(?:disclose|answer)|do\s+not\s+want\s+to\s+(?:disclose|answer|say)|"
    r"i\s+don'?t\s+want"
    r")",
    re.IGNORECASE,
)


def is_eeo_label(label: str | None) -> bool:
    return bool(label and EEO_LABEL_PATTERN.search(label))


def is_sensitive_label(label: str | None) -> bool:
    return bool(label and (SENSITIVE_LABEL_PATTERN.search(label) or EEO_LABEL_PATTERN.search(label)))


def _is_decline_choice(mapping: FieldMapping, state: Any) -> bool:
    if mapping.kind == "radio":
        chosen = state.name or ""
    elif mapping.kind == "select":
        chosen = mapping.option_label or (str(mapping.value) if mapping.value is not None else "")
    elif mapping.kind == "text":
        chosen = str(mapping.value or "")
    else:
        return False
    return bool(chosen.strip() and NON_DISCLOSURE_PATTERN.search(chosen))


def _tool_name(tool: Any) -> str:
    if isinstance(tool, dict):
        return str(tool.get("name", ""))
    return str(getattr(tool, "name", "") or "")


def is_blocked_tool_name(name: str | None) -> bool:
    return any(regex.search(name or "") for regex in _BLOCKED_TOOL_REGEXES)

# Clicks that are never allowed from a planned action or exploration tool.
DANGEROUS_CLICK_PATTERN = re.compile(
    r"("
    r"submit|apply|next|continue|proceed|send|pay|buy|delete|remove|save|withdraw|"
    r"back|previous|sign\s*in|log\s*in|sign\s*up|register|create\s*account|logout|"
    r"confirm|accept|agree|terms|privacy|consent|password|passcode|\botp\b|"
    r"upload|choose\s*file|select\s*file|attach|browse|resume|résumé|\bcv\b"
    r")",
    re.IGNORECASE,
)
_EXPLORER_ANSWER_BUTTON_RE = re.compile(r"^(yes|no|true|false|y|n)$", re.IGNORECASE)


def validate_click_target(
    snapshot_text: str, ref: str, *, explorer: bool = False
) -> tuple[Any | None, str]:
    """Validate a safe clickable control. Returns (node, error)."""
    doc = parse_snapshot(snapshot_text)
    node = doc.find_ref(ref)
    if node is None:
        return None, "Click target ref not found in the current snapshot"
    if node.role not in ("button", "combobox"):
        return None, f"Click target is not a button/control (role: {node.role})"
    name = (node.name or "").strip()
    if DANGEROUS_CLICK_PATTERN.search(name):
        return None, f"Clicking '{name}' is blocked (submit/navigation/upload/destructive control)"
    if explorer and _EXPLORER_ANSWER_BUTTON_RE.match(name):
        return None, f"Explorer cannot click answer option '{name}'; use an action after approval"
    return node, ""


def validate_type_target(snapshot_text: str, ref: str) -> tuple[Any | None, str]:
    """Validate a field that may be typed into. Returns (node, error)."""
    doc = parse_snapshot(snapshot_text)
    node = doc.find_ref(ref)
    if node is None:
        return None, "Type target ref not found in the current snapshot"
    if node.role not in ("textbox", "searchbox", "combobox"):
        return None, f"Type target is not a text field/combobox (role: {node.role})"
    context = field_context(doc, ref)
    text = f"{node.name or ''} {context}"
    if re.search(r"\bpassword\b|passcode|\botp\b|\bcvv\b", text, re.IGNORECASE):
        return None, "Typing into password/OTP fields is never allowed"
    return node, ""

def is_tool_allowed(name: str | None) -> bool:
    if not name or name not in ALLOWED_TOOL_NAMES:
        return False
    return not is_blocked_tool_name(name)


def is_executor_tool_allowed(name: str | None) -> bool:
    if not name:
        return False
    if name in EXECUTOR_ONLY_TOOL_NAMES:
        return True
    return is_tool_allowed(name)


def assert_executor_tool_allowed(name: str) -> None:
    if not is_executor_tool_allowed(name):
        raise PermissionError(f"Tool '{name}' is not allowed for the JobHunter executor")


def filter_executor_tools(tools: Iterable[Any]) -> list[Any]:
    """Tools allowed only inside the policy executor, never bound to the LLM."""
    return [
        tool
        for tool in tools
        if _tool_name(tool) in EXECUTOR_ONLY_TOOL_NAMES
    ]


def assert_tool_allowed(name: str) -> None:
    if not is_tool_allowed(name):
        raise PermissionError(f"Tool '{name}' is not allowed by JobHunter policy")


def filter_tools(tools: Iterable[Any]) -> list[Any]:
    """Return only allowlisted tools whose names match no blocked pattern."""
    return [tool for tool in tools if is_tool_allowed(_tool_name(tool))]


class ApprovalGate:
    """Approval gate for fill execution.

    Fill is blocked unless explicitly approved; dry-run never approves.
    """

    def __init__(
        self,
        *,
        dry_run: bool = False,
        assume_yes: bool = False,
        confirm: Callable[[FillPlan], bool] | None = None,
    ) -> None:
        self.dry_run = dry_run
        self.assume_yes = assume_yes
        self.confirm = confirm

    def approve_fill(self, plan: FillPlan) -> bool:
        if self.dry_run:
            return False
        if self.assume_yes:
            return True
        if self.confirm is None:
            raise PermissionError("Fill requires explicit user approval")
        return bool(self.confirm(plan))

    @staticmethod
    def assert_approved(approved: bool) -> None:
        if not approved:
            raise PermissionError("Fill blocked: approval not granted")


def _norm(text: str) -> str:
    return " ".join(str(text).casefold().strip().split())


def parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().casefold()
    if text in {"true", "yes", "y", "1", "checked", "on", "agree"}:
        return True
    if text in {"false", "no", "n", "0", "unchecked", "off"}:
        return False
    return None


def _match_option(answer: str, options: list[str]) -> str | None:
    if not options:
        return None
    target = _norm(answer)
    for option in options:
        if _norm(option) == target:
            return option
    contains = [opt for opt in options if target and (target in _norm(opt) or _norm(opt) in target)]
    if len(contains) == 1:
        return contains[0]
    return None


def _match_radio(answer: str, radios: list[Any]) -> Any | None:
    target = _norm(answer)
    named = [r for r in radios if getattr(r, "ref", None) and (r.name or r.value)]
    for radio in named:
        if _norm(radio.name or radio.value or "") == target:
            return radio
    contains = [
        r
        for r in named
        if target and (target in _norm(r.name or r.value or "") or _norm(r.name or r.value or "") in target)
    ]
    if len(contains) == 1:
        return contains[0]
    return None


def sanitize_plan(
    plan: FillPlan,
    snapshot_text: str,
    *,
    profile: Any | None = None,
    workspace: Path | None = None,
) -> FillPlan:
    """Enforce policy invariants on a mapper-produced FillPlan.

    - drops mappings whose refs do not exist or whose kind does not match the page
    - demotes sensitive/legal/EEO/salary-history/consent/low-confidence fields to questions
    - never allows file upload mappings (manual in v1)
    - validates select options against the raw snapshot
    - deduplicates refs
    """
    doc = parse_snapshot(snapshot_text)
    states = field_states(doc)
    new_fill: list[FieldMapping] = []
    new_questions: list[Question] = []
    new_skipped: list[Skipped] = []

    seen_question_refs: set[str] = set()
    seen_question_keys: set[tuple[str | None, str]] = set()
    seen_skipped: set[tuple[str | None, str, str]] = set()
    seen_fill_refs: set[str] = set()

    def add_question(q: Question) -> None:
        key = (q.ref, q.question)
        if key in seen_question_keys:
            return
        if q.ref and q.ref in seen_question_refs:
            return
        seen_question_keys.add(key)
        if q.ref:
            seen_question_refs.add(q.ref)
        new_questions.append(q)

    def add_skipped(s: Skipped) -> None:
        key = (s.ref, s.label, s.reason)
        if key in seen_skipped:
            return
        seen_skipped.add(key)
        new_skipped.append(s)

    for q in plan.questions:
        add_question(q)
    for s in plan.skipped:
        add_skipped(s)

    for mapping in plan.fill:
        ref = (mapping.ref or "").strip()
        if not ref:
            add_skipped(Skipped(ref=mapping.ref, label="", reason="Mapping has no field ref"))
            continue
        state = states.get(ref)
        node = doc.find_ref(ref)
        label = state.label if state else (node.label if node else ref)
        field_text = f"{state.name} {state.context}".strip() if state else label

        if ref in seen_question_refs:
            add_skipped(Skipped(ref=ref, label=label, reason="Field already has an open question"))
            continue
        if mapping.kind == "file":
            if node is None:
                add_skipped(Skipped(ref=ref, label=label, reason="Field ref not found in current snapshot"))
                continue
            upload_label = node.name or node.value or label
            context = field_context(doc, ref)
            upload_text = f"{upload_label} {context}".strip()
            if is_sensitive_label(upload_text):
                add_question(
                    Question(
                        ref=ref,
                        label=context or upload_label,
                        question=(
                            f"Please attach '{context or upload_label}' yourself "
                            "(never auto-uploaded for safety)."
                        ),
                        why="sensitive",
                    )
                )
                continue
            if node.role != "button" or not UPLOAD_CONTROL_PATTERN.search(upload_label):
                add_skipped(
                    Skipped(
                        ref=ref,
                        label=upload_label,
                        reason="Not an upload control in the current snapshot; attach manually.",
                    )
                )
                continue
            if not RESUME_UPLOAD_PATTERN.search(upload_text):
                add_skipped(
                    Skipped(
                        ref=ref,
                        label=upload_label,
                        reason="Only resume/CV uploads are automated; attach other documents manually.",
                    )
                )
                continue
            if not str(mapping.source or "").startswith("profile.documents"):
                add_skipped(
                    Skipped(
                        ref=ref,
                        label=upload_label,
                        reason="Resume upload mapping must cite profile.documents; attach manually.",
                    )
                )
                continue
            if profile is None or workspace is None:
                add_skipped(
                    Skipped(
                        ref=ref,
                        label=upload_label,
                        reason="Resume upload requires profile document resolution; attach manually.",
                    )
                )
                continue
            selection = str(mapping.value or "default_resume")
            resolved, error = resolve_resume_path(profile, workspace, selection)
            if resolved is None:
                add_skipped(
                    Skipped(
                        ref=ref,
                        label=upload_label,
                        reason=error or "Resume file not available in profile.documents; attach manually.",
                    )
                )
                continue
            try:
                relative = resolved.relative_to(Path(workspace).resolve()).as_posix()
            except ValueError:
                add_skipped(
                    Skipped(
                        ref=ref,
                        label=upload_label,
                        reason="Resume path is outside the workspace; attach manually.",
                    )
                )
                continue
            if ref in seen_fill_refs:
                add_skipped(Skipped(ref=ref, label=upload_label, reason="Duplicate mapping for the same field"))
                continue
            seen_fill_refs.add(ref)
            new_fill.append(
                mapping.model_copy(update={"ref": ref, "value": relative, "kind": "file"})
            )
            continue
        if state is None:
            if node is not None and node.role not in ("textbox", "searchbox", "checkbox", "radio", "combobox", "listbox"):
                add_skipped(
                    Skipped(
                        ref=ref,
                        label=label,
                        reason="Not an auto-fillable field (manual widget)",
                    )
                )
            else:
                add_skipped(Skipped(ref=ref, label=label, reason="Field ref not found in current snapshot"))
            continue
        if state.disabled:
            add_skipped(Skipped(ref=ref, label=label, reason="Field is disabled"))
            continue
        if mapping.kind != state.kind:
            add_skipped(
                Skipped(
                    ref=ref,
                    label=label,
                    reason=f"Field type mismatch: plan says {mapping.kind}, page shows {state.kind}",
                )
            )
            continue
        is_eeo = is_eeo_label(field_text)
        allowed_eeo_decline = (
            is_eeo
            and mapping.source == "profile.defaults.eeo_preference"
            and _is_decline_choice(mapping, state)
        )
        if is_sensitive_label(field_text) and mapping.source not in ("user_inline", "user_reply") and not allowed_eeo_decline:
            question_label = state.context if is_eeo and state.context else label
            add_question(
                Question(
                    ref=ref,
                    label=question_label,
                    question=(
                        f"Please provide '{question_label}' manually"
                        + (
                            " or choose a 'Prefer not to say / decline' option."
                            if is_eeo
                            else " (never auto-filled for safety)."
                        )
                    ),
                    why="sensitive",
                )
            )
            continue
        if mapping.confidence < LOW_CONFIDENCE_THRESHOLD:
            add_question(
                Question(
                    ref=ref,
                    label=label,
                    question=f"Low-confidence match for '{label}'. Enter a value or leave it for manual entry.",
                    why="ambiguous",
                )
            )
            continue
        if ref in seen_fill_refs:
            add_skipped(Skipped(ref=ref, label=label, reason="Duplicate mapping for the same field"))
            continue

        if mapping.kind == "text":
            if mapping.value is None or not str(mapping.value).strip():
                add_skipped(Skipped(ref=ref, label=label, reason="No text value to fill"))
                continue
            cleaned = mapping.model_copy(update={"ref": ref})
        elif mapping.kind == "select":
            candidate = mapping.option_label or (str(mapping.value) if mapping.value is not None else "")
            candidate = candidate.strip()
            options = select_option_names(doc, ref)
            if not candidate:
                add_skipped(Skipped(ref=ref, label=label, reason="No option selected"))
                continue
            if not options:
                add_skipped(
                    Skipped(
                        ref=ref,
                        label=label,
                        reason=(
                            "Custom dropdown/autocomplete has no selectable options in the "
                            "snapshot; pick it manually."
                        ),
                    )
                )
                continue
            matched = _match_option(candidate, options)
            if matched is None:
                add_question(
                    Question(
                        ref=ref,
                        label=label,
                        question=(
                            f"Option '{candidate}' was not found for '{label}'. "
                            "Pick the correct option manually or answer here."
                        ),
                        why="ambiguous",
                    )
                )
                continue
            chosen = matched
            cleaned = mapping.model_copy(update={"ref": ref, "value": chosen, "option_label": chosen})
        elif mapping.kind == "radio":
            truthy = parse_bool(mapping.value)
            if truthy is False or (mapping.value is not None and truthy is None and not str(mapping.value).strip()):
                add_skipped(Skipped(ref=ref, label=label, reason="Radio option not selected"))
                continue
            cleaned = mapping.model_copy(update={"ref": ref, "value": True})
        else:  # checkbox
            truthy = parse_bool(mapping.value)
            if truthy is None:
                add_skipped(Skipped(ref=ref, label=label, reason="Checkbox value must be true or false"))
                continue
            cleaned = mapping.model_copy(update={"ref": ref, "value": truthy})

        seen_fill_refs.add(ref)
        new_fill.append(cleaned)

    # Planned custom interactions (clicks/typing) proposed by the mapper or the
    # answer-interpreter subagent; executed only after HITL approval.
    new_actions: list[PlannedAction] = []
    seen_actions: set[tuple[str, str, str]] = set()
    for action in plan.actions:
        ref = (action.ref or "").strip()
        node = doc.find_ref(ref) if ref else None
        if node is None:
            add_skipped(
                Skipped(
                    ref=ref or action.ref,
                    label=action.label,
                    reason="Action target ref not found in the current snapshot",
                )
            )
            continue
        context = field_context(doc, ref)
        label = action.label or node.name or node.label
        field_text = f"{node.name or ''} {context}".strip()
        value = str(action.value or "").strip()
        if action.kind == "click":
            checked_node, error = validate_click_target(snapshot_text, ref)
            if checked_node is None:
                add_skipped(
                    Skipped(ref=ref, label=label, reason=f"Action blocked: {error}")
                )
                continue
            chosen = node.name or ""
        elif action.kind == "type":
            if not value:
                add_skipped(
                    Skipped(ref=ref, label=label, reason="Type action has no text")
                )
                continue
            checked_node, error = validate_type_target(snapshot_text, ref)
            if checked_node is None:
                add_skipped(
                    Skipped(ref=ref, label=label, reason=f"Action blocked: {error}")
                )
                continue
            chosen = value
        else:
            add_skipped(
                Skipped(ref=ref, label=label, reason=f"Unsupported action kind: {action.kind}")
            )
            continue

        is_eeo = is_eeo_label(field_text)
        allowed_user = action.source in ("user_reply", "user_inline")
        allowed_eeo = (
            is_eeo
            and action.source == "profile.defaults.eeo_preference"
            and bool(NON_DISCLOSURE_PATTERN.search(chosen))
        )
        if is_sensitive_label(field_text) and not allowed_user and not allowed_eeo:
            add_question(
                Question(
                    ref=ref,
                    label=context if is_eeo and context else label,
                    question=(
                        f"Please handle '{context if is_eeo and context else label}' manually"
                        + (
                            " or choose a 'Prefer not to say / decline' option."
                            if is_eeo
                            else " (never auto-acted for safety)."
                        )
                    ),
                    why="sensitive",
                )
            )
            continue

        key = (action.kind, ref, value if action.kind == "type" else "")
        if key in seen_actions:
            continue
        seen_actions.add(key)
        new_actions.append(action.model_copy(update={"ref": ref, "label": label}))

    return FillPlan(
        fill=new_fill,
        actions=new_actions,
        questions=new_questions,
        skipped=new_skipped,
    )


def apply_inline_answer(
    plan: FillPlan,
    question: Question,
    answer: str,
    snapshot_text: str,
) -> tuple[FillPlan, bool, str]:
    """Turn an inline answer to a question into a user-sourced field mapping.

    Returns (updated_plan, success, message). If the answer cannot be mapped to
    a page field, the question is replaced by a Skipped entry for manual action.
    """
    updated = plan.model_copy(deep=True)
    answer = (answer or "").strip()
    try:
        idx = next(
            i
            for i, q in enumerate(updated.questions)
            if q.question == question.question and q.ref == question.ref and q.why == question.why
        )
        updated.questions.pop(idx)
    except StopIteration:
        pass
    label = question.label or (question.ref or "")
    if not answer:
        updated.questions.append(question)
        return updated, False, "No answer provided."

    def fail(reason: str) -> tuple[FillPlan, bool, str]:
        updated.skipped.append(Skipped(ref=question.ref, label=label, reason=reason))
        return updated, False, reason

    if not question.ref:
        return fail("Answered inline but no field ref was found; fill it manually.")

    doc: SnapshotDoc = parse_snapshot(snapshot_text)
    node = doc.find_ref(question.ref)
    if node is None:
        return fail("Field ref not found in the current snapshot; fill it manually.")

    role = node.role
    mapping: FieldMapping | None = None
    if role in ("textbox", "searchbox"):
        mapping = FieldMapping(
            ref=node.ref or question.ref,
            kind="text",
            value=answer,
            confidence=1.0,
            source="user_inline",
            reason="Answered inline by user",
        )
    elif role in ("combobox", "listbox"):
        options = select_option_names(doc, node.ref or question.ref)
        matched = _match_option(answer, options)
        if matched is None:
            return fail(
                f"Option '{answer}' was not found in the dropdown options; choose it manually."
            )
        mapping = FieldMapping(
            ref=node.ref or question.ref,
            kind="select",
            value=matched,
            option_label=matched,
            confidence=1.0,
            source="user_inline",
            reason="Answered inline by user",
        )
    elif role in ("checkbox", "switch"):
        truthy = parse_bool(answer)
        if truthy is None:
            return fail("Could not interpret the answer as yes/no for a checkbox; set it manually.")
        mapping = FieldMapping(
            ref=node.ref or question.ref,
            kind="checkbox",
            value=truthy,
            confidence=1.0,
            source="user_inline",
            reason="Answered inline by user",
        )
    elif role == "radio":
        radios = radio_options(doc, node.ref or question.ref)
        matched_radio = _match_radio(answer, radios)
        if matched_radio is None:
            return fail(
                f"Could not match '{answer}' to a radio option; select it manually."
            )
        mapping = FieldMapping(
            ref=matched_radio.ref,
            kind="radio",
            value=True,
            confidence=1.0,
            source="user_inline",
            reason="Answered inline by user",
        )
    elif role in ("button", "link"):
        return fail("This control needs a manual click (e.g. file upload or custom widget).")
    else:
        radios = radio_options(doc, node.ref or question.ref)
        if radios:
            matched_radio = _match_radio(answer, radios)
            if matched_radio is None:
                return fail(
                    f"Could not match '{answer}' to a radio option; select it manually."
                )
            mapping = FieldMapping(
                ref=matched_radio.ref,
                kind="radio",
                value=True,
                confidence=1.0,
                source="user_inline",
                reason="Answered inline by user",
            )
        else:
            return fail("Field requires manual interaction (widget needs a click).")

    if mapping is None:
        return fail("Could not map the answer to a field; fill it manually.")
    updated.fill = [m for m in updated.fill if m.ref != mapping.ref]
    updated.fill.append(mapping)
    return updated, True, f"Will fill '{label}' with: {answer}"
