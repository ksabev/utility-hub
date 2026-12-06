"""Full backup → restore on another installation, and what restore refuses."""
import io
import tarfile

import pytest
from fastapi.testclient import TestClient

from app import backup, crypto, db


def _point_at(monkeypatch, d):
    for target in ("app.config.DATA_DIR", "app.db.DATA_DIR", "app.crypto.DATA_DIR"):
        monkeypatch.setattr(target, d)
    monkeypatch.setattr("app.db.DB_PATH", d / "utility-hub.db")
    monkeypatch.setattr("app.crypto.SECRET_KEY_PATH", d / "secret.key")
    crypto.reset()


@pytest.fixture
def two_installs(tmp_path, monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir(), new.mkdir()
    _point_at(monkeypatch, old)
    db.init()
    sid = db.save_source("electrohold", "Къща", True, {"email": "a@example.com", "password": "s3cret"},
                         {"password"})
    db.set_setting("api", {"token": "uh_old"})
    (old / "sources" / str(sid)).mkdir(parents=True)
    (old / "sources" / str(sid) / "inv.pdf").write_bytes(b"%PDF-1.4 demo")
    archive = tmp_path / "backup.tar.gz"
    backup.create(archive)
    _point_at(monkeypatch, new)
    db.init()
    db.save_source("overgas", "Чужд", True, {"email": "x", "password": "y"}, {"password"})
    yield {"archive": archive, "new": new, "monkeypatch": monkeypatch}
    crypto.reset()


def test_roundtrip_keeps_passwords_and_pdfs(two_installs):
    res = backup.restore(two_installs["archive"])
    assert res["sources"] == 1 and res["unreadable"] == []
    src = db.list_sources()[0]
    assert src["name"] == "Къща" and src["settings"]["password"] == "s3cret"
    assert db.get_setting("api")["token"] == "uh_old"
    assert (two_installs["new"] / "sources" / "1" / "inv.pdf").read_bytes() == b"%PDF-1.4 demo"
    kept = two_installs["new"] / res["previous"]
    assert (kept / "utility-hub.db").exists() and (kept / "secret.key").exists()


def test_archive_without_key_reports_unreadable(two_installs, tmp_path):
    stripped = tmp_path / "nokey.tar.gz"
    with tarfile.open(two_installs["archive"]) as src, tarfile.open(stripped, "w:gz") as dst:
        for m in src.getmembers():
            if m.name != "secret.key":
                dst.addfile(m, src.extractfile(m) if m.isfile() else None)
    (two_installs["new"] / "secret.key").unlink()     # nothing to fall back on
    crypto.reset()
    assert backup.restore(stripped)["unreadable"] == ["Къща"]


def _tar(tmp_path, entries):
    p = tmp_path / "evil.tar.gz"
    with tarfile.open(p, "w:gz") as t:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return p


@pytest.mark.parametrize("name", ["../escape", "/etc/passwd", "sources/../../x", "app.py"])
def test_refuses_unexpected_paths(two_installs, tmp_path, name):
    with pytest.raises(backup.RestoreError):
        backup.restore(_tar(tmp_path, [("utility-hub.db", b""), (name, b"x")]))
    assert db.list_sources()[0]["name"] == "Чужд"            # untouched


def test_refuses_non_database(two_installs, tmp_path):
    with pytest.raises(backup.RestoreError):
        backup.restore(_tar(tmp_path, [("utility-hub.db", b"not sqlite at all")]))
    assert db.list_sources()[0]["name"] == "Чужд"


def test_http_download_and_upload(two_installs, monkeypatch):
    monkeypatch.setattr("app.scheduler.loop", _noop)
    from app.main import app
    with TestClient(app) as c:
        r = c.post("/settings/restore", files={"archive": ("b.tar.gz", two_installs["archive"].read_bytes())},
                   follow_redirects=False)
        assert r.status_code == 303 and "msg=" in r.headers["location"]
        assert db.list_sources()[0]["name"] == "Къща"
        got = c.get("/exports/backup.tar.gz")
        assert got.status_code == 200 and got.content[:2] == b"\x1f\x8b"


async def _noop():
    pass
