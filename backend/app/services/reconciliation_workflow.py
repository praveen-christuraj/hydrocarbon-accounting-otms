"""Reconciliation workflow and accounting-value resolver.

Implements the owner decisions of 2026-12-09:

* overlapping effective movement periods must be explicitly superseded; inside an
  effective weekly/monthly total a daily value is **unallocatable** (never
  invented, never scaled);
* stock is a boundary observation (one effective value per boundary);
* a signed-off zero stays zero, ``None`` means unavailable;
* a source change after sign-off marks the decision ``stale — review required``
  without ever overwriting it or blocking the operational correction;
* maker/checker separation, configured in Configurations (policy), and the
  sign-off timeline in days from the latest ticket saved date.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.models import (
    ReconciliationCoverage,
    ReconciliationDecision,
    ReconciliationEvidence,
    ReconciliationLine,
    ReconciliationPolicy,
    ReconciliationRun,
    User,
)
from app.services.audit_service import create_audit_log
from app.services.reconciliation_periods import (
    AccountingPeriod,
    enumerate_accounting_dates,
    resolve_period,
)
from app.services.reconciliation_service import (
    COVERAGE_COMPLETE,
    COVERAGE_PARTIAL,
    COVERAGE_UNAVAILABLE,
    ReconciliationError,
    build_preview,
    decimal_string,
    json_safe,
    normalize_text,
    normalized_key,
    policy_snapshot,
    resolve_policy,
    to_decimal,
    yes,
)
from app.services.reconciliation_sources.base import to_float
from app.utils.helpers import get_current_user_display_name

RUN_STATUSES = (
    "DRAFT",
    "SUBMITTED",
    "SIGNED_OFF",
    "REJECTED",
    "WITHDRAWN",
    "SUPERSEDED",
)
EDITABLE_STATUSES = ("DRAFT",)
SIGNABLE_STATUSES = ("SUBMITTED", "DRAFT")

STOCK_METRICS = ("STOCK_OPENING", "STOCK_CLOSING")
WATER_METRIC = "WATER_DRAINED"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _permission_error(message: str) -> ReconciliationError:
    return ReconciliationError(message, code="permission")


def _is_admin(current_user: User | None, db: Session) -> bool:
    if current_user is None:
        return False
    from app.dependencies.permissions import is_admin_user

    return is_admin_user(current_user, db)


def generate_run_number(db: Session, stage: str) -> str:
    prefix = f"REC-{str(stage or 'GEN')[:3].upper()}-{datetime.now().strftime('%Y%m%d')}"
    count = db.query(ReconciliationRun).filter(ReconciliationRun.run_number.ilike(f"{prefix}%")).count()
    for offset in range(1, 10_000):
        candidate = f"{prefix}-{count + offset:04d}"
        if not db.query(ReconciliationRun.id).filter(ReconciliationRun.run_number == candidate).first():
            return candidate
    raise ReconciliationError("Unable to allocate a reconciliation run number", code="run_number")


def _add_decision(
    db: Session,
    run: ReconciliationRun,
    action: str,
    *,
    current_user: User | None,
    old_status: str | None = None,
    new_status: str | None = None,
    reason: str | None = None,
    fingerprint: str | None = None,
    details: dict | None = None,
):
    decision = ReconciliationDecision(
        run_id=run.id,
        location_code=run.location_code,
        stage=run.stage,
        action=action,
        actor_user_id=current_user.id if current_user else None,
        actor_display=get_current_user_display_name(current_user) if current_user else None,
        old_status=old_status,
        new_status=new_status,
        reason=reason,
        fingerprint=fingerprint,
        details=json_safe(details) if details is not None else None,
    )
    db.add(decision)
    return decision


def _audit(
    db: Session,
    run: ReconciliationRun,
    action: str,
    current_user: User | None,
    *,
    remarks: str | None = None,
    details: dict | None = None,
    request_path: str | None = None,
):
    create_audit_log(
        db=db,
        module_name="Reconciliation",
        action=action,
        current_user=current_user,
        entity_type="ReconciliationRun",
        entity_id=run.id,
        entity_label=f"{run.run_number} · {run.stage} · {run.location_code}",
        old_status=None,
        new_status=run.status,
        remarks=remarks,
        request_path=request_path,
        details={
            "run_number": run.run_number,
            "location_code": run.location_code,
            "stage": run.stage,
            "period_start": run.period_start,
            "period_end": run.period_end,
            **(details or {}),
        },
    )


# ---------------------------------------------------------------------------
# Preview helpers
# ---------------------------------------------------------------------------

def _run_preview(db: Session, run: ReconciliationRun, *, only_dates=None):
    return build_preview(
        db,
        location_code=run.location_code,
        stage=run.stage,
        period_type=run.period_type,
        period_start=run.period_start,
        period_end=(run.period_end - timedelta(days=1)) if run.period_type == "CUSTOM" else run.period_start,
        policy_id=run.policy_id,
        asset_code=run.asset_code,
        product_name=run.product_name,
        measures=run.measures or None,
        source_families=run.source_families or None,
        only_dates=only_dates,
    )


def _period_from_run(run: ReconciliationRun) -> AccountingPeriod:
    from app.services.reconciliation_periods import AccountingPeriod

    return AccountingPeriod(
        period_type=run.period_type,
        start_date=run.period_start,
        end_exclusive=run.period_end,
        label=run.period_label or run.period_start.isoformat(),
    )


def _line_key(line: dict) -> str:
    return line.get("line_key") or "|".join(
        [
            normalize_text(line.get("accounting_leaf")),
            normalize_text(line.get("product_name")),
            normalize_text(line.get("metric")),
            normalize_text(line.get("measure_code")),
        ]
    )


# ---------------------------------------------------------------------------
# Run creation / edits
# ---------------------------------------------------------------------------

def create_run(
    db: Session,
    *,
    location_code: str,
    stage: str,
    period_type: str,
    period_start: date,
    period_end: date | None,
    policy_id: int | None,
    measures,
    asset_code: str | None,
    product_name: str | None,
    source_families,
    line_decisions: dict | None,
    comments: str | None,
    current_user: User | None,
    request_path: str | None = None,
) -> ReconciliationRun:
    preview = build_preview(
        db,
        location_code=location_code,
        stage=stage,
        period_type=period_type,
        period_start=period_start,
        period_end=period_end,
        policy_id=policy_id,
        asset_code=asset_code,
        product_name=product_name,
        measures=measures,
        source_families=source_families,
    )
    if not preview.lines:
        raise ReconciliationError(
            "No eligible reconciliation line was captured for this location/period. "
            "Configure source mappings or check the period and filters.",
            code="no_lines",
        )

    line_decisions = line_decisions or {}
    run = ReconciliationRun(
        run_number=generate_run_number(db, stage),
        location_code=location_code,
        stage=stage,
        period_type=preview.period.period_type,
        period_start=preview.period.start_date,
        period_end=preview.period.end_exclusive,
        period_label=preview.period.label,
        policy_id=preview.policy.id if preview.policy else None,
        policy_version=preview.policy.version if preview.policy else None,
        policy_snapshot=policy_snapshot(preview.policy),
        status="DRAFT",
        revision=1,
        measures=preview.measures,
        asset_code=normalize_text(asset_code) or None,
        product_name=normalize_text(product_name) or None,
        source_families=list(source_families) if source_families else None,
        captured_fingerprint=preview.fingerprint,
        current_fingerprint=preview.fingerprint,
        is_stale="No",
        coverage_status=preview.coverage_status,
        due_date=preview.due_date,
        overdue="Yes" if preview.overdue else "No",
        comments=comments,
        created_by_user_id=current_user.id if current_user else None,
        created_by=get_current_user_display_name(current_user) if current_user else None,
        updated_by=get_current_user_display_name(current_user) if current_user else None,
        scope_snapshot=json_safe(
            {
                "measures": preview.measures,
                "asset_code": asset_code,
                "product_name": product_name,
                "source_families": list(source_families) if source_families else None,
                "evidence_count": len(preview.evidence),
                "totals": preview.totals,
            }
        ),
    )
    db.add(run)
    db.flush()

    evidence_by_key: dict[str, ReconciliationEvidence] = {}
    for item in preview.evidence:
        evidence = ReconciliationEvidence(
            run_id=run.id,
            location_code=run.location_code,
            source_family=item["source_family"],
            source_key=item["source_key"],
            transaction_id=item.get("transaction_id"),
            ledger_id=item.get("ledger_id"),
            accounting_date=item.get("accounting_date"),
            operation_datetime=item.get("operation_datetime"),
            ticket_created_at=None,
            asset_code=item.get("asset_code"),
            stream_name=item.get("stream_name"),
            product_name=item.get("product_name"),
            accounting_role=item.get("role"),
            measure_code=item.get("measure_code"),
            quantity=to_decimal(item.get("measures", {}).get(item.get("measure_code") or "")),
            source_status="Approved",
            inclusion=item.get("inclusion") or "INCLUDED",
            reason=item.get("reason"),
            predecessor_ref=None,
            source_fingerprint=item.get("fingerprint"),
            details=json_safe(
                {
                    "ticket_number": item.get("ticket_number"),
                    "category": item.get("category"),
                    "sign": item.get("sign"),
                    "operation_code": item.get("operation_code"),
                    "authority": item.get("authority"),
                    "measurement_group": item.get("measurement_group"),
                    "data_quality": item.get("data_quality"),
                    "details": item.get("details"),
                }
            ),
        )
        db.add(evidence)
        evidence_by_key[item["source_key"]] = evidence

    for line in preview.lines:
        key = _line_key(line)
        supplied = line_decisions.get(key) or line_decisions.get(line.get("line_key") or "") or {}
        decision = str(supplied.get("decision") or "ACCEPT_CAPTURED").upper()
        if decision not in ("ACCEPT_CAPTURED", "ENTER_VALUE"):
            raise ReconciliationError(
                f"Unknown line decision '{decision}' for {key}", code="invalid_decision"
            )
        captured = to_decimal(line.get("captured_quantity"))
        entered = to_decimal(supplied.get("entered_quantity"))
        if decision == "ENTER_VALUE":
            if entered is None:
                raise ReconciliationError(
                    f"An entered value is required for line {key}", code="entered_value_required"
                )
            if not normalize_text(supplied.get("reason")):
                raise ReconciliationError(
                    f"A reason is required when entering a reconciled value for line {key}",
                    code="reason_required",
                )
        final = entered if decision == "ENTER_VALUE" else captured
        variance = None
        if final is not None and captured is not None:
            variance = final - captured
        db_line = ReconciliationLine(
            run_id=run.id,
            location_code=run.location_code,
            stage=run.stage,
            accounting_leaf=line["accounting_leaf"],
            product_name=line.get("product_name") or "",
            metric=line["metric"],
            measure_code=line["measure_code"],
            asset_code=line.get("asset_code") or line["accounting_leaf"],
            boundary_date=line.get("boundary_date"),
            captured_quantity=captured,
            captured_available=line.get("captured_available") or "No",
            decision=decision,
            entered_quantity=entered,
            final_quantity=final,
            variance_quantity=variance,
            coverage_status=line.get("coverage_status") or COVERAGE_COMPLETE,
            is_provisional=line.get("is_provisional") or "No",
            reason=supplied.get("reason") or line.get("reason"),
            source_fingerprint=preview.fingerprint,
            source_summary=json_safe(
                {
                    "source_keys": line.get("source_keys") or [],
                    "source_count": line.get("source_count"),
                    "operation_codes": line.get("operation_codes") or [],
                    "selected_source": line.get("selected_source"),
                    "comparison_source": line.get("comparison_source"),
                    "informational": line.get("informational", False),
                    "include_in_book_closing": line.get("include_in_book_closing"),
                    "first_day_variance": line.get("first_day_variance"),
                }
            ),
        )
        db.add(db_line)
        db.flush()
        for source_key in line.get("source_keys") or []:
            evidence = evidence_by_key.get(source_key)
            if evidence is not None:
                evidence.line_id = db_line.id

    _add_decision(
        db,
        run,
        "CREATED",
        current_user=current_user,
        new_status="DRAFT",
        reason=comments,
        fingerprint=preview.fingerprint,
        details={"line_count": len(preview.lines), "coverage_status": preview.coverage_status},
    )
    _audit(
        db,
        run,
        "Create Reconciliation Run",
        current_user,
        remarks=f"Draft {run.stage.lower()} reconciliation created",
        details={"line_count": len(preview.lines), "coverage_status": preview.coverage_status},
        request_path=request_path,
    )
    db.commit()
    db.refresh(run)
    return run


def update_run_lines(
    db: Session,
    run: ReconciliationRun,
    updates: list[dict],
    *,
    current_user: User | None,
    request_path: str | None = None,
) -> ReconciliationRun:
    if run.status not in EDITABLE_STATUSES:
        raise ReconciliationError(
            f"Lines can only be changed while the run is DRAFT (current: {run.status})",
            code="not_editable",
        )
    lines = {line.id: line for line in db.query(ReconciliationLine).filter(ReconciliationLine.run_id == run.id).all()}
    changed = []
    for update in updates:
        line_id = update.get("line_id")
        line = lines.get(int(line_id)) if line_id is not None else None
        if line is None:
            raise ReconciliationError(f"Reconciliation line {line_id} not found on this run", code="line_not_found")
        decision = str(update.get("decision") or line.decision or "ACCEPT_CAPTURED").upper()
        if decision not in ("ACCEPT_CAPTURED", "ENTER_VALUE"):
            raise ReconciliationError(f"Unknown decision '{decision}'", code="invalid_decision")
        entered = to_decimal(update.get("entered_quantity"))
        reason = update.get("reason")
        if decision == "ENTER_VALUE":
            if entered is None:
                raise ReconciliationError(
                    f"Enter a reconciled value for {line.accounting_leaf} / {line.metric} / {line.measure_code}",
                    code="entered_value_required",
                )
            if not normalize_text(reason) and not normalize_text(line.reason):
                raise ReconciliationError(
                    "A reason is required for an entered reconciled value", code="reason_required"
                )
        captured = line.captured_quantity
        final = entered if decision == "ENTER_VALUE" else captured
        line.decision = decision
        line.entered_quantity = entered
        line.final_quantity = final
        line.variance_quantity = (final - captured) if (final is not None and captured is not None) else None
        line.reason = normalize_text(reason) or line.reason
        line.is_provisional = "No" if (decision == "ENTER_VALUE" or line.captured_available == "Yes") else "Yes"
        changed.append(line.id)
    run.revision = int(run.revision or 1) + 1
    run.updated_by = get_current_user_display_name(current_user) if current_user else None
    _add_decision(
        db,
        run,
        "LINES_UPDATED",
        current_user=current_user,
        old_status=run.status,
        new_status=run.status,
        fingerprint=run.captured_fingerprint,
        details={"line_ids": changed},
    )
    _audit(
        db,
        run,
        "Update Reconciliation Lines",
        current_user,
        remarks=f"{len(changed)} reconciliation line(s) updated",
        details={"line_ids": changed},
        request_path=request_path,
    )
    db.commit()
    db.refresh(run)
    return run


# ---------------------------------------------------------------------------
# Transitions
# ---------------------------------------------------------------------------

def submit_run(
    db: Session,
    run: ReconciliationRun,
    *,
    current_user: User | None,
    request_path: str | None = None,
) -> ReconciliationRun:
    db.refresh(run, with_for_update=True)
    if run.is_stale == "Yes":
        raise ReconciliationError("Evidence changed. Create a fresh reconciliation run.", code="stale_run")
    if run.status != "DRAFT":
        raise ReconciliationError(
            f"Only a DRAFT run can be submitted (current: {run.status})", code="invalid_transition"
        )
    if not db.query(ReconciliationLine.id).filter(ReconciliationLine.run_id == run.id).first():
        raise ReconciliationError("The run has no lines", code="no_lines")
    run.status = "SUBMITTED"
    run.submitted_by_user_id = current_user.id if current_user else None
    run.submitted_by_display = get_current_user_display_name(current_user) if current_user else None
    run.submitted_at = utcnow()
    run.revision = int(run.revision or 1) + 1
    run.updated_by = run.submitted_by_display
    _add_decision(
        db, run, "SUBMITTED", current_user=current_user, old_status="DRAFT", new_status="SUBMITTED"
    )
    _audit(db, run, "Submit Reconciliation Run", current_user, request_path=request_path)
    db.commit()
    db.refresh(run)
    return run


def reject_run(
    db: Session,
    run: ReconciliationRun,
    *,
    reason: str,
    current_user: User | None,
    request_path: str | None = None,
) -> ReconciliationRun:
    if run.status not in ("SUBMITTED", "DRAFT"):
        raise ReconciliationError(
            f"Only a submitted or draft run can be rejected (current: {run.status})", code="invalid_transition"
        )
    if not normalize_text(reason):
        raise ReconciliationError("A rejection reason is required", code="reason_required")
    old_status = run.status
    run.status = "REJECTED"
    run.rejected_by_display = get_current_user_display_name(current_user) if current_user else None
    run.rejected_at = utcnow()
    run.revision = int(run.revision or 1) + 1
    _add_decision(
        db,
        run,
        "REJECTED",
        current_user=current_user,
        old_status=old_status,
        new_status="REJECTED",
        reason=reason,
    )
    _audit(db, run, "Reject Reconciliation Run", current_user, remarks=reason, request_path=request_path)
    db.commit()
    db.refresh(run)
    return run


def withdraw_run(
    db: Session,
    run: ReconciliationRun,
    *,
    reason: str | None,
    current_user: User | None,
    request_path: str | None = None,
) -> ReconciliationRun:
    if run.status not in ("DRAFT", "SUBMITTED"):
        raise ReconciliationError(
            f"Only a draft or submitted run can be withdrawn (current: {run.status})",
            code="invalid_transition",
        )
    old_status = run.status
    run.status = "WITHDRAWN"
    run.withdrawn_by_display = get_current_user_display_name(current_user) if current_user else None
    run.withdrawn_at = utcnow()
    run.revision = int(run.revision or 1) + 1
    _add_decision(
        db,
        run,
        "WITHDRAWN",
        current_user=current_user,
        old_status=old_status,
        new_status="WITHDRAWN",
        reason=reason,
    )
    _audit(db, run, "Withdraw Reconciliation Run", current_user, remarks=reason, request_path=request_path)
    db.commit()
    db.refresh(run)
    return run


def _coverage_conflicts(db: Session, run: ReconciliationRun) -> list[dict]:
    lines = db.query(ReconciliationLine).filter(ReconciliationLine.run_id == run.id).all()
    conflicts: list[dict] = []
    for line in lines:
        product = line.product_name or ""
        base = db.query(ReconciliationCoverage).filter(
            ReconciliationCoverage.status == "EFFECTIVE",
            ReconciliationCoverage.location_code.ilike(run.location_code),
            ReconciliationCoverage.stage == run.stage,
            ReconciliationCoverage.accounting_leaf == line.accounting_leaf,
            ReconciliationCoverage.product_name == product,
            ReconciliationCoverage.metric == line.metric,
            ReconciliationCoverage.measure_code == line.measure_code,
            ReconciliationCoverage.run_id != run.id,
        )
        if line.metric in STOCK_METRICS:
            matches = base.filter(
                ReconciliationCoverage.coverage_type == "STOCK",
                ReconciliationCoverage.boundary_date == line.boundary_date,
            ).all()
        elif line.metric == WATER_METRIC:
            matches = base.filter(
                ReconciliationCoverage.coverage_type == "MOVEMENT",
                ReconciliationCoverage.period_start < run.period_end,
                ReconciliationCoverage.period_end > run.period_start,
            ).all()
        else:
            matches = base.filter(
                ReconciliationCoverage.coverage_type == "MOVEMENT",
                ReconciliationCoverage.period_start < run.period_end,
                ReconciliationCoverage.period_end > run.period_start,
            ).all()
        for match in matches:
            conflicts.append(
                {
                    "coverage_id": match.id,
                    "run_id": match.run_id,
                    "accounting_leaf": match.accounting_leaf,
                    "product_name": match.product_name,
                    "metric": match.metric,
                    "measure_code": match.measure_code,
                    "coverage_type": match.coverage_type,
                    "period_start": match.period_start,
                    "period_end": match.period_end,
                    "boundary_date": match.boundary_date,
                    "value": decimal_string(match.value),
                }
            )
    # De-duplicate the same coverage row reported by several lines.
    seen = set()
    unique = []
    for conflict in conflicts:
        if conflict["coverage_id"] in seen:
            continue
        seen.add(conflict["coverage_id"])
        unique.append(conflict)
    return unique


def sign_off_run(
    db: Session,
    run: ReconciliationRun,
    *,
    current_user: User | None,
    supersede: bool = False,
    reason: str | None = None,
    confirm_incomplete: bool = False,
    request_path: str | None = None,
) -> ReconciliationRun:
    if run.status not in SIGNABLE_STATUSES:
        raise ReconciliationError(
            f"This run cannot be signed off from status {run.status}", code="invalid_transition"
        )
    if run.status == "DRAFT":
        # Signing off straight from a draft is allowed only through an explicit
        # submit step so the maker/checker trail stays complete.
        raise ReconciliationError(
            "Submit the run before signing it off", code="must_submit_before_sign_off"
        )

    policy = (
        db.query(ReconciliationPolicy).filter(ReconciliationPolicy.id == run.policy_id).first()
        if run.policy_id
        else None
    )
    enforce_maker_checker = yes(policy.enforce_maker_checker) if policy else True
    actor_display = get_current_user_display_name(current_user) if current_user else None
    if enforce_maker_checker and not _is_admin(current_user, db):
        if current_user and (
            current_user.id == run.created_by_user_id or current_user.id == run.submitted_by_user_id
        ):
            raise ReconciliationError(
                "Maker/checker separation: the user who created or submitted this reconciliation "
                "cannot sign it off. Another authorized checker must sign off.",
                code="maker_checker",
            )

    preview = _run_preview(db, run)
    if preview.fingerprint != run.captured_fingerprint:
        run.current_fingerprint = preview.fingerprint
        run.is_stale = "Yes"
        run.stale_reason = (
            "Eligible operational evidence, policy or period boundaries changed after this run was "
            "created. Create a new run (or withdraw and re-create) to sign off the current evidence."
        )
        run.updated_at = utcnow()
        _add_decision(
            db,
            run,
            "STALE_DETECTED",
            current_user=current_user,
            old_status=run.status,
            new_status=run.status,
            reason=run.stale_reason,
            fingerprint=preview.fingerprint,
            details={"captured_fingerprint": run.captured_fingerprint},
        )
        db.commit()
        raise ReconciliationError(
            "The operational evidence changed after this run was created, so the captured figures no "
            "longer match the source. The run is now marked stale; create a fresh run to sign off the "
            "current evidence.",
            code="stale_fingerprint",
            details={"current_fingerprint": preview.fingerprint, "captured_fingerprint": run.captured_fingerprint},
        )

    if preview.duplicate_conflicts:
        raise ReconciliationError(
            "More than one authoritative source measures the same group. Resolve the source mapping "
            "before sign-off.",
            code="duplicate_measurement",
            details={"conflicts": preview.duplicate_conflicts},
        )

    lines = db.query(ReconciliationLine).filter(ReconciliationLine.run_id == run.id).all()
    incomplete = [
        {
            "line_id": line.id,
            "accounting_leaf": line.accounting_leaf,
            "metric": line.metric,
            "measure_code": line.measure_code,
            "coverage_status": line.coverage_status,
        }
        for line in lines
        if line.final_quantity is None
    ]
    if incomplete and not confirm_incomplete:
        raise ReconciliationError(
            "Some lines have no available captured value. Enter a value with a reason, or confirm the "
            "incomplete sign-off explicitly.",
            code="incomplete_lines",
            details={"lines": incomplete},
        )
    if incomplete and not normalize_text(reason):
        raise ReconciliationError(
            "A reason is required when signing off a reconciliation with unavailable lines.",
            code="reason_required",
            details={"lines": incomplete},
        )

    conflicts = _coverage_conflicts(db, run)
    if conflicts and not supersede:
        raise ReconciliationError(
            "This period overlaps an effective signed-off reconciliation. Re-sign with explicit "
            "supersession (Replace Reconciliation permission) to replace the overlapping records.",
            code="overlap_conflict",
            details={"conflicts": conflicts},
        )

    old_status = run.status
    if conflicts:
        superseded_runs: set[int] = set()
        for conflict in conflicts:
            coverage = (
                db.query(ReconciliationCoverage)
                .filter(ReconciliationCoverage.id == conflict["coverage_id"])
                .with_for_update()
                .first()
            )
            if coverage is None:
                continue
            coverage.status = "SUPERSEDED"
            superseded_runs.add(coverage.run_id)
            superseded = (
                db.query(ReconciliationRun)
                .filter(ReconciliationRun.id == coverage.run_id)
                .first()
            )
            if superseded is not None and superseded.id != run.id:
                superseded.status = "SUPERSEDED"
                superseded.superseded_by_run_id = run.id
                superseded.updated_at = utcnow()
                _add_decision(
                    db,
                    superseded,
                    "SUPERSEDED",
                    current_user=current_user,
                    old_status="SIGNED_OFF",
                    new_status="SUPERSEDED",
                    reason=reason or "Superseded by a replacement reconciliation",
                    details={"replacement_run_id": run.id, "replacement_run_number": run.run_number},
                )
        if superseded_runs:
            run.replaces_run_id = sorted(superseded_runs)[0]

    signed_at = utcnow()
    for line in lines:
        coverage_type = "STOCK" if line.metric in STOCK_METRICS else "MOVEMENT"
        coverage = ReconciliationCoverage(
            location_code=run.location_code,
            stage=run.stage,
            accounting_leaf=line.accounting_leaf,
            product_name=line.product_name or "",
            metric=line.metric,
            measure_code=line.measure_code,
            coverage_type=coverage_type,
            period_start=run.period_start,
            period_end=run.period_end,
            boundary_date=line.boundary_date if coverage_type == "STOCK" else None,
            run_id=run.id,
            line_id=line.id,
            value=line.final_quantity,
            status="EFFECTIVE",
            signed_off_at=signed_at,
            fingerprint=preview.fingerprint,
        )
        db.add(coverage)

    run.status = "SIGNED_OFF"
    run.signed_off_by_user_id = current_user.id if current_user else None
    run.signed_off_by_display = actor_display
    run.signed_off_at = signed_at
    run.current_fingerprint = preview.fingerprint
    run.is_stale = "No"
    run.stale_reason = None
    run.coverage_status = preview.coverage_status
    run.revision = int(run.revision or 1) + 1
    run.updated_by = actor_display

    _add_decision(
        db,
        run,
        "SIGNED_OFF",
        current_user=current_user,
        old_status=old_status,
        new_status="SIGNED_OFF",
        reason=reason,
        fingerprint=preview.fingerprint,
        details={
            "superseded": bool(conflicts),
            "incomplete_confirmed": bool(incomplete),
            "coverage_status": preview.coverage_status,
            "line_count": len(lines),
        },
    )
    _audit(
        db,
        run,
        "Sign Off Reconciliation Run",
        current_user,
        remarks=reason or f"{run.stage} reconciliation signed off",
        details={
            "coverage_status": preview.coverage_status,
            "superseded_coverage": len(conflicts),
            "incomplete_confirmed": bool(incomplete),
        },
        request_path=request_path,
    )
    db.commit()
    db.refresh(run)
    return run


def supersede_and_sign_off(
    db: Session,
    run: ReconciliationRun,
    *,
    current_user: User | None,
    reason: str,
    confirm_incomplete: bool = False,
    request_path: str | None = None,
) -> ReconciliationRun:
    if not normalize_text(reason):
        raise ReconciliationError(
            "A reason is required to replace an effective reconciliation", code="reason_required"
        )
    return sign_off_run(
        db,
        run,
        current_user=current_user,
        supersede=True,
        reason=reason,
        confirm_incomplete=confirm_incomplete,
        request_path=request_path,
    )


# ---------------------------------------------------------------------------
# Coverage queries / resolver
# ---------------------------------------------------------------------------

def find_overlapping_coverage(
    db: Session,
    *,
    location_code: str,
    stage: str,
    period: AccountingPeriod,
    measures=None,
) -> list[dict]:
    query = db.query(ReconciliationCoverage).filter(
        ReconciliationCoverage.status == "EFFECTIVE",
        ReconciliationCoverage.location_code.ilike(location_code),
        ReconciliationCoverage.stage == stage,
        ReconciliationCoverage.coverage_type == "MOVEMENT",
        ReconciliationCoverage.period_start < period.end_exclusive,
        ReconciliationCoverage.period_end > period.start_date,
    )
    if measures:
        query = query.filter(ReconciliationCoverage.measure_code.in_([str(m).upper() for m in measures]))
    rows = query.order_by(ReconciliationCoverage.period_start.asc()).all()
    run_ids = {row.run_id for row in rows}
    runs = {
        run.id: run
        for run in db.query(ReconciliationRun).filter(ReconciliationRun.id.in_(run_ids)).all()
    } if run_ids else {}
    return [
        {
            "coverage_id": row.id,
            "run_id": row.run_id,
            "run_number": (runs.get(row.run_id).run_number if runs.get(row.run_id) else None),
            "accounting_leaf": row.accounting_leaf,
            "product_name": row.product_name,
            "metric": row.metric,
            "measure_code": row.measure_code,
            "period_start": row.period_start,
            "period_end": row.period_end,
            "value": decimal_string(row.value),
            "signed_off_at": row.signed_off_at,
            "affects_daily_finality": row.period_start < period.start_date or row.period_end > period.end_exclusive,
        }
        for row in rows
    ]


def build_coverage_matrix(
    db: Session,
    *,
    location_code: str,
    stage: str,
    period: AccountingPeriod,
    metric: str | None = None,
    measure_code: str | None = None,
) -> list[dict]:
    """Day-by-day coverage: which sign-off covers each accounting date."""
    query = db.query(ReconciliationCoverage).filter(
        ReconciliationCoverage.status == "EFFECTIVE",
        ReconciliationCoverage.location_code.ilike(location_code),
        ReconciliationCoverage.stage == stage,
        ReconciliationCoverage.coverage_type == "MOVEMENT",
        ReconciliationCoverage.period_start < period.end_exclusive,
        ReconciliationCoverage.period_end > period.start_date,
    )
    if metric:
        query = query.filter(ReconciliationCoverage.metric == metric)
    if measure_code:
        query = query.filter(ReconciliationCoverage.measure_code == measure_code)
    rows = query.all()

    matrix = []
    for day in enumerate_accounting_dates(period.start_date, period.end_exclusive):
        covering = [row for row in rows if row.period_start <= day < row.period_end]
        if not covering:
            matrix.append({"accounting_date": day, "status": "PROVISIONAL", "sign_offs": []})
            continue
        # A day inside a wider signed-off period is not independently final.
        aggregate = [row for row in covering if row.period_start != day or row.period_end != day + timedelta(days=1)]
        matrix.append(
            {
                "accounting_date": day,
                "status": "UNALLOCATABLE" if aggregate else "FINAL",
                "sign_offs": [
                    {
                        "run_id": row.run_id,
                        "coverage_id": row.id,
                        "period_start": row.period_start,
                        "period_end": row.period_end,
                        "value": decimal_string(row.value),
                    }
                    for row in covering
                ],
            }
        )
    return matrix


def _run_stale(db: Session, run: ReconciliationRun, cache: dict) -> bool:
    if run.id in cache:
        return cache[run.id]
    if str(run.is_stale or "No").strip().lower() in {"yes", "true"}:
        cache[run.id] = True
        return True
    try:
        preview = _run_preview(db, run)
        stale = preview.fingerprint != (run.captured_fingerprint or "")
    except Exception:
        stale = False
    cache[run.id] = stale
    return stale


def resolve_accounting_values(
    db: Session,
    *,
    location_code: str,
    stage: str,
    period_type: str,
    period_start: date,
    period_end: date | None = None,
    measures=None,
    policy_id: int | None = None,
    asset_code: str | None = None,
    product_name: str | None = None,
) -> dict:
    """Captured vs effective (signed-off) accounting values for one period.

    ``value_source`` is ``SIGNED_OFF``, ``MIXED``, ``CAPTURED`` or ``UNALLOCATABLE``.
    A signed-off zero is returned as ``0``; an unavailable amount is ``None``.
    """
    period = resolve_period(period_type, period_start, period_end)
    preview = build_preview(
        db,
        location_code=location_code,
        stage=stage,
        period_type=period_type,
        period_start=period_start,
        period_end=period_end,
        policy_id=policy_id,
        asset_code=asset_code,
        product_name=product_name,
        measures=measures,
    )
    measure_list = preview.measures

    coverage_measures = list(dict.fromkeys(list(measure_list) + ["WATER_OBSERVED_BBL"]))
    coverage_rows = (
        db.query(ReconciliationCoverage)
        .filter(
            ReconciliationCoverage.status == "EFFECTIVE",
            ReconciliationCoverage.location_code.ilike(location_code),
            ReconciliationCoverage.stage == stage,
            ReconciliationCoverage.period_start < period.end_exclusive,
            ReconciliationCoverage.period_end > period.start_date,
            ReconciliationCoverage.measure_code.in_(coverage_measures),
        )
        .all()
    )
    run_ids = {row.run_id for row in coverage_rows}
    runs = {
        run.id: run
        for run in db.query(ReconciliationRun).filter(ReconciliationRun.id.in_(run_ids)).all()
    } if run_ids else {}

    grouped: dict[tuple, list[ReconciliationCoverage]] = {}
    for row in coverage_rows:
        grouped.setdefault(
            (row.accounting_leaf, row.product_name or "", row.metric, row.measure_code), []
        ).append(row)

    captured_lines = {
        (line["accounting_leaf"], line.get("product_name") or "", line["metric"], line["measure_code"]): line
        for line in preview.lines
    }
    all_keys = set(grouped) | set(captured_lines)

    results = []
    stale_cache: dict[int, bool] = {}
    for key in sorted(all_keys):
        leaf, product, metric, measure = key
        captured_line = captured_lines.get(key)
        captured_value = None
        captured_available = False
        if captured_line is not None:
            captured_value = to_float(captured_line.get("captured_quantity"))
            captured_available = captured_line.get("captured_available") == "Yes"
        covering = grouped.get(key, [])

        if not covering:
            results.append(
                {
                    "accounting_leaf": leaf,
                    "product_name": product,
                    "metric": metric,
                    "measure_code": measure,
                    "captured_quantity": captured_value,
                    "effective_quantity": captured_value,
                    "value_source": "CAPTURED",
                    "coverage_status": (
                        "PROVISIONAL" if captured_available else "UNAVAILABLE"
                    ),
                    "is_final": False,
                    "covering_sign_offs": [],
                    "notes": "No effective sign-off covers this period; captured operational evidence is shown.",
                }
            )
            continue

        if metric in STOCK_METRICS:
            boundary = period.end_exclusive if metric == "STOCK_CLOSING" else period.start_date
            matching = [
                row for row in covering if row.coverage_type == "STOCK" and row.boundary_date == boundary
            ]
            effective = None
            value_source = "CAPTURED"
            notes = "No effective stock sign-off at this boundary."
            status = "PROVISIONAL"
            sign_offs = []
            if matching:
                effective = float(matching[0].value) if matching[0].value is not None else None
                value_source = "SIGNED_OFF"
                status = "FINAL"
                notes = "Stock boundary signed off."
                sign_offs = [
                    {
                        "run_id": row.run_id,
                        "run_number": runs.get(row.run_id).run_number if runs.get(row.run_id) else None,
                        "boundary_date": row.boundary_date,
                        "value": decimal_string(row.value),
                        "signed_off_at": row.signed_off_at,
                        "is_stale": _run_stale(db, runs[row.run_id], stale_cache) if runs.get(row.run_id) else False,
                    }
                    for row in matching
                ]
            results.append(
                {
                    "accounting_leaf": leaf,
                    "product_name": product,
                    "metric": metric,
                    "measure_code": measure,
                    "captured_quantity": captured_value,
                    "effective_quantity": effective if value_source == "SIGNED_OFF" else captured_value,
                    "value_source": value_source,
                    "coverage_status": status,
                    "is_final": value_source == "SIGNED_OFF",
                    "boundary_date": boundary,
                    "covering_sign_offs": sign_offs,
                    "notes": notes,
                }
            )
            continue

        # Movement metrics: interval coverage.
        not_contained = [
            row for row in covering if row.period_start < period.start_date or row.period_end > period.end_exclusive
        ]
        contained = [row for row in covering if row not in not_contained]
        if not_contained:
            results.append(
                {
                    "accounting_leaf": leaf,
                    "product_name": product,
                    "metric": metric,
                    "measure_code": measure,
                    "captured_quantity": captured_value,
                    "effective_quantity": None,
                    "value_source": "UNALLOCATABLE",
                    "coverage_status": "UNALLOCATABLE",
                    "is_final": False,
                    "covering_sign_offs": [
                        {
                            "run_id": row.run_id,
                            "run_number": runs.get(row.run_id).run_number if runs.get(row.run_id) else None,
                            "period_start": row.period_start,
                            "period_end": row.period_end,
                            "value": decimal_string(row.value),
                            "signed_off_at": row.signed_off_at,
                        }
                        for row in not_contained
                    ],
                    "notes": (
                        "This period cuts through a signed-off aggregate interval. The daily value cannot "
                        "be final and is shown as captured/provisional. Query the whole signed-off period "
                        "for its authorised total."
                    ),
                }
            )
            continue

        covered_dates: set[date] = set()
        signed_total = Decimal("0")
        signed_available = True
        sign_offs = []
        stale_any = False
        for row in contained:
            for day in enumerate_accounting_dates(row.period_start, row.period_end):
                covered_dates.add(day)
            if row.value is None:
                signed_available = False
            else:
                signed_total += Decimal(str(row.value))
            run = runs.get(row.run_id)
            stale = _run_stale(db, run, stale_cache) if run else False
            stale_any = stale_any or stale
            sign_offs.append(
                {
                    "run_id": row.run_id,
                    "run_number": run.run_number if run else None,
                    "period_start": row.period_start,
                    "period_end": row.period_end,
                    "value": decimal_string(row.value),
                    "signed_off_at": row.signed_off_at,
                    "is_stale": stale,
                }
            )

        all_dates = set(enumerate_accounting_dates(period.start_date, period.end_exclusive))
        uncovered = sorted(all_dates - covered_dates)
        captured_uncovered = None
        if uncovered:
            partial = build_preview(
                db,
                location_code=location_code,
                stage=stage,
                period_type=period_type,
                period_start=period_start,
                period_end=period_end,
                policy_id=policy_id,
                asset_code=asset_code,
                product_name=product_name,
                measures=[measure],
                only_dates=set(uncovered),
            )
            key_for_partial = (leaf, product, metric, measure)
            matching_line = next(
                (
                    line
                    for line in partial.lines
                    if (line["accounting_leaf"], line.get("product_name") or "", line["metric"], line["measure_code"])
                    == key_for_partial
                ),
                None,
            )
            if matching_line and matching_line.get("captured_available") == "Yes":
                captured_uncovered = to_float(matching_line.get("captured_quantity"))

        effective = None
        if signed_available:
            effective = float(signed_total)
        if uncovered and captured_uncovered is not None:
            effective = round((effective or 0.0) + captured_uncovered, 6)
        value_source = "MIXED" if uncovered else "SIGNED_OFF"
        if stale_any:
            notes = "Signed-off value is stale — review required; source evidence changed after sign-off."
            status = "STALE"
        elif uncovered:
            notes = (
                f"{len(uncovered)} day(s) in this period are not covered by an effective sign-off; the "
                "covered part is signed off and the remainder is captured/provisional."
            )
            status = "MIXED"
        else:
            notes = "Fully covered by effective sign-off."
            status = "FINAL"
        results.append(
            {
                "accounting_leaf": leaf,
                "product_name": product,
                "metric": metric,
                "measure_code": measure,
                "captured_quantity": captured_value,
                "effective_quantity": effective,
                "signed_off_quantity": float(signed_total) if signed_available else None,
                "captured_uncovered_quantity": captured_uncovered,
                "uncovered_dates": uncovered,
                "value_source": value_source,
                "coverage_status": status,
                "is_final": status == "FINAL",
                "covering_sign_offs": sign_offs,
                "notes": notes,
            }
        )

    totals: dict[str, dict] = {}
    for row in results:
        if row["metric"] in STOCK_METRICS:
            continue
        key = f"{row['metric']}|{row['measure_code']}"
        bucket = totals.setdefault(
            key,
            {
                "metric": row["metric"],
                "measure_code": row["measure_code"],
                "captured_quantity": 0.0,
                "effective_quantity": 0.0,
                "complete": True,
                "value_sources": set(),
            },
        )
        bucket["captured_quantity"] = (
            None
            if bucket["captured_quantity"] is None or row["captured_quantity"] is None
            else round(bucket["captured_quantity"] + row["captured_quantity"], 6)
        )
        bucket["effective_quantity"] = (
            None
            if bucket["effective_quantity"] is None or row["effective_quantity"] is None
            else round(bucket["effective_quantity"] + row["effective_quantity"], 6)
        )
        bucket["value_sources"].add(row["value_source"])
        if not row["is_final"]:
            bucket["complete"] = False
    for bucket in totals.values():
        bucket["value_sources"] = sorted(bucket["value_sources"])

    return {
        "location_code": location_code,
        "stage": stage,
        "period": period.as_dict(),
        "measures": measure_list,
        "mode": "accounting",
        "lines": results,
        "totals": totals,
        "water": {
            "rows": preview.water_drains,
            "summary": preview.water_summary,
        },
        "coverage_status": preview.coverage_status,
        "coverage_matrix": build_coverage_matrix(
            db, location_code=location_code, stage=stage, period=period
        ),
        "warnings": preview.warnings
        + (
            ["One or more signed-off values are stale and need review." ]
            if any(row["coverage_status"] == "STALE" for row in results)
            else []
        ),
    }
