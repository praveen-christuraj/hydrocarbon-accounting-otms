"""Observed free-water draining (owner decision 2026-12-09).

Rules implemented here
----------------------
* ``water_drained_observed_bbl = free_water_before - free_water_after`` for the
  tank's immediately preceding eligible gauging and the draining gauging. The
  predecessor may be on an earlier accounting day; the drain is attributed to the
  *after* ticket's accounting date.
* Water is reported as **observed volume only**. It is not NSV/GSV of
  hydrocarbon and has no API/VCF/BS&W calculation applied.
* Water density is 1000 kg/m3 and, for water only, GOV = GSV = NSV (owner
  decision); m3 and MT are therefore pure volume conversions.
* Water is excluded from hydrocarbon book closing unless the location policy
  turns ``water_include_in_book_closing`` on.
* Missing evidence is ``None`` (unavailable) — never zero, never an absolute
  value, never a silently clamped zero.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from app.services.reconciliation_sources.base import (
    BBL_TO_M3,
    SourceRow,
    row_fingerprint,
    to_float,
)
from app.services.reconciliation_sources.registry import collect_evidence

WATER_DEFAULT_DENSITY_KG_M3 = 1000.0

STATUS_OBSERVED = "OBSERVED"
STATUS_NO_PREDECESSOR = "UNAVAILABLE_NO_PREDECESSOR"
STATUS_NO_AFTER = "UNAVAILABLE_NO_AFTER"
STATUS_INCREASE = "EXCEPTION_INCREASE"
STATUS_AMBIGUOUS = "EXCEPTION_AMBIGUOUS_ORDER"
STATUS_EXPLICIT = "OBSERVED_EXPLICIT"


def water_volume_conversions(water_bbl: float | None, density_kg_m3: float | None = None) -> dict:
    """bbl/m3/MT for observed water using the fixed water density (1000 kg/m3).

    Owner decision 2026-12-09: water density is always 1000 kg/m3. The
    ``density_kg_m3`` argument is accepted for signature compatibility but is
    deliberately ignored so a policy value can never change water mass.
    """
    density = WATER_DEFAULT_DENSITY_KG_M3
    volume_bbl = to_float(water_bbl)
    if volume_bbl is None:
        return {"bbl": None, "m3": None, "mt": None, "density_kg_m3": density}
    m3 = volume_bbl * BBL_TO_M3
    # 1 m3 x density(kg/m3) = density kg = density/1000 tonnes.
    mt = m3 * density / 1000.0
    return {
        "bbl": round(volume_bbl, 6),
        "m3": round(m3, 6),
        "mt": round(mt, 6),
        "density_kg_m3": density,
    }


def _is_drain_row(row: SourceRow) -> bool:
    category = str(row.category or "").strip().upper()
    return "DRAIN" in category


def _drain_measure_row(row: SourceRow) -> dict:
    """Build the water-drain result for one draining row using its predecessor."""
    explicit_before = to_float(row.details.get("explicit_water_before_bbl"))
    explicit_after = to_float(row.details.get("explicit_water_after_bbl"))
    water_after = explicit_after if explicit_after is not None else to_float(row.free_water_bbl)
    return {
        "source_key": row.source_key,
        "explicit_before": explicit_before,
        "water_after": water_after,
    }


def build_water_drain_rows(
    rows: list[SourceRow],
    *,
    density_kg_m3: float | None = None,
) -> list[dict]:
    """Pair each draining gauging with its predecessor and compute observed water."""
    # Fixed by owner decision: water density is always 1000 kg/m3.
    density = WATER_DEFAULT_DENSITY_KG_M3
    ordered = sorted(rows, key=lambda item: item.sort_key())

    previous_water_by_asset: dict[tuple[str, str], tuple[SourceRow, float]] = {}
    results: list[dict] = []

    for row in ordered:
        key = (str(row.source_family or ""), str(row.asset_code or ""))
        if not _is_drain_row(row):
            water = to_float(row.free_water_bbl)
            if water is not None:
                previous_water_by_asset[key] = (row, water)
            continue

        detail = _drain_measure_row(row)
        after = detail["water_after"]
        predecessor = previous_water_by_asset.get(key)
        before = detail["explicit_before"]
        status = STATUS_OBSERVED
        reason = None
        predecessor_ref = None

        if detail["explicit_before"] is not None and after is not None:
            status = STATUS_EXPLICIT
            before = detail["explicit_before"]
        elif after is None:
            status = STATUS_NO_AFTER
            reason = "The draining gauging has no saved observed free-water volume"
        elif before is None and predecessor is None:
            status = STATUS_NO_PREDECESSOR
            reason = (
                "No earlier eligible gauging with an observed free-water volume exists for this "
                "tank, so a before value cannot be established"
            )
        else:
            if predecessor is not None:
                before = predecessor[1]
                predecessor_ref = predecessor[0].source_key
            if before is None:
                status = STATUS_NO_PREDECESSOR
                reason = "The predecessor gauging has no observed free-water volume"
            elif predecessor is not None and (
                predecessor[0].operation_datetime is not None
                and row.operation_datetime is not None
                and predecessor[0].operation_datetime > row.operation_datetime
            ):
                status = STATUS_AMBIGUOUS
                reason = "Predecessor timestamp is later than the draining ticket — verify chronology"
            elif after > before:
                status = STATUS_INCREASE
                reason = (
                    "Observed free water increased between the predecessor and the draining ticket; "
                    "this cannot be a positive drain"
                )

        drained = None
        if status in (STATUS_OBSERVED, STATUS_EXPLICIT) and before is not None and after is not None:
            drained = round(before - after, 6)
            if drained < 0:
                drained = None
                status = STATUS_INCREASE
                reason = "Observed free water increased — no positive drained volume"

        conversions = water_volume_conversions(drained, density)
        results.append(
            {
                "source_family": row.source_family,
                "source_key": row.source_key,
                "location_code": row.location_code,
                "asset_code": row.asset_code,
                "stream_name": row.stream_name,
                "product_name": row.product_name,
                "transaction_id": row.transaction_id,
                "ledger_id": row.ledger_id,
                "ticket_number": row.ticket_number,
                "accounting_date": row.accounting_date,
                "operation_datetime": row.operation_datetime,
                "operation_code": row.operation_code,
                "operation_label": row.operation_label,
                "status": status,
                "reason": reason,
                "water_before_bbl": round(before, 6) if before is not None else None,
                "water_after_bbl": round(after, 6) if after is not None else None,
                "water_drained_bbl": conversions["bbl"],
                "water_drained_m3": conversions["m3"],
                "water_drained_mt": conversions["mt"],
                # Water density basis: GOV = GSV = NSV for water (owner decision).
                "water_gov_bbl": conversions["bbl"],
                "water_gsv_bbl": conversions["bbl"],
                "water_nsv_bbl": conversions["bbl"],
                "density_kg_m3": conversions["density_kg_m3"],
                "is_informational": True,
                "include_in_book_closing_default": False,
                "predecessor_ref": predecessor_ref,
                "fingerprint": row_fingerprint(
                    "water-drain",
                    row.source_key,
                    predecessor_ref,
                    before,
                    after,
                    status,
                ),
                "data_quality": list(row.data_quality),
            }
        )

        water = to_float(row.free_water_bbl)
        if water is not None:
            previous_water_by_asset[key] = (row, water)

    return results


def summarize_water_drains(rows: list[dict]) -> dict:
    observed = [row for row in rows if row["status"] in (STATUS_OBSERVED, STATUS_EXPLICIT)]
    exceptions = [row for row in rows if str(row["status"]).startswith(("EXCEPTION", "UNAVAILABLE"))]
    total_bbl = round(sum(row["water_drained_bbl"] or 0.0 for row in observed), 6)
    total_m3 = round(sum(row["water_drained_m3"] or 0.0 for row in observed), 6)
    total_mt = round(sum(row["water_drained_mt"] or 0.0 for row in observed), 6)

    by_asset: dict[str, dict] = {}
    for row in observed:
        asset = str(row.get("asset_code") or "UNASSIGNED")
        bucket = by_asset.setdefault(
            asset,
            {"asset_code": asset, "events": 0, "water_drained_bbl": 0.0, "water_drained_m3": 0.0, "water_drained_mt": 0.0},
        )
        bucket["events"] += 1
        bucket["water_drained_bbl"] = round(bucket["water_drained_bbl"] + (row["water_drained_bbl"] or 0.0), 6)
        bucket["water_drained_m3"] = round(bucket["water_drained_m3"] + (row["water_drained_m3"] or 0.0), 6)
        bucket["water_drained_mt"] = round(bucket["water_drained_mt"] + (row["water_drained_mt"] or 0.0), 6)

    return {
        "measure": "WATER_OBSERVED_BBL",
        "basis": "free water before minus after (observed volume; no API/VCF/BS&W)",
        "water_density_kg_m3": WATER_DEFAULT_DENSITY_KG_M3,
        "events": len(rows),
        "observed_events": len(observed),
        "unavailable_or_exception_events": len(exceptions),
        "total_water_drained_bbl": total_bbl,
        "total_water_drained_m3": total_m3,
        "total_water_drained_mt": total_mt,
        "water_gov_bbl": total_bbl,
        "water_gsv_bbl": total_bbl,
        "water_nsv_bbl": total_bbl,
        "by_asset": sorted(by_asset.values(), key=lambda item: item["asset_code"]),
        "included_in_hydrocarbon_book_closing": False,
    }


def collect_water_drains(
    db: Session,
    location_code: str,
    date_from: date,
    date_to: date,
    *,
    asset_code: str | None = None,
    density_kg_m3: float | None = None,
    setting_cache: dict | None = None,
) -> tuple[list[dict], dict, list[SourceRow]]:
    """Collect tank/vessel drain evidence and return (rows, summary, evidence)."""
    evidence = collect_evidence(
        db,
        ("TANK_LEDGER", "VESSEL_STOCK", "GENERIC_PAYLOAD"),
        location_code,
        date_from,
        date_to,
        asset_code=asset_code,
        include_continuity=True,
        setting_cache=setting_cache,
    )
    drain_rows = build_water_drain_rows(evidence, density_kg_m3=density_kg_m3)
    # Only return drains whose accounting date falls inside the requested window.
    in_window = [
        row for row in drain_rows if row["accounting_date"] and date_from <= row["accounting_date"] <= date_to
    ]
    return in_window, summarize_water_drains(in_window), evidence
