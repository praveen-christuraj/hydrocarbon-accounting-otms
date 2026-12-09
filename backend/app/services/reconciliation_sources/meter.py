"""Flowmeter (meter reading) adapter — read-only, uncapped.

The legacy ``/flowmeter/records`` endpoint is a display API (capped at 2,000
rows and it filters on the header date before the payload is interpreted). It is
therefore **not** used for accounting. This adapter reads every approved Meter
Reading ticket in the requested window directly, batches its payload values and
resolves the accounting date from the payload (payload-first rule).
"""

from __future__ import annotations

from datetime import date, datetime, time as datetime_time

from sqlalchemy.orm import Session

from app.config import APPROVED_TRANSACTION_STATUS
from app.models import OperationTemplate, OperationTransaction, OperationTransactionValue
from app.services.operation_datetime import (
    coerce_payload_dict,
    get_payload_operation_parts,
    resolve_location_accounting_window,
)
from app.services.reconciliation_sources.base import (
    SourceRow,
    compact_dict,
    first_float,
    to_float,
)
from app.services.transaction_helpers import approved_transaction_not_on_correction_hold

METER_LAYOUT_TYPES = ("Meter Reading",)
METER_PAYLOAD_FIELDS = ("flowmeter_payload", "meter_payload")


class MeterTicketAdapter:
    family = "METER_TICKET"
    label = "Flowmeter / Meter Reading Tickets"
    supports_stock = False

    def collect(
        self,
        db: Session,
        location_code: str,
        date_from: date | None,
        date_to: date | None,
        *,
        asset_code: str | None = None,
        include_continuity: bool = False,
        setting_cache: dict | None = None,
    ) -> list[SourceRow]:
        query = (
            db.query(OperationTransaction)
            .join(OperationTemplate, OperationTemplate.id == OperationTransaction.operation_template_id)
            .filter(
                OperationTransaction.status == APPROVED_TRANSACTION_STATUS,
                OperationTransaction.origin_location_code.ilike(location_code),
                OperationTemplate.entry_layout_type.in_(METER_LAYOUT_TYPES),
                approved_transaction_not_on_correction_hold(db),
            )
        )
        if asset_code:
            query = query.filter(OperationTransaction.primary_asset_code.ilike(asset_code))
        if date_from is not None:
            # Payload dates can differ by one day from the header date; widen the
            # header filter, then filter precisely on the accounting date below.
            from datetime import timedelta

            query = query.filter(OperationTransaction.operation_date >= date_from - timedelta(days=1))
        if date_to is not None:
            from datetime import timedelta

            query = query.filter(OperationTransaction.operation_date <= date_to + timedelta(days=1))

        transactions = query.order_by(
            OperationTransaction.operation_date.asc(), OperationTransaction.id.asc()
        ).all()
        if not transactions:
            return []

        transaction_ids = [tx.id for tx in transactions]
        values_by_tx: dict[int, dict[str, object]] = {}
        for value in (
            db.query(OperationTransactionValue)
            .filter(
                OperationTransactionValue.transaction_id.in_(transaction_ids),
                OperationTransactionValue.field_code.in_(list(METER_PAYLOAD_FIELDS)),
            )
            .all()
        ):
            values_by_tx.setdefault(int(value.transaction_id), {})[
                str(value.field_code)
            ] = value.field_value

        rows: list[SourceRow] = []
        for transaction in transactions:
            values = values_by_tx.get(int(transaction.id), {})
            payload = {}
            for field_code in METER_PAYLOAD_FIELDS:
                if field_code in values:
                    payload = coerce_payload_dict(values[field_code])
                    break
            if not payload:
                continue

            inputs = payload.get("inputs") if isinstance(payload.get("inputs"), dict) else {}
            calculated = payload.get("calculated") if isinstance(payload.get("calculated"), dict) else {}
            meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
            meters = inputs.get("meters") if isinstance(inputs.get("meters"), list) else []

            stream_name = str(
                inputs.get("stream_name") or inputs.get("streamName") or inputs.get("meter_label") or "Default"
            ).strip() or "Default"
            if asset_code and str(transaction.primary_asset_code or "").strip().lower() != asset_code.strip().lower():
                continue

            payload_date, payload_time = get_payload_operation_parts(payload)
            operation_date = payload_date or transaction.operation_date
            operation_datetime = (
                datetime.combine(operation_date, payload_time or datetime_time(0, 0))
                if operation_date
                else None
            )
            window = resolve_location_accounting_window(
                db,
                location_code=transaction.origin_location_code,
                operation_date=operation_date,
                operation_time=payload_time,
                setting_cache=setting_cache,
            )
            accounting_date = window["accounting_date"] if window else operation_date
            if accounting_date is None:
                continue

            gsv = first_float(calculated.get("gsv_bbl"), calculated.get("gross_standard_bbl"))
            nsv = first_float(calculated.get("nsv_bbl"), calculated.get("net_standard_bbl"))
            gross_observed = first_float(
                calculated.get("stream_gross_observed_bbl"),
                calculated.get("gross_observed_bbl"),
            )

            data_quality: list[str] = []
            if gsv is None:
                data_quality.append("Missing meter GSV in flowmeter payload")
            if nsv is None:
                data_quality.append("Missing meter NSV in flowmeter payload")
            if payload_time is None:
                data_quality.append("Missing meter reading time (accounting day boundary uncertain)")
            if not meters:
                data_quality.append("Flowmeter payload has no meter rows")
            negative = [m for m in meters if to_float(m.get("delta")) is not None and to_float(m.get("delta")) < 0]
            if negative:
                data_quality.append("Meter reading delta is negative (rollover or reset — verify)")
            if gsv is not None and nsv is not None and nsv > gsv:
                data_quality.append("Meter NSV is greater than GSV")

            row = SourceRow(
                source_family=self.family,
                source_key=f"meter-ticket:{transaction.id}:{stream_name}",
                location_code=transaction.origin_location_code,
                transaction_id=transaction.id,
                ledger_id=None,
                asset_code=transaction.primary_asset_code,
                asset_type_code=transaction.primary_asset_type_code,
                stream_name=stream_name,
                product_name=transaction.product_name,
                operation_datetime=operation_datetime,
                accounting_date=accounting_date,
                ticket_created_at=transaction.created_at,
                ticket_number=transaction.operation_ticket_number,
                source_status=transaction.status,
                category=None,
                sign=None,
                operation_code=None,
                operation_label=str(meta.get("operation_label") or "").strip() or None,
                entry_layout_type="Meter Reading",
                operation_type_code=transaction.operation_type_code,
                measures={"NSV_BBL": nsv, "GSV_BBL": gsv},
                stock_measures={},
                stock_water=None,
                free_water_bbl=None,
                data_quality=data_quality,
                details={
                    "operation_number": transaction.operation_number,
                    "gross_observed_bbl": gross_observed,
                    "bsw_bbl": first_float(calculated.get("bsw_bbl")),
                    "meter_count": len(meters),
                    "meters": compact_dict(meters),
                    "payload_schema": meta.get("schema"),
                    "source_updated_at": transaction.updated_at,
                },
            )
            rows.append(row.finalize())

        if date_from is None and date_to is None:
            return rows
        return [
            row
            for row in rows
            if row.accounting_date is not None
            and (date_from is None or row.accounting_date >= date_from)
            and (date_to is None or row.accounting_date <= date_to)
        ]
