"""Tank gauging adapter (read-only).

Reads active ``tank_stock_ledger`` rows backed by an approved, not-on-hold
operation ticket. The ledger is *derived* from the ticket; values saved on the
ledger are used as-is (no recalculation, no rebuild, no ORM hydration that could
mutate the row).
"""

from __future__ import annotations

from datetime import date, datetime, time as datetime_time

from sqlalchemy.orm import Session

from app.config import APPROVED_TRANSACTION_STATUS
from app.models import OperationTransaction, OperationTransactionValue, TankStockLedger
from app.services.material_balance_helpers import normalize_material_balance_category
from app.services.operation_datetime import (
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


class TankLedgerAdapter:
    family = "TANK_LEDGER"
    label = "Tank Gauging Ledger"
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
    ) -> list[SourceRow]:
        query = (
            db.query(TankStockLedger, OperationTransaction)
            .join(OperationTransaction, OperationTransaction.id == TankStockLedger.transaction_id)
            .filter(
                TankStockLedger.status == "Active",
                TankStockLedger.location_code.ilike(location_code),
                OperationTransaction.status == APPROVED_TRANSACTION_STATUS,
                approved_transaction_not_on_correction_hold(db),
            )
        )
        if asset_code:
            query = query.filter(TankStockLedger.tank_asset_code.ilike(asset_code))
        if date_to is not None:
            # Continuity rows before the period are needed for stock boundaries
            # and drain before/after pairing; the accounting-date filter below
            # keeps only the requested window for period evidence.
            query = query.filter(TankStockLedger.operation_date <= date_to)
        elif date_from is not None:
            query = query.filter(TankStockLedger.operation_date >= date_from)

        pairs = query.order_by(
            TankStockLedger.operation_date.asc(), TankStockLedger.id.asc()
        ).all()

        # Payload fallback for free water / operation time (one batched query).
        transaction_ids = [tx.id for _ledger, tx in pairs]
        payload_by_tx: dict[int, dict] = {}
        if transaction_ids:
            for value in (
                db.query(OperationTransactionValue)
                .filter(
                    OperationTransactionValue.transaction_id.in_(transaction_ids),
                    OperationTransactionValue.field_code.in_(
                        ["tank_gauging_payload", "multi_tank_payload"]
                    ),
                )
                .all()
            ):
                payload_by_tx.setdefault(int(value.transaction_id), {})[
                    str(value.field_code)
                ] = value.field_value

        rows: list[SourceRow] = []
        for ledger, transaction in pairs:
            payload = ledger.source_payload if isinstance(ledger.source_payload, dict) else None
            if not payload:
                for fallback in ("tank_gauging_payload", "multi_tank_payload"):
                    candidate = payload_by_tx.get(int(transaction.id), {}).get(fallback)
                    if isinstance(candidate, dict):
                        payload = candidate
                        break
                    if isinstance(candidate, str) and candidate.strip().startswith("{"):
                        payload = candidate
                        break
            if isinstance(payload, str):
                from app.services.operation_datetime import coerce_payload_dict

                payload = coerce_payload_dict(payload)
            payload = payload or {}

            payload_date, payload_time = get_payload_operation_parts(payload)
            operation_date = payload_date or ledger.operation_date
            operation_datetime = None
            accounting_date = ledger.accounting_date
            if operation_date is not None:
                operation_datetime = datetime.combine(
                    operation_date, payload_time or datetime_time(0, 0)
                )
            if accounting_date is None and operation_date is not None:
                window = resolve_location_accounting_window(
                    db,
                    location_code=ledger.location_code,
                    operation_date=operation_date,
                    operation_time=payload_time,
                    setting_cache=setting_cache,
                )
                accounting_date = window["accounting_date"] if window else operation_date
            if accounting_date is None:
                accounting_date = operation_date

            calculated = payload.get("calculated") if isinstance(payload.get("calculated"), dict) else {}
            free_water = first_float(
                calculated.get("freeWaterBbl"),
                calculated.get("waterVolumeBbl"),
                calculated.get("water_volume_bbl"),
            )

            category = normalize_material_balance_category(ledger.tank_operation_category)
            sign = str(ledger.tank_operation_sign or "").strip().upper()

            data_quality: list[str] = []
            if accounting_date is None:
                data_quality.append("Missing accounting date")
            if payload_time is None:
                data_quality.append("Missing payload operation time (accounting day boundary uncertain)")
            if free_water is None:
                data_quality.append("Missing observed free-water volume")
            if not str(ledger.product_name or transaction.product_name or "").strip():
                data_quality.append("Missing product")

            row = SourceRow(
                source_family=self.family,
                source_key=f"tank-ledger:{ledger.id}",
                location_code=ledger.location_code,
                transaction_id=transaction.id,
                ledger_id=ledger.id,
                asset_code=ledger.tank_asset_code,
                stream_name=ledger.tank_asset_code,
                product_name=ledger.product_name or transaction.product_name,
                operation_datetime=operation_datetime,
                accounting_date=accounting_date,
                ticket_created_at=transaction.created_at,
                ticket_number=ledger.ticket_number or transaction.operation_ticket_number,
                source_status=transaction.status,
                category=category,
                sign=sign,
                operation_code=ledger.tank_operation_code,
                operation_label=ledger.tank_operation_label,
                entry_layout_type="Tank Gauging",
                operation_type_code=transaction.operation_type_code,
                measures={
                    "NSV_BBL": to_float(ledger.movement_nsv_bbl),
                    "GSV_BBL": to_float(ledger.movement_gsv_bbl),
                    "LT": to_float(ledger.movement_lt),
                    "MT": to_float(ledger.movement_mt),
                },
                stock_measures={
                    "NSV_BBL": to_float(ledger.stock_nsv_bbl),
                    "GSV_BBL": to_float(ledger.stock_gsv_bbl),
                    "LT": to_float(ledger.stock_lt),
                    "MT": to_float(ledger.stock_mt),
                },
                stock_water=free_water,
                free_water_bbl=free_water,
                data_quality=data_quality,
                details={
                    "tank_asset_name": ledger.tank_asset_name,
                    "operation_number": ledger.operation_number,
                    "accounting_day_start": ledger.accounting_day_start,
                    "accounting_day_end": ledger.accounting_day_end,
                    "previous_stock_nsv_bbl": to_float(ledger.previous_stock_nsv_bbl),
                    "previous_stock_gsv_bbl": to_float(ledger.previous_stock_gsv_bbl),
                    "running_balance_nsv_bbl": to_float(ledger.running_balance_nsv_bbl),
                    "ledger_updated_at": ledger.updated_at,
                    "source_updated_at": transaction.updated_at,
                    "payload": compact_dict(
                        {
                            "gauging_date": payload.get("inputs", {}).get("gaugingDate")
                            if isinstance(payload.get("inputs"), dict)
                            else None,
                            "operation_label": payload.get("meta", {}).get("operation_label")
                            if isinstance(payload.get("meta"), dict)
                            else None,
                        }
                    ),
                },
            )
            rows.append(row.finalize())

        if include_continuity:
            return rows

        if date_from is None and date_to is None:
            return rows
        return [
            row
            for row in rows
            if row.accounting_date is not None
            and (date_from is None or row.accounting_date >= date_from)
            and (date_to is None or row.accounting_date <= date_to)
        ]


def collect_missing_ledger_tickets(
    db: Session,
    location_code: str,
    date_from: date | None,
    date_to: date | None,
) -> list[dict]:
    """Approved tank-gauging tickets with no active ledger row (coverage gap).

    A missing ledger is *missing evidence*, never zero. Only the ticket identity
    and dates are returned for the coverage panel.
    """
    from app.models import OperationTemplate

    query = (
        db.query(OperationTransaction, OperationTemplate.entry_layout_type)
        .outerjoin(OperationTemplate, OperationTemplate.id == OperationTransaction.operation_template_id)
        .outerjoin(TankStockLedger, TankStockLedger.transaction_id == OperationTransaction.id)
        .filter(
            OperationTransaction.status == APPROVED_TRANSACTION_STATUS,
            OperationTransaction.origin_location_code.ilike(location_code),
            OperationTemplate.entry_layout_type == "Tank Gauging",
            TankStockLedger.id.is_(None),
            approved_transaction_not_on_correction_hold(db),
        )
    )
    if date_from is not None:
        query = query.filter(OperationTransaction.operation_date >= date_from)
    if date_to is not None:
        query = query.filter(OperationTransaction.operation_date <= date_to)
    rows = query.order_by(OperationTransaction.id.asc()).limit(500).all()
    return [
        {
            "transaction_id": tx.id,
            "ticket_number": tx.operation_ticket_number or tx.operation_number,
            "operation_date": tx.operation_date,
            "asset_code": tx.primary_asset_code,
            "product_name": tx.product_name,
            "reason": "Approved tank gauging ticket has no active tank stock ledger row",
        }
        for tx, _layout in rows
    ]
