"""Full backup and restore: database, encryption key and invoice PDFs in one
tar.gz. Moves an installation between machines (e.g. from a Docker host to
the Home Assistant app) with passwords, history and documents intact.

Archive layout (all optional except the database):

    utility-hub.db     consistent SQLite snapshot
    secret.key         master encryption key
    sources/<id>/...   downloaded invoice PDFs
"""
import logging
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from . import crypto, db

log = logging.getLogger("utility_hub.backup")

DB_NAME = "utility-hub.db"
KEY_NAME = "secret.key"
SOURCES = "sources"
REQUIRED_TABLES = {"sources", "meters", "readings", "settings"}


class RestoreError(Exception):
    pass


def create(dest: Path):
    """Write a backup archive to `dest`."""
    data_dir = db.DB_PATH.parent
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / DB_NAME
        with sqlite3.connect(db.DB_PATH) as src, sqlite3.connect(snap) as dst:
            src.backup(dst)
        with tarfile.open(dest, "w:gz") as tar:
            tar.add(snap, DB_NAME)
            if crypto.SECRET_KEY_PATH.exists():
                tar.add(crypto.SECRET_KEY_PATH, KEY_NAME)
            if (data_dir / SOURCES).is_dir():
                tar.add(data_dir / SOURCES, SOURCES)


def _safe_members(tar):
    for m in tar.getmembers():
        p = PurePosixPath(m.name)
        if p.is_absolute() or ".." in p.parts or not (m.isfile() or m.isdir()):
            raise RestoreError(f"Непозволен запис в архива: {m.name}")
        if p.parts[0] not in (DB_NAME, KEY_NAME, SOURCES) or (p.parts[0] != SOURCES and len(p.parts) > 1):
            raise RestoreError(f"Непознат файл в архива: {m.name}")
        yield m


def _check_db(path: Path):
    try:
        with sqlite3.connect(path) as c:
            if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RestoreError("Базата в архива е повредена")
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.DatabaseError as e:
        raise RestoreError(f"Това не е база на Utility Hub: {e}") from None
    if missing := REQUIRED_TABLES - tables:
        raise RestoreError(f"Това не е база на Utility Hub (липсват {', '.join(sorted(missing))})")


def restore(archive: Path):
    """Replace the data dir contents with the archive's. The current files are
    kept in DATA_DIR/pre-restore-<timestamp>/. Returns a short summary."""
    data_dir = db.DB_PATH.parent
    staging = Path(tempfile.mkdtemp(prefix=".restore-", dir=data_dir))
    try:
        try:
            with tarfile.open(archive, "r:gz") as tar:
                tar.extractall(staging, members=list(_safe_members(tar)), filter="data")
        except (tarfile.TarError, OSError, EOFError) as e:
            raise RestoreError(f"Архивът не може да се прочете: {e}") from None
        new_db = staging / DB_NAME
        if not new_db.is_file():
            raise RestoreError(f"В архива няма {DB_NAME}")
        _check_db(new_db)

        keep = data_dir / f"pre-restore-{datetime.now():%Y%m%d-%H%M%S}"
        keep.mkdir()
        for name in (DB_NAME, f"{DB_NAME}-wal", f"{DB_NAME}-shm", KEY_NAME, SOURCES):
            if (data_dir / name).exists():
                shutil.move(data_dir / name, keep / name)
        for name in (DB_NAME, KEY_NAME, SOURCES):
            if (staging / name).exists():
                shutil.move(staging / name, data_dir / name)
        if (data_dir / KEY_NAME).exists():
            (data_dir / KEY_NAME).chmod(0o600)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    crypto.reset()
    db.init()
    sources = db.list_sources()
    unreadable = [s["name"] for s in sources if _has_unreadable_secret(s["id"])]
    log.info(f"Restored backup: {len(sources)} source(s); previous data in {keep.name}")
    return {"sources": len(sources), "unreadable": unreadable, "previous": keep.name}


def _has_unreadable_secret(source_id):
    """A stored secret the current key can't open (archive without its key)."""
    import json
    with db.connect() as c:
        raw = json.loads(c.execute("SELECT settings FROM sources WHERE id = ?", (source_id,)).fetchone()[0])
    return any(crypto.algorithm_of(v) and not crypto.decrypt(v) for v in raw.values())
