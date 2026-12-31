"""
Shared helper module for trip/tracking operations.

Consolidates functions that were duplicated across:
  - barge_trip_tracking.py
  - operation_transactions.py
  - shuttle_fso_voyages.py
  - operation_entries.py

All functions preserve their original behavior. Where two different
implementations existed (e.g. build_multitank_comparison_json) the
canonical v2 implementation from barge_trip_tracking.py is used, and
the v1 implementation is kept under a versioned name.
"""

from datetime import datetime
import math

from fastapi import HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.models import (
    Trip,
    TripEvent,
    TripComparison,
    OperationTransaction,
    OperationTransactionValue,
    ShuttleVoyage,
    FSOVoyage,
    User,
)
from app.schemas import TripEventCreate
from app.services.operation_datetime import (
    resolve_transaction_operation_datetime_from_db as _resolve_payload_operation_datetime,
)
from app.utils.helpers import (
    clean_optional_text,
    get_transaction_ticket_number,
    get_current_user_display_name,
    get_location_name_by_code,
    get_asset_by_code,
)
from app.services.audit_service import create_audit_log
from app.services.tracking_links import get_linked_sender_transaction_id
from app.services.transaction_helpers import (
    get_transaction_value_text,
    require_approved_transaction_for_tracking,
    resolve_barge_event_type_from_ticket,
    transaction_has_pending_correction_request,
)
from app.config import APPROVED_TRANSACTION_STATUS
from app.services.asset_family import FAMILY_BARGE, resolve_ticket_family
from app.services.tracking_config import (
    MODULE_BARGE,
    is_ticket_captured,
)


# ---------------------------------------------------------------------------
# Shared shuttle/FSO helpers
# ---------------------------------------------------------------------------

def iter_tracking_payloads(db: Session, transactions, field_code: str):
    """Yield one raw payload per scoped ticket in input order, including missing payloads."""
    for start in range(0, len(transactions), 500):
        batch = transactions[start:start + 500]
        values = db.query(
            OperationTransactionValue.transaction_id, OperationTransactionValue.field_value
        ).filter(
            OperationTransactionValue.transaction_id.in_([tx.id for tx in batch]),
            OperationTransactionValue.field_code == field_code,
        ).order_by(OperationTransactionValue.id)
        payloads = {}
        for ticket_id, value in values:
            payloads.setdefault(ticket_id, value)
        for tx in batch:
            yield tx, payloads.get(tx.id)


def _sf(v):
    try:
        return float(v or 0.0)
    except Exception:
        return 0.0


def _abs_qty(net_stock, net_water):
    try:
        return abs(float(net_stock or 0.0)) + abs(float(net_water or 0.0))
    except Exception:
        return 0.0


def _norm(v):
    return str(v or "").strip().upper()


def _norm_op(v):
    return str(v or "").strip().lower()


def _op_code(meta):
    return _norm((meta or {}).get("vessel_operation_code"))


def _op_label(meta):
    return _norm((meta or {}).get("vessel_operation_label"))


def _is_loading(meta):
    code = _op_code(meta)
    if code == "LOADING":
        return True
    label = _op_label(meta)
    return ("LOADING" in label) and ("UNLOADING" not in label)


def _is_sts_in(meta):
    code = _op_code(meta)
    if code == "STS_IN":
        return True
    label = _op_label(meta)
    return "STS IN" in label or "STS_IN" in label


def _is_sts_out(meta):
    code = _op_code(meta)
    if code == "STS_OUT":
        return True
    label = _op_label(meta)
    return "STS OUT" in label or "STS_OUT" in label


def _is_unloading(meta):
    code = _op_code(meta)
    if code == "UNLOADING":
        return True
    label = _op_label(meta)
    return ("UNLOADING" in label) or ("UNLOAD" in label)


def _is_top_up(meta):
    code = _op_code(meta)
    if code == "TOP_UP":
        return True
    label = _op_label(meta)
    return ("TOP UP" in label) or ("TOP-UP" in label) or ("TOP_UP" in label)


def shuttle_movement_totals(meta, net_stock, net_water):
    """Shared classification for tracking, dashboard and XLSX.

    Receipts include STS-in; discharge means unloading to FSO. STS-out is
    reported separately so transfers are accounted for without inflating the
    quantity delivered to FSO.
    """
    qty = _abs_qty(net_stock, net_water)
    receipt = (_is_loading(meta) or _is_sts_in(meta) or _is_top_up(meta)) and not _is_unloading(meta)
    return {
        "net_receipt_bbl": qty if receipt else 0.0,
        "net_discharge_bbl": qty if _is_unloading(meta) and not _is_sts_out(meta) else 0.0,
        "transfer_in_bbl": qty if _is_sts_in(meta) else 0.0,
        "transfer_out_bbl": qty if _is_sts_out(meta) else 0.0,
    }


# ---------------------------------------------------------------------------
# Trip helpers (barge)
# ---------------------------------------------------------------------------

def get_trip_by_convoy_or_none(db: Session, convoy_number: str | None):
    """Look up a Trip by convoy number. Returns None if not found."""
    if not convoy_number:
        return None
    return db.query(Trip).filter(Trip.convoy_number.ilike(clean_optional_text(convoy_number) or "")).first()


def ensure_trip_not_closed(trip: Trip | None):
    """Raise HTTPException if the trip is CLOSED."""
    if trip is None:
        return
    if str(trip.status or "").strip().upper() == "CLOSED":
        raise HTTPException(
            status_code=400,
            detail="Trip is CLOSED for this convoy. Reopen the trip to continue.",
        )


# ---------------------------------------------------------------------------
# Barge trip / timeline self-healing
#
# Approved barge tickets must always be usable from Barge Tracking, even when
# the Trip row or its timeline events were never written (tickets approved
# before auto-creation existed, approvals made outside the status endpoint,
# convoys whose trip row was removed, etc). These helpers rebuild the trip
# and its timeline from the approved tickets instead of failing with
# "Trip not found for this convoy number".
# ---------------------------------------------------------------------------


def is_barge_transaction(db: Session, transaction: OperationTransaction) -> bool:
    """
    True when the ticket is captured by Barge Tracking.

    When Barge Tracking is configured (Tracking Module Configuration) the
    operation type decides: an Active barge mapping captures the ticket, an
    unconfigured operation type is not captured (the same rule Tanker Tracking
    applies). Without configuration the legacy rule applies and the ticket's
    asset family is resolved from the configuration, the asset type / asset
    masters, the operation type and the entry layout - an installation whose
    barge asset type is a custom code such as 'YADE' is recognised instead of
    requiring the literal word "barge".
    """
    captured = is_ticket_captured(db, MODULE_BARGE, transaction)
    if captured is not None:
        return bool(captured)

    return resolve_ticket_family(db, transaction) == FAMILY_BARGE


def get_approved_barge_transactions_for_convoy(
    db: Session,
    convoy_number: str | None,
):
    """Approved barge tickets of a convoy, oldest first."""
    convoy = clean_optional_text(convoy_number)
    if convoy is None:
        return []

    transactions = (
        db.query(OperationTransaction)
        .filter(
            OperationTransaction.convoy_number.ilike(convoy),
            OperationTransaction.status == APPROVED_TRANSACTION_STATUS,
        )
        .order_by(
            OperationTransaction.operation_date.asc(),
            OperationTransaction.id.asc(),
        )
        .all()
    )

    return [tx for tx in transactions if is_barge_transaction(db, tx)]


def _next_trip_event_sequence(db: Session, trip: Trip) -> int:
    max_seq = (
        db.query(func.max(TripEvent.sequence_no))
        .filter(TripEvent.trip_id == trip.id)
        .scalar()
    )
    return (max_seq or 0) + 1


BARGE_EVENT_TYPES = [
    "LOAD_1",
    "LOAD_2_TOPUP",
    "UNLOAD",
    "STS",
    "STS_OUT",
    "STS_IN",
    "SHUTTLE_RECEIPT",
]


def _explicit_barge_event_type(db: Session, transaction: OperationTransaction):
    """
    Stage stored on the ticket itself (``barge_event_type`` value field), or
    None. The stage is captured on the entry screen per ticket - Tracking
    Module Configuration maps operation types only, so one operation type can
    carry any stage (LOAD_1 / UNLOAD / STS / ...) from any location.
    """
    stage = get_transaction_value_text(db, transaction.id, "barge_event_type")

    if not stage:
        return None

    stage_upper = stage.strip().upper()

    return stage_upper if stage_upper in BARGE_EVENT_TYPES else None


def _barge_event_type_for_transaction(
    db: Session,
    transaction: OperationTransaction,
    linked_sender_id: int | None,
) -> str | None:
    """
    Stage the timeline event of a barge ticket must carry, or None when it has
    to fall back to the first-load default.

    A ticket created against an approved sender ticket is the receiving side of
    the movement, so a missing stage on it becomes UNLOAD instead of a load.
    """
    stage = _explicit_barge_event_type(db, transaction)
    if stage is not None:
        return stage

    resolved = resolve_barge_event_type_from_ticket(db, transaction)
    if resolved is not None:
        return resolved

    if linked_sender_id is not None:
        return "UNLOAD"

    return None


def _default_load_event_type(db: Session, trip: Trip, asset_code: str) -> str:
    """First load of a barge is LOAD_1, later loads are top-ups."""
    previous_load = (
        db.query(TripEvent)
        .filter(
            TripEvent.trip_id == trip.id,
            TripEvent.asset_code == asset_code,
            TripEvent.event_type.in_(["LOAD_1", "LOAD_2_TOPUP"]),
        )
        .first()
    )
    return "LOAD_2_TOPUP" if previous_load else "LOAD_1"


def ensure_trip_event_for_transaction(
    db: Session,
    trip: Trip,
    transaction: OperationTransaction,
    current_user: User | None = None,
    remarks: str | None = None,
):
    """
    Make sure an approved barge ticket has a timeline event.

    Existing events are completed (never overwritten when already set) so
    manual corrections survive a rebuild. Returns (event, changed).
    """
    asset_code = str(transaction.primary_asset_code or "").strip()
    location_code = clean_optional_text(transaction.origin_location_code)
    # Timeline moment = date/time entered in the ticket payload (multi-tank
    # before date/time for barges); legacy metadata / now only as fallback.
    event_datetime = (
        _resolve_payload_operation_datetime(db, transaction) or datetime.now()
    )

    linked_sender_id = get_linked_sender_transaction_id(db, transaction.id)

    existing_event = (
        db.query(TripEvent)
        .filter(TripEvent.operation_transaction_id == transaction.id)
        .first()
    )

    if existing_event:
        changed = False

        if asset_code and str(existing_event.asset_code or "").strip() != asset_code:
            existing_event.asset_code = asset_code
            changed = True

        if location_code and clean_optional_text(existing_event.location_code) is None:
            existing_event.location_code = location_code
            changed = True

        if existing_event.event_datetime is None:
            existing_event.event_datetime = event_datetime
            changed = True

        explicit_stage = _explicit_barge_event_type(db, transaction)
        resolved_stage = _barge_event_type_for_transaction(
            db, transaction, linked_sender_id
        )
        existing_stage = str(existing_event.event_type or "").strip().upper()

        if resolved_stage and (
            not existing_stage
            or (explicit_stage is not None and explicit_stage != existing_stage)
        ):
            existing_event.event_type = resolved_stage
            changed = True

        if changed:
            existing_event.updated_at = datetime.now()

        return existing_event, changed

    event_type = _barge_event_type_for_transaction(
        db, transaction, linked_sender_id
    ) or _default_load_event_type(db, trip, asset_code)

    new_event = TripEvent(
        trip_id=trip.id,
        event_type=event_type,
        location_code=location_code,
        asset_code=asset_code,
        operation_transaction_id=transaction.id,
        sequence_no=_next_trip_event_sequence(db, trip),
        event_datetime=event_datetime,
        created_by=get_current_user_display_name(current_user) or "System",
        remarks=clean_optional_text(remarks) or "Auto-created from Approved barge ticket",
    )

    db.add(new_event)
    db.flush()

    return new_event, True


def ensure_barge_trip_timeline(
    db: Session,
    convoy_number: str | None,
    current_user: User | None = None,
    remarks: str | None = None,
):
    """
    Rebuild/repair a barge trip timeline from approved barge tickets.

    Returns (trip, changed). `trip` is None when the convoy has neither a
    trip nor any approved barge ticket (a genuinely unknown convoy).
    """
    convoy = clean_optional_text(convoy_number)
    if convoy is None:
        return None, False

    transactions = get_approved_barge_transactions_for_convoy(db, convoy)

    trip = db.query(Trip).filter(Trip.convoy_number.ilike(convoy)).first()

    if trip is None and not transactions:
        return None, False

    changed = False

    if trip is None:
        primary_asset_code = str(transactions[0].primary_asset_code or "").strip() or None

        trip = Trip(
            convoy_number=convoy,
            primary_barge_asset_code=primary_asset_code,
            status="OPEN",
            created_by=get_current_user_display_name(current_user) or "System",
            remarks=clean_optional_text(remarks)
            or "Auto-created from Approved barge tickets",
        )
        db.add(trip)
        db.flush()
        changed = True

    for transaction in transactions:
        event, event_changed = ensure_trip_event_for_transaction(
            db=db,
            trip=trip,
            transaction=transaction,
            current_user=current_user,
        )

        if not event_changed:
            continue

        changed = True

        is_receiving_ticket = (
            str(event.event_type or "").strip().upper() == "UNLOAD"
            or get_linked_sender_transaction_id(db, transaction.id) is not None
        )
        if not is_receiving_ticket:
            continue

        try:
            ensure_barge_unload_comparison(
                db=db,
                trip=trip,
                asset_code=event.asset_code,
                unload_tx=transaction,
                current_user=current_user,
                remarks="Auto-created while rebuilding the barge timeline",
            )
        except HTTPException:
            # No approved load ticket to compare against yet - the timeline
            # is still usable, the comparison is created later.
            continue

    return trip, changed


# ---------------------------------------------------------------------------
# Shuttle / FSO voyage helpers
# ---------------------------------------------------------------------------

def get_shuttle_voyage_by_key(db: Session, location_code: str, shuttle_number: str, shuttle_asset_code: str):
    """Look up a ShuttleVoyage by its composite key."""
    lc = clean_optional_text(location_code)
    sn = clean_optional_text(shuttle_number)
    ac = clean_optional_text(shuttle_asset_code)
    if not lc or not sn or not ac:
        return None
    return (
        db.query(ShuttleVoyage)
        .filter(
            ShuttleVoyage.location_code.ilike(lc),
            ShuttleVoyage.shuttle_number.ilike(sn),
            ShuttleVoyage.shuttle_asset_code.ilike(ac),
        )
        .first()
    )


def ensure_shuttle_voyage_not_closed(voyage: ShuttleVoyage | None):
    """Raise HTTPException if the shuttle voyage is CLOSED."""
    if not voyage:
        return
    if str(voyage.status or "").strip().upper() == "CLOSED":
        raise HTTPException(
            status_code=400,
            detail="Shuttle voyage is CLOSED for this key. Reopen the voyage to continue.",
        )


def get_or_create_shuttle_voyage_v1(
    db: Session,
    location_code: str,
    shuttle_number: str,
    shuttle_asset_code: str,
    current_user: User,
):
    """
    Version 1: Used by shuttle_fso_voyages.py.
    Creates ShuttleVoyage with location_code, shuttle_number, shuttle_asset_code as the key.
    """
    voyage = get_shuttle_voyage_by_key(db, location_code, shuttle_number, shuttle_asset_code)
    if voyage:
        return voyage

    created_by_display = get_current_user_display_name(current_user)
    voyage = ShuttleVoyage(
        location_code=str(location_code).strip(),
        shuttle_number=str(shuttle_number).strip(),
        shuttle_asset_code=str(shuttle_asset_code).strip(),
        status="OPEN",
        created_by=created_by_display,
        remarks=None,
    )
    db.add(voyage)
    db.flush()
    return voyage


def get_fso_voyage_by_key(db: Session, location_code: str, shuttle_number: str, fso_asset_code: str):
    """Look up an FSOVoyage by its composite key."""
    lc = clean_optional_text(location_code)
    sn = clean_optional_text(shuttle_number)
    ac = clean_optional_text(fso_asset_code)
    if not lc or not sn or not ac:
        return None
    return (
        db.query(FSOVoyage)
        .filter(
            FSOVoyage.location_code.ilike(lc),
            FSOVoyage.shuttle_number.ilike(sn),
            FSOVoyage.fso_asset_code.ilike(ac),
        )
        .first()
    )


def ensure_fso_voyage_not_closed(voyage: FSOVoyage | None):
    """Raise HTTPException if the FSO voyage is CLOSED."""
    if not voyage:
        return
    if str(voyage.status or "").strip().upper() == "CLOSED":
        raise HTTPException(
            status_code=400,
            detail="FSO voyage is CLOSED for this key. Reopen the voyage to continue.",
        )


def get_or_create_fso_voyage(
    db: Session,
    location_code: str,
    shuttle_number: str,
    fso_asset_code: str,
    current_user: User,
):
    """Look up or create an FSOVoyage."""
    voyage = get_fso_voyage_by_key(db, location_code, shuttle_number, fso_asset_code)
    if voyage:
        return voyage

    created_by_display = get_current_user_display_name(current_user)
    voyage = FSOVoyage(
        location_code=str(location_code).strip(),
        shuttle_number=str(shuttle_number).strip(),
        fso_asset_code=str(fso_asset_code).strip(),
        status="OPEN",
        created_by=created_by_display,
        remarks=None,
    )
    db.add(voyage)
    db.flush()
    return voyage


def get_or_create_shuttle_voyage_v2(
    db: Session,
    convoy_number: str,
    shuttle_asset_code: str,
    location_code: str,
    current_user: User,
    request_path: str | None = None,
):
    """
    Version 2: Used by operation_transactions.py (and operation_entries.py
    when a Shuttle Tracking ticket is saved).

    The ShuttleVoyage composite key is location_code + shuttle_number +
    shuttle_asset_code. Tickets store the shuttle number in the
    convoy_number column, so the value arrives here as `convoy_number`.
    """
    if not convoy_number:
        raise HTTPException(
            status_code=400,
            detail="Shuttle number (convoy number) is required for Shuttle Tracking.",
        )

    created_by_display = get_current_user_display_name(current_user)

    existing = get_shuttle_voyage_by_key(
        db,
        location_code=location_code,
        shuttle_number=convoy_number,
        shuttle_asset_code=shuttle_asset_code,
    )

    if existing:
        return existing

    voyage = ShuttleVoyage(
        location_code=str(location_code).strip(),
        shuttle_number=str(convoy_number).strip(),
        shuttle_asset_code=str(shuttle_asset_code).strip(),
        status="OPEN",
        created_by=created_by_display,
        remarks=None,
    )
    db.add(voyage)
    db.flush()

    create_audit_log(
        db=db,
        module_name="Shuttle Voyage",
        action="Create Shuttle Voyage",
        current_user=current_user,
        entity_type="ShuttleVoyage",
        entity_id=voyage.id,
        entity_label=f"{location_code}-{shuttle_asset_code}-{convoy_number}",
        operation_number=None,
        remarks="Auto-created for Shuttle Tracking voyage",
        request_path=request_path or "/operation-entries",
        details={
            "shuttle_number": convoy_number,
            "shuttle_asset_code": shuttle_asset_code,
            "location_code": location_code,
        },
    )

    return voyage


# ---------------------------------------------------------------------------
# Multi-tank payload extraction (v2 — canonical version from barge_trip_tracking.py)
# ---------------------------------------------------------------------------

def load_multi_tank_payload(db: Session, transaction_id: int):
    """
    Load multi_tank_payload from operation_transaction_values.
    Handles both dict and JSON string stored values.
    """
    row = (
        db.query(OperationTransactionValue)
        .filter(
            OperationTransactionValue.transaction_id == transaction_id,
            OperationTransactionValue.field_code == "multi_tank_payload",
        )
        .first()
    )
    if not row or row.field_value is None:
        return None
    if isinstance(row.field_value, dict):
        return row.field_value
    try:
        import json
        return json.loads(str(row.field_value))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Multi-tank comparison (v2 — canonical version from barge_trip_tracking.py)
# ---------------------------------------------------------------------------

def resolve_comparison_stages(comparison_type: str):
    """Determine which stage is 'left' and 'right' based on comparison type."""
    t = (comparison_type or "").upper()
    left_stage = "after"
    right_stage = "before"
    if "UNLOAD_BEFORE_VS_UNLOAD_AFTER" in t:
        left_stage = "before"
        right_stage = "after"
    if "LOAD_PREV_VS_LOAD_CURRENT" in t:
        left_stage = "after"
        right_stage = "before"
    if "LOAD_AFTER_VS_UNLOAD_BEFORE" in t:
        left_stage = "after"
        right_stage = "before"
    return left_stage, right_stage


def get_payload_stage(payload: dict, stage_key: str):
    """Extract inputs, per_tank, and totals for a given stage from the payload."""
    inputs = (payload.get("inputs") or {}).get(stage_key) or {}
    per_tank = (payload.get("perTank") or {}).get(stage_key) or {}
    totals = (payload.get("calculated") or {}).get(stage_key) or {}
    return {
        "inputs": inputs,
        "per_tank": per_tank,
        "totals": totals,
    }


def build_multitank_seal_checks(left_payload: dict, right_payload: dict):
    """Compare temporary seals between left (after) and right (before) payloads."""
    def norm(v):
        return str(v or "").strip()

    left_temp = (((left_payload.get("seals") or {}).get("after") or {}).get("temporary") or {})
    right_seal_stages = right_payload.get("seals") or {}
    # The current entry layout persists observed receiver seals under after;
    # older payloads may contain an explicit before snapshot, which wins.
    right_stage = right_seal_stages.get("before")
    if right_stage is None:
        right_stage = right_seal_stages.get("after") or {}
    right_temp = right_stage.get("temporary") or {}

    seal_fields = [
        ("C1", "sealC1"),
        ("C2", "sealC2"),
        ("M1", "sealM1"),
        ("M2", "sealM2"),
    ]

    checks = []
    for seal_name, key in seal_fields:
        sender_val = norm(left_temp.get(key))
        receiver_val = norm(right_temp.get(key))
        status = "MATCH"
        if sender_val == "" and receiver_val == "":
            status = "MISSING_BOTH"
        elif sender_val == "":
            status = "MISSING_SENDER"
        elif receiver_val == "":
            status = "MISSING_RECEIVER"
        elif sender_val != receiver_val:
            status = "MISMATCH"
        checks.append({
            "seal_name": seal_name,
            "sender": sender_val,
            "receiver": receiver_val,
            "status": status,
        })

    seal_mismatch = any(
        c["status"] in ("MISMATCH", "MISSING_SENDER", "MISSING_RECEIVER")
        for c in checks
    )
    return checks, seal_mismatch


def build_multitank_permanent_seal_checks(left_payload: dict, right_payload: dict):
    """
    Compare the permanent (master) tank seals captured on both tickets.

    The entry layout stores the tank master seals per position as
    ``seals.after.tankSeals[tank][position]`` = {master, observed}. The left
    (after) ticket is the sender snapshot and the right (before) ticket is the
    receiver snapshot, so the report can print master vs both observations and
    flag a seal that was opened or replaced in between.
    """
    def norm(v):
        return str(v or "").strip()

    left_seals = (
        ((left_payload.get("seals") or {}).get("after") or {}).get("tankSeals") or {}
    )
    right_seal_stages = right_payload.get("seals") or {}
    right_stage = right_seal_stages.get("before")
    if right_stage is None:
        right_stage = right_seal_stages.get("after") or {}
    right_seals = right_stage.get("tankSeals") or {}

    tank_ids = sorted(
        {
            str(tank_id).strip()
            for tank_id in list(left_seals.keys()) + list(right_seals.keys())
            if str(tank_id).strip()
        }
    )

    seal_positions = ["MH1", "MH2", "LOCK", "DIPHATCH"]

    checks = []

    for tank_id in tank_ids:
        left_tank = left_seals.get(tank_id) or {}
        right_tank = right_seals.get(tank_id) or {}

        for position in seal_positions:
            left_cell = left_tank.get(position) or {}
            right_cell = right_tank.get(position) or {}

            master = norm(left_cell.get("master") or right_cell.get("master"))
            left_observed = norm(left_cell.get("observed"))
            right_observed = norm(right_cell.get("observed"))

            if not left_observed and not right_observed:
                status = "MISSING_BOTH"
            elif not left_observed:
                status = "MISSING_SENDER"
            elif not right_observed:
                status = "MISSING_RECEIVER"
            elif left_observed != right_observed:
                status = "MISMATCH"
            elif master and master != left_observed:
                status = "MISMATCH"
            else:
                status = "MATCH"

            checks.append(
                {
                    "tank_id": tank_id,
                    "seal_name": position,
                    "master": master,
                    "sender": left_observed,
                    "receiver": right_observed,
                    "status": status,
                }
            )

    mismatch = any(
        check["status"] in ("MISMATCH", "MISSING_SENDER", "MISSING_RECEIVER")
        for check in checks
    )

    return checks, mismatch


def build_multitank_comparison_json_v2(
    left_tx: OperationTransaction,
    right_tx: OperationTransaction,
    comparison_type: str,
    left_payload: dict,
    right_payload: dict,
):
    """
    Version 2: Full barge MTR comparison using perTank/calculated/inputs structure.
    Used by barge_trip_tracking.py.
    """
    left_stage, right_stage = resolve_comparison_stages(comparison_type)
    l = get_payload_stage(left_payload, left_stage)
    r = get_payload_stage(right_payload, right_stage)

    tank_ids = set()
    tank_ids.update((left_payload.get("meta") or {}).get("tankIds") or [])
    tank_ids.update((right_payload.get("meta") or {}).get("tankIds") or [])
    tank_ids.update(list((l["per_tank"] or {}).keys()))
    tank_ids.update(list((r["per_tank"] or {}).keys()))
    tank_ids = [str(x) for x in tank_ids if str(x).strip()]
    tank_ids.sort()

    per_tank_rows = []
    for tid in tank_ids:
        lp = (l["per_tank"] or {}).get(tid) or {}
        rp = (r["per_tank"] or {}).get(tid) or {}
        per_tank_rows.append({
            "tank_id": tid,
            "left": {
                "total_dip": lp.get("totalDip", 0),
                "water_dip": lp.get("waterDip", 0),
                "tov": lp.get("tovCorrected", 0),
                "fw": lp.get("fwCorrected", 0),
            },
            "right": {
                "total_dip": rp.get("totalDip", 0),
                "water_dip": rp.get("waterDip", 0),
                "tov": rp.get("tovCorrected", 0),
                "fw": rp.get("fwCorrected", 0),
            },
            "delta": {
                "tov": (lp.get("tovCorrected", 0) or 0) - (rp.get("tovCorrected", 0) or 0),
                "fw": (lp.get("fwCorrected", 0) or 0) - (rp.get("fwCorrected", 0) or 0),
            },
        })

    def pick_totals(obj: dict):
        keys = [
            "TOV", "FW", "GOV", "GSV", "BSW", "NSV", "LT", "MT",
            "API60", "VCF", "ltFactor", "table11Method",
        ]
        return {k: obj.get(k) for k in keys if k in obj}

    left_totals = pick_totals(l["totals"] or {})
    right_totals = pick_totals(r["totals"] or {})

    def optional_number(value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    delta_totals = {}
    for k in ["TOV", "FW", "GOV", "GSV", "BSW", "NSV", "LT", "MT"]:
        left_value = optional_number(left_totals.get(k))
        right_value = optional_number(right_totals.get(k))
        delta_totals[k] = (
            left_value - right_value
            if left_value is not None and right_value is not None
            else None
        )

    seal_checks, seal_mismatch = build_multitank_seal_checks(left_payload, right_payload)

    permanent_seal_checks, permanent_seal_mismatch = (
        build_multitank_permanent_seal_checks(left_payload, right_payload)
    )

    summary_json = {
        "comparison_type": comparison_type,
        "asset_code": left_tx.primary_asset_code,
        "seal_checks": seal_checks,
        "seal_mismatch": seal_mismatch,
        "permanent_seal_checks": permanent_seal_checks,
        "permanent_seal_mismatch": permanent_seal_mismatch,
        "left": {
            "transaction_id": left_tx.id,
            "ticket_number": get_transaction_ticket_number(left_tx),
            "stage": left_stage,
            "operation_date": str(left_tx.operation_date) if left_tx.operation_date else "",
            "location_code": left_tx.origin_location_code or "",
            "inputs": l["inputs"],
            "totals": left_totals,
        },
        "right": {
            "transaction_id": right_tx.id,
            "ticket_number": get_transaction_ticket_number(right_tx),
            "stage": right_stage,
            "operation_date": str(right_tx.operation_date) if right_tx.operation_date else "",
            "location_code": right_tx.origin_location_code or "",
            "inputs": r["inputs"],
            "totals": right_totals,
        },
        "delta": {"totals": delta_totals},
        "units": {
            "dip": ((left_payload.get("meta") or {}).get("inputXUnit") or "mm"),
            "volume": ((left_payload.get("meta") or {}).get("outputUnit") or ""),
        },
    }

    per_tank_json = {"tanks": per_tank_rows}
    return summary_json, per_tank_json


# ---------------------------------------------------------------------------
# Barge closure readiness check
# ---------------------------------------------------------------------------

def require_barge_tracking_ready_for_closure(trip: Trip, db: Session):
    """Validate that all barges in a convoy have comparisons before allowing closure."""
    # Same ticket set the timeline and voyage list use (configured operation
    # types of Barge Tracking, or the legacy barge asset rule).
    approved_transactions = get_approved_barge_transactions_for_convoy(
        db, trip.convoy_number
    )

    approved_asset_codes = {
        str(tx.primary_asset_code or "").strip()
        for tx in approved_transactions
        if str(tx.primary_asset_code or "").strip()
    }

    if len(approved_asset_codes) == 0:
        raise HTTPException(
            status_code=400,
            detail="Cannot close barge movement because no Approved barge tickets were found.",
        )

    if len(approved_transactions) < 2:
        raise HTTPException(
            status_code=400,
            detail="Cannot close barge movement before both sender and receiver transactions are Approved.",
        )

    comparisons = (
        db.query(TripComparison)
        .filter(TripComparison.trip_id == trip.id)
        .all()
    )

    compared_asset_codes = set()
    for comparison in comparisons:
        if str(comparison.comparison_type or "").strip() != "LOAD_AFTER_vs_UNLOAD_BEFORE":
            continue

        left_tx = (
            db.query(OperationTransaction)
            .filter(OperationTransaction.id == comparison.left_transaction_id)
            .first()
        )
        right_tx = (
            db.query(OperationTransaction)
            .filter(OperationTransaction.id == comparison.right_transaction_id)
            .first()
        )

        if not left_tx or not right_tx:
            continue
        if left_tx.status != APPROVED_TRANSACTION_STATUS:
            continue
        if right_tx.status != APPROVED_TRANSACTION_STATUS:
            continue
        if transaction_has_pending_correction_request(db, left_tx.id):
            continue
        if transaction_has_pending_correction_request(db, right_tx.id):
            continue
        if str(left_tx.primary_asset_code or "").strip().lower() != str(
            right_tx.primary_asset_code or ""
        ).strip().lower():
            continue

        asset_code = str(left_tx.primary_asset_code or "").strip()
        if asset_code:
            compared_asset_codes.add(asset_code)

    pending_asset_codes = sorted(list(approved_asset_codes - compared_asset_codes))
    if pending_asset_codes:
        raise HTTPException(
            status_code=400,
            detail="Cannot close convoy because comparison is pending for barge(s): " + ", ".join(pending_asset_codes),
        )


def ensure_barge_unload_comparison(
    db: Session,
    trip: Trip,
    asset_code: str,
    unload_tx: OperationTransaction,
    current_user: User,
    remarks: str | None = None,
):
    """Auto-create a barge comparison when an UNLOAD event is tagged."""
    if not trip or not unload_tx:
        return None

    require_approved_transaction_for_tracking(unload_tx, "barge comparison", db=db)

    asset = str(asset_code or "").strip()
    if not asset:
        return None

    comparison_type = "LOAD_AFTER_vs_UNLOAD_BEFORE"

    # A receiver ticket created against an approved sender ticket is compared
    # with exactly that sender ticket. Otherwise the latest load on the
    # timeline is the sender side (legacy behaviour).
    linked_sender_id = get_linked_sender_transaction_id(db, unload_tx.id)
    if linked_sender_id is not None:
        left_tx = (
            db.query(OperationTransaction)
            .filter(OperationTransaction.id == linked_sender_id)
            .first()
        )
        if left_tx is None:
            return None
        if str(left_tx.primary_asset_code or "").strip().lower() != asset.lower():
            raise HTTPException(
                status_code=400,
                detail="The linked sender ticket is for a different barge",
            )
    else:
        latest_load_event = (
            db.query(TripEvent)
            .filter(
                TripEvent.trip_id == trip.id,
                TripEvent.asset_code == asset,
                TripEvent.event_type.in_(["LOAD_1", "LOAD_2_TOPUP"]),
                TripEvent.operation_transaction_id.isnot(None),
            )
            .order_by(TripEvent.sequence_no.desc(), TripEvent.id.desc())
            .first()
        )

        if not latest_load_event or not latest_load_event.operation_transaction_id:
            return None

        left_tx = (
            db.query(OperationTransaction)
            .filter(OperationTransaction.id == latest_load_event.operation_transaction_id)
            .first()
        )

    require_approved_transaction_for_tracking(left_tx, "barge comparison", db=db)

    existing = (
        db.query(TripComparison)
        .filter(
            TripComparison.trip_id == trip.id,
            TripComparison.comparison_type == comparison_type,
            TripComparison.left_transaction_id == left_tx.id,
            TripComparison.right_transaction_id == unload_tx.id,
        )
        .first()
    )
    if existing:
        return existing

    left_payload = load_multi_tank_payload(db, left_tx.id)
    right_payload = load_multi_tank_payload(db, unload_tx.id)

    if not left_payload or not right_payload:
        return None

    summary_json, per_tank_json = build_multitank_comparison_json_v2(
        left_tx=left_tx,
        right_tx=unload_tx,
        comparison_type=comparison_type,
        left_payload=left_payload,
        right_payload=right_payload,
    )

    created_by_display = get_current_user_display_name(current_user)

    new_cmp = TripComparison(
        trip_id=trip.id,
        comparison_type=comparison_type,
        left_transaction_id=left_tx.id,
        right_transaction_id=unload_tx.id,
        summary_json=summary_json,
        per_tank_json=per_tank_json,
        created_by=created_by_display,
        remarks=clean_optional_text(remarks) or "Auto-created on UNLOAD event tagging",
    )

    db.add(new_cmp)
    db.flush()

    create_audit_log(
        db=db,
        module_name="Barge Tracking",
        action="Auto Create Barge Comparison",
        current_user=current_user,
        entity_type="TripComparison",
        entity_id=new_cmp.id,
        entity_label=f"{trip.convoy_number} | {asset} | {comparison_type}",
        ticket_number=get_transaction_ticket_number(left_tx),
        operation_number=left_tx.operation_number,
        remarks="Auto-created from trip event tagging",
        request_path="/barge-trip/trip-events",
        details={
            "convoy_number": trip.convoy_number,
            "trip_id": trip.id,
            "asset_code": asset,
            "comparison_type": comparison_type,
            "left_transaction_id": left_tx.id,
            "right_transaction_id": unload_tx.id,
        },
    )

    return new_cmp
