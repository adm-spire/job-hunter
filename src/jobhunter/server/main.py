from __future__ import annotations

import json
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..profile import ProfileError, load_profile
from ..schemas import AnswersFile, Profile
from .auth import require_ui_or_runner, require_ui_user, ws_ui_user
from .config import Settings
from .db import Database
from .hub import RunnerHub, run_summary, utcnow
from .models import (
    ApplicationRecord,
    ResumeRecord,
    RunEventRecord,
    RunRecord,
    RunnerTokenRecord,
    UsageEventRecord,
    UserData,
)
from .storage import ResumeStorage
from .usage import record_usage


class ProfileUpdate(BaseModel):
    profile: dict[str, Any] = Field(default_factory=dict)
    answers: dict[str, Any] = Field(default_factory=dict)


class RunCreate(BaseModel):
    dry_run: bool = False
    yes: bool = False
    prompt: str = ""


class DecisionRequest(BaseModel):
    decisions: list[dict[str, Any]]


class ApplicationCreate(BaseModel):
    run_id: str | None = None
    company: str = ""
    role: str = ""
    url: str = ""
    status: str = "filled"
    notes: str = ""


def _default_profile() -> dict[str, Any]:
    return Profile().model_dump(mode="json")


def _default_answers() -> dict[str, Any]:
    return AnswersFile().model_dump(mode="json")


def _resume_meta(record: ResumeRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "name": record.name,
        "filename": record.filename,
        "content_type": record.content_type,
        "size": record.size,
        "is_default": record.is_default,
        "tags": json.loads(record.tags_json or "[]"),
        "created_at": record.created_at.isoformat() if record.created_at else None,
    }


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(settings.database_url)
    storage = ResumeStorage(settings)
    hub = RunnerHub(db, settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        db.create_all()
        with db.session() as session:
            token = session.execute(select(RunnerTokenRecord)).scalars().first()
            if token is None:
                session.add(
                    RunnerTokenRecord(
                        token=secrets.token_urlsafe(24),
                        user_id=settings.allowed_user or "local-user",
                    )
                )
        yield

    app = FastAPI(title="JobHunter API", version="0.2.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.storage = storage
    app.state.hub = hub
    origins = settings.cors_origins or ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials="*" not in origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ---- dependencies -------------------------------------------------
    def user_dep(request: Request) -> str:
        return require_ui_user(request)

    def download_user(request: Request) -> str:
        return require_ui_or_runner(request, db)

    # ---- basic --------------------------------------------------------
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "runner_connected": hub.runner_ws is not None}

    @app.get("/api/runner/status")
    async def runner_status(user: str = Depends(user_dep)) -> dict[str, Any]:
        with db.session() as session:
            token = session.execute(select(RunnerTokenRecord)).scalars().first()
        return {
            "connected": hub.runner_ws is not None,
            "active_run_id": hub.active_run_id,
            "token": token.token if token else "",
        }

    # ---- profile / answers -------------------------------------------
    @app.get("/api/profile")
    async def get_profile(user: str = Depends(user_dep)) -> dict[str, Any]:
        with db.session() as session:
            data = session.get(UserData, user)
            if data is None:
                return {"profile": _default_profile(), "answers": _default_answers()}
            return {
                "profile": json.loads(data.profile_json or "{}"),
                "answers": json.loads(data.answers_json or "{}"),
            }

    @app.put("/api/profile")
    async def put_profile(
        payload: ProfileUpdate, user: str = Depends(user_dep)
    ) -> dict[str, Any]:
        try:
            profile = Profile.model_validate(payload.profile)
            answers = AnswersFile.model_validate(payload.answers)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        dumped_profile = profile.model_dump(mode="json")
        dumped_answers = answers.model_dump(mode="json")
        with db.session() as session:
            data = session.get(UserData, user)
            if data is None:
                data = UserData(user_id=user)
                session.add(data)
            data.profile_json = json.dumps(dumped_profile, ensure_ascii=False)
            data.answers_json = json.dumps(dumped_answers, ensure_ascii=False)
            data.updated_at = utcnow()
        return {"profile": dumped_profile, "answers": dumped_answers}

    # ---- resumes ------------------------------------------------------
    @app.get("/api/resumes")
    async def list_resumes(user: str = Depends(user_dep)) -> list[dict[str, Any]]:
        with db.session() as session:
            rows = session.execute(
                select(ResumeRecord)
                .where(ResumeRecord.user_id == user)
                .order_by(ResumeRecord.created_at.desc())
            ).scalars().all()
            return [_resume_meta(r) for r in rows]

    @app.post("/api/resumes")
    async def upload_resume(
        file: UploadFile = File(...),
        name: str = Form(""),
        is_default: bool = Form(False),
        tags: str = Form(""),
        user: str = Depends(user_dep),
    ) -> dict[str, Any]:
        data = await file.read()
        if not data:
            raise HTTPException(status_code=400, detail="Empty resume file")
        if len(data) > settings.max_upload_bytes:
            raise HTTPException(status_code=413, detail="Resume file is too large")
        filename = file.filename or "resume.pdf"
        try:
            tag_list = json.loads(tags) if tags.strip().startswith("[") else [t.strip() for t in tags.split(",") if t.strip()]
        except json.JSONDecodeError:
            tag_list = [t.strip() for t in tags.split(",") if t.strip()]
        resume_id = uuid.uuid4().hex
        key = f"{user}/{resume_id}/{filename}"
        storage.save(key, data)
        with db.session() as session:
            if is_default:
                for row in session.execute(
                    select(ResumeRecord).where(ResumeRecord.user_id == user, ResumeRecord.is_default == True)  # noqa: E712
                ).scalars():
                    row.is_default = False
            record = ResumeRecord(
                id=resume_id,
                user_id=user,
                name=name.strip() or filename,
                filename=filename,
                content_type=file.content_type or "application/octet-stream",
                size=len(data),
                storage_key=key,
                is_default=is_default,
                tags_json=json.dumps(tag_list),
            )
            session.add(record)
            session.flush()
            return _resume_meta(record)

    @app.delete("/api/resumes/{resume_id}")
    async def delete_resume(
        resume_id: str, user: str = Depends(user_dep)
    ) -> dict[str, Any]:
        with db.session() as session:
            record = session.get(ResumeRecord, resume_id)
            if record is None or record.user_id != user:
                raise HTTPException(status_code=404, detail="Resume not found")
            key = record.storage_key
            session.delete(record)
        storage.delete(key)
        return {"ok": True}

    @app.get("/api/resumes/{resume_id}/download")
    async def download_resume(
        resume_id: str, user: str = Depends(download_user)
    ) -> Response:
        with db.session() as session:
            record = session.get(ResumeRecord, resume_id)
            if record is None:
                raise HTTPException(status_code=404, detail="Resume not found")
            filename = record.filename
            content_type = record.content_type
            key = record.storage_key
        try:
            data = storage.load(key)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=404, detail="Resume file missing") from exc
        return Response(
            content=data,
            media_type=content_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ---- runs ---------------------------------------------------------
    @app.post("/api/runs")
    async def create_run(payload: RunCreate, user: str = Depends(user_dep)) -> dict[str, Any]:
        with db.session() as session:
            userdata = session.get(UserData, user)
            profile = json.loads(userdata.profile_json) if userdata and userdata.profile_json else _default_profile()
            answers = json.loads(userdata.answers_json) if userdata and userdata.answers_json else _default_answers()
            resumes = session.execute(
                select(ResumeRecord).where(ResumeRecord.user_id == user)
            ).scalars().all()
            run = RunRecord(
                id=uuid.uuid4().hex,
                user_id=user,
                status="queued",
                dry_run=payload.dry_run,
                yes=payload.yes,
                prompt=payload.prompt.strip(),
                model=settings.default_model,
                llm_token=secrets.token_urlsafe(32),
                profile_json=json.dumps(profile, ensure_ascii=False),
                answers_json=json.dumps(answers, ensure_ascii=False),
                resume_ids_json=json.dumps([r.id for r in resumes]),
            )
            session.add(run)
            session.flush()
            summary = run_summary(run)
        await hub.dispatch_next()
        return summary

    @app.get("/api/runs")
    async def list_runs(user: str = Depends(user_dep), limit: int = 50) -> list[dict[str, Any]]:
        with db.session() as session:
            rows = session.execute(
                select(RunRecord)
                .where(RunRecord.user_id == user)
                .order_by(RunRecord.created_at.desc())
                .limit(max(1, min(limit, 200)))
            ).scalars().all()
            return [run_summary(r) for r in rows]

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str, user: str = Depends(user_dep)) -> dict[str, Any]:
        with db.session() as session:
            run = session.get(RunRecord, run_id)
            if run is None or run.user_id != user:
                raise HTTPException(status_code=404, detail="Run not found")
            events = session.execute(
                select(RunEventRecord)
                .where(RunEventRecord.run_id == run_id)
                .order_by(RunEventRecord.seq)
            ).scalars().all()
            return {
                "run": run_summary(run),
                "events": [
                    {
                        "seq": e.seq,
                        "type": e.event_type,
                        "payload": json.loads(e.payload_json or "{}"),
                        "created_at": e.created_at.isoformat() if e.created_at else None,
                    }
                    for e in events
                ],
            }

    @app.post("/api/runs/{run_id}/decisions")
    async def post_decision(
        run_id: str, payload: DecisionRequest, user: str = Depends(user_dep)
    ) -> dict[str, Any]:
        with db.session() as session:
            run = session.get(RunRecord, run_id)
            if run is None or run.user_id != user:
                raise HTTPException(status_code=404, detail="Run not found")
        ok = await hub.submit_decisions(run_id, payload.decisions)
        if not ok:
            raise HTTPException(status_code=409, detail="Run not available")
        return {"ok": True}

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel_run(run_id: str, user: str = Depends(user_dep)) -> dict[str, Any]:
        with db.session() as session:
            run = session.get(RunRecord, run_id)
            if run is None or run.user_id != user:
                raise HTTPException(status_code=404, detail="Run not found")
        ok = await hub.cancel_run(run_id)
        if not ok:
            raise HTTPException(status_code=409, detail="Run cannot be cancelled")
        return {"ok": True}

    # ---- usage --------------------------------------------------------
    @app.get("/api/usage/summary")
    async def usage_summary(user: str = Depends(user_dep)) -> dict[str, Any]:
        with db.session() as session:
            rows = session.execute(
                select(UsageEventRecord).where(UsageEventRecord.user_id == user)
            ).scalars().all()
        totals = {
            "calls": len(rows),
            "input_tokens": sum(r.input_tokens for r in rows),
            "output_tokens": sum(r.output_tokens for r in rows),
            "total_tokens": sum(r.total_tokens for r in rows),
            "cache_hit_tokens": sum(r.cache_hit_tokens for r in rows),
            "cost_usd": sum(r.cost_usd for r in rows),
        }
        by_model: dict[str, dict[str, Any]] = {}
        by_day: dict[str, dict[str, Any]] = {}
        for row in rows:
            m = by_model.setdefault(
                row.model or "unknown",
                {"model": row.model or "unknown", "calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_usd": 0.0},
            )
            m["calls"] += 1
            m["input_tokens"] += row.input_tokens
            m["output_tokens"] += row.output_tokens
            m["total_tokens"] += row.total_tokens
            m["cost_usd"] += row.cost_usd
            day = (row.created_at.date().isoformat() if row.created_at else "unknown")
            d = by_day.setdefault(
                day,
                {"day": day, "calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_usd": 0.0},
            )
            d["calls"] += 1
            d["input_tokens"] += row.input_tokens
            d["output_tokens"] += row.output_tokens
            d["total_tokens"] += row.total_tokens
            d["cost_usd"] += row.cost_usd
        return {
            "totals": totals,
            "by_model": sorted(by_model.values(), key=lambda x: x["total_tokens"], reverse=True),
            "by_day": sorted(by_day.values(), key=lambda x: x["day"]),
        }

    # ---- applications log --------------------------------------------
    @app.get("/api/applications")
    async def list_applications(user: str = Depends(user_dep)) -> list[dict[str, Any]]:
        with db.session() as session:
            rows = session.execute(
                select(ApplicationRecord)
                .where(ApplicationRecord.user_id == user)
                .order_by(ApplicationRecord.created_at.desc())
            ).scalars().all()
            return [
                {
                    "id": r.id,
                    "run_id": r.run_id,
                    "company": r.company,
                    "role": r.role,
                    "url": r.url,
                    "status": r.status,
                    "notes": r.notes,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ]

    @app.post("/api/applications")
    async def add_application(
        payload: ApplicationCreate, user: str = Depends(user_dep)
    ) -> dict[str, Any]:
        with db.session() as session:
            record = ApplicationRecord(
                user_id=user,
                run_id=payload.run_id,
                company=payload.company,
                role=payload.role,
                url=payload.url,
                status=payload.status,
                notes=payload.notes,
            )
            session.add(record)
            session.flush()
            return {
                "id": record.id,
                "run_id": record.run_id,
                "company": record.company,
                "role": record.role,
                "url": record.url,
                "status": record.status,
                "notes": record.notes,
                "created_at": record.created_at.isoformat() if record.created_at else None,
            }

    # ---- LLM proxy with token metering --------------------------------
    @app.post("/v1/llm/chat/completions")
    async def llm_proxy(request: Request) -> Response:
        auth = request.headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not token:
            raise HTTPException(status_code=401, detail="Missing LLM token")
        with db.session() as session:
            run = session.execute(
                select(RunRecord).where(RunRecord.llm_token == token)
            ).scalars().first()
            if run is None:
                raise HTTPException(status_code=401, detail="Invalid LLM token")
            run_id = run.id
            user_id = run.user_id
        try:
            body = await request.json()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
        if body.get("stream"):
            raise HTTPException(status_code=400, detail="Streaming is not supported by the metered LLM proxy")
        if not settings.deepseek_api_key:
            raise HTTPException(status_code=500, detail="DEEPSEEK_API_KEY is not configured on the server")
        upstream = settings.deepseek_base_url.rstrip("/") + "/chat/completions"
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                upstream,
                json=body,
                headers={
                    "Authorization": f"Bearer {settings.deepseek_api_key}",
                    "Content-Type": "application/json",
                },
            )
        latency_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            return Response(
                content=response.content,
                status_code=response.status_code,
                media_type=response.headers.get("content-type", "application/json"),
            )
        try:
            data = response.json()
        except Exception:  # noqa: BLE001
            data = {}
        model = str(data.get("model") or body.get("model") or settings.default_model)
        with db.session() as session:
            usage = record_usage(
                session,
                run_id=run_id,
                user_id=user_id,
                model=model,
                data=data,
                latency_ms=latency_ms,
                pricing=settings.pricing,
            )
        await hub.broadcast_ui({"type": "usage", "run_id": run_id, "usage": usage})
        return JSONResponse(content=data, status_code=response.status_code)

    # ---- websockets ---------------------------------------------------
    @app.websocket("/ws/runner")
    async def ws_runner(websocket: WebSocket) -> None:
        token = websocket.query_params.get("token") or websocket.headers.get("x-jobhunter-runner-token") or ""
        await websocket.accept()
        if not await hub.runner_connected(websocket, token):
            await websocket.close(code=4401, reason="Invalid runner token")
            return
        try:
            while True:
                message = await websocket.receive_json()
                if not isinstance(message, dict):
                    continue
                await hub.handle_runner_message(message)
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            await hub.runner_disconnected(websocket)

    @app.websocket("/ws/ui")
    async def ws_ui(websocket: WebSocket) -> None:
        user = ws_ui_user(websocket, settings)
        if user is None:
            await websocket.close(code=4401)
            return
        await websocket.accept()
        await hub.add_ui(websocket)
        try:
            while True:
                msg = await websocket.receive_json()
                if isinstance(msg, dict) and msg.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            hub.remove_ui(websocket)

    return app

