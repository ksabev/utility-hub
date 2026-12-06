"""SQLite store.

readings is long-format: one row per (source, meter, period, metric). Upserts
never delete, so history survives providers trimming their portals.
"""
import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from . import crypto
from .config import DATA_DIR, DB_PATH

log = logging.getLogger("utility_hub.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    settings TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meters (
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    meter_id TEXT NOT NULL,
    alias TEXT NOT NULL,
    kind TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source_id, meter_id)
);
CREATE TABLE IF NOT EXISTS readings (
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    meter_id TEXT NOT NULL,
    period TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL,
    text TEXT,
    updated_at TEXT NOT NULL,
    first_seen TEXT,
    PRIMARY KEY (source_id, meter_id, period, metric)
);
CREATE TABLE IF NOT EXISTS documents (
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    number TEXT NOT NULL,
    meter_id TEXT NOT NULL,
    period TEXT NOT NULL,
    issued TEXT,
    filename TEXT NOT NULL,
    amount_eur REAL,
    added_at TEXT NOT NULL,
    PRIMARY KEY (source_id, number)
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    trigger TEXT NOT NULL,
    ok INTEGER,
    errors TEXT NOT NULL DEFAULT '[]',
    stats TEXT NOT NULL DEFAULT '{}',
    log TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS windows (
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    meter_id TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    submitted INTEGER NOT NULL DEFAULT 0,
    done_at TEXT,
    notified_open TEXT,
    notified_reminder TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source_id, meter_id, start)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {
    # weekday: 0 = Monday … 6 = Sunday
    "schedule": {"enabled": True, "weekday": 0, "time": "07:00"},
    # windows: self-reading reminders; app_url: base URL for the "done" button in them
    "ntfy": {"url": "", "token": "", "on": "failure", "windows": True, "app_url": ""},
    "influx": {"enabled": False, "url": "", "org": "", "bucket": "", "token": ""},
    # Bearer token for /api/* (Home Assistant integration, Grafana). Empty = API open.
    "api": {"token": ""},
}
SECRET_SETTING_FIELDS = {"token"}


def now():
    return datetime.now().isoformat(timespec="seconds")


@contextmanager
def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init():
    with connect() as c:
        c.execute("PRAGMA journal_mode = WAL")
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(readings)")}
        if "first_seen" not in cols:
            c.execute("ALTER TABLE readings ADD COLUMN first_seen TEXT")
    reencrypt_secrets()


def reencrypt_secrets():
    """Re-seal stored secrets whose algorithm isn't the current one (see crypto.py).
    Returns how many values were re-sealed."""
    def reseal(blob):
        d = json.loads(blob)
        stale = {k for k, v in d.items() if crypto.needs_reseal(v)}
        for k in stale:
            plain = crypto.decrypt(d[k])
            if plain:                       # undecryptable (key lost): leave as is
                d[k] = crypto.encrypt(plain)
        return (json.dumps(d, ensure_ascii=False), len(stale)) if stale else (None, 0)

    count = 0
    with connect() as c:
        for table, key in (("settings", "key"), ("sources", "id")):
            col = "value" if table == "settings" else "settings"
            for row in c.execute(f"SELECT {key}, {col} FROM {table}").fetchall():
                new, n = reseal(row[1])
                if new:
                    c.execute(f"UPDATE {table} SET {col} = ? WHERE {key} = ?", (new, row[0]))
                    count += n
    if count:
        log.info(f"Re-encrypted {count} stored secret(s) with {crypto.current()}")
    return count


# --- settings ---

def get_setting(key):
    with connect() as c:
        row = c.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    value = dict(DEFAULT_SETTINGS.get(key, {}))
    if row:
        value.update(json.loads(row["value"]))
    return crypto.decrypt_fields(value)


def set_setting(key, value):
    stored = crypto.encrypt_fields(value, SECRET_SETTING_FIELDS)
    with connect() as c:
        c.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                  "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                  (key, json.dumps(stored, ensure_ascii=False)))


# --- sources ---

def _source(row, decrypt=True):
    s = dict(row)
    settings = json.loads(s["settings"])
    s["settings"] = crypto.decrypt_fields(settings) if decrypt else settings
    return s


def list_sources():
    with connect() as c:
        return [_source(r) for r in c.execute("SELECT * FROM sources ORDER BY id")]


def get_source(source_id):
    with connect() as c:
        row = c.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
    return _source(row) if row else None


def save_source(provider, name, enabled, settings, secret_fields, source_id=None):
    stored = json.dumps(crypto.encrypt_fields(settings, secret_fields), ensure_ascii=False)
    with connect() as c:
        if source_id:
            c.execute("UPDATE sources SET name = ?, enabled = ?, settings = ? WHERE id = ?",
                      (name, int(enabled), stored, source_id))
            return source_id
        cur = c.execute("INSERT INTO sources (provider, name, enabled, settings, created_at) "
                        "VALUES (?, ?, ?, ?, ?)", (provider, name, int(enabled), stored, now()))
        return cur.lastrowid


def delete_source(source_id):
    with connect() as c:
        c.execute("DELETE FROM sources WHERE id = ?", (source_id,))


# --- meters ---

def list_meters(source_id=None):
    q = ("SELECT m.*, s.provider, s.name AS source_name FROM meters m "
         "JOIN sources s ON s.id = m.source_id")
    args = ()
    if source_id is not None:
        q += " WHERE m.source_id = ?"
        args = (source_id,)
    q += " ORDER BY m.kind, m.source_id, m.position, m.meter_id"
    with connect() as c:
        rows = [dict(r) for r in c.execute(q, args)]
    for r in rows:
        r["meta"] = json.loads(r["meta"])
    return rows


def upsert_meter(source_id, meter_id, kind, alias=None, meta=None, position=None):
    """Insert a meter; on conflict only overwrite fields that were passed."""
    with connect() as c:
        row = c.execute("SELECT * FROM meters WHERE source_id = ? AND meter_id = ?",
                        (source_id, meter_id)).fetchone()
        if row:
            c.execute("UPDATE meters SET alias = ?, kind = ?, meta = ?, position = ? "
                      "WHERE source_id = ? AND meter_id = ?",
                      (alias if alias is not None else row["alias"], kind,
                       json.dumps(meta, ensure_ascii=False) if meta is not None else row["meta"],
                       position if position is not None else row["position"],
                       source_id, meter_id))
        else:
            if position is None:
                position = c.execute("SELECT COUNT(*) FROM meters WHERE source_id = ?",
                                     (source_id,)).fetchone()[0]
            c.execute("INSERT INTO meters (source_id, meter_id, alias, kind, meta, position) "
                      "VALUES (?, ?, ?, ?, ?, ?)",
                      (source_id, meter_id, alias or meter_id, kind,
                       json.dumps(meta or {}, ensure_ascii=False), position))


def delete_meter(source_id, meter_id):
    with connect() as c:
        c.execute("DELETE FROM meters WHERE source_id = ? AND meter_id = ?", (source_id, meter_id))
        c.execute("DELETE FROM readings WHERE source_id = ? AND meter_id = ?", (source_id, meter_id))


# --- readings ---

def upsert_readings(source_id, readings):
    ts = now()
    rows = [(source_id, r.meter, r.period, r.metric,
             None if r.value is None else float(r.value), r.text, ts) for r in readings]
    with connect() as c:
        c.executemany(
            # first_seen is set on insert only: it records when each bill/reading
            # showed up, to learn when providers publish and tune the schedule.
            "INSERT INTO readings (source_id, meter_id, period, metric, value, text, updated_at, first_seen) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?7) "
            "ON CONFLICT(source_id, meter_id, period, metric) DO UPDATE SET "
            "value = excluded.value, text = excluded.text, updated_at = excluded.updated_at",
            rows)
    return len(rows)


def all_readings():
    with connect() as c:
        return [dict(r) for r in c.execute(
            "SELECT r.*, m.alias, m.kind, s.provider FROM readings r "
            "JOIN meters m ON m.source_id = r.source_id AND m.meter_id = r.meter_id "
            "JOIN sources s ON s.id = r.source_id "
            "ORDER BY r.period, m.kind, r.source_id, m.position, r.meter_id, r.metric")]


# --- documents ---

def upsert_documents(source_id, docs):
    ts = now()
    with connect() as c:
        c.executemany(
            "INSERT INTO documents (source_id, number, meter_id, period, issued, filename, amount_eur, added_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(source_id, number) DO UPDATE SET meter_id = excluded.meter_id, "
            "period = excluded.period, issued = excluded.issued, filename = excluded.filename, "
            "amount_eur = excluded.amount_eur",
            [(source_id, d.number, d.meter, d.period, d.issued, d.filename, d.amount_eur, ts) for d in docs])
    return len(docs)


def list_documents():
    with connect() as c:
        return [dict(r) for r in c.execute(
            "SELECT d.*, m.alias, m.kind, s.provider, s.name AS source_name FROM documents d "
            "JOIN sources s ON s.id = d.source_id "
            "LEFT JOIN meters m ON m.source_id = d.source_id AND m.meter_id = d.meter_id "
            "ORDER BY d.period DESC, m.kind, d.source_id, m.position, d.number")]


def get_document(source_id, number):
    with connect() as c:
        row = c.execute("SELECT * FROM documents WHERE source_id = ? AND number = ?",
                        (source_id, number)).fetchone()
    return dict(row) if row else None


# --- self-reading windows ---

def upsert_windows(source_id, windows):
    """Provider-reported windows. `submitted` only ever goes 0 → 1; the
    notification bookkeeping is ours and survives refreshes."""
    ts = now()
    with connect() as c:
        c.executemany(
            "INSERT INTO windows (source_id, meter_id, start, end, url, submitted, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(source_id, meter_id, start) DO UPDATE SET end = excluded.end, "
            "url = excluded.url, submitted = max(submitted, excluded.submitted), "
            "updated_at = excluded.updated_at",
            [(source_id, w.meter, w.start, w.end, w.url, int(w.submitted), ts) for w in windows])


def list_windows(not_ended_before=None):
    q = ("SELECT w.*, m.alias, m.kind, s.provider, s.name AS source_name FROM windows w "
         "JOIN sources s ON s.id = w.source_id "
         "LEFT JOIN meters m ON m.source_id = w.source_id AND m.meter_id = w.meter_id")
    args = ()
    if not_ended_before:
        q += " WHERE w.end >= ?"
        args = (not_ended_before,)
    with connect() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY w.start, w.source_id, w.meter_id", args)]


def update_window(source_id, meter_id, start, **fields):
    allowed = {"submitted", "done_at", "notified_open", "notified_reminder"}
    if not fields or set(fields) - allowed:
        raise ValueError(fields)
    sets = ", ".join(f"{k} = ?" for k in fields)
    with connect() as c:
        return c.execute(f"UPDATE windows SET {sets} WHERE source_id = ? AND meter_id = ? AND start = ?",
                         (*fields.values(), source_id, meter_id, start)).rowcount


# --- runs ---

def start_run(trigger):
    with connect() as c:
        return c.execute("INSERT INTO runs (started_at, trigger) VALUES (?, ?)",
                         (now(), trigger)).lastrowid


def finish_run(run_id, errors, stats, log):
    with connect() as c:
        c.execute("UPDATE runs SET finished_at = ?, ok = ?, errors = ?, stats = ?, log = ? WHERE id = ?",
                  (now(), int(not errors), json.dumps(errors, ensure_ascii=False),
                   json.dumps(stats, ensure_ascii=False), log, run_id))


def _run(row):
    r = dict(row)
    r["errors"] = json.loads(r["errors"])
    r["stats"] = json.loads(r["stats"])
    return r


def list_runs(limit=50):
    with connect() as c:
        return [_run(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))]


def get_run(run_id):
    with connect() as c:
        row = c.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return _run(row) if row else None


def last_run(ok_only=False):
    q = "SELECT * FROM runs WHERE finished_at IS NOT NULL"
    if ok_only:
        q += " AND ok = 1"
    with connect() as c:
        row = c.execute(q + " ORDER BY id DESC LIMIT 1").fetchone()
    return _run(row) if row else None
