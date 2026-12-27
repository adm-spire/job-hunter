from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from jobhunter.server.config import Settings
from jobhunter.server.main import create_app
from jobhunter.server.usage import compute_cost, extract_usage


@pytest.fixture
def api(tmp_path: Path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        storage_dir=str(tmp_path / "storage"),
        deepseek_api_key="test-key",
        deepseek_base_url="https://api.deepseek.test",
        default_model="deepseek-chat",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        yield client, settings, app


def _recv_until(ws: Any, wanted: str, limit: int = 30) -> dict[str, Any]:
    for _ in range(limit):
        msg = ws.receive_json()
        if msg.get("type") == wanted:
            return msg
    raise AssertionError(f"Did not receive {wanted!r}")


def test_profile_get_default_and_update(api) -> None:
    client, _, _ = api
    res = client.get("/api/profile")
    assert res.status_code == 200
    data = res.json()
    assert data["profile"]["identity"]["first_name"] is None
    assert data["answers"]["answers"] == []

    payload = {
        "profile": {
            "identity": {
                "first_name": "Ada",
                "last_name": "Lovelace",
                "email": "ada@example.com",
                "phone": "9000000000",
                "address": {"city": "Pune", "country": "India"},
                "links": {"github": "https://github.com/ada"},
            },
            "education": [{"school": "IIT Bombay", "degree": "B.Tech"}],
            "defaults": {
                "phone_country_code": "+91",
                "eeo_preference": "Prefer not to say",
                "marketing_opt_in": False,
            },
            "documents": {"default_resume": "data/resumes/resume.pdf", "resumes": []},
        },
        "answers": {
            "answers": [{"question": "Notice period?", "mode": "fixed", "answer": "3 months"}],
            "portal_notes": [],
        },
    }
    res = client.put("/api/profile", json=payload)
    assert res.status_code == 200, res.text
    data = client.get("/api/profile").json()
    assert data["profile"]["identity"]["email"] == "ada@example.com"
    assert data["profile"]["defaults"]["phone_country_code"] == "+91"
    assert data["answers"]["answers"][0]["answer"] == "3 months"

    bad = client.put(
        "/api/profile",
        json={"profile": {"education": "not-a-list"}, "answers": {"answers": []}},
    )
    assert bad.status_code == 422


def test_resume_upload_list_download_delete(api) -> None:
    client, _, app = api
    token = client.get("/api/runner/status").json()["token"]
    res = client.post(
        "/api/resumes",
        files={"file": ("resume.pdf", b"%PDF-1.4 test", "application/pdf")},
        data={"name": "Default", "is_default": "true", "tags": "backend, ai"},
    )
    assert res.status_code == 200, res.text
    meta = res.json()
    assert meta["name"] == "Default"
    assert meta["filename"] == "resume.pdf"
    assert meta["is_default"] is True
    assert meta["tags"] == ["backend", "ai"]

    listed = client.get("/api/resumes").json()
    assert [r["id"] for r in listed] == [meta["id"]]

    # Runner can download with its pairing token header.
    download = client.get(
        f"/api/resumes/{meta['id']}/download",
        headers={"X-JobHunter-Runner-Token": token},
    )
    assert download.status_code == 200
    assert download.content == b"%PDF-1.4 test"

    deleted = client.delete(f"/api/resumes/{meta['id']}")
    assert deleted.status_code == 200
    assert client.get("/api/resumes").json() == []


def test_runner_dispatch_events_approvals_and_completion(api) -> None:
    client, _, _ = api
    token = client.get("/api/runner/status").json()["token"]
    client.put(
        "/api/profile",
        json={
            "profile": {
                "identity": {"first_name": "Ada", "email": "ada@example.com"},
                "documents": {"default_resume": "", "resumes": []},
            },
            "answers": {"answers": [], "portal_notes": []},
        },
    )
    with client.websocket_connect(f"/ws/runner?token={token}") as runner, client.websocket_connect(
        "/ws/ui"
    ) as ui:
        hello = _recv_until(ui, "hello")
        assert hello["runner_connected"] is True
        # Drain runner_status/run_update noise from hub connect.
        run = client.post("/api/runs", json={"dry_run": False, "yes": False}).json()
        assert run["status"] in ("running", "queued")
        started = _recv_until(runner, "run.start")
        r = started["run"]
        assert r["id"] == run["id"]
        assert r["profile"]["identity"]["email"] == "ada@example.com"
        assert r["llm_token"]

        # Runner emits an event; UI receives it.
        runner.send_json(
            {
                "type": "run.event",
                "run_id": run["id"],
                "event": {
                    "type": "approval_request",
                    "request_id": "req1",
                    "actions": [{"name": "browser_click", "args": {"target": "e1"}}],
                },
            }
        )
        ev = _recv_until(ui, "run_event")
        assert ev["run_id"] == run["id"]
        assert ev["event"]["actions"][0]["name"] == "browser_click"

        # UI posts decisions; runner receives them.
        decision = client.post(
            f"/api/runs/{run['id']}/decisions",
            json={"decisions": [{"type": "approve"}]},
        )
        assert decision.status_code == 200
        dec_msg = _recv_until(runner, "decision")
        assert dec_msg["run_id"] == run["id"]
        assert dec_msg["decisions"] == [{"type": "approve"}]

        # Runner finishes; run is completed and persisted events are readable.
        runner.send_json(
            {
                "type": "run.event",
                "run_id": run["id"],
                "event": {"type": "run_finished", "status": "completed", "final_text": "Done."},
            }
        )
        update = _recv_until(ui, "run_update")
        assert update["run"]["status"] == "completed"
        detail = client.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "completed"
        assert [e["type"] for e in detail["events"]] == ["approval_request", "run_finished"]


def test_llm_proxy_records_usage_and_returns_response(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _, _ = api
    token = client.get("/api/runner/status").json()["token"]
    captured: dict[str, Any] = {}

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "application/json"}
        content = b"{}"

        def json(self) -> dict[str, Any]:
            return {
                "id": "chatcmpl-test",
                "model": "deepseek-chat",
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "total_tokens": 120,
                    "prompt_cache_hit_tokens": 10,
                    "prompt_cache_miss_tokens": 90,
                },
            }

    async def fake_post(self, url, json=None, headers=None, **kwargs):  # noqa: A002
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return FakeResponse()

    monkeypatch.setattr("httpx.AsyncClient.post", fake_post)

    with client.websocket_connect(f"/ws/runner?token={token}") as runner:
        run = client.post("/api/runs", json={}).json()
        started = _recv_until(runner, "run.start")
        llm_token = started["run"]["llm_token"]

        res = client.post(
            "/v1/llm/chat/completions",
            headers={"Authorization": f"Bearer {llm_token}"},
            json={"model": "deepseek-chat", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert res.status_code == 200
        assert res.json()["choices"][0]["message"]["content"] == "ok"
        assert captured["url"] == "https://api.deepseek.test/chat/completions"
        assert captured["headers"]["Authorization"] == "Bearer test-key"

        usage = client.get("/api/usage/summary").json()
        assert usage["totals"]["calls"] == 1
        assert usage["totals"]["input_tokens"] == 100
        assert usage["totals"]["output_tokens"] == 20
        assert usage["totals"]["total_tokens"] == 120
        assert usage["totals"]["cache_hit_tokens"] == 10
        assert usage["totals"]["cost_usd"] > 0
        assert usage["by_model"][0]["model"] == "deepseek-chat"
        assert len(usage["by_day"]) == 1

        detail = client.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["total_tokens"] == 120
        assert detail["run"]["cost_usd"] > 0

    bad = client.post(
        "/v1/llm/chat/completions",
        headers={"Authorization": "Bearer nope"},
        json={"model": "deepseek-chat", "messages": []},
    )
    assert bad.status_code == 401


def test_llm_proxy_rejects_streaming(api) -> None:
    client, _, _ = api
    token = client.get("/api/runner/status").json()["token"]
    with client.websocket_connect(f"/ws/runner?token={token}") as runner:
        run = client.post("/api/runs", json={}).json()
        llm_token = _recv_until(runner, "run.start")["run"]["llm_token"]
        res = client.post(
            "/v1/llm/chat/completions",
            headers={"Authorization": f"Bearer {llm_token}"},
            json={"model": "deepseek-chat", "stream": True, "messages": []},
        )
        assert res.status_code == 400


def test_ui_token_auth(tmp_path: Path) -> None:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'auth.db'}",
        storage_dir=str(tmp_path / "storage"),
        ui_token="secret-ui",
    )
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/profile").status_code == 401
        assert client.get("/api/profile", headers={"X-UI-Token": "secret-ui"}).status_code == 200


def test_usage_math() -> None:
    usage = extract_usage(
        {
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
                "prompt_cache_hit_tokens": 40,
                "prompt_cache_miss_tokens": 60,
            }
        }
    )
    assert usage == {
        "input_tokens": 100,
        "output_tokens": 50,
        "total_tokens": 150,
        "cache_hit_tokens": 40,
        "cache_miss_tokens": 60,
    }
    cost = compute_cost(
        model="deepseek-chat",
        input_tokens=100,
        output_tokens=50,
        cache_hit_tokens=40,
        cache_miss_tokens=60,
        pricing={
            "deepseek-chat": {
                "input_per_million": 1.0,
                "cache_hit_per_million": 0.5,
                "output_per_million": 2.0,
            }
        },
    )
    # 40*0.5 + 60*1.0 + 50*2.0 = 180 per million
    assert cost == pytest.approx(180 / 1_000_000)
