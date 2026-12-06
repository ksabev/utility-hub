"""Electrohold invoice PDF parser.

Two layouts exist (pre-mid-2025 and current) plus the BGN → EUR switch on
2026-01-01. Both are line-oriented, so line regexes cover them. Money comes
back in EUR, prices excl. VAT.

A tariff change inside the billing period splits the invoice into several
consumption blocks and several lines per price item, so kWh and amounts are
summed and prices come back as the kWh-weighted average.
"""
import re

import pdfplumber

BGN_EUR = 1.95583
VERSION = 2  # bump to re-parse cached PDFs after parser changes

NUM = r"\d[\d ]*(?:,\d+)?"
DATE = r"(\d{2})\.(\d{2})\.(\d{4})"

# Line label → (price metric, amount metric)
FEES = {
    "Достъп до разпределителната мрежа": "access_dist",
    "Достъп до електропреносната мрежа": "access_trans",
    "Пренос през разпределителната мрежа": "transfer_dist",
    "Пренос през електропреносната мрежа": "transfer_trans",
}


def _num(s):
    return float(s.replace(" ", "").replace(",", "."))


def _amounts(line):
    """Decimal numbers on a line (thousands separated by spaces in integers only)."""
    return [_num(x) for x in re.findall(r"\d+(?:,\d+)", line)]


def parse(path):
    with pdfplumber.open(path) as pdf:
        text = pdf.pages[0].extract_text() or ""
    return parse_text(text)


def parse_text(text):
    if "Електромер" not in text:
        return None
    eur = "евро/кВтч" in text or "Сума (евро)" in text
    k = 1.0 if eur else 1 / BGN_EUR
    d = {"currency": "EUR" if eur else "BGN"}

    if m := re.search(r"№\s*(\d+)\s*/\s*" + DATE, text):
        d["invoice"] = m.group(1)
        d["issued"] = f"{m.group(4)}-{m.group(3)}-{m.group(2)}"
    if m := re.search(r"Клиентски\s+номер\s*:?\s*(\d+)", text, re.IGNORECASE):
        d["itn"] = m.group(1)
    blocks = re.findall(r"Консумирана електрическа енергия от\s+" + DATE + r"\s+до\s+" + DATE, text)
    if blocks:
        d["from"] = min(f"{b[2]}-{b[1]}-{b[0]}" for b in blocks)
        d["to"] = max(f"{b[5]}-{b[4]}-{b[3]}" for b in blocks)
        d["period"] = d["to"][:7]
    if m := re.search(r"Електромер\s*№\s*(\d+)", text):
        d["meter_no"] = m.group(1)
    if m := re.search(r"Точка на измерване:?\s*(\w+)", text):
        d["point"] = m.group(1)
    if m := re.search(r"Предоставена мощност:?\s*(\d+)\s*кВт", text):
        d["power_kw"] = float(m.group(1))
    if m := re.search(r"Компенсация за [\d.]+.*?:\s*(\d+,\d+)", text):
        d["compensation_price"] = round(_num(m.group(1)) * k, 5)

    lines = {}  # price item → [eur, kwh] accumulated over split lines
    for line in text.split("\n"):
        # Register lines: "Дневна 32 682 33 436 754 0 754" — old/new order differs
        # between layouts, readings only grow, so take min/max.
        if m := re.match(r"(Дневна|Нощна)\s+(\d[\d ]*\d|\d)$", line.strip()):
            nums = _register(m.group(2))
            if nums:
                tariff = "day" if m.group(1) == "Дневна" else "night"
                d[f"{tariff}_reading"] = max(nums[1], d.get(f"{tariff}_reading", 0))
                d[f"{tariff}_kwh"] = d.get(f"{tariff}_kwh", 0) + nums[2]
            continue
        key = None
        if line.startswith("Активна енергия Дневна"):
            key = "day"
        elif line.startswith("Активна енергия Нощна"):
            key = "night"
        else:
            key = next((v for label, v in FEES.items() if line.startswith(label)), None)
        if key:
            a = _amounts(line)
            if len(a) >= 2 and a[-2]:
                acc = lines.setdefault(key, [0.0, 0.0])
                acc[0] += a[-1]
                acc[1] += a[-1] / a[-2]
            continue
        a = _amounts(line)
        if not a:
            continue
        if "стойност за снабдяване" in line.lower():
            d["energy_eur"] = round(a[-1] * k, 2)
        elif "стойност за разпределение" in line.lower():
            d["network_eur"] = round(a[-1] * k, 2)
        elif line.startswith("Данъчна основа"):
            d["net_eur"] = round(a[-1] * k, 2)
        elif line.startswith("ДДС"):
            d["vat_eur"] = round(a[-1] * k, 2)
        elif line.startswith("Обща стойност на сделката"):
            d["total_eur"] = round(a[-1] * k, 2)

    for key, (amount, kwh) in lines.items():
        d[f"{key}_eur"] = round(amount * k, 2)
        d[f"{key}_price"] = round(amount / kwh * k, 5) if kwh else None

    if "from" in d and "to" in d:
        from datetime import date
        d["days"] = (date.fromisoformat(d["to"]) - date.fromisoformat(d["from"])).days + 1
    return d


def _register(s):
    """'32 682 33 436 754 0 754' → [old, new, kwh]. Thousands are space-separated,
    so split greedily using the identity new - old + corr = kwh."""
    tokens = s.split()
    # Try every split of the tokens into 5 numbers (old, new, diff, corr, kwh)
    n = len(tokens)
    for i in range(1, n):
        for j in range(i + 1, n):
            for l in range(j + 1, n):
                for o in range(l + 1, n):
                    parts = [tokens[:i], tokens[i:j], tokens[j:l], tokens[l:o], tokens[o:]]
                    if any(len(p) > 1 and not all(len(t) == 3 for t in p[1:]) for p in parts):
                        continue
                    a, b, diff, corr, kwh = (int("".join(p)) for p in parts)
                    lo, hi = min(a, b), max(a, b)
                    if hi - lo == diff and diff + corr == kwh:
                        return [lo, hi, kwh]
    return None
