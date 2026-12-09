"""Vessel / FSO / Shuttle stock ledger adapter (read-only).

``vessel_stock_ledger`` is the approved-only derived ledger for Stock Movement,
Vessel Cycle, FSO and Shuttle manual layouts. It is a separate source family so
these records are never silently merged into tank evidence.
"""

from __future__ import annotations

from datetime import date, datetime, time as datetime_time

from sqlalchemy.orm import Session

from app.config import APPROVED_TRANSACTION_STATUS
from app.models import OperationTransaction, VesselStockLedger
from app.services.material_balance_helpers import normalize_material_balance_category
from app.services.operation_datetime import resolve_location_accounting_window
from app.services.reconciliation_sources.base import SourceRow, first_float, to_float
from app.services.transaction_helpers import approved_transaction_not_on_correction_hold


class VesselStockAdapter:
    family = "VESSEL_STOCK"
    label = "Vessel / FSO / Shuttle Stock Ledger"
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
            db.query(VesselStockLedger, OperationTransaction)
            .join(OperationTransaction, OperationTransaction.id == VesselStockLedger.transaction_id)
            .filter(
                VesselStockLedger.status == APPROVED_TRANSACTION_STATUS,
                VesselStockLedger.location_code.ilike(location_code),
                OperationTransaction.status == APPROVED_TRANSACTION_STATUS,
                approved_transaction_not_on_correction_hold(db),
            )
        )
        if asset_code:
            query = query.filter(VesselStockLedger.vessel_asset_code.ilike(asset_code))
        if date_to is not None:
            query = query.filter(VesselStockLedger.operation_date <= date_to)
        elif date_from is not None:
            query = query.filter(VesselStockLedger.operation_date >= date_from)

        pairs = query.order_by(
            VesselStockLedger.operation_date.asc(), VesselStockLedger.id.asc()
        ).all()

        rows: list[SourceRow] = []
        for ledger, transaction in pairs:
            operation_datetime = datetime.combine(ledger.operation_date, datetime_time(0, 0))
            window = resolve_location_accounting_window(
                db,
                location_code=ledger.location_code,
                operation_date=ledger.operation_date,
                operation_time=None,
                setting_cache=setting_cache,
            )
            accounting_date = window["accounting_date"] if window else ledger.operation_date

            category = normalize_material_balance_category(ledger.vessel_operation_category)
            sign = str(ledger.vessel_operation_sign or "").strip().upper()
            movement_nsv = first_float(ledger.net_nsv, ledger.nsv_bbl, ledger.qty_bbl)

            data_quality = ["Missing operation time (accounting day boundary uncertain)"]
            if movement_nsv is None:
                data_quality.append("Missing vessel movement NSV")
            if ledger.closing_stock is None:
                data_quality.append("Missing vessel closing stock")

            row = SourceRow(
                source_family=self.family,
                source_key=f"vessel-ledger:{ledger.id}",
                location_code=ledger.location_code,
                transaction_id=transaction.id,
                ledger_id=ledger.id,
                asset_code=ledger.vessel_asset_code,
                asset_type_code=ledger.vessel_asset_type_code,
                stream_name=ledger.vessel_asset_code,
                product_name=ledger.product_name or transaction.product_name,
                operation_datetime=operation_datetime,
                accounting_date=accounting_date,
                ticket_created_at=transaction.created_at,
                ticket_number=ledger.ticket_number or transaction.operation_ticket_number,
                source_status=transaction.status,
                category=category,
                sign=sign,
                operation_code=ledger.vessel_operation_code,
                operation_label=ledger.vessel_operation_label,
                entry_layout_type=None,
                operation_type_code=transaction.operation_type_code,
                measures={
                    "NSV_BBL": movement_nsv,
                    "GSV_BBL": first_float(ledger.qty_bbl),
                },
                stock_measures={
                    "NSV_BBL": to_float(ledger.closing_stock),
                    "GSV_BBL": to_float(ledger.closing_stock),
                },
                stock_water=to_float(ledger.closing_water),
                free_water_bbl=to_float(ledger.closing_water),
                data_quality=data_quality,
                details={
                    "vessel_asset_name": ledger.vessel_asset_name,
                    "movement_reference": ledger.movement_reference,
                    "opening_stock": to_float(ledger.opening_stock),
                    "opening_water": to_float(ledger.opening_water),
                    "closing_stock": to_float(ledger.closing_stock),
                    "closing_water": to_float(ledger.closing_water),
                    "net_stock": to_float(ledger.net_stock),
                    "net_water": to_float(ledger.net_water),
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
