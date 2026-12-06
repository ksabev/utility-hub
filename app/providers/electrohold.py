"""Electrohold (ex-CEZ) customer portal: invoices (+ PDFs) and monthly day/night consumption."""
import hashlib
import json
import re
import time

import requests

from . import electrohold_pdf, pdfcache
from .base import DiscoveredMeter, Document, FetchResult, Field, Provider, Reading

BASE_URL = "https://info.electrohold.bg/webint/vok/"
INDEX_URL = BASE_URL + "index.php"
VOK_URL = BASE_URL + "vok.php"
VOK_DATA_URL = BASE_URL + "vok_data3.php"

PERIOD_RE = re.compile(r"ОТ\s+(\d{2})\.(\d{2})\.(\d{4})\s+ДО\s+(\d{2})\.(\d{2})\.(\d{4})")


class Electrohold(Provider):
    id = "electrohold"
    name = "Електрохолд"
    kind = "electricity"
    description = "Фактури (с PDF и разбивка на цените) и месечна дневна/нощна консумация от info.electrohold.bg"
    fields = [
        Field("email", "Имейл", "email"),
        Field("password", "Парола", "password"),
    ]
    meter_meta_fields = [
        Field("point", "Точка на измерване", required=False,
              help="Напр. 32Z103000680038B. Без нея се теглят само фактурите."),
    ]

    def fetch(self, ctx):
        res = FetchResult()
        pdf_kwh = {}

        # getpwr corrupts the server-side session for vok_data3, so invoices
        # go first and consumption uses a fresh login.
        try:
            session = self._login(ctx)
            records = self._fetch_invoices(session, ctx)
            invoices = self._group_invoices(records)
            for (month, itn), inv in invoices.items():
                res.readings.append(Reading(itn, month, "amount_eur", round(inv["amount_eur"], 2)))
                res.readings.append(Reading(itn, month, "invoice", text=inv["inv_nom"]))
            res.meters += [DiscoveredMeter(itn) for itn in {k[1] for k in invoices}]
            res.stats["invoices"] = len(invoices)
            pdf_kwh = self._fetch_pdfs(session, records, ctx, res)
        except Exception as e:
            ctx.log.exception("Electrohold invoices failed")
            res.errors.append(f"фактури: {e}")

        try:
            consumption = self._fetch_consumption(self._login(ctx), ctx)
        except Exception as e:
            ctx.log.exception("Electrohold consumption failed")
            res.errors.append(f"консумация: {e}")
            consumption = {}
        # Invoice PDFs fill months/meters the consumption API doesn't return
        # (e.g. meters without a metering point)
        filled = 0
        for key, c in pdf_kwh.items():
            if key not in consumption:
                consumption[key] = c
                filled += 1
        if consumption:
            for (month, itn), c in consumption.items():
                res.readings += [Reading(itn, month, k, c[k]) for k in ("day_kwh", "night_kwh", "total_kwh")]
            res.stats["consumption"] = len(consumption)
            res.stats["consumption_from_pdf"] = filled

        return res

    def _login(self, ctx):
        """3-step login: GET cookies → sha256(md5(pass).upper() + cez_session) → POST flow."""
        s = ctx.settings
        session = requests.Session()

        session.get(INDEX_URL, timeout=15)
        cez_session = session.cookies.get("cez_session")
        if not cez_session:
            raise RuntimeError("Порталът не върна cez_session cookie")

        md5_hash = hashlib.md5(s["password"].encode()).hexdigest().upper()
        sap = hashlib.sha256((md5_hash + cez_session).encode()).hexdigest()
        ts = str(int(time.time()))

        resp = session.post(INDEX_URL, data={
            "email": s["email"], "password": sap, "action": "login",
            "loginsalt": cez_session, "time": ts,
        }, headers={"X-Requested-With": "XMLHttpRequest", "Referer": INDEX_URL}, timeout=15)
        result = json.loads(resp.text)
        if not result.get("valid"):
            raise RuntimeError(f"Грешен вход: {result}")

        session.post(INDEX_URL, data={
            "action": "flow", "email": s["email"], "passmd": sap, "cezrp": "0", "time": ts,
        }, headers={"Referer": INDEX_URL}, timeout=15, allow_redirects=True)

        ctx.log.info("Electrohold: logged in")
        return session

    def _fetch_consumption(self, session, ctx):
        """{(month, itn): {day_kwh, night_kwh, total_kwh}} for meters with a metering point."""
        consumption = {}
        for m in ctx.meters:
            point = m["meta"].get("point")
            if not point:
                continue
            resp = session.post(INDEX_URL, data={"ca": point, "action": "getpwr"},
                                params={"action": "getpwr"}, headers={
                                    "X-Requested-With": "XMLHttpRequest", "Referer": VOK_URL,
                                }, timeout=15)
            data = json.loads(resp.text)
            if isinstance(data, dict):
                entries = [data[str(i)] for i in range(len(data)) if str(i) in data]
            else:
                entries = data if isinstance(data, list) else []

            for e in entries:
                day = float(e.get("day") or 0)
                night = float(e.get("night") or 0)
                consumption[(e["date"][:7], m["meter_id"])] = {
                    "day_kwh": day, "night_kwh": night, "total_kwh": day + night,
                }
            ctx.log.info(f"Electrohold: {m['alias']} - {len(entries)} consumption records")
        return consumption

    def _fetch_invoices(self, session, ctx):
        """Raw invoice records from vok_data3 (one per invoice, with the PDF token in D)."""
        # devbg is session-specific and has to be scraped from vok.php every time
        resp = session.get(VOK_URL, timeout=15)
        m = re.search(r'"devbg"\s*:\s*"([A-Za-z0-9+/=]{50,})"', resp.text)
        if not m:
            raise RuntimeError("Не намерих devbg token във vok.php")
        time.sleep(1)

        resp = session.post(VOK_DATA_URL, data={"fromdate": "01.01.2020", "devbg": m.group(1)},
                            headers={"X-Requested-With": "XMLHttpRequest", "Referer": VOK_URL},
                            timeout=30)
        data = json.loads(resp.text)
        if not isinstance(data, dict) or "data" not in data:
            raise RuntimeError("Неочакван формат на фактурите")

        ctx.log.info(f"Electrohold: {len(data['data'])} invoices in portal")
        return data["data"]

    @staticmethod
    def _month(inv):
        """Billing month = end of the billing period."""
        pm = PERIOD_RE.search(inv["DESCR"])
        if pm:
            return f"{pm.group(6)}-{pm.group(5)}"
        parts = inv["INV_DATE"].split(".")
        return f"{parts[2]}-{parts[1]}"

    @staticmethod
    def _amount_eur(inv):
        # TA_INV is in EUR for every invoice, including pre-2026 ones; TA_INV_E is
        # the display string in the original currency ("280.94 лв.") - don't convert.
        return float(inv["TA_INV"])

    def _group_invoices(self, records):
        """{(month, itn): {inv_nom, amount_eur}}"""
        invoices = {}
        for inv in records:
            month, amount = self._month(inv), self._amount_eur(inv)
            key = (month, inv["ITN"])
            if key in invoices:
                invoices[key]["amount_eur"] += amount
                invoices[key]["inv_nom"] += f", {inv['INV_NOM']}"
            else:
                invoices[key] = {"inv_nom": inv["INV_NOM"], "amount_eur": amount}
        return invoices

    def _fetch_pdfs(self, session, records, ctx, res):
        """Download missing invoice PDFs, parse each once (cached as a .json sidecar)
        and emit the tariff breakdown as readings. Returns billed kWh per (month, itn)."""
        pdf_dir = ctx.cache_dir / "pdfs"
        pdf_dir.mkdir(exist_ok=True)
        downloads, failed = 0, 0
        parsed_by_key, pdf_kwh = {}, {}
        for inv in records:
            month, itn, nom = self._month(inv), inv["ITN"], inv["INV_NOM"]
            name = f"{itn}_{nom}_{month}.pdf"
            path = pdf_dir / name
            if not (path.exists() and path.stat().st_size > 1000):
                # TE "e" = current e-invoice, "pdf" = older archive; the portal JS
                # posts the row's D token to index.php with these actions.
                action = {"e": "vpdf", "pdf": "vpdf21"}.get(inv.get("TE"))
                if not action or not inv.get("D"):
                    continue
                try:
                    r = session.post(INDEX_URL, data={"devbg": inv["D"], "action": action},
                                     headers={"Referer": VOK_URL}, timeout=60)
                    if r.status_code != 200 or not r.content.startswith(b"%PDF"):
                        raise RuntimeError(f"HTTP {r.status_code}, {r.headers.get('content-type')}")
                    path.write_bytes(r.content)
                    downloads += 1
                    time.sleep(0.5)
                except Exception as e:
                    failed += 1
                    ctx.log.warning(f"Electrohold: PDF {nom} failed: {e}")
                    continue

            res.documents.append(Document(itn, month, nom, f"pdfs/{name}",
                                          issued=_iso(inv["INV_DATE"]),
                                          amount_eur=round(self._amount_eur(inv), 2)))
            parsed = pdfcache.parsed(path, electrohold_pdf, ctx.log)
            if parsed:
                parsed_by_key.setdefault((month, itn), []).append(parsed)

        for (month, itn), docs in parsed_by_key.items():
            res.readings += _pdf_readings(itn, month, docs)
            day = sum(d.get("day_kwh") or 0 for d in docs)
            night = sum(d.get("night_kwh") or 0 for d in docs)
            if day or night:
                pdf_kwh[(month, itn)] = {"day_kwh": day, "night_kwh": night, "total_kwh": day + night}
        res.stats.update(pdfs=len(res.documents), new_pdfs=downloads, parsed_pdfs=sum(map(len, parsed_by_key.values())))
        if failed:
            res.errors.append(f"{failed} PDF-а не се изтеглиха")
        ctx.log.info(f"Electrohold: {len(res.documents)} PDFs ({downloads} new), "
                     f"{res.stats['parsed_pdfs']} parsed")
        return pdf_kwh


# Summed across invoices for the same meter/month; everything else is last-wins
PDF_SUM = {"energy_eur", "network_eur", "net_eur", "vat_eur"}
PDF_VALUES = ["day_price", "night_price", "access_dist_price", "access_trans_price",
              "transfer_dist_price", "transfer_trans_price", "compensation_price",
              "day_reading", "night_reading", "days", "power_kw"]


def _pdf_readings(itn, month, docs):
    out = []
    for k in PDF_SUM:
        vals = [d[k] for d in docs if d.get(k) is not None]
        if vals:
            out.append(Reading(itn, month, k, round(sum(vals), 2)))
    main = max(docs, key=lambda d: (d.get("day_kwh") or 0) + (d.get("night_kwh") or 0))
    out += [Reading(itn, month, k, main[k]) for k in PDF_VALUES if main.get(k) is not None]
    # Billed kWh pair with the invoice amounts (the consumption API can be keyed differently)
    for k in ("day_kwh", "night_kwh"):
        vals = [d[k] for d in docs if d.get(k) is not None]
        if vals:
            out.append(Reading(itn, month, f"billed_{k}", sum(vals)))
    if main.get("meter_no"):
        out.append(Reading(itn, month, "meter_no", text=main["meter_no"]))
    return out


def _iso(bg_date):
    d, m, y = bg_date.split(".")
    return f"{y}-{m}-{d}"
