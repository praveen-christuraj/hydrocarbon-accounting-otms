"""Production, Dispatch and Stock reconciliation API.

The router is additive: it never modifies an operation ticket, payload, ledger
row or existing report. Sign-off writes only reconciliation tables.
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user_from_token
from app.dependencies.permissions import (
    ensure_location_in_user_scope,
    require_user_permission,
    user_has_permission,
)
from app.models import (
    Location,
    OperationTemplate,
    OperationType,
    Product,
    ReconciliationCoverage,
    ReconciliationDecision,
    ReconciliationEvidence,
    ReconciliationLine,
    ReconciliationPolicy,
    ReconciliationRun,
    ReconciliationSourceMapping,
    TankOperation,
    User,
)
from app.schemas import (
    ReconciliationLinesUpdateRequest,
    ReconciliationPolicyCreate,
    ReconciliationPolicyUpdate,
    ReconciliationPreviewRequest,
    ReconciliationRunActionRequest,
    ReconciliationRunCreate,
)
from app.services.reconciliation_periods import PeriodError, resolve_period
from app.services.reconciliation_service import (
    ACCOUNTING_ROLES,
    MAPPING_MODES,
    MEASURE_CODES,
    MOVEMENT_ROLES,
    STAGES,
    ReconciliationError,
    active_mappings,
    build_mapping_key,
    build_preview,
    decimal_string,
    normalize_text,
    normalized_key,
    policy_snapshot,
    resolve_policy,
)
from app.services.reconciliation_sources import FAMILY_LABELS, SUPPORTED_FAMILIES
from app.services.reconciliation_water import collect_water_drains
from app.services.reconciliation_workflow import (
    build_coverage_matrix,
    create_run,
    find_overlapping_coverage,
    reject_run,
    resolve_accounting_values,
    sign_off_run,
    submit_run,
    supersede_and_sign_off,
    update_run_lines,
    withdraw_run,
)
from app.utils.helpers import clean_optional_text

router = APIRouter(prefix="/reconciliations", tags=["Reconciliation"])

VALID_AUTHORITIES = ("AUTHORITATIVE", "COMPARISON")
STOCK_MEASURES = ("NSV_BBL", "GSV_BBL", "LT", "MT", "WATER_OBSERVED_BBL")


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------

def serialize_mapping(mapping: ReconciliationSourceMapping) -> dict:
    return {
        "id": mapping.id,
        "policy_id": mapping.policy_id,
        "location_code": mapping.location_code,
        "stage": mapping.stage,
        "source_family": mapping.source_family,
        "entry_layout_type": mapping.entry_layout_type,
        "operation_type_code": mapping.operation_type_code,
        "tank_operation_code": mapping.tank_operation_code,
        "asset_code": mapping.asset_code,
        "asset_type_code": mapping.asset_type_code,
        "stream_name": mapping.stream_name,
        "product_name": mapping.product_name,
        "accounting_role": mapping.accounting_role,
        "measure_code": mapping.measure_code,
        "measurement_group": mapping.measurement_group,
        "authority": mapping.authority,
        "effective_from": mapping.effective_from,
        "effective_to": mapping.effective_to,
        "status": mapping.status,
        "remarks": mapping.remarks,
        "created_at": mapping.created_at,
        "updated_at": mapping.updated_at,
    }


def serialize_policy(policy: ReconciliationPolicy, mappings: list[ReconciliationSourceMapping] | None = None) -> dict:
    return {
        "id": policy.id,
        "location_code": policy.location_code,
        "policy_name": policy.policy_name,
        "effective_from": policy.effective_from,
        "effective_to": policy.effective_to,
        "sign_off_timeline_days": policy.sign_off_timeline_days,
        "stock_allow_non_closing_fallback": policy.stock_allow_non_closing_fallback,
        "stock_allow_carry_forward": policy.stock_allow_carry_forward,
        "stock_allow_first_day_opening_override": policy.stock_allow_first_day_opening_override,
        "water_include_in_book_closing": policy.water_include_in_book_closing,
        # Water density is fixed at 1000 kg/m3 (owner decision 2026-12-09).
        "water_density_kg_m3": 1000.0,
        "mapping_mode": policy.mapping_mode,
        "enforce_maker_checker": policy.enforce_maker_checker,
        "allow_daily_under_aggregate": policy.allow_daily_under_aggregate,
        "accounting_mode_enabled": policy.accounting_mode_enabled,
        "version": policy.version,
        "status": policy.status,
        "remarks": policy.remarks,
        "created_by": policy.created_by,
        "updated_by": policy.updated_by,
        "created_at": policy.created_at,
        "updated_at": policy.updated_at,
        "mappings": [serialize_mapping(row) for row in (mappings or [])],
    }


def serialize_line(line: ReconciliationLine) -> dict:
    return {
        "id": line.id,
        "run_id": line.run_id,
        "location_code": line.location_code,
        "stage": line.stage,
        "accounting_leaf": line.accounting_leaf,
        "product_name": line.product_name,
        "metric": line.metric,
        "measure_code": line.measure_code,
        "asset_code": line.asset_code,
        "boundary_date": line.boundary_date,
        "captured_quantity": decimal_string(line.captured_quantity),
        "captured_available": line.captured_available,
        "decision": line.decision,
        "entered_quantity": decimal_string(line.entered_quantity),
        "final_quantity": decimal_string(line.final_quantity),
        "variance_quantity": decimal_string(line.variance_quantity),
        "coverage_status": line.coverage_status,
        "is_provisional": line.is_provisional,
        "reason": line.reason,
        "source_summary": line.source_summary,
    }


def serialize_run(run: ReconciliationRun, *, include_detail: bool = False) -> dict:
    payload = {
        "id": run.id,
        "run_number": run.run_number,
        "location_code": run.location_code,
        "stage": run.stage,
        "period_type": run.period_type,
        "period_start": run.period_start,
        "period_end_exclusive": run.period_end,
        "period_end_inclusive": run.period_end,
        "period_label": run.period_label,
        "policy_id": run.policy_id,
        "policy_version": run.policy_version,
        "status": run.status,
        "revision": run.revision,
        "coverage_status": run.coverage_status,
        "is_stale": run.is_stale,
        "stale_reason": run.stale_reason,
        "due_date": run.due_date,
        "overdue": run.overdue,
        "created_by": run.created_by,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "submitted_by_display": run.submitted_by_display,
        "submitted_at": run.submitted_at,
        "signed_off_by_display": run.signed_off_by_display,
        "signed_off_at": run.signed_off_at,
        "rejected_by_display": run.rejected_by_display,
        "rejected_at": run.rejected_at,
        "withdrawn_by_display": run.withdrawn_by_display,
        "withdrawn_at": run.withdrawn_at,
        "replaces_run_id": run.replaces_run_id,
        "superseded_by_run_id": run.superseded_by_run_id,
        "comments": run.comments,
        "measures": run.measures,
        "asset_code": run.asset_code,
        "product_name": run.product_name,
        "scope_snapshot": run.scope_snapshot,
        "policy_snapshot": run.policy_snapshot,
        "captured_fingerprint": run.captured_fingerprint,
        "current_fingerprint": run.current_fingerprint,
    }
    # Inclusive display date (half-open interval end minus one day).
    from datetime import timedelta

    payload["period_end_inclusive"] = run.period_end - timedelta(days=1)
    return payload


def _run_detail(db: Session, run: ReconciliationRun) -> dict:
    from datetime import timedelta

    lines = (
        db.query(ReconciliationLine)
        .filter(ReconciliationLine.run_id == run.id)
        .order_by(ReconciliationLine.id.asc())
        .all()
    )
    evidence = (
        db.query(ReconciliationEvidence)
        .filter(ReconciliationEvidence.run_id == run.id)
        .order_by(ReconciliationEvidence.id.asc())
        .all()
    )
    decisions = (
        db.query(ReconciliationDecision)
        .filter(ReconciliationDecision.run_id == run.id)
        .order_by(ReconciliationDecision.id.asc())
        .all()
    )
    detail = serialize_run(run)
    detail["period_end_inclusive"] = run.period_end - timedelta(days=1)
    detail["lines"] = [serialize_line(line) for line in lines]
    detail["evidence"] = [
        {
            "id": row.id,
            "line_id": row.line_id,
            "source_family": row.source_family,
            "source_key": row.source_key,
            "transaction_id": row.transaction_id,
            "ledger_id": row.ledger_id,
            "accounting_date": row.accounting_date,
            "operation_datetime": row.operation_datetime,
            "asset_code": row.asset_code,
            "stream_name": row.stream_name,
            "product_name": row.product_name,
            "accounting_role": row.accounting_role,
            "measure_code": row.measure_code,
            "quantity": decimal_string(row.quantity),
            "inclusion": row.inclusion,
            "reason": row.reason,
            "source_fingerprint": row.source_fingerprint,
            "details": row.details,
        }
        for row in evidence
    ]
    detail["history"] = [
        {
            "id": row.id,
            "action": row.action,
            "actor_display": row.actor_display,
            "acted_at": row.acted_at,
            "old_status": row.old_status,
            "new_status": row.new_status,
            "reason": row.reason,
            "details": row.details,
        }
        for row in decisions
    ]
    return detail


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _http_error(error: ReconciliationError) -> HTTPException:
    status = 400
    if error.code in ("policy_not_found", "line_not_found", "not_found"):
        status = 404
    elif error.code in (
        "overlap_conflict",
        "duplicate_measurement",
        "stale_fingerprint",
        "invalid_transition",
        "not_editable",
        "policy_overlap",
        "policy_in_use",
    ):
        status = 409
    elif error.code in ("permission", "maker_checker"):
        status = 403
    return HTTPException(
        status_code=status,
        detail={"message": str(error), "code": error.code, "details": error.details},
    )


def _location_or_400(location_code: str | None) -> str:
    code = clean_optional_text(location_code)
    if not code:
        raise HTTPException(status_code=400, detail="Location is required")
    return code


def _ensure_location_exists(db: Session, location_code: str) -> None:
    exists = db.query(Location.id).filter(Location.location_code.ilike(location_code)).first()
    if not exists:
        raise HTTPException(status_code=400, detail="Location not found")


def _validate_stage(stage: str) -> str:
    code = normalize_text(stage).upper()
    if code not in STAGES:
        raise HTTPException(status_code=400, detail=f"Stage must be one of {', '.join(STAGES)}")
    return code


def _validate_mapping_input(db: Session, location_code: str, payload) -> dict:
    stage = _validate_stage(payload.stage)
    family = normalize_text(payload.source_family).upper()
    if family not in SUPPORTED_FAMILIES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported source family '{payload.source_family}'. Supported: {', '.join(SUPPORTED_FAMILIES)}",
        )
    role = normalize_text(payload.accounting_role).upper()
    if role not in ACCOUNTING_ROLES:
        raise HTTPException(
            status_code=400,
            detail=f"Accounting role must be one of {', '.join(ACCOUNTING_ROLES)}",
        )
    measure = normalize_text(payload.measure_code).upper() or "NSV_BBL"
    if measure not in MEASURE_CODES:
        raise HTTPException(status_code=400, detail=f"Measure must be one of {', '.join(MEASURE_CODES)}")
    authority = normalize_text(payload.authority).upper() or "AUTHORITATIVE"
    if authority not in VALID_AUTHORITIES:
        raise HTTPException(status_code=400, detail="Authority must be AUTHORITATIVE or COMPARISON")
    if role == "DRAIN_WATER" and measure != "WATER_OBSERVED_BBL":
        raise HTTPException(
            status_code=400,
            detail="Draining water must use the WATER_OBSERVED_BBL measure (water is not NSV/GSV)",
        )
    if role == "STOCK_SNAPSHOT" and measure not in STOCK_MEASURES:
        raise HTTPException(status_code=400, detail="Stock snapshots require a stock measure")
    if role in MOVEMENT_ROLES and role != "DRAIN_WATER" and measure == "WATER_OBSERVED_BBL":
        raise HTTPException(
            status_code=400,
            detail="Hydrocarbon movement roles cannot use the water measure",
        )
    if stage == "STOCK" and role != "STOCK_SNAPSHOT":
        raise HTTPException(
            status_code=400, detail="The Stock stage mapping must use the STOCK_SNAPSHOT role"
        )
    if stage != "STOCK" and role == "STOCK_SNAPSHOT":
        raise HTTPException(
            status_code=400, detail="STOCK_SNAPSHOT can only be configured on the Stock stage"
        )
    if payload.effective_from and payload.effective_to and payload.effective_to < payload.effective_from:
        raise HTTPException(status_code=400, detail="Mapping effective-to cannot be before effective-from")

    if payload.operation_type_code:
        found = (
            db.query(OperationType.id)
            .filter(OperationType.operation_type_code.ilike(normalize_text(payload.operation_type_code)))
            .first()
        )
        if not found:
            raise HTTPException(status_code=400, detail="Operation type not found")
    if payload.entry_layout_type:
        found = (
            db.query(OperationTemplate.id)
            .filter(OperationTemplate.entry_layout_type == normalize_text(payload.entry_layout_type))
            .first()
        )
        if not found:
            raise HTTPException(status_code=400, detail="Operation layout not found")

    mapping_key = build_mapping_key(
        stage=stage,
        source_family=family,
        entry_layout_type=payload.entry_layout_type,
        operation_type_code=payload.operation_type_code,
        tank_operation_code=payload.tank_operation_code,
        asset_code=payload.asset_code,
        asset_type_code=payload.asset_type_code,
        stream_name=payload.stream_name,
        product_name=payload.product_name,
        accounting_role=role,
        measure_code=measure,
    )
    return {
        "stage": stage,
        "source_family": family,
        "entry_layout_type": clean_optional_text(payload.entry_layout_type),
        "operation_type_code": clean_optional_text(payload.operation_type_code),
        "tank_operation_code": clean_optional_text(payload.tank_operation_code),
        "asset_code": clean_optional_text(payload.asset_code),
        "asset_type_code": clean_optional_text(payload.asset_type_code),
        "stream_name": clean_optional_text(payload.stream_name),
        "product_name": clean_optional_text(payload.product_name),
        "accounting_role": role,
        "measure_code": measure,
        "measurement_group": clean_optional_text(payload.measurement_group),
        "authority": authority,
        "effective_from": payload.effective_from,
        "effective_to": payload.effective_to,
        "status": payload.status or "Active",
        "remarks": clean_optional_text(payload.remarks),
        "mapping_key": mapping_key,
    }


def _replace_mappings(db: Session, policy: ReconciliationPolicy, mapping_inputs, current_user: User) -> None:
    db.query(ReconciliationSourceMapping).filter(
        ReconciliationSourceMapping.policy_id == policy.id
    ).delete(synchronize_session=False)
    seen_keys: set[str] = set()
    for payload in mapping_inputs:
        values = _validate_mapping_input(db, policy.location_code, payload)
        if values["mapping_key"] in seen_keys:
            raise HTTPException(
                status_code=400,
                detail="Two source mappings select exactly the same source and role/measure",
            )
        seen_keys.add(values["mapping_key"])
        db.add(
            ReconciliationSourceMapping(
                policy_id=policy.id,
                location_code=policy.location_code,
                created_by=getattr(current_user, "username", None),
                updated_by=getattr(current_user, "username", None),
                **values,
            )
        )


# ---------------------------------------------------------------------------
# Reference data and policies
# ---------------------------------------------------------------------------

@router.get("/reference-data")
def get_reference_data(
    location_code: str | None = None,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Reconciliation", db)
    code = clean_optional_text(location_code)
    if code:
        ensure_location_in_user_scope(current_user, db, code, "Location")

    tank_operations = []
    if code:
        tank_operations = [
            {
                "operation_code": row.operation_code,
                "operation_label": row.operation_label,
                "operation_category": row.operation_category,
                "operation_sign": row.operation_sign,
            }
            for row in db.query(TankOperation)
            .filter(TankOperation.location_code.ilike(code), TankOperation.status == "Active")
            .order_by(TankOperation.sort_order.asc(), TankOperation.operation_code.asc())
            .all()
        ]

    products = [
        {
            "product_code": row.product_code,
            "product_name": row.product_name,
            "product_category": row.product_category,
            "status": row.status,
        }
        for row in db.query(Product).filter(Product.status == "Active").order_by(Product.product_name.asc()).all()
    ]

    policies = []
    if code:
        policies = [
            serialize_policy(policy, active_mappings(db, policy.id))
            for policy in db.query(ReconciliationPolicy)
            .filter(ReconciliationPolicy.location_code.ilike(code))
            .order_by(ReconciliationPolicy.effective_from.desc(), ReconciliationPolicy.id.desc())
            .all()
        ]

    return {
        "stages": list(STAGES),
        "accounting_roles": list(ACCOUNTING_ROLES),
        "measures": list(MEASURE_CODES),
        "authorities": list(VALID_AUTHORITIES),
        "mapping_modes": list(MAPPING_MODES),
        "source_families": [
            {"value": family, "label": FAMILY_LABELS.get(family, family)}
            for family in SUPPORTED_FAMILIES
        ],
        "operation_types": [
            {
                "operation_type_code": row.operation_type_code,
                "operation_type_name": row.operation_type_name,
                "operation_category": row.operation_category,
            }
            for row in db.query(OperationType).filter(OperationType.status == "Active").all()
        ],
        "entry_layouts": sorted_expressions(db),
        "tank_operations": tank_operations,
        "products": products,
        "policies": policies,
        "water_density_kg_m3": 1000.0,
    }


def sorted_expressions(db: Session) -> list[str]:
    rows = db.query(OperationTemplate.entry_layout_type).distinct().all()
    return sorted({str(row[0]).strip() for row in rows if row[0]})


@router.get("/policies")
def list_policies(
    location_code: str | None = None,
    status: str | None = None,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Reconciliation Policy", db)
    query = db.query(ReconciliationPolicy)
    if location_code:
        ensure_location_in_user_scope(current_user, db, location_code, "Location")
        query = query.filter(ReconciliationPolicy.location_code.ilike(location_code.strip()))
    if status:
        query = query.filter(ReconciliationPolicy.status == status)
    policies = query.order_by(
        ReconciliationPolicy.location_code.asc(),
        ReconciliationPolicy.effective_from.desc(),
        ReconciliationPolicy.id.desc(),
    ).all()
    return [serialize_policy(policy, active_mappings(db, policy.id)) for policy in policies]


@router.post("/policies", status_code=201)
def create_policy(
    payload: ReconciliationPolicyCreate,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Create Reconciliation Policy", db)
    location_code = _location_or_400(payload.location_code)
    ensure_location_in_user_scope(current_user, db, location_code, "Location")
    _ensure_location_exists(db, location_code)

    if payload.effective_to and payload.effective_to < payload.effective_from:
        raise HTTPException(status_code=400, detail="Effective-to cannot be before effective-from")
    if payload.mapping_mode not in MAPPING_MODES:
        raise HTTPException(status_code=400, detail=f"Mapping mode must be one of {', '.join(MAPPING_MODES)}")
    if payload.status == "Active":
        try:
            _ensure_no_policy_overlap(db, location_code, payload.effective_from, payload.effective_to)
        except ReconciliationError as error:
            raise _http_error(error)

    policy = ReconciliationPolicy(
        location_code=location_code,
        policy_name=clean_optional_text(payload.policy_name) or "Default Policy",
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
        sign_off_timeline_days=payload.sign_off_timeline_days,
        stock_allow_non_closing_fallback=payload.stock_allow_non_closing_fallback,
        stock_allow_carry_forward=payload.stock_allow_carry_forward,
        stock_allow_first_day_opening_override=payload.stock_allow_first_day_opening_override,
        water_include_in_book_closing=payload.water_include_in_book_closing,
        # Owner decision: water density is fixed at 1000 kg/m3.
        water_density_kg_m3=1000.0,
        mapping_mode=payload.mapping_mode,
        enforce_maker_checker=payload.enforce_maker_checker,
        allow_daily_under_aggregate=payload.allow_daily_under_aggregate,
        accounting_mode_enabled=payload.accounting_mode_enabled,
        version=1,
        status=payload.status,
        remarks=clean_optional_text(payload.remarks),
        created_by=getattr(current_user, "username", None),
        updated_by=getattr(current_user, "username", None),
    )
    db.add(policy)
    db.flush()
    _replace_mappings(db, policy, payload.mappings, current_user)

    from app.services.audit_service import create_audit_log

    create_audit_log(
        db=db,
        module_name="Reconciliation Configuration",
        action="Create Reconciliation Policy",
        current_user=current_user,
        entity_type="ReconciliationPolicy",
        entity_id=policy.id,
        entity_label=f"{policy.location_code} · {policy.policy_name}",
        request_path=str(request.url.path),
        details={
            "policy": serialize_policy(policy),
            "mapping_count": len(payload.mappings),
        },
    )
    db.commit()
    db.refresh(policy)
    return serialize_policy(policy, active_mappings(db, policy.id))


def _ensure_no_policy_overlap(
    db: Session,
    location_code: str,
    effective_from: date,
    effective_to: date | None,
    *,
    exclude_id: int | None = None,
) -> None:
    end = effective_to or date.max
    query = db.query(ReconciliationPolicy).filter(
        ReconciliationPolicy.location_code.ilike(location_code),
        ReconciliationPolicy.status == "Active",
    )
    if exclude_id is not None:
        query = query.filter(ReconciliationPolicy.id != exclude_id)
    for existing in query.all():
        existing_start = existing.effective_from or date.min
        existing_end = existing.effective_to or date.max
        if existing_start <= end and effective_from <= existing_end:
            raise ReconciliationError(
                f"Policy '{existing.policy_name}' already covers this effective range for the location. "
                "Adjust the effective dates or deactivate the other policy.",
                code="policy_overlap",
                details={"existing_policy_id": existing.id},
            )


@router.put("/policies/{policy_id}")
def update_policy(
    policy_id: int,
    payload: ReconciliationPolicyUpdate,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Edit Reconciliation Policy", db)
    policy = db.query(ReconciliationPolicy).filter(ReconciliationPolicy.id == policy_id).first()
    if policy is None:
        raise HTTPException(status_code=404, detail="Reconciliation policy not found")
    ensure_location_in_user_scope(current_user, db, policy.location_code, "Location")

    changes = payload.model_dump(exclude_unset=True)
    effective_from = changes.get("effective_from", policy.effective_from)
    effective_to = changes.get("effective_to", policy.effective_to)
    if effective_to and effective_from and effective_to < effective_from:
        raise HTTPException(status_code=400, detail="Effective-to cannot be before effective-from")
    if changes.get("status", policy.status) == "Active":
        try:
            _ensure_no_policy_overlap(
                db,
                policy.location_code,
                effective_from,
                effective_to,
                exclude_id=policy.id,
            )
        except ReconciliationError as error:
            raise _http_error(error)
    if changes.get("mapping_mode") and changes["mapping_mode"] not in MAPPING_MODES:
        raise HTTPException(status_code=400, detail=f"Mapping mode must be one of {', '.join(MAPPING_MODES)}")

    before = serialize_policy(policy)
    for field in (
        "policy_name",
        "effective_from",
        "effective_to",
        "sign_off_timeline_days",
        "stock_allow_non_closing_fallback",
        "stock_allow_carry_forward",
        "stock_allow_first_day_opening_override",
        "water_include_in_book_closing",
        "mapping_mode",
        "enforce_maker_checker",
        "allow_daily_under_aggregate",
        "accounting_mode_enabled",
        "status",
        "remarks",
    ):
        if field in changes:
            value = changes[field]
            if isinstance(value, str):
                value = clean_optional_text(value)
            setattr(policy, field, value)
    if payload.increment_version:
        policy.version = int(policy.version or 1) + 1
    policy.updated_by = getattr(current_user, "username", None)
    if payload.mappings is not None:
        _replace_mappings(db, policy, payload.mappings, current_user)

    from app.services.audit_service import create_audit_log

    create_audit_log(
        db=db,
        module_name="Reconciliation Configuration",
        action="Edit Reconciliation Policy",
        current_user=current_user,
        entity_type="ReconciliationPolicy",
        entity_id=policy.id,
        entity_label=f"{policy.location_code} · {policy.policy_name}",
        request_path=str(request.url.path),
        details={"before": before, "after": serialize_policy(policy)},
    )
    db.commit()
    db.refresh(policy)
    return serialize_policy(policy, active_mappings(db, policy.id))


@router.delete("/policies/{policy_id}")
def delete_policy(
    policy_id: int,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Delete Reconciliation Policy", db)
    policy = db.query(ReconciliationPolicy).filter(ReconciliationPolicy.id == policy_id).first()
    if policy is None:
        raise HTTPException(status_code=404, detail="Reconciliation policy not found")
    ensure_location_in_user_scope(current_user, db, policy.location_code, "Location")

    signed = (
        db.query(ReconciliationRun.id)
        .filter(ReconciliationRun.policy_id == policy.id, ReconciliationRun.status != "DRAFT")
        .first()
    )
    if signed:
        raise HTTPException(
            status_code=409,
            detail=(
                "This policy has reconciliation runs and cannot be deleted. Set it to Inactive and "
                "create a new version instead."
            ),
        )

    from app.services.audit_service import create_audit_log

    create_audit_log(
        db=db,
        module_name="Reconciliation Configuration",
        action="Delete Reconciliation Policy",
        current_user=current_user,
        entity_type="ReconciliationPolicy",
        entity_id=policy.id,
        entity_label=f"{policy.location_code} · {policy.policy_name}",
        request_path=str(request.url.path),
        details=serialize_policy(policy),
    )
    db.delete(policy)
    db.commit()
    return {"message": "Reconciliation policy deleted successfully"}


# ---------------------------------------------------------------------------
# Preview / coverage / water
# ---------------------------------------------------------------------------

@router.post("/preview")
def preview_reconciliation(
    payload: ReconciliationPreviewRequest,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Reconciliation", db)
    location_code = _location_or_400(payload.location_code)
    ensure_location_in_user_scope(current_user, db, location_code, "Location")
    try:
        preview = build_preview(
            db,
            location_code=location_code,
            stage=payload.stage,
            period_type=payload.period_type,
            period_start=payload.period_start,
            period_end=payload.period_end,
            policy_id=payload.policy_id,
            asset_code=payload.asset_code,
            product_name=payload.product_name,
            measures=payload.measures,
            source_families=payload.source_families,
        )
    except (ReconciliationError, PeriodError) as error:
        raise HTTPException(status_code=400, detail=str(error))
    return preview.as_dict()


@router.get("/coverage")
def get_coverage(
    location_code: str,
    stage: str,
    period_type: str = "MONTH",
    period_start: date = Query(...),
    period_end: date | None = None,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Reconciliation", db)
    ensure_location_in_user_scope(current_user, db, location_code, "Location")
    stage = _validate_stage(stage)
    try:
        period = resolve_period(period_type, period_start, period_end)
    except PeriodError as error:
        raise HTTPException(status_code=400, detail=str(error))
    overlaps = find_overlapping_coverage(
        db, location_code=location_code, stage=stage, period=period
    )
    return {
        "location_code": location_code,
        "stage": stage,
        "period": period.as_dict(),
        "effective_sign_offs": overlaps,
        "coverage_matrix": build_coverage_matrix(
            db, location_code=location_code, stage=stage, period=period
        ),
    }


@router.get("/water-drains")
def get_water_drains(
    location_code: str,
    date_from: date,
    date_to: date,
    asset_code: str | None = None,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Reconciliation", db)
    ensure_location_in_user_scope(current_user, db, location_code, "Location")
    if date_to < date_from:
        raise HTTPException(status_code=400, detail="Date To cannot be before Date From")

    policy = resolve_policy(db, location_code, on_date=date_from)
    rows, summary, _evidence = collect_water_drains(
        db,
        location_code,
        date_from,
        date_to,
        asset_code=asset_code,
        density_kg_m3=policy.water_density_kg_m3 if policy else 1000.0,
    )
    summary["included_in_hydrocarbon_book_closing"] = bool(
        policy and str(policy.water_include_in_book_closing).strip().casefold() in {"yes", "true", "1"}
    )
    return {
        "location_code": location_code,
        "date_from": date_from,
        "date_to": date_to,
        "rows": rows,
        "summary": summary,
        "policy_water_include_in_book_closing": summary["included_in_hydrocarbon_book_closing"],
    }


@router.get("/accounting-values")
def get_accounting_values(
    location_code: str,
    stage: str,
    period_type: str = "MONTH",
    period_start: date = Query(...),
    period_end: date | None = None,
    measures: str | None = None,
    policy_id: int | None = None,
    asset_code: str | None = None,
    product_name: str | None = None,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Reconciled Accounting Report", db)
    ensure_location_in_user_scope(current_user, db, location_code, "Location")
    stage = _validate_stage(stage)
    measure_list = [item.strip() for item in (measures or "").split(",") if item.strip()] or None
    try:
        return resolve_accounting_values(
            db,
            location_code=location_code,
            stage=stage,
            period_type=period_type,
            period_start=period_start,
            period_end=period_end,
            measures=measure_list,
            policy_id=policy_id,
            asset_code=asset_code,
            product_name=product_name,
        )
    except (ReconciliationError, PeriodError) as error:
        raise HTTPException(status_code=400, detail=str(error))


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------

@router.post("/runs", status_code=201)
def create_reconciliation_run(
    payload: ReconciliationRunCreate,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Create Reconciliation", db)
    location_code = _location_or_400(payload.location_code)
    ensure_location_in_user_scope(current_user, db, location_code, "Location")
    decisions = {
        (line.line_key or ""): {
            "decision": line.decision,
            "entered_quantity": line.entered_quantity,
            "reason": line.reason,
        }
        for line in payload.lines
        if line.line_key
    }
    try:
        run = create_run(
            db,
            location_code=location_code,
            stage=payload.stage,
            period_type=payload.period_type,
            period_start=payload.period_start,
            period_end=payload.period_end,
            policy_id=payload.policy_id,
            measures=payload.measures,
            asset_code=payload.asset_code,
            product_name=payload.product_name,
            source_families=payload.source_families,
            line_decisions=decisions,
            comments=payload.comments,
            current_user=current_user,
            request_path=str(request.url.path),
        )
    except (ReconciliationError, PeriodError) as error:
        if isinstance(error, ReconciliationError):
            raise _http_error(error)
        raise HTTPException(status_code=400, detail=str(error))
    return _run_detail(db, run)


@router.get("/runs")
def list_reconciliation_runs(
    location_code: str | None = None,
    stage: str | None = None,
    status: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Reconciliation", db)
    query = db.query(ReconciliationRun)
    if location_code:
        ensure_location_in_user_scope(current_user, db, location_code, "Location")
        query = query.filter(ReconciliationRun.location_code.ilike(location_code.strip()))
    else:
        from app.dependencies.permissions import apply_location_filter

        query = apply_location_filter(query, ReconciliationRun, current_user, db)
    if stage:
        query = query.filter(ReconciliationRun.stage == _validate_stage(stage))
    if status:
        query = query.filter(ReconciliationRun.status == normalize_text(status).upper())
    if date_from:
        query = query.filter(ReconciliationRun.period_end > date_from)
    if date_to:
        query = query.filter(ReconciliationRun.period_start <= date_to)

    total = query.count()
    runs = (
        query.order_by(ReconciliationRun.period_start.desc(), ReconciliationRun.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "items": [serialize_run(run) for run in runs],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/runs/{run_id}")
def get_reconciliation_run(
    run_id: int,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Reconciliation", db)
    run = db.query(ReconciliationRun).filter(ReconciliationRun.id == run_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail="Reconciliation run not found")
    ensure_location_in_user_scope(current_user, db, run.location_code, "Location")
    return _run_detail(db, run)


@router.put("/runs/{run_id}/lines")
def update_reconciliation_lines(
    run_id: int,
    payload: ReconciliationLinesUpdateRequest,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Edit Reconciliation", db)
    run = db.query(ReconciliationRun).filter(ReconciliationRun.id == run_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail="Reconciliation run not found")
    ensure_location_in_user_scope(current_user, db, run.location_code, "Location")
    try:
        run = update_run_lines(
            db,
            run,
            [line.model_dump() for line in payload.lines],
            current_user=current_user,
            request_path=str(request.url.path),
        )
    except ReconciliationError as error:
        raise _http_error(error)
    return _run_detail(db, run)


@router.post("/runs/{run_id}/submit")
def submit_reconciliation_run(
    run_id: int,
    payload: ReconciliationRunActionRequest,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Submit Reconciliation", db)
    run = db.query(ReconciliationRun).filter(ReconciliationRun.id == run_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail="Reconciliation run not found")
    ensure_location_in_user_scope(current_user, db, run.location_code, "Location")
    try:
        run = submit_run(db, run, current_user=current_user, request_path=str(request.url.path))
    except ReconciliationError as error:
        raise _http_error(error)
    return _run_detail(db, run)


@router.post("/runs/{run_id}/sign-off")
def sign_off_reconciliation_run(
    run_id: int,
    payload: ReconciliationRunActionRequest,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Sign Off Reconciliation", db)
    run = db.query(ReconciliationRun).filter(ReconciliationRun.id == run_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail="Reconciliation run not found")
    ensure_location_in_user_scope(current_user, db, run.location_code, "Location")

    if payload.supersede and not user_has_permission(current_user, "Replace Reconciliation", db):
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Replacing an effective reconciliation requires the Replace Reconciliation permission.",
                "code": "permission",
            },
        )
    try:
        run = sign_off_run(
            db,
            run,
            current_user=current_user,
            supersede=payload.supersede,
            reason=payload.reason,
            confirm_incomplete=payload.confirm_incomplete,
            request_path=str(request.url.path),
        )
    except ReconciliationError as error:
        raise _http_error(error)
    return _run_detail(db, run)


@router.post("/runs/{run_id}/reject")
def reject_reconciliation_run(
    run_id: int,
    payload: ReconciliationRunActionRequest,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Reject Reconciliation", db)
    run = db.query(ReconciliationRun).filter(ReconciliationRun.id == run_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail="Reconciliation run not found")
    ensure_location_in_user_scope(current_user, db, run.location_code, "Location")
    try:
        run = reject_run(
            db,
            run,
            reason=payload.reason or "",
            current_user=current_user,
            request_path=str(request.url.path),
        )
    except ReconciliationError as error:
        raise _http_error(error)
    return _run_detail(db, run)


@router.post("/runs/{run_id}/withdraw")
def withdraw_reconciliation_run(
    run_id: int,
    payload: ReconciliationRunActionRequest,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Withdraw Reconciliation", db)
    run = db.query(ReconciliationRun).filter(ReconciliationRun.id == run_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail="Reconciliation run not found")
    ensure_location_in_user_scope(current_user, db, run.location_code, "Location")
    try:
        run = withdraw_run(
            db,
            run,
            reason=payload.reason,
            current_user=current_user,
            request_path=str(request.url.path),
        )
    except ReconciliationError as error:
        raise _http_error(error)
    return _run_detail(db, run)


@router.post("/runs/{run_id}/supersede")
def supersede_reconciliation_run(
    run_id: int,
    payload: ReconciliationRunActionRequest,
    request: Request,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Replace Reconciliation", db)
    run = db.query(ReconciliationRun).filter(ReconciliationRun.id == run_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail="Reconciliation run not found")
    ensure_location_in_user_scope(current_user, db, run.location_code, "Location")
    try:
        run = supersede_and_sign_off(
            db,
            run,
            current_user=current_user,
            reason=payload.reason or "",
            confirm_incomplete=payload.confirm_incomplete,
            request_path=str(request.url.path),
        )
    except ReconciliationError as error:
        raise _http_error(error)
    return _run_detail(db, run)


@router.get("/effective-coverage")
def list_effective_coverage(
    location_code: str | None = None,
    stage: str | None = None,
    limit: int = Query(default=500, ge=1, le=2000),
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Reconciled Accounting Report", db)
    query = db.query(ReconciliationCoverage).filter(ReconciliationCoverage.status == "EFFECTIVE")
    if location_code:
        ensure_location_in_user_scope(current_user, db, location_code, "Location")
        query = query.filter(ReconciliationCoverage.location_code.ilike(location_code.strip()))
    else:
        from app.dependencies.permissions import apply_location_filter

        query = apply_location_filter(query, ReconciliationCoverage, current_user, db)
    if stage:
        query = query.filter(ReconciliationCoverage.stage == _validate_stage(stage))
    rows = (
        query.order_by(ReconciliationCoverage.period_start.desc(), ReconciliationCoverage.id.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": row.id,
            "location_code": row.location_code,
            "stage": row.stage,
            "accounting_leaf": row.accounting_leaf,
            "product_name": row.product_name,
            "metric": row.metric,
            "measure_code": row.measure_code,
            "coverage_type": row.coverage_type,
            "period_start": row.period_start,
            "period_end_exclusive": row.period_end,
            "boundary_date": row.boundary_date,
            "run_id": row.run_id,
            "value": decimal_string(row.value),
            "signed_off_at": row.signed_off_at,
        }
        for row in rows
    ]
