"""Sofiyska voda invoice PDF parser.

Layouts seen 2023–2026: one line per service and tariff ("Доставяне на питейна
вода 1.051 14.00 14.71 евро"); a correction after a real reading repeats a
service once per historical price. The net line is "Данъчна основа:" or
"Сума по сделката:". Money switched from BGN to EUR with the 12.2025 invoice
(the portal's invoice list labels old BGN amounts as € — trust the PDF).
Money comes back in EUR, prices in EUR/m³ excl. VAT.
"""
import re
from datetime import date

import pdfplumber

BGN_EUR = 1.95583
VERSION = 1  # bump to re-parse cached PDFs after parser changes

NUM = r"(-?\d+(?:\.\d+)?)"
DATE = r"(\d\d/\d\d/\d{4})"

# Service name fragment → metric prefix
SERVICES = {
    "питейна вода": "supply",
    "отвеждане": "sewer",
    "пречистване": "treatment",
}

SERVICE_LINE = re.compile(
    r"^([А-Яа-я][^\d\n]*?)\s+(\d+\.\d+)\s+" + NUM + r"\s+" + NUM + r"\s+(лв|евро)\.?\s*$", re.M)
# "1111111111 886.00 27/10/2026 изчислен отчет 900.00 25/11/2026 изчислен отчет 14.00 m3"
METER_LINE = re.compile(
    r"^(\d{6,})\s+" + NUM + r"\s+" + DATE + r"\s+(.+?)\s+" + NUM + r"\s+" + DATE + r"\s+(.+?)\s+" + NUM + r"\s*m3",
    re.M)


def _date(s):
    d, m, y = s.split("/")
    return date(int(y), int(m), int(d))


def parse(path):
    with pdfplumber.open(path) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    return parse_text(text)


def parse_text(text):
    if "Софийска вода" not in text and "питейна вода" not in text:
        return None
    total = re.search(r"Сума по фактура:\s*" + NUM + r"\s*(лв|евро)", text)
    if not total:
        return None
    eur = total.group(2) == "евро"
    k = 1.0 if eur else 1 / BGN_EUR
    d = {"currency": "EUR" if eur else "BGN", "total_eur": round(float(total.group(1)) * k, 2)}

    if m := re.search(r"ФАКТУРА[^\n№]*№\s*(\d+)", text):
        d["invoice"] = m.group(1)
    if m := re.search(r"Дата на издаване\s+" + DATE, text):
        d["issued"] = _date(m.group(1)).isoformat()
    if m := re.search(r"Период на фактуриране от\s+" + DATE + r"\s+до\s+" + DATE, text):
        d["period_from"], d["period_to"] = (_date(x).isoformat() for x in m.groups())

    net = re.search(r"(?:Данъчна основа|Сума по сделката):\s*" + NUM, text)
    vat = re.search(r"ДДС\s+\d+%\s+от\s+[-\d.]+\s*(?:лв|евро)\.?:\s*" + NUM, text)
    if net:
        d["net_eur"] = round(float(net.group(1)) * k, 2)
    if vat:
        d["vat_eur"] = round(float(vat.group(1)) * k, 2)

    # Service lines. A correction invoice lists the same service once per
    # historical tariff; the last line of each service is the current price.
    for name, price, qty, amount, _cur in SERVICE_LINE.findall(text):
        key = next((v for f, v in SERVICES.items() if f in name.lower()), None)
        if not key:
            continue
        d[f"{key}_price"] = round(float(price) * k, 4)
        d[f"{key}_eur"] = round(d.get(f"{key}_eur", 0) + float(amount) * k, 2)
    prices = [d[f"{key}_price"] for key in SERVICES.values() if f"{key}_price" in d]
    if prices:
        d["price"] = round(sum(prices), 4)  # €/m³ excl. VAT, all services

    rows = METER_LINE.findall(text)
    if rows:
        # Latest end date; on ties the row printed last
        last = max(enumerate(rows), key=lambda ir: (_date(ir[1][5]), ir[0]))[1]
        d["meter_no"] = last[0]
        d["meter_reading"] = float(last[4])
        d["reading_type"] = last[6].strip()
        d["estimated"] = "изчислен" in last[6]
    if m := re.findall(r"ОБЩО ЗА АДРЕС НА КОНСУМАЦИЯ\s+" + NUM + r"\s*m3", text):
        d["m3"] = round(sum(float(x) for x in m), 3)
    elif rows:
        d["m3"] = round(sum(float(r[7]) for r in rows), 3)
    return d


def billing_month(d):
    """The month most of the billing period falls in (periods run ~28th → ~27th,
    and an end date of the 1st must not shift the bill a month later)."""
    if not d.get("period_from") or not d.get("period_to"):
        return d.get("issued", "")[:7] or None
    a, b = date.fromisoformat(d["period_from"]), date.fromisoformat(d["period_to"])
    return date.fromordinal((a.toordinal() + b.toordinal()) // 2).strftime("%Y-%m")
