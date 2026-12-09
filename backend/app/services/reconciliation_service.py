"""Reconciliation evaluation: policy, classification, captured preview, stock.

Design rules (see PRODUCTION_DISPATCH_STOCK_RECONCILIATION_PLAN.md §3-§6 and the
owner decisions recorded 2026-12-09):

* operational evidence is read-only and never modified;
* a location policy decides which source is production / other receipt /
  dispatch / internal transfer / water / stock and with which measure;
* captured values are computed from every eligible source in scope — no capped
  list, no missing-as-zero, a real zero stays zero;
* duplicate measurement points are surfaced and block sign-off until the
  location policy declares one authority;
* stock is a boundary observation (opening at the period start boundary, closing
  at the end boundary) — daily stock snapshots are never summed;
* water is an observed volume, informational and excluded from hydrocarbon book
  closing by default.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from app.models import (
    LocationOperationAvailability,
    OperationTemplate,
    OperationType,
    ReconciliationPolicy,
    ReconciliationSourceMapping,
    TankOperation,
)
from app.services.material_balance_helpers import normalize_operation_code
from app.services.operation_datetime import get_active_day_setting
from app.services.reconciliation_periods import AccountingPeriod, PeriodError, resolve_period
from app.services.reconciliation_sources import (
    FAMILY_LABELS,
    STOCK_FAMILIES,
    SUPPORTED_FAMILIES,
    collect_evidence,
    measure_from_mapping,
)
from app.services.reconciliation_sources.base import (
    ACCOUNTING_ROLES,
    MEASURE_CODES,
    ROLE_METRICS,
    STOCK_ROLES,
    SourceRow,
    row_fingerprint,
    to_float,
)
from app.services.reconciliation_sources.tank import collect_missing_ledger_tickets
from app.services.reconciliation_water import build_water_drain_rows

STAGES = ("PRODUCTION", "DISPATCH", "STOCK")

MOVEMENT_ROLES = (
    "PRODUCTION",
    "OTHER_RECEIPT",
    "DISPATCH",
    "INTERNAL_TRANSFER",
    "DRAIN_WATER",
)

COVERAGE_COMPLETE = "COMPLETE"
COVERAGE_PARTIAL = "PARTIAL"
COVERAGE_UNAVAILABLE = "UNAVAILABLE"
COVERAGE_CARRIED = "CARRIED"
COVERAGE_FALLBACK = "FALLBACK"
COVERAGE_FIRST_DAY_OVERRIDE = "FIRST_DAY_OVERRIDE"

MAPPING_MODES = ("AUTO_CATEGORY", "EXPLICIT")

# Role a tank/vessel operation category implies in AUTO_CATEGORY mode. RECEIPT is
# deliberately "other receipt" — a location that treats receipts as production
# configures an explicit mapping (never a hidden wildcard).
AUTO_CATEGORY_ROLES = {
    "PRODUCTION": "PRODUCTION",
    "RECEIPT": "OTHER_RECEIPT",
    "DISPATCH": "DISPATCH",
    "DRAINING": "DRAIN_WATER",
    "CLOSING": "STOCK_SNAPSHOT",
    "OPENING": "STOCK_SNAPSHOT",
    "ADJUSTMENT": "STOCK_SNAPSHOT",
}


class ReconciliationError(ValueError):
    """Validation / conflict error carrying an HTTP-friendly code."""

    def __init__(self, message: str, *, code: str = "invalid", details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def normalize_text(value) -> str:
    return str(value or "").strip()


def normalized_key(value) -> str:
    return normalize_text(value).casefold()


def yes(value) -> bool:
    return str(value or "").strip().casefold() in {"yes", "true", "1", "y"}


def to_decimal(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, Decimal):
            number = value
        elif isinstance(value, str):
            text = value.strip().replace(",", "")
            if text == "":
                return None
            number = Decimal(text)
        else:
            # Convert via str to avoid binary float artefacts in the last digits.
            number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite():
        return None
    return number.quantize(Decimal("0.000001"))


def decimal_string(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, "f")


def json_safe(value):
    """Recursively convert a value into JSON-serializable primitives.

    JSONB columns use ``json.dumps`` without a custom default, so dates,
    datetimes, Decimals and sets must be converted before they are stored.
    """
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _json_default(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def build_mapping_key(
    *,
    stage,
    source_family,
    entry_layout_type=None,
    operation_type_code=None,
    tank_operation_code=None,
    asset_code=None,
    asset_type_code=None,
    stream_name=None,
    product_name=None,
    accounting_role=None,
    measure_code=None,
) -> str:
    parts = [
        normalized_key(stage),
        normalized_key(source_family),
        normalized_key(entry_layout_type),
        normalized_key(operation_type_code),
        normalize_operation_code(tank_operation_code),
        normalized_key(asset_code),
        normalized_key(asset_type_code),
        normalized_key(stream_name),
        normalized_key(product_name),
        normalized_key(accounting_role),
        normalized_key(measure_code),
    ]
    blob = "|".join(parts)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Policy resolution
# ---------------------------------------------------------------------------

def policy_snapshot(policy: ReconciliationPolicy | None) -> dict:
    if policy is None:
        return {}
    return json_safe({
        "id": policy.id,
        "policy_name": policy.policy_name,
        "version": policy.version,
        "sign_off_timeline_days": policy.sign_off_timeline_days,
        "stock_allow_non_closing_fallback": policy.stock_allow_non_closing_fallback,
        "stock_allow_carry_forward": policy.stock_allow_carry_forward,
        "stock_allow_first_day_opening_override": policy.stock_allow_first_day_opening_override,
        "water_include_in_book_closing": policy.water_include_in_book_closing,
        "water_density_kg_m3": policy.water_density_kg_m3,
        "mapping_mode": policy.mapping_mode,
        "enforce_maker_checker": policy.enforce_maker_checker,
        "allow_daily_under_aggregate": policy.allow_daily_under_aggregate,
        "accounting_mode_enabled": policy.accounting_mode_enabled,
        "effective_from": policy.effective_from,
        "effective_to": policy.effective_to,
    })


def resolve_policy(
    db: Session,
    location_code: str,
    *,
    policy_id: int | None = None,
    on_date: date | None = None,
) -> ReconciliationPolicy | None:
    if policy_id is not None:
        policy = (
            db.query(ReconciliationPolicy)
            .filter(ReconciliationPolicy.id == int(policy_id))
            .first()
        )
        if policy is None:
            raise ReconciliationError("Reconciliation policy not found", code="policy_not_found")
        if normalized_key(policy.location_code) != normalized_key(location_code):
            raise ReconciliationError(
                "The selected policy belongs to another location", code="policy_location_mismatch"
            )
        return policy

    query = db.query(ReconciliationPolicy).filter(
        ReconciliationPolicy.location_code.ilike(location_code),
        ReconciliationPolicy.status == "Active",
    )
    policies = query.order_by(
        ReconciliationPolicy.effective_from.desc(), ReconciliationPolicy.id.desc()
    ).all()
    if not policies:
        return None
    reference = on_date or date.today()
    for policy in policies:
        effective_from = policy.effective_from or date.min
        effective_to = policy.effective_to or date.max
        if effective_from <= reference <= effective_to:
            return policy
    # A policy configured for a later start still governs previews of that period.
    return policies[0]


def active_mappings(
    db: Session,
    policy_id: int | None,
    *,
    stage: str | None = None,
) -> list[ReconciliationSourceMapping]:
    if policy_id is None:
        return []
    query = db.query(ReconciliationSourceMapping).filter(
        ReconciliationSourceMapping.policy_id == int(policy_id),
        ReconciliationSourceMapping.status == "Active",
    )
    if stage:
        query = query.filter(ReconciliationSourceMapping.stage == stage)
    return query.order_by(ReconciliationSourceMapping.id.asc()).all()


def _mapping_covers_date(mapping: ReconciliationSourceMapping, on_date: date | None) -> bool:
    if on_date is None:
        return True
    start = mapping.effective_from or date.min
    end = mapping.effective_to or date.max
    return start <= on_date <= end


_SELECTOR_FIELDS = (
    "entry_layout_type",
    "operation_type_code",
    "tank_operation_code",
    "asset_code",
    "asset_type_code",
    "stream_name",
    "product_name",
)


def mapping_matches(row: SourceRow, mapping: ReconciliationSourceMapping) -> bool:
    if normalized_key(mapping.source_family) != normalized_key(row.source_family):
        return False
    if not _mapping_covers_date(mapping, row.accounting_date):
        return False
    for selector in _SELECTOR_FIELDS:
        expected = getattr(mapping, selector)
        if not normalize_text(expected):
            continue
        if selector == "tank_operation_code":
            if normalize_operation_code(expected) != normalize_operation_code(row.operation_code):
                return False
        elif selector == "stream_name":
            if normalized_key(expected) != normalized_key(row.stream_name):
                return False
        else:
            actual = getattr(row, selector, None)
            if normalized_key(expected) != normalized_key(actual):
                return False
    return True


def mapping_specificity(mapping: ReconciliationSourceMapping) -> int:
    return sum(1 for selector in _SELECTOR_FIELDS if normalize_text(getattr(mapping, selector)))


def resolve_mapping(
    row: SourceRow, mappings: list[ReconciliationSourceMapping]
) -> tuple[ReconciliationSourceMapping | None, ReconciliationSourceMapping | None]:
    """Most specific matching mapping, or ``(None, conflict_mapping)``."""
    matches = [mapping for mapping in mappings if mapping_matches(row, mapping)]
    if not matches:
        return None, None
    matches.sort(
        key=lambda item: (mapping_specificity(item), -(item.id or 0)),
        reverse=True,
    )
    top = matches[0]
    if len(matches) > 1 and mapping_specificity(matches[1]) == mapping_specificity(top):
        return None, matches[1]
    return top, None


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

@dataclass
class ClassifiedRow:
    row: SourceRow
    stage: str
    role: str | None
    measure_code: str | None
    metric: str | None
    leaf: str
    product_name: str
    measurement_group: str | None
    authority: str
    included: bool
    inferred: bool
    reason: str | None
    mapping_id: int | None = None


def _infer_role_from_tank_category(row: SourceRow) -> tuple[str | None, str | None]:
    category = str(row.category or "").strip().upper()
    role = AUTO_CATEGORY_ROLES.get(category)
    if role is None:
        if row.sign == "IN":
            role = "OTHER_RECEIPT"
        elif row.sign == "OUT":
            role = "DISPATCH"
    return role, "Category/sign inferred (no explicit source mapping)"


def _infer_role_from_operation(row: SourceRow, operation_category: str | None) -> tuple[str | None, str | None]:
    text = f"{operation_category or ''} {row.operation_code or ''} {row.operation_type_code or ''}".upper()
    if any(token in text for token in ("PRODUCTION", "PROD", "WELL", "FLOW")):
        return "PRODUCTION", "Operation category/code inferred as production"
    if any(token in text for token in ("DISPATCH", "EXPORT", "LOAD", "OUT")):
        return "DISPATCH", "Operation category/code inferred as dispatch"
    if any(token in text for token in ("TRANSFER", "ITT")):
        return "INTERNAL_TRANSFER", "Operation category/code inferred as internal transfer"
    return None, "No source mapping and no reliable category — evidence left unclassified"


def classify_row(
    row: SourceRow,
    *,
    stage: str,
    policy: ReconciliationPolicy | None,
    mappings: list[ReconciliationSourceMapping],
    operation_categories: dict[str, str] | None = None,
    tank_categories: dict[str, str] | None = None,
) -> ClassifiedRow:
    stage = str(stage or "").strip().upper()
    mapping, conflict = resolve_mapping(row, mappings)
    leaf = normalize_text(row.asset_code) or normalize_text(row.stream_name) or "LOCATION"
    if row.source_family == "METER_TICKET" and normalize_text(row.stream_name):
        asset = normalize_text(row.asset_code) or "METER"
        leaf = f"{asset}::{normalize_text(row.stream_name)}"
    product_name = normalize_text(row.product_name)
    inferred = False
    reason = None
    role: str | None = None
    measure_code: str | None = None
    authority = "AUTHORITATIVE"
    measurement_group = None

    if conflict is not None:
        return ClassifiedRow(
            row=row,
            stage=stage,
            role=None,
            measure_code=None,
            metric=None,
            leaf=leaf,
            product_name=product_name,
            measurement_group=None,
            authority=authority,
            included=False,
            inferred=False,
            reason=(
                "Two source mappings match this evidence with the same specificity; "
                "narrow one mapping before sign-off"
            ),
            mapping_id=None,
        )

    if mapping is not None:
        role = normalize_text(mapping.accounting_role).upper() or None
        measure_code = normalize_text(mapping.measure_code).upper() or None
        authority = normalize_text(mapping.authority).upper() or "AUTHORITATIVE"
        measurement_group = normalize_text(mapping.measurement_group) or None
        if normalize_text(mapping.asset_code):
            leaf = normalize_text(mapping.asset_code)
        if normalize_text(mapping.stream_name) and row.source_family == "METER_TICKET":
            leaf = f"{normalize_text(mapping.asset_code) or normalize_text(row.asset_code) or 'METER'}::{normalize_text(mapping.stream_name)}"
        if normalize_text(mapping.product_name):
            product_name = normalize_text(mapping.product_name)
    else:
        inferred = True
        if stage == "STOCK":
            role = "STOCK_SNAPSHOT"
            measure_code = "NSV_BBL"
        elif row.source_family == "TANK_LEDGER":
            role, reason = _infer_role_from_tank_category(row)
        elif row.source_family == "VESSEL_STOCK":
            role, reason = _infer_role_from_tank_category(row)
        elif row.source_family == "METER_TICKET":
            category = (operation_categories or {}).get(normalized_key(row.operation_type_code))
            role, reason = _infer_role_from_operation(row, category)
            measure_code = "NSV_BBL"
        else:
            category = (operation_categories or {}).get(normalized_key(row.operation_type_code))
            role, reason = _infer_role_from_operation(row, category)
            measure_code = "NSV_BBL" if role and role != "STOCK_SNAPSHOT" else measure_code
        if role is None:
            return ClassifiedRow(
                row=row,
                stage=stage,
                role=None,
                measure_code=None,
                metric=None,
                leaf=leaf,
                product_name=product_name,
                measurement_group=None,
                authority="UNMAPPED",
                included=False,
                inferred=True,
                reason=reason or "Unmapped source",
            )

    role = role or None
    if role not in ACCOUNTING_ROLES:
        return ClassifiedRow(
            row=row,
            stage=stage,
            role=role,
            measure_code=measure_code,
            metric=None,
            leaf=leaf,
            product_name=product_name,
            measurement_group=measurement_group,
            authority=authority,
            included=False,
            inferred=inferred,
            reason=f"Unknown accounting role '{role}'",
        )

    if role == "STOCK_SNAPSHOT":
        metric = "STOCK"
    else:
        metric = ROLE_METRICS.get(role)
    measure_code = (measure_code or "NSV_BBL").upper()
    if measure_code not in MEASURE_CODES:
        return ClassifiedRow(
            row=row,
            stage=stage,
            role=role,
            measure_code=measure_code,
            metric=metric,
            leaf=leaf,
            product_name=product_name,
            measurement_group=measurement_group,
            authority=authority,
            included=False,
            inferred=inferred,
            reason=f"Unknown measure '{measure_code}'",
            mapping_id=mapping.id if mapping else None,
        )

    if role == "DRAIN_WATER":
        measure_code = "WATER_OBSERVED_BBL"

    # A stage is a *view*: the production view shows production, other receipts and
    # internal transfers separately (only production is the production total), the
    # dispatch view shows dispatches and internal transfers, and the stock view
    # reads stock snapshots.
    STAGE_METRICS = {
        "PRODUCTION": ("PRODUCTION", "OTHER_RECEIPT", "INTERNAL_TRANSFER"),
        "DISPATCH": ("DISPATCH", "INTERNAL_TRANSFER", "WATER_DRAINED"),
        "STOCK": ("STOCK",),
    }
    if metric == "STOCK" and stage != "STOCK":
        included = False
        reason = reason or "Stock snapshot evidence is not a movement"
    elif stage in STAGE_METRICS and metric not in STAGE_METRICS[stage]:
        included = False
        reason = reason or f"Evidence is {metric.lower()} and does not belong to the {stage.lower()} view"
    elif role == "EXCLUDED":
        included = False
        reason = reason or "Excluded by source mapping"
    elif authority == "COMPARISON":
        included = False
        reason = reason or "Comparison evidence — another source is authoritative for this group"
    else:
        included = True

    return ClassifiedRow(
        row=row,
        stage=stage,
        role=role,
        measure_code=measure_code,
        metric=metric,
        leaf=leaf,
        product_name=product_name,
        measurement_group=measurement_group,
        authority=authority,
        included=included,
        inferred=inferred,
        reason=reason,
        mapping_id=mapping.id if mapping else None,
    )


def _operation_category_index(db: Session) -> dict[str, str]:
    rows = db.query(OperationType.operation_type_code, OperationType.operation_category).all()
    return {normalized_key(code): str(category or "") for code, category in rows}


def _tank_category_index(db: Session, location_code: str) -> dict[str, str]:
    rows = (
        db.query(TankOperation.operation_code, TankOperation.operation_category)
        .filter(TankOperation.location_code.ilike(location_code))
        .all()
    )
    return {normalize_operation_code(code): str(category or "") for code, category in rows}


# ---------------------------------------------------------------------------
# Preview result
# ---------------------------------------------------------------------------

@dataclass
class PreviewResult:
    location_code: str
    stage: str
    period: AccountingPeriod
    policy: ReconciliationPolicy | None
    policy_data: dict
    measures: list[str]
    lines: list[dict] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    classified: list[ClassifiedRow] = field(default_factory=list)
    water_drains: list[dict] = field(default_factory=list)
    water_summary: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    coverage_gaps: dict = field(default_factory=dict)
    duplicate_conflicts: list[dict] = field(default_factory=list)
    overlaps: list[dict] = field(default_factory=list)
    missing_ledger_tickets: list[dict] = field(default_factory=list)
    due_date: date | None = None
    overdue: bool = False
    fingerprint: str = ""
    coverage_status: str = COVERAGE_PARTIAL
    totals: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "location_code": self.location_code,
            "stage": self.stage,
            "period": self.period.as_dict(),
            "policy": self.policy_data,
            "measures": self.measures,
            "lines": self.lines,
            "evidence": self.evidence,
            "water": {"rows": self.water_drains, "summary": self.water_summary},
            "warnings": self.warnings,
            "coverage_gaps": self.coverage_gaps,
            "duplicate_conflicts": self.duplicate_conflicts,
            "overlaps": self.overlaps,
            "missing_ledger_tickets": self.missing_ledger_tickets,
            "due_date": self.due_date.isoformat() if self.due_date else None,
            "overdue": self.overdue,
            "fingerprint": self.fingerprint,
            "coverage_status": self.coverage_status,
            "totals": self.totals,
        }


def _default_measures(stage: str) -> list[str]:
    if stage == "STOCK":
        return ["NSV_BBL"]
    return ["NSV_BBL"]


def _resolve_measures(measures, stage: str) -> list[str]:
    if not measures:
        return _default_measures(stage)
    resolved = []
    for measure in measures:
        code = str(measure or "").strip().upper()
        if code not in MEASURE_CODES:
            raise ReconciliationError(
                f"Unknown measure '{measure}'. Allowed: {', '.join(MEASURE_CODES)}",
                code="invalid_measure",
            )
        if code not in resolved:
            resolved.append(code)
    return resolved


def _determine_families(
    stage: str,
    mappings: list[ReconciliationSourceMapping],
    requested_families,
) -> tuple[list[str], dict, list[str]]:
    """Families to read plus per-family options; unknown families are reported."""
    unsupported: list[str] = []
    if requested_families:
        wanted = []
        for family in requested_families:
            code = str(family or "").strip().upper()
            if code not in SUPPORTED_FAMILIES:
                unsupported.append(code)
            elif code not in wanted:
                wanted.append(code)
        return wanted, {}, unsupported

    if mappings:
        wanted = []
        options: dict[str, dict] = {}
        for mapping in mappings:
            family = str(mapping.source_family or "").strip().upper()
            if family not in SUPPORTED_FAMILIES:
                unsupported.append(family)
                continue
            if family not in wanted:
                wanted.append(family)
            if family == "GENERIC_PAYLOAD" and (
                normalize_text(mapping.entry_layout_type)
                or normalize_text(mapping.operation_type_code)
            ):
                variant = {
                    "entry_layout_type": normalize_text(mapping.entry_layout_type) or None,
                    "operation_type_code": normalize_text(mapping.operation_type_code) or None,
                }
                bucket = options.setdefault("GENERIC_PAYLOAD", {"variants": []})
                if variant not in bucket["variants"]:
                    bucket["variants"].append(variant)
        return wanted, options, unsupported

    return list(SUPPORTED_FAMILIES), {}, unsupported


def _evidence_payload(row: SourceRow, classified: ClassifiedRow | None) -> dict:
    return {
        "source_family": row.source_family,
        "source_key": row.source_key,
        "transaction_id": row.transaction_id,
        "ledger_id": row.ledger_id,
        "ticket_number": row.ticket_number,
        "accounting_date": row.accounting_date,
        "operation_datetime": row.operation_datetime,
        "asset_code": row.asset_code,
        "stream_name": row.stream_name,
        "product_name": classified.product_name if classified else row.product_name,
        "operation_code": row.operation_code,
        "operation_label": row.operation_label,
        "category": row.category,
        "sign": row.sign,
        "role": classified.role if classified else None,
        "metric": classified.metric if classified else None,
        "measure_code": classified.measure_code if classified else None,
        "authority": classified.authority if classified else None,
        "measurement_group": classified.measurement_group if classified else None,
        "inclusion": (
            "INCLUDED"
            if classified and classified.included
            else ("COMPARISON" if classified and classified.authority == "COMPARISON" else "EXCLUDED")
        ),
        "reason": classified.reason if classified else None,
        "inferred": classified.inferred if classified else False,
        "mapping_id": classified.mapping_id if classified else None,
        "measures": row.measures,
        "stock_measures": row.stock_measures,
        "free_water_bbl": row.free_water_bbl,
        "data_quality": row.data_quality,
        "fingerprint": row.fingerprint,
        "details": row.details,
    }


def _movement_quantity(
    row: SourceRow,
    measure_code: str,
    water_by_source: dict[str, dict],
) -> tuple[float | None, str, str | None]:
    if measure_code == "WATER_OBSERVED_BBL":
        water = water_by_source.get(row.source_key)
        if water is None:
            return None, COVERAGE_UNAVAILABLE, "No observed free-water drain could be derived"
        if water["water_drained_bbl"] is None:
            return None, COVERAGE_UNAVAILABLE, water.get("reason") or "Observed water is unavailable"
        return water["water_drained_bbl"], water["status"], water.get("reason")
    value = measure_from_mapping(row, measure_code)
    if value is None:
        return None, COVERAGE_UNAVAILABLE, f"Source does not provide {measure_code}"
    return value, COVERAGE_COMPLETE, None


def build_preview(
    db: Session,
    *,
    location_code: str,
    stage: str,
    period_type: str,
    period_start: date,
    period_end: date | None = None,
    policy_id: int | None = None,
    asset_code: str | None = None,
    product_name: str | None = None,
    measures=None,
    source_families=None,
    setting_cache: dict | None = None,
    only_dates: set[date] | None = None,
) -> PreviewResult:
    stage = str(stage or "").strip().upper()
    if stage not in STAGES:
        raise ReconciliationError(f"Stage must be one of {', '.join(STAGES)}", code="invalid_stage")

    period = resolve_period(period_type, period_start, period_end)
    measures = _resolve_measures(measures, stage)
    policy = resolve_policy(db, location_code, policy_id=policy_id, on_date=period.start_date)
    mappings = active_mappings(db, policy.id if policy else None, stage=stage)
    families, options_by_family, unsupported = _determine_families(stage, mappings, source_families)

    result = PreviewResult(
        location_code=location_code,
        stage=stage,
        period=period,
        policy=policy,
        policy_data=policy_snapshot(policy),
        measures=measures,
    )
    result.coverage_gaps = {
        "unsupported_source_families": unsupported,
        "unmapped_evidence": [],
        "missing_measures": [],
        "no_policy": policy is None,
        "no_mappings": not mappings,
        "missing_ledger_tickets": [],
    }
    if policy is None:
        result.warnings.append(
            "No active reconciliation policy exists for this location. Captured values use inferred "
            "category classification only and cannot be signed off until a policy is configured."
        )
    elif not mappings:
        result.warnings.append(
            "No explicit source mapping is configured for this location/stage. Evidence is classified "
            "from tank operation category and sign; review the classification before sign-off."
        )
    if unsupported:
        result.warnings.append(
            "Unsupported source families were requested: " + ", ".join(sorted(set(unsupported)))
        )

    evidence = collect_evidence(
        db,
        families,
        location_code,
        period.start_date,
        period.end_inclusive,
        asset_code=asset_code,
        include_continuity=True,
        setting_cache=setting_cache,
        options_by_family=options_by_family,
    )

    operation_categories = _operation_category_index(db)
    water_all = build_water_drain_rows(
        evidence,
        density_kg_m3=(policy.water_density_kg_m3 if policy else None),
    )
    water_by_source = {row["source_key"]: row for row in water_all}
    water_in_window = [
        row
        for row in water_all
        if row["accounting_date"] is not None
        and period.start_date <= row["accounting_date"] < period.end_exclusive
    ]
    result.water_drains = water_in_window
    result.water_summary = {
        "measure": "WATER_OBSERVED_BBL",
        "basis": "free water before minus after (observed volume)",
        "total_water_drained_bbl": round(sum(r["water_drained_bbl"] or 0.0 for r in water_in_window), 6),
        "total_water_drained_m3": round(sum(r["water_drained_m3"] or 0.0 for r in water_in_window), 6),
        "observed": sum(1 for r in water_in_window if r["water_drained_bbl"] is not None),
        "unavailable": sum(1 for r in water_in_window if r["water_drained_bbl"] is None),
        "included_in_hydrocarbon_book_closing": bool(
            policy and yes(policy.water_include_in_book_closing)
        ),
    }

    product_filter = normalized_key(product_name)
    period_evidence: list[SourceRow] = []
    classified_rows: list[ClassifiedRow] = []
    for row in evidence:
        if row.accounting_date is None:
            continue
        if product_filter and normalized_key(row.product_name) != product_filter:
            continue
        classified = classify_row(
            row,
            stage=stage,
            policy=policy,
            mappings=mappings,
            operation_categories=operation_categories,
        )
        if stage == "STOCK" and classified.metric != "STOCK":
            # Stock view reads stock snapshots; movements are not stock lines.
            if not classified.included:
                continue
        classified_rows.append(classified)
        if row.accounting_date < period.start_date or row.accounting_date >= period.end_exclusive:
            continue
        if only_dates is not None and row.accounting_date not in only_dates:
            continue
        period_evidence.append(row)

    result.classified = classified_rows

    # Duplicate measurement protection: >1 authoritative source in one group.
    groups: dict[str, list[ClassifiedRow]] = {}
    for classified in classified_rows:
        if (
            classified.included
            and classified.measurement_group
            and classified.metric
            and classified.metric != "STOCK"
        ):
            group_key = "|".join(
                [
                    classified.stage,
                    classified.metric,
                    classified.measure_code or "",
                    normalized_key(classified.measurement_group),
                    normalized_key(classified.product_name),
                ]
            )
            groups.setdefault(group_key, []).append(classified)
    for group_key, members in groups.items():
        authoritative = [m for m in members if m.authority == "AUTHORITATIVE"]
        in_period = [
            m
            for m in authoritative
            if m.row.accounting_date
            and period.start_date <= m.row.accounting_date < period.end_exclusive
        ]
        if len({m.row.source_family for m in in_period}) > 1 or len(in_period) > 1:
            result.duplicate_conflicts.append(
                {
                    "measurement_group": members[0].measurement_group,
                    "metric": members[0].metric,
                    "measure_code": members[0].measure_code,
                    "sources": [
                        {
                            "source_family": m.row.source_family,
                            "source_key": m.row.source_key,
                            "asset_code": m.row.asset_code,
                            "accounting_date": m.row.accounting_date,
                            "value": measure_from_mapping(m.row, m.measure_code or "NSV_BBL"),
                        }
                        for m in in_period
                    ],
                    "message": (
                        "More than one authoritative source measures this group. Declare one "
                        "authoritative mapping (and mark the others as comparison) before sign-off."
                    ),
                }
            )

    if result.duplicate_conflicts:
        result.warnings.append(
            f"{len(result.duplicate_conflicts)} measurement group(s) have more than one authoritative "
            "source; sign-off is blocked until the location policy resolves it."
        )

    # Aggregate movement lines.
    line_buckets: dict[tuple, dict] = {}
    missing_measure_rows: list[dict] = []
    unmapped_rows: list[dict] = []
    for row in period_evidence:
        classified = next((c for c in classified_rows if c.row.source_key == row.source_key), None)
        if classified is None:
            continue
        if classified.role is None or classified.metric is None:
            unmapped_rows.append(
                {
                    "source_family": row.source_family,
                    "source_key": row.source_key,
                    "ticket_number": row.ticket_number,
                    "accounting_date": row.accounting_date,
                    "asset_code": row.asset_code,
                    "stream_name": row.stream_name,
                    "operation_code": row.operation_code,
                    "category": row.category,
                    "reason": classified.reason,
                }
            )
            continue
        if classified.metric == "STOCK":
            continue
        if not classified.included:
            continue
        for measure_code in measures:
            if classified.measure_code != measure_code:
                continue
            quantity, status, reason = _movement_quantity(row, measure_code, water_by_source)
            if quantity is None:
                missing_measure_rows.append(
                    {
                        "source_key": row.source_key,
                        "ticket_number": row.ticket_number,
                        "measure_code": measure_code,
                        "reason": reason,
                    }
                )
            key = (
                classified.leaf,
                classified.product_name,
                classified.metric,
                measure_code,
            )
            bucket = line_buckets.setdefault(
                key,
                {
                    "accounting_leaf": classified.leaf,
                    "product_name": classified.product_name,
                    "metric": classified.metric,
                    "measure_code": measure_code,
                    "captured_quantity": 0.0,
                    "sources": 0,
                    "unavailable": 0,
                    "reasons": [],
                    "evidence_keys": [],
                    "operation_codes": [],
                },
            )
            bucket["sources"] += 1
            bucket["evidence_keys"].append(row.source_key)
            if row.operation_code and row.operation_code not in bucket["operation_codes"]:
                bucket["operation_codes"].append(row.operation_code)
            if quantity is None:
                bucket["unavailable"] += 1
                if reason and reason not in bucket["reasons"]:
                    bucket["reasons"].append(reason)
            else:
                bucket["captured_quantity"] = round(bucket["captured_quantity"] + quantity, 6)

    for key, bucket in sorted(line_buckets.items(), key=lambda item: item[0]):
        available = bucket["sources"] > 0 and bucket["unavailable"] < bucket["sources"]
        if bucket["unavailable"] and available:
            coverage_status = COVERAGE_PARTIAL
        elif bucket["unavailable"] and not available:
            coverage_status = COVERAGE_UNAVAILABLE
        else:
            coverage_status = COVERAGE_COMPLETE
        result.lines.append(
            {
                "line_key": "|".join(key),
                "accounting_leaf": bucket["accounting_leaf"],
                "product_name": bucket["product_name"],
                "metric": bucket["metric"],
                "measure_code": bucket["measure_code"],
                "asset_code": bucket["accounting_leaf"],
                "informational": bucket["metric"] in ("OTHER_RECEIPT", "INTERNAL_TRANSFER"),
                "captured_quantity": bucket["captured_quantity"] if available else None,
                "captured_available": "Yes" if available else "No",
                "coverage_status": coverage_status,
                "is_provisional": "Yes" if coverage_status != COVERAGE_COMPLETE else "No",
                "source_count": bucket["sources"],
                "unavailable_count": bucket["unavailable"],
                "operation_codes": bucket["operation_codes"],
                "reason": "; ".join(bucket["reasons"]) or None,
                "source_keys": bucket["evidence_keys"],
            }
        )

    # Observed water draining: always a separate, clearly labelled line (owner
    # decision: water density 1000, GOV = GSV = NSV for water, excluded from
    # hydrocarbon book closing by default).
    water_buckets: dict[tuple[str, str], dict] = {}
    for water_row in water_in_window:
        asset = normalize_text(water_row.get("asset_code")) or "UNASSIGNED"
        product = normalize_text(water_row.get("product_name"))
        bucket = water_buckets.setdefault(
            (asset, product),
            {
                "asset": asset,
                "product": product,
                "captured": 0.0,
                "observed": 0,
                "unavailable": 0,
                "reasons": [],
                "source_keys": [],
            },
        )
        bucket["source_keys"].append(water_row["source_key"])
        if water_row["water_drained_bbl"] is None:
            bucket["unavailable"] += 1
            if water_row.get("reason"):
                bucket["reasons"].append(water_row["reason"])
        else:
            bucket["observed"] += 1
            bucket["captured"] = round(bucket["captured"] + water_row["water_drained_bbl"], 6)

    for (asset, product), bucket in sorted(water_buckets.items()):
        available = bucket["observed"] > 0
        coverage_status = (
            COVERAGE_COMPLETE
            if available and not bucket["unavailable"]
            else (COVERAGE_PARTIAL if available else COVERAGE_UNAVAILABLE)
        )
        result.lines.append(
            {
                "line_key": f"{asset}|{product}|WATER_DRAINED|WATER_OBSERVED_BBL",
                "accounting_leaf": asset,
                "product_name": product,
                "metric": "WATER_DRAINED",
                "measure_code": "WATER_OBSERVED_BBL",
                "asset_code": asset,
                "captured_quantity": bucket["captured"] if available else None,
                "captured_available": "Yes" if available else "No",
                "coverage_status": coverage_status,
                "is_provisional": "Yes" if coverage_status != COVERAGE_COMPLETE else "No",
                "source_count": bucket["observed"] + bucket["unavailable"],
                "unavailable_count": bucket["unavailable"],
                "operation_codes": [],
                "reason": "; ".join(dict.fromkeys(bucket["reasons"])) or None,
                "source_keys": bucket["source_keys"],
                "informational": True,
                "include_in_book_closing": bool(
                    policy and yes(policy.water_include_in_book_closing)
                ),
            }
        )

    result.coverage_gaps["unmapped_evidence"] = unmapped_rows
    result.coverage_gaps["missing_measures"] = missing_measure_rows
    if unmapped_rows:
        result.warnings.append(
            f"{len(unmapped_rows)} eligible source row(s) could not be classified. Configure a source "
            "mapping or review the tank operation category."
        )
    if missing_measure_rows:
        result.warnings.append(
            f"{len(missing_measure_rows)} source row(s) do not provide the selected measure; those values "
            "are shown as unavailable rather than zero."
        )

    if stage == "STOCK":
        stock_lines, stock_warnings = build_stock_lines(
            db,
            location_code=location_code,
            period=period,
            policy=policy,
            mappings=mappings,
            classified_rows=classified_rows,
            measures=measures,
            product_name=product_name,
        )
        result.lines.extend(stock_lines)
        result.warnings.extend(stock_warnings)

    if "TANK_LEDGER" in families and stage != "STOCK":
        result.missing_ledger_tickets = collect_missing_ledger_tickets(
            db,
            location_code,
            period.start_date,
            period.end_inclusive,
        )
        result.coverage_gaps["missing_ledger_tickets"] = result.missing_ledger_tickets
        if result.missing_ledger_tickets:
            result.warnings.append(
                f"{len(result.missing_ledger_tickets)} approved tank gauging ticket(s) have no active "
                "ledger row. Their quantities are missing evidence, not zero."
            )

    # Auto-classification advisory: show why receipts are not production.
    if any(line["metric"] == "OTHER_RECEIPT" for line in result.lines) and not mappings:
        result.warnings.append(
            "Receipt-category operations are captured as 'Other Receipt'. If receipts at this location "
            "are production, create an explicit source mapping for each receipt operation code."
        )

    # Evidence rows for the period (including excluded/comparison rows for audit).
    period_keys = {row.source_key for row in period_evidence}
    result.evidence = [
        _evidence_payload(classified.row, classified)
        for classified in classified_rows
        if classified.row.source_key in period_keys
    ]

    # Due date / sign-off timeline (owner decision: days from ticket saved date).
    ticket_dates = [
        row.ticket_created_at
        for row in period_evidence
        if row.ticket_created_at is not None
    ]
    if ticket_dates:
        latest_ticket = max(ticket_dates)
        days = int(policy.sign_off_timeline_days) if policy else 60
        if isinstance(latest_ticket, datetime):
            result.due_date = latest_ticket.date() + timedelta(days=days)
        else:
            result.due_date = latest_ticket + timedelta(days=days)
        result.overdue = date.today() > result.due_date

    # Coverage status + totals.
    movement_lines = [line for line in result.lines if line["metric"] != "STOCK"]
    stock_lines = [line for line in result.lines if line["metric"].startswith("STOCK")]
    unavailable = [line for line in result.lines if line["captured_available"] == "No"]
    partial = [line for line in result.lines if line["coverage_status"] == COVERAGE_PARTIAL]
    if not result.lines:
        result.coverage_status = COVERAGE_UNAVAILABLE
    elif unavailable or partial:
        result.coverage_status = COVERAGE_PARTIAL
    else:
        result.coverage_status = COVERAGE_COMPLETE

    totals: dict[str, dict] = {}
    for line in movement_lines:
        key = f"{line['metric']}|{line['measure_code']}"
        bucket = totals.setdefault(
            key,
            {
                "metric": line["metric"],
                "measure_code": line["measure_code"],
                "captured_quantity": 0.0,
                "available": True,
            },
        )
        if line["captured_available"] != "Yes" or line["captured_quantity"] is None:
            bucket["available"] = False
        else:
            bucket["captured_quantity"] = round(
                bucket["captured_quantity"] + float(line["captured_quantity"]), 6
            )
    for key, bucket in totals.items():
        if not bucket["available"]:
            bucket["captured_quantity"] = None
    result.totals = {
        "movements": totals,
        "stock": {
            "assets_expected": len({line["asset_code"] for line in stock_lines}),
            "assets_complete": len(
                {
                    line["asset_code"]
                    for line in stock_lines
                    if line["metric"] == "STOCK_CLOSING" and line["captured_available"] == "Yes"
                }
            ),
            "complete": all(line["captured_available"] == "Yes" for line in stock_lines)
            if stock_lines
            else False,
        },
    }

    result.fingerprint = compute_preview_fingerprint(result)

    # Existing effective sign-offs in this window (workflow module fills details).
    try:
        from app.services.reconciliation_workflow import find_overlapping_coverage

        result.overlaps = find_overlapping_coverage(
            db,
            location_code=location_code,
            stage=stage,
            period=period,
            measures=measures,
        )
    except Exception:  # pragma: no cover - resolver must never break a preview
        result.overlaps = []
    if result.overlaps:
        result.warnings.append(
            f"{len(result.overlaps)} signed-off interval(s) already cover part of this period. "
            "Sign-off requires an explicit replacement/supersession by an authorized user."
        )

    return result


def compute_preview_fingerprint(result: PreviewResult) -> str:
    evidence_fingerprints = sorted(
        [
            {
                "key": item["source_key"],
                "fingerprint": item["fingerprint"],
                "inclusion": item["inclusion"],
                "measure_code": item["measure_code"],
                "role": item["role"],
            }
            for item in result.evidence
        ],
        key=lambda item: item["key"],
    )
    stock_fingerprints = sorted(
        {
            (c.row.source_key, c.row.fingerprint)
            for c in result.classified
            if c.row.stock_measures and any(v is not None for v in c.row.stock_measures.values())
        }
    )
    payload = {
        "location": normalized_key(result.location_code),
        "stage": result.stage,
        "period": [result.period.start_date.isoformat(), result.period.end_exclusive.isoformat()],
        "measures": result.measures,
        "policy": result.policy_data,
        "evidence": evidence_fingerprints,
        "stock": [list(item) for item in stock_fingerprints],
        "water": [row.get("fingerprint") for row in result.water_drains],
        "conflicts": result.duplicate_conflicts,
        "lines": [
            {
                "key": line["line_key"],
                "captured": line["captured_quantity"],
                "available": line["captured_available"],
                "status": line["coverage_status"],
            }
            for line in result.lines
        ],
    }
    return row_fingerprint("reconciliation-preview", _canonicalize(payload))


def _canonicalize(value):
    """Return a type-stable copy of ``value`` for hashing.

    A policy read before a flush can report ``1000`` (int) while the same column
    read back from the database reports ``1000.0`` (float). JSON treats those as
    different text, which would make an unchanged source set look stale. Numbers
    are therefore normalised, dict keys are sorted and tuples become lists.
    """
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    if isinstance(value, dict):
        return {str(key): _canonicalize(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, set):
        return sorted((_canonicalize(item) for item in value), key=str)
    if isinstance(value, (list, tuple)):
        return [_canonicalize(item) for item in value]
    return value


# ---------------------------------------------------------------------------
# Stock boundary selection (owner decisions, 2026-12-09)
# ---------------------------------------------------------------------------

def _stock_value(row: SourceRow, measure_code: str) -> float | None:
    return measure_from_mapping(row, measure_code, stock=True)


def _is_closing_row(row: SourceRow) -> bool:
    category = str(row.category or "").upper()
    code = normalize_operation_code(row.operation_code)
    return "CLOSING" in category or "CLOSING" in code or "CLOSE" in code


def _is_opening_row(row: SourceRow) -> bool:
    category = str(row.category or "").upper()
    code = normalize_operation_code(row.operation_code)
    return "OPENING" in category or "OPENING" in code or "OPEN" in code


def _stock_candidate(row: SourceRow, measure_code: str) -> dict | None:
    value = _stock_value(row, measure_code)
    if value is None:
        return None
    return {
        "source_key": row.source_key,
        "source_family": row.source_family,
        "transaction_id": row.transaction_id,
        "ledger_id": row.ledger_id,
        "ticket_number": row.ticket_number,
        "accounting_date": row.accounting_date,
        "operation_datetime": row.operation_datetime,
        "asset_code": row.asset_code,
        "operation_code": row.operation_code,
        "operation_label": row.operation_label,
        "category": row.category,
        "value": value,
        "is_closing": _is_closing_row(row),
        "is_opening": _is_opening_row(row),
        "fingerprint": row.fingerprint,
    }


def _latest(candidates: list[dict]) -> dict | None:
    if not candidates:
        return None
    return sorted(
        candidates,
        key=lambda item: (
            item["operation_datetime"] or datetime.min,
            str(item["source_key"]),
        ),
    )[-1]


def select_stock_boundary(
    candidates: list[dict],
    boundary: date,
    *,
    kind: str,
    allow_non_closing_fallback: bool,
    allow_carry_forward: bool,
    allow_first_day_opening: bool,
    period_start: date | None = None,
) -> dict:
    """Choose an opening or closing boundary value for one asset/measure.

    ``kind`` is ``OPENING`` (strictly before the start boundary) or ``CLOSING``
    (on or before the end boundary). Returns a dict with ``value``, ``status``
    and the selected source so the UI can show exactly which ticket was used.
    """
    before = [
        c
        for c in candidates
        if c["accounting_date"] is not None and c["accounting_date"] < boundary
    ]
    on_or_before = [
        c
        for c in candidates
        if c["accounting_date"] is not None and c["accounting_date"] <= boundary
    ]

    if kind == "OPENING":
        if period_start is not None and allow_first_day_opening:
            explicit_same_day = [
                c
                for c in candidates
                if c["accounting_date"] == period_start and c["is_opening"]
            ]
            selected = _latest(explicit_same_day)
            if selected is not None:
                prior = _latest([c for c in before if c["is_closing"]])
                return {
                    "value": selected["value"],
                    "status": COVERAGE_FIRST_DAY_OVERRIDE,
                    "selected": selected,
                    "comparison": prior,
                    "note": (
                        "First-day explicit opening used instead of the prior closing. "
                        "Compare the variance with the prior closing."
                        if prior
                        else "First-day explicit opening used; no prior closing existed."
                    ),
                }

    pool = before if kind == "OPENING" else on_or_before
    closing_pool = [c for c in pool if c["is_closing"]]
    selected = _latest(closing_pool)
    if selected is not None:
        in_period = (
            kind == "CLOSING"
            and period_start is not None
            and selected["accounting_date"] >= period_start
        )
        status = COVERAGE_COMPLETE
        note = None
        if kind == "CLOSING" and not in_period and selected["accounting_date"] < period_start:
            if not allow_carry_forward:
                return {
                    "value": None,
                    "status": COVERAGE_UNAVAILABLE,
                    "selected": None,
                    "comparison": selected,
                    "note": "No closing stock inside the period and carry-forward is disabled.",
                }
            status = COVERAGE_CARRIED
            note = (
                f"Carried forward from {selected['accounting_date'].isoformat()} "
                f"(older than the period start)."
            )
        return {"value": selected["value"], "status": status, "selected": selected, "comparison": None, "note": note}

    if allow_non_closing_fallback:
        fallback = _latest(pool)
        if fallback is not None:
            return {
                "value": fallback["value"],
                "status": COVERAGE_FALLBACK,
                "selected": fallback,
                "comparison": None,
                "note": "No closing-category gauging found; latest non-closing gauging used (marked).",
            }

    return {
        "value": None,
        "status": COVERAGE_UNAVAILABLE,
        "selected": None,
        "comparison": None,
        "note": "No eligible stock snapshot found for this asset/measure.",
    }


def build_stock_lines(
    db: Session,
    *,
    location_code: str,
    period: AccountingPeriod,
    policy: ReconciliationPolicy | None,
    mappings: list[ReconciliationSourceMapping],
    classified_rows: list[ClassifiedRow],
    measures: list[str],
    product_name: str | None = None,
) -> tuple[list[dict], list[str]]:
    warnings: list[str] = []
    allow_fallback = yes(policy.stock_allow_non_closing_fallback) if policy else True
    allow_carry = yes(policy.stock_allow_carry_forward) if policy else True
    allow_first_day = yes(policy.stock_allow_first_day_opening_override) if policy else True

    product_filter = normalized_key(product_name)

    # Candidates per (asset, product, measure).
    buckets: dict[tuple[str, str, str], list[dict]] = {}
    expected_assets: set[str] = set()
    for mapping in mappings:
        if normalize_text(mapping.accounting_role).upper() == "STOCK_SNAPSHOT" and normalize_text(
            mapping.asset_code
        ):
            expected_assets.add(normalize_text(mapping.asset_code))

    for classified in classified_rows:
        row = classified.row
        if row.source_family not in STOCK_FAMILIES:
            continue
        if product_filter and normalized_key(classified.product_name) != product_filter:
            continue
        stock_present = any(v is not None for v in row.stock_measures.values()) or row.stock_water is not None
        if not stock_present:
            continue
        asset = normalize_text(row.asset_code) or normalize_text(row.stream_name)
        if not asset:
            continue
        expected_assets.add(asset)
        for measure_code in measures:
            candidate = _stock_candidate(row, measure_code)
            if candidate is None:
                continue
            buckets.setdefault((asset, classified.product_name, measure_code), []).append(candidate)

    lines: list[dict] = []
    for (asset, product, measure_code), candidates in sorted(buckets.items()):
        closing = select_stock_boundary(
            candidates,
            period.end_inclusive,
            kind="CLOSING",
            allow_non_closing_fallback=allow_fallback,
            allow_carry_forward=allow_carry,
            allow_first_day_opening=allow_first_day,
            period_start=period.start_date,
        )
        opening = select_stock_boundary(
            candidates,
            period.start_date,
            kind="OPENING",
            allow_non_closing_fallback=allow_fallback,
            allow_carry_forward=allow_carry,
            allow_first_day_opening=allow_first_day,
            period_start=period.start_date,
        )

        for metric, result in (("STOCK_OPENING", opening), ("STOCK_CLOSING", closing)):
            selected = result.get("selected")
            comparison = result.get("comparison")
            variance = None
            if result["status"] == COVERAGE_FIRST_DAY_OVERRIDE and comparison and result["value"] is not None:
                variance = round(result["value"] - comparison["value"], 6)
                warnings.append(
                    f"{asset}: first-day explicit opening differs from the prior closing by {variance} {measure_code}."
                )
            if result["value"] is None:
                warnings.append(
                    f"{asset}: no {metric.replace('STOCK_', '').lower()} stock evidence for {measure_code} — "
                    "the location total is incomplete (not zero)."
                )
            lines.append(
                {
                    "line_key": f"{asset}|{product}|{metric}|{measure_code}|{period.start_date.isoformat() if metric == 'STOCK_OPENING' else period.end_exclusive.isoformat()}",
                    "accounting_leaf": asset,
                    "asset_code": asset,
                    "product_name": product,
                    "metric": metric,
                    "measure_code": measure_code,
                    "boundary_date": (period.start_date if metric == "STOCK_OPENING" else period.end_exclusive),
                    "captured_quantity": result["value"],
                    "captured_available": "Yes" if result["value"] is not None else "No",
                    "coverage_status": result["status"],
                    "is_provisional": "No" if result["value"] is not None and result["status"] == COVERAGE_COMPLETE else "Yes",
                    "source_count": 1 if selected else 0,
                    "unavailable_count": 0 if selected else 1,
                    "reason": result.get("note"),
                    "selected_source": selected,
                    "comparison_source": comparison,
                    "first_day_variance": variance,
                    "source_keys": [selected["source_key"]] if selected else [],
                }
            )

    # Expected assets with no evidence at all: surface the gap as an explicit
    # unavailable line (never as a zero stock value).
    for asset in sorted(expected_assets):
        covered_close = {
            line["measure_code"]
            for line in lines
            if line["metric"] == "STOCK_CLOSING" and line["asset_code"] == asset
        }
        covered_open = {
            line["measure_code"]
            for line in lines
            if line["metric"] == "STOCK_OPENING" and line["asset_code"] == asset
        }
        for measure_code in measures:
            for metric, covered, boundary in (
                ("STOCK_OPENING", covered_open, period.start_date),
                ("STOCK_CLOSING", covered_close, period.end_exclusive),
            ):
                if measure_code in covered:
                    continue
                lines.append(
                    {
                        "line_key": f"{asset}||{metric}|{measure_code}|{boundary.isoformat()}",
                        "accounting_leaf": asset,
                        "asset_code": asset,
                        "product_name": "",
                        "metric": metric,
                        "measure_code": measure_code,
                        "boundary_date": boundary,
                        "captured_quantity": None,
                        "captured_available": "No",
                        "coverage_status": COVERAGE_UNAVAILABLE,
                        "is_provisional": "Yes",
                        "source_count": 0,
                        "unavailable_count": 1,
                        "reason": "Expected stock asset has no eligible stock snapshot",
                        "selected_source": None,
                        "comparison_source": None,
                        "source_keys": [],
                    }
                )
        covered = covered_close
        missing = [measure_code for measure_code in measures if measure_code not in covered]
        if missing:
            warnings.append(
                f"{asset}: expected stock asset has no closing evidence for {', '.join(missing)}."
            )

    return lines, warnings
