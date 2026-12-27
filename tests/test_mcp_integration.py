from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from jobhunter import runtime
from jobhunter.ui import SilentUI
from tests.fakes import (
    ScriptedModel,
    last_tool_message,
    message_text,
    tool_call_message,
)

pytestmark = pytest.mark.skipif(
    os.getenv("JOBHUNTER_RUN_MCP_TESTS") != "1",
    reason="Set JOBHUNTER_RUN_MCP_TESTS=1 to run the live Playwright MCP integration test",
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def test_live_raw_mcp_tools_fill_and_upload(workspace: Path) -> None:
    port = _free_port()
    server = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"],
        cwd=str(FIXTURES),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    init_page = workspace / "init_page.ts"
    init_page.write_text(
        "import type { Page } from '@playwright/test';\n"
        "export default async ({ page }: { page: Page }) => {\n"
        f"  await page.goto('http://127.0.0.1:{port}/application_form.html');\n"
        "};\n",
        encoding="utf-8",
    )
    output_dir = workspace / "mcp-out"
    connection = {
        "command": "npx",
        "args": [
            "@playwright/mcp@latest",
            "--headless",
            "--isolated",
            "--init-page",
            str(init_page),
            "--output-dir",
            str(output_dir),
        ],
        "transport": "stdio",
        "cwd": str(workspace),
    }
    state: dict[str, Any] = {}
    resume_abs = str((workspace / "data" / "resumes" / "resume.pdf").resolve())

    def after_snapshot(messages: Any) -> AIMessage:
        text = message_text(last_tool_message(messages))
        state["snapshot"] = text
        first = re.search(r'textbox "First Name \*"[^\n]*\[ref=([^\]]+)\]', text)
        email = re.search(r'textbox "Email"[^\n]*\[ref=([^\]]+)\]', text)
        resume = re.search(r'button "Resume"[^\n]*\[ref=([^\]]+)\]', text)
        assert first and email and resume, text[:3000]
        state["resume_ref"] = resume.group(1)
        return tool_call_message(
            "browser_fill_form",
            {
                "fields": [
                    {"target": first.group(1), "name": "First Name", "type": "textbox", "value": "Ada"},
                    {"target": email.group(1), "name": "Email", "type": "textbox", "value": "ada@example.com"},
                ]
            },
            "call_fill",
        )

    def click_resume(messages: Any) -> AIMessage:
        return tool_call_message(
            "browser_click",
            {"target": state["resume_ref"], "element": "Resume upload control"},
            "call_click",
        )

    def upload_resume(messages: Any) -> AIMessage:
        return tool_call_message("browser_file_upload", {"paths": [resume_abs]}, "call_upload")

    def final_snapshot(messages: Any) -> AIMessage:
        return tool_call_message("browser_snapshot", {}, "call_snap2")

    def finish(messages: Any) -> AIMessage:
        state["final_snapshot"] = message_text(last_tool_message(messages))
        return AIMessage(content="Filled fields and uploaded resume.")

    model = ScriptedModel(
        script=[
            tool_call_message("browser_snapshot", {}, "call_snap"),
            after_snapshot,
            click_resume,
            upload_resume,
            final_snapshot,
            finish,
        ]
    )
    ui = SilentUI(auto_approve=True)
    try:
        code = await runtime.run_fill(
            workspace=workspace,
            profile_path=workspace / "data" / "profile.yaml",
            answers_path=workspace / "data" / "answers.yaml",
            ui=ui,
            model=model,
            connection=connection,
            thread_id="mcp-integration",
        )
    finally:
        server.terminate()
        server.wait(timeout=10)

    assert code == 0
    assert ui.final_messages[-1] == "Filled fields and uploaded resume."
    assert [name for name, _ in ui.tool_calls] == [
        "browser_fill_form",
        "browser_click",
        "browser_file_upload",
    ]
    final_snapshot = state.get("final_snapshot", "")
    assert "Ada" in final_snapshot
    assert "ada@example.com" in final_snapshot
    assert "resume.pdf" in final_snapshot
