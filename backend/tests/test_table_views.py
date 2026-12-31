from datetime import date

from app.models import PersonalTableView
from app.services.table_views import sorted_page
from tests.test_pagination_performance import _seed_template, _seed_gauging
from tests.test_tracking_party_visibility import _make_user

BASE = "/me/table-views/"
REGISTER = "operation-transactions"
OUT = "out-turn-summary"
TANK = "tank-operation-summary"
PERMISSIONS = ["View Operation Transaction", "View Out-Turn Summary", "View Tank Operation Summary"]


def seed(db):
    template = _seed_template(db)
    for day, name, nsv in [(1, "Bravo", 100), (2, "Alpha", 130), (3, "Charlie", 125)]:
        _seed_gauging(db, template, name, date(2025, 1, day), nsv)
    db.commit()


def test_account_scoped_views_and_reset(db, client):
    seed(db)
    a, _ = _make_user(db, client, "alice", PERMISSIONS, ["AGGE"])
    b, _ = _make_user(db, client, "bob", PERMISSIONS, ["AGGE"])
    view = dict(order=["ticket_number", "operation_date"], hidden=["operation_date"],
                sort_by="ticket_number", descending=False)
    saved = client.put(BASE + REGISTER, headers=a, json=view)
    assert saved.status_code == 200, saved.text
    url = "/operation-transactions/paged?page_size=1"
    assert client.get(url, headers=a).json()["personal_view"] == view
    assert client.get(url, headers=a).json()["rows"][0]["operation_number"] == "Alpha"
    assert client.get(url + "&page=2", headers=a).json()["rows"][0]["operation_number"] == "Bravo"
    assert client.get(url, headers=b).json()["rows"][0]["operation_number"] == "Charlie"
    assert client.get(url, headers=b).json()["personal_view"] == {}
    assert client.get("/" + TANK, headers=a).json()["personal_view"] == {}
    assert client.put(BASE + REGISTER, headers=a, json=dict(order=["field_count"], sort_by="field_count")).is_success
    assert client.get(url, headers=a).json()["rows"][0]["field_count"] == 1
    assert client.put(BASE + REGISTER, headers=a, json={}).is_success
    assert client.get(url, headers=a).json()["rows"][0]["operation_number"] == "Charlie"
    assert db.query(PersonalTableView).count() == 0


def test_display_order_keeps_stock_chronological(db, client):
    seed(db)
    headers, _ = _make_user(db, client, "alice", PERMISSIONS, ["AGGE"])
    for module, key, expected in [(OUT, "previous_nsv", ["Charlie", "Alpha", "Bravo"]),
                                  (TANK, "operation_number", ["Charlie", "Bravo", "Alpha"])]:
        payload = dict(order=[key, "ticket_number"], hidden=["ticket_number"], sort_by=key, descending=True)
        result = client.put(BASE + module, headers=headers, json=payload)
        assert result.status_code == 200, result.text
        for page, number in enumerate(expected, 1):
            data = client.get(f"/{module}?page_size=1&page={page}", headers=headers).json()
            assert data["personal_view"] == payload and data["total_rows"] == 3
            row = data["rows"][0]
            assert row["operation_number"] == number
            if module == OUT and number == "Charlie":
                assert row["previous_nsv"] == 130 and row["net_dispatch_nsv"] == 5


def test_access_and_validation(db, client):
    headers, _ = _make_user(db, client, "alice", PERMISSIONS[:1], ["AGGE"])
    assert client.put(BASE + OUT, headers=headers, json={}).status_code == 403
    assert client.put(BASE + "unknown", headers=headers, json={}).status_code == 404
    for invalid in ({"user_id": 2}, {"order": ["a", "a"]}, {"order": ["a"], "hidden": ["a"]},
                    {"order": ["a"], "sort_by": "b"}):
        assert client.put(BASE + REGISTER, headers=headers, json=invalid).status_code == 422
    assert db.query(PersonalTableView).count() == 0


def test_numeric_sort_blanks_last_and_stable_ties():
    rows = [None, "10", 2, "2", "0", ""]
    assert sorted_page(rows, str_or_none, False, 0, 6) == ["0", 2, "2", "10", None, ""]
    assert sorted_page(rows, str_or_none, True, 0, 4) == ["10", 2, "2", "0"]


def str_or_none(item):
    return item


def test_metadata_sort_expands_only_one_page(db, client, monkeypatch):
    from unittest.mock import Mock
    from app.routers import out_turn_summary, tank_operation_summary

    seed(db)
    headers, _ = _make_user(db, client, "reader", PERMISSIONS, ["AGGE"])
    for module, router, name in [(OUT, out_turn_summary, "_build_row"),
                                 (TANK, tank_operation_summary, "build_tank_operation_summary_row")]:
        spy = Mock(wraps=getattr(router, name))
        monkeypatch.setattr(router, name, spy)
        settings = dict(order=["operation_date"], sort_by="operation_date", descending=True)
        assert client.put(BASE + module, headers=headers, json=settings).is_success
        data = client.get(f"/{module}?page_size=1", headers=headers).json()
        assert spy.call_count == 1 and data["rows"][0]["operation_number"] == "Charlie"
        if module == OUT:
            assert data["rows"][0]["previous_nsv"] == 130
