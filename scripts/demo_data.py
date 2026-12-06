"""Fill an empty data dir with two years of made-up bills, for trying the UI
and for the README screenshots. Nothing here is real: accounts, meter numbers,
invoices and amounts are invented (prices are in the range of 2025-2026
Bulgarian regulated tariffs).

    DATA_DIR=./demo python -m scripts.demo_data
    DATA_DIR=./demo uvicorn app.main:app --port 8090
"""
import math
import random
from datetime import date, timedelta

from app import db
from app.providers.base import Document, Reading, ReadingWindow

VAT = 1.2
random.seed(7)


def months(n, end):
    y, m = end
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out[::-1]


def winter(period, amp):
    """1 + amp in January, 1 - amp in July."""
    m = int(period[5:])
    return 1 + amp * math.cos((m - 1) / 12 * 2 * math.pi)


def electricity(meter, periods, base_day, base_night, ev=0, inv0=0):
    out, day_r, night_r = [], 12000.0 + inv0, 8000.0 + inv0
    for i, p in enumerate(periods):
        new_tariff = p >= "2026-07"
        day_price, night_price = (0.09297, 0.04103) if new_tariff else (0.08612, 0.03781)
        net = {"access_dist_price": 0.00721, "access_trans_price": 0.00412,
               "transfer_dist_price": 0.01893, "transfer_trans_price": 0.00531}
        network = sum(net.values())
        day = round(base_day * winter(p, 0.35) * random.uniform(0.9, 1.1))
        night = round((base_night * winter(p, 0.3) + ev * random.uniform(0.7, 1.2)) * random.uniform(0.95, 1.05))
        energy = day * day_price + night * night_price
        netw = (day + night) * network
        amount = round((energy + netw) * VAT, 2)
        day_r += day
        night_r += night
        out += [Reading(meter, p, k, v) for k, v in {
            "day_kwh": day, "night_kwh": night, "total_kwh": day + night,
            "billed_day_kwh": day, "billed_night_kwh": night, "amount_eur": amount,
            "day_price": day_price, "night_price": night_price, **net,
            "energy_eur": round(energy, 2), "network_eur": round(netw, 2),
            "net_eur": round(energy + netw, 2), "vat_eur": round((energy + netw) * 0.2, 2),
            "day_reading": day_r, "night_reading": night_r, "days": 30, "power_kw": 12,
        }.items()]
        out += [Reading(meter, p, "invoice", text=f"{4100000000 + inv0 * 100 + i}"),
                Reading(meter, p, "meter_no", text=f"9{meter[-6:]}")]
    return out


def gas(meter, periods):
    out, reading = [], 3100.0
    for i, p in enumerate(periods):
        m3 = round(max(8, 210 * winter(p, 0.95) * random.uniform(0.85, 1.15)))
        cal = round(random.uniform(10.6, 10.9), 2)
        mwh = m3 * cal / 1000
        gas_p = 41.8 if p < "2026-04" else 44.97
        dist_p, supply_p = 18.71, 3.01
        g, d, s = mwh * gas_p, mwh * dist_p, mwh * supply_p
        grid = 1.4
        net = g + d + s + grid
        reading += m3
        out += [Reading(meter, p, k, v) for k, v in {
            "m3": m3, "kwh": round(mwh * 1000, 1), "calorific": cal,
            "gas_price": gas_p, "dist_price": dist_p, "supply_price": supply_p,
            "gas_eur": round(g, 2), "dist_eur": round(d, 2), "supply_eur": round(s, 2), "grid_eur": grid,
            "net_eur": round(net, 2), "vat_eur": round(net * 0.2, 2), "amount_eur": round(net * VAT, 2),
            "meter_reading": reading,
        }.items()]
        out += [Reading(meter, p, "invoice", text=f"{7700000000 + i}"),
                Reading(meter, p, "meter_no", text="G4-0012345")]
    return out


def water(meter, periods):
    out, reading = [], 640.0
    for i, p in enumerate(periods):
        price = 1.051 if p >= "2026-01" else 0.935
        real = i % 6 == 5
        m3 = round(random.uniform(9, 15) + (6 if real else 0), 2)
        reading += m3
        net = m3 * price
        out += [Reading(meter, p, k, v) for k, v in {
            "m3": m3, "price": price, "supply_price": price, "supply_eur": round(net, 2),
            "net_eur": round(net, 2), "vat_eur": round(net * 0.2, 2), "amount_eur": round(net * VAT, 2),
            "meter_reading": reading, "estimated": 0.0 if real else 1.0,
        }.items()]
        out += [Reading(meter, p, "invoice", text=f"01500{i:05d}"),
                Reading(meter, p, "reading_type", text="Интернет отчитане" if real else "изчислен отчет"),
                Reading(meter, p, "meter_no", text="1234567890")]
    return out


def docs(meter, readings, prefix):
    by = {(r.period): r for r in readings if r.metric == "invoice"}
    amt = {r.period: r.value for r in readings if r.metric == "amount_eur"}
    return [Document(meter, p, r.text, f"pdfs/{prefix}_{r.text}.pdf",
                     issued=f"{p}-28", amount_eur=amt.get(p)) for p, r in by.items()]


def main():
    db.init()
    if db.list_sources():
        raise SystemExit("DATA_DIR already has sources; use an empty one")
    # Never log in anywhere with the made-up accounts
    db.set_setting("schedule", {"enabled": False, "weekday": 0, "time": "07:00"})
    periods = months(23, (2026, 11))

    el = db.save_source("electrohold", "Къща", True, {"email": "house@example.com", "password": "demo"},
                        {"password"})
    for meter, alias, args in (("300000000001", "Къща основен", (420, 260, 0, 0)),
                               ("300000000002", "Зарядно кола", (20, 30, 260, 1)),
                               ("300000000003", "Работилница", (90, 25, 0, 2))):
        db.upsert_meter(el, meter, "electricity", alias=alias)
        rs = electricity(meter, periods, *args)
        db.upsert_readings(el, rs)
        db.upsert_documents(el, docs(meter, rs, "el"))

    gs = db.save_source("overgas", "Газ", True, {"email": "house@example.com", "password": "demo"}, {"password"})
    db.upsert_meter(gs, "1000123456", "gas", alias="Газ къща")
    rs = gas("1000123456", periods[:-1])
    db.upsert_readings(gs, rs)
    db.upsert_documents(gs, docs("1000123456", rs, "gas"))

    wa = db.save_source("sofiyskavoda", "Вода", True, {"email": "house@example.com", "password": "demo"},
                        {"password"})
    db.upsert_meter(wa, "2000000001", "water", alias="Вода къща")
    rs = water("2000000001", periods)
    db.upsert_readings(wa, rs)
    db.upsert_documents(wa, docs("2000000001", rs, "water"))
    start = date.today() - timedelta(days=2)
    db.upsert_windows(wa, [ReadingWindow("2000000001", start.isoformat(), (start + timedelta(days=9)).isoformat(),
                                         False, "https://example.com/self-reading")])

    run = db.start_run("schedule")
    db.finish_run(run, [], {"Къща": {"readings": 1200}, "Газ": {"readings": 300}, "Вода": {"readings": 250}},
                  "demo data\n")
    print(f"demo data written to {db.DB_PATH}")


if __name__ == "__main__":
    main()
