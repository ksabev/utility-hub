"""Sofiyska voda customer portal (www.sofiyskavoda.bg/cp): invoices + PDFs per
place of consumption, and the monthly self-reading window.

Laravel site with a spatie/honeypot login form: the hidden name/valid_from
fields must be echoed back and the POST must not come too fast.
"""
import html
import re
import time
from collections import defaultdict
from datetime import date

import requests

from . import pdfcache, sofiyskavoda_pdf
from .base import DiscoveredMeter, Document, FetchResult, Field, Provider, Reading, ReadingWindow

BASE_URL = "https://www.sofiyskavoda.bg"
LOGIN_URL = BASE_URL + "/login"
REPORTS_URL = BASE_URL + "/cp/consumption-reports"
ACCOUNT_URL = BASE_URL + "/cp/customer-accounts/{id}"
HISTORY_MONTHS = 36          # the longest filter the portal offers
HONEYPOT_DELAY = 3           # seconds between loading the form and posting it

# PDF values per month: summed across invoices, or taken from the latest one
PDF_SUM = ("supply_eur", "sewer_eur", "treatment_eur", "net_eur", "vat_eur")
PDF_LATEST = ("price", "supply_price", "sewer_price", "treatment_price", "meter_reading")


def _text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _dmy(s):
    d, m, y = s.split(".")
    return date(int(y), int(m), int(d)).isoformat()


def parse_accounts(page):
    """Places of consumption from /cp/consumption-reports: one <tr> each."""
    out = []
    for row in re.findall(r"<tr>(.*?)</tr>", page, re.S):
        acc = re.search(r"/cp/customer-accounts/(\d+)/readings", row)
        contract = re.search(r"Договорна сметка</div>\s*<p>\s*(\d+)", row)
        if not acc or not contract:
            continue
        name = re.search(r'<p class="mb-2[^"]*">(.*?)</p>', row, re.S)
        address = re.search(r'<p class="font-14[^"]*">(.*?)</p>', row, re.S)
        window = re.search(r"Период за подаване на самоотчет</div>\s*<p[^>]*>\s*"
                           r"(\d\d\.\d\d\.\d{4})\s*-\s*(\d\d\.\d\d\.\d{4})", row)
        out.append({
            "id": acc.group(1),
            "contract": contract.group(1),
            "name": _text(name.group(1)) if name else contract.group(1),
            "address": _text(address.group(1)) if address else "",
            "window": (_dmy(window.group(1)), _dmy(window.group(2))) if window else None,
        })
    return out


def parse_invoice_list(page):
    """[{id, number, issued}] from the invoices page."""
    out = []
    for row in re.findall(r"<tr>(.*?)</tr>", page, re.S):
        pdf = re.search(r"/invoices/(\d+)/pdf", row)
        number = re.search(r'check-radio__element">\s*(\d+)', row)
        issued = re.search(r'Дата на издаване</div>\s*<time datetime="([\d-]+)"', row)
        if pdf and number:
            out.append({"id": pdf.group(1), "number": number.group(1),
                        "issued": issued.group(1) if issued else None})
    return out


def parse_self_readings(page):
    """Dates (YYYY-MM-DD) of self-readings on record ("Самоотчети" tab)."""
    # Same markup as the "Отчети" tab: <time datetime="25.11.2026">25.11.2026</time>
    return [_dmy(d) for d in re.findall(
        r"Дата на отчет\s*</div>\s*<(?:time|p)[^>]*>\s*(\d\d\.\d\d\.\d{4})", page)]


class SofiyskaVoda(Provider):
    id = "sofiyskavoda"
    name = "Софийска вода"
    kind = "water"
    description = ("Фактури за вода от sofiyskavoda.bg (m³, цена, вид отчет) "
                   "и известие, когато се отвори периодът за самоотчет")
    fields = [
        Field("email", "Имейл", "email"),
        Field("password", "Парола", "password"),
    ]

    def fetch(self, ctx):
        res = FetchResult()
        session = self._login(ctx)
        accounts = parse_accounts(session.get(REPORTS_URL, timeout=30).text)
        if not accounts:
            raise RuntimeError("Не намерих места на консумация")
        ctx.log.info(f"Софийска вода: {len(accounts)} място/места на консумация")

        downloads = 0
        for acc in accounts:
            meter = acc["contract"]
            res.meters.append(DiscoveredMeter(meter, alias=acc["name"] or "Вода",
                                              meta={"address": acc["address"]}))
            if w := self._window(session, acc, ctx):
                res.windows.append(w)

            pdf_dir = ctx.cache_dir / "pdfs"
            pdf_dir.mkdir(exist_ok=True)
            url = ACCOUNT_URL.format(id=acc["id"])
            invoices = parse_invoice_list(session.get(
                f"{url}/invoices", params={"filter[recent_months]": HISTORY_MONTHS}, timeout=30).text)
            ctx.log.info(f"{acc['name']}: {len(invoices)} фактури")

            monthly = defaultdict(list)
            for inv in invoices:
                path = pdf_dir / f"{meter}_{inv['number']}.pdf"
                if not (path.exists() and path.stat().st_size > 1000):
                    r = session.get(f"{url}/invoices/{inv['id']}/pdf", timeout=30)
                    if r.status_code != 200 or not r.content.startswith(b"%PDF"):
                        res.errors.append(f"PDF {inv['number']}: HTTP {r.status_code}")
                        continue
                    path.write_bytes(r.content)
                    downloads += 1
                    time.sleep(0.5)
                parsed = pdfcache.parsed(path, sofiyskavoda_pdf, ctx.log)
                if not parsed:
                    res.errors.append(f"Не мога да прочета фактура {inv['number']}")
                    continue
                month = sofiyskavoda_pdf.billing_month(parsed)
                monthly[month].append(parsed)
                res.documents.append(Document(meter, month, inv["number"], f"pdfs/{path.name}",
                                              issued=inv["issued"] or parsed.get("issued"),
                                              amount_eur=parsed.get("total_eur")))
            for month, docs in monthly.items():
                res.readings += _month_readings(meter, month, docs)

        res.stats = {"accounts": len(accounts), "new_pdfs": downloads, "windows": len(res.windows)}
        ctx.log.info(f"Софийска вода: {downloads} нови PDF, {len(res.windows)} периода за самоотчет")
        return res

    def check_windows(self, ctx):
        session = self._login(ctx)
        return [w for acc in parse_accounts(session.get(REPORTS_URL, timeout=30).text)
                if (w := self._window(session, acc, ctx))]

    def _window(self, session, acc, ctx):
        if not acc["window"]:
            return None
        start, end = acc["window"]
        dates = parse_self_readings(session.get(
            ACCOUNT_URL.format(id=acc["id"]) + "/user-readings", timeout=30).text)
        submitted = any(start <= d <= end for d in dates)
        ctx.log.info(f"{acc['name']}: самоотчет {start} – {end}" + (" (подаден)" if submitted else ""))
        return ReadingWindow(acc["contract"], start, end, submitted, REPORTS_URL)

    def _login(self, ctx):
        # The portal occasionally bounces the first POST back to /login
        # (honeypot timing); one retry with a fresh session clears it.
        for attempt in (1, 2):
            session, landed = self._try_login(ctx)
            if "/cp/" in landed:
                ctx.log.info("Софийска вода: logged in")
                return session
            ctx.log.warning(f"Софийска вода: login attempt {attempt} landed on {landed}")
        raise RuntimeError("Грешен вход (имейл/парола)")

    def _try_login(self, ctx):
        s = ctx.settings
        session = requests.Session()
        session.headers.update({"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"})
        page = session.get(LOGIN_URL, timeout=15).text
        # The page has two login forms; the header dropdown one doesn't log in
        start = page.rfind(f'action="{LOGIN_URL}"')
        form = page[start:page.find("</form>", start)] if start >= 0 else ""
        data = dict(re.findall(r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"', form))
        if "_token" not in data:
            raise RuntimeError("Не успях да извлека login формата")
        data.update(email=s["email"], password=s["password"])
        time.sleep(HONEYPOT_DELAY)
        r = session.post(LOGIN_URL, data=data, timeout=20)
        return session, r.url


def _month_readings(meter, month, docs):
    latest = max(docs, key=lambda d: d.get("period_to") or "")
    out = [
        Reading(meter, month, "m3", round(sum(d.get("m3") or 0 for d in docs), 3)),
        Reading(meter, month, "amount_eur", round(sum(d.get("total_eur") or 0 for d in docs), 2)),
        Reading(meter, month, "invoice", text=", ".join(d["invoice"] for d in docs if d.get("invoice"))),
    ]
    for k in PDF_SUM:
        vals = [d[k] for d in docs if d.get(k) is not None]
        if vals:
            out.append(Reading(meter, month, k, round(sum(vals), 2)))
    out += [Reading(meter, month, k, latest[k]) for k in PDF_LATEST if latest.get(k) is not None]
    if latest.get("meter_no"):
        out.append(Reading(meter, month, "meter_no", text=latest["meter_no"]))
    if latest.get("reading_type"):
        out.append(Reading(meter, month, "reading_type", text=latest["reading_type"]))
        out.append(Reading(meter, month, "estimated", 1.0 if latest.get("estimated") else 0.0))
    return out
