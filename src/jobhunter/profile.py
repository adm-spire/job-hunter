from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from .schemas import AnswerEntry, AnswersFile, PortalNote, Profile


class ProfileError(Exception):
    """Raised when a local data file is missing or invalid."""


def _read_yaml(path: Path) -> Any:
    if not path.exists():
        raise ProfileError(f"File not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ProfileError(f"Invalid YAML in {path}: {exc}") from exc
    return {} if data is None else data


def load_profile(path: Path) -> Profile:
    data = _read_yaml(path)
    if not isinstance(data, dict):
        raise ProfileError(f"Expected a mapping in {path}")
    try:
        return Profile.model_validate(data)
    except ValidationError as exc:
        raise ProfileError(f"Invalid profile {path}:\n{exc}") from exc


def load_answers(path: Path) -> AnswersFile:
    if not path.exists():
        return AnswersFile()
    data = _read_yaml(path)
    if not isinstance(data, dict):
        raise ProfileError(f"Expected a mapping in {path}")
    try:
        return AnswersFile.model_validate(data)
    except ValidationError as exc:
        raise ProfileError(f"Invalid answers file {path}:\n{exc}") from exc


def _write_yaml(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def save_answers(path: Path, answers: AnswersFile) -> None:
    _write_yaml(path, answers.model_dump(mode="json"))


def add_answer(
    path: Path,
    question: str,
    answer: str,
    *,
    mode: str = "fixed",
    variants: list[Any] | None = None,
) -> AnswerEntry:
    question = question.strip()
    if not question:
        raise ProfileError("Question must not be empty")
    if mode not in ("fixed", "draft"):
        raise ProfileError("mode must be 'fixed' or 'draft'")
    answers = load_answers(path)
    entry = AnswerEntry(
        question=question,
        mode=mode,  # type: ignore[arg-type]
        answer=answer,
        variants=list(variants or []),
    )
    normalised = question.casefold()
    for idx, existing in enumerate(answers.answers):
        if existing.question.strip().casefold() == normalised:
            answers.answers[idx] = entry
            break
    else:
        answers.answers.append(entry)
    save_answers(path, answers)
    return entry


def add_portal_note(path: Path, portal: str, note: str) -> PortalNote:
    answers = load_answers(path)
    entry = PortalNote(portal=portal.strip(), note=note.strip())
    normalised_portal = entry.portal.casefold()
    for idx, existing in enumerate(answers.portal_notes):
        if existing.portal.strip().casefold() == normalised_portal and existing.note == entry.note:
            answers.portal_notes[idx] = entry
            break
    else:
        answers.portal_notes.append(entry)
    save_answers(path, answers)
    return entry


def append_application_log(
    path: Path,
    *,
    company: str,
    role: str,
    url: str = "",
    status: str = "filled",
    notes: str = "",
) -> str:
    clean = lambda value: " ".join(str(value or "").split())  # noqa: E731
    line = (
        f"- {date.today().isoformat()} | {clean(company)} | {clean(role)} | "
        f"{clean(status)} | {clean(url)} | {clean(notes)}"
    ).rstrip(" |")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        path.write_text("# Applications\n\n", encoding="utf-8")
    existing = path.read_text(encoding="utf-8")
    if existing and not existing.endswith("\n"):
        existing += "\n"
    path.write_text(existing + line + "\n", encoding="utf-8")
    return line


def available_resume_files(profile: Profile, workspace: Path) -> list[dict[str, Any]]:
    """Resume files from profile.documents that exist inside the workspace."""
    root = Path(workspace).resolve()
    files: list[dict[str, Any]] = []

    def add(name: str, raw: str | None, tags: list[str], default: bool) -> None:
        if not raw:
            return
        candidate = Path(raw).expanduser()
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
        try:
            relative = resolved.relative_to(root).as_posix()
        except ValueError:
            return
        if not resolved.is_file():
            return
        files.append(
            {
                "name": name or resolved.name,
                "path": relative,
                "absolute_path": str(resolved),
                "tags": list(tags),
                "default": default,
            }
        )

    add("default_resume", profile.documents.default_resume, [], True)
    for doc in profile.documents.resumes:
        add(doc.name, doc.path, doc.tags, False)
    return files


def profile_context_payload(
    profile: Profile,
    answers: AnswersFile,
    workspace: Path,
) -> dict[str, Any]:
    """Complete non-secret context for the browser-operator agent.

    Includes the full profile, saved answers, today's date, and resolved resume
    file paths inside the workspace. sensitive.yaml is never loaded or included.
    """
    return {
        "profile": profile.model_dump(mode="json"),
        "answers": answers.model_dump(mode="json"),
        "today": date.today().isoformat(),
        "resumes": available_resume_files(profile, workspace),
        "workspace_root": str(Path(workspace).resolve()),
    }


def resume_path_issues(profile: Profile, workspace: Path) -> list[str]:
    """Check that resume paths exist and live inside the workspace root."""
    root = Path(workspace).resolve()
    issues: list[str] = []
    paths: list[tuple[str, str]] = []
    if profile.documents.default_resume:
        paths.append(("documents.default_resume", profile.documents.default_resume))
    for idx, doc in enumerate(profile.documents.resumes):
        if doc.path:
            paths.append((f"documents.resumes[{idx}].path", doc.path))
        elif doc.name:
            issues.append(f"documents.resumes[{idx}]: no path set for '{doc.name}'")
    for label, raw in paths:
        candidate = Path(raw).expanduser()
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            issues.append(
                f"{label} is outside the workspace: {raw}. "
                "Move it under data/resumes/ so it stays inside workspace roots."
            )
            continue
        if not resolved.exists():
            hint = ""
            alt = Path("/") / raw.lstrip("/")
            if not candidate.is_absolute() and alt.exists():
                hint = f" (found at '{alt}' — the absolute path is missing its leading '/')"
            issues.append(f"{label} not found: {raw}{hint}")
            continue
        if not resolved.is_file():
            issues.append(f"{label} is not a file: {raw}")
    return issues


def _resume_candidates(profile: Profile, workspace: Path) -> dict[str, Path]:
    root = Path(workspace).resolve()
    mapping: dict[str, Path] = {}

    def register(alias: str, raw: str | None) -> Path | None:
        if not raw:
            return None
        candidate = Path(raw).expanduser()
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            return None
        if not resolved.is_file():
            return None
        key = alias.strip().casefold()
        if key:
            mapping[key] = resolved
        mapping.setdefault(resolved.name.casefold(), resolved)
        mapping.setdefault(resolved.stem.casefold(), resolved)
        mapping.setdefault(str(resolved).casefold(), resolved)
        try:
            mapping.setdefault(resolved.relative_to(root).as_posix().casefold(), resolved)
        except ValueError:
            pass
        return resolved

    if profile.documents.default_resume:
        default = register("default_resume", profile.documents.default_resume)
        if default is not None:
            for alias in ("default", "resume", "cv"):
                mapping.setdefault(alias, default)
    for idx, doc in enumerate(profile.documents.resumes):
        resolved = register(doc.name or f"resume[{idx}]", doc.path)
        if resolved is None:
            continue
        for tag in doc.tags:
            if tag and tag.strip():
                mapping.setdefault(tag.strip().casefold(), resolved)
    return mapping


def resolve_resume_path(
    profile: Profile, workspace: Path, selection: str | None = None
) -> tuple[Path | None, str]:
    """Resolve a profile resume selection to an existing file inside the workspace."""
    candidates = _resume_candidates(profile, workspace)
    if not candidates:
        return None, "No valid resume file is configured in profile.documents."
    key = (selection or "").strip().casefold()
    if not key or key in ("default_resume", "default", "resume", "cv"):
        path = candidates.get("default_resume") or candidates.get("default") or candidates.get("resume")
        if path is not None:
            return path, ""
        path = next(iter(candidates.values()))
        return path, ""
    if key in candidates:
        return candidates[key], ""
    return None, f"Resume '{selection}' is not configured in profile.documents."


def missing_core_fields(profile: Profile) -> list[str]:
    identity = profile.identity
    checks: list[tuple[str, Any]] = [
        ("identity.first_name", identity.first_name),
        ("identity.last_name", identity.last_name),
        ("identity.email", identity.email),
        ("identity.phone", identity.phone),
        ("identity.address.city", identity.address.city),
        ("identity.address.country", identity.address.country),
        ("documents.default_resume", profile.documents.default_resume),
    ]
    missing = []
    for name, value in checks:
        if value is None or (isinstance(value, str) and not value.strip()):
            missing.append(name)
    if not profile.documents.resumes and not profile.documents.default_resume:
        if "documents.default_resume" not in missing:
            missing.append("documents.resumes")
    return missing
