"""Overgas customer portal: invoice list + PDFs (MWh, m³ and the price breakdown)."""
import re
import time
from collections import defaultdict

import requests

from . import overgas_pdf, pdfcache
from .base import DiscoveredMeter, Document, FetchResult, Field, Provider, Reading

BASE_URL = "https://my.overgas.bg"
LOGIN_URL = BASE_URL + "/login"
INVOICES_API = BASE_URL + "/o/scripting/property-invoices"
PRINT_URL = BASE_URL + "/o/overgas/print/payments/"

MONTH_MAP = {
    "Януари": "01", "Февруари": "02", "Март": "03", "Април": "04",
    "Май": "05", "Юни": "06", "Юли": "07", "Август": "08",
    "Септември": "09", "Октомври": "10", "Ноември": "11", "Декември": "12",
}
METER_ID = "main"


def _month_key(period_str):
    """'Януари 2026' → '2026-01'."""
    parts = (period_str or "").strip().split()
    if len(parts) == 2 and parts[0] in MONTH_MAP:
        return f"{parts[1]}-{MONTH_MAP[parts[0]]}"
    return None


class Overgas(Provider):
    id = "overgas"
    name = "Овергаз"
    kind = "gas"
    description = "Фактури за природен газ от my.overgas.bg (MWh, m³, разбивка на цената)"
    fields = [
        Field("email", "Имейл", "email"),
        Field("password", "Парола", "password"),
    ]

    def fetch(self, ctx):
        res = FetchResult(meters=[DiscoveredMeter(METER_ID, alias="Газ")])
        session = self._login(ctx)
        pdf_dir = ctx.cache_dir / "pdfs"
        pdf_dir.mkdir(exist_ok=True)

        resp = session.get(INVOICES_API, timeout=30, headers={"Accept": "application/json"})
        payments = resp.json().get("resource", {}).get("payments", [])
        invoices = [p for p in payments if p["type"] == "Фактура бит" and p.get("printable")]
        ctx.log.info(f"Overgas: {len(payments)} payments, {len(invoices)} printable invoices")

        monthly = defaultdict(lambda: {"m3": 0.0, "kwh": 0.0, "eur": 0.0, "inv": [], "pdfs": []})
        downloads = 0
        for inv in invoices:
            month = _month_key(inv.get("period"))
            if not month:
                continue
            path = pdf_dir / f"{inv.get('number', 'unknown')}_{month}.pdf"
            if not (path.exists() and path.stat().st_size > 1000):
                r = session.get(f"{PRINT_URL}{inv['id']}/", timeout=30)
                if r.status_code == 200 and len(r.content) > 500:
                    path.write_bytes(r.content)
                    downloads += 1
                    time.sleep(0.5)

            parsed = {}
            if path.exists():
                res.documents.append(Document(METER_ID, month, str(inv.get("number", path.stem)),
                                              f"pdfs/{path.name}",
                                              amount_eur=float(inv.get("total_amount_eur") or 0) or None))
                parsed = pdfcache.parsed(path, overgas_pdf, ctx.log) or {}

            d = monthly[month]
            d["m3"] += parsed.get("m3") or 0
            d["kwh"] += (parsed.get("mwh") or 0) * 1000
            d["eur"] += float(inv.get("total_amount_eur") or 0) or parsed.get("total_eur") or 0
            if parsed:
                d["pdfs"].append(parsed)
            num = parsed.get("invoice") or inv.get("number")
            if num:
                d["inv"].append(str(num).lstrip("0"))

        # Credit/debit notes adjust the month they refer to
        adjustments = 0
        for p in payments:
            month = _month_key(p.get("period"))
            if p["type"] != "Фактура бит" and month in monthly:
                monthly[month]["eur"] += float(p.get("total_amount_eur") or 0)
                adjustments += 1

        for month, d in monthly.items():
            if d["m3"]:
                res.readings.append(Reading(METER_ID, month, "m3", d["m3"]))
            if d["kwh"]:
                res.readings.append(Reading(METER_ID, month, "kwh", round(d["kwh"], 2)))
            res.readings.append(Reading(METER_ID, month, "amount_eur", round(d["eur"], 2)))
            if d["inv"]:
                res.readings.append(Reading(METER_ID, month, "invoice", text=", ".join(d["inv"])))
            if d["pdfs"]:
                res.readings += _pdf_readings(month, d["pdfs"])

        res.stats = {"invoices": len(invoices), "new_pdfs": downloads, "adjustments": adjustments}
        ctx.log.info(f"Overgas: {len(monthly)} months, {downloads} new PDFs, {adjustments} adjustments")
        return res

    def _login(self, ctx):
        """2-step Liferay login: list_bp for customerId → loginUser."""
        s = ctx.settings
        session = requests.Session()
        session.headers.update({"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"})
        html = session.get(LOGIN_URL, timeout=15).text

        p_auth = re.search(r"Liferay\.authToken\s*=\s*['\"]([^'\"]+)", html)
        list_bp_url = re.search(r"loginPortletListBPUrl\s*=\s*'([^']+)'", html)
        form_action = re.search(r'<form[^>]+action=["\']([^"\']+loginUser[^"\']*)', html)
        ns = re.search(r"(_com_methodia_myts_portlet_login_LoginPortlet_INSTANCE_\w+?_)", html)
        if not all([p_auth, list_bp_url, form_action, ns]):
            raise RuntimeError("Не успях да извлека login формата")
        ns = ns.group(1)
        form_action = form_action.group(1).replace("&amp;", "&")

        creds = {f"{ns}emailId": s["email"], f"{ns}password": s["password"], f"{ns}search": ""}
        resp = session.post(list_bp_url.group(1), data={**creds, f"{ns}customerId": ""},
                            headers={"X-Requested-With": "XMLHttpRequest"}, timeout=15)
        bp = resp.json()
        if not bp.get("resource"):
            raise RuntimeError("Грешен вход или няма клиентски номер")

        session.post(form_action, data={**creds, f"{ns}customerId": bp["resource"][0]["id"]},
                     timeout=15, allow_redirects=True)
        ctx.log.info("Overgas: logged in")
        return session


# Summed across invoices for the same month; everything else comes from the main one
PDF_SUM = ("dist_eur", "supply_eur", "gas_eur", "grid_eur", "net_eur", "vat_eur")
PDF_VALUES = ("dist_price", "supply_price", "gas_price", "calorific", "meter_reading")


def _pdf_readings(month, docs):
    out = []
    for k in PDF_SUM:
        vals = [d[k] for d in docs if d.get(k) is not None]
        if vals:
            out.append(Reading(METER_ID, month, k, round(sum(vals), 2)))
    main = max(docs, key=lambda d: d.get("mwh") or 0)
    out += [Reading(METER_ID, month, k, main[k]) for k in PDF_VALUES if main.get(k) is not None]
    if main.get("meter_no"):
        out.append(Reading(METER_ID, month, "meter_no", text=main["meter_no"]))
    return out
