"""Pivot long-format readings into the wide tables the UI, API and CSVs use."""
import csv
import io
from collections import defaultdict

from . import db

ELECTRICITY_COLUMNS = ["period", "source", "meter", "alias", "day_kwh", "night_kwh", "total_kwh",
                       "amount_eur", "price_eur_kwh", "invoice"]
GAS_COLUMNS = ["period", "source", "meter", "alias", "mwh", "kwh", "m3", "amount_eur",
               "price_eur_mwh", "price_eur_kwh", "price_eur_m3", "invoice"]
BILL_COLUMNS = ["period", "source", "meter", "alias", "days", "day_kwh", "night_kwh", "total_kwh",
                "kwh_per_day", "night_share", "day_price", "night_price", "network_price",
                "energy_eur", "network_eur", "vat_eur", "amount_eur", "eur_per_kwh",
                "single_tariff_extra_eur", "compensation_price", "day_reading", "night_reading",
                "meter_no", "invoice"]
GAS_BILL_COLUMNS = ["period", "source", "meter", "alias", "mwh", "m3", "calorific", "gas_price",
                    "dist_price", "supply_price", "gas_eur", "dist_eur", "supply_eur", "grid_eur",
                    "net_eur", "vat_eur", "total_eur", "eur_per_mwh", "meter_reading", "meter_no", "invoice"]
WATER_COLUMNS = ["period", "source", "meter", "alias", "m3", "amount_eur", "price_eur_m3", "price",
                 "net_eur", "vat_eur", "meter_reading", "reading_type", "estimated", "invoice"]
NETWORK_PRICES = ("access_dist_price", "access_trans_price", "transfer_dist_price", "transfer_trans_price")
VAT = 1.2
RAW_COLUMNS = ["period", "source", "provider", "meter", "alias", "kind", "metric", "value", "text",
               "updated_at"]


def _ratio(a, b, digits=5):
    return round(a / b, digits) if a and b else None


def _grouped(kind):
    """{(period, source_id, meter_id): {alias, metric: value|text}}"""
    rows = defaultdict(dict)
    for r in db.all_readings():
        if r["kind"] != kind:
            continue
        row = rows[(r["period"], r["source_id"], r["meter_id"])]
        row["alias"] = r["alias"]
        row[r["metric"]] = r["text"] if r["value"] is None else r["value"]
    return rows


def electricity():
    out = []
    for (period, src, meter), d in sorted(_grouped("electricity").items()):
        out.append({
            "period": period, "source": src, "meter": meter, "alias": d["alias"],
            "day_kwh": d.get("day_kwh"), "night_kwh": d.get("night_kwh"),
            "total_kwh": d.get("total_kwh"), "amount_eur": d.get("amount_eur"),
            "price_eur_kwh": _ratio(d.get("amount_eur"), d.get("total_kwh")),
            "invoice": d.get("invoice"),
        })
    return out


def bills():
    """Electricity invoices with the PDF breakdown and derived per-kWh figures.
    Only months that have a parsed invoice PDF."""
    out = []
    for (period, src, meter), d in sorted(_grouped("electricity").items()):
        if d.get("energy_eur") is None:
            continue
        day, night = d.get("billed_day_kwh", d.get("day_kwh")), d.get("billed_night_kwh", d.get("night_kwh"))
        total = (day or 0) + (night or 0) or d.get("total_kwh")
        net_prices = [d[k] for k in NETWORK_PRICES if d.get(k) is not None]
        extra = None
        if night and d.get("day_price") is not None and d.get("night_price") is not None:
            # What the night kWh would have cost at the day rate, incl. VAT
            extra = round(night * (d["day_price"] - d["night_price"]) * VAT, 2)
        out.append({
            "period": period, "source": src, "meter": meter, "alias": d["alias"],
            "days": d.get("days"), "day_kwh": day, "night_kwh": night, "total_kwh": total,
            "kwh_per_day": _ratio(total, d.get("days"), 1),
            "night_share": _ratio(night, total, 3),
            "day_price": d.get("day_price"), "night_price": d.get("night_price"),
            "network_price": round(sum(net_prices), 5) if net_prices else None,
            "energy_eur": d.get("energy_eur"), "network_eur": d.get("network_eur"),
            "vat_eur": d.get("vat_eur"), "amount_eur": d.get("amount_eur"),
            "eur_per_kwh": _ratio(d.get("amount_eur"), total),
            "single_tariff_extra_eur": extra,
            "compensation_price": d.get("compensation_price"),
            "day_reading": d.get("day_reading"), "night_reading": d.get("night_reading"),
            "meter_no": d.get("meter_no"), "invoice": d.get("invoice"),
        })
    return out


def gas_bills():
    """Gas invoices with the PDF breakdown. total_eur is the invoice itself
    (net + VAT); amount_eur on the gas table also folds in credit notes."""
    out = []
    for (period, src, meter), d in sorted(_grouped("gas").items()):
        if d.get("net_eur") is None:
            continue
        mwh = _mwh(d.get("kwh"))
        total = round(d["net_eur"] + (d.get("vat_eur") or 0), 2)
        out.append({
            "period": period, "source": src, "meter": meter, "alias": d["alias"],
            "mwh": mwh, "m3": d.get("m3"), "calorific": d.get("calorific"),
            **{k: d.get(k) for k in ("gas_price", "dist_price", "supply_price", "gas_eur", "dist_eur",
                                     "supply_eur", "grid_eur", "net_eur", "vat_eur")},
            "total_eur": total,
            "eur_per_mwh": _ratio(total, (d.get("kwh") or 0) / 1000, 2),
            "meter_reading": d.get("meter_reading"), "meter_no": d.get("meter_no"),
            "invoice": d.get("invoice"),
        })
    return out


def _mwh(kwh):
    # Gas is billed by energy (MWh) since ~2020; m³ is kept only as reference
    return None if not kwh else round(kwh / 1000, 3)


def gas():
    out = []
    for (period, src, meter), d in sorted(_grouped("gas").items()):
        out.append({
            "period": period, "source": src, "meter": meter, "alias": d["alias"],
            "mwh": _mwh(d.get("kwh")), "kwh": d.get("kwh"), "m3": d.get("m3"),
            "amount_eur": d.get("amount_eur"),
            "price_eur_mwh": _ratio(d.get("amount_eur"), (d.get("kwh") or 0) / 1000),
            "price_eur_kwh": _ratio(d.get("amount_eur"), d.get("kwh")),
            "price_eur_m3": _ratio(d.get("amount_eur"), d.get("m3")),
            "invoice": d.get("invoice"),
        })
    return out


def water():
    """price_eur_m3 is the bill (incl. VAT) per m³; price is the tariff (excl. VAT)
    of the latest invoice line, the one that applies going forward."""
    out = []
    for (period, src, meter), d in sorted(_grouped("water").items()):
        out.append({
            "period": period, "source": src, "meter": meter, "alias": d["alias"],
            "m3": d.get("m3"), "amount_eur": d.get("amount_eur"),
            "price_eur_m3": _ratio(d.get("amount_eur"), d.get("m3"), 4),
            **{k: d.get(k) for k in ("price", "net_eur", "vat_eur", "meter_reading", "reading_type")},
            "estimated": None if d.get("estimated") is None else bool(d["estimated"]),
            "invoice": d.get("invoice"),
        })
    return out


def overview():
    """One row per month: per-meter kWh/EUR, electricity totals, gas, water, grand total."""
    meters = [m for m in db.list_meters() if m["kind"] == "electricity"]
    months = defaultdict(lambda: defaultdict(float))
    for r in electricity():
        m = months[r["period"]]
        key = f"{r['source']}:{r['meter']}"
        if r["total_kwh"] is not None:
            m[f"{key}:kwh"] += r["total_kwh"]
            m["electricity_kwh"] += r["total_kwh"]
        if r["amount_eur"] is not None:
            m[f"{key}:eur"] += r["amount_eur"]
            m["electricity_eur"] += r["amount_eur"]
    for r in gas():
        m = months[r["period"]]
        m["gas_kwh"] += r["kwh"] or 0
        m["gas_m3"] += r["m3"] or 0
        m["gas_eur"] += r["amount_eur"] or 0
    for r in water():
        m = months[r["period"]]
        m["water_m3"] += r["m3"] or 0
        m["water_eur"] += r["amount_eur"] or 0

    columns = ["period"]
    for mt in meters:
        columns += [f"{mt['alias']} kWh", f"{mt['alias']} EUR"]
    columns += ["Ток kWh", "Ток EUR", "Газ MWh", "Газ m3", "Газ EUR", "Вода m3", "Вода EUR", "Общо EUR"]

    rows = []
    for period in sorted(months):
        m = months[period]
        row = {"period": period}
        for mt in meters:
            key = f"{mt['source_id']}:{mt['meter_id']}"
            row[f"{mt['alias']} kWh"] = m.get(f"{key}:kwh")
            row[f"{mt['alias']} EUR"] = _round(m.get(f"{key}:eur"))
        row["Ток kWh"] = m.get("electricity_kwh")
        row["Ток EUR"] = _round(m.get("electricity_eur"))
        row["Газ m3"] = m.get("gas_m3")
        row["Газ MWh"] = _mwh(m.get("gas_kwh"))
        row["Газ EUR"] = _round(m.get("gas_eur"))
        row["Вода m3"] = m.get("water_m3")
        row["Вода EUR"] = _round(m.get("water_eur"))
        row["Общо EUR"] = _round(sum(m.get(k) or 0 for k in ("electricity_eur", "gas_eur", "water_eur")))
        rows.append(row)
    return columns, rows


def current_prices():
    """Prices that apply now (from the latest invoice of each kind), incl. VAT,
    plus the 12-month effective average. Feeds the utility pages and /api/ha.
    Electricity: (energy + network) × VAT per tariff zone, in €/kWh and €/MWh.
    Gas: (gas + distribution + supply) × VAT, €/MWh. Water: all services × VAT, €/m³."""
    out = {}
    el = bills()
    if el:
        last = max(r["period"] for r in el)
        cur = [r for r in el if r["period"] == last]
        net = _avg(cur, "network_price")
        day, night = _avg(cur, "day_price"), _avg(cur, "night_price")
        recent = [r for r in el if r["period"] > _months_before(last, 12)]
        kwh = sum(r["total_kwh"] or 0 for r in recent)
        out["electricity"] = {
            "period": last,
            "day_eur_kwh": _vat(day, net), "night_eur_kwh": _vat(night, net),
            "avg_eur_kwh": round(sum(r["amount_eur"] or 0 for r in recent) / kwh, 5) if kwh else None,
            "day_price": day, "night_price": night, "network_price": net,
        }
        for k in ("day", "night", "avg"):
            v = out["electricity"][f"{k}_eur_kwh"]
            out["electricity"][f"{k}_eur_mwh"] = round(v * 1000, 2) if v is not None else None
    gb = gas_bills()
    if gb:
        cur = gb[-1]
        parts = [cur.get(k) for k in ("gas_price", "dist_price", "supply_price")]
        recent = [r for r in gb if r["period"] > _months_before(cur["period"], 12)]
        mwh = sum(r["mwh"] or 0 for r in recent)
        out["gas"] = {
            "period": cur["period"],
            "eur_mwh": round(sum(parts) * VAT, 2) if all(p is not None for p in parts) else None,
            "avg_eur_mwh": round(sum(r["total_eur"] for r in recent) / mwh, 2) if mwh else None,
            **{k: cur.get(k) for k in ("gas_price", "dist_price", "supply_price", "calorific")},
        }
    wa = [r for r in water() if r["price"] is not None]
    if wa:
        cur = wa[-1]
        recent = [r for r in wa if r["period"] > _months_before(cur["period"], 12)]
        m3 = sum(r["m3"] or 0 for r in recent)
        out["water"] = {
            "period": cur["period"],
            "eur_m3": round(cur["price"] * VAT, 4),
            "avg_eur_m3": round(sum(r["amount_eur"] or 0 for r in recent) / m3, 4) if m3 else None,
            "price": cur["price"],
        }
    return out


def _avg(rows, field):
    # Regulated tariffs are identical across meters, so the mean is the tariff
    vals = [r[field] for r in rows if r.get(field) is not None]
    return round(sum(vals) / len(vals), 5) if vals else None


def _vat(*prices):
    return None if any(p is None for p in prices) else round(sum(prices) * VAT, 5)


def _months_before(period, n):
    y, m = map(int, period.split("-"))
    m -= n
    while m < 1:
        y, m = y - 1, m + 12
    return f"{y:04d}-{m:02d}"


def raw():
    return [{"period": r["period"], "source": r["source_id"], "provider": r["provider"],
             "meter": r["meter_id"], "alias": r["alias"], "kind": r["kind"], "metric": r["metric"],
             "value": r["value"], "text": r["text"], "updated_at": r["updated_at"]}
            for r in db.all_readings()]


def _round(v):
    return round(v, 2) if v else None


def to_csv(columns, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if v is None else v) for k, v in r.items()})
    # BOM so Excel opens Cyrillic correctly
    return "﻿" + buf.getvalue()


def table(name):
    """(columns, rows) for an export name."""
    if name == "electricity":
        return ELECTRICITY_COLUMNS, electricity()
    if name == "gas":
        return GAS_COLUMNS, gas()
    if name == "water":
        return WATER_COLUMNS, water()
    if name == "overview":
        return overview()
    if name == "bills":
        return BILL_COLUMNS, bills()
    if name == "gas_bills":
        return GAS_BILL_COLUMNS, gas_bills()
    if name == "raw":
        return RAW_COLUMNS, raw()
    raise KeyError(name)
