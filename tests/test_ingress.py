"""Home Assistant ingress: the prefix is honoured only as the app, only in its exact shape."""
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


def test_malformed_prefix_ignored(client):
    page = client.get("/sources", headers={"X-Ingress-Path": '/x"><script>'}).text
    assert "<script>" not in page.split("<head>")[0] and 'href="/sources"' in page


def test_no_prefix_outside_home_assistant(client, monkeypatch):
    monkeypatch.setattr("app.main.INGRESS", False)
    page = client.get("/sources", headers={"X-Ingress-Path": PREFIX}).text
    assert PREFIX not in page


def test_static_files_under_prefix(client):
    r = client.get("/static/app.css", headers={"X-Ingress-Path": PREFIX})
    assert r.status_code == 200 and "text/css" in r.headers["content-type"]


def test_api_and_forms_under_prefix(client):
    assert client.get("/api/ha", headers={"X-Ingress-Path": PREFIX}).status_code == 200
    r = client.post("/settings/schedule", data={"enabled": "on", "weekday": "0", "time": "07:00"},
                    headers={"X-Ingress-Path": PREFIX}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"{PREFIX}/settings/schedule")


def test_ui_open_but_api_locked_when_token_set(client):
    """The app always has an API token (for the integration); ingress pages must still load."""
    db.set_setting("api", {"token": "uh_secret"})
    h = {"X-Ingress-Path": PREFIX}
    assert client.get("/sources", headers=h).status_code == 200
    assert client.get("/static/app.css", headers=h).status_code == 200
    assert client.get("/api/ha", headers=h).status_code == 401
    assert client.get("/api/ha", headers={**h, "Authorization": "Bearer uh_secret"}).status_code == 200


def test_integrations_page_under_prefix(client):
    import socket
    page = client.get("/settings/integrations", headers={"X-Ingress-Path": PREFIX}).text
    assert f'action="{PREFIX}/settings/integrations/api-token"' in page
    assert f"<code>http://{socket.gethostname()}:8080/api/ha</code>" in page


def test_every_page_links_under_prefix(client):
    import re
    for path in ("/", "/sources", "/sources/new?provider=electrohold", "/invoices", "/runs", "/exports",
                 "/settings/notifications", "/settings/schedule", "/settings/integrations"):
        page = client.get(path, headers={"X-Ingress-Path": PREFIX}).text
        links = re.findall(r'(?:href|src|action|formaction|hx-[a-z]+)="(/[^"]*)"', page)
        assert links and all(link.startswith(PREFIX) for link in links), (path, links)
