from __future__ import annotations

import base64
import json
from typing import Any

from fastapi import HTTPException, Request

from .config import Settings


def _principal_from_header(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        decoded = base64.b64decode(raw).decode("utf-8")
        data: dict[str, Any] = json.loads(decoded)
    except Exception:  # noqa: BLE001
        return ""
    claims = data.get("claims") or []
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        typ = str(claim.get("typ", "")).lower()
        if typ in (
            "preferred_username",
            "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
            "name",
            "upn",
        ):
            value = claim.get("val")
            if value:
                return str(value)
    return str(data.get("userDetails") or data.get("userId") or "")


def require_ui_user(request: Request) -> str:
    settings: Settings = request.app.state.settings
    token_header = request.headers.get("x-ui-token") or request.query_params.get("token")
    if settings.ui_token and token_header != settings.ui_token:
        raise HTTPException(status_code=401, detail="Invalid UI token")
    if settings.auth_mode == "entra":
        name = request.headers.get("x-ms-client-principal-name") or _principal_from_header(
            request.headers.get("x-ms-client-principal")
        )
        if not name:
            raise HTTPException(status_code=401, detail="Entra ID authentication required")
        if settings.allowed_user and name.casefold() != settings.allowed_user.casefold():
            raise HTTPException(status_code=403, detail="User is not allowed")
        return name
    return "local-user"


def runner_user(settings: Settings, token: str | None) -> str:
    if not token:
        return ""
    if settings.ui_token and token == settings.ui_token:
        # allow using UI token as runner token? no: runner token must exist in DB
        pass
    return token


def require_ui_or_runner(request: Request, db: Any) -> str:
    """Allow either the UI user or a registered runner token (for resume downloads)."""
    runner_token = request.headers.get("x-jobhunter-runner-token")
    if runner_token:
        from .models import RunnerTokenRecord

        with db.session() as session:
            record = session.get(RunnerTokenRecord, runner_token)
            if record is not None:
                return record.user_id
        raise HTTPException(status_code=401, detail="Invalid runner token")
    return require_ui_user(request)


def ws_ui_user(websocket: Any, settings: Settings) -> str | None:
    token = websocket.query_params.get("token") or websocket.headers.get("x-ui-token")
    if settings.ui_token and token != settings.ui_token:
        return None
    if settings.auth_mode == "entra":
        name = websocket.headers.get("x-ms-client-principal-name") or _principal_from_header(
            websocket.headers.get("x-ms-client-principal")
        )
        if not name:
            return None
        if settings.allowed_user and name.casefold() != settings.allowed_user.casefold():
            return None
        return name
    return "local-user"
