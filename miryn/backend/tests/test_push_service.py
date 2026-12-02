"""Push service: gated off by default, generic text only, stale tokens pruned.

No network, no real credentials, no database: sessions and HTTP are faked.
"""
import json
from types import SimpleNamespace

import pytest

from app.services import push_service


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("PUSH_ENABLED", raising=False)
    monkeypatch.delenv("FCM_SERVICE_ACCOUNT_JSON", raising=False)
    assert push_service.push_enabled() is False
    assert push_service.send_checkin_push("u1") == 0


def test_flag_without_key_is_still_off(monkeypatch):
    monkeypatch.setenv("PUSH_ENABLED", "true")
    monkeypatch.delenv("FCM_SERVICE_ACCOUNT_JSON", raising=False)
    assert push_service.push_enabled() is False


def test_message_text_is_generic():
    assert push_service.GENERIC_TITLE == "Miryn"
    assert "chat" not in push_service.GENERIC_BODY.lower()
    assert push_service.MAX_TOKENS_PER_USER >= 1


def _enable(monkeypatch, tokens):
    monkeypatch.setenv("PUSH_ENABLED", "true")
    monkeypatch.setenv("FCM_SERVICE_ACCOUNT_JSON", json.dumps({"project_id": "demo"}))
    monkeypatch.setattr(push_service, "has_sql", lambda: True)
    monkeypatch.setattr(push_service, "_tokens_for", lambda uid: tokens)
    monkeypatch.setattr(push_service, "_access_token_and_project", lambda: ("fake-access", "demo"))


def test_send_counts_accepted_and_prunes_stale(monkeypatch):
    _enable(monkeypatch, ["tok-ok-aaaaaaaaaaaaaaaaaaaa", "tok-gone-aaaaaaaaaaaaaaaaaaa"])
    removed, bodies = [], []

    def fake_post(url, json=None, headers=None, timeout=None):
        bodies.append(json)
        if json["message"]["token"].startswith("tok-gone"):
            return SimpleNamespace(status_code=404, text='{"error":{"status":"NOT_FOUND"}}')
        return SimpleNamespace(status_code=200, text="{}")

    import requests
    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(push_service, "remove_token", lambda uid, t: removed.append(t))
    assert push_service.send_checkin_push("u1") == 1
    assert removed == ["tok-gone-aaaaaaaaaaaaaaaaaaa"]
    for b in bodies:
        assert set(b["message"]["notification"]) == {"title", "body"}
        assert b["message"]["notification"]["body"] == push_service.GENERIC_BODY
        assert "data" not in b["message"]


def test_send_never_raises(monkeypatch):
    _enable(monkeypatch, ["tok-aaaaaaaaaaaaaaaaaaaaaaaa"])

    def boom():
        raise RuntimeError("no credentials")

    monkeypatch.setattr(push_service, "_access_token_and_project", boom)
    assert push_service.send_checkin_push("u1") == 0


def test_token_endpoints_require_login():
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    body = {"token": "x" * 30}
    assert client.post("/notifications/push-token", json=body).status_code in (401, 403)
    assert client.request("DELETE", "/notifications/push-token", json=body).status_code in (401, 403)
