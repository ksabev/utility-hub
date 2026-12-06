"""ntfy push notifications."""
import logging

import requests

from . import db

log = logging.getLogger("utility_hub.notify")


# Tags are plain words, never emoji shortcodes: ntfy-android turns those into
# emoji in the title, and small screens (smart bands) can't render most of them.
def send(title, message, priority="default", tags="utility-hub", settings=None, actions=None):
    cfg = settings or db.get_setting("ntfy")
    if not cfg.get("url"):
        raise RuntimeError("ntfy URL не е настроен")
    # Query params instead of headers: ntfy headers are ASCII-only, titles are Cyrillic
    params = {"title": title, "priority": priority, "tags": tags}
    if actions:
        params["actions"] = "; ".join(actions)
    headers = {"Authorization": f"Bearer {cfg['token']}"} if cfg.get("token") else {}
    r = requests.post(cfg["url"], params=params, data=message.encode("utf-8"),
                      headers=headers, timeout=10)
    r.raise_for_status()


def run_finished(run_id, errors, stats):
    cfg = db.get_setting("ntfy")
    if not cfg.get("url") or cfg.get("on") == "never":
        return
    if not errors and cfg.get("on") != "always":
        return
    try:
        if errors:
            send("⚠ Сметки: грешка при обновяване", "\n".join(errors), priority="high",
                 tags="utility-hub,error", settings=cfg)
        else:
            total = sum(v.get("readings", 0) for v in stats.values() if isinstance(v, dict))
            send("✓ Сметки: обновено", f"Run #{run_id}: {total} записа", settings=cfg)
    except Exception as e:
        log.error(f"ntfy failed: {e}")
