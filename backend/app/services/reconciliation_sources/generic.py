"""Generic payload adapter — any approved operation payload, not just tanks/meters.

Reconciliation must not be bound to the two "famous" payloads. This adapter reads
any approved ticket whose payload is one of the known operation payload fields
(tank gauging, multi-tank, tanker, flowmeter, FSO, shuttle, …) and extracts
whatever movement/stock measures the payload actually contains through
layout-agnostic paths (see ``base.extract_payload_measures``).

Tank gauging and meter reading are excluded here because their dedicated
adapters read the derived ledger / meter contract; everything else is available
to a location policy through explicit source mappings.
"""

from __future__ import annotations

from datetime import date, datetime, time as datetime_time

from sqlalchemy.orm import Session

from app.config import APPROVED_TRANSACTION_STATUS
from app.models import OperationTemplate, OperationTransaction, OperationTransactionValue
from app.services.operation_datetime import (
    PAYLOAD_FIELD_CODES,
    coerce_payload_dict,
    get_payload_operation_parts,
    resolve_location_accounting_window,
)
from app.services.material_balance_helpers import normalize_material_balance_category
from app.services.reconciliation_sources.base import (
    SourceRow,
    compact_dict,
    extract_payload_measures,
)
from app.services.transaction_helpers import approved_transaction_not_on_correction_hold

# Layouts already covered by a dedicated adapter (never double count).
EXCLUDED_LAYOUTS = ("Tank Gauging", "Meter Reading")


class GenericPayloadAdapter:
    family = "GENERIC_PAYLOAD"
    label = "Any Operation Payload (configurable layouts)"
    supports_stock = True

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
        entry_layout_type: str | None = None,
        operation_type_code: str | None = None,
    ) -> list[SourceRow]:
        query = (
            db.query(OperationTransaction, OperationTemplate.entry_layout_type)
            .outerjoin(OperationTemplate, OperationTemplate.id == OperationTransaction.operation_template_id)
            .filter(
                OperationTransaction.status == APPROVED_TRANSACTION_STATUS,
                OperationTransaction.origin_location_code.ilike(location_code),
                approved_transaction_not_on_correction_hold(db),
            )
        )
        if asset_code:
            query = query.filter(OperationTransaction.primary_asset_code.ilike(asset_code))
        if entry_layout_type:
            query = query.filter(OperationTemplate.entry_layout_type == entry_layout_type)
        else:
            query = query.filter(
                (OperationTemplate.entry_layout_type.is_(None))
                | (~OperationTemplate.entry_layout_type.in_(EXCLUDED_LAYOUTS))
            )
        if operation_type_code:
            query = query.filter(OperationTransaction.operation_type_code.ilike(operation_type_code))
        if date_from is not None:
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

        # ``transactions`` is a list of (OperationTransaction, layout_type)
        # rows — unpack before touching ``.id`` (a bare ``tx.id`` on the Row
        # raises AttributeError: id and 500s /reconciliations/preview).
        transaction_ids = [transaction.id for transaction, _layout_type in transactions]
        values_by_tx: dict[int, dict[str, object]] = {}
        for value in (
            db.query(OperationTransactionValue)
            .filter(
                OperationTransactionValue.transaction_id.in_(transaction_ids),
                OperationTransactionValue.field_code.in_(list(PAYLOAD_FIELD_CODES)),
            )
            .all()
        ):
            values_by_tx.setdefault(int(value.transaction_id), {})[
                str(value.field_code)
            ] = value.field_value

        rows: list[SourceRow] = []
        for transaction, layout_type in transactions:
            values = values_by_tx.get(int(transaction.id), {})
            payload = {}
            field_code = None
            for candidate in PAYLOAD_FIELD_CODES:
                if candidate in values:
                    payload = coerce_payload_dict(values[candidate])
                    field_code = candidate
                    break
            if not payload:
                continue

            inputs = payload.get("inputs") if isinstance(payload.get("inputs"), dict) else {}
            meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}

            movement, stock_measures, water = extract_payload_measures(payload)
            if all(value is None for value in movement.values()) and all(
                value is None for value in stock_measures.values()
            ):
                continue

            payload_date, payload_time = get_payload_operation_parts(payload, field_code)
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

            category = normalize_material_balance_category(
                meta.get("operation_category") or meta.get("category")
            )
            sign = str(meta.get("operation_sign") or "").strip().upper() or None

            data_quality: list[str] = []
            if payload_time is None:
                data_quality.append("Missing operation time (accounting day boundary uncertain)")
            if all(value is None for value in movement.values()):
                data_quality.append("Payload has no movement quantity")
            if all(value is None for value in stock_measures.values()):
                data_quality.append("Payload has no stock snapshot")

            row = SourceRow(
                source_family=self.family,
                source_key=f"payload:{field_code}:{transaction.id}",
                location_code=transaction.origin_location_code,
                transaction_id=transaction.id,
                ledger_id=None,
                asset_code=transaction.primary_asset_code,
                asset_type_code=transaction.primary_asset_type_code,
                stream_name=str(meta.get("stream_name") or inputs.get("stream_name") or "").strip()
                or transaction.primary_asset_code,
                product_name=transaction.product_name,
                operation_datetime=operation_datetime,
                accounting_date=accounting_date,
                ticket_created_at=transaction.created_at,
                ticket_number=transaction.operation_ticket_number,
                source_status=transaction.status,
                category=category,
                sign=sign,
                operation_code=str(meta.get("operation_code") or "").strip() or None,
                operation_label=str(meta.get("operation_label") or "").strip() or None,
                entry_layout_type=layout_type,
                operation_type_code=transaction.operation_type_code,
                measures=movement,
                stock_measures=stock_measures,
                stock_water=water,
                free_water_bbl=water,
                data_quality=data_quality,
                details={
                    "payload_field": field_code,
                    "operation_number": transaction.operation_number,
                    "meta": compact_dict(meta),
                    "inputs": compact_dict(
                        {
                            key: inputs.get(key)
                            for key in (
                                "operation_date",
                                "event_time",
                                "reading_date",
                                "stream_name",
                                "operation_sign",
                                "operation_category",
                                "closing_stock_bbl",
                                "opening_stock_bbl",
                            )
                        }
                    ),
                    "source_updated_at": transaction.updated_at,
                },
            )
            rows.append(row.finalize())

        if include_continuity or (date_from is None and date_to is None):
            return rows
        return [
            row
            for row in rows
            if row.accounting_date is not None
            and (date_from is None or row.accounting_date >= date_from)
            and (date_to is None or row.accounting_date <= date_to)
        ]
