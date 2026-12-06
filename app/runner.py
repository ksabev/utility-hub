"""One collection run across all enabled sources."""
import io
import logging
import threading

from . import db, notify
from .config import provider_dir
from .outputs import influx
from .providers import PROVIDERS
from .providers.base import Context

log = logging.getLogger("utility_hub.runner")
_lock = threading.Lock()


def is_running():
    return _lock.locked()


def run(trigger="manual", source_ids=None):
    """Returns run id, or None if a run is already in progress."""
    if not _lock.acquire(blocking=False):
        return None
    try:
        return _run(trigger, source_ids)
    finally:
        _lock.release()


def _run(trigger, source_ids):
    run_id = db.start_run(trigger)
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
    root = logging.getLogger("utility_hub")
    root.addHandler(handler)

    errors, stats = [], {}
    try:
        for src in db.list_sources():
            if not src["enabled"] or (source_ids and src["id"] not in source_ids):
                continue
            label = src["name"]
            provider = PROVIDERS.get(src["provider"])
            if not provider:
                errors.append(f"{label}: непознат доставчик {src['provider']}")
                continue
            ctx = Context(source_id=src["id"], settings=src["settings"],
                          meters=db.list_meters(src["id"]), cache_dir=provider_dir(src["id"]),
                          log=logging.getLogger(f"utility_hub.{provider.id}"))
            log.info(f"--- {label} ({provider.name})")
            try:
                res = provider.fetch(ctx)
            except Exception as e:
                log.exception(f"{label} failed")
                errors.append(f"{label}: {e}")
                continue
            for m in res.meters:
                db.upsert_meter(src["id"], m.meter_id, provider.kind,
                                alias=None if _exists(ctx, m.meter_id) else m.alias, meta=None)
            n = db.upsert_readings(src["id"], res.readings)
            db.upsert_documents(src["id"], res.documents)
            db.upsert_windows(src["id"], res.windows)
            stats[label] = {**res.stats, "readings": n}
            errors += [f"{label}: {e}" for e in res.errors]
            log.info(f"{label}: {n} readings stored")

        try:
            if influx.enabled():
                stats["influx"] = influx.push_all()
        except Exception as e:
            log.exception("Influx push failed")
            errors.append(f"Influx: {e}")
    finally:
        if errors:
            log.warning(f"Completed with {len(errors)} error(s)")
        else:
            log.info("Completed successfully")
        root.removeHandler(handler)
        db.finish_run(run_id, errors, stats, buf.getvalue())

    notify.run_finished(run_id, errors, stats)
    return run_id


def _exists(ctx, meter_id):
    return any(m["meter_id"] == meter_id for m in ctx.meters)
