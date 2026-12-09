"""Read-only reconciliation source adapters — shared contract.

Adapters never mutate operational data. They read approved operational evidence
and return immutable, normalized :class:`SourceRow` values. The reconciliation
service applies the location policy (role/measure/authority) on top.

Adding a new asset family
-------------------------
Implement a small adapter with ``family``, ``label``, ``supports_stock`` and
``collect(...)`` and register it in ``reconciliation_sources/registry.py``. The
generic ``GENERIC_PAYLOAD`` adapter already covers any approved operation
template whose payload stores a recognizable quantity/stock path, so a family
must only be added when its evidence cannot be read from a payload (for example
a dedicated ledger table).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

from app.services.operation_datetime import coerce_payload_dict

MEASURE_CODES = ("NSV_BBL", "GSV_BBL", "LT", "MT", "WATER_OBSERVED_BBL")
MOVEMENT_MEASURE_CODES = ("NSV_BBL", "GSV_BBL", "LT", "MT")
STOCK_MEASURE_CODES = ("NSV_BBL", "GSV_BBL", "LT", "MT", "WATER_OBSERVED_BBL")

ACCOUNTING_ROLES = (
    "PRODUCTION",
    "OTHER_RECEIPT",
    "DISPATCH",
    "INTERNAL_TRANSFER",
    "DRAIN_WATER",
    "STOCK_SNAPSHOT",
    "EXCLUDED",
)

# Role -> reconciliation metric shown on the workbench.
ROLE_METRICS = {
    "PRODUCTION": "PRODUCTION",
    "OTHER_RECEIPT": "OTHER_RECEIPT",
    "DISPATCH": "DISPATCH",
    "INTERNAL_TRANSFER": "INTERNAL_TRANSFER",
    "DRAIN_WATER": "WATER_DRAINED",
    "STOCK_SNAPSHOT": "STOCK",
}

# Roles whose evidence is a stock snapshot instead of a movement.
STOCK_ROLES = {"STOCK_SNAPSHOT"}

# Families that can produce stock boundary evidence.
STOCK_FAMILIES = {"TANK_LEDGER", "VESSEL_STOCK", "GENERIC_PAYLOAD"}

BBL_TO_M3 = 0.158987294928  # exact US oil barrel (42 US gal) in m3


class SourceError(ValueError):
    """Raised for an unusable adapter request (never for missing evidence)."""


def to_float(value) -> float | None:
    """Finite float or ``None`` — never a silent zero for missing evidence."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if text == "":
            return None
        try:
            value = float(text)
        except (TypeError, ValueError):
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def first_float(*values) -> float | None:
    for value in values:
        number = to_float(value)
        if number is not None:
            return number
    return None


def compact_dict(value: Any, *, depth: int = 0) -> Any:
    """Small JSON-safe snapshot (numbers/short strings) for evidence display."""
    if depth > 3:
        return None
    if isinstance(value, dict):
        items = {}
        for key, item in list(value.items())[:40]:
            cleaned = compact_dict(item, depth=depth + 1)
            if cleaned is not None:
                items[str(key)] = cleaned
        return items
    if isinstance(value, (list, tuple)):
        return [compact_dict(item, depth=depth + 1) for item in list(value)[:20]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, str) and len(value) > 200:
            return value[:200]
        return value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)[:200]


def row_fingerprint(*parts) -> str:
    blob = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass
class SourceRow:
    """Normalized operational evidence (read-only)."""

    source_family: str
    source_key: str
    location_code: str
    transaction_id: int | None = None
    ledger_id: int | None = None
    asset_code: str | None = None
    asset_type_code: str | None = None
    stream_name: str | None = None
    product_name: str | None = None

    operation_datetime: datetime | None = None
    accounting_date: date | None = None
    ticket_created_at: datetime | None = None
    ticket_number: str | None = None

    source_status: str = "Approved"
    category: str | None = None
    sign: str | None = None
    operation_code: str | None = None
    operation_label: str | None = None
    entry_layout_type: str | None = None
    operation_type_code: str | None = None

    # Movement measures (only the ones the source actually provides).
    measures: dict[str, float | None] = field(default_factory=dict)
    # Stock snapshot measures (closing/opening values; ``None`` = unavailable).
    stock_measures: dict[str, float | None] = field(default_factory=dict)
    stock_water: float | None = None
    free_water_bbl: float | None = None

    data_quality: list[str] = field(default_factory=list)
    details: dict = field(default_factory=dict)
    fingerprint: str = ""

    def sort_key(self):
        return (
            self.accounting_date or date.min,
            self.operation_datetime or datetime.min,
            self.source_family,
            self.ledger_id or 0,
            self.transaction_id or 0,
            self.source_key,
        )

    def finalize(self) -> "SourceRow":
        if not self.fingerprint:
            self.fingerprint = row_fingerprint(
                self.source_family,
                self.source_key,
                self.transaction_id,
                self.ledger_id,
                self.source_status,
                self.accounting_date,
                self.operation_datetime,
                self.asset_code,
                self.stream_name,
                self.product_name,
                self.measures,
                self.stock_measures,
                self.stock_water,
                self.free_water_bbl,
                self.details.get("source_updated_at"),
            )
        return self


def measure_from_mapping(row: SourceRow, measure_code: str, *, stock: bool = False):
    """Value of ``measure_code`` for a row, or ``None`` when not provided."""
    measure_code = str(measure_code or "").strip().upper()
    if stock:
        if measure_code == "WATER_OBSERVED_BBL":
            return to_float(row.stock_water)
        return to_float(row.stock_measures.get(measure_code))
    if measure_code == "WATER_OBSERVED_BBL":
        return to_float(row.free_water_bbl)
    return to_float(row.measures.get(measure_code))


def extract_payload_measures(payload: dict) -> tuple[dict, dict, float | None]:
    """Extract movement/stock measures from any operation payload.

    The path list is intentionally layout-agnostic so this covers tank gauging,
    meter reading, stock movement, vessel cycle, multi-tank, FSO and shuttle
    payloads without binding reconciliation to two layouts. Missing values stay
    ``None``.
    """
    payload = coerce_payload_dict(payload)
    inputs = payload.get("inputs") if isinstance(payload.get("inputs"), dict) else {}
    calculated = payload.get("calculated") if isinstance(payload.get("calculated"), dict) else {}
    net = payload.get("net") if isinstance(payload.get("net"), dict) else {}
    stock = payload.get("stock") if isinstance(payload.get("stock"), dict) else {}
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}

    def pick(*sources_and_keys):
        for source, keys in sources_and_keys:
            if not isinstance(source, dict):
                continue
            for key in keys:
                if key in source:
                    number = to_float(source.get(key))
                    if number is not None:
                        return number
        return None

    movement = {
        "NSV_BBL": pick(
            (calculated, ("nsv_bbl", "net_standard_bbl", "stream_nsv_bbl")),
            (net, ("nsv_bbl", "net_nsv_bbl")),
            (inputs, ("nsv_bbl", "net_standard_bbl")),
        ),
        "GSV_BBL": pick(
            (calculated, ("gsv_bbl", "gross_standard_bbl", "stream_gsv_bbl")),
            (net, ("gsv_bbl", "net_gsv_bbl")),
            (inputs, ("gsv_bbl", "gross_standard_bbl")),
        ),
        "LT": pick(
            (calculated, ("lt", "long_tons", "metric_lt")),
            (net, ("lt", "net_lt")),
            (inputs, ("lt", "long_tons")),
        ),
        "MT": pick(
            (calculated, ("mt", "metric_tons", "tonnes")),
            (net, ("mt", "net_mt")),
            (inputs, ("mt", "metric_tons", "tonnes")),
        ),
    }

    stock_measures = {
        "NSV_BBL": pick(
            (inputs, ("closing_stock_nsv_bbl", "closing_nsv_bbl", "closing_stock_bbl")),
            (calculated, ("closing_stock_nsv_bbl", "closing_nsv_bbl", "closing_stock_bbl")),
            (stock, ("closing_nsv_bbl", "closing_stock_bbl", "nsv_bbl")),
            (net, ("net_stock_bbl",)),
        ),
        "GSV_BBL": pick(
            (inputs, ("closing_stock_gsv_bbl", "closing_gsv_bbl")),
            (calculated, ("closing_stock_gsv_bbl", "closing_gsv_bbl")),
            (stock, ("closing_gsv_bbl", "gsv_bbl")),
        ),
        "LT": pick(
            (inputs, ("closing_stock_lt", "closing_lt")),
            (calculated, ("closing_stock_lt", "closing_lt")),
            (stock, ("closing_lt", "lt")),
        ),
        "MT": pick(
            (inputs, ("closing_stock_mt", "closing_mt")),
            (calculated, ("closing_stock_mt", "closing_mt")),
            (stock, ("closing_mt", "mt")),
        ),
    }

    water = first_float(
        calculated.get("freeWaterBbl"),
        calculated.get("waterVolumeBbl"),
        calculated.get("water_volume_bbl"),
        inputs.get("closing_water_bbl"),
        inputs.get("free_water_bbl"),
        stock.get("water_bbl"),
    )
    return movement, stock_measures, water


def summarize_payload_meta(payload: dict) -> dict:
    payload = coerce_payload_dict(payload)
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    inputs = payload.get("inputs") if isinstance(payload.get("inputs"), dict) else {}
    asset = payload.get("asset") if isinstance(payload.get("asset"), dict) else {}
    return {
        "meta": compact_dict(meta),
        "stream_name": inputs.get("stream_name") or inputs.get("streamName"),
        "asset_code": meta.get("tank_asset_code")
        or meta.get("asset_code")
        or asset.get("asset_code"),
        "operation_label": meta.get("operation_label"),
        "operation_sign": meta.get("operation_sign"),
        "payload_keys": sorted(list(payload.keys()))[:20],
    }


def quality_gaps(rows: Iterable[SourceRow]) -> list[str]:
    gaps: list[str] = []
    for row in rows:
        for gap in row.data_quality:
            if gap not in gaps:
                gaps.append(gap)
    return gaps
