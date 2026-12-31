from datetime import date, time

from app.models import (
    Asset, HistoricalRevision, Location, LocationAccountingDaySetting, LocationOperationAvailability,
    OperationTask, OperationTemplate, OperationTemplateField, OperationTransactionValue, OperationTransactionStatusHistory, TankOperation, TankStockLedger,
)
from app.models_reconciliation import ReconciliationRun
from app.routers.reports import create_tank_stock_ledger_from_approved_transaction
from tests.test_historical_corrections import BODY, DECISION, VIEW, REQUEST, REVIEW, _ticket, _make_user
from tests.test_pagination_performance import _seed_gauging


def setup_revision(db, client, *, standard=False):
    tx, url = _ticket(db)
    following = _seed_gauging(db, db.get(OperationTemplate, tx.operation_template_id), "NEXT", date(2020, 1, 2), 1300)
    db.add_all([
        Asset(asset_code=tx.primary_asset_code, asset_name="Tank 1", asset_type_code="TANK", asset_scope="Local"),
        Location(location_name="Agge", location_code="AGGE", location_type="Terminal"),
        LocationOperationAvailability(location_code="AGGE", operation_type_code="TANK_OPS"),
        LocationAccountingDaySetting(location_code="AGGE", day_start_time=time(0), day_end_time=time(23, 59),
                                     effective_from=date(2010, 1, 1)),
        OperationTemplateField(template_id=tx.operation_template_id, field_name="Gauge", field_code="tank_gauging_payload",
                               data_type="JSON", input_mode="System", calculation_role="Payload"),
        TankOperation(location_code="AGGE", operation_code="RECEIPT", operation_label="Receipt",
                      operation_category="RECEIPT", operation_sign="IN"),
    ])
    db.flush()
    if standard:
        template = db.get(OperationTemplate, tx.operation_template_id)
        template.entry_layout_type = "Standard Form"
        template.calculation_engine = "None"
        field = db.query(OperationTemplateField).one()
        field.field_code, field.data_type, field.input_mode = "reference", "Text", "Manual"
        for value in db.query(OperationTransactionValue).all():
            value.field_code, value.field_value, value.data_type = "reference", "old", "Text"
    else:
        for ticket in (tx, following):
            create_tank_stock_ledger_from_approved_transaction(db, ticket)
    db.commit()
    maker, _ = _make_user(db, client, "maker", [VIEW, REQUEST, REVIEW, "Edit Operation Entry",
                         "Review Operation Transaction", "Submit Operation Transaction"], ["AGGE"])
    reviewer, _ = _make_user(db, client, "checker", [VIEW, REVIEW, "Review Operation Transaction",
                            "Approve Operation Transaction"], ["AGGE"])
    row = client.post(url + "/correction-requests", headers=maker, json=BODY).json()
    prefix = f"{url}/historical-corrections/{row['id']}"
    response = client.post(prefix + "/decision", headers=reviewer, json=DECISION)
    assert response.status_code == 200, response.text
    url = prefix + "/revision"
    response = client.get(url, headers=maker)
    assert response.status_code == 200, response.text
    entry = response.json()["entry"]
    if standard:
        entry["values"][0]["field_value"] = "new"
    else:
        entry["values"][0]["field_value"]["calculated"].update(nsvBbl=1100, gsvBbl=1110)
    return tx, url, maker, reviewer, entry


def ledger(db):
    db.expire_all()
    return [(r.stock_nsv_bbl, r.previous_stock_nsv_bbl) for r in db.query(TankStockLedger).order_by(TankStockLedger.id)]


def test_preview_then_independent_approval(db, client):
    tx, url, maker, reviewer, entry = setup_revision(db, client)
    original = ledger(db)
    assert client.post(url, headers=reviewer, json=entry).status_code == 403
    response = client.post(url, headers=maker, json=entry)
    assert response.status_code == 200, response.text
    assert ledger(db) == original
    assert tx.status == "Approved" and db.query(OperationTask).count() == 0
    assert db.query(OperationTransactionStatusHistory).count() == 1
    assert client.post(url, headers=maker, json=entry).status_code == 409
    impact = client.get(url, headers=reviewer).json()["impact"]
    assert impact["balances"][1]["changes"]["previous_stock_nsv_bbl"] == [1000, 1100]
    assert client.post(url + "/decision", headers=maker, json=DECISION).status_code == 403
    result = client.post(url + "/decision", headers=reviewer, json=DECISION)
    assert result.status_code == 200, result.text
    assert ledger(db) == [(1100, original[0][1]), (1300, 1100)]
    assert tx.status == "Approved" and db.query(HistoricalRevision).one().decided_by
    assert db.query(OperationTransactionStatusHistory).count() == 4
    assert client.post(url + "/decision", headers=reviewer, json=DECISION).status_code == 409


def test_stale_preview_and_rejection_preserve_approval(db, client):
    tx, url, maker, reviewer, entry = setup_revision(db, client)
    original = ledger(db)
    run = ReconciliationRun(run_number="LOCK", stage="STOCK", location_code="AGGE", status="APPROVED",
                            period_start=date(2020, 1, 2), period_end=date(2020, 1, 3))
    db.add(run)
    db.commit()
    blocked = client.post(url, headers=maker, json=entry)
    assert blocked.status_code == 409 and "LOCK" in blocked.text, blocked.text
    run.status = "DRAFT"
    db.commit()
    response = client.post(url, headers=maker, json=entry)
    assert response.status_code == 200, response.text
    db.expire_all()
    assert run.is_stale == "No"
    db.query(TankStockLedger).order_by(TankStockLedger.id.desc()).first().previous_stock_nsv_bbl = 999
    db.commit()
    result = client.post(url + "/decision", headers=reviewer, json=DECISION)
    assert result.status_code == 409 and "impact changed" in result.text, result.text
    assert ledger(db)[0] == original[0] and tx.status == "Approved"
    assert run.is_stale == "No" and db.query(OperationTask).count() == 0
    result = client.post(url + "/decision", headers=reviewer, json=dict(approve=False, remarks="Changed"))
    assert result.json()["status"] == "Historical Rejected"


def test_invalid_direction_and_linked_successor_are_blocked(db, client):
    from app.models import MovementMapping, MovementMappingItem

    tx, url, maker, reviewer, entry = setup_revision(db, client)
    original = ledger(db)
    quantities = entry["values"][0]["field_value"]["calculated"]
    quantities.update(nsvBbl=1500, gsvBbl=1510)
    result = client.post(url, headers=maker, json=entry)
    assert result.status_code == 409 and "direction" in result.text, result.text
    quantities.update(nsvBbl=1100, gsvBbl=1110)
    mapping = MovementMapping(mapping_type="TRANSFER", reference_number="MOV-77", location_code="AGGE", status="CLOSED")
    db.add(mapping)
    db.flush()
    successor = db.query(TankStockLedger).filter_by(operation_number="NEXT").one()
    db.add(MovementMappingItem(mapping_id=mapping.id, transaction_id=successor.transaction_id, role="SOURCE"))
    db.commit()
    result = client.post(url, headers=maker, json=entry)
    assert result.status_code == 409 and "MOV-77" in result.text, result.text
    assert ledger(db) == original and tx.status == "Approved"
    assert db.query(HistoricalRevision).count() == 0


def test_date_change_reorders_stock_and_invalidates_draft(db, client):
    import pytest
    from app.services.reconciliation_workflow import ReconciliationError, submit_run

    tx, url, maker, reviewer, entry = setup_revision(db, client)
    run = ReconciliationRun(run_number="OLD", stage="STOCK", location_code="AGGE", status="DRAFT",
                            period_start=date(2020, 1, 1), period_end=date(2020, 1, 2))
    db.add(run)
    db.commit()
    payload = entry["values"][0]["field_value"]
    payload["inputs"].update(gaugingDate="2020-01-03", gaugingTime="12:00")
    payload["calculated"].update(nsvBbl=1500, gsvBbl=1510)
    result = client.post(url, headers=maker, json=entry)
    assert result.status_code == 200, result.text
    assert result.json()["impact"]["draft_runs"] == ["OLD"]
    result = client.post(url + "/decision", headers=reviewer, json=DECISION)
    assert result.status_code == 200, result.text
    assert ledger(db) == [(1500, 1300), (1300, 0)]
    assert tx.operation_date == date(2020, 1, 3) and run.is_stale == "Yes"
    with pytest.raises(ReconciliationError, match="Evidence changed"):
        submit_run(db, run, current_user=None)


def test_standard_form_rechecks_requester_before_applying(db, client):
    from app.models import User

    tx, url, maker, reviewer, entry = setup_revision(db, client, standard=True)
    response = client.post(url, headers=maker, json=entry)
    assert response.status_code == 200, response.text
    user = db.query(User).filter_by(username="maker").one()
    user.status = "Inactive"
    db.commit()
    result = client.post(url + "/decision", headers=reviewer, json=DECISION)
    assert result.status_code == 403, result.text
    assert db.query(OperationTransactionValue).filter_by(transaction_id=tx.id).one().field_value == "old"
    user.status = "Active"
    db.commit()
    result = client.post(url + "/decision", headers=reviewer, json=DECISION)
    assert result.status_code == 200, result.text
    assert db.query(OperationTransactionValue).filter_by(transaction_id=tx.id).one().field_value == "new"
    assert ledger(db) == []
