"""Stage historical edits off-ledger. Replay only inside a preview or final transaction."""
from datetime import date, datetime, timezone
from math import isfinite

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user_from_token
from app.dependencies.permissions import require_user_permission, user_has_location_access
from app.models import (
    ApprovedTransactionCorrectionRequest as Request, HistoricalRevision, MovementMapping, MovementMappingItem,
    OperationTemplate, OperationTransaction as Ticket, OperationTransactionStatusHistory,
    TankOperation, TankStockLedger as Ledger, TankerReceiptAcknowledgement, TripComparison, TripEvent,
    User, VesselStockLedger,
)
from app.models_reconciliation import ReconciliationEvidence, ReconciliationRun as Run
from app.schemas import HistoricalCorrectionDecision, OperationEntryCreate, OperationTransactionStatusUpdate
from app.services.audit_service import create_audit_log
from app.services.transaction_helpers import correction_deadline, transaction_has_pending_correction_request
from app.utils.helpers import get_current_user_display_name
from .correction_requests import HIST_APPROVED, HIST_SUBMITTED, HIST_REJECTED, HIST_REQUEST, HIST_REVIEW
from .operation_entries import build_operation_entry_response, _update_operation_entry
from .operation_transactions import _update_operation_transaction_status
from .reports import create_tank_stock_ledger_from_approved_transaction, is_tank_gauging_transaction, lock_tank_for_posting

router = APIRouter(prefix="/operation-transactions/{transaction_id}/historical-corrections/{request_id}",
                   tags=["Correction Requests"])
APPLIED = "Historical Applied"
IDENTITY = ("operation_template_id", "operation_type_code", "primary_asset_code",
            "primary_asset_type_code", "origin_location_code", "destination_location_code",
            "sender_location_code", "receiver_location_code", "convoy_number", "product_name")


def check(condition, message):
    if not condition:
        raise HTTPException(409, message)


def access(db, user, tx, permission):
    if not user or user.status != "Active":
        raise HTTPException(403, "Active user required")
    require_user_permission(user, "View Operation Transaction", db)
    require_user_permission(user, permission, db)
    if not user_has_location_access(user, db, tx.origin_location_code):
        raise HTTPException(403, "Origin location is outside your scope")


def context(db, user, transaction_id, request_id, *, lock=False):
    tickets = db.query(Ticket).filter_by(id=transaction_id)
    requests = db.query(Request).filter_by(id=request_id, transaction_id=transaction_id)
    if lock:
        tickets, requests = tickets.with_for_update(), requests.with_for_update()
    tx, row = tickets.first(), requests.first()
    if not tx or not row or not row.status.startswith("Historical "):
        raise HTTPException(404, "Historical request not found")
    access(db, user, tx, HIST_REQUEST if row.requested_by_user_id == user.id else HIST_REVIEW)
    return tx, row


def verify_source(db, tx, row):
    check(tx.status == "Approved" and tx.updated_at <= row.requested_at
          and correction_deadline(db, tx).replace(tzinfo=None) < row.requested_at
          and not transaction_has_pending_correction_request(db, tx.id),
          "Ticket changed or on hold. Reject this authorization and request a fresh review.")
    template = db.get(OperationTemplate, tx.operation_template_id) if tx.operation_template_id else None
    check(template and template.entry_layout_type.strip().lower() in ("tank gauging", "standard form"),
          "This layout requires a separate movement or vessel review.")
    check(not tx.convoy_number and not db.query(VesselStockLedger.id).filter_by(transaction_id=tx.id).first(),
          "Convoy or vessel stock is linked. Resolve the movement before correcting the ticket.")


def check_movements(db, ids):
    mapping = db.query(MovementMapping).join(MovementMappingItem).filter(
        MovementMappingItem.transaction_id.in_(ids), MovementMapping.archived_at.is_(None),
    ).first()
    if mapping:
        raise HTTPException(409, f"Resolve {mapping.status} movement mapping {mapping.reference_number} first.")
    for field, name in (
        (TripEvent.operation_transaction_id, "trip event"),
        (TripComparison.left_transaction_id, "trip comparison"),
        (TripComparison.right_transaction_id, "trip comparison"),
        (TankerReceiptAcknowledgement.sender_transaction_id, "tanker receipt"),
    ):
        link = db.query(field).filter(field.in_(ids)).first()
        check(not link, f"Resolve the linked {name} before changing stock.")


def stock_state(rows):
    return {row.transaction_id: jsonable_encoder({
        c.name: getattr(row, c.name) for c in Ledger.__table__.columns
        if c.name not in {"updated_at", "created_at", "created_by", "remarks", "source_payload"}
    }) for row in rows}


def reconcile(db, tx, ids, dates, row):
    evidence = db.query(ReconciliationEvidence.run_id).filter(ReconciliationEvidence.transaction_id.in_(ids))
    runs = db.query(Run).filter(
        Run.status.notin_(["WITHDRAWN", "REJECTED", "SUPERSEDED"]),
        or_(Run.id.in_(evidence), (
            (func.lower(Run.location_code) == tx.origin_location_code.lower())
            & or_(Run.asset_code.is_(None), Run.asset_code == "",
                  func.lower(Run.asset_code) == tx.primary_asset_code.lower())
            # Carry-forward stock can affect intervening days without a ticket.
            & (Run.period_start <= max(dates)) & (Run.period_end > min(dates))
        )),
    ).order_by(Run.id).with_for_update().all()
    for run in runs:
        check(run.location_code.lower() == tx.origin_location_code.lower(),
              "A reconciliation in another location references this ticket. Resolve it first.")
        check(run.status == "DRAFT", f"Reconciliation {run.run_number} is {run.status}. Resolve it first.")
        run.is_stale = "Yes"
        run.stale_reason = f"Refresh after historical correction {row.request_number}"
    return [run.run_number for run in runs]


def validate_snapshot(db, tx, values):
    payload = values.get("tank_gauging_payload")
    check(isinstance(payload, dict), "Tank gauging data is required.")
    quantities = payload.get("calculated")
    check(isinstance(quantities, dict) and isinstance(payload.get("inputs"), dict),
          "Recalculate tank quantities before submission.")
    asset = payload.get("asset")
    check(asset is None or (isinstance(asset, dict) and asset.get("asset_code") == tx.primary_asset_code),
          "The gauge payload must identify the original tank.")
    inputs = payload["inputs"]
    code = str(inputs.get("tankOperationCode") or "").strip().lower()
    operation = db.query(TankOperation).filter(
        func.lower(TankOperation.location_code) == tx.origin_location_code.lower(),
        func.lower(TankOperation.operation_code) == code, TankOperation.status == "Active",
    ).first()
    check(operation and all(not inputs.get(k) or inputs[k] == v for k, v in (
        ("tankOperationSign", operation.operation_sign),
        ("tankOperationCategory", operation.operation_category),
    )), "Select a valid tank operation for the original location.")
    try:
        gsv, nsv, lt, mt = [float(quantities.get(key, quantities.get(key.removesuffix("Bbl"))))
                            for key in ("gsvBbl", "nsvBbl", "lt", "mt")]
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(422, "Provide numeric GSV, NSV, LT and MT quantities.")
    check(all(isfinite(q) and q >= 0 for q in (gsv, nsv, lt, mt)) and nsv <= gsv,
          "Stock must be finite and nonnegative, with NSV no greater than GSV.")


def replay(db, tx, row, entry, maker, reviewer=None, remarks=None):
    """Use normal edit and workflow rules. The caller owns the transaction boundary."""
    verify_source(db, tx, row)
    access(db, maker, tx, HIST_REQUEST)
    source = jsonable_encoder(build_operation_entry_response(tx, db))
    check(not source["linked_ticket_id"] and not entry.linked_ticket_id,
          "Linked receiver tickets require movement review.")
    identity = tuple(getattr(tx, key) for key in IDENTITY)
    original_date = tx.operation_date
    fields = {v.field_code: v.field_value for v in entry.values}
    old_fields = {v["field_code"]: v["field_value"] for v in source["values"]}
    check(len(fields) == len(entry.values) and old_fields.keys() <= fields.keys()
          and "linked_ticket_id" not in fields,
          "Missing or duplicate fields. Check the original template.")
    tank = is_tank_gauging_transaction(db, tx)
    chain = []
    if tank:
        check(lock_tank_for_posting(db, tx), "Original tank is missing.")
        validate_snapshot(db, tx, fields)
        chain = db.query(Ledger).filter(
            func.lower(Ledger.location_code) == tx.origin_location_code.lower(),
            func.lower(Ledger.tank_asset_code) == tx.primary_asset_code.lower(),
            Ledger.status.in_(["Active", "Correction Hold"]),
        ).order_by(Ledger.id).with_for_update().all()
        check(all(item.status == "Active" for item in chain), "Resolve the tank correction hold first.")
        active = [item for item in chain if item.transaction_id == tx.id]
        check(len(active) == 1 and active[0].tank_asset_code == tx.primary_asset_code,
              "The original active stock ledger is missing or ambiguous. Reconcile it first.")
    else:
        check("tank_gauging_payload" not in fields and not db.query(Ledger.id).filter_by(transaction_id=tx.id).first(),
              "Unexpected tank ledger or payload. Check the ticket template.")
    before = stock_state(chain)
    tx.status = "Draft"
    db.add(OperationTransactionStatusHistory(
        transaction_id=tx.id, old_status="Approved", new_status="Draft",
        changed_by=get_current_user_display_name(maker), remarks=row.request_number,
        changed_at=datetime.now(),
    ))
    db.flush()
    edited = _update_operation_entry(tx.id, entry, maker, db)
    # Current forms pair sender with origin and receiver with destination. Preserve legacy blanks.
    tx.sender_location_code = source["transaction"].get("sender_location_code")
    tx.receiver_location_code = source["transaction"].get("receiver_location_code")
    check(identity == tuple(getattr(tx, key) for key in IDENTITY),
          "Keep the original template, operation, asset, product and locations.")
    updated = {v["field_code"]: v["field_value"] for v in edited["values"]}
    check(updated.keys() == fields.keys(), "Template changed. Check all ticket fields.")
    # Keep template field codes distinct from transaction metadata.
    metadata = ("operation_date", "operation_start_datetime", "operation_end_datetime")
    old = {"fields": old_fields, **{k: source["transaction"].get(k) for k in (*metadata, "remarks")}}
    new = {"fields": updated, **{k: jsonable_encoder(getattr(tx, k)) for k in metadata},
           "remarks": entry.transaction.remarks}
    changes = {k: [old.get(k), v] for k, v in new.items() if old.get(k) != v}
    check(changes, "No ticket values changed.")
    _update_operation_transaction_status(tx.id, OperationTransactionStatusUpdate(
        status="Submitted", review_confirmed=True, remarks=row.request_number), maker, db)
    if tank:
        active[0].status = "Reversed"
        db.flush()
    if reviewer:
        _update_operation_transaction_status(tx.id, OperationTransactionStatusUpdate(
            status="Approved", review_confirmed=True, remarks=f"{row.request_number} {remarks}"), reviewer, db)
    elif tank:
        # A preview cannot grant the requester approval rights. Only simulate stock.
        tx.status = "Approved"
        create_tank_stock_ledger_from_approved_transaction(db, tx, maker)
    db.flush()
    after = stock_state(chain)
    ids = {tx.id}
    dates = {original_date, tx.operation_date}
    if tank and before[tx.id]["accounting_date"]:
        dates.add(before[tx.id]["accounting_date"])
    balances = []
    for key, current in after.items():
        check(current["status"] == "Active", "Stock reactivation failed.")
        if current != before[key]:
            # The ordinary report clamps wrong-direction movements to zero.
            # Reject them here so a correction cannot silently lose a delta.
            direction = {"IN": 1, "OUT": -1}.get(current["tank_operation_sign"])
            if direction:
                for unit in ("nsv_bbl", "gsv_bbl"):
                    change = current[f"stock_{unit}"] - current[f"previous_stock_{unit}"]
                    check(change * direction >= -0.000001,
                          f"Stock change contradicts the movement direction on {current['ticket_number']}.")
            ids.add(key)
            dates.update(item[k] for item in (before[key], current)
                         for k in ("operation_date", "accounting_date") if item[k])
            balances.append({"ticket": current["ticket_number"], "changes": {
                k: [before[key][k], v] for k, v in current.items() if before[key][k] != v}})
    check_movements(db, ids)
    runs = reconcile(db, tx, ids, {date.fromisoformat(str(day)) for day in dates}, row)
    return {"changes": changes, "balances": balances, "draft_runs": runs, "stock_rows_checked": len(chain)}


def transition(db, user, row, status, remarks, impact):
    previous = row.status
    row.status = status
    row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    create_audit_log(
        db=db, current_user=user, module_name="Operation Transaction Correction",
        action=status, entity_type="ApprovedTransactionCorrectionRequest", entity_id=row.id,
        entity_label=row.request_number, operation_number=row.operation_number, ticket_number=row.ticket_number,
        old_status=previous, new_status=status, remarks=remarks,
        request_path=f"/operation-transactions/{row.transaction_id}/historical-corrections/{row.id}/revision",
        details={"transaction_id": row.transaction_id, "requester_id": row.requested_by_user_id,
                 "applied": status == APPLIED, "impact": impact},
    )
    db.commit()
    return {"status": status, "impact": impact}


@router.get("/revision")
def read_revision(transaction_id: int, request_id: int, user: User = Depends(get_current_user_from_token),
                  db: Session = Depends(get_db)):
    tx, row = context(db, user, transaction_id, request_id)
    revision = db.get(HistoricalRevision, request_id)
    if revision:
        return {"status": row.status, "impact": revision.impact, "remarks": revision.decision_remarks}
    check(row.status == HIST_APPROVED and user.id == row.requested_by_user_id,
          "Only the authorized requester can prepare the edit.")
    verify_source(db, tx, row)
    check_movements(db, [tx.id])
    return {"entry": build_operation_entry_response(tx, db)}


@router.post("/revision")
def propose_revision(transaction_id: int, request_id: int, entry: OperationEntryCreate,
                     user: User = Depends(get_current_user_from_token), db: Session = Depends(get_db)):
    tx, row = context(db, user, transaction_id, request_id, lock=True)
    if user.id != row.requested_by_user_id:
        raise HTTPException(403, "Only the original requester can submit changes")
    check(row.status == HIST_APPROVED, "Authorization is no longer open.")
    original = jsonable_encoder(build_operation_entry_response(tx, db))
    proposal = entry.model_dump(mode="json")
    preview = db.begin_nested()
    try:
        impact = replay(db, tx, row, entry, user)
    finally:
        preview.rollback()
    db.add(HistoricalRevision(request_id=row.id, original=original, proposal=proposal, impact=impact))
    return transition(db, user, row, HIST_SUBMITTED, row.reason, impact)


@router.post("/revision/decision")
def decide_revision(transaction_id: int, request_id: int, decision: HistoricalCorrectionDecision,
                    user: User = Depends(get_current_user_from_token), db: Session = Depends(get_db)):
    tx, row = context(db, user, transaction_id, request_id, lock=True)
    if user.id == row.requested_by_user_id:
        raise HTTPException(403, "A different reviewer must decide this revision")
    revision = db.get(HistoricalRevision, request_id)
    remarks = decision.remarks.strip()
    check(remarks, "Enter review remarks.")
    check(row.status in (HIST_APPROVED, HIST_SUBMITTED), "Request already decided.")
    try:
        if decision.approve:
            check(row.status == HIST_SUBMITTED and revision, "Review a submitted revision first.")
            check(revision.original == jsonable_encoder(build_operation_entry_response(tx, db)),
                  "The original ticket changed. Reject and request a fresh review.")
            impact = replay(db, tx, row, OperationEntryCreate.model_validate(revision.proposal),
                            db.get(User, row.requested_by_user_id), user, remarks)
            check(impact == revision.impact, "Accounting impact changed. Reject and request a fresh review.")
        if revision:
            revision.decided_by = user.id
            revision.decided_at = datetime.now(timezone.utc).replace(tzinfo=None)
            revision.decision_remarks = remarks
        return transition(db, user, row, APPLIED if decision.approve else HIST_REJECTED,
                          remarks, revision.impact if revision else None)
    except Exception:
        db.rollback()
        raise
