from datetime import date

from app.models import (
    AuditLog, OperationTransaction, OperationTransactionValue, TankerReceiptAcknowledgement,
)
from tests.test_tracking_party_visibility import _make_user, _seed_locations_and_tanker

CLOSE = "/tanker-tracking/close"
PERMS = ["View Tanker Tracking", "Close Tanker Movement", "Acknowledge Shipment Receipt"]


def setup_convoy(db, client):
    _seed_locations_and_tanker(db)
    members = []
    for i in range(1, 4):
        ids = []
        for role in ("LOAD", "RECEIPT"):
            tx = OperationTransaction(
                operation_number=f"OP-{i}-{role}", operation_type_code=f"TANKER_{role}",
                primary_asset_code=f"TANKER_0{i}", primary_asset_type_code="TANKER",
                convoy_number="A_1" if i < 3 else "AX1", origin_location_code="AGGE",
                destination_location_code="UTP", operation_date=date.today(), status="Approved",
            )
            db.add(tx)
            db.flush()
            ids.append(tx.id)
            db.add(OperationTransactionValue(
                transaction_id=tx.id, field_code="tanker_payload", field_name="Tanker", data_type="JSON",
                field_value={"calculated": {"nsvBbl": 100 if role == "LOAD" else 99}},
            ))
        ack = TankerReceiptAcknowledgement(sender_transaction_id=ids[0], convoy_number=tx.convoy_number,
                                            tanker_asset_code=tx.primary_asset_code, receiver_location_code="UTP")
        db.add(ack)
        db.flush()
        if i < 3:
            members.append(dict(acknowledgement_id=ack.id, sender_transaction_id=ids[0],
                                receiver_transaction_id=ids[1]))
    db.commit()
    headers, _ = _make_user(db, client, "closer", PERMS, ["UTP"])
    return headers, dict(convoy_number="a_1", members=members, closure_remarks="Variance reviewed")


def statuses(db):
    db.expire_all()
    return [a.status for a in db.query(TankerReceiptAcknowledgement).order_by(TankerReceiptAcknowledgement.id)]


def test_close_entire_convoy_once(db, client):
    headers, body = setup_convoy(db, client)
    result = client.post(CLOSE, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["closed_count"] == 2
    assert statuses(db) == ["Closed", "Closed", "Acknowledged"]
    a, b = db.query(TankerReceiptAcknowledgement).filter_by(status="Closed").all()
    assert a.closed_at == b.closed_at and a.closed_by == b.closed_by
    assert a.closure_remarks == b.closure_remarks == "Variance reviewed"
    assert client.post(CLOSE, headers=headers, json=body).status_code == 409
    assert client.post(f"/tanker-tracking/acknowledgements/{a.id}/revoke", headers=headers).status_code == 409
    assert db.query(AuditLog).filter_by(action="Close Tanker Movement").count() == 2
    rows = client.get("/tanker-tracking?convoy_number=A_1", headers=headers).json()["rows"]
    assert [r["tracking_status"] for r in rows] == ["CLOSED", "CLOSED"]


def test_no_partial_closure(db, client):
    headers, body = setup_convoy(db, client)
    other, _ = _make_user(db, client, "viewer", ["View Tanker Tracking", "Create Operation Entry"], ["UTP"])
    assert client.post(CLOSE, headers=other, json=body).status_code == 403
    assert client.post(CLOSE, headers=headers, json={"acknowledgement_id": 1}).status_code == 422
    assert client.post(CLOSE, headers=headers, json={**body, "members": body["members"][:1]}).status_code == 409
    ticket = db.get(OperationTransaction, body["members"][1]["receiver_transaction_id"])
    ticket.status = "Submitted"
    db.commit()
    result = client.post(CLOSE, headers=headers, json=body)
    assert result.status_code == 409 and "Submitted" in result.text
    ticket.status = "Approved"
    ticket.destination_location_code = "OTHER"
    db.commit()
    assert client.post(CLOSE, headers=headers, json=body).status_code == 403
    assert statuses(db) == ["Acknowledged"] * 3
    assert db.query(AuditLog).filter_by(action="Close Tanker Movement").count() == 0


def test_reacknowledge_and_finish_legacy_partial_convoy(db, client):
    headers, body = setup_convoy(db, client)
    first, second = body["members"]
    legacy = db.get(TankerReceiptAcknowledgement, first["acknowledgement_id"])
    legacy.status = "Closed"
    legacy.closed_by = "original"
    db.commit()
    result = client.post(f"/tanker-tracking/acknowledgements/{second['acknowledgement_id']}/revoke", headers=headers)
    assert result.status_code == 200, result.text
    assert client.post(CLOSE, headers=headers, json=body).status_code == 409
    result = client.post("/tanker-tracking/acknowledge", headers=headers, json={
        "sender_transaction_id": second["sender_transaction_id"], "receiver_location_code": "UTP"})
    assert result.status_code == 200, result.text
    result = client.post(CLOSE, headers=headers, json=body)
    assert result.status_code == 200 and result.json()["closed_count"] == 1, result.text
    assert legacy.closed_by == "original"


def test_missing_quantity_wrong_link_and_hold_do_not_close_any_tanker(db, client):
    from app.config import CORRECTION_HOLD_STATUS
    from app.models import ApprovedTransactionCorrectionRequest
    from app.services.tracking_links import set_linked_sender_value

    headers, body = setup_convoy(db, client)
    first, second = body["members"]
    receiver = second["receiver_transaction_id"]
    payload = db.query(OperationTransactionValue).filter_by(transaction_id=receiver).one()
    payload.field_value = {"calculated": {}}
    db.commit()
    result = client.post(CLOSE, headers=headers, json=body)
    assert result.status_code == 409 and "NSV" in result.text
    response = client.get("/tanker-tracking?convoy_number=A_1", headers=headers)
    incomplete = response.json()["rows"][1]
    assert incomplete["latest_receiver_ticket"]["nsv_bbl"] is None
    assert incomplete["quantity_comparison"] is None
    payload.field_value = {"calculated": {"nsvBbl": 99}}
    set_linked_sender_value(db, receiver, first["sender_transaction_id"])
    db.commit()
    result = client.post(CLOSE, headers=headers, json=body)
    assert result.status_code == 409 and "different sender" in result.text
    set_linked_sender_value(db, receiver, second["sender_transaction_id"])
    db.add(ApprovedTransactionCorrectionRequest(
        transaction_id=receiver, status=CORRECTION_HOLD_STATUS, request_number="CORR-1",
        request_type="Quantity Correction", suggested_action="Reopen for Edit", reason="Survey discrepancy",
    ))
    db.commit()
    assert client.post(CLOSE, headers=headers, json=body).status_code == 409
    assert statuses(db) == ["Acknowledged"] * 3
