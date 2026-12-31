"""Personal display order. Accounting and workflow services never use these settings."""
from datetime import date
from decimal import Decimal, InvalidOperation
from heapq import nlargest, nsmallest

from app.models import PersonalTableView


def read_view(db, user, module):
    row = db.get(PersonalTableView, (user.id, module))
    return row.settings if row else {}


def _value_key(value):
    if isinstance(value, date):
        return (1, value.isoformat())
    text = str(value).strip()
    try:
        number = Decimal(text)
        if number.is_finite():
            return (0, number)
    except InvalidOperation:
        pass
    return (1, text.casefold())


def sorted_page(items, value, descending, start, size):
    """Keep only the requested prefix. Ties retain chronological order, blanks last."""
    def key(item):
        cell = value(item)
        if cell is None or not str(cell).strip():
            return (-1 if descending else 2, "")
        return _value_key(cell)

    select = nlargest if descending else nsmallest
    return select(start + size, items, key=key)[start:]


def summary_sort_key(column, locations, assets):
    """Resolve common sort keys without constructing a full report row."""
    from app.services.operation_datetime import format_time_hhmm
    from app.utils.helpers import get_transaction_ticket_number

    def lookup(mapping, code, attr):
        item = mapping.get(str(code or "").strip().lower())
        return getattr(item, attr, "")

    return {
        "transaction_id": lambda tx, dates: tx.id,
        "ticket_number": lambda tx, dates: get_transaction_ticket_number(tx),
        "operation_number": lambda tx, dates: tx.operation_number,
        "accounting_date": lambda tx, dates: dates[3] or dates[0] or tx.operation_date,
        "operation_date": lambda tx, dates: dates[0] or tx.operation_date,
        "gauging_date": lambda tx, dates: dates[0] or tx.operation_date,
        "gauging_time": lambda tx, dates: format_time_hhmm(dates[1]) if dates[1] else "",
        "location_code": lambda tx, dates: tx.origin_location_code,
        "location_name": lambda tx, dates: lookup(locations, tx.origin_location_code, "location_name"),
        "tank_asset_code": lambda tx, dates: tx.primary_asset_code,
        "tank_asset_name": lambda tx, dates: lookup(assets, tx.primary_asset_code, "asset_name"),
        "product_name": lambda tx, dates: tx.product_name,
        "status": lambda tx, dates: tx.status,
        "created_at": lambda tx, dates: tx.created_at,
        "created_by": lambda tx, dates: tx.created_by,
    }.get(column)
