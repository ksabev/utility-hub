"""Weekly collection loop. Runs on settings.schedule.weekday at .time (local TZ),
plus a catch-up run on startup if the last run is older than a week. The loop
wakes every minute, which also drives the self-reading window reminders."""
import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import db, runner, windows
from .config import TZ

log = logging.getLogger("utility_hub.scheduler")


def next_run(now=None):
    cfg = db.get_setting("schedule")
    if not cfg.get("enabled"):
        return None
    tz = ZoneInfo(TZ)
    now = now or datetime.now(tz)
    hh, mm = (int(x) for x in cfg.get("time", "07:00").split(":"))
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    target += timedelta(days=(int(cfg.get("weekday", 0)) - now.weekday()) % 7)
    if target <= now:
        target += timedelta(days=7)
    return target


async def loop():
    last = db.last_run()
    if db.get_setting("schedule").get("enabled") and (
            not last or datetime.fromisoformat(last["started_at"]) < datetime.now() - timedelta(days=7)):
        log.info("Catch-up run on startup")
        await asyncio.to_thread(runner.run, "startup")

    while True:
        try:
            await asyncio.to_thread(windows.tick)
        except Exception:
            log.exception("Window tick failed")
        target = next_run()
        if not target:
            await asyncio.sleep(60)
            continue
        # Sleep in short slices so schedule changes in the UI take effect quickly
        delay = (target - datetime.now(target.tzinfo)).total_seconds()
        if delay > 60:
            await asyncio.sleep(60)
            continue
        await asyncio.sleep(max(delay, 0))
        log.info("Scheduled run")
        await asyncio.to_thread(runner.run, "schedule")
