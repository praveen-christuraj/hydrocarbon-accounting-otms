from datetime import date, datetime, timedelta, timezone

from app.models import (
    AuditLog, OperationTask, OperationTransactionStatusHistory, TankStockLedger,
)
from app.services.transaction_helpers import transaction_has_pending_correction_request
from tests.test_pagination_performance import _seed_template, _seed_gauging
from tests.test_tracking_party_visibility import _make_user

VIEW = "View Operation Transaction"
REQUEST = "Request Historical Ticket Correction"
REVIEW = "Review Historical Ticket Correction"
STANDARD = "Request Approved Transaction Correction"
QUEUE = "/operation-transactions/historical-corrections/pending"
BODY = dict(historical=True, request_type="Quantity Correction",
            suggested_action="Reopen for Edit", reason="Recheck gauge against survey")
DECISION = dict(approve=True, remarks="Verified survey record")


def _ticket(db, age=365):
    tx = _seed_gauging(db, _seed_template(db), "OP-CORR", date(2020, 1, 1))
    approved = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=age)
    db.add(OperationTransactionStatusHistory(
        transaction_id=tx.id, new_status="Approved", changed_at=approved,
    ))
    db.commit()
    return tx, f"/operation-transactions/{tx.id}"


def test_review_is_independent_audited_and_has_no_stock_effect(client, db):
    tx, url = _ticket(db)
    ledger = TankStockLedger(
        transaction_id=tx.id, ticket_number="OP-CORR", operation_number=tx.operation_number,
        location_code="AGGE", tank_asset_code=tx.primary_asset_code, operation_date=tx.operation_date,
        tank_operation_code="IN", tank_operation_label="Receipt", tank_operation_category="Receipt",
        tank_operation_sign="IN", stock_nsv_bbl=1000, running_balance_nsv_bbl=1000,
    )
    db.add(ledger)
    requester, maker = _make_user(db, client, "maker", [VIEW, REQUEST, REVIEW, STANDARD], ["AGGE"])
    reviewer, checker = _make_user(db, client, "checker", [VIEW, REVIEW], ["AGGE"])
    outsider, _ = _make_user(db, client, "outside", [VIEW, REVIEW, REQUEST], ["UTP"])
    create = url + "/correction-requests"
    detail = client.get(url, headers=requester).json()
    assert datetime.fromisoformat(detail["correction_deadline"]).utcoffset() == timedelta(0)
    assert detail["correction_window_expired"] is True
    assert client.post(create, headers=outsider, json=BODY).status_code == 403
    assert client.post(create, headers=reviewer, json=BODY).status_code == 403
    assert client.post(create, headers=requester, json={**BODY, "reason": "  "}).status_code == 400
    assert client.post(create, headers=requester, json={**BODY, "historical": False}).status_code == 400
    response = client.post(create, headers=requester, json=BODY)
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["status"] == "Historical Pending" and row["task_id"] is None
    assert not transaction_has_pending_correction_request(db, tx.id)
    assert client.post(create, headers=requester, json=BODY).status_code == 400
    for user in (requester, outsider):
        assert client.get(QUEUE, headers=user).json()["rows"] == []
    assert client.get(QUEUE, headers=reviewer).json()["rows"][0]["transaction_id"] == tx.id
    decide = f"{url}/historical-corrections/{row['id']}/decision"
    for user in (requester, outsider):
        assert client.post(decide, headers=user, json=DECISION).status_code == 403
    assert client.post(decide, headers=reviewer, json=dict(approve=False, remarks=" ")).status_code == 422
    approved = client.post(decide, headers=reviewer, json=DECISION)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "Historical Approved"
    assert approved.json()["admin_user_id"] == checker.id
    assert client.post(decide, headers=reviewer, json=DECISION).status_code == 409
    assert client.post(create, headers=requester, json=BODY).status_code == 400
    assert client.get(QUEUE, headers=reviewer).json()["rows"] == []
    assert client.get(create, headers=requester).json()[0]["admin_remarks"] == DECISION["remarks"]
    db.expire_all()
    assert tx.status == "Approved" and ledger.status == "Active"
    assert ledger.running_balance_nsv_bbl == ledger.stock_nsv_bbl == 1000
    assert db.query(OperationTask).count() == 0
    audit = db.query(AuditLog).filter_by(entity_label=row["request_number"]).order_by(AuditLog.id).all()
    assert [a.new_status for a in audit] == ["Historical Pending", "Historical Approved"]
    assert audit[1].details["requester_id"] == maker.id and not audit[1].details["applied"]


def test_rejection_allows_resubmission_and_stale_approval_is_blocked(client, db):
    tx, url = _ticket(db)
    maker, _ = _make_user(db, client, "maker", [VIEW, REQUEST], ["AGGE"])
    reviewer, _ = _make_user(db, client, "checker", [VIEW, REVIEW], ["AGGE"])
    create = url + "/correction-requests"
    row = client.post(create, headers=maker, json=BODY).json()
    decide = f"{url}/historical-corrections/{row['id']}/decision"
    assert client.get(QUEUE, headers=maker).status_code == 403
    assert client.post(decide, headers=maker, json=DECISION).status_code == 403
    tx.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    assert client.post(decide, headers=reviewer, json=DECISION).status_code == 409
    rejected = client.post(decide, headers=reviewer, json=dict(approve=False, remarks="Stale"))
    assert rejected.json()["status"] == "Historical Rejected"
    assert client.post(create, headers=maker, json=BODY).json()["status"] == "Historical Pending"
    assert len(client.get(create, headers=maker).json()) == 2


def test_recent_approval_still_uses_standard_revoke_task(client, db):
    tx, url = _ticket(db, age=0)
    maker, _ = _make_user(db, client, "maker", [VIEW, REQUEST, STANDARD], ["AGGE"])
    create = url + "/correction-requests"
    assert client.post(create, headers=maker, json=BODY).status_code == 409
    normal = client.post(create, headers=maker, json={**BODY, "historical": False})
    assert normal.status_code == 200, normal.text
    assert normal.json()["status"] == "Pending Admin Review"
    assert normal.json()["task_id"] and transaction_has_pending_correction_request(db, tx.id)


def test_legacy_ticket_uses_updated_time_and_ordinary_approval_never_grants_history(client, db):
    tx = _seed_gauging(db, _seed_template(db), "OP-OLD", date(2020, 1, 1))
    tx.updated_at = datetime(2020, 1, 2)
    url = f"/operation-transactions/{tx.id}"
    ordinary, _ = _make_user(db, client, "ordinary", [VIEW, STANDARD, "Approve Operation Transaction"], ["AGGE"])
    detail = client.get(url, headers=ordinary).json()
    assert detail["correction_window_expired"]
    assert datetime.fromisoformat(detail["correction_deadline"]).date() == date(2020, 1, 3)
    assert client.post(url + "/correction-requests", headers=ordinary, json=BODY).status_code == 403
    assert client.get(QUEUE, headers=ordinary).status_code == 403
    maker, _ = _make_user(db, client, "maker", [VIEW, REQUEST], ["AGGE"])
    created = client.post(url + "/correction-requests", headers=maker, json=BODY)
    assert created.status_code == 200, created.text
    assert created.json()["status"] == "Historical Pending"
