from __future__ import annotations

import json
from typing import Any, Protocol

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel


class FillUI(Protocol):
    def decide_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]: ...

    def ask_user(self, question: str) -> str: ...

    def show_final(self, text: str) -> None: ...

    def info(self, message: str) -> None: ...

    def error(self, message: str) -> None: ...


class TerminalUI:
    """Interactive terminal UI: tool approval prompts, user questions, final message."""

    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console()

    def decide_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.console.print()
        self.console.print(
            Panel.fit(
                f"Agent wants to run [bold]{escape(name)}[/bold]",
                border_style="yellow",
            )
        )
        rendered = json.dumps(args, ensure_ascii=False, indent=2, default=str)
        self.console.print(escape(rendered))
        while True:
            try:
                choice = input(
                    "Press Enter to approve, type 'n' to reject, or 'e' to edit arguments: "
                ).strip().lower()
            except EOFError:
                choice = "n"
            if choice == "e":
                try:
                    raw = input("Edited arguments as JSON: ")
                    edited = json.loads(raw)
                except (EOFError, json.JSONDecodeError) as exc:
                    self.error(f"Invalid JSON: {exc}")
                    continue
                if not isinstance(edited, dict):
                    self.error("Edited arguments must be a JSON object.")
                    continue
                return {
                    "type": "edit",
                    "edited_action": {"name": name, "args": edited},
                }
            if choice in ("n", "no"):
                return {"type": "reject", "message": "User rejected the tool call."}
            return {"type": "approve"}

    def ask_user(self, question: str) -> str:
        self.console.print()
        self.console.print(Panel.fit(escape(question), title="Agent question", border_style="cyan"))
        try:
            answer = input("Your answer (blank = leave for manual entry): ").strip()
        except EOFError:
            answer = ""
        return answer or "(no answer; leave this field for manual entry)"

    def show_final(self, text: str) -> None:
        self.console.print()
        if text.strip():
            self.console.print(escape(text.strip()))
        else:
            self.console.print("Done.")

    def info(self, message: str) -> None:
        self.console.print(f"[cyan]{escape(message)}[/cyan]")

    def error(self, message: str) -> None:
        self.console.print(f"[red]{escape(message)}[/red]")


class SilentUI:
    """Test double with scripted tool-decision and user-answer behavior."""

    def __init__(
        self,
        *,
        auto_approve: bool = True,
        decisions: list[dict[str, Any]] | None = None,
        answers: list[str] | None = None,
        default_answer: str = "Test answer",
    ):
        self.auto_approve = auto_approve
        self.decisions = list(decisions or [])
        self.answers = list(answers or [])
        self.default_answer = default_answer
        self.tool_calls: list[tuple[str, dict[str, Any]]] = []
        self.questions: list[str] = []
        self.final_messages: list[str] = []
        self.messages: list[str] = []

    def decide_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.tool_calls.append((name, args))
        if self.decisions:
            decision = self.decisions.pop(0)
            if isinstance(decision, str):
                return {"type": decision}
            return decision
        if self.auto_approve:
            return {"type": "approve"}
        return {"type": "reject", "message": "User rejected the tool call."}

    def ask_user(self, question: str) -> str:
        self.questions.append(question)
        if self.answers:
            return self.answers.pop(0)
        return self.default_answer

    def show_final(self, text: str) -> None:
        self.final_messages.append(text)

    def info(self, message: str) -> None:
        self.messages.append(message)

    def error(self, message: str) -> None:
        self.messages.append(message)
