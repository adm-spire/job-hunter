from __future__ import annotations

import json
from typing import Any, Protocol

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from . import policy
from .schemas import FieldMapping, FillPlan, InlineReply, Question, Skipped, VerificationReport
from .snapshot import field_label, parse_snapshot


class FillUI(Protocol):
    def show_plan(self, plan: FillPlan, raw_snapshot: str) -> None: ...

    def collect_answers(self, plan: FillPlan, raw_snapshot: str) -> list[InlineReply]: ...

    def ask_questions(self, plan: FillPlan, raw_snapshot: str) -> FillPlan: ...

    def approve_fill(self, plan: FillPlan) -> bool: ...

    def approve_action(self, name: str, args: dict[str, Any]) -> bool: ...

    def show_report(self, report: VerificationReport) -> None: ...

    def info(self, message: str) -> None: ...

    def error(self, message: str) -> None: ...


class TerminalUI:
    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console()

    @staticmethod
    def _short(value: Any, limit: int = 70) -> str:
        text = "" if value is None else str(value)
        text = " ".join(text.split())
        if len(text) > limit:
            return text[: limit - 1] + "…"
        return text

    def show_plan(self, plan: FillPlan, raw_snapshot: str) -> None:
        self.console.print()
        doc = parse_snapshot(raw_snapshot)
        page_line = ""
        if doc.page_title or doc.page_url:
            page_line = (
                f"{escape(doc.page_title or '(untitled)')}  ·  "
                f"{escape(doc.page_url or '')}\n"
            )
        self.console.print(
            Panel.fit(
                f"{page_line}[bold]Fill plan[/bold]  ·  {len(plan.fill)} to fill  ·  "
                f"{len(plan.questions)} question(s)  ·  {len(plan.skipped)} skipped",
                border_style="cyan",
            )
        )
        if plan.fill:
            table = Table(title="Will fill", show_lines=False)
            table.add_column("Ref", style="dim", no_wrap=True)
            table.add_column("Field")
            table.add_column("Value")
            table.add_column("Confidence", justify="right")
            table.add_column("Source", style="dim")
            table.add_column("Reason", style="dim")
            for mapping in plan.fill:
                label = field_label(raw_snapshot, mapping.ref)
                if mapping.option_label:
                    value = mapping.option_label
                elif mapping.value is None:
                    value = ""
                else:
                    value = str(mapping.value)
                color = "green" if mapping.confidence >= 0.8 else ("yellow" if mapping.confidence >= 0.4 else "red")
                table.add_row(
                    escape(mapping.ref),
                    escape(self._short(label, 40)),
                    escape(self._short(value, 50)),
                    f"[{color}]{mapping.confidence:.2f}[/{color}]",
                    escape(self._short(mapping.source, 30)),
                    escape(self._short(mapping.reason or "", 30)),
                )
            self.console.print(table)
        else:
            self.console.print("[yellow]No fields are planned to be filled.[/yellow]")

        if plan.actions:
            table = Table(title="Custom actions (executed after approval)")
            table.add_column("Ref", style="dim", no_wrap=True)
            table.add_column("Action")
            table.add_column("Target")
            table.add_column("Value")
            table.add_column("Confidence", justify="right")
            table.add_column("Source", style="dim")
            table.add_column("Reason", style="dim")
            for action in plan.actions:
                label = action.label or field_label(raw_snapshot, action.ref)
                color = "green" if action.confidence >= 0.8 else ("yellow" if action.confidence >= 0.4 else "red")
                table.add_row(
                    escape(action.ref),
                    escape(action.kind),
                    escape(self._short(label, 35)),
                    escape(self._short(action.value or "", 35)),
                    f"[{color}]{action.confidence:.2f}[/{color}]",
                    escape(self._short(action.source, 28)),
                    escape(self._short(action.reason or "", 30)),
                )
            self.console.print(table)

        if plan.questions:
            table = Table(title="Questions (answer inline below or leave blank for manual)")
            table.add_column("Ref", style="dim", no_wrap=True)
            table.add_column("Why")
            table.add_column("Field")
            table.add_column("Question")
            for q in plan.questions:
                label = q.label or (field_label(raw_snapshot, q.ref) if q.ref else "")
                table.add_row(
                    escape(q.ref or ""),
                    escape(q.why),
                    escape(self._short(label, 30)),
                    escape(self._short(q.question, 90)),
                )
            self.console.print(table)

        if plan.skipped:
            table = Table(title="Skipped / manual")
            table.add_column("Ref", style="dim", no_wrap=True)
            table.add_column("Field")
            table.add_column("Reason")
            for s in plan.skipped:
                label = s.label or (field_label(raw_snapshot, s.ref) if s.ref else "")
                table.add_row(
                    escape(s.ref or ""),
                    escape(self._short(label, 30)),
                    escape(self._short(s.reason, 70)),
                )
            self.console.print(table)

    def collect_answers(self, plan: FillPlan, raw_snapshot: str) -> list[InlineReply]:
        replies: list[InlineReply] = []
        for question in plan.questions:
            label = question.label or (field_label(raw_snapshot, question.ref) if question.ref else "")
            prompt = f"  Q [{question.why}] {label}: {question.question}\n    Your answer (blank = leave manual): "
            try:
                answer = input(prompt)
            except EOFError:
                return replies
            answer = answer.strip()
            if answer:
                replies.append(
                    InlineReply(
                        ref=question.ref,
                        label=label,
                        question=question.question,
                        answer=answer,
                    )
                )
        try:
            extra = input("  Any other instruction or change for this page? (blank = none): ")
        except EOFError:
            extra = ""
        if extra.strip():
            replies.append(
                InlineReply(
                    label="Additional instruction",
                    question="Additional instruction",
                    answer=extra.strip(),
                )
            )
        return replies

    def ask_questions(self, plan: FillPlan, raw_snapshot: str) -> FillPlan:
        if not plan.questions:
            return plan
        current = plan
        # Copy the list because answers mutate plan.questions.
        for question in list(current.questions):
            label = question.label or (field_label(raw_snapshot, question.ref) if question.ref else "")
            prompt = f"  Q [{question.why}] {label}: {question.question}\n    Answer (blank = leave manual): "
            try:
                answer = input(prompt)
            except EOFError:
                return current
            answer = answer.strip()
            if not answer:
                continue
            current, ok, message = policy.apply_inline_answer(current, question, answer, raw_snapshot)
            self.info(message if ok else f"Could not auto-fill: {message}")
        return current

    def approve_fill(self, plan: FillPlan) -> bool:
        try:
            answer = input(
                f"Fill {len(plan.fill)} field(s) on this page? "
                "Press Enter to approve, or type 'n' to cancel: "
            )
        except EOFError:
            return False
        return answer.strip().lower() in ("", "y", "yes")

    def approve_action(self, name: str, args: dict[str, Any]) -> bool:
        self.console.print()
        self.console.print(Panel.fit(f"Agent wants to run: [bold]{escape(name)}[/bold]", border_style="yellow"))
        self.console.print(escape(json.dumps(args, ensure_ascii=False, indent=2)))
        try:
            answer = input("Approve this action? Press Enter to approve, or type 'n' to cancel: ")
        except EOFError:
            return False
        return answer.strip().lower() in ("", "y", "yes")

    def show_report(self, report: VerificationReport) -> None:
        self.console.print()
        total = len(report.checks)
        verified = report.verified_count
        self.console.print(
            Panel.fit(
                f"[bold]Fill report[/bold]  ·  {verified}/{total} verified  ·  "
                f"{len(report.still_required)} still required  ·  "
                f"{len(report.skipped)} skipped  ·  {len(report.questions)} question(s)",
                border_style="green" if report.problem_count == 0 and not report.fill_errors else "yellow",
            )
        )
        if report.checks:
            table = Table(title="Verification")
            table.add_column("Ref", style="dim", no_wrap=True)
            table.add_column("Field")
            table.add_column("Expected")
            table.add_column("Status")
            table.add_column("Detail", style="dim")
            for check in report.checks:
                color = (
                    "green"
                    if check.status == "verified"
                    else ("yellow" if check.status == "unverified" else "red")
                )
                table.add_row(
                    escape(check.ref),
                    escape(self._short(check.label, 30)),
                    escape(self._short(check.expected, 40)),
                    f"[{color}]{check.status}[/{color}]",
                    escape(self._short(check.detail, 60)),
                )
            self.console.print(table)
        if report.fill_errors:
            self.console.print("[red]Tool errors:[/red]")
            for error in report.fill_errors:
                self.console.print(f"  - {escape(self._short(error, 300))}")
        if report.page_errors:
            self.console.print("[red]New page messages/errors:[/red]")
            for alert in report.page_errors:
                self.console.print(f"  - {escape(self._short(alert, 300))}")
        if report.still_required:
            self.console.print("[yellow]Still required on the page:[/yellow]")
            for item in report.still_required:
                self.console.print(f"  - {escape(item)}")
        if report.questions:
            self.console.print("[yellow]Unanswered questions (handle manually or re-run after adding to answers.yaml):[/yellow]")
            for q in report.questions:
                label = q.label or q.ref or ""
                self.console.print(f"  - {escape(label)}: {escape(q.question)}")
        if report.skipped:
            self.console.print("[dim]Skipped / manual:[/dim]")
            for s in report.skipped:
                label = s.label or s.ref or ""
                self.console.print(f"  - {escape(label)}: {escape(s.reason)}")
        self.console.print(
            "\n[bold]Done.[/bold] Review the page and click Next/Submit yourself. "
            "No clicks or submissions were performed."
        )

    def info(self, message: str) -> None:
        self.console.print(f"[cyan]{escape(message)}[/cyan]")

    def error(self, message: str) -> None:
        self.console.print(f"[red]{escape(message)}[/red]")


class SilentUI:
    """Test double: records interactions and auto-approves according to flags."""

    def __init__(
        self,
        *,
        approve: bool = True,
        question_answers: dict[str, str] | None = None,
        additional_instruction: str | None = None,
    ):
        self.approve = approve
        self.question_answers = question_answers or {}
        self.additional_instruction = additional_instruction
        self.replies: list[InlineReply] = []
        self.plans: list[FillPlan] = []
        self.reports: list[VerificationReport] = []
        self.messages: list[str] = []
        self.action_approvals: list[tuple[str, dict[str, Any]]] = []

    def show_plan(self, plan: FillPlan, raw_snapshot: str) -> None:
        self.plans.append(plan)

    def collect_answers(self, plan: FillPlan, raw_snapshot: str) -> list[InlineReply]:
        replies: list[InlineReply] = []
        for question in plan.questions:
            label = question.label or (question.ref or "")
            answer = (
                self.question_answers.get(label)
                or self.question_answers.get(question.question)
                or (self.question_answers.get(question.ref) if question.ref else None)
            )
            if answer:
                replies.append(
                    InlineReply(
                        ref=question.ref,
                        label=label,
                        question=question.question,
                        answer=str(answer),
                    )
                )
        if self.additional_instruction:
            replies.append(
                InlineReply(
                    label="Additional instruction",
                    question="Additional instruction",
                    answer=self.additional_instruction,
                )
            )
        self.replies.extend(replies)
        return replies

    def ask_questions(self, plan: FillPlan, raw_snapshot: str) -> FillPlan:
        current = plan
        for question in list(current.questions):
            label = question.label or (question.ref or "")
            answer = self.question_answers.get(label) or self.question_answers.get(question.question)
            if answer:
                current, _, message = policy.apply_inline_answer(current, question, answer, raw_snapshot)
                self.messages.append(message)
        return current

    def approve_fill(self, plan: FillPlan) -> bool:
        return self.approve

    def approve_action(self, name: str, args: dict[str, Any]) -> bool:
        self.action_approvals.append((name, args))
        return self.approve

    def show_report(self, report: VerificationReport) -> None:
        self.reports.append(report)

    def info(self, message: str) -> None:
        self.messages.append(message)

    def error(self, message: str) -> None:
        self.messages.append(message)
