"""API token protection and the Home Assistant payload."""
import pytest
from fastapi.testclient import TestClient

from app import db


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr("app.crypto.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.crypto.SECRET_KEY_PATH", tmp_path / "secret.key")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    from app import crypto
    crypto.reset()
    monkeypatch.setattr("app.scheduler.loop", _noop)
    from app.main import app
    db.init()
    with TestClient(app) as c:
        yield c


async def _noop():
    pass


def test_api_open_without_token(client):
    assert client.get("/api/ha").status_code == 200


def test_api_requires_token_once_set(client):
    db.set_setting("api", {"token": "uh_secret"})
    assert client.get("/api/ha").status_code == 401
    assert client.get("/api/overview", headers={"Authorization": "Bearer nope"}).status_code == 401
    ok = client.get("/api/ha", headers={"Authorization": "Bearer uh_secret"})
    assert ok.status_code == 200
    assert client.get("/api/overview", headers={"Authorization": "Bearer uh_secret"}).status_code == 200
    # UI and health stay reachable
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code == 200


def test_token_stored_encrypted(client):
    db.set_setting("api", {"token": "uh_secret"})
    with db.connect() as c:
        raw = c.execute("SELECT value FROM settings WHERE key = 'api'").fetchone()[0]
    assert "uh_secret" not in raw
    assert db.get_setting("api")["token"] == "uh_secret"


def test_generate_and_clear_token(client):
    client.post("/settings/integrations/api-token", data={"action": "generate"})
    token = db.get_setting("api")["token"]
    assert token.startswith("uh_") and len(token) > 30
    client.post("/settings/integrations/api-token", data={"action": "clear"})
    assert db.get_setting("api")["token"] == ""


def test_ha_payload_shape(client):
    d = client.get("/api/ha").json()
    assert d["api_version"] == 2
    assert {"prices", "meters", "self_reading", "updated", "ok", "app_version"} <= set(d)
