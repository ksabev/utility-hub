"""Optional InfluxDB v2 output. Pushes the full history every run; same
series + timestamp overwrites, so it is idempotent."""
from datetime import datetime, timezone

import requests

from .. import db, exports


def enabled():
    cfg = db.get_setting("influx")
    return cfg.get("enabled") and cfg.get("url") and cfg.get("token")


def _ts(period):
    return int(datetime.strptime(period, "%Y-%m").replace(tzinfo=timezone.utc).timestamp())


def _tag(v):
    return str(v).replace("\\", "\\\\").replace(",", r"\,").replace("=", r"\=").replace(" ", r"\ ")


def _field(k, v):
    if isinstance(v, str):
        return f'{k}="' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"{k}={float(v)}"


def _line(measurement, tags, fields, ts):
    fields = {k: v for k, v in fields.items() if v not in ("", None)}
    if not fields:
        return None
    tag_str = "".join(f",{k}={_tag(v)}" for k, v in tags.items() if v not in ("", None))
    return f"{measurement}{tag_str} {','.join(_field(k, v) for k, v in fields.items())} {ts}"


def build_lines():
    lines = []
    for kind, rows in (("electricity", exports.electricity()), ("gas", exports.gas()),
                       ("water", exports.water())):
        for r in rows:
            fields = {k: v for k, v in r.items() if k not in ("period", "source", "meter", "alias")}
            lines.append(_line(kind, {"source": r["source"], "meter": r["meter"], "alias": r["alias"]},
                               fields, _ts(r["period"])))
    return [l for l in lines if l]


def write(lines, cfg=None):
    cfg = cfg or db.get_setting("influx")
    r = requests.post(
        cfg["url"].rstrip("/") + "/api/v2/write",
        params={"org": cfg["org"], "bucket": cfg["bucket"], "precision": "s"},
        headers={"Authorization": f"Token {cfg['token']}", "Content-Type": "text/plain; charset=utf-8"},
        data="\n".join(lines).encode(), timeout=30)
    if r.status_code != 204:
        raise RuntimeError(f"HTTP {r.status_code} {r.text[:300]}")


def push_all():
    lines = build_lines()
    write(lines)
    return {"points": len(lines)}


def test(cfg):
    """Write a heartbeat point to verify connectivity and permissions."""
    write([f"utility_hub_test ok=1 {int(datetime.now(timezone.utc).timestamp())}"], cfg)
