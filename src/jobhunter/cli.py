from __future__ import annotations

import asyncio
import os
from pathlib import Path

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

from .agent import MissingAPIKeyError
from .mcp_client import (
    McpError,
    browser_error_hint,
    open_playwright_tools,
    playwright_connection,
    session_name,
    uses_browser_extension,
)
from .profile import (
    ProfileError,
    add_answer,
    load_answers,
    load_profile,
    missing_core_fields,
    resume_path_issues,
)
from .runtime import run_fill
from .ui import TerminalUI

app = typer.Typer(
    help="Personal-use agentic browser autofill assistant (full Playwright MCP tools, per-action approval).",
    no_args_is_help=True,
    add_completion=False,
)
profile_app = typer.Typer(help="Inspect and validate your local profile.", no_args_is_help=True)
answers_app = typer.Typer(help="Manage saved answers.", no_args_is_help=True)
app.add_typer(profile_app, name="profile")
app.add_typer(answers_app, name="answers")

console = Console()
_DATA_DIR_OPTION = typer.Option(None, "--data-dir", help="Directory containing profile.yaml/answers.yaml (default: ./data)")


def _paths(data_dir: Path | None) -> tuple[Path, Path, Path]:
    workspace = Path.cwd()
    data = Path(data_dir) if data_dir else workspace / "data"
    return workspace, data / "profile.yaml", data / "answers.yaml"


def _announce_browser_attach() -> None:
    if not uses_browser_extension():
        return
    name = session_name()
    console.print(
        Panel.fit(
            "[bold]Playwright Extension tab picker[/bold]\n"
            "A connect page will open in Chrome/Edge. Approve the connection and\n"
            "select the tab (or its tab group) that has your job application form.\n"
            f"The controlled tab group is named '{escape(name)}'.\n"
            "If you select nothing you get a blank tab; pick the application tab.\n"
            "Waiting for the connection...",
            title="Attach to browser",
            border_style="cyan",
        )
    )


def _page_is_usable(raw: str) -> tuple[bool, str, str, int]:
    title = ""
    url = ""
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("- Page URL:"):
            url = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("- Page Title:"):
            title = stripped.split(":", 1)[1].strip()
    refs = raw.count("[ref=")
    blocked = ("about:", "chrome://", "edge://", "devtools://", "chrome-extension://")
    usable = bool(url) and not url.startswith(blocked) and refs > 0
    return usable, title, url, refs


async def _snapshot_once() -> str:
    async with open_playwright_tools() as mcp_tools:
        return await mcp_tools.call("browser_snapshot", {})


@app.command("attach")
def attach_cmd() -> None:
    """Pick the application tab in the Playwright extension and show what got attached."""
    _announce_browser_attach()
    try:
        raw = asyncio.run(_snapshot_once())
    except McpError as exc:
        console.print(f"[red]{escape(browser_error_hint(exc))}[/red]")
        raise typer.Exit(1) from exc
    except KeyboardInterrupt as exc:
        console.print("[red]Cancelled.[/red]")
        raise typer.Exit(130) from exc
    except Exception as exc:  # noqa: BLE001
        if os.getenv("JOBHUNTER_DEBUG"):
            raise
        console.print(
            f"[red]Unexpected error: {escape(browser_error_hint(exc))}. "
            "Set JOBHUNTER_DEBUG=1 for a traceback.[/red]"
        )
        raise typer.Exit(1) from exc
    usable, title, url, count = _page_is_usable(raw)
    name = escape(session_name())
    if not usable:
        console.print(
            Panel.fit(
                f"Page: {escape(title or '(untitled)')}\n"
                f"URL: {escape(url or '(none)')}\n"
                f"Interactive refs found: {count}\n\n"
                "No usable job form page detected. Re-run attach and, on the Playwright\n"
                "connect page, select your application tab (or drag it into the\n"
                f"'{name}' tab group).",
                title="Not attached to a form",
                border_style="yellow",
            )
        )
        raise typer.Exit(1)
    console.print(
        Panel.fit(
            f"Page: {escape(title or '(untitled)')}\n"
            f"URL: {escape(url)}\n"
            f"Interactive refs found: {count}\n"
            f"Session tab group: {name}",
            title="Attached to tab",
            border_style="green",
        )
    )
    console.print(
        f"[green]Ready.[/green] Next: run [bold]uv run jobhunter fill --dry-run[/bold] and select the "
        f"same tab or its '{name}' group on the Playwright connect page."
    )


@app.command("snapshot")
def snapshot_cmd(data_dir: Path | None = _DATA_DIR_OPTION) -> None:
    """Attach to the bridge tab and print the compacted accessibility snapshot."""

    _announce_browser_attach()

    try:
        text = asyncio.run(_snapshot_once())
    except McpError as exc:
        console.print(f"[red]{escape(browser_error_hint(exc))}[/red]")
        raise typer.Exit(1) from exc
    except KeyboardInterrupt as exc:
        console.print("[red]Cancelled.[/red]")
        raise typer.Exit(130) from exc
    except Exception as exc:  # noqa: BLE001
        if os.getenv("JOBHUNTER_DEBUG"):
            raise
        console.print(
            f"[red]Unexpected error: {escape(browser_error_hint(exc))}. "
            "Set JOBHUNTER_DEBUG=1 for a traceback.[/red]"
        )
        raise typer.Exit(1) from exc
    console.print(Text(text))
    usable, title, url, count = _page_is_usable(text)
    if not usable:
        console.print(
            Panel.fit(
                f"Page: {escape(title or '(untitled)')}  ·  URL: {escape(url or '(none)')}  ·  "
                f"Interactive refs found: {count}\n"
                "No usable job form page detected. Re-run and pick your application tab on the\n"
                f"Playwright connect page (or drag it into the '{escape(session_name())}' tab group).",
                title="Attached page looks empty",
                border_style="yellow",
            )
        )


@profile_app.command("check")
def profile_check_cmd(data_dir: Path | None = _DATA_DIR_OPTION) -> None:
    """Validate data/profile.yaml and data/answers.yaml with Pydantic."""
    workspace, profile_path, answers_path = _paths(data_dir)
    try:
        profile = load_profile(profile_path)
        load_answers(answers_path)
    except ProfileError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc

    identity = profile.identity
    name = " ".join(
        part for part in [identity.first_name or "", identity.last_name or ""] if part.strip()
    )
    lines = [
        f"[bold]Profile:[/bold] {escape(str(profile_path))}",
        f"[bold]Name:[/bold] {escape(name or '(not set)')}",
        f"[bold]Email:[/bold] {escape(identity.email or '(not set)')}",
        f"[bold]Phone:[/bold] {escape(str(identity.phone) if identity.phone else '(not set)')}",
        f"[bold]GitHub:[/bold] {escape(identity.links.github or '(not set)')}",
        f"[bold]LinkedIn:[/bold] {escape(identity.links.linkedin or '(not set)')}",
        f"[bold]Entries:[/bold] {len(profile.education)} education, "
        f"{len(profile.experience)} experience, {len(profile.projects)} projects, "
        f"{len(profile.skills)} skills, {len(profile.documents.resumes)} resume(s)",
    ]
    console.print(Panel("\n".join(lines), title="Profile OK", border_style="green"))
    missing = missing_core_fields(profile)
    if missing:
        console.print(
            "[yellow]Missing core fields (the agent will ask about these):[/yellow] "
            + escape(", ".join(missing))
        )
    else:
        console.print("[green]All core fields are filled.[/green]")
    resume_issues = resume_path_issues(profile, workspace)
    if resume_issues:
        console.print("[yellow]Resume path warnings:[/yellow]")
        for issue in resume_issues:
            console.print(f"  - {escape(issue)}")


@answers_app.command("add")
def answers_add_cmd(
    question: str = typer.Argument(..., help="The application question text"),
    answer: str = typer.Argument(..., help="Your reusable answer"),
    mode: str = typer.Option("fixed", "--mode", help="fixed (reuse directly) or draft (do not auto-fill)"),
    data_dir: Path | None = _DATA_DIR_OPTION,
) -> None:
    """Save a reusable answer in data/answers.yaml."""
    _, _, answers_path = _paths(data_dir)
    try:
        entry = add_answer(answers_path, question, answer, mode=mode)
    except ProfileError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"[green]Saved {escape(entry.mode)} answer[/green] for: {escape(entry.question)}")


@app.command("fill")
def fill_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Map and print the fill plan only; never fill"),
    yes: bool = typer.Option(
        False, "--yes", help="Skip approval prompts; unanswered questions stay manual"
    ),
    data_dir: Path | None = _DATA_DIR_OPTION,
) -> None:
    """Map the visible form, ask approval, fill it, and verify. All clicks stay manual."""
    load_dotenv()
    _announce_browser_attach()
    workspace, profile_path, answers_path = _paths(data_dir)
    ui = TerminalUI(console)
    try:
        code = asyncio.run(
            run_fill(
                workspace=workspace,
                profile_path=profile_path,
                answers_path=answers_path,
                dry_run=dry_run,
                yes=yes,
                ui=ui,
            )
        )
    except (MissingAPIKeyError, ProfileError, McpError) as exc:
        ui.error(browser_error_hint(exc) if isinstance(exc, McpError) else str(exc))
        raise typer.Exit(1) from exc
    except KeyboardInterrupt as exc:
        ui.error("Cancelled.")
        raise typer.Exit(130) from exc
    except Exception as exc:  # noqa: BLE001
        if os.getenv("JOBHUNTER_DEBUG"):
            raise
        ui.error(
            f"Unexpected error: {browser_error_hint(exc)}. Set JOBHUNTER_DEBUG=1 for a traceback."
        )
        raise typer.Exit(1) from exc
    raise typer.Exit(code)


@app.command("connect")
def connect_cmd(
    server: str = typer.Option(
        None, "--server", help="Backend URL, e.g. https://jobhunter-api.azurecontainerapps.io"
    ),
    token: str = typer.Option(None, "--token", help="Runner pairing token from the web UI"),
) -> None:
    """Connect this machine's browser as the local runner for the web UI."""
    load_dotenv()
    server = (server or os.getenv("JOBHUNTER_SERVER", "")).strip()
    token = (token or os.getenv("JOBHUNTER_RUNNER_TOKEN", "")).strip()
    if not server or not token:
        console.print("[red]Provide --server and --token (or JOBHUNTER_SERVER / JOBHUNTER_RUNNER_TOKEN).[/red]")
        raise typer.Exit(1)
    from .runner_client import RunnerClient

    client = RunnerClient(server=server, token=token, workspace=Path.cwd())
    try:
        asyncio.run(client.run_forever())
    except KeyboardInterrupt:
        console.print("\n[cyan]Runner disconnected.[/cyan]")


@app.command("serve")
def serve_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address"),
    port: int = typer.Option(8000, "--port", help="Port"),
    reload: bool = typer.Option(False, "--reload", help="Auto-reload for local development"),
) -> None:
    """Run the JobHunter FastAPI backend + UI API server locally."""
    load_dotenv()
    import uvicorn

    uvicorn.run(
        "jobhunter.server.main:create_app",
        factory=True,
        host=host,
        port=port,
        reload=reload,
    )


def main() -> None:
    load_dotenv()
    app()


if __name__ == "__main__":
    main()
