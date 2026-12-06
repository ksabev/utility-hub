"""FastAPI app: UI, data API (Grafana / Home Assistant), exports."""
import asyncio
import base64
import logging
import os
import re
import secrets
import socket
import sqlite3
import tempfile
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse,
                               RedirectResponse, Response)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask

from . import __version__, addon, backup, db, exports, notify, runner, scheduler, windows
from .config import AUTH_PASSWORD, AUTH_USER, DB_PATH, INGRESS, provider_dir
from .outputs import influx
from .providers import PROVIDERS
from .providers.base import KINDS

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
HERE = Path(__file__).parent
SERIES = 8  # categorical palette slots, see static/app.css


@asynccontextmanager
async def lifespan(app):
    db.init()
    task = asyncio.create_task(scheduler.loop())
    try:
        await asyncio.to_thread(addon.announce)
    except Exception as e:
        logging.getLogger("utility_hub.addon").warning(f"Home Assistant discovery failed: {e}")
    yield
    task.cancel()


app = FastAPI(title="Utility Hub", version=__version__, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(version=__version__, providers=PROVIDERS, kinds=KINDS)
templates.env.filters["num"] = lambda v, d=0: "—" if v in (None, "") else f"{v:,.{d}f}".replace(",", " ")


def _route_path(request):
    """The path without the ingress prefix (root_path)."""
    path, root = request.url.path, request.scope.get("root_path", "")
    if root and path.startswith(root):
        return path[len(root):] or "/"
    return path


def _api_token_ok(request):
    """/api/* needs `Authorization: Bearer <token>` once a token is set."""
    token = db.get_setting("api").get("token")
    if not token:
        return True
    header = request.headers.get("authorization", "")
    return header.startswith("Bearer ") and secrets.compare_digest(header[7:].strip(), token)


@app.middleware("http")
async def api_token(request: Request, call_next):
    if _route_path(request).startswith("/api/") and not _api_token_ok(request):
        return JSONResponse({"error": "invalid or missing API token"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})
    return await call_next(request)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    path = _route_path(request)
    if AUTH_USER and path != "/health" and not (path.startswith("/api/") and db.get_setting("api").get("token")):
        ok = False
        header = request.headers.get("authorization", "")
        if header.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(user, AUTH_USER) and secrets.compare_digest(pw, AUTH_PASSWORD)
            except Exception:
                pass
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Utility Hub"'})
    return await call_next(request)


class IngressPath:
    """Home Assistant ingress serves the app under /api/hassio_ingress/<token>/
    and says so in X-Ingress-Path. Honoured only when running as a Home
    Assistant app (UH_INGRESS=1) and only in that exact shape: the prefix goes
    into root_path (templates prepend it as `base`) and is added to redirects.
    (The peer address can't be checked: --proxy-headers replaces it with the
    browser's. The header only shapes links in the response to that same
    request, so a forged one gains nothing.)"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        prefix = ""
        if scope["type"] == "http" and INGRESS:
            header = dict(scope.get("headers") or []).get(b"x-ingress-path", b"").decode()
            if re.fullmatch(r"/api/hassio_ingress/[A-Za-z0-9_-]+", header):
                prefix = header
        if not prefix:
            return await self.app(scope, receive, send)
        # ASGI: path includes root_path (Starlette strips it when routing, mounts included)
        scope = {**scope, "root_path": prefix, "path": prefix + scope["path"],
                 "raw_path": prefix.encode() + scope.get("raw_path", scope["path"].encode())}

        async def send_prefixed(message):
            if message["type"] == "http.response.start":
                headers = []
                for k, v in message.get("headers", []):
                    if k == b"location" and v.startswith(b"/") and not v.startswith(prefix.encode()):
                        v = prefix.encode() + v
                    headers.append((k, v))
                message = {**message, "headers": headers}
            await send(message)

        return await self.app(scope, receive, send_prefixed)


app.add_middleware(IngressPath)


def render(request, name, **ctx):
    ctx.setdefault("base", request.scope.get("root_path", ""))
    ctx.setdefault("running", runner.is_running())
    ctx.setdefault("nav_kinds", available_kinds())
    ctx.setdefault("flash", request.query_params.get("msg"))
    ctx.setdefault("error", request.query_params.get("err"))
    return templates.TemplateResponse(request, name, ctx)


def back(url, msg=None, err=None):
    from urllib.parse import urlencode
    q = urlencode({k: v for k, v in (("msg", msg), ("err", err)) if v})
    return RedirectResponse(f"{url}?{q}" if q else url, status_code=303)


def start_run(trigger, source_ids=None):
    if runner.is_running():
        return False
    threading.Thread(target=runner.run, args=(trigger, source_ids), daemon=True).start()
    return True


# ---------------------------------------------------------------- dashboard

def meter_colors():
    """Stable categorical slot per electricity meter; gas and water take the next two."""
    meters = [m for m in db.list_meters() if m["kind"] == "electricity"]
    slots = {f"{m['source_id']}:{m['meter_id']}": i % SERIES + 1 for i, m in enumerate(meters)}
    return meters, slots, len(meters) % SERIES + 1, (len(meters) + 1) % SERIES + 1


def status():
    last = db.last_run()
    ok = db.last_run(ok_only=True)
    nxt = scheduler.next_run()
    return {
        "running": runner.is_running(),
        "last_run": last and {"id": last["id"], "started_at": last["started_at"],
                              "finished_at": last["finished_at"], "ok": bool(last["ok"]),
                              "errors": last["errors"]},
        "last_ok_at": ok and ok["finished_at"],
        "next_run": nxt and nxt.isoformat(timespec="minutes"),
    }


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    meters, slots, gas_slot, water_slot = meter_colors()
    columns, overview = exports.overview()
    elec, gas, water = exports.electricity(), exports.gas(), exports.water()
    periods = month_range({r["period"] for r in elec + gas + water})

    def series(rows, field):
        return {f"{r['source']}:{r['meter']}:{r['period']}": r[field] for r in rows}

    kwh, eur = series(elec, "total_kwh"), series(elec, "amount_eur")
    chart = {
        "periods": periods,
        "kwh": [{"label": m["alias"], "slot": slots[f"{m['source_id']}:{m['meter_id']}"],
                 "data": [kwh.get(f"{m['source_id']}:{m['meter_id']}:{p}") for p in periods]}
                for m in meters],
        "eur": [{"label": m["alias"], "slot": slots[f"{m['source_id']}:{m['meter_id']}"],
                 "data": [eur.get(f"{m['source_id']}:{m['meter_id']}:{p}") for p in periods]}
                for m in meters],
        "gas_mwh": {p: 0 for p in periods},
        "gas_slot": gas_slot,
        "water_m3": {p: 0 for p in periods},
        "water_slot": water_slot,
    }
    gas_eur = {p: 0 for p in periods}
    for r in gas:
        chart["gas_mwh"][r["period"]] += r["mwh"] or 0
        gas_eur[r["period"]] += r["amount_eur"] or 0
    chart["gas_mwh"] = [round(chart["gas_mwh"][p], 3) or None for p in periods]
    if any(gas_eur.values()):
        chart["eur"].append({"label": "Газ", "slot": gas_slot,
                             "data": [round(gas_eur[p], 2) or None for p in periods]})
    water_eur = {p: 0 for p in periods}
    for r in water:
        chart["water_m3"][r["period"]] += r["m3"] or 0
        water_eur[r["period"]] += r["amount_eur"] or 0
    chart["water_m3"] = [round(chart["water_m3"][p], 2) or None for p in periods]
    chart["has_gas"], chart["has_water"] = bool(gas), bool(water)
    if any(water_eur.values()):
        chart["eur"].append({"label": "Вода", "slot": water_slot,
                             "data": [round(water_eur[p], 2) or None for p in periods]})

    year = str(datetime.now().year)
    ytd = {k: sum(r.get(k) or 0 for r in overview if r["period"].startswith(year))
           for k in ("Ток kWh", "Ток EUR", "Газ MWh", "Газ EUR", "Вода m3", "Вода EUR", "Общо EUR")}
    latest = next((r for r in reversed(overview) if r.get("Ток kWh")), None)
    latest_gas = next((r for r in reversed(overview) if r.get("Газ MWh")), None)
    latest_water = next((r for r in reversed(overview) if r.get("Вода m3")), None)
    return render(request, "dashboard.html", chart=chart, overview=overview[-12:][::-1],
                  columns=columns, latest=latest, latest_gas=latest_gas, latest_water=latest_water,
                  ytd=ytd, year=year, windows=windows.active(),
                  status=status(), has_sources=bool(db.list_sources()))


@app.post("/windows/{source_id}/{meter_id}/{start}/done")
def window_done(request: Request, source_id: int, meter_id: str, start: str):
    """Mark a self-reading as submitted. Called from the dashboard (form) or
    from the ntfy "Подадох" action button (plain POST, wants no redirect)."""
    if not windows.mark_done(source_id, meter_id, start):
        raise HTTPException(404)
    if "text/html" in request.headers.get("accept", ""):
        return back("/", msg="Отбелязано като подаден")
    return {"ok": True}


@app.get("/analytics")
def analytics_redirect():
    """Old single analytics page → the first utility tab that has data."""
    kinds = available_kinds()
    return RedirectResponse(f"/{kinds[0]}" if kinds else "/", status_code=301)


def available_kinds():
    """Utility kinds with at least one meter, in display order (drives the nav)."""
    have = {m["kind"] for m in db.list_meters()}
    return [k for k in KINDS if k in have]


def _period_window(periods):
    return {"from": periods[-12] if len(periods) >= 12 else (periods[0] if periods else None),
            "to": periods[-1] if periods else None}


@app.get("/electricity", response_class=HTMLResponse)
def electricity_page(request: Request):
    meters, slots, *_ = meter_colors()
    rows = exports.bills()
    elec = exports.electricity()
    periods = month_range({r["period"] for r in rows + elec})
    bills_by = {(r["period"], f"{r['source']}:{r['meter']}"): r for r in rows}
    elec_by = {(r["period"], f"{r['source']}:{r['meter']}"): r for r in elec}

    def per_meter(field, scale=1, digits=4, by=bills_by):
        """One dataset per meter; `by` picks invoice-PDF rows or plain portal rows."""
        return [{"label": m["alias"], "slot": slots[key],
                 "data": [_scaled(by.get((p, key), {}).get(field), scale, digits) for p in periods]}
                for m in meters for key in [f"{m['source_id']}:{m['meter_id']}"]]

    def total(field, p):
        vals = [r[field] for r in rows if r["period"] == p and r[field] is not None]
        return round(sum(vals), 2) if vals else None

    def avg(field, p):
        # Regulated tariff: identical across meters, so the mean is the tariff
        vals = [r[field] for r in rows if r["period"] == p and r[field] is not None]
        return round(sum(vals) / len(vals), 5) if vals else None

    def full(field, p):
        # What a kWh in that zone costs on the bill: energy + network, incl. VAT
        e, n = avg(field, p), avg("network_price", p)
        return round((e + n) * exports.VAT, 4) if e is not None and n is not None else None

    chart = {
        "periods": periods,
        "kwh": per_meter("total_kwh", 1, 0, elec_by),
        "cost": [{"label": "Енергия", "slot": 1, "data": [total("energy_eur", p) for p in periods]},
                 {"label": "Мрежа", "slot": 2, "data": [total("network_eur", p) for p in periods]},
                 {"label": "ДДС", "slot": 3, "data": [total("vat_eur", p) for p in periods]}],
        "prices": [{"label": "Дневна", "slot": 4, "data": [full("day_price", p) for p in periods], "stepped": True},
                   {"label": "Нощна", "slot": 7, "data": [full("night_price", p) for p in periods], "stepped": True}],
        "effective": per_meter("eur_per_kwh"),
        "night_share": per_meter("night_share", 100, 1),
        "per_day": per_meter("kwh_per_day", 1, 1),
    }

    last12 = [r for r in rows if r["period"] in periods[-12:]]
    s = lambda f: sum(r[f] or 0 for r in last12)
    kpis = {
        "network_share": s("network_eur") / (s("energy_eur") + s("network_eur"))
        if s("energy_eur") + s("network_eur") else None,
        "night_share": s("night_kwh") / s("total_kwh") if s("total_kwh") else None,
        "single_tariff_extra": s("single_tariff_extra_eur"),
        "kwh": s("total_kwh"), "eur": s("amount_eur"),
        **_period_window(periods),
    }
    table = sorted(last12, key=lambda r: (r["period"], r["alias"]), reverse=True)
    return render(request, "electricity.html", chart=chart, kpis=kpis, table=table,
                  prices=exports.current_prices().get("electricity"))


@app.get("/gas", response_class=HTMLResponse)
def gas_page(request: Request):
    rows = exports.gas_bills()
    periods = month_range({r["period"] for r in rows})

    def gsum(fields, p):
        vals = [r[f] for r in rows if r["period"] == p for f in fields if r[f] is not None]
        return round(sum(vals), 3) if vals else None

    def gval(field, p, min_mwh=0):
        vals = [r[field] for r in rows
                if r["period"] == p and r[field] is not None and (r["mwh"] or 0) >= min_mwh]
        return vals[0] if vals else None

    chart = {
        "periods": periods,
        "mwh": [{"label": "Газ", "slot": 4, "data": [gsum(["mwh"], p) for p in periods]}],
        "cost": [{"label": "Газ", "slot": 1, "data": [gsum(["gas_eur"], p) for p in periods]},
                 {"label": "Разпределение", "slot": 2, "data": [gsum(["dist_eur"], p) for p in periods]},
                 {"label": "Снабдяване, пренос и достъп", "slot": 5,
                  "data": [gsum(["supply_eur", "grid_eur"], p) for p in periods]},
                 {"label": "ДДС", "slot": 3, "data": [gsum(["vat_eur"], p) for p in periods]}],
        "prices": [{"label": "Газ", "slot": 1, "data": [gval("gas_price", p) for p in periods], "stepped": True},
                   {"label": "Разпределение", "slot": 2, "data": [gval("dist_price", p) for p in periods], "stepped": True},
                   {"label": "Снабдяване", "slot": 5, "data": [gval("supply_price", p) for p in periods], "stepped": True}],
        # Months under 0.1 MWh are dominated by fixed fees and would wreck the scale
        "effective": [{"label": "Газ", "slot": 1, "points": True,
                       "data": [gval("eur_per_mwh", p, 0.1) for p in periods]}],
        "calorific": [{"label": "kWh/m³", "slot": 7, "points": True,
                       "data": [gval("calorific", p) for p in periods]}],
    }
    g12 = [r for r in rows if r["period"] in periods[-12:]]
    gs = lambda f: sum(r[f] or 0 for r in g12)
    kpis = {
        "gas_share": gs("gas_eur") / gs("net_eur") if gs("net_eur") else None,
        "mwh": gs("mwh"), "m3": gs("m3"), "eur": gs("total_eur"),
        **_period_window(periods),
    }
    table = sorted(g12, key=lambda r: r["period"], reverse=True)
    return render(request, "gas.html", chart=chart, kpis=kpis, table=table,
                  prices=exports.current_prices().get("gas"))


@app.get("/water", response_class=HTMLResponse)
def water_page(request: Request):
    rows = [r for r in exports.water() if r["m3"] is not None]
    periods = month_range({r["period"] for r in rows})

    def wval(field, p, estimated=None):
        vals = [r[field] for r in rows if r["period"] == p and r[field] is not None
                and (estimated is None or bool(r["estimated"]) == estimated)]
        return round(sum(vals), 4) if vals else None

    chart = {
        "periods": periods,
        # Estimated vs real readings: a real one settles the error of all the estimates before it
        "m3": [{"label": "Изчислен отчет", "color": "--muted", "data": [wval("m3", p, True) for p in periods]},
               {"label": "Реален / самоотчет", "slot": 1, "data": [wval("m3", p, False) for p in periods]}],
        "prices": [{"label": "Тарифа с ДДС", "slot": 1, "stepped": True,
                    "data": [round(v * exports.VAT, 4) if (v := wval("price", p)) else None for p in periods]},
                   {"label": "Сметка / m³", "slot": 4, "points": True,
                    "data": [wval("price_eur_m3", p) for p in periods]}],
        "reading": [{"label": "Показание", "slot": 1, "points": True,
                     "data": [wval("meter_reading", p) for p in periods]}],
    }
    w12 = [r for r in rows if r["period"] in periods[-12:]]
    ws = lambda f: sum(r[f] or 0 for r in w12)
    latest_real = next((r for r in reversed(rows) if r["estimated"] is False), None)
    kpis = {
        "m3": ws("m3"), "eur": ws("amount_eur"),
        "estimated": sum(1 for r in w12 if r["estimated"]), "months": len(w12),
        "latest_real": latest_real and latest_real["period"],
        **_period_window(periods),
    }
    table = sorted(w12, key=lambda r: r["period"], reverse=True)
    wins = sorted(db.list_windows(), key=lambda w: w["start"], reverse=True)
    for w in wins:
        w["state"] = windows.state(w)
    return render(request, "water.html", chart=chart, kpis=kpis, table=table, windows=wins,
                  prices=exports.current_prices().get("water"))


def month_range(periods):
    """All months between the first and last, so gaps show as gaps on the axis."""
    if not periods:
        return []
    y, m = map(int, min(periods).split("-"))
    end, out = max(periods), []
    while f"{y:04d}-{m:02d}" <= end:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _scaled(v, scale, digits):
    return None if v is None else round(v * scale, digits)


@app.get("/invoices", response_class=HTMLResponse)
def invoices_page(request: Request):
    docs = db.list_documents()
    years = sorted({d["period"][:4] for d in docs}, reverse=True)
    return render(request, "invoices.html", docs=docs, years=years)


@app.get("/invoices/{source_id}/{number}.pdf")
def invoice_pdf(source_id: int, number: str, download: bool = False):
    doc = db.get_document(source_id, number)
    if not doc:
        raise HTTPException(404)
    root = provider_dir(source_id).resolve()
    path = (root / doc["filename"]).resolve()
    if root not in path.parents or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/pdf", filename=f"{number}.pdf",
                        content_disposition_type="attachment" if download else "inline")


@app.post("/run")
def run_now(request: Request):
    if not start_run("manual"):
        return back("/runs", err="Вече тече обновяване")
    return back("/runs", msg="Обновяването започна")


# ---------------------------------------------------------------- runs

@app.get("/runs", response_class=HTMLResponse)
def runs_page(request: Request):
    return render(request, "runs.html", runs=db.list_runs())


@app.get("/runs/{run_id}", response_class=HTMLResponse)
def run_page(request: Request, run_id: int):
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(404)
    return render(request, "run.html", run=run)


# ---------------------------------------------------------------- sources

@app.get("/sources", response_class=HTMLResponse)
def sources_page(request: Request):
    meters = db.list_meters()
    return render(request, "sources.html", sources=db.list_sources(),
                  meter_counts={s: sum(1 for m in meters if m["source_id"] == s)
                                for s in {m["source_id"] for m in meters}})


@app.get("/sources/new", response_class=HTMLResponse)
def source_new_page(request: Request, provider: str):
    if provider not in PROVIDERS:
        raise HTTPException(404)
    return render(request, "source.html", source=None, provider=PROVIDERS[provider], meters=[])


@app.get("/sources/{source_id}", response_class=HTMLResponse)
def source_page(request: Request, source_id: int):
    src = db.get_source(source_id)
    if not src:
        raise HTTPException(404)
    return render(request, "source.html", source=src, provider=PROVIDERS[src["provider"]],
                  meters=db.list_meters(source_id))


@app.post("/sources/save")
async def source_save(request: Request):
    form = await request.form()
    provider = PROVIDERS[form["provider"]]
    source_id = int(form["source_id"]) if form.get("source_id") else None
    existing = db.get_source(source_id)["settings"] if source_id else {}
    settings = {}
    for f in provider.fields:
        v = (form.get(f.name) or "").strip()
        # Blank secret = keep the stored one
        settings[f.name] = existing.get(f.name, "") if f.secret and not v else v
        if f.required and not settings[f.name]:
            return back(f"/sources/{source_id}" if source_id else f"/sources/new?provider={provider.id}",
                        err=f"Липсва: {f.label}")
    sid = db.save_source(provider.id, form.get("name") or provider.name, form.get("enabled") == "on",
                         settings, provider.secret_fields, source_id)
    return back(f"/sources/{sid}", msg="Записано")


@app.post("/sources/{source_id}/delete")
def source_delete(source_id: int):
    db.delete_source(source_id)
    return back("/sources", msg="Източникът е изтрит заедно с данните му")


@app.post("/sources/{source_id}/run")
def source_run(source_id: int):
    if not start_run("manual", [source_id]):
        return back(f"/sources/{source_id}", err="Вече тече обновяване")
    return back("/runs", msg="Обновяването започна")


@app.post("/sources/{source_id}/meters")
async def meters_save(request: Request, source_id: int):
    src = db.get_source(source_id)
    provider = PROVIDERS[src["provider"]]
    form = await request.form()
    for i, mid in enumerate(form.getlist("meter_id")):
        meta = {f.name: (form.get(f"{f.name}__{mid}") or "").strip() for f in provider.meter_meta_fields}
        db.upsert_meter(source_id, mid, provider.kind, alias=(form.get(f"alias__{mid}") or mid).strip(),
                        meta=meta, position=i)
    new_id = (form.get("new_meter_id") or "").strip()
    if new_id:
        meta = {f.name: (form.get(f"new_{f.name}") or "").strip() for f in provider.meter_meta_fields}
        db.upsert_meter(source_id, new_id, provider.kind,
                        alias=(form.get("new_alias") or new_id).strip(), meta=meta)
    return back(f"/sources/{source_id}", msg="Измервателите са записани")


@app.post("/sources/{source_id}/meters/{meter_id}/delete")
def meter_delete(source_id: int, meter_id: str):
    db.delete_meter(source_id, meter_id)
    return back(f"/sources/{source_id}", msg=f"Измервател {meter_id} е изтрит")


# ---------------------------------------------------------------- settings

@app.get("/settings")
def settings_root():
    return RedirectResponse("/sources")


@app.get("/settings/notifications", response_class=HTMLResponse)
def notifications_page(request: Request):
    return render(request, "settings_notifications.html", tab="notifications", cfg=db.get_setting("ntfy"))


@app.post("/settings/notifications")
def notifications_save(url: str = Form(""), token: str = Form(""), on: str = Form("failure"),
                       windows_on: str = Form(""), app_url: str = Form(""), action: str = Form("save")):
    cfg = db.get_setting("ntfy")
    cfg.update(url=url.strip(), on=on, token=token.strip() or cfg.get("token", ""),
               windows=windows_on == "on", app_url=app_url.strip().rstrip("/"))
    if action == "clear_token":
        cfg["token"] = ""
    db.set_setting("ntfy", cfg)
    if action == "test":
        try:
            notify.send("Сметки: тест", "Ако виждаш това, известията работят.", settings=cfg)
            return back("/settings/notifications", msg="Тестовото известие е изпратено")
        except Exception as e:
            return back("/settings/notifications", err=f"Неуспешно: {e}")
    return back("/settings/notifications", msg="Записано")


@app.get("/settings/schedule", response_class=HTMLResponse)
def schedule_page(request: Request):
    return render(request, "settings_schedule.html", tab="schedule", cfg=db.get_setting("schedule"),
                  next_run=scheduler.next_run())


@app.post("/settings/schedule")
def schedule_save(time: str = Form("07:00"), weekday: int = Form(0), enabled: str = Form("")):
    try:
        datetime.strptime(time, "%H:%M")
    except ValueError:
        return back("/settings/schedule", err="Часът трябва да е във формат ЧЧ:ММ")
    db.set_setting("schedule", {"enabled": enabled == "on", "weekday": weekday % 7, "time": time})
    return back("/settings/schedule", msg="Записано")


@app.get("/settings/integrations", response_class=HTMLResponse)
def integrations_page(request: Request):
    return render(request, "settings_integrations.html", tab="integrations",
                  influx=db.get_setting("influx"), api=db.get_setting("api"),
                  public_url=_public_url(request))


def _public_url(request):
    """The address other services use for the API: under ingress that is the
    app's own address on Home Assistant's internal network, not the ingress URL."""
    if request.scope.get("root_path"):
        return f"http://{socket.gethostname()}:{os.environ.get('PORT', '8080')}"
    return str(request.base_url).rstrip("/")


@app.post("/settings/integrations/influx")
def influx_save(url: str = Form(""), org: str = Form(""), bucket: str = Form(""), token: str = Form(""),
                enabled: str = Form(""), action: str = Form("save")):
    cfg = db.get_setting("influx")
    cfg.update(url=url.strip(), org=org.strip(), bucket=bucket.strip(), enabled=enabled == "on",
               token=token.strip() or cfg.get("token", ""))
    db.set_setting("influx", cfg)
    if action == "test":
        try:
            influx.test(cfg)
            return back("/settings/integrations", msg="InfluxDB: записът мина успешно")
        except Exception as e:
            return back("/settings/integrations", err=f"InfluxDB: {e}")
    return back("/settings/integrations", msg="Записано")


# ---------------------------------------------------------------- exports

EXPORTS = {
    "overview": "Месечен обзор",
    "electricity": "Ток по измерватели",
    "gas": "Газ",
    "water": "Вода",
    "bills": "Фактури за ток с разбивка (от PDF)",
    "gas_bills": "Фактури за газ с разбивка (от PDF)",
    "raw": "Всички записи (long format)",
}


@app.get("/exports", response_class=HTMLResponse)
def exports_page(request: Request):
    counts = {name: len(exports.table(name)[1]) for name in EXPORTS}
    return render(request, "exports.html", exports=EXPORTS, counts=counts)


@app.get("/exports/{name}.csv")
def export_csv(name: str):
    if name not in EXPORTS:
        raise HTTPException(404)
    columns, rows = exports.table(name)
    stamp = datetime.now().strftime("%Y%m%d")
    return Response(exports.to_csv(columns, rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="utility-hub-{name}-{stamp}.csv"'})


@app.get("/exports/utility-hub.db")
def export_db():
    """Consistent SQLite snapshot via the backup API (safe while running)."""
    tmp = Path(tempfile.mkstemp(suffix=".db")[1])
    with sqlite3.connect(DB_PATH) as src, sqlite3.connect(tmp) as dst:
        src.backup(dst)
    stamp = datetime.now().strftime("%Y%m%d")
    return FileResponse(tmp, filename=f"utility-hub-{stamp}.db", media_type="application/x-sqlite3",
                        background=BackgroundTask(tmp.unlink, missing_ok=True))


@app.get("/exports/backup.tar.gz")
def export_backup():
    """Database + encryption key + invoice PDFs, for moving the installation."""
    tmp = Path(tempfile.mkstemp(suffix=".tar.gz")[1])
    backup.create(tmp)
    stamp = datetime.now().strftime("%Y%m%d")
    return FileResponse(tmp, filename=f"utility-hub-backup-{stamp}.tar.gz", media_type="application/gzip",
                        background=BackgroundTask(tmp.unlink, missing_ok=True))


@app.post("/settings/restore")
async def restore_backup(archive: UploadFile = File(...)):
    if runner.is_running():
        return back("/exports", err="Тече обновяване, опитай след малко")
    tmp = Path(tempfile.mkstemp(suffix=".tar.gz")[1])
    try:
        with tmp.open("wb") as f:
            while chunk := await archive.read(1 << 20):
                f.write(chunk)
        try:
            res = await asyncio.to_thread(backup.restore, tmp)
        except backup.RestoreError as e:
            return back("/exports", err=str(e))
    finally:
        tmp.unlink(missing_ok=True)
    try:
        await asyncio.to_thread(addon.announce)     # the API token may have changed
    except Exception as e:
        logging.getLogger("utility_hub.addon").warning(f"Home Assistant discovery failed: {e}")
    msg = f"Възстановено: {res['sources']} доставчика. Предишните данни са в {res['previous']}"
    if res["unreadable"]:
        return back("/exports", err=msg + ". Паролите на " + ", ".join(res["unreadable"]) +
                    " не се четат (архивът е без ключа си): въведи ги наново")
    return back("/exports", msg=msg)


# ---------------------------------------------------------------- API

@app.get("/health")
def health():
    return {"ok": True, "version": __version__}


@app.get("/api/status")
def api_status():
    return status()


HA_API_VERSION = 2


@app.get("/api/ha")
def api_ha():
    """Everything the Home Assistant integration needs, in one call.

    prices: current tariffs incl. VAT (see exports.current_prices); meters: the
    latest billed month per meter; self_reading: windows that are not over yet.
    Values are month-behind by nature: they come from invoices."""
    by_kind = {"electricity": exports.electricity(), "gas": exports.gas(), "water": exports.water()}
    consumption = {"electricity": ("total_kwh", "kWh"), "gas": ("mwh", "MWh"), "water": ("m3", "m³")}
    year = str(datetime.now().year)

    def latest(rows, key):
        return next((r for r in reversed(rows) if r.get(key) is not None), None)

    meters = []
    for m in db.list_meters():
        key, unit = consumption[m["kind"]]
        rows = [r for r in by_kind[m["kind"]] if r["source"] == m["source_id"] and r["meter"] == m["meter_id"]]
        cons, bill = latest(rows, key), latest(rows, "amount_eur")
        this_year = [r for r in rows if r["period"].startswith(year)]
        meters.append({
            "id": f"{m['source_id']}:{m['meter_id']}",
            "source": m["source_id"], "source_name": m["source_name"], "provider": m["provider"],
            "meter": m["meter_id"], "alias": m["alias"], "kind": m["kind"], "unit": unit,
            "consumption_period": cons and cons["period"],
            "consumption": cons and cons[key],
            "day_kwh": cons and cons.get("day_kwh"), "night_kwh": cons and cons.get("night_kwh"),
            "bill_period": bill and bill["period"], "bill_eur": bill and bill["amount_eur"],
            "year_consumption": round(sum(r.get(key) or 0 for r in this_year), 3),
            "year_eur": round(sum(r.get("amount_eur") or 0 for r in this_year), 2),
        })
    st = status()
    return {
        "api_version": HA_API_VERSION,
        "app_version": __version__,
        "updated": st["last_ok_at"],
        "ok": bool(st["last_run"] and st["last_run"]["ok"]),
        "year": year,
        "year_eur": round(sum(m["year_eur"] for m in meters), 2),
        "prices": exports.current_prices(),
        "meters": meters,
        "self_reading": [{"id": f"{w['source_id']}:{w['meter_id']}", "alias": w["alias"] or w["meter_id"],
                          "kind": w["kind"], "start": w["start"], "end": w["end"], "state": w["state"],
                          "url": w["url"]} for w in windows.active()],
    }


@app.post("/settings/integrations/api-token")
def api_token_save(action: str = Form("generate")):
    cfg = db.get_setting("api")
    if action == "clear":
        cfg["token"] = ""
        db.set_setting("api", cfg)
        return back("/settings/integrations", msg="API token-ът е махнат, API-то е отворено")
    cfg["token"] = "uh_" + secrets.token_urlsafe(32)
    db.set_setting("api", cfg)
    return back("/settings/integrations", msg="Нов API token. Обнови го в Home Assistant и Grafana")


@app.get("/api/{name}")
def api_table(name: str, format: str = "json"):
    """Grafana (Infinity) friendly: `time` is RFC3339 at the start of the month."""
    if name not in EXPORTS:
        raise HTTPException(404)
    columns, rows = exports.table(name)
    if format == "csv":
        return PlainTextResponse(exports.to_csv(columns, rows), media_type="text/csv; charset=utf-8")
    return JSONResponse([{"time": f"{r['period']}-01T00:00:00Z", **r} for r in rows])
