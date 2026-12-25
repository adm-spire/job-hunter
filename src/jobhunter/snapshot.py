from __future__ import annotations

import re
from dataclasses import dataclass, field

FILLABLE_ROLES = frozenset(
    {
        "textbox",
        "searchbox",
        "checkbox",
        "radio",
        "combobox",
        "listbox",
        "slider",
        "spinbutton",
        "switch",
    }
)

_KIND_BY_ROLE = {
    "textbox": "text",
    "searchbox": "text",
    "checkbox": "checkbox",
    "switch": "checkbox",
    "radio": "radio",
    "combobox": "select",
    "listbox": "select",
}

_DROP_ROLES = frozenset(
    {
        "banner",
        "navigation",
        "contentinfo",
        "img",
        "paragraph",
        "link",
        "list",
        "listitem",
        "separator",
        "toolbar",
        "menu",
        "menubar",
        "menuitem",
    }
)

_CONTEXT_LEAF_ROLES = frozenset({"heading", "button", "alert", "status"})
_UPLOAD_BUTTON_RE = re.compile(
    r"(resume|résumé|\bcv\b|upload|choose\s*file|select\s*file|attach|browse)",
    re.IGNORECASE,
)

_KEEP_FLAGS = frozenset(
    {
        "required",
        "checked",
        "selected",
        "disabled",
        "readonly",
        "expanded",
        "pressed",
        "invalid",
        "multiselectable",
    }
)


@dataclass
class SnapshotNode:
    indent: int
    role: str
    name: str | None = None
    ref: str | None = None
    flags: list[str] = field(default_factory=list)
    value: str | None = None
    children: list["SnapshotNode"] = field(default_factory=list)
    parent: "SnapshotNode | None" = field(default=None, repr=False)
    omitted_options: int = 0

    @property
    def flag_set(self) -> set[str]:
        return {f.split("=", 1)[0] for f in self.flags}

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        if self.role == "text" and self.value:
            return self.value
        return self.ref or self.role

    def descendants(self) -> list["SnapshotNode"]:
        out: list[SnapshotNode] = []
        for child in self.children:
            out.append(child)
            out.extend(child.descendants())
        return out


@dataclass
class SnapshotDoc:
    raw: str
    page_url: str = ""
    page_title: str = ""
    roots: list[SnapshotNode] = field(default_factory=list)

    def nodes(self) -> list[SnapshotNode]:
        out: list[SnapshotNode] = []
        for root in self.roots:
            out.append(root)
            out.extend(root.descendants())
        return out

    def find_ref(self, ref: str) -> SnapshotNode | None:
        for node in self.nodes():
            if node.ref == ref:
                return node
        return None


@dataclass
class FieldState:
    ref: str
    role: str
    name: str
    kind: str
    value: str = ""
    checked: bool = False
    selected_options: list[str] = field(default_factory=list)
    required: bool = False
    disabled: bool = False
    flags: set[str] = field(default_factory=set)
    context: str = ""

    @property
    def label(self) -> str:
        return self.name or self.ref


def _field_context(node: SnapshotNode) -> str:
    """Nearest question/legend text for a field (group name or preceding label)."""
    current: SnapshotNode | None = node.parent
    while current is not None:
        if current.role in ("group", "radiogroup") and (current.name or current.value):
            return str(current.name or current.value).strip()
        current = current.parent
    cursor: SnapshotNode | None = node
    for _ in range(3):
        parent = cursor.parent if cursor is not None else None
        if parent is None:
            break
        try:
            idx = parent.children.index(cursor)
        except ValueError:
            break
        for sibling in reversed(parent.children[:idx]):
            if sibling.role == "paragraph":
                continue
            if sibling.role == "text" or (
                sibling.role in ("generic", "heading") and (sibling.name or sibling.value)
            ):
                text = " ".join(str(sibling.name or sibling.value or "").split())
                if text:
                    return text[:200]
                continue
            if (
                sibling.role == "button"
                and sibling.name
                and _UPLOAD_BUTTON_RE.search(sibling.name)
            ):
                continue
            # Any other field/interactive widget owns the preceding label; stop.
            break
        cursor = parent
    return ""


def _unescape(text: str) -> str:
    return text.replace('\\"', '"').replace("\\\\", "\\")


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return _unescape(text[1:-1])
    return text


def _extract_snapshot_yaml(text: str) -> str:
    """Extract the full (non-diff) snapshot tree from a Playwright MCP response."""
    section = re.search(r"### Snapshot[^\n]*\n", text)
    if section:
        rest = text[section.end() :]
        fence = re.search(r"```ya?ml\s*\n(.*?)\n```", rest, re.S)
        if fence:
            return fence.group(1)
        # Section without a fence: take until the next markdown section.
        block = re.split(r"\n### ", rest, maxsplit=1)[0]
        if any(line.lstrip().startswith("- ") for line in block.splitlines()):
            return block
    fence = re.search(r"```ya?ml\s*\n(.*?)\n```", text, re.S)
    if fence:
        return fence.group(1)
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.lstrip().startswith("- ")), None)
    if start is None:
        return ""
    collected: list[str] = []
    for line in lines[start:]:
        if line.lstrip().startswith("#"):
            break
        if line.strip() and not line.lstrip().startswith("- ") and not line.startswith((" ", "\t")):
            break
        collected.append(line)
    return "\n".join(collected)


_LINE_RE = re.compile(r"^(\s*)- (.*)$")
_ROLE_RE = re.compile(r"^([A-Za-z][\w-]*|/[A-Za-z][\w-]*)")
_NAME_RE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"')


def _parse_node(indent: int, content: str) -> SnapshotNode:
    content = content.rstrip()
    role_match = _ROLE_RE.match(content)
    if not role_match:
        return SnapshotNode(indent=indent, role="unknown", value=content)
    role = role_match.group(1)
    rest = content[role_match.end() :]

    if role.startswith("/"):
        value = rest.lstrip()
        if value.startswith(":"):
            value = value[1:].strip()
        return SnapshotNode(indent=indent, role=role, value=_unquote(value) or None)

    name: str | None = None
    name_match = _NAME_RE.match(rest)
    if name_match:
        name = _unescape(name_match.group(1))
        rest = rest[name_match.end() :]

    annotations: list[str] = []
    pos = 0
    while True:
        while pos < len(rest) and rest[pos].isspace():
            pos += 1
        if pos < len(rest) and rest[pos] == "[":
            end = rest.find("]", pos)
            if end == -1:
                break
            annotations.append(rest[pos + 1 : end])
            pos = end + 1
        else:
            break
    remainder = rest[pos:].strip()
    value: str | None = None
    if remainder:
        if remainder.startswith(":"):
            remainder = remainder[1:].strip()
        value = _unquote(remainder) if remainder else None

    ref: str | None = None
    flags: list[str] = []
    for annotation in annotations:
        if annotation.startswith("ref="):
            ref = annotation[4:].strip().strip("\"'")
        else:
            flags.append(annotation)

    if role == "text":
        # `text: First Name *` -> role text, value = label.
        text_value = value
        if text_value is None:
            text_value = name
        return SnapshotNode(indent=indent, role="text", value=text_value)

    return SnapshotNode(
        indent=indent,
        role=role,
        name=name,
        ref=ref,
        flags=flags,
        value=value,
    )


def parse_snapshot(text: str) -> SnapshotDoc:
    page_url = ""
    page_title = ""
    match = re.search(r"^\s*-\s*Page URL:\s*(.+)$", text, re.M)
    if match:
        page_url = match.group(1).strip()
    match = re.search(r"^\s*-\s*Page Title:\s*(.+)$", text, re.M)
    if match:
        page_title = match.group(1).strip()

    yaml_text = _extract_snapshot_yaml(text)
    roots: list[SnapshotNode] = []
    stack: list[SnapshotNode] = []
    for line in yaml_text.splitlines():
        if not line.strip():
            continue
        match = _LINE_RE.match(line)
        if not match:
            continue
        indent = len(match.group(1))
        node = _parse_node(indent, match.group(2))
        while stack and stack[-1].indent >= indent:
            stack.pop()
        if stack:
            node.parent = stack[-1]
            stack[-1].children.append(node)
        else:
            roots.append(node)
        stack.append(node)
    return SnapshotDoc(raw=text, page_url=page_url, page_title=page_title, roots=roots)


def _clean_line(node: SnapshotNode) -> str:
    if node.role == "text":
        return f"text: {node.value or ''}"
    if node.role.startswith("/"):
        return f"{node.role}: {node.value}" if node.value else node.role
    parts = [node.role]
    if node.name:
        parts.append(f'"{_escape(node.name)}"')
    if node.role in FILLABLE_ROLES:
        for flag in node.flags:
            if flag in _KEEP_FLAGS:
                parts.append(f"[{flag}]")
        if node.ref:
            parts.append(f"[ref={node.ref}]")
        line = " ".join(parts)
        if node.value:
            value = " ".join(str(node.value).split())
            line += f": {value}"
        return line
    if node.role == "option":
        if "selected" in node.flag_set:
            parts.append("[selected]")
    if node.role == "button" and node.ref:
        # Keep button refs so the mapper/answer-interpreter can target custom option
        # buttons (Yes/No, decline options) and upload controls; policy blocks
        # clicks on submit/navigation/upload/consent controls.
        parts.append(f"[ref={node.ref}]")
    line = " ".join(parts)
    if node.role in ("alert", "status") and node.value and not node.name:
        line += f": {node.value}"
    return line


def _clone(node: SnapshotNode, children: list[SnapshotNode], omitted: int = 0) -> SnapshotNode:
    copy = SnapshotNode(
        indent=node.indent,
        role=node.role,
        name=node.name,
        ref=node.ref,
        flags=list(node.flags),
        value=node.value,
        children=children,
        omitted_options=omitted,
    )
    for child in children:
        child.parent = copy
    return copy


def _prune(
    node: SnapshotNode,
    *,
    max_options: int,
    max_text_length: int,
    allow_options: bool = False,
) -> SnapshotNode | None:
    role = node.role
    if role == "option":
        return _clone(node, []) if allow_options else None
    if role.startswith("/"):
        if role == "/placeholder" and node.value:
            return _clone(node, [])
        return None
    if role == "text":
        value = " ".join(str(node.value or "").split())
        if not value:
            return None
        if len(value) > max_text_length:
            value = value[: max_text_length - 1].rstrip() + "…"
        return SnapshotNode(indent=node.indent, role="text", value=value)
    if role in ("generic", "group") and not node.children and (node.value or node.name):
        # Some portals (e.g. Ashby) render field labels/question prompts as leaf
        # `generic` nodes holding the text, not associated with the input. Keep them
        # as text labels so the mapper has context for unlabeled widgets.
        value = " ".join(str(node.value or node.name or "").split())
        if not value:
            return None
        if len(value) > max_text_length:
            value = value[: max_text_length - 1].rstrip() + "…"
        return SnapshotNode(indent=node.indent, role="text", value=value)
    if role in _DROP_ROLES:
        return None
    if role in FILLABLE_ROLES:
        is_select = role in ("combobox", "listbox")
        kept_children: list[SnapshotNode] = []
        option_count = 0
        for child in node.children:
            if child.role == "option":
                if not is_select:
                    continue
                option_count += 1
                if len(kept_children) < max_options:
                    kept_children.append(_clone(child, []))
            elif child.role == "/placeholder" and child.value:
                kept_children.append(_clone(child, []))
            elif child.role == "text" and child.value:
                value = " ".join(str(child.value).split())
                if len(value) > max_text_length:
                    value = value[: max_text_length - 1].rstrip() + "…"
                kept_children.append(SnapshotNode(indent=child.indent, role="text", value=value))
        omitted = max(0, option_count - len([c for c in kept_children if c.role == "option"]))
        return _clone(node, kept_children, omitted=omitted)
    if role in _CONTEXT_LEAF_ROLES:
        text = node.name or node.value
        if not text:
            return None
        if role in ("alert", "status") and len(text) > 300:
            node = _clone(node, [])
            node.value = text[:299] + "…"
            node.name = None
            return node
        return node
    # Container: keep only if it has kept descendants.
    kept_children = []
    for child in node.children:
        pruned = _prune(
            child,
            max_options=max_options,
            max_text_length=max_text_length,
            allow_options=role in ("combobox", "listbox"),
        )
        if pruned is not None:
            kept_children.append(pruned)
    if not kept_children:
        return None
    return _clone(node, kept_children)


def _serialize(node: SnapshotNode, depth: int) -> list[str]:
    indent = "  " * depth
    lines = [f"{indent}- {_clean_line(node)}"]
    for child in node.children:
        lines.extend(_serialize(child, depth + 1))
    if node.omitted_options:
        lines.append(f"{indent}  - text: \"[{node.omitted_options} more options omitted]\"")
    return lines


def compact_snapshot(
    text: str,
    *,
    max_options: int = 60,
    max_text_length: int = 120,
) -> str:
    """Compact a Playwright MCP accessibility snapshot for the LLM.

    Keeps headings, short labels, buttons, form fields with their flags/refs,
    dropdown options (capped), placeholders, current values, and alerts. Drops
    links, paragraphs, lists, images, navigation, and static prose. Refs are
    preserved only on fillable fields.
    """
    doc = parse_snapshot(text)
    lines: list[str] = []
    if doc.page_title:
        lines.append(f"Page Title: {doc.page_title}")
    if doc.page_url:
        lines.append(f"Page URL: {doc.page_url}")
    lines.append("Interactive snapshot (refs valid only for the next fill call):")
    tree_lines: list[str] = []
    for root in doc.roots:
        pruned = _prune(root, max_options=max_options, max_text_length=max_text_length)
        if pruned is not None:
            tree_lines.extend(_serialize(pruned, 0))
    if tree_lines:
        lines.extend(tree_lines)
    else:
        lines.append("(no interactive form fields found)")
    return "\n".join(lines)


def field_states(text: str | SnapshotDoc) -> dict[str, FieldState]:
    doc = parse_snapshot(text) if isinstance(text, str) else text
    states: dict[str, FieldState] = {}
    for node in doc.nodes():
        if node.role not in FILLABLE_ROLES or not node.ref:
            continue
        kind = _KIND_BY_ROLE.get(node.role)
        if kind is None:
            continue
        flags = node.flag_set
        selected_options: list[str] = []
        if node.role in ("combobox", "listbox"):
            selected_options = [
                d.name or d.value or ""
                for d in node.descendants()
                if d.role == "option" and "selected" in d.flag_set
            ]
        value = node.value or ""
        if not value:
            child_text = [
                (d.value or "").strip()
                for d in node.children
                if d.role == "text" and (d.value or "").strip()
            ]
            if child_text:
                value = " ".join(child_text)
        states[node.ref] = FieldState(
            ref=node.ref,
            role=node.role,
            name=node.name or "",
            kind=kind,
            value=value,
            checked="checked" in flags,
            selected_options=selected_options,
            required="required" in flags,
            disabled="disabled" in flags,
            flags=flags,
            context=_field_context(node),
        )
    return states


def field_label(text: str | SnapshotDoc, ref: str) -> str:
    doc = parse_snapshot(text) if isinstance(text, str) else text
    node = doc.find_ref(ref)
    if node is None:
        return ref
    if node.role in FILLABLE_ROLES and node.name:
        return node.name
    if node.name:
        return node.name
    return node.label


def field_context(text: str | SnapshotDoc, ref: str) -> str:
    doc = parse_snapshot(text) if isinstance(text, str) else text
    node = doc.find_ref(ref)
    return _field_context(node) if node is not None else ""


def kind_for_ref(text: str | SnapshotDoc, ref: str) -> str | None:
    doc = parse_snapshot(text) if isinstance(text, str) else text
    node = doc.find_ref(ref)
    if node is None:
        return None
    return _KIND_BY_ROLE.get(node.role)


def select_option_names(text: str | SnapshotDoc, ref: str) -> list[str]:
    doc = parse_snapshot(text) if isinstance(text, str) else text
    node = doc.find_ref(ref)
    if node is None:
        return []
    return [
        (d.name or d.value or "")
        for d in node.descendants()
        if d.role == "option" and (d.name or d.value)
    ]


def radio_options(text: str | SnapshotDoc, ref: str) -> list[SnapshotNode]:
    """Return the radio nodes that belong to the same group as `ref`."""
    doc = parse_snapshot(text) if isinstance(text, str) else text
    node = doc.find_ref(ref)
    if node is None:
        return []
    if node.role in ("group", "radiogroup"):
        return [d for d in node.descendants() if d.role == "radio" and d.ref]
    if node.role != "radio" or not node.ref:
        return []
    candidate = [node]
    current = node.parent
    while current is not None:
        radios = [d for d in current.descendants() if d.role == "radio" and d.ref]
        if current.role in ("group", "radiogroup") and radios:
            return radios
        other_fillables = [
            d
            for d in current.descendants()
            if d.ref and d.role in FILLABLE_ROLES and d.role != "radio"
        ]
        if len(radios) >= 2 and not other_fillables:
            return radios
        if radios and not candidate:
            candidate = radios
        current = current.parent
    return candidate


def page_alerts(text: str | SnapshotDoc) -> list[str]:
    doc = parse_snapshot(text) if isinstance(text, str) else text
    alerts: list[str] = []
    for node in doc.nodes():
        if node.role in ("alert", "status"):
            message = (node.name or node.value or "").strip()
            if not message:
                child_text = [
                    (d.value or "").strip()
                    for d in node.descendants()
                    if d.role == "text" and (d.value or "").strip()
                ]
                message = " ".join(child_text).strip()
            if message:
                alerts.append(message)
    return alerts


def still_required(text: str | SnapshotDoc) -> list[str]:
    doc = parse_snapshot(text) if isinstance(text, str) else text
    missing: list[str] = []
    for state in field_states(doc).values():
        if not state.required or state.disabled:
            continue
        unfilled = False
        if state.kind == "text":
            unfilled = not state.value.strip()
        elif state.kind == "select":
            selected = [s for s in state.selected_options if s.strip()]
            unfilled = not selected or selected == ["Select"]
        elif state.kind == "checkbox":
            unfilled = not state.checked
        if unfilled:
            missing.append(f"{state.label} [ref={state.ref}]")
    return missing
