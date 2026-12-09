"""Accounting-period resolution for reconciliation (owner decision: calendar).

Every period is expressed on **location accounting dates** (payload operation
date/time resolved through the Location Accounting Day Setting) and as a
half-open interval ``[start, end_exclusive)``. Monday-Sunday ISO weeks, calendar
months, quarters and years are used; no fiscal calendar, DST shift or UTC date
is applied (the accounting date is already the local accounting day).

The API always returns the inclusive display end date (``end_exclusive - 1``) so
a user sees e.g. ``2026-12-07 .. 2026-12-13`` for an ISO week.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, asdict
from datetime import date, timedelta

PERIOD_TYPES = ("DAY", "WEEK", "MONTH", "QUARTER", "YEAR", "CUSTOM")

# Guard rails: an interactive reconciliation preview is bounded. Larger ranges
# must be split (never silently truncated).
MAX_PERIOD_DAYS = 366 * 5
MAX_CUSTOM_DAYS = 366 * 2


class PeriodError(ValueError):
    """Raised when a period type or boundary is invalid."""


@dataclass(frozen=True)
class AccountingPeriod:
    period_type: str
    start_date: date
    end_exclusive: date
    label: str

    @property
    def end_inclusive(self) -> date:
        return self.end_exclusive - timedelta(days=1)

    @property
    def days(self) -> int:
        return (self.end_exclusive - self.start_date).days

    @property
    def is_partial(self) -> bool:
        """A period whose end is beyond today is still open (partial preview)."""
        return self.end_inclusive >= date.today()

    def as_dict(self) -> dict:
        payload = asdict(self)
        payload["start_date"] = self.start_date.isoformat()
        payload["end_exclusive"] = self.end_exclusive.isoformat()
        payload["end_inclusive"] = self.end_inclusive.isoformat()
        payload["days"] = self.days
        payload["is_partial"] = self.is_partial
        return payload

    def contains(self, value: date | None) -> bool:
        if value is None:
            return False
        return self.start_date <= value < self.end_exclusive

    def overlaps(self, start: date, end_exclusive: date) -> bool:
        return self.start_date < end_exclusive and start < self.end_exclusive


def _month_label(year: int, month: int) -> str:
    return f"{calendar.month_name[month]} {year}"


def _quarter_label(year: int, quarter: int) -> str:
    return f"Q{quarter} {year}"


def resolve_period(
    period_type: str,
    anchor_date: date,
    end_date: date | None = None,
) -> AccountingPeriod:
    """Resolve a period from an anchor date inside it (or explicit custom range)."""
    period_type = str(period_type or "").strip().upper()
    if period_type not in PERIOD_TYPES:
        raise PeriodError(f"Period type must be one of: {', '.join(PERIOD_TYPES)}")
    if not isinstance(anchor_date, date):
        raise PeriodError("An anchor accounting date is required")

    if period_type == "DAY":
        return AccountingPeriod(
            period_type=period_type,
            start_date=anchor_date,
            end_exclusive=anchor_date + timedelta(days=1),
            label=anchor_date.isoformat(),
        )

    if period_type == "WEEK":
        # ISO week: Monday first, Sunday last (owner decision).
        start = anchor_date - timedelta(days=anchor_date.weekday())
        end = start + timedelta(days=7)
        iso_year, iso_week, _ = anchor_date.isocalendar()
        return AccountingPeriod(
            period_type= period_type,
            start_date=start,
            end_exclusive=end,
            label=f"ISO Week {iso_week:02d}/{iso_year} ({start.isoformat()} to {(end - timedelta(days=1)).isoformat()})",
        )

    if period_type == "MONTH":
        start = anchor_date.replace(day=1)
        if start.month == 12:
            end = date(start.year + 1, 1, 1)
        else:
            end = date(start.year, start.month + 1, 1)
        return AccountingPeriod(
            period_type=period_type,
            start_date=start,
            end_exclusive=end,
            label=_month_label(start.year, start.month),
        )

    if period_type == "QUARTER":
        quarter = (anchor_date.month - 1) // 3 + 1
        start_month = 3 * (quarter - 1) + 1
        start = date(anchor_date.year, start_month, 1)
        if start_month == 10:
            end = date(anchor_date.year + 1, 1, 1)
        else:
            end = date(anchor_date.year, start_month + 3, 1)
        return AccountingPeriod(
            period_type=period_type,
            start_date=start,
            end_exclusive=end,
            label=_quarter_label(anchor_date.year, quarter),
        )

    if period_type == "YEAR":
        start = date(anchor_date.year, 1, 1)
        end = date(anchor_date.year + 1, 1, 1)
        return AccountingPeriod(
            period_type=period_type,
            start_date=start,
            end_exclusive=end,
            label=str(anchor_date.year),
        )

    # CUSTOM
    if end_date is None or not isinstance(end_date, date):
        raise PeriodError("A custom period needs both a start and an end date")
    if end_date < anchor_date:
        raise PeriodError("Custom period end date cannot be before its start date")
    end_exclusive = end_date + timedelta(days=1)
    if (end_exclusive - anchor_date).days > MAX_CUSTOM_DAYS:
        raise PeriodError(
            f"A custom reconciliation period is limited to {MAX_CUSTOM_DAYS} days. "
            "Split the range by month or quarter."
        )
    return AccountingPeriod(
        period_type="CUSTOM",
        start_date=anchor_date,
        end_exclusive=end_exclusive,
        label=f"{anchor_date.isoformat()} to {end_date.isoformat()}",
    )


def enumerate_accounting_dates(start: date, end_exclusive: date) -> list[date]:
    days: list[date] = []
    cursor = start
    while cursor < end_exclusive:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def period_for_boundary(boundary_date: date, period_type: str) -> AccountingPeriod:
    """The standard period of ``period_type`` that ends at (contains) a boundary.

    Stock is tracked as a *boundary observation*: the closing of the period that
    ends at the boundary and the opening of the period that starts there. This
    helper returns the period immediately preceding ``boundary_date`` so callers
    can show "closing for the period ending at B".
    """
    return resolve_period(period_type, boundary_date - timedelta(days=1))


def next_boundary_date(period: AccountingPeriod) -> date:
    return period.end_exclusive
