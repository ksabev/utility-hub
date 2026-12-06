"""Self-reading window reminders: when they fire, and when they stay quiet."""
from datetime import datetime

import pytest

from app import db, notify, windows
from app.providers.base import ReadingWindow


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr("app.crypto.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.crypto.SECRET_KEY_PATH", tmp_path / "secret.key")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    from app import crypto
    crypto.reset()
    db.init()
    sid = db.save_source("sofiyskavoda", "Вода", True, {"email": "x", "password": "y"}, {"password"})
    db.upsert_meter(sid, "2000000001", "water", alias="вода Къща")
    db.upsert_windows(sid, [ReadingWindow("2000000001", "2026-12-22", "2026-12-31", False, "https://portal")])
    db.set_setting("ntfy", {"url": "http://ntfy.test/t", "token": "", "on": "never",
                            "windows": True, "app_url": "http://hub:8090"})
    sent = []
    monkeypatch.setattr(notify, "send", lambda title, body, **kw: sent.append((title, body, kw)))
    rechecks = []
    monkeypatch.setattr(windows, "_recheck", lambda w: rechecks.append(w) or False)
    windows._retry_at.clear()
    return {"sid": sid, "sent": sent, "rechecks": rechecks,
            "key": (sid, "2000000001", "2026-12-22")}


def tick(ts):
    windows.tick(datetime.fromisoformat(ts))


def test_open_then_reminder(env):
    for ts in ("2026-12-21 10:00", "2026-12-22 08:59"):
        tick(ts)
    assert env["sent"] == []                          # before the window / before 09:00

    tick("2026-12-22 09:00")
    tick("2026-12-22 18:00")
    assert len(env["sent"]) == 1                      # once, not every minute
    title, body, kw = env["sent"][0]
    assert "отворен" in title and "22.12 до 31.12" in body
    assert kw["actions"][0] == "view, Подай, https://portal"
    assert "http://hub:8090/windows/" in kw["actions"][1] and "method=POST" in kw["actions"][1]

    tick("2026-12-30 09:00")
    tick("2026-12-30 12:00")
    assert len(env["sent"]) == 2 and len(env["rechecks"]) == 1
    title, body, kw = env["sent"][1]
    assert title.startswith("❗") and "Остават 2 дни" in body and kw["priority"] == "high"


def test_reminder_alone_when_window_first_seen_late(env):
    tick("2026-12-31 09:30")
    assert len(env["sent"]) == 1 and "последният ден" in env["sent"][0][1]


def test_quiet_when_marked_done(env):
    windows.mark_done(*env["key"])
    tick("2026-12-22 09:00")
    tick("2026-12-30 09:00")
    assert env["sent"] == []


def test_quiet_when_portal_shows_submission(env, monkeypatch):
    tick("2026-12-22 09:00")
    monkeypatch.setattr(windows, "_recheck", lambda w: True)
    tick("2026-12-30 09:00")
    assert len(env["sent"]) == 1
    assert windows.active(datetime(2026, 12, 30).date())[0]["state"] == "done"


def test_submitted_never_flips_back(env):
    db.update_window(*env["key"], submitted=1)
    db.upsert_windows(env["sid"], [ReadingWindow("2000000001", "2026-12-22", "2026-12-31", False)])
    assert db.list_windows()[0]["submitted"] == 1


def test_failed_push_backs_off(env, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("ntfy down")
    monkeypatch.setattr(notify, "send", boom)
    tick("2026-12-22 09:00")
    assert db.list_windows()[0]["notified_open"] is None
    monkeypatch.setattr(notify, "send", lambda title, body, **kw: env["sent"].append(title))
    tick("2026-12-22 09:10")                          # inside the back-off
    assert env["sent"] == []
    tick("2026-12-22 09:31")
    assert len(env["sent"]) == 1


def test_disabled_in_settings(env):
    cfg = db.get_setting("ntfy")
    db.set_setting("ntfy", {**cfg, "windows": False})
    tick("2026-12-22 09:00")
    assert env["sent"] == []
