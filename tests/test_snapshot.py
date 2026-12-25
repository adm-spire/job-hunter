from __future__ import annotations

from jobhunter.snapshot import (
    compact_snapshot,
    field_label,
    field_states,
    kind_for_ref,
    page_alerts,
    parse_snapshot,
    radio_options,
    select_option_names,
    still_required,
)


def test_parse_page_metadata(snapshot_text: str) -> None:
    doc = parse_snapshot(snapshot_text)
    assert doc.page_url == "https://careers.example.com/apply/123"
    assert doc.page_title == "Software Engineer - Application"
    assert doc.roots


def test_compact_keeps_fields_labels_options_and_drops_noise(snapshot_text: str) -> None:
    compact = compact_snapshot(snapshot_text)
    assert "Page Title: Software Engineer - Application" in compact
    assert "Page URL: https://careers.example.com/apply/123" in compact
    for expected in [
        'heading "Personal Information"',
        "text: First Name *",
        'textbox "First Name *" [required] [ref=e20]',
        'textbox "Email" [ref=e22]: old@example.com',
        'combobox "Country" [ref=e26]',
        'option "India"',
        'option "Select" [selected]',
        'radio "Yes, authorized" [ref=e29]',
        'checkbox "Willing to relocate" [ref=e32]',
        "group \"Work Authorization\"",
        "/placeholder: MM/YYYY",
        'heading "Education"',
        'button "Resume"',
        'button "Submit application"',
    ]:
        assert expected in compact

    # Static prose, navigation, links, and footer are dropped.
    assert "great engineer" not in compact
    assert "Home" not in compact
    assert "equal opportunity employer" not in compact
    assert "Careers at Example" not in compact

    # Buttons keep refs; headings/containers do not.
    assert 'button "Resume" [ref=e47]' in compact
    assert "[ref=e3]" not in compact  # banner heading
    assert 'button "Submit application" [ref=e48]' in compact
    assert 'button "Add another education" [ref=e41]' in compact


def test_compact_caps_long_option_lists() -> None:
    options = "\n".join(f'        - option "Option {i}"' for i in range(1, 81))
    raw = (
        "### Page\n- Page Title: T\n### Snapshot r1\n```yaml\n"
        "- main [ref=e1]:\n"
        '  - combobox "Numbers" [ref=e2]:\n'
        f"{options}\n"
        "```\n"
    )
    compact = compact_snapshot(raw, max_options=5)
    assert 'option "Option 1"' in compact
    assert 'option "Option 5"' in compact
    assert 'option "Option 6"' not in compact
    assert "[75 more options omitted]" in compact
    # raw options are still available for validation
    assert "Option 80" in select_option_names(raw, "e2")


def test_compact_truncates_long_text_and_drops_paragraph() -> None:
    raw = (
        "### Snapshot r1\n```yaml\n"
        "- main [ref=e1]:\n"
        "  - paragraph [ref=e2]: " + "prose " * 50 + "\n"
        "  - text: " + "x" * 200 + "\n"
        "  - heading \"Short heading\" [level=2] [ref=e3]\n"
        "```\n"
    )
    compact = compact_snapshot(raw, max_text_length=40)
    assert "prose prose" not in compact
    assert "x" * 41 not in compact
    assert "…" in compact
    assert 'heading "Short heading"' in compact


def test_value_from_child_text_under_placeholder_field() -> None:
    raw = (
        "### Snapshot r1\n```yaml\n"
        "- main [ref=e1]:\n"
        '  - textbox "Start Date" [ref=e9]:\n'
        "    - /placeholder: MM/YYYY\n"
        "    - text: 08/2021\n"
        "```\n"
    )
    states = field_states(raw)
    assert states["e9"].value == "08/2021"
    compact = compact_snapshot(raw)
    assert 'textbox "Start Date" [ref=e9]' in compact
    assert "/placeholder: MM/YYYY" in compact
    assert "text: 08/2021" in compact


def test_field_states(snapshot_text: str) -> None:
    states = field_states(snapshot_text)
    assert states["e20"].kind == "text"
    assert states["e20"].name == "First Name *"
    assert states["e20"].required is True
    assert states["e20"].value == ""
    assert states["e22"].value == "old@example.com"
    assert states["e26"].kind == "select"
    assert states["e26"].selected_options == ["Select"]
    assert states["e29"].kind == "radio"
    assert states["e29"].checked is False
    assert states["e32"].kind == "checkbox"
    assert states["e32"].checked is False
    assert states["e38"].selected_options == []
    assert "e40" not in states  # spinbutton is not a supported fill kind


def test_lookup_helpers(snapshot_text: str) -> None:
    assert kind_for_ref(snapshot_text, "e20") == "text"
    assert kind_for_ref(snapshot_text, "e26") == "select"
    assert kind_for_ref(snapshot_text, "e29") == "radio"
    assert kind_for_ref(snapshot_text, "e32") == "checkbox"
    assert kind_for_ref(snapshot_text, "e47") is None
    assert kind_for_ref(snapshot_text, "e999") is None
    assert field_label(snapshot_text, "e20") == "First Name *"
    assert field_label(snapshot_text, "e999") == "e999"

    assert select_option_names(snapshot_text, "e26") == [
        "Select",
        "India",
        "United States",
        "Germany",
    ]
    assert set(select_option_names(snapshot_text, "e38")) == {"Select", "Bachelor's", "Master's"}

    radios = [node.ref for node in radio_options(snapshot_text, "e29")]
    assert radios == ["e29", "e31"]
    radios_from_group = [node.ref for node in radio_options(snapshot_text, "e27")]
    assert radios_from_group == ["e29", "e31"]
    assert radio_options(snapshot_text, "e20") == []


def test_still_required_and_alerts() -> None:
    raw = (
        "### Snapshot r1\n```yaml\n"
        "- main:\n"
        '  - textbox "Name" [required] [ref=e1]\n'
        '  - textbox "Filled" [required] [ref=e2]: ok\n'
        '  - combobox "Country" [required] [ref=e3]:\n'
        '    - option "Select" [selected]\n'
        '    - option "India"\n'
        '  - checkbox "Accept" [required] [ref=e4]\n'
        "  - alert [ref=e5]:\n"
        "    - text: This field is required\n"
        "  - status [ref=e6]\n"
        "    - text: Saved\n"
        "```\n"
    )
    missing = still_required(raw)
    assert any("Name" in item for item in missing)
    assert any("Country" in item for item in missing)
    assert any("Accept" in item for item in missing)
    assert not any("Filled" in item for item in missing)
    assert page_alerts(raw) == ["This field is required", "Saved"]


def test_compact_preserves_generic_text_labels_for_unlabeled_widgets() -> None:
    raw = (
        "### Snapshot r1\n```yaml\n"
        "- generic [ref=e1]:\n"
        "  - generic [ref=e2]: Where are you currently located?*\n"
        "  - generic [ref=e3]:\n"
        '    - combobox "Start typing..." [ref=e9]\n'
        "  - generic [ref=e4]: Are you authorized to work in this country?*\n"
        "  - group [ref=e5]:\n"
        '    - button "Yes" [ref=e6]\n'
        '    - button "No" [ref=e7]\n'
        "```\n"
    )
    compact = compact_snapshot(raw)
    assert "text: Where are you currently located?*" in compact
    assert 'combobox "Start typing..." [ref=e9]' in compact
    assert "text: Are you authorized to work in this country?*" in compact
    assert 'button "Yes"' in compact and 'button "No"' in compact
    # generic leaf refs are not kept; only fillable field refs stay
    assert "[ref=e2]" not in compact and "[ref=e4]" not in compact


def test_compact_keeps_refs_on_buttons() -> None:
    raw = (
        "### Snapshot r1\n```yaml\n"
        "- main:\n"
        '  - button "Add row" [ref=e1]\n'
        '  - button "Upload File" [ref=e2]\n'
        '  - button "Resume*" [ref=e3]\n'
        '  - button "Submit Application" [ref=e4]\n'
        "```\n"
    )
    compact = compact_snapshot(raw)
    for expected in [
        'button "Add row" [ref=e1]',
        'button "Upload File" [ref=e2]',
        'button "Resume*" [ref=e3]',
        'button "Submit Application" [ref=e4]',
    ]:
        assert expected in compact


def test_field_context_for_labeled_inputs_and_radio_groups() -> None:
    raw = (
        "### Snapshot r1\n```yaml\n"
        "- generic:\n"
        "  - generic [ref=e1]: Gender\n"
        '  - combobox "Select" [ref=e2]:\n'
        '    - option "Male"\n'
        '    - option "Prefer not to say"\n'
        '  - group "Protected Veteran Status" [ref=e3]:\n'
        '    - radio "Prefer not to say" [ref=e4]\n'
        "```\n"
    )
    states = field_states(raw)
    assert states["e2"].context == "Gender"
    assert states["e4"].context == "Protected Veteran Status"
