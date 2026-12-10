"""Additive Product master and Production/Dispatch/Stock reconciliation domain.

The models in this module are intentionally self-contained and additive. They do
not alter any operational table, ticket, payload or existing ledger row:

* ``Product`` is the Configurations product master. Operational tables keep their
  existing ``product_name`` text column; the UI now offers this master as a
  dropdown so the stored name is consistent across modules.
* ``ReconciliationPolicy`` / ``ReconciliationSourceMapping`` hold the
  effective-dated, location-specific classification of operational evidence.
* ``ReconciliationRun`` / ``ReconciliationLine`` / ``ReconciliationEvidence`` /
  ``ReconciliationDecision`` / ``ReconciliationCoverage`` implement the
  captured -> signed-off -> effective workflow, with immutable history and an
  effective non-overlapping coverage index used by the accounting resolver.

Importing this module from ``app.models`` registers the tables with the shared
SQLAlchemy ``Base`` so the existing startup ``Base.metadata.create_all`` path
creates them (no existing table is touched).
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Product master (Configurations)
# ---------------------------------------------------------------------------

class Product(Base):
    """Configurations product master used by every product dropdown.

    ``product_name`` is what the operational tickets and reports store today
    (``operation_transactions.product_name`` etc.), so the master keeps that
    column authoritative while adding a stable code, category, display order
    and an optional default density (water uses 1000 kg/m3).
    """

    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)

    product_code = Column(String(50), nullable=False, unique=True, index=True)
    product_name = Column(String(150), nullable=False, index=True)
    product_category = Column(String(80), nullable=False, default="Hydrocarbon")
    base_unit = Column(String(20), nullable=False, default="BBL")
    default_density_kg_m3 = Column(Float, nullable=True)
    display_order = Column(Integer, nullable=False, default=0)
    description = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, default="Active", index=True)
    # Single-default flag: exactly one Active product may hold it; entry pages
    # preload it into the Product field of a brand-new form (see
    # routers/products.py set_default_product).
    is_default = Column(
        Boolean, nullable=False, default=False, server_default=text("FALSE")
    )

    created_by = Column(String(150), nullable=True)
    updated_by = Column(String(150), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now(), default=_utcnow)
    updated_at = Column(
        DateTime, nullable=False, server_default=func.now(), default=_utcnow, onupdate=_utcnow
    )


# ---------------------------------------------------------------------------
# Reconciliation policy (effective-dated location configuration)
# ---------------------------------------------------------------------------

class ReconciliationPolicy(Base):
    __tablename__ = "reconciliation_policies"

    id = Column(Integer, primary_key=True, index=True)

    location_code = Column(String(50), nullable=False, index=True)
    policy_name = Column(String(150), nullable=False, default="Default Policy")

    effective_from = Column(Date, nullable=False, index=True)
    effective_to = Column(Date, nullable=True, index=True)

    # Sign-off rule/timeline (owner decision 2026-12-09): the user configures the
    # number of days in Configurations. A run falls due ``sign_off_timeline_days``
    # calendar days after the latest eligible source ticket was saved.
    sign_off_timeline_days = Column(Integer, nullable=False, default=60)

    # Stock boundary semantics (owner decision): latest closing stock is not
    # strictly CLOSING-category, non-closing gauging may be a marked fallback,
    # carry-forward is acceptable and a first-day explicit opening may replace
    # the prior closing (flagged "with caution").
    stock_allow_non_closing_fallback = Column(String(10), nullable=False, default="Yes")
    stock_allow_carry_forward = Column(String(10), nullable=False, default="Yes")
    stock_allow_first_day_opening_override = Column(String(10), nullable=False, default="Yes")

    # Draining basis: observed free water is informational and excluded from the
    # hydrocarbon book closing unless a location explicitly opts in. Water is
    # treated as density 1000 kg/m3 with GOV = GSV = NSV (owner decision).
    water_include_in_book_closing = Column(String(10), nullable=False, default="No")
    water_density_kg_m3 = Column(Float, nullable=False, default=1000.0)

    # Governance / workflow.
    mapping_mode = Column(String(30), nullable=False, default="AUTO_CATEGORY")
    enforce_maker_checker = Column(String(10), nullable=False, default="Yes")
    allow_daily_under_aggregate = Column(String(10), nullable=False, default="No")
    accounting_mode_enabled = Column(String(10), nullable=False, default="No")

    version = Column(Integer, nullable=False, default=1)
    status = Column(String(20), nullable=False, default="Active", index=True)
    remarks = Column(Text, nullable=True)

    created_by = Column(String(150), nullable=True)
    updated_by = Column(String(150), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now(), default=_utcnow)
    updated_at = Column(
        DateTime, nullable=False, server_default=func.now(), default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        UniqueConstraint(
            "location_code",
            "policy_name",
            "effective_from",
            name="unique_reconciliation_policy_per_location_name_start",
        ),
        Index(
            "ix_reconciliation_policies_location_effective",
            "location_code",
            "status",
            "effective_from",
        ),
    )


class ReconciliationSourceMapping(Base):
    """Explicit role/measure classification for one family of source evidence.

    One mapping row selects a source (family + optional layout / operation type /
    tank operation code / asset / stream / product) and assigns what that source
    means for accounting. ``mapping_key`` is a normalized digest of the selectors
    plus stage/role/measure so the database rejects duplicate active rules for the
    same selector.
    """

    __tablename__ = "reconciliation_source_mappings"

    id = Column(Integer, primary_key=True, index=True)

    policy_id = Column(
        Integer,
        ForeignKey("reconciliation_policies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    location_code = Column(String(50), nullable=False, index=True)

    stage = Column(String(30), nullable=False, default="PRODUCTION", index=True)
    # TANK_LEDGER | METER_TICKET | VESSEL_STOCK | GENERIC_PAYLOAD
    source_family = Column(String(40), nullable=False, index=True)

    entry_layout_type = Column(String(80), nullable=True)
    operation_type_code = Column(String(80), nullable=True)
    tank_operation_code = Column(String(50), nullable=True)
    asset_code = Column(String(80), nullable=True)
    asset_type_code = Column(String(50), nullable=True)
    stream_name = Column(String(120), nullable=True)
    product_name = Column(String(150), nullable=True)

    # PRODUCTION | OTHER_RECEIPT | DISPATCH | INTERNAL_TRANSFER | DRAIN_WATER
    # | STOCK_SNAPSHOT | EXCLUDED
    accounting_role = Column(String(40), nullable=False, index=True)
    measure_code = Column(String(40), nullable=False, default="NSV_BBL")

    measurement_group = Column(String(120), nullable=True)
    # AUTHORITATIVE | COMPARISON
    authority = Column(String(20), nullable=False, default="AUTHORITATIVE")

    effective_from = Column(Date, nullable=True)
    effective_to = Column(Date, nullable=True)

    mapping_key = Column(String(64), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="Active", index=True)
    remarks = Column(Text, nullable=True)

    created_by = Column(String(150), nullable=True)
    updated_by = Column(String(150), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now(), default=_utcnow)
    updated_at = Column(
        DateTime, nullable=False, server_default=func.now(), default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        UniqueConstraint("policy_id", "mapping_key", name="unique_reconciliation_mapping_key"),
        Index(
            "ix_reconciliation_mappings_lookup",
            "policy_id",
            "stage",
            "source_family",
            "status",
        ),
    )


# ---------------------------------------------------------------------------
# Reconciliation workflow
# ---------------------------------------------------------------------------

class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"

    id = Column(Integer, primary_key=True, index=True)

    run_number = Column(String(60), nullable=False, unique=True, index=True)
    location_code = Column(String(50), nullable=False, index=True)
    stage = Column(String(30), nullable=False, index=True)

    period_type = Column(String(20), nullable=False, default="DAY")
    # Half-open interval [period_start, period_end).
    period_start = Column(Date, nullable=False, index=True)
    period_end = Column(Date, nullable=False, index=True)
    period_label = Column(String(120), nullable=False, default="")

    policy_id = Column(
        Integer,
        ForeignKey("reconciliation_policies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    policy_version = Column(Integer, nullable=True)
    policy_snapshot = Column(JSONB, nullable=True)

    status = Column(String(30), nullable=False, default="DRAFT", index=True)
    revision = Column(Integer, nullable=False, default=1)

    # Preview request scope frozen into the run so a later re-evaluation compares
    # exactly the same thing (measures, asset/product filters, source families).
    measures = Column(JSONB, nullable=True)
    asset_code = Column(String(80), nullable=True)
    product_name = Column(String(150), nullable=True)
    source_families = Column(JSONB, nullable=True)
    scope_snapshot = Column(JSONB, nullable=True)

    captured_fingerprint = Column(String(64), nullable=True)
    current_fingerprint = Column(String(64), nullable=True)
    is_stale = Column(String(10), nullable=False, default="No")
    stale_reason = Column(Text, nullable=True)

    # COMPLETE | PARTIAL | UNAVAILABLE | UNALLOCATABLE | MIXED
    coverage_status = Column(String(30), nullable=False, default="PARTIAL")

    due_date = Column(Date, nullable=True)
    overdue = Column(String(10), nullable=False, default="No")

    submitted_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    submitted_by_display = Column(String(150), nullable=True)
    submitted_at = Column(DateTime, nullable=True)

    signed_off_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    signed_off_by_display = Column(String(150), nullable=True)
    signed_off_at = Column(DateTime, nullable=True)

    rejected_by_display = Column(String(150), nullable=True)
    rejected_at = Column(DateTime, nullable=True)

    withdrawn_by_display = Column(String(150), nullable=True)
    withdrawn_at = Column(DateTime, nullable=True)

    replaces_run_id = Column(Integer, ForeignKey("reconciliation_runs.id", ondelete="SET NULL"), nullable=True)
    superseded_by_run_id = Column(
        Integer, ForeignKey("reconciliation_runs.id", ondelete="SET NULL"), nullable=True
    )

    comments = Column(Text, nullable=True)

    created_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by = Column(String(150), nullable=True)
    updated_by = Column(String(150), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now(), default=_utcnow)
    updated_at = Column(
        DateTime, nullable=False, server_default=func.now(), default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        Index(
            "ix_reconciliation_runs_lookup",
            "location_code",
            "stage",
            "period_start",
            "period_end",
            "status",
        ),
    )


class ReconciliationLine(Base):
    __tablename__ = "reconciliation_lines"

    id = Column(Integer, primary_key=True, index=True)

    run_id = Column(
        Integer,
        ForeignKey("reconciliation_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    location_code = Column(String(50), nullable=False, index=True)
    stage = Column(String(30), nullable=False, index=True)

    accounting_leaf = Column(String(160), nullable=False, default="LOCATION")
    product_name = Column(String(150), nullable=False, default="")
    # PRODUCTION | OTHER_RECEIPT | DISPATCH | INTERNAL_TRANSFER | WATER_DRAINED
    # | STOCK_OPENING | STOCK_CLOSING
    metric = Column(String(40), nullable=False, index=True)
    measure_code = Column(String(40), nullable=False, default="NSV_BBL")
    asset_code = Column(String(80), nullable=True, index=True)
    boundary_date = Column(Date, nullable=True)

    captured_quantity = Column(Numeric(20, 6), nullable=True)
    captured_available = Column(String(10), nullable=False, default="Yes")

    # ACCEPT_CAPTURED | ENTER_VALUE
    decision = Column(String(30), nullable=False, default="ACCEPT_CAPTURED")
    entered_quantity = Column(Numeric(20, 6), nullable=True)
    final_quantity = Column(Numeric(20, 6), nullable=True)
    variance_quantity = Column(Numeric(20, 6), nullable=True)

    # COMPLETE | PARTIAL | UNAVAILABLE | CARRIED | FALLBACK | FIRST_DAY_OVERRIDE
    coverage_status = Column(String(30), nullable=False, default="COMPLETE")
    is_provisional = Column(String(10), nullable=False, default="No")
    reason = Column(Text, nullable=True)
    source_fingerprint = Column(String(64), nullable=True)
    source_summary = Column(JSONB, nullable=True)

    created_at = Column(DateTime, nullable=False, server_default=func.now(), default=_utcnow)
    updated_at = Column(
        DateTime, nullable=False, server_default=func.now(), default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        Index(
            "ix_reconciliation_lines_run_key",
            "run_id",
            "accounting_leaf",
            "metric",
            "measure_code",
        ),
    )


class ReconciliationEvidence(Base):
    __tablename__ = "reconciliation_evidence"

    id = Column(Integer, primary_key=True, index=True)

    run_id = Column(
        Integer,
        ForeignKey("reconciliation_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    line_id = Column(
        Integer,
        ForeignKey("reconciliation_lines.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    location_code = Column(String(50), nullable=False, index=True)

    source_family = Column(String(40), nullable=False, index=True)
    source_key = Column(String(220), nullable=False, index=True)
    transaction_id = Column(Integer, nullable=True, index=True)
    ledger_id = Column(Integer, nullable=True, index=True)

    accounting_date = Column(Date, nullable=True, index=True)
    operation_datetime = Column(DateTime, nullable=True)
    ticket_created_at = Column(DateTime, nullable=True)

    asset_code = Column(String(80), nullable=True)
    stream_name = Column(String(120), nullable=True)
    product_name = Column(String(150), nullable=True)
    accounting_role = Column(String(40), nullable=True)
    measure_code = Column(String(40), nullable=True)
    quantity = Column(Numeric(20, 6), nullable=True)

    source_status = Column(String(40), nullable=True)
    inclusion = Column(String(20), nullable=False, default="INCLUDED", index=True)
    reason = Column(Text, nullable=True)
    predecessor_ref = Column(String(220), nullable=True)
    source_fingerprint = Column(String(64), nullable=True)
    details = Column(JSONB, nullable=True)


class ReconciliationDecision(Base):
    __tablename__ = "reconciliation_decisions"

    id = Column(Integer, primary_key=True, index=True)

    run_id = Column(
        Integer,
        ForeignKey("reconciliation_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    location_code = Column(String(50), nullable=False, index=True)
    stage = Column(String(30), nullable=False, index=True)

    action = Column(String(30), nullable=False, index=True)
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor_display = Column(String(150), nullable=True)
    acted_at = Column(DateTime, nullable=False, default=_utcnow, server_default=func.now())

    old_status = Column(String(30), nullable=True)
    new_status = Column(String(30), nullable=True)
    reason = Column(Text, nullable=True)
    fingerprint = Column(String(64), nullable=True)
    details = Column(JSONB, nullable=True)


class ReconciliationCoverage(Base):
    """Effective non-overlapping signed-off coverage index.

    Movement rows cover ``[period_start, period_end)``. Stock rows are boundary
    observations (``coverage_type = 'STOCK'``) and use ``boundary_date`` so one
    sign-off for boundary B is the closing of the period ending at B and the
    opening of the period starting at B.
    """

    __tablename__ = "reconciliation_coverage"

    id = Column(Integer, primary_key=True, index=True)

    location_code = Column(String(50), nullable=False, index=True)
    stage = Column(String(30), nullable=False, index=True)
    accounting_leaf = Column(String(160), nullable=False, default="LOCATION")
    product_name = Column(String(150), nullable=False, default="")
    metric = Column(String(40), nullable=False, index=True)
    measure_code = Column(String(40), nullable=False, default="NSV_BBL")

    coverage_type = Column(String(20), nullable=False, default="MOVEMENT", index=True)
    period_start = Column(Date, nullable=False, index=True)
    period_end = Column(Date, nullable=False, index=True)
    boundary_date = Column(Date, nullable=True, index=True)

    run_id = Column(
        Integer,
        ForeignKey("reconciliation_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    line_id = Column(
        Integer,
        ForeignKey("reconciliation_lines.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    value = Column(Numeric(20, 6), nullable=True)
    status = Column(String(20), nullable=False, default="EFFECTIVE", index=True)
    signed_off_at = Column(DateTime, nullable=False, default=_utcnow, server_default=func.now())
    fingerprint = Column(String(64), nullable=True)

    __table_args__ = (
        Index(
            "ix_reconciliation_coverage_key",
            "location_code",
            "stage",
            "metric",
            "measure_code",
            "status",
            "period_start",
            "period_end",
        ),
    )


# Case-insensitive product name index (duplicate guard for concurrent inserts).
Index("uq_products_product_code_ci", func.lower(func.trim(Product.product_code)), unique=True)
Index("uq_products_product_name_ci", func.lower(func.trim(Product.product_name)), unique=True)
