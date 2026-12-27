from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select

from .config import Settings
from .db import Database
from .models import (
    PendingDecisionRecord,
    RunEventRecord,
    RunRecord,
    RunnerTokenRecord,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def run_summary(run: RunRecord) -> dict[str, Any]:
    return {
        "id": run.id,
        "status": run.status,
        "dry_run": run.dry_run,
        "yes": run.yes,
        "prompt": run.prompt,
        "model": run.model,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "error": run.error,
        "total_input_tokens": run.total_input_tokens or 0,
        "total_output_tokens": run.total_output_tokens or 0,
        "total_tokens": run.total_tokens or 0,
        "cost_usd": run.cost_usd or 0.0,
    }


class RunnerHub:
    """Routes runs/decisions/events between the web UI and the local browser runner."""

    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self.runner_ws: Any | None = None
        self.runner_user: str = ""
        self.active_run_id: str | None = None
        self.ui_sockets: set[Any] = set()
        self._lock = asyncio.Lock()
        self._runner_connected_event = asyncio.Event()

    # ---- UI websockets -------------------------------------------------
    async def add_ui(self, ws: Any) -> None:
        self.ui_sockets.add(ws)
        await self._send(ws, {
            "type": "hello",
            "runner_connected": self.runner_ws is not None,
            "active_run_id": self.active_run_id,
        })

    def remove_ui(self, ws: Any) -> None:
        self.ui_sockets.discard(ws)

    async def broadcast_ui(self, message: dict[str, Any]) -> None:
        dead = []
        for ws in list(self.ui_sockets):
            ok = await self._send(ws, message)
            if not ok:
                dead.append(ws)
        for ws in dead:
            self.remove_ui(ws)

    @staticmethod
    async def _send(ws: Any, message: dict[str, Any]) -> bool:
        try:
            await ws.send_json(message)
            return True
        except Exception:  # noqa: BLE001
            return False

    # ---- Runner connection --------------------------------------------
    async def runner_connected(self, ws: Any, token: str) -> bool:
        if not token:
            return False
        with self.db.session() as session:
            record = session.get(RunnerTokenRecord, token)
            if record is None:
                return False
            user = record.user_id
        async with self._lock:
            old = self.runner_ws
            self.runner_ws = ws
            self.runner_user = user
            self._runner_connected_event.set()
        if old is not None and old is not ws:
            try:
                await old.close(code=1012, reason="Replaced by new runner connection")
            except Exception:  # noqa: BLE001
                pass
        await self.broadcast_ui({
            "type": "runner_status",
            "connected": True,
            "active_run_id": self.active_run_id,
        })
        await self.dispatch_next()
        return True

    async def runner_disconnected(self, ws: Any) -> None:
        if self.runner_ws is not ws:
            return
        self.runner_ws = None
        self._runner_connected_event.clear()
        await self.broadcast_ui({
            "type": "runner_status",
            "connected": False,
            "active_run_id": self.active_run_id,
        })

    async def send_to_runner(self, message: dict[str, Any]) -> bool:
        ws = self.runner_ws
        if ws is None:
            return False
        ok = await self._send(ws, message)
        if not ok:
            self.runner_ws = None
            self._runner_connected_event.clear()
            await self.broadcast_ui({"type": "runner_status", "connected": False, "active_run_id": self.active_run_id})
        return ok

    # ---- Run dispatch --------------------------------------------------
    async def dispatch_next(self) -> None:
        async with self._lock:
            if self.active_run_id is not None or self.runner_ws is None:
                return
            with self.db.session() as session:
                run = session.execute(
                    select(RunRecord).where(RunRecord.status == "queued").order_by(RunRecord.created_at)
                ).scalars().first()
                if run is None:
                    return
                run.status = "running"
                run.started_at = utcnow()
                session.flush()
                resume_ids = json.loads(run.resume_ids_json or "[]")
                from .models import ResumeRecord

                resumes = []
                for rid in resume_ids:
                    rec = session.get(ResumeRecord, rid)
                    if rec is None:
                        continue
                    resumes.append({
                        "id": rec.id,
                        "name": rec.name,
                        "filename": rec.filename,
                        "content_type": rec.content_type,
                        "is_default": rec.is_default,
                        "tags": json.loads(rec.tags_json or "[]"),
                        "download_path": f"/api/resumes/{rec.id}/download",
                    })
                payload = {
                    "type": "run.start",
                    "run": {
                        "id": run.id,
                        "dry_run": run.dry_run,
                        "yes": run.yes,
                        "prompt": run.prompt or "",
                        "model": run.model,
                        "llm_token": run.llm_token,
                        "max_steps": self.settings.max_steps,
                        "profile": json.loads(run.profile_json or "{}"),
                        "answers": json.loads(run.answers_json or "{}"),
                        "resumes": resumes,
                    },
                }
                summary = run_summary(run)
            self.active_run_id = run.id
        sent = await self.send_to_runner(payload)
        if not sent:
            async with self._lock:
                self.active_run_id = None
            with self.db.session() as session:
                row = session.get(RunRecord, run.id)
                if row is not None and row.status == "running":
                    row.status = "queued"
                    row.started_at = None
            return
        await self.broadcast_ui({"type": "run_update", "run": summary})
        # Replay any decisions queued while the runner was absent.
        with self.db.session() as session:
            pending = session.execute(
                select(PendingDecisionRecord)
                .where(PendingDecisionRecord.run_id == run.id, PendingDecisionRecord.delivered == False)  # noqa: E712
                .order_by(PendingDecisionRecord.id)
            ).scalars().all()
            for item in pending:
                sent = await self.send_to_runner({
                    "type": "decision",
                    "run_id": run.id,
                    "decisions": json.loads(item.decision_json or "[]"),
                })
                item.delivered = True
                if not sent:
                    break

    # ---- Events from runner -------------------------------------------
    async def handle_runner_message(self, message: dict[str, Any]) -> None:
        mtype = message.get("type", "")
        if mtype == "runner.hello":
            # Resend pending decisions for active run.
            if self.active_run_id:
                with self.db.session() as session:
                    pending = session.execute(
                        select(PendingDecisionRecord)
                        .where(
                            PendingDecisionRecord.run_id == self.active_run_id,
                            PendingDecisionRecord.delivered == False,  # noqa: E712
                        )
                        .order_by(PendingDecisionRecord.id)
                    ).scalars().all()
                    for item in pending:
                        sent = await self.send_to_runner({
                            "type": "decision",
                            "run_id": self.active_run_id,
                            "decisions": json.loads(item.decision_json or "[]"),
                        })
                        if sent:
                            item.delivered = True
            await self.dispatch_next()
            return
        if mtype == "run.event":
            run_id = str(message.get("run_id") or "")
            event = message.get("event") or {}
            if not isinstance(event, dict):
                return
            async with self._lock:
                if self.active_run_id != run_id and self.active_run_id is not None:
                    # Stale event from an old run; still store if run exists.
                    pass
                with self.db.session() as session:
                    run = session.get(RunRecord, run_id)
                    if run is None:
                        return
                    next_seq = (
                        session.execute(
                            select(func.coalesce(func.max(RunEventRecord.seq), 0)).where(
                                RunEventRecord.run_id == run_id
                            )
                        ).scalar_one()
                        + 1
                    )
                    record = RunEventRecord(
                        run_id=run_id,
                        seq=next_seq,
                        event_type=str(event.get("type") or ""),
                        payload_json=json.dumps(event, ensure_ascii=False, default=str),
                    )
                    session.add(record)
                    finished = event.get("type") == "run_finished"
                    if finished:
                        status = str(event.get("status") or "completed")
                        run.status = status
                        run.finished_at = utcnow()
                        if status in ("failed", "cancelled", "error"):
                            run.error = str(event.get("error") or event.get("final_text") or status)
                        if self.active_run_id == run_id:
                            self.active_run_id = None
                    summary = run_summary(run)
            await self.broadcast_ui({
                "type": "run_event",
                "run_id": run_id,
                "seq": next_seq,
                "event": event,
            })
            if finished:
                await self.broadcast_ui({"type": "run_update", "run": summary})
                await self.dispatch_next()
            return
        if mtype == "run.error":
            run_id = str(message.get("run_id") or "")
            async with self._lock:
                with self.db.session() as session:
                    run = session.get(RunRecord, run_id)
                    if run is not None:
                        run.status = "failed"
                        run.error = str(message.get("error") or "runner error")
                        run.finished_at = utcnow()
                        summary = run_summary(run)
                    else:
                        summary = None
                if self.active_run_id == run_id:
                    self.active_run_id = None
            if summary is not None:
                await self.broadcast_ui({"type": "run_update", "run": summary})
            await self.dispatch_next()

    # ---- Decisions / cancel -------------------------------------------
    async def submit_decisions(self, run_id: str, decisions: list[dict[str, Any]]) -> bool:
        with self.db.session() as session:
            run = session.get(RunRecord, run_id)
            if run is None:
                return False
            record = PendingDecisionRecord(
                run_id=run_id,
                decision_json=json.dumps(decisions, ensure_ascii=False),
                delivered=False,
            )
            session.add(record)
            session.flush()
            record_id = record.id
        sent = False
        if self.active_run_id == run_id and self.runner_ws is not None:
            sent = await self.send_to_runner({
                "type": "decision",
                "run_id": run_id,
                "decisions": decisions,
            })
            if sent:
                with self.db.session() as session:
                    row = session.get(PendingDecisionRecord, record_id)
                    if row is not None:
                        row.delivered = True
        return True

    async def cancel_run(self, run_id: str) -> bool:
        with self.db.session() as session:
            run = session.get(RunRecord, run_id)
            if run is None:
                return False
            if run.status == "queued":
                run.status = "cancelled"
                run.finished_at = utcnow()
                summary = run_summary(run)
            elif run.status == "running" and self.active_run_id == run_id:
                summary = None
            else:
                return False
        if self.active_run_id == run_id:
            await self.send_to_runner({"type": "run.cancel", "run_id": run_id})
        if summary is not None:
            await self.broadcast_ui({"type": "run_update", "run": summary})
            await self.dispatch_next()
        return True
