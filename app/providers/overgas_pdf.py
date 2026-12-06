"""Overgas invoice PDF parser.

Layouts seen 2021–2026: price items sometimes wrap over two lines, the monthly
supply fee was a flat "брой" item until 2025 and is per-MWh since, 2022 has
split VAT rates (20% / 9%), and money switched from BGN to EUR in 2026. Money
comes back in EUR, prices in EUR/MWh excl. VAT.
"""
import re

import pdfplumber

BGN_EUR = 1.95583
VERSION = 1  # bump to re-parse cached PDFs after parser changes

NUM = r"(\d[\d,]*\.\d+|\d+)"

# Price items: label → metric prefix
ITEMS = {
    r"Разпределение на природен газ": "dist",
    r"Снабдяване с [Пп]рироден газ": "supply",
    r"Доставка на природен газ": "gas",
}


def _f(s):
    return float(s.replace(",", ""))


def parse(path):
    with pdfplumber.open(path) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    return parse_text(text)


def parse_text(text):
    if "природен газ" not in text:
        return None
    # The total line carries the invoice currency; 08.2025–12.2025 invoices are BGN
    # with a dual-display EUR line below, so "€" elsewhere doesn't count.
    total_line = re.search(r"Общо сума с ДДС:[^\n]*", text)
    eur = bool(total_line and "€" in total_line.group(0))
    k = 1.0 if eur else 1 / BGN_EUR
    d = {"currency": "EUR" if eur else "BGN"}

    if m := re.search(r"ФАКТУРА\s*[\s\S]{0,80}?№\s*(\d+)", text):
        d["invoice"] = m.group(1)

    for label, key in ITEMS.items():
        m = re.search(r"(?:" + label + r")[\s\S]{0,120}?(MWh|брой)\s+" + NUM + r"\s+" + NUM + r"\s+" + NUM, text)
        if not m:
            continue
        unit, qty, price, amount = m.group(1), _f(m.group(2)), _f(m.group(3)), _f(m.group(4))
        d[f"{key}_eur"] = round(amount * k, 2)
        if unit == "MWh":
            d[f"{key}_price"] = round(price * k, 4)
            d.setdefault("mwh", qty)

    grid = 0.0
    for label in ("Пренос през газопреносната мрежа", "Достъп до газопреносната мрежа"):
        if m := re.search(label + r"\s+" + NUM + r"\s*$", text, re.MULTILINE):
            grid += _f(m.group(1))
    d["grid_eur"] = round(grid * k, 2)

    net = [_f(x) for x in re.findall(r"Данъчна основа на доставката[^:\n]*:\s*" + NUM, text)]
    vat = [_f(x) for x in re.findall(r"ДДС на данъчната основа:\s*" + NUM, text)]
    if net:
        d["net_eur"] = round(sum(net) * k, 2)
    if vat:
        d["vat_eur"] = round(sum(vat) * k, 2)
    if m := re.search(r"Общо сума с ДДС:[^\n]*?" + NUM + r"\s*(?:€|лв\.)?\s*$", text, re.MULTILINE):
        d["total_eur"] = round(_f(m.group(1)) * k, 2)

    # Meter rows: "100000000001 1021 1023 1.00000 0.002 x 1000m3 10.76 kWh/m3 0.021520 MWh"
    # (several rows when the meter was replaced mid-month)
    rows = re.findall(r"(\d{9,15})\s+(\d+)\s+(\d+)\s+[\d.]+\s+([\d.]+)\s*x\s*1000\s*m[³3]\s+([\d.]+)\s*kWh/m[³3]\s+([\d.]+)\s*MWh",
                      text)
    if rows:
        d["meter_no"] = rows[-1][0]
        d["meter_reading"] = int(rows[-1][2])
        d["m3"] = round(sum(float(r[3]) for r in rows) * 1000, 3)
        d["mwh"] = round(sum(float(r[5]) for r in rows), 6)
        d["calorific"] = float(rows[-1][4])  # kWh per m³
    return d
