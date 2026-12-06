"""Home Assistant ingress: the prefix is honoured only from the Supervisor's proxy."""
import pytest
from fastapi.testclient import TestClient

from app import db

PREFIX = "/api/hassio_ingress/AbC123_-x"


@pytest.fixture
def client(tmp_path, monkeypatch):
    for target in ("app.config.DATA_DIR", "app.db.DATA_DIR", "app.crypto.DATA_DIR"):
        monkeypatch.setattr(target, tmp_path)
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr("app.crypto.SECRET_KEY_PATH", tmp_path / "secret.key")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    from app import crypto
    crypto.reset()
    monkeypatch.setattr("app.scheduler.loop", _noop)
    monkeypatch.setattr("app.main.INGRESS", True)
    monkeypatch.setattr("app.main.INGRESS_PROXY", "testclient")   # TestClient's peer address
    from app.main import app
    db.init()
    with TestClient(app) as c:
        yield c


async def _noop():
    pass


def test_links_carry_the_prefix(client):
    page = client.get("/sources", headers={"X-Ingress-Path": PREFIX}).text
    assert f'href="{PREFIX}/static/app.css' in page
    assert f'href="{PREFIX}/sources"' in page
    assert 'href="/sources"' not in page


def test_redirects_carry_the_prefix(client):
    r = client.get("/settings", headers={"X-Ingress-Path": PREFIX}, follow_redirects=False)
    assert r.headers["location"] == f"{PREFIX}/sources"


def test_prefix_ignored_from_others(client, monkeypatch):
    monkeypatch.setattr("app.main.INGRESS_PROXY", "172.30.32.2")
    page = client.get("/sources", headers={"X-Ingress-Path": PREFIX}).text
    assert PREFIX not in page and 'href="/sources"' in page


def test_malformed_prefix_ignored(client):
    page = client.get("/sources", headers={"X-Ingress-Path": '/x"><script>'}).text
    assert "<script>" not in page.split("<head>")[0] and 'href="/sources"' in page


def test_no_prefix_outside_home_assistant(client, monkeypatch):
    monkeypatch.setattr("app.main.INGRESS", False)
    page = client.get("/sources", headers={"X-Ingress-Path": PREFIX}).text
    assert PREFIX not in page
