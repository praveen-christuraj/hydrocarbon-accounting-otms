from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import func
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    ApprovedTransactionCorrectionRequest,
    OperationTask,
    OperationTransaction,
    TankStockLedger,
    User,
)
from app.schemas import (
    ApprovedTransactionCorrectionRequestCreate,
    HistoricalCorrectionDecision,
    ApprovedTransactionCorrectionRequestResponse,
)
from app.dependencies.auth import get_current_user_from_token
from app.dependencies.permissions import (
    ensure_location_in_user_scope,
    require_user_permission,
    user_has_permission,
    get_user_location_codes,
    user_has_location_access,
)
from app.services.audit_service import create_audit_log
from app.utils.helpers import (
    clean_optional_text,
    get_transaction_ticket_number,
    get_current_user_display_name,
)
from app.config import APPROVED_TRANSACTION_STATUS, APPROVED_CORRECTION_WINDOW_HOURS
from app.services.transaction_helpers import (
    generate_operation_task_number,
    add_operation_task_event,
    approved_transaction_not_on_correction_hold,
    transaction_has_pending_correction_request,
    build_correction_request_response,
    create_approved_transaction_revoke_task,
    ensure_approved_correction_window_open,
    correction_deadline,
)

router = APIRouter(prefix="/operation-transactions", tags=["Correction Requests"])


# Only the standard pending status activates stock holds and revoke tasks.
HIST_SUBMITTED = "Historical Submitted"
HIST_PENDING = "Historical Pending"
HIST_APPROVED = "Historical Approved"
HIST_REJECTED = "Historical Rejected"
HIST_REQUEST = "Request Historical Ticket Correction"
HIST_REVIEW = "Review Historical Ticket Correction"


def generate_correction_request_number(db: Session):
    today = datetime.now().strftime("%Y%m%d")
    prefix = f"CORR-{today}"
    count = (
        db.query(ApprovedTransactionCorrectionRequest)
        .filter(ApprovedTransactionCorrectionRequest.request_number.ilike(f"{prefix}%"))
        .count()
    )
    return f"{prefix}-{count + 1:04d}"


def _rebuild_tank_stock_running_balances(
    db: Session,
    location_code: str,
    tank_asset_code: str,
    product_name: str | None,
):
    from app.routers.reports import rebuild_tank_stock_running_balances as _r
    _r(db=db, location_code=location_code, tank_asset_code=tank_asset_code, product_name=product_name)


def reverse_tank_stock_ledger_for_revoked_transaction(
    db: Session,
    transaction: OperationTransaction,
):
    rows = (
        db.query(TankStockLedger)
        .filter(
            TankStockLedger.transaction_id == transaction.id,
            TankStockLedger.status.in_(["Active", "Correction Hold"]),
        )
        .all()
    )

    group_keys = set()
    for row in rows:
        row.status = "Reversed"
        row.updated_at = datetime.now()
        group_keys.add((row.location_code, row.tank_asset_code))

    for location_code, tank_asset_code in group_keys:
        _rebuild_tank_stock_running_balances(
            db=db,
            location_code=location_code,
            tank_asset_code=tank_asset_code,
            product_name=None,
        )

    return {
        "reversed_rows": len(rows),
        "groups_rebuilt": len(group_keys),
    }


def set_tank_stock_ledger_correction_hold(
    db: Session,
    transaction: OperationTransaction,
):
    rows = (
        db.query(TankStockLedger)
        .filter(
            TankStockLedger.transaction_id == transaction.id,
            TankStockLedger.status == "Active",
        )
        .all()
    )

    group_keys = set()
    for row in rows:
        row.status = "Correction Hold"
        row.updated_at = datetime.now()
        group_keys.add((row.location_code, row.tank_asset_code))

    for location_code, tank_asset_code in group_keys:
        _rebuild_tank_stock_running_balances(
            db=db,
            location_code=location_code,
            tank_asset_code=tank_asset_code,
            product_name=None,
        )

    return {
        "held_rows": len(rows),
        "groups_rebuilt": len(group_keys),
    }


def restore_tank_stock_ledger_from_correction_hold(
    db: Session,
    transaction: OperationTransaction,
):
    rows = (
        db.query(TankStockLedger)
        .filter(
            TankStockLedger.transaction_id == transaction.id,
            TankStockLedger.status == "Correction Hold",
        )
        .all()
    )

    group_keys = set()
    for row in rows:
        row.status = "Active"
        row.updated_at = datetime.now()
        group_keys.add((row.location_code, row.tank_asset_code))

    for location_code, tank_asset_code in group_keys:
        _rebuild_tank_stock_running_balances(
            db=db,
            location_code=location_code,
            tank_asset_code=tank_asset_code,
            product_name=None,
        )

    return {
        "restored_rows": len(rows),
        "groups_rebuilt": len(group_keys),
    }


@router.post(
    "/{transaction_id}/correction-requests",
    response_model=ApprovedTransactionCorrectionRequestResponse,
)
def create_approved_transaction_correction_request(
    transaction_id: int,
    request: ApprovedTransactionCorrectionRequestCreate,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    if request.historical:
        require_user_permission(current_user, "View Operation Transaction", db)
        require_user_permission(current_user, HIST_REQUEST, db)
    elif not (
        user_has_permission(current_user, "Request Approved Transaction Correction", db)
        or user_has_permission(current_user, "Approve Operation Transaction", db)
    ):
        raise HTTPException(
            status_code=403,
            detail="Permission required: Request Approved Transaction Correction or Approve Operation Transaction",
        )

    transaction = (
        db.query(OperationTransaction)
        .filter(OperationTransaction.id == transaction_id)
        .with_for_update()
        .first()
    )
    if not transaction:
        raise HTTPException(status_code=404, detail="Operation transaction not found")
    if request.historical:
        if not user_has_location_access(current_user, db, transaction.origin_location_code):
            raise HTTPException(status_code=403, detail="Origin location is outside your scope")
    else:
        ensure_location_in_user_scope(current_user, db, transaction.origin_location_code, "Origin location")
    if transaction.status != APPROVED_TRANSACTION_STATUS:
        raise HTTPException(
            status_code=400,
            detail="Only Approved transactions can be marked for correction",
        )
    if request.historical:
        deadline = correction_deadline(db, transaction)
        if datetime.now(timezone.utc) <= deadline:
            raise HTTPException(status_code=409, detail="Use the standard correction window for this ticket")
    else:
        ensure_approved_correction_window_open(db, transaction)

    request_type = clean_optional_text(request.request_type)
    suggested_action = clean_optional_text(request.suggested_action)
    reason = clean_optional_text(request.reason)
    if not request_type:
        raise HTTPException(status_code=400, detail="Correction type is required")
    if not suggested_action:
        raise HTTPException(status_code=400, detail="Suggested action is required")
    if not reason:
        raise HTTPException(status_code=400, detail="Reason is required")

    if len(request_type) > 80 or len(suggested_action) > 80:
        raise HTTPException(status_code=422, detail="Correction type and action are limited to 80 characters")

    existing = (
        db.query(ApprovedTransactionCorrectionRequest)
        .filter(
            ApprovedTransactionCorrectionRequest.transaction_id == transaction.id,
            ApprovedTransactionCorrectionRequest.status.in_(
                ["Pending Admin Review", HIST_PENDING, HIST_APPROVED, HIST_SUBMITTED]
            ),
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=400,
            detail="A correction request is already pending review or awaiting accounting checks",
        )

    correction_request = ApprovedTransactionCorrectionRequest(
        request_number=f"HIST-{uuid4().hex}" if request.historical else generate_correction_request_number(db),
        transaction_id=transaction.id,
        ticket_number=get_transaction_ticket_number(transaction),
        operation_number=transaction.operation_number,
        request_type=request_type,
        suggested_action=suggested_action,
        reason=reason,
        status=HIST_PENDING if request.historical else "Pending Admin Review",
        requested_by_user_id=current_user.id,
        requested_by_display=get_current_user_display_name(current_user),
        requested_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(correction_request)
    db.flush()

    if request.historical:
        create_audit_log(
            db=db, current_user=current_user, module_name="Operation Transaction Correction",
            action=HIST_REQUEST, entity_type="ApprovedTransactionCorrectionRequest",
            entity_id=correction_request.id, entity_label=correction_request.request_number,
            ticket_number=correction_request.ticket_number, operation_number=transaction.operation_number,
            new_status=HIST_PENDING, remarks=reason,
            request_path=f"/operation-transactions/{transaction_id}/correction-requests",
            details={"transaction_id": transaction.id, "requester_id": current_user.id,
                     "request_type": request_type, "suggested_action": suggested_action,
                     "correction_deadline": deadline, "ticket_updated_at": transaction.updated_at,
                     "ticket_status": transaction.status, "applied": False},
        )
        db.commit()
        db.refresh(correction_request)
        return build_correction_request_response(correction_request)

    task = create_approved_transaction_revoke_task(
        db=db,
        transaction=transaction,
        correction_request=correction_request,
        current_user=current_user,
    )

    ledger_hold_result = set_tank_stock_ledger_correction_hold(
        db=db,
        transaction=transaction,
    )

    create_audit_log(
        db=db,
        module_name="Operation Transaction Correction",
        action="Request Approved Transaction Correction",
        current_user=current_user,
        entity_type="ApprovedTransactionCorrectionRequest",
        entity_id=correction_request.id,
        entity_label=correction_request.request_number,
        ticket_number=get_transaction_ticket_number(transaction),
        operation_number=transaction.operation_number,
        old_status=transaction.status,
        new_status=transaction.status,
        remarks=reason,
        request_path=f"/operation-transactions/{transaction_id}/correction-requests",
        details={
            "transaction_id": transaction.id,
            "task_id": task.id,
            "request_type": request_type,
            "suggested_action": suggested_action,
            "reason": reason,
            "correction_window_hours": APPROVED_CORRECTION_WINDOW_HOURS,
            "ledger_hold_result": ledger_hold_result,
        },
    )

    create_audit_log(
        db=db,
        module_name="Tank Stock Ledger",
        action="Hold Ledger Rows On Correction Request",
        current_user=current_user,
        entity_type="OperationTransaction",
        entity_id=transaction.id,
        entity_label=get_transaction_ticket_number(transaction),
        ticket_number=get_transaction_ticket_number(transaction),
        operation_number=transaction.operation_number,
        remarks="Derived tank stock ledger rows placed on correction hold",
        request_path=f"/operation-transactions/{transaction_id}/correction-requests",
        details=ledger_hold_result,
    )

    create_audit_log(
        db=db,
        module_name="Operation Task",
        action="Create Approved Transaction Revoke Task",
        current_user=current_user,
        entity_type="OperationTask",
        entity_id=task.id,
        entity_label=task.task_number,
        ticket_number=task.ticket_number,
        operation_number=task.operation_number,
        new_status=task.status,
        remarks="Admin revoke task created from approved transaction correction request",
        request_path=f"/operation-transactions/{transaction_id}/correction-requests",
        details={
            "correction_request_id": correction_request.id,
            "request_number": correction_request.request_number,
            "assigned_role_ids": task.assigned_role_ids_json,
        },
    )

    db.commit()
    db.refresh(correction_request)
    return build_correction_request_response(correction_request)


@router.get(
    "/{transaction_id}/correction-requests",
    response_model=list[ApprovedTransactionCorrectionRequestResponse],
)
def get_transaction_correction_requests(
    transaction_id: int,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Operation Transaction", db)
    # Object-level check: the permission is granted per location scope, so a
    # caller who can view transactions in one terminal must not be able to read
    # the correction history of a transaction belonging to another.
    transaction = (
        db.query(OperationTransaction)
        .filter(OperationTransaction.id == transaction_id)
        .first()
    )
    if not transaction:
        raise HTTPException(status_code=404, detail="Operation transaction not found")
    ensure_location_in_user_scope(
        current_user, db, transaction.origin_location_code, "Origin location"
    )
    rows = (
        db.query(ApprovedTransactionCorrectionRequest)
        .filter(ApprovedTransactionCorrectionRequest.transaction_id == transaction_id)
        .order_by(
            ApprovedTransactionCorrectionRequest.created_at.desc(),
            ApprovedTransactionCorrectionRequest.id.desc(),
        )
        .all()
    )
    return [build_correction_request_response(row) for row in rows]


@router.get("/historical-corrections/pending")
def pending_historical_corrections(
    page: int = 1,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Operation Transaction", db)
    require_user_permission(current_user, HIST_REVIEW, db)
    request = ApprovedTransactionCorrectionRequest
    query = (
        db.query(request, OperationTransaction.origin_location_code)
        .join(OperationTransaction, OperationTransaction.id == request.transaction_id)
        .filter(request.status.in_([HIST_PENDING, HIST_SUBMITTED]), request.requested_by_user_id != current_user.id)
    )
    allowed = get_user_location_codes(current_user, db)
    if allowed is not None:
        query = query.filter(func.lower(func.trim(OperationTransaction.origin_location_code)).in_(allowed))

    size = 20
    rows = query.order_by(request.id).offset((max(page, 1) - 1) * size).limit(size + 1).all()
    return {
        "has_more": len(rows) > size,
        "rows": [
            {"status": row.status, "request_number": row.request_number, "transaction_id": row.transaction_id,
             "ticket_number": row.ticket_number, "location_code": location,
             "request_type": row.request_type, "requested_by_display": row.requested_by_display}
            for row, location in rows[:size]
        ],
    }


@router.post(
    "/{transaction_id}/historical-corrections/{request_id}/decision",
    response_model=ApprovedTransactionCorrectionRequestResponse,
)
def decide_historical_correction(
    transaction_id: int,
    request_id: int,
    decision: HistoricalCorrectionDecision,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Operation Transaction", db)
    require_user_permission(current_user, HIST_REVIEW, db)
    remarks = clean_optional_text(decision.remarks)
    if not remarks:
        raise HTTPException(status_code=422, detail="Review remarks are required")

    transaction = db.query(OperationTransaction).filter_by(id=transaction_id).with_for_update().first()
    if not transaction:
        raise HTTPException(status_code=404, detail="Operation transaction not found")
    if not user_has_location_access(current_user, db, transaction.origin_location_code):
        raise HTTPException(status_code=403, detail="Origin location is outside your scope")
    row = (
        db.query(ApprovedTransactionCorrectionRequest)
        .filter_by(id=request_id, transaction_id=transaction_id)
        .with_for_update().first()
    )
    if not row or row.status != HIST_PENDING:
        raise HTTPException(status_code=409, detail="No pending historical request for this ticket")
    if not row.requested_by_user_id or row.requested_by_user_id == current_user.id:
        raise HTTPException(status_code=403, detail="A different reviewer must decide this request")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if decision.approve and (
        transaction.status != APPROVED_TRANSACTION_STATUS
        or transaction.updated_at > row.requested_at
        or correction_deadline(db, transaction).replace(tzinfo=None) >= row.requested_at
        or transaction_has_pending_correction_request(db, transaction.id)
    ):
        raise HTTPException(status_code=409, detail="Ticket changed or on hold. Reject and request a fresh review.")

    # Approval records authorization only. No revoke task, edit or ledger mutation.
    row.status = HIST_APPROVED if decision.approve else HIST_REJECTED
    row.admin_action = "Approved for accounting checks" if decision.approve else "Rejected"
    row.admin_user_id = current_user.id
    row.admin_remarks = remarks
    row.admin_action_at = row.updated_at = now
    create_audit_log(
        db=db, current_user=current_user, module_name="Operation Transaction Correction",
        action="Approve Historical Ticket Correction" if decision.approve else "Reject Historical Ticket Correction",
        entity_type="ApprovedTransactionCorrectionRequest", entity_id=row.id,
        entity_label=row.request_number, ticket_number=row.ticket_number, operation_number=row.operation_number,
        old_status=HIST_PENDING, new_status=row.status, remarks=remarks,
        request_path=f"/operation-transactions/{transaction_id}/historical-corrections/{request_id}/decision",
        details={"transaction_id": transaction_id, "reviewer_id": current_user.id,
                 "requester_id": row.requested_by_user_id, "applied": False},
    )
    db.commit()
    db.refresh(row)
    return build_correction_request_response(row)
