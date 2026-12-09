"""Adapter registry (single extension point for additional asset families)."""

from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from app.services.reconciliation_sources.base import SourceRow
from app.services.reconciliation_sources.generic import GenericPayloadAdapter
from app.services.reconciliation_sources.meter import MeterTicketAdapter
from app.services.reconciliation_sources.tank import TankLedgerAdapter
from app.services.reconciliation_sources.vessel import VesselStockAdapter

_ADAPTERS = {
    adapter.family: adapter
    for adapter in (
        TankLedgerAdapter(),
        MeterTicketAdapter(),
        VesselStockAdapter(),
        GenericPayloadAdapter(),
    )
}

FAMILY_LABELS = {family: adapter.label for family, adapter in _ADAPTERS.items()}
SUPPORTED_FAMILIES = tuple(_ADAPTERS)
STOCK_FAMILIES = tuple(
    family for family, adapter in _ADAPTERS.items() if adapter.supports_stock
)


def get_adapter(family: str):
    return _ADAPTERS.get(str(family or "").strip().upper())


def collect_family_evidence(
    db: Session,
    family: str,
    location_code: str,
    date_from: date | None,
    date_to: date | None,
    *,
    asset_code: str | None = None,
    include_continuity: bool = False,
    setting_cache: dict | None = None,
    options: dict | None = None,
) -> list[SourceRow]:
    adapter = get_adapter(family)
    if adapter is None:
        return []
    options = options or {}
    variants = options.get("variants")
    if variants:
        # The generic payload family can be configured for several layouts /
        # operation types; read each selector variant and de-duplicate.
        collected: list[SourceRow] = []
        seen: set[str] = set()
        for variant in variants:
            for row in adapter.collect(
                db,
                location_code,
                date_from,
                date_to,
                asset_code=asset_code,
                include_continuity=include_continuity,
                setting_cache=setting_cache,
                **{key: value for key, value in (variant or {}).items() if value},
            ):
                if row.source_key in seen:
                    continue
                seen.add(row.source_key)
                collected.append(row)
        collected.sort(key=lambda item: item.sort_key())
        return collected

    return adapter.collect(
        db,
        location_code,
        date_from,
        date_to,
        asset_code=asset_code,
        include_continuity=include_continuity,
        setting_cache=setting_cache,
        **{key: value for key, value in options.items() if value},
    )


def collect_evidence(
    db: Session,
    families,
    location_code: str,
    date_from: date | None,
    date_to: date | None,
    *,
    asset_code: str | None = None,
    include_continuity: bool = False,
    setting_cache: dict | None = None,
    options_by_family: dict | None = None,
) -> list[SourceRow]:
    """Collect and de-duplicate evidence from several families.

    De-duplication is by ``source_key`` only — never by equal quantity/date, so a
    tank movement and a meter reading that measure the same physical event stay
    separate until a location policy resolves their authority.
    """
    options_by_family = options_by_family or {}
    seen: set[str] = set()
    rows: list[SourceRow] = []
    for family in families:
        for row in collect_family_evidence(
            db,
            family,
            location_code,
            date_from,
            date_to,
            asset_code=asset_code,
            include_continuity=include_continuity,
            setting_cache=setting_cache,
            options=options_by_family.get(str(family or "").strip().upper()),
        ):
            if row.source_key in seen:
                continue
            seen.add(row.source_key)
            rows.append(row)
    rows.sort(key=lambda item: item.sort_key())
    return rows
