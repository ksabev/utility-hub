"""Provider plugin interface.

A provider logs into a utility portal (or talks to a device) and returns
Readings. Periods are "YYYY-MM" for billing data; finer-grained sources
(inverters) can use ISO dates/timestamps later.
"""
import logging
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Field:
    name: str
    label: str
    type: str = "text"          # text | password | email
    required: bool = True
    help: str = ""

    @property
    def secret(self):
        return self.type == "password"


@dataclass
class Reading:
    meter: str
    period: str
    metric: str
    value: float | None = None
    text: str | None = None


@dataclass
class DiscoveredMeter:
    meter_id: str
    alias: str | None = None
    meta: dict | None = None


@dataclass
class Document:
    """An invoice file kept in the source's cache dir (served from the archive page)."""
    meter: str
    period: str
    number: str
    filename: str               # relative to Context.cache_dir
    issued: str | None = None   # YYYY-MM-DD
    amount_eur: float | None = None


@dataclass
class ReadingWindow:
    """A period in which the customer may submit a self-reading (самоотчет)."""
    meter: str
    start: str                  # YYYY-MM-DD, inclusive
    end: str                    # YYYY-MM-DD, inclusive
    submitted: bool = False     # a self-reading inside the window is already on record
    url: str = ""               # where to submit it


@dataclass
class Context:
    source_id: int
    settings: dict
    meters: list                     # rows from db.list_meters(source_id)
    cache_dir: Path
    log: logging.Logger


@dataclass
class FetchResult:
    readings: list = field(default_factory=list)
    meters: list = field(default_factory=list)       # DiscoveredMeter
    documents: list = field(default_factory=list)    # Document
    windows: list = field(default_factory=list)      # ReadingWindow
    errors: list = field(default_factory=list)       # partial failures, run continues
    stats: dict = field(default_factory=dict)


# Metrics per kind, in display order. Exports and the dashboard build off these.
METRICS = {
    "electricity": [
        ("day_kwh", "Дневна kWh"), ("night_kwh", "Нощна kWh"), ("total_kwh", "Общо kWh"),
        ("amount_eur", "Сума EUR"), ("invoice", "Фактура"),
        # From invoice PDFs; prices EUR/kWh excl. VAT
        ("day_price", "Дневна цена"), ("night_price", "Нощна цена"),
        ("access_dist_price", "Достъп разпр. мрежа"), ("access_trans_price", "Достъп пренос. мрежа"),
        ("transfer_dist_price", "Пренос разпр. мрежа"), ("transfer_trans_price", "Пренос пренос. мрежа"),
        ("energy_eur", "Енергия EUR"), ("network_eur", "Мрежа EUR"), ("net_eur", "Без ДДС EUR"),
        ("vat_eur", "ДДС EUR"), ("compensation_price", "Компенсация EUR/kWh"),
        ("day_reading", "Показание дневна"), ("night_reading", "Показание нощна"),
        ("days", "Дни"), ("power_kw", "Мощност kW"), ("meter_no", "Електромер №"),
    ],
    "gas": [
        ("m3", "m³"), ("kwh", "kWh"), ("amount_eur", "Сума EUR"), ("invoice", "Фактура"),
        # From invoice PDFs; prices EUR/MWh excl. VAT
        ("gas_price", "Цена газ"), ("dist_price", "Цена разпределение"), ("supply_price", "Цена снабдяване"),
        ("gas_eur", "Газ EUR"), ("dist_eur", "Разпределение EUR"), ("supply_eur", "Снабдяване EUR"),
        ("grid_eur", "Пренос и достъп EUR"), ("net_eur", "Без ДДС EUR"), ("vat_eur", "ДДС EUR"),
        ("calorific", "kWh/m³"), ("meter_reading", "Показание"), ("meter_no", "Разходомер №"),
    ],
    "water": [
        ("m3", "m³"), ("amount_eur", "Сума EUR"), ("invoice", "Фактура"),
        # From invoice PDFs; prices EUR/m³ excl. VAT
        ("price", "Цена EUR/m³"), ("supply_price", "Доставяне"), ("sewer_price", "Отвеждане"),
        ("treatment_price", "Пречистване"), ("supply_eur", "Доставяне EUR"), ("sewer_eur", "Отвеждане EUR"),
        ("treatment_eur", "Пречистване EUR"), ("net_eur", "Без ДДС EUR"), ("vat_eur", "ДДС EUR"),
        ("meter_reading", "Показание"), ("reading_type", "Вид отчет"), ("estimated", "Изчислен отчет"),
        ("meter_no", "Водомер №"),
    ],
}

KINDS = {"electricity": "Електроенергия", "gas": "Природен газ", "water": "Вода"}


class Provider:
    id = ""
    name = ""
    kind = ""                   # electricity | gas | water
    description = ""
    fields: list = []
    # Meters need extra per-meter config (e.g. Electrohold metering point)
    meter_meta_fields: list = []

    def fetch(self, ctx: Context) -> FetchResult:
        raise NotImplementedError

    def check_windows(self, ctx: Context) -> list:
        """Cheap refresh of self-reading windows (ReadingWindow list) without
        downloading invoices. Only for providers that have windows."""
        return []

    @property
    def secret_fields(self):
        return {f.name for f in self.fields if f.secret}
