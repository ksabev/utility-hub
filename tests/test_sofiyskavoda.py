"""Sofiyska voda: PDF text parser and portal HTML parsers.

Fixtures are trimmed, anonymised copies of real invoices/pages (layout kept,
names, addresses and account numbers replaced)."""
from app.providers import sofiyskavoda_pdf as pdf
from app.providers.sofiyskavoda import parse_accounts, parse_invoice_list, parse_self_readings

INVOICE_EUR = """1/2
ИВАН ИВАНОВ
КЛИЕНТСКИ НОМЕР:1000000001
ФАКТУРА ОРИГИНАЛ № 0150000001
Дата на издаване 02/12/2026
Краен срок за плащане 01/01/2027
Период на фактуриране от 28/10/2026 до 25/11/2026
Услуга Цена Количество (m3) Сума нето
Доставяне на питейна вода 1.051 14.00 14.71 евро
Отвеждане на отпадъчни води 0.150 14.00 2.10 евро
Пречистване на отпадъчни води 0.300 14.00 4.20 евро
Данъчна основа: 21.01 евро
ДДС 20% от 21.01 евро: 4.20 евро
Сума по фактура: 25.21 евро
“Софийска вода“ АД
2/2
Водомер № Стари данни Нови данни Консумация
1111111111 886.00 27/10/2026 изчислен отчет 900.00 25/11/2026 изчислен отчет 14.00 m3
ОБЩО ЗА АДРЕС НА КОНСУМАЦИЯ 14.00 m3
"""

# Correction after a real reading: one line per historical tariff, BGN-era
# lines already converted, several meter rows; net line spelled differently.
INVOICE_CORRECTION = """ФАКТУРА ОРИГИНАЛ № 0150000002
Дата на издаване 05/05/2026
Период на фактуриране от 01/04/2026 до 28/04/2026
Услуга Цена Консумация на вода в m3 Сума нето
Доставяне на питейна вода 0.785 41.00 32.15 евро
Доставяне на питейна вода 0.935 21.00 19.67 евро
Доставяне на питейна вода 1.051 18.00 18.93 евро
Сума по сделката: 70.75 евро
ДДС 20% от 70.75 евро: 14.15 евро
Сума по фактура: 84.90 евро
Софийска вода
Водомер № Стари данни Нови данни Консумация
1111111111 223.00 26/12/2022 Интернет отчитане 528.00 30/09/2024 изчислен отчет 305.00 m3
1111111111 744.00 01/01/2026 изчислен отчет 800.00 28/04/2026 Интернет отчитане 56.00 m3
изчислена консумация за периода 26/12/2022 26/01/2023 -13.00 m3
ОБЩО ЗА АДРЕС НА КОНСУМАЦИЯ 80.00 m3
"""

INVOICE_BGN = """ФАКТУРА ОРИГИНАЛ № 0120000003
Дата на издаване 03/01/2024
Период на фактуриране от 28/11/2023 до 27/12/2023
Услуга Цена Количество (m3) Сума нето
Доставяне на питейна вода 1.536 12.00 18.43 лв
Сума по сделката: 18.43 лв
ДДС 20% от 18.43 лв: 3.69 лв
Сума по фактура: 22.12 лв
Софийска вода
Водомер № Стари данни Нови данни Консумация
1111111111 362.00 27/11/2023 изчислен отчет 374.00 27/12/2023 изчислен отчет 12.00 m3
ОБЩО ЗА АДРЕС НА КОНСУМАЦИЯ 12.00 m3
"""


def test_eur_invoice_all_services():
    d = pdf.parse_text(INVOICE_EUR)
    assert d["currency"] == "EUR"
    assert d["invoice"] == "0150000001"
    assert d["issued"] == "2026-12-02"
    assert (d["period_from"], d["period_to"]) == ("2026-10-28", "2026-11-25")
    assert (d["net_eur"], d["vat_eur"], d["total_eur"]) == (21.01, 4.20, 25.21)
    assert (d["supply_price"], d["sewer_price"], d["treatment_price"]) == (1.051, 0.15, 0.3)
    assert d["price"] == 1.501
    assert d["m3"] == 14.0
    assert d["meter_no"] == "1111111111"
    assert d["meter_reading"] == 900.0
    assert d["estimated"] is True
    assert pdf.billing_month(d) == "2026-11"


def test_correction_invoice_uses_latest_tariff_and_reading():
    d = pdf.parse_text(INVOICE_CORRECTION)
    assert d["price"] == 1.051                  # the last line is the current tariff
    assert d["supply_eur"] == round(32.15 + 19.67 + 18.93, 2)
    assert d["net_eur"] == 70.75                # "Сума по сделката"
    assert d["m3"] == 80.0                      # the address total, incl. the negative correction
    assert d["meter_reading"] == 800.0
    assert d["reading_type"] == "Интернет отчитане"
    assert d["estimated"] is False


def test_bgn_invoice_converted_to_eur():
    d = pdf.parse_text(INVOICE_BGN)
    assert d["currency"] == "BGN"
    assert d["total_eur"] == round(22.12 / pdf.BGN_EUR, 2)
    assert d["price"] == round(1.536 / pdf.BGN_EUR, 4)
    assert pdf.billing_month(d) == "2023-12"


def test_billing_month_period_ending_on_the_first():
    # 27.08 → 01.10 is a September bill, not October
    assert pdf.billing_month({"period_from": "2026-08-27", "period_to": "2026-10-01"}) == "2026-09"


def test_not_a_water_invoice():
    assert pdf.parse_text("Овергаз Мрежи АД ... природен газ") is None


ACCOUNTS_HTML = """
<table><tbody>
<tr>
  <td data-title="Име и адрес:"><div>
    <p class="mb-2 font-18 line-height-1-25">вода Къща</p>
    <p class="font-14 line-height-1-25">гр.София, ул. Примерна 1</p>
  </div></td>
  <td data-title="Период за подаване на самоотчет:"><div style="min-height: 50px;">
    <div class="invoices-table__title">Период за подаване на самоотчет</div>
    <p class="mb-1">
        22.12.2026
        - 31.12.2026
    </p>
  </div></td>
  <td><div><div class="invoices-table__title">Клиентски номер</div><p>1000000001</p></div></td>
  <td><div><div class="invoices-table__title">Договорна сметка</div>
      <p>2000000001</p></div></td>
  <td><a href="https://www.sofiyskavoda.bg/cp/customer-accounts/123/readings" class="button">Виж Отчети</a></td>
</tr>
<tr>
  <td><p class="mb-2 font-18">вода Вила</p></td>
  <td><div class="invoices-table__title">Договорна сметка</div><p>2000000002</p></td>
  <td><a href="https://www.sofiyskavoda.bg/cp/customer-accounts/456/readings">Виж Отчети</a></td>
</tr>
</tbody></table>
"""


def test_parse_accounts():
    a, b = parse_accounts(ACCOUNTS_HTML)
    assert a == {"id": "123", "contract": "2000000001", "name": "вода Къща",
                 "address": "гр.София, ул. Примерна 1", "window": ("2026-12-22", "2026-12-31")}
    assert b["id"] == "456" and b["window"] is None


INVOICES_HTML = """
<tr>
  <td><span class="check-radio__element">0150000001</span></td>
  <td><div class="invoices-table__title">Дата на издаване</div>
      <time datetime="2026-12-02">02.12.2026</time></td>
  <td><a href="https://www.sofiyskavoda.bg/cp/customer-accounts/123/invoices/12345678/pdf">Преглед</a></td>
</tr>
"""


def test_parse_invoice_list():
    assert parse_invoice_list(INVOICES_HTML) == [
        {"id": "12345678", "number": "0150000001", "issued": "2026-12-02"}]


def test_parse_self_readings():
    page = """<div class="invoices-table__title">Дата на отчет</div>
              <time datetime="24.12.2026">24.12.2026</time>"""
    assert parse_self_readings(page) == ["2026-12-24"]
    assert parse_self_readings("Няма налични данни") == []
