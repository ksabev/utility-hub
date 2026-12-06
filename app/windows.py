"""Self-reading (самоотчет) window reminders.

Providers report windows on every run (the portal publishes them weeks ahead),
so the weekly schedule is enough to know about them. This module only decides,
once a minute from the scheduler loop, when to push:

- "open":     the first day of the window, from NOTIFY_HOUR
- "reminder": REMIND_DAYS_BEFORE_END days before the end, unless a
              self-reading is already on record. The provider portal is
              re-checked first, so a reading submitted there counts.
"""
import logging
from datetime import date, datetime, timedelta
from urllib.parse import quote

from . import db, notify
from .config import provider_dir
from .providers import PROVIDERS
from .providers.base import Context

log = logging.getLogger("utility_hub.windows")

NOTIFY_HOUR = 9
REMIND_DAYS_BEFORE_END = 1
RETRY_AFTER = timedelta(minutes=30)     # after a failed push or portal re-check

_retry_at = {}


def state(w, today=None):
    """upcoming | open | done | closed"""
    today = (today or date.today()).isoformat()
    if w["end"] < today:
        return "closed"
    if w["submitted"] or w["done_at"]:
        return "done"
    return "open" if w["start"] <= today else "upcoming"


def active(today=None):
    """Windows not yet over, for the dashboard."""
    today = today or date.today()
    out = []
    for w in db.list_windows(not_ended_before=today.isoformat()):
        w["state"] = state(w, today)
        w["days_to_start"] = (date.fromisoformat(w["start"]) - today).days
        w["days_left"] = (date.fromisoformat(w["end"]) - today).days
        out.append(w)
    return out


def tick(now=None):
    now = now or datetime.now()
    cfg = db.get_setting("ntfy")
    if not cfg.get("url") or not cfg.get("windows", True) or now.hour < NOTIFY_HOUR:
        return
    today = now.date()
    for w in db.list_windows(not_ended_before=today.isoformat()):
        key = (w["source_id"], w["meter_id"], w["start"])
        if state(w, today) != "open" or _retry_at.get(key, now) > now:
            continue
        try:
            _tick_one(w, key, today, cfg)
            _retry_at.pop(key, None)
        except Exception as e:
            log.error(f"Self-reading notice for {key} failed, retrying in {RETRY_AFTER}: {e}")
            _retry_at[key] = now + RETRY_AFTER


def _tick_one(w, key, today, cfg):
    remind_on = date.fromisoformat(w["end"]) - timedelta(days=REMIND_DAYS_BEFORE_END)
    if today >= remind_on and not w["notified_reminder"]:
        if _recheck(w):
            db.update_window(*key, submitted=1)
            return
        _push(w, cfg, today, reminder=True)
        # A reminder covers the "open" one too if both fall on the same day
        db.update_window(*key, notified_reminder=db.now(), notified_open=w["notified_open"] or db.now())
    elif not w["notified_open"]:
        _push(w, cfg, today, reminder=False)
        db.update_window(*key, notified_open=db.now())


def mark_done(source_id, meter_id, start):
    return db.update_window(source_id, meter_id, start, done_at=db.now())


def _recheck(w):
    """Ask the provider whether a self-reading is already on record."""
    src = db.get_source(w["source_id"])
    provider = src and PROVIDERS.get(src["provider"])
    if not provider:
        return False
    ctx = Context(source_id=src["id"], settings=src["settings"], meters=db.list_meters(src["id"]),
                  cache_dir=provider_dir(src["id"]), log=logging.getLogger(f"utility_hub.{provider.id}"))
    try:
        fresh = provider.check_windows(ctx)
    except Exception as e:
        log.warning(f"Window re-check for {src['name']} failed, reminding anyway: {e}")
        return False
    db.upsert_windows(src["id"], fresh)
    return any(f.meter == w["meter_id"] and f.start == w["start"] and f.submitted for f in fresh)


def _push(w, cfg, today, reminder):
    start, end = (date.fromisoformat(w[k]).strftime("%d.%m") for k in ("start", "end"))
    name = w["alias"] or w["meter_id"]
    if reminder:
        title = "❗ Самоотчет: последен шанс"
        days = (date.fromisoformat(w["end"]) - today).days
        lead = "Днес е последният ден" if days <= 0 else f"Остават {days + 1} дни (до {end} вкл.)"
        body = f"{name}: {lead}. Още няма подаден самоотчет."
    else:
        title = "Самоотчет: периодът е отворен"
        body = f"{name}: можеш да подадеш показание от {start} до {end}."
    if last := _last_reading(w):
        body += f"\nПоследно фактурирано: {last}"

    actions = []
    if w["url"]:
        actions.append(f"view, Подай, {w['url']}")
    if cfg.get("app_url"):
        done = (f"{cfg['app_url'].rstrip('/')}/windows/{w['source_id']}/"
                f"{quote(w['meter_id'])}/{w['start']}/done")
        actions.append(f"http, Подадох, {done}, method=POST, clear=true")
    notify.send(title, body, priority="high" if reminder else "default",
                tags="utility-hub,self-reading", settings=cfg, actions=actions)
    log.info(f"Self-reading {'reminder' if reminder else 'notice'} sent for {name} {w['start']}")


def _last_reading(w):
    rows = {}
    for r in db.all_readings():
        if r["source_id"] == w["source_id"] and r["meter_id"] == w["meter_id"] and \
                r["metric"] in ("meter_reading", "reading_type"):
            rows.setdefault(r["period"], {})[r["metric"]] = r["value"] if r["text"] is None else r["text"]
    for period in sorted(rows, reverse=True):
        d = rows[period]
        if d.get("meter_reading") is not None:
            kind = f" ({d['reading_type']})" if d.get("reading_type") else ""
            return f"{d['meter_reading']:g} m³ за {period}{kind}"
    return None
