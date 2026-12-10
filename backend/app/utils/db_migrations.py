import json
import logging

logger = logging.getLogger(__name__)

from sqlalchemy import and_, func, inspect, select, text
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import engine, SessionLocal
from app.models import (
    OperationTransaction,
    OperationTransactionValue,
    OperationType,
    OperationTemplate,
    OperationTemplateField,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
    UserSession,
)
from datetime import datetime, timedelta, timezone



def ensure_auth_sessions_table():
    """Create the additive server-side session-family table on existing installs."""
    UserSession.__table__.create(bind=engine, checkfirst=True)


def ensure_prime_mover_tanker_link_asset_id_columns():
    """Add nullable asset FKs without rewriting legacy link records."""
    inspector = inspect(engine)
    if "prime_mover_tanker_links" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("prime_mover_tanker_links")}
    with engine.begin() as connection:
        if "prime_mover_asset_id" not in columns:
            connection.execute(text("ALTER TABLE prime_mover_tanker_links ADD COLUMN prime_mover_asset_id INTEGER REFERENCES assets(id) ON DELETE SET NULL"))
        if "tanker_asset_id" not in columns:
            connection.execute(text("ALTER TABLE prime_mover_tanker_links ADD COLUMN tanker_asset_id INTEGER REFERENCES assets(id) ON DELETE SET NULL"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_prime_mover_tanker_links_prime_mover_asset_id ON prime_mover_tanker_links (prime_mover_asset_id)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_prime_mover_tanker_links_tanker_asset_id ON prime_mover_tanker_links (tanker_asset_id)"))


def ensure_case_insensitive_unique_indexes():
    """Create metadata functional-unique indexes only where data is collision-free.

    Existing rows are never normalized or deleted to make a constraint fit.
    A collision is logged and the index is skipped for that table/index only.
    """
    from app.database import Base

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        existing_columns = {column["name"] for column in inspector.get_columns(table.name)}
        for index in table.indexes:
            if not index.unique or not index.expressions:
                continue
            # Only these functional indexes are newly used for case/whitespace
            # uniqueness; leave ordinary unique indexes to their normal DDL.
            expressions = list(index.expressions)
            if not any("lower" in str(expression).casefold() for expression in expressions):
                continue
            expression_columns = {column.name for expression in expressions for column in getattr(expression, "clauses", []) if getattr(column, "name", None)}
            if expression_columns and not expression_columns.issubset(existing_columns):
                continue
            try:
                collision = (
                    select(*expressions)
                    .select_from(table)
                    .where(and_(*(expression.is_not(None) for expression in expressions)))
                    .group_by(*expressions)
                    .having(func.count() > 1)
                    .limit(1)
                )
                with engine.connect() as connection:
                    has_collision = connection.execute(collision).first() is not None
                if has_collision:
                    logger.warning("Skipping unique index %s on %s: pre-existing normalized collisions", index.name, table.name)
                    continue
                index.create(bind=engine, checkfirst=True)
            except Exception as exc:
                logger.warning("Could not create unique index %s on %s: %s", index.name, table.name, exc)


def ensure_security_hardening_columns():
    """Add session/password hardening columns and repair admin expiry settings."""
    inspector = inspect(engine)
    if "users" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("users")}
    additions = {
        "password_history_json": "JSONB" if engine.dialect.name == "postgresql" else "JSON",
        "session_revoked_at": "TIMESTAMP",
        "session_epoch": "INTEGER NOT NULL DEFAULT 0",
        "totp_last_used_step": "INTEGER",
    }
    with engine.begin() as connection:
        for name, sql_type in additions.items():
            if name not in columns:
                connection.execute(text(f"ALTER TABLE users ADD COLUMN {name} {sql_type}"))
        if "auth_login_challenges" in set(inspect(connection).get_table_names()):
            cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
            connection.execute(
                text("DELETE FROM auth_login_challenges WHERE expires_at < :cutoff"),
                {"cutoff": cutoff},
            )

    db = SessionLocal()
    try:
        from app.utils.password_policy import reconcile_admin_password_policy
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for user in db.query(User).all():
            if getattr(user, "password_changed_at", None) is None:
                user.password_changed_at = now
            try:
                expiry_days = int(getattr(user, "password_expiry_days", 30) or 30)
            except (TypeError, ValueError):
                expiry_days = 30
            if expiry_days < 1:
                user.password_expiry_days = 30
            if reconcile_admin_password_policy(user, db=db):
                user.updated_at = now
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def ensure_user_security_columns():
    inspector = inspect(engine)
    if "users" not in inspector.get_table_names():
        return

    cols = {c["name"] for c in inspector.get_columns("users")}
    column_sql = {
        "password_changed_at": "ALTER TABLE users ADD COLUMN password_changed_at TIMESTAMP;",
        "force_password_change": "ALTER TABLE users ADD COLUMN force_password_change VARCHAR(20) DEFAULT 'No';",
        "password_never_expires": "ALTER TABLE users ADD COLUMN password_never_expires VARCHAR(20) DEFAULT 'No';",
        "password_expiry_days": "ALTER TABLE users ADD COLUMN password_expiry_days INTEGER DEFAULT 30;",
        "failed_login_count": "ALTER TABLE users ADD COLUMN failed_login_count INTEGER DEFAULT 0;",
        "locked_until": "ALTER TABLE users ADD COLUMN locked_until TIMESTAMP;",
        "last_login_at": "ALTER TABLE users ADD COLUMN last_login_at TIMESTAMP;",
        "last_login_ip": "ALTER TABLE users ADD COLUMN last_login_ip VARCHAR(80);",
        "totp_enabled": "ALTER TABLE users ADD COLUMN totp_enabled VARCHAR(20) DEFAULT 'No';",
        "totp_secret_encrypted": "ALTER TABLE users ADD COLUMN totp_secret_encrypted TEXT;",
        "totp_confirmed_at": "ALTER TABLE users ADD COLUMN totp_confirmed_at TIMESTAMP;",
        "force_2fa": "ALTER TABLE users ADD COLUMN force_2fa VARCHAR(20) DEFAULT 'No';",
        "backup_codes_hash_json": "ALTER TABLE users ADD COLUMN backup_codes_hash_json JSONB;",
    }

    with engine.begin() as connection:
        for col_name, sql in column_sql.items():
            if col_name not in cols:
                connection.execute(text(sql))
        connection.execute(text("UPDATE users SET force_password_change = 'No' WHERE force_password_change IS NULL;"))
        connection.execute(text("UPDATE users SET password_never_expires = 'No' WHERE password_never_expires IS NULL;"))
        connection.execute(text("UPDATE users SET password_expiry_days = 30 WHERE password_expiry_days IS NULL;"))
        connection.execute(text("UPDATE users SET failed_login_count = 0 WHERE failed_login_count IS NULL;"))
        connection.execute(text("UPDATE users SET totp_enabled = 'No' WHERE totp_enabled IS NULL;"))
        connection.execute(text("UPDATE users SET force_2fa = 'No' WHERE force_2fa IS NULL;"))


def ensure_auth_login_challenge_columns():
    """Add the 2FA brute-force counter to existing auth_login_challenges tables."""
    inspector = inspect(engine)
    if "auth_login_challenges" not in inspector.get_table_names():
        return

    cols = {c["name"] for c in inspector.get_columns("auth_login_challenges")}
    with engine.begin() as connection:
        if "attempt_count" not in cols:
            connection.execute(
                text("ALTER TABLE auth_login_challenges ADD COLUMN attempt_count INTEGER DEFAULT 0;")
            )
        connection.execute(
            text("UPDATE auth_login_challenges SET attempt_count = 0 WHERE attempt_count IS NULL;")
        )


def ensure_operation_ticket_number_column():
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                ALTER TABLE operation_transactions
                ADD COLUMN IF NOT EXISTS operation_ticket_number VARCHAR(100);
                """
            )
        )

        connection.execute(
            text(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS
                ix_operation_transactions_operation_ticket_number
                ON operation_transactions(operation_ticket_number)
                WHERE operation_ticket_number IS NOT NULL;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE operation_templates
                ADD COLUMN IF NOT EXISTS entry_layout_type VARCHAR(80);
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE operation_templates
                ADD COLUMN IF NOT EXISTS calculation_engine VARCHAR(100);
                """
            )
        )

        connection.execute(
            text(
                """
                UPDATE operation_templates
                SET entry_layout_type = 'Standard Form'
                WHERE entry_layout_type IS NULL OR TRIM(entry_layout_type) = '';
                """
            )
        )

        connection.execute(
            text(
                """
                UPDATE operation_templates
                SET calculation_engine = 'None'
                WHERE calculation_engine IS NULL OR TRIM(calculation_engine) = '';
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE operation_templates
                ALTER COLUMN entry_layout_type SET DEFAULT 'Standard Form';
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE operation_templates
                ALTER COLUMN calculation_engine SET DEFAULT 'None';
                """
            )
        )


def ensure_tank_stock_ledger_accounting_columns():
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS accounting_date DATE;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS accounting_day_start TIMESTAMP;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS accounting_day_end TIMESTAMP;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS accounting_day_setting_id INTEGER;
                """
            )
        )


def ensure_tank_stock_ledger_stock_snapshot_columns():
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS stock_gsv_bbl DOUBLE PRECISION DEFAULT 0;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS stock_nsv_bbl DOUBLE PRECISION DEFAULT 0;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS stock_lt DOUBLE PRECISION DEFAULT 0;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS stock_mt DOUBLE PRECISION DEFAULT 0;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS previous_stock_gsv_bbl DOUBLE PRECISION DEFAULT 0;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS previous_stock_nsv_bbl DOUBLE PRECISION DEFAULT 0;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS previous_stock_lt DOUBLE PRECISION DEFAULT 0;
                """
            )
        )

        connection.execute(
            text(
                """
                ALTER TABLE tank_stock_ledger
                ADD COLUMN IF NOT EXISTS previous_stock_mt DOUBLE PRECISION DEFAULT 0;
                """
            )
        )


def ensure_tanker_acknowledgement_closure_columns():
    inspector = inspect(engine)

    if "tanker_receipt_acknowledgements" not in inspector.get_table_names():
        return

    columns = {
        column["name"]
        for column in inspector.get_columns("tanker_receipt_acknowledgements")
    }

    with engine.begin() as connection:
        if "closed_by" not in columns:
            connection.execute(
                text(
                    "ALTER TABLE tanker_receipt_acknowledgements "
                    "ADD COLUMN closed_by VARCHAR(150)"
                )
            )

        if "closed_at" not in columns:
            connection.execute(
                text(
                    "ALTER TABLE tanker_receipt_acknowledgements "
                    "ADD COLUMN closed_at TIMESTAMP"
                )
            )

        if "closure_remarks" not in columns:
            connection.execute(
                text(
                    "ALTER TABLE tanker_receipt_acknowledgements "
                    "ADD COLUMN closure_remarks TEXT"
                )
            )


def ensure_vessel_operation_show_in_column():
    inspector = inspect(engine)

    if "vessel_operations" not in inspector.get_table_names():
        return

    cols = {c["name"] for c in inspector.get_columns("vessel_operations")}
    if "show_in" in cols:
        return

    with engine.begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE vessel_operations ADD COLUMN show_in VARCHAR(20) DEFAULT 'Both';"
            )
        )
        conn.execute(
            text(
                "UPDATE vessel_operations SET show_in = 'Both' "
                "WHERE show_in IS NULL OR TRIM(show_in) = '';"
            )
        )


def ensure_flowmeter_stream_columns():
    inspector = inspect(engine)

    table_names = inspector.get_table_names()

    if "flowmeter_configs" in table_names:
        cols = {c["name"] for c in inspector.get_columns("flowmeter_configs")}
        with engine.begin() as conn:
            if "stream_name" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE flowmeter_configs "
                        "ADD COLUMN stream_name VARCHAR(150) DEFAULT 'Default';"
                    )
                )
                conn.execute(
                    text(
                        "UPDATE flowmeter_configs SET stream_name = 'Default' "
                        "WHERE stream_name IS NULL OR TRIM(stream_name) = '';"
                    )
                )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_flowmeter_configs_stream_name "
                    "ON flowmeter_configs(stream_name);"
                )
            )
            if "meter_asset_code" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE flowmeter_configs "
                        "ADD COLUMN meter_asset_code VARCHAR(80);"
                    )
                )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_flowmeter_configs_meter_asset_code "
                    "ON flowmeter_configs(meter_asset_code);"
                )
            )
            if "calibration_date" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE flowmeter_configs "
                        "ADD COLUMN calibration_date DATE;"
                    )
                )

    if "flowmeter_config_history" in table_names:
        cols = {c["name"] for c in inspector.get_columns("flowmeter_config_history")}
        with engine.begin() as conn:
            if "stream_name" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE flowmeter_config_history "
                        "ADD COLUMN stream_name VARCHAR(150) DEFAULT 'Default';"
                    )
                )
                conn.execute(
                    text(
                        "UPDATE flowmeter_config_history SET stream_name = 'Default' "
                        "WHERE stream_name IS NULL OR TRIM(stream_name) = '';"
                    )
                )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_flowmeter_config_history_stream_name "
                    "ON flowmeter_config_history(stream_name);"
                )
            )
            if "meter_asset_code" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE flowmeter_config_history "
                        "ADD COLUMN meter_asset_code VARCHAR(80);"
                    )
                )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_flowmeter_config_history_meter_asset_code "
                    "ON flowmeter_config_history(meter_asset_code);"
                )
            )
            if "old_calibration_date" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE flowmeter_config_history "
                        "ADD COLUMN old_calibration_date DATE;"
                    )
                )
            if "new_calibration_date" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE flowmeter_config_history "
                        "ADD COLUMN new_calibration_date DATE;"
                    )
                )


def ensure_barge_event_type_template_field():
    from app.database import engine as _engine
    from app.services.asset_family import (
        operation_type_is_barge,
        resolve_template_family,
    )

    db = Session(bind=_engine)
    try:
        # Barge operation types are resolved by asset family (Tracking Module
        # Configuration -> asset type / asset masters -> operation type ->
        # entry layout), not by the literal comparison
        # applicable_asset_type_code == "BARGE": installations whose barge asset
        # type is a custom code (e.g. 'YADE') must get the stage field too.
        barge_op_codes = [
            x.operation_type_code
            for x in db.query(OperationType)
            .filter(OperationType.status == "Active")
            .all()
            if operation_type_is_barge(db, x)
        ]

        if not barge_op_codes:
            return

        barge_templates = (
            db.query(OperationTemplate)
            .filter(
                OperationTemplate.status == "Active",
                OperationTemplate.operation_type_code.in_(barge_op_codes),
            )
            .all()
        )

        # Only the barge entry layouts (Multi-Tank Before/After) carry the
        # stage field; keep the previous filter as a fallback when a template
        # has no layout resolved at all.
        barge_templates = [
            t
            for t in barge_templates
            if resolve_template_family(db, t.id) == "BARGE"
            or str(t.entry_layout_type or "").strip() == "Multi-Tank Before/After"
        ]

        if not barge_templates:
            return

        for t in barge_templates:
            exists = (
                db.query(OperationTemplateField)
                .filter(
                    OperationTemplateField.template_id == t.id,
                    OperationTemplateField.field_code == "barge_event_type",
                )
                .first()
            )

            if exists:
                continue

            db.add(
                OperationTemplateField(
                    template_id=t.id,
                    field_name="Barge Movement Stage",
                    field_code="barge_event_type",
                    field_group="Barge Tracking",
                    data_type="Text",
                    unit=None,
                    is_required="No",
                    input_mode="Manual",
                    calculation_role="Input",
                    sort_order=0,
                    status="Active",
                )
            )

        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def ensure_operation_workflow_policy_tables():
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS operation_workflow_policies (
                    id SERIAL PRIMARY KEY,
                    policy_name VARCHAR(150) NOT NULL,
                    action_code VARCHAR(60) NOT NULL,
                    operation_type_code VARCHAR(50),
                    operation_template_id INTEGER,
                    asset_type_code VARCHAR(50),
                    location_code VARCHAR(50),
                    priority INTEGER NOT NULL DEFAULT 100,
                    status VARCHAR(20) NOT NULL DEFAULT 'Active',
                    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
                );
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS operation_workflow_policy_roles (
                    id SERIAL PRIMARY KEY,
                    policy_id INTEGER NOT NULL REFERENCES operation_workflow_policies(id) ON DELETE CASCADE,
                    role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
                    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_operation_workflow_policy_role UNIQUE (policy_id, role_id)
                );
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS operation_workflow_policy_users (
                    id SERIAL PRIMARY KEY,
                    policy_id INTEGER NOT NULL REFERENCES operation_workflow_policies(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    mode VARCHAR(20) NOT NULL DEFAULT 'ALLOW',
                    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_operation_workflow_policy_user UNIQUE (policy_id, user_id)
                );
                """
            )
        )
        connection.commit()


def ensure_operation_task_tables():
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS operation_tasks (
                    id SERIAL PRIMARY KEY,
                    task_number VARCHAR(120) NOT NULL UNIQUE,
                    task_type VARCHAR(80) NOT NULL DEFAULT 'OPERATION_APPROVAL',
                    transaction_id INTEGER REFERENCES operation_transactions(id) ON DELETE CASCADE,
                    ticket_number VARCHAR(120),
                    operation_number VARCHAR(120),
                    operation_type_code VARCHAR(50),
                    operation_template_id INTEGER,
                    asset_type_code VARCHAR(50),
                    primary_asset_code VARCHAR(80),
                    location_code VARCHAR(50),
                    raised_by_user_id INTEGER REFERENCES users(id),
                    assigned_policy_id INTEGER REFERENCES operation_workflow_policies(id),
                    assigned_role_ids_json JSONB,
                    assigned_user_ids_json JSONB,
                    status VARCHAR(30) NOT NULL DEFAULT 'Pending',
                    priority VARCHAR(30) NOT NULL DEFAULT 'Normal',
                    due_at TIMESTAMP,
                    taken_by_user_id INTEGER REFERENCES users(id),
                    taken_at TIMESTAMP,
                    acted_by_user_id INTEGER REFERENCES users(id),
                    acted_at TIMESTAMP,
                    action_taken VARCHAR(50),
                    remarks TEXT,
                    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
                );
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS operation_task_events (
                    id SERIAL PRIMARY KEY,
                    task_id INTEGER NOT NULL REFERENCES operation_tasks(id) ON DELETE CASCADE,
                    event_type VARCHAR(80) NOT NULL,
                    old_status VARCHAR(30),
                    new_status VARCHAR(30),
                    actor_user_id INTEGER REFERENCES users(id),
                    actor_display VARCHAR(150),
                    notes TEXT,
                    details JSONB,
                    created_at TIMESTAMP NOT NULL DEFAULT NOW()
                );
                """
            )
        )
        connection.execute(
            text(
                """
                ALTER TABLE operation_tasks
                ALTER COLUMN transaction_id DROP NOT NULL;
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_operation_tasks_user_lookup
                ON operation_tasks(status, task_type, location_code, operation_type_code);
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_operation_tasks_active_approval
                ON operation_tasks(transaction_id)
                WHERE task_type = 'OPERATION_APPROVAL' AND status IN ('Pending', 'In Progress');
                """
            )
        )
        # The paged Task Manager filters on JSONB assignee arrays. GIN indexes
        # keep those membership checks bounded as the task history grows.
        connection.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_operation_tasks_assigned_role_ids_gin
                ON operation_tasks USING GIN (assigned_role_ids_json);
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_operation_tasks_assigned_user_ids_gin
                ON operation_tasks USING GIN (assigned_user_ids_json);
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_operation_tasks_created_at_id
                ON operation_tasks (created_at DESC, id DESC);
                """
            )
        )


def ensure_operation_template_layout_columns():
    with engine.begin() as connection:
        connection.execute(
            text("""
                CREATE TABLE IF NOT EXISTS operation_template_layouts (
                    id SERIAL PRIMARY KEY,
                    template_id INTEGER NOT NULL REFERENCES operation_templates(id) ON DELETE CASCADE,
                    layout_name VARCHAR(150) NOT NULL,
                    version_no INTEGER NOT NULL DEFAULT 1,
                    status VARCHAR(20) NOT NULL DEFAULT 'Draft',
                    is_default VARCHAR(10) NOT NULL DEFAULT 'No',
                    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    CONSTRAINT unique_operation_template_layout_version
                        UNIQUE (template_id, layout_name, version_no)
                );
            """)
        )
        connection.execute(
            text("""
                CREATE TABLE IF NOT EXISTS operation_template_layout_sections (
                    id SERIAL PRIMARY KEY,
                    layout_id INTEGER NOT NULL REFERENCES operation_template_layouts(id) ON DELETE CASCADE,
                    section_key VARCHAR(120) NOT NULL,
                    title VARCHAR(150) NOT NULL,
                    sort_order INTEGER NOT NULL DEFAULT 1,
                    collapsible VARCHAR(10) NOT NULL DEFAULT 'No',
                    default_open VARCHAR(10) NOT NULL DEFAULT 'Yes',
                    visibility_rule_json JSONB,
                    CONSTRAINT unique_operation_template_layout_section_key
                        UNIQUE (layout_id, section_key)
                );
            """)
        )
        connection.execute(
            text("""
                CREATE TABLE IF NOT EXISTS operation_template_layout_items (
                    id SERIAL PRIMARY KEY,
                    layout_id INTEGER NOT NULL REFERENCES operation_template_layouts(id) ON DELETE CASCADE,
                    section_id INTEGER NOT NULL REFERENCES operation_template_layout_sections(id) ON DELETE CASCADE,
                    field_id INTEGER NOT NULL REFERENCES operation_template_fields(id) ON DELETE CASCADE,
                    row_no INTEGER NOT NULL DEFAULT 1,
                    col_start INTEGER NOT NULL DEFAULT 1,
                    col_span INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 1,
                    label_override VARCHAR(150),
                    placeholder_override VARCHAR(150),
                    read_only_override VARCHAR(10),
                    width_mode VARCHAR(30),
                    rule_json JSONB,
                    CONSTRAINT unique_operation_template_layout_field_placement
                        UNIQUE (layout_id, field_id)
                );
            """)
        )
        connection.execute(
            text("""
                CREATE INDEX IF NOT EXISTS ix_operation_template_layouts_template_id
                ON operation_template_layouts(template_id);
            """)
        )
        connection.execute(
            text("""
                CREATE INDEX IF NOT EXISTS ix_operation_template_layout_sections_layout_id
                ON operation_template_layout_sections(layout_id);
            """)
        )
        connection.execute(
            text("""
                CREATE INDEX IF NOT EXISTS ix_operation_template_layout_items_layout_id
                ON operation_template_layout_items(layout_id);
            """)
        )
        connection.execute(
            text("""
                CREATE INDEX IF NOT EXISTS ix_operation_template_layout_items_section_id
                ON operation_template_layout_items(section_id);
            """)
        )
        connection.execute(
            text("""
                CREATE INDEX IF NOT EXISTS ix_operation_template_layout_items_field_id
                ON operation_template_layout_items(field_id);
            """)
        )


def ensure_user_role_multi_role_constraint():
    """Upgrade user_roles from one-role-per-user to unique user/role pairs.

    This additive migration preserves every existing assignment row and ID.
    It is safe to run at every startup. The old single-role constraint is
    removed only after the replacement table/constraint is ready.
    """
    inspector = inspect(engine)
    if "user_roles" not in inspector.get_table_names():
        return

    unique_constraints = inspector.get_unique_constraints("user_roles")
    has_pair_constraint = any(
        set(constraint.get("column_names") or []) == {"user_id", "role_id"}
        for constraint in unique_constraints
    )
    single_user_constraints = [
        constraint
        for constraint in unique_constraints
        if set(constraint.get("column_names") or []) == {"user_id"}
    ]
    if has_pair_constraint and not single_user_constraints:
        return

    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            # Create the replacement constraint first; if it fails, the legacy
            # one-role-per-user constraint remains intact.
            if not has_pair_constraint:
                connection.execute(
                    text(
                        "ALTER TABLE user_roles ADD CONSTRAINT unique_user_role_pair "
                        "UNIQUE (user_id, role_id)"
                    )
                )
            for constraint in single_user_constraints:
                name = constraint.get("name")
                if name:
                    quoted_name = engine.dialect.identifier_preparer.quote(name)
                    connection.execute(
                        text(f"ALTER TABLE user_roles DROP CONSTRAINT IF EXISTS {quoted_name}")
                    )
        return

    if engine.dialect.name == "sqlite":
        # SQLite cannot drop a UNIQUE constraint in-place. Rebuild only this
        # small association table, copying all original values before swapping.
        with engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE user_roles__rbac_upgrade (
                    id INTEGER NOT NULL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT unique_user_role_pair UNIQUE (user_id, role_id)
                )
            """))
            connection.execute(text("""
                INSERT INTO user_roles__rbac_upgrade (id, user_id, role_id, created_at)
                SELECT id, user_id, role_id, created_at FROM user_roles
            """))
            connection.execute(text("DROP TABLE user_roles"))
            connection.execute(text("ALTER TABLE user_roles__rbac_upgrade RENAME TO user_roles"))
            connection.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_user_roles_id ON user_roles(id)"
            ))
        return

    raise RuntimeError(
        f"RBAC user-role migration is not implemented for {engine.dialect.name}"
    )


def ensure_user_location_columns():
    """Add all_locations_access column to users table if missing."""
    inspector = inspect(engine)
    if "users" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("users")}
    if "all_locations_access" not in cols:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE users ADD COLUMN all_locations_access VARCHAR(20) DEFAULT 'No';"
                )
            )
            connection.execute(
                text(
                    "UPDATE users SET all_locations_access = 'No' WHERE all_locations_access IS NULL;"
                )
            )


def seed_default_permissions():
    """Seed the standard permission catalog and convert legacy permissions.

    Catalog permissions are matched by name (case-insensitive) so module
    renames update the existing rows instead of creating duplicates. Legacy
    "Manage <Entity>" permissions are converted once: every role holding one
    is granted the matching Create/Edit/Delete permissions before the legacy
    permission is removed (see app.services.permission_catalog).
    """
    from app.services.audit_service import create_audit_log
    from app.services.permission_catalog import apply_permission_catalog

    db = SessionLocal()
    try:
        result = apply_permission_catalog(db)
        migration = result["migration"]
        if migration["migrated"]:
            create_audit_log(
                db=db,
                module_name="Permission Master",
                action="Migrate Permission Catalog",
                entity_type="Permission",
                entity_label="Module-wise CRUD permission catalog",
                remarks=(
                    "Converted legacy permissions to module-wise CRUD permissions "
                    "and granted the replacements to every role that held them"
                ),
                request_path="startup",
                details={
                    "created_count": result["created_count"],
                    "updated_count": result["updated_count"],
                    "legacy_permissions_removed": migration["legacy_permissions_removed"],
                    "role_permissions_granted": migration["role_permissions_granted"],
                    "roles_affected": migration["roles_affected"],
                    "conversions": migration["conversions"],
                },
            )
        db.commit()
        if result["created_count"] or result["updated_count"]:
            logger.info(
                f"Permission catalog: {result['created_count']} created, "
                f"{result['updated_count']} updated "
                f"({result['total_standard_permissions']} standard permissions)"
            )
        if migration["migrated"]:
            logger.info(
                f"Permission migration: removed {migration['legacy_permissions_removed']} legacy "
                f"permissions, granted {migration['role_permissions_granted']} replacement "
                f"assignments across {migration['roles_affected']} roles"
            )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def seed_admin_role():
    """Create Admin role (if missing), assign ALL permissions to it, and ensure
    the default 'admin' user exists and is assigned the Admin role.
    Runs on every startup so the admin role/user is always fully authorized."""
    from app.utils.security import hash_password
    from app.utils.password_policy import validate_password_policy, reconcile_admin_password_policy
    from app.config import ADMIN_PASSWORD_EXPIRY_DAYS
    import os

    db = SessionLocal()
    try:
        # 1. Ensure Admin role exists
        role = db.query(Role).filter(func.lower(func.trim(Role.role_name)) == "admin").first()
        if not role:
            now = datetime.now(timezone.utc)
            role = Role(
                role_name="Admin",
                description="Full system access — all permissions granted",
                status="Active",
                created_at=now,
                updated_at=now,
            )
            db.add(role)
            db.flush()
            logger.info(f"[SEED] Created 'Admin' role (id={role.id})")
        else:
            logger.info(f"[SEED] 'Admin' role already exists (id={role.id})")

        super_role = db.query(Role).filter(func.lower(func.trim(Role.role_name)) == "super admin").first()
        if not super_role:
            now = datetime.now(timezone.utc)
            super_role = Role(
                role_name="Super Admin",
                description="Reserved top-tier system administration role",
                status="Active",
                created_at=now,
                updated_at=now,
            )
            db.add(super_role)
            db.flush()
            logger.info(f"[SEED] Created 'Super Admin' role (id={super_role.id})")

        # 2. Assign ALL permissions to the Admin role
        all_perms = db.query(Permission).filter(Permission.status == "Active").all()
        assigned = 0
        skipped = 0
        for perm in all_perms:
            exists = (
                db.query(RolePermission)
                .filter(
                    RolePermission.role_id == role.id,
                    RolePermission.permission_id == perm.id,
                )
                .first()
            )
            if exists:
                skipped += 1
                continue
            db.add(RolePermission(
                role_id=role.id,
                permission_id=perm.id,
                created_at=datetime.now(timezone.utc),
            ))
            assigned += 1

        # 3. Ensure default 'admin' user exists and has Admin role
        admin_user = db.query(User).filter(func.lower(func.trim(User.username)) == "admin").first()
        if not admin_user:
            now = datetime.now(timezone.utc)
            admin_password = str(os.getenv("INITIAL_ADMIN_PASSWORD") or "")
            if not admin_password:
                raise RuntimeError("INITIAL_ADMIN_PASSWORD must be provided for first startup")
            validate_password_policy(admin_password, username="admin")
            hashed = hash_password(admin_password)
            admin_user = User(
                full_name="System Administrator",
                username="admin",
                email="admin@hydrocarbon.example.com",
                phone=None,
                department="IT Administration",
                designation="System Administrator",
                password_hash=hashed,
                password_changed_at=now,
                force_password_change="Yes",
                password_never_expires="No",
                password_expiry_days=ADMIN_PASSWORD_EXPIRY_DAYS,
                failed_login_count=0,
                totp_enabled="No",
                force_2fa="No",
                status="Active",
                created_at=now,
                updated_at=now,
            )
            db.add(admin_user)
            db.flush()
            logger.info(f"[SEED] Created 'admin' user (id={admin_user.id})")
            logger.info("[SEED] Initial admin credential accepted; password value is never logged")
        else:
            logger.info(f"[SEED] 'admin' user already exists (id={admin_user.id})")
            # Do not reactivate an administrator account that an operator has
            # intentionally disabled. Authentication checks this status live.
            if str(admin_user.password_never_expires or "").strip().casefold() == "yes":
                admin_user.password_never_expires = "No"
                admin_user.password_expiry_days = ADMIN_PASSWORD_EXPIRY_DAYS
                admin_user.updated_at = datetime.now(timezone.utc)
                logger.info("[SEED] Enabled password expiry for the existing admin user")

        # 4. Add the reserved Admin role without replacing any legacy role
        # assignments. The association table supports multiple roles after the
        # additive migration above; preserving previous assignments avoids data loss.
        user_role = (
            db.query(UserRole)
            .filter(UserRole.user_id == admin_user.id, UserRole.role_id == role.id)
            .first()
        )
        if not user_role:
            user_role = UserRole(user_id=admin_user.id, role_id=role.id)
            db.add(user_role)
            db.flush()
            logger.info(f"[SEED] Assigned 'Admin' role to 'admin' user")
        else:
            logger.info(f"[SEED] 'admin' user already has 'Admin' role")

        super_assignment = db.query(UserRole).filter(
            UserRole.user_id == admin_user.id,
            UserRole.role_id == super_role.id,
        ).first()
        if not super_assignment:
            db.add(UserRole(user_id=admin_user.id, role_id=super_role.id))
            db.flush()
            logger.info("[SEED] Assigned 'Super Admin' role to bootstrap 'admin' user")

        # Reconcile every current Admin / Super Admin holder now that roles
        # have been seeded, not only on the next application restart.
        for holder in db.query(User).all():
            if reconcile_admin_password_policy(holder, db=db):
                holder.updated_at = datetime.now(timezone.utc)

        # 5. Verify the setup
        logger.info(f"[SEED] VERIFICATION: admin user (id={admin_user.id}) -> role (id={role.id}, name={role.role_name})")

        db.commit()
        if assigned:
            logger.info(f"[SEED] Assigned {assigned} permissions to 'Admin' role ({skipped} already existed)")
        else:
            logger.info(f"[SEED] Admin role already has all {skipped} permissions assigned")
    except Exception as e:
        db.rollback()
        logger.error("[SEED] startup failed (error_type=%s)", type(e).__name__)
        raise
    finally:
        db.close()


def verify_admin_setup():
    """Verify admin user has Admin role with all permissions. Returns dict with status."""
    db = SessionLocal()
    try:
        admin_user = db.query(User).filter(func.lower(func.trim(User.username)) == "admin").first()
        if not admin_user:
            return {"ok": False, "error": "admin user not found"}

        admin_roles = (
            db.query(Role)
            .join(UserRole, UserRole.role_id == Role.id)
            .filter(UserRole.user_id == admin_user.id)
            .all()
        )
        role = next(
            (candidate for candidate in admin_roles if str(candidate.role_name or "").strip().casefold() == "admin"),
            None,
        )
        if not role:
            return {"ok": False, "error": "admin user has no Admin role assignment"}

        # Count only active permissions assigned to the active Admin role.
        perm_count = (
            db.query(RolePermission)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .filter(RolePermission.role_id == role.id, Permission.status == "Active")
            .count()
        )
        total_active_perms = db.query(Permission).filter(Permission.status == "Active").count()

        return {
            "ok": True,
            "admin_user_id": admin_user.id,
            "admin_username": admin_user.username,
            "admin_status": admin_user.status,
            "role_id": role.id,
            "role_name": role.role_name,
            "role_status": role.status,
            "permissions_assigned": perm_count,
            "total_active_permissions": total_active_perms,
            "has_all_permissions": perm_count >= total_active_perms,
        }
    finally:
        db.close()


ROLE_LOCATIONS_DDL = (
    """
    CREATE TABLE IF NOT EXISTS role_locations (
        id SERIAL PRIMARY KEY,
        role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
        location_code VARCHAR(50) NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        CONSTRAINT unique_role_location UNIQUE (role_id, location_code)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_role_locations_id
    ON role_locations(id);
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_role_locations_role_id
    ON role_locations(role_id);
    """,
)


def _role_location_table_is_missing() -> bool:
    """True when ``role_locations`` still has to be created on this database."""
    inspector = inspect(engine)
    table_names = inspector.get_table_names()
    if "role_locations" in table_names:
        return False
    # Without the referenced table the DDL cannot run; create_all will get to it
    # on the next start once roles exists.
    return "roles" in table_names


def ensure_role_location_table():
    """Create the ``role_locations`` table for per-role location scope.

    PERMISSION_CRITERIA_MODEL.md section 7.2: a user's effective location scope
    is the additive union of the *user_locations* rows and the *role_locations*
    rows of every active role the user holds. A role therefore can only widen a
    user's scope, never remove a location assigned directly to the user.

    ``Base.metadata.create_all`` already creates the table on fresh databases;
    this helper covers existing PostgreSQL deployments and is safe to run on
    every application start.
    """
    if not _role_location_table_is_missing():
        return

    with engine.begin() as connection:
        for statement in ROLE_LOCATIONS_DDL:
            connection.execute(text(statement))


REPORT_LOCATION_SCOPES_DDL = (
    """
    CREATE TABLE IF NOT EXISTS user_report_locations (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        location_code VARCHAR(50) NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        CONSTRAINT unique_user_report_location UNIQUE (user_id, location_code)
    );
    """,
    "CREATE INDEX IF NOT EXISTS ix_user_report_locations_user_id ON user_report_locations(user_id);",
    """
    CREATE TABLE IF NOT EXISTS role_report_locations (
        id SERIAL PRIMARY KEY,
        role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
        location_code VARCHAR(50) NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        CONSTRAINT unique_role_report_location UNIQUE (role_id, location_code)
    );
    """,
    "CREATE INDEX IF NOT EXISTS ix_role_report_locations_role_id ON role_report_locations(role_id);",
)


def ensure_report_location_scope_tables():
    """Create additive report-only user and role location grants."""
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    if not {"users", "roles"}.issubset(table_names):
        return
    if {"user_report_locations", "role_report_locations"}.issubset(table_names):
        return
    with engine.begin() as connection:
        for statement in REPORT_LOCATION_SCOPES_DDL:
            connection.execute(text(statement))


def ensure_export_operations_tables():
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS export_locations (
                id SERIAL PRIMARY KEY,
                location_name VARCHAR(150) NOT NULL,
                location_code VARCHAR(50) NOT NULL UNIQUE,
                description TEXT,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS export_entities (
                id SERIAL PRIMARY KEY,
                entity_name VARCHAR(200) NOT NULL,
                entity_code VARCHAR(50) NOT NULL UNIQUE,
                description TEXT,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS export_blocks (
                id SERIAL PRIMARY KEY,
                block_name VARCHAR(200) NOT NULL,
                block_code VARCHAR(50) NOT NULL UNIQUE,
                description TEXT,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS export_location_entities (
                id SERIAL PRIMARY KEY,
                location_code VARCHAR(50) NOT NULL REFERENCES export_locations(location_code) ON DELETE CASCADE,
                entity_code VARCHAR(50) NOT NULL REFERENCES export_entities(entity_code) ON DELETE CASCADE,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                CONSTRAINT unique_export_location_entity UNIQUE (location_code, entity_code)
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS export_entity_blocks (
                id SERIAL PRIMARY KEY,
                entity_code VARCHAR(50) NOT NULL REFERENCES export_entities(entity_code) ON DELETE CASCADE,
                block_code VARCHAR(50) NOT NULL REFERENCES export_blocks(block_code) ON DELETE CASCADE,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                CONSTRAINT unique_export_entity_block UNIQUE (entity_code, block_code)
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS export_permits (
                id SERIAL PRIMARY KEY,
                permit_number VARCHAR(100) NOT NULL UNIQUE,
                location_code VARCHAR(50) NOT NULL REFERENCES export_locations(location_code) ON DELETE RESTRICT,
                entity_code VARCHAR(50) NOT NULL REFERENCES export_entities(entity_code) ON DELETE RESTRICT,
                block_code VARCHAR(50) NOT NULL REFERENCES export_blocks(block_code) ON DELETE RESTRICT,
                quarter VARCHAR(20) NOT NULL,
                permit_volume DOUBLE PRECISION NOT NULL DEFAULT 0,
                supplementary_permit VARCHAR(10) NOT NULL DEFAULT 'No',
                remarks TEXT,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_by VARCHAR(150),
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS export_transactions (
                id SERIAL PRIMARY KEY,
                bl_date DATE NOT NULL,
                location_code VARCHAR(50) NOT NULL REFERENCES export_locations(location_code) ON DELETE RESTRICT,
                entity_code VARCHAR(50) NOT NULL REFERENCES export_entities(entity_code) ON DELETE RESTRICT,
                block_code VARCHAR(50) NOT NULL REFERENCES export_blocks(block_code) ON DELETE RESTRICT,
                volume DOUBLE PRECISION NOT NULL DEFAULT 0,
                consignee VARCHAR(200) NOT NULL,
                destination VARCHAR(200) NOT NULL,
                country VARCHAR(150) NOT NULL,
                vessel_name VARCHAR(200),
                quarter VARCHAR(20) NOT NULL,
                permit_number VARCHAR(100),
                created_by VARCHAR(150),
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """))
        connection.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_export_transactions_bl_date ON export_transactions(bl_date);
        """))
        connection.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_export_transactions_quarter ON export_transactions(quarter);
        """))
        connection.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_export_transactions_permit_number ON export_transactions(permit_number);
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS export_configs (
                id SERIAL PRIMARY KEY,
                config_key VARCHAR(100) NOT NULL UNIQUE,
                config_value TEXT,
                description TEXT,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS export_consignees (
                id SERIAL PRIMARY KEY,
                consignee_name VARCHAR(200) NOT NULL UNIQUE,
                description TEXT,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """))

        # Add missing columns to tables that may have been created by older model versions
        for sql in [
            "ALTER TABLE export_permits ADD COLUMN IF NOT EXISTS remarks TEXT;",
            "ALTER TABLE export_permits ADD COLUMN IF NOT EXISTS supplementary_permit VARCHAR(10) NOT NULL DEFAULT 'No';",
            "ALTER TABLE export_permits ADD COLUMN IF NOT EXISTS created_by VARCHAR(150);",
            "ALTER TABLE export_transactions ADD COLUMN IF NOT EXISTS permit_number VARCHAR(100);",
            "ALTER TABLE export_transactions ADD COLUMN IF NOT EXISTS created_by VARCHAR(150);",
            "ALTER TABLE export_transactions ADD COLUMN IF NOT EXISTS destination VARCHAR(200);",
            "ALTER TABLE export_transactions ADD COLUMN IF NOT EXISTS country VARCHAR(150);",
            "ALTER TABLE export_transactions ADD COLUMN IF NOT EXISTS consignee VARCHAR(200);",
            "ALTER TABLE export_transactions ADD COLUMN IF NOT EXISTS remarks TEXT;",
            "ALTER TABLE export_transactions ADD COLUMN IF NOT EXISTS vessel_name VARCHAR(200);",
            "ALTER TABLE export_locations ADD COLUMN IF NOT EXISTS description TEXT;",
            "ALTER TABLE export_entities ADD COLUMN IF NOT EXISTS description TEXT;",
            "ALTER TABLE export_blocks ADD COLUMN IF NOT EXISTS description TEXT;",
        ]:
            connection.execute(text(sql))

        # Ensure status column has a database-level default (in case table was created by ORM without one)
        connection.execute(text("""
            ALTER TABLE export_configs ALTER COLUMN status SET DEFAULT 'Active';
        """))
        connection.execute(text("""
            UPDATE export_configs SET status = 'Active' WHERE status IS NULL;
        """))

        # Seed default configs
        connection.execute(text("""
            INSERT INTO export_configs (config_key, config_value, description, status)
            VALUES ('permit_insufficiency_threshold_pct', '90', 'Permit insufficiency alert threshold (%)', 'Active')
            ON CONFLICT (config_key) DO NOTHING;
        """))
        connection.execute(text("""
            INSERT INTO export_configs (config_key, config_value, description, status)
            VALUES ('default_export_uom', 'bbls', 'Default unit of measure for volumes', 'Active')
            ON CONFLICT (config_key) DO NOTHING;
        """))


def migrate_boolean_columns():
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    # Map of table -> list of (column, temp_default_if_missing)
    boolean_columns = {
        "users": [
            ("force_password_change", "No"),
            ("password_never_expires", "No"),
            ("totp_enabled", "No"),
            ("force_2fa", "No"),
            ("is_active", "Yes"),
        ],
        "assets": [
            ("is_active", "Yes"),
        ],
        "barges": [
            ("is_active", "Yes"),
        ],
        "tanks": [
            ("is_active", "Yes"),
        ],
        "vessels": [
            ("is_active", "Yes"),
        ],
        "shuttles": [
            ("is_active", "Yes"),
        ],
        "fso": [
            ("is_active", "Yes"),
        ],
        "locations": [
            ("is_active", "Yes"),
        ],
        "asset_types": [
            ("is_active", "Yes"),
        ],
        "roles": [
            ("is_active", "Yes"),
        ],
    }

    with engine.begin() as conn:
        for table_name, columns in boolean_columns.items():
            if table_name not in existing_tables:
                continue

            table_cols = {c["name"] for c in inspector.get_columns(table_name)}
            for col_name, default_val in columns:
                if col_name not in table_cols:
                    continue

                col_type = str(
                    [c["type"] for c in inspector.get_columns(table_name) if c["name"] == col_name][0]
                )
                if "BOOLEAN" in col_type.upper():
                    continue

                conn.execute(text(
                    f'UPDATE {table_name} SET {col_name} = \'Yes\' '
                    f'WHERE {col_name} NOT IN (\'Yes\', \'No\') OR {col_name} IS NULL;'
                ))
                conn.execute(text(
                    f'ALTER TABLE {table_name} ALTER COLUMN {col_name} '
                    f'DROP DEFAULT;'
                ))
                conn.execute(text(
                    f'ALTER TABLE {table_name} ALTER COLUMN {col_name} '
                    f'TYPE BOOLEAN USING (CASE WHEN {col_name} = \'Yes\' THEN TRUE ELSE FALSE END);'
                ))
                conn.execute(text(
                    f'ALTER TABLE {table_name} ALTER COLUMN {col_name} '
                    f'SET DEFAULT FALSE;'
                ))


def ensure_tank_stock_ledger_multi_entry_constraint():
    inspector = inspect(engine)

    if "tank_stock_ledger" not in inspector.get_table_names():
        return

    existing_constraints = {
        c["name"] for c in inspector.get_unique_constraints("tank_stock_ledger")
    }

    if "unique_tank_stock_ledger_transaction" not in existing_constraints:
        return

    with engine.begin() as connection:
        connection.execute(text(
            "ALTER TABLE tank_stock_ledger DROP CONSTRAINT unique_tank_stock_ledger_transaction;"
        ))
        connection.execute(text(
            "ALTER TABLE tank_stock_ledger ADD CONSTRAINT unique_tank_stock_ledger_transaction_tank UNIQUE (transaction_id, tank_asset_code);"
        ))


def ensure_operation_transaction_indexes():
    """Indexes for the register / summary filter columns.

    ``Base.metadata.create_all`` only creates indexes on fresh databases,
    so existing deployments need them added explicitly. The transaction
    register and the tank/out-turn summaries filter and sort by these
    columns on every page load; without indexes PostgreSQL sequentially
    scans ``operation_transactions`` (and the payload join scans
    ``operation_transaction_values``), which is what made those pages take
    longer and longer as history grew.
    """
    inspector = inspect(engine)
    table_names = inspector.get_table_names()

    statements = []

    if "operation_transactions" in table_names:
        statements += [
            "CREATE INDEX IF NOT EXISTS ix_operation_transactions_operation_date "
            "ON operation_transactions (operation_date);",
            "CREATE INDEX IF NOT EXISTS ix_operation_transactions_status "
            "ON operation_transactions (status);",
            "CREATE INDEX IF NOT EXISTS ix_operation_transactions_origin_location_code "
            "ON operation_transactions (origin_location_code);",
            "CREATE INDEX IF NOT EXISTS ix_operation_transactions_operation_type_code "
            "ON operation_transactions (operation_type_code);",
            "CREATE INDEX IF NOT EXISTS ix_operation_transactions_primary_asset_code "
            "ON operation_transactions (primary_asset_code);",
            # Summary reports: approved gauging tickets per location/tank in date order.
            "CREATE INDEX IF NOT EXISTS ix_operation_transactions_status_location_asset_date "
            "ON operation_transactions (status, origin_location_code, primary_asset_code, operation_date, id);",
        ]

    if "operation_transaction_values" in table_names:
        statements += [
            "CREATE INDEX IF NOT EXISTS ix_operation_transaction_values_transaction_field "
            "ON operation_transaction_values (transaction_id, field_code);",
        ]

    if "tank_stock_ledger" in table_names:
        statements += [
            "CREATE INDEX IF NOT EXISTS ix_tank_stock_ledger_location_asset_date "
            "ON tank_stock_ledger (location_code, tank_asset_code, accounting_date, id);",
        ]

    if not statements:
        return

    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def ensure_movement_mapping_management_columns():
    """Additive compatibility migration for editable/auditable mappings.

    Movement mappings are live accounting records, so no existing values are
    rewritten. Legacy mapping items simply retain NULL for GSV until new data
    is explicitly mapped (or a user re-adds them).
    """
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    column_sql = {
        "movement_mappings": {
            "archived_at": "ALTER TABLE movement_mappings ADD COLUMN archived_at TIMESTAMP;",
            "archived_by": "ALTER TABLE movement_mappings ADD COLUMN archived_by VARCHAR(150);",
        },
        "movement_mapping_items": {
            "gsv_bbl": "ALTER TABLE movement_mapping_items ADD COLUMN gsv_bbl DOUBLE PRECISION;",
        },
        "movement_mapping_comparisons": {
            "source_gsv_bbl": "ALTER TABLE movement_mapping_comparisons ADD COLUMN source_gsv_bbl DOUBLE PRECISION;",
            "target_gsv_bbl": "ALTER TABLE movement_mapping_comparisons ADD COLUMN target_gsv_bbl DOUBLE PRECISION;",
        },
    }

    with engine.begin() as connection:
        for table_name, columns in column_sql.items():
            if table_name not in table_names:
                continue
            existing = {column["name"] for column in inspector.get_columns(table_name)}
            for column_name, sql in columns.items():
                if column_name not in existing:
                    connection.execute(text(sql))
        if "movement_mappings" in table_names:
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_movement_mappings_archived_at "
                    "ON movement_mappings (archived_at);"
                )
            )


def ensure_sender_receiver_pairing_backfill():
    """
    Align historical operation transactions with the clubbed Sender /
    Receiver dropdowns of the Operation Entry page.

    The entry form now has one "Sender" dropdown (origin + sender) and one
    "Receiver" dropdown (destination + receiver). The four columns are kept,
    but from now on both columns of a pair hold the same value. Rows created
    before the change only have one side populated, so this fills the blank
    side from its partner - and nothing else:

      * ``sender_location_code``       <- ``origin_location_code``
      * ``origin_location_code``       <- ``sender_location_code``
      * ``receiver_location_code``     <- ``destination_location_code``
      * ``destination_location_code``  <- ``receiver_location_code``

    Safety notes: only NULL / blank columns are written, never an existing
    value; no row is inserted or deleted; the statements are idempotent, so
    they can run on every start-up; and a failure is reported without
    blocking start-up. Tracking modules also resolve the pair on read
    (``app.services.location_pairing``), so this backfill is an additional
    consistency net for queries that read a single column - the feature does
    not depend on it.
    """
    inspector = inspect(engine)
    if "operation_transactions" not in inspector.get_table_names():
        return

    statements = [
        """
        UPDATE operation_transactions
           SET sender_location_code = origin_location_code
         WHERE (sender_location_code IS NULL OR trim(sender_location_code) = '')
           AND origin_location_code IS NOT NULL
           AND trim(origin_location_code) <> ''
        """,
        """
        UPDATE operation_transactions
           SET origin_location_code = sender_location_code
         WHERE (origin_location_code IS NULL OR trim(origin_location_code) = '')
           AND sender_location_code IS NOT NULL
           AND trim(sender_location_code) <> ''
        """,
        """
        UPDATE operation_transactions
           SET receiver_location_code = destination_location_code
         WHERE (receiver_location_code IS NULL OR trim(receiver_location_code) = '')
           AND destination_location_code IS NOT NULL
           AND trim(destination_location_code) <> ''
        """,
        """
        UPDATE operation_transactions
           SET destination_location_code = receiver_location_code
         WHERE (destination_location_code IS NULL OR trim(destination_location_code) = '')
           AND receiver_location_code IS NOT NULL
           AND trim(receiver_location_code) <> ''
        """,
    ]

    try:
        with engine.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))
    except Exception as error:  # pragma: no cover - start-up must not fail
        logger.warning("[migrations] sender/receiver pairing backfill skipped (error_type=%s)", type(error).__name__)


FSO_SHUTTLE_PAYLOAD_FIELD_CODES = ("fso_payload", "shuttle_payload")


def ensure_fso_shuttle_payload_operation_date():
    """Add the operation date to FSO / Shuttle payloads that predate it.

    The Operation Date input was removed from the Operation Entry metadata
    section and the date now lives inside each asset-specific payload, exactly
    like the tank gauging date, the tanker transaction date and the multi-tank
    before/after dates. The FSO and Shuttle payloads used to carry only the
    event time, so this migration completes them:

      * it only ADDS ``inputs.operation_date`` to ``fso_payload`` and
        ``shuttle_payload`` rows that do not have it yet;
      * the value comes from the ticket's own ``operation_transactions.
        operation_date`` column - the date every report already uses - so no
        displayed / reported value changes;
      * an existing payload date is never overwritten, no key is removed, no
        quantity is recalculated, and no row is inserted or deleted;
      * it is idempotent, so it can run on every start-up, and a failure is
        reported without blocking start-up.

    ``operation_transactions.operation_date`` stays the authoritative column:
    the payload date is the copy the entry layout edits, and both are kept in
    sync when a draft ticket is saved.
    """
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    if (
        "operation_transactions" not in table_names
        or "operation_transaction_values" not in table_names
    ):
        return

    session = SessionLocal()
    try:
        # Read first (streamed in batches, column based so no ORM objects are
        # kept in the identity map), write afterwards.
        statement = (
            select(
                OperationTransactionValue.id,
                OperationTransactionValue.field_value,
                OperationTransaction.operation_date,
            )
            .join(
                OperationTransaction,
                OperationTransaction.id == OperationTransactionValue.transaction_id,
            )
            .where(
                OperationTransactionValue.field_code.in_(
                    FSO_SHUTTLE_PAYLOAD_FIELD_CODES
                ),
                OperationTransaction.operation_date.isnot(None),
            )
            .order_by(OperationTransactionValue.id)
            .execution_options(yield_per=500)
        )

        completed = []

        result = session.execute(statement)
        try:
            for value_id, payload, operation_date in result:
                # Payloads are JSONB objects. A string-encoded payload is
                # parsed before it is completed; anything else is untouched.
                if isinstance(payload, str):
                    try:
                        payload = json.loads(payload)
                    except (TypeError, ValueError):
                        continue

                if not isinstance(payload, dict):
                    continue

                existing_inputs = payload.get("inputs")
                if existing_inputs is None:
                    inputs = {}
                elif isinstance(existing_inputs, dict):
                    inputs = dict(existing_inputs)
                else:
                    # Unexpected shape - do not rewrite it.
                    continue

                if str(inputs.get("operation_date") or "").strip():
                    continue

                date_text = (
                    operation_date.isoformat()
                    if hasattr(operation_date, "isoformat")
                    else str(operation_date).strip()
                )

                if not date_text:
                    continue

                inputs["operation_date"] = date_text[:10]
                completed.append((value_id, {**payload, "inputs": inputs}))
        finally:
            result.close()

        updated = 0
        for value_id, payload in completed:
            value = session.get(OperationTransactionValue, value_id)
            if value is None:
                continue
            value.field_value = payload
            flag_modified(value, "field_value")
            updated += 1

        if updated:
            session.commit()
            logger.info(
                f"[migrations] fso/shuttle payload operation date added to "
                f"{updated} row(s)"
            )
    except Exception as error:  # pragma: no cover - start-up must not fail
        session.rollback()
        logger.warning("[migrations] fso/shuttle payload date backfill skipped (error_type=%s)", type(error).__name__)
    finally:
        session.close()


def ensure_payload_operation_dates():
    """Align stored operation/accounting dates with the payload date/time.

    The Operation Date metadata input was removed from Operation Entry: a
    ticket's operation date/time is the value entered inside its operation
    type payload (gauging date/time, tanker transaction date/time,
    multi-tank before date/time, reading date/time, FSO/Shuttle operation
    date + event time). Tickets recorded while the metadata date still
    existed may carry a metadata ``operation_date`` (and a Tank Stock
    Ledger accounting day derived from the metadata start date/time) that
    disagrees with their payload.

    This backfill makes the payload win, everywhere the old dates were
    copied:

      * ``operation_transactions.operation_date`` is set to the payload
        operation date (ticket numbers are never regenerated);
      * ``tank_stock_ledger.operation_date`` follows the payload kept in
        ``source_payload`` and its accounting date / day window / setting
        are recomputed from the payload moment under the location's
        Location Accounting Day Setting, after which the affected
        (location, tank) running balances are rebuilt chronologically;
      * ``vessel_stock_ledger.operation_date`` follows its ticket's
        corrected operation date.

    Payloads themselves are never modified, no row is inserted or deleted,
    quantities are never recalculated (only dates and the date-derived
    ledger ordering/balances), and the whole pass is idempotent - a
    second run finds every date already equal to its payload date and
    changes nothing. A failure is reported without blocking start-up.
    """
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    if (
        "operation_transactions" not in table_names
        or "operation_transaction_values" not in table_names
    ):
        return

    from app.services.operation_datetime import (
        PAYLOAD_FIELD_CODES,
        get_payload_operation_parts,
        operation_parts_from_values,
    )

    session = SessionLocal()
    try:
        # --- 1. operation_transactions.operation_date -------------------
        statement = (
            select(
                OperationTransactionValue.transaction_id,
                OperationTransactionValue.field_code,
                OperationTransactionValue.field_value,
            )
            .where(
                OperationTransactionValue.field_code.in_(PAYLOAD_FIELD_CODES),
                OperationTransactionValue.field_value.isnot(None),
            )
            .order_by(OperationTransactionValue.id)
        )

        values_by_transaction = {}
        result = session.execute(statement)
        try:
            for transaction_id, field_code, field_value in result:
                values_by_transaction.setdefault(transaction_id, []).append(
                    {"field_code": field_code, "field_value": field_value}
                )
        finally:
            result.close()

        updated_transactions = 0
        corrected_operation_dates = {}
        for transaction_id, values in values_by_transaction.items():
            payload_date, _payload_time = operation_parts_from_values(values)
            if payload_date is None:
                continue

            transaction = session.get(OperationTransaction, transaction_id)
            if transaction is None:
                continue

            if transaction.operation_date != payload_date:
                transaction.operation_date = payload_date
                updated_transactions += 1
            corrected_operation_dates[transaction_id] = payload_date

        # --- 2. tank_stock_ledger sync + accounting day + rebuild ------
        updated_ledger_rows = 0
        if "tank_stock_ledger" in table_names:
            from app.routers.reports import sync_and_rebuild_location_tank_stock_ledger

            try:
                sync_summary = sync_and_rebuild_location_tank_stock_ledger(
                    db=session
                )
                updated_ledger_rows = int(
                    sync_summary.get("rows_scanned", 0)
                ) + int(sync_summary.get("rows_created", 0))
            except Exception as error:  # pragma: no cover
                logger.warning(
                    "[migrations] payload operation date ledger sync/rebuild skipped (error_type=%s)",
                    type(error).__name__,
                )

        # --- 3. vessel_stock_ledger.operation_date ----------------------
        updated_vessel_rows = 0
        if "vessel_stock_ledger" in table_names and corrected_operation_dates:
            from app.models import VesselStockLedger

            for vessel_row in session.query(VesselStockLedger).all():
                payload_date = corrected_operation_dates.get(
                    vessel_row.transaction_id
                )
                if payload_date is None:
                    continue
                if vessel_row.operation_date != payload_date:
                    vessel_row.operation_date = payload_date
                    updated_vessel_rows += 1

        if updated_transactions or updated_ledger_rows or updated_vessel_rows:
            session.commit()
            logger.info(
                "[migrations] payload operation dates applied: "
                f"{updated_transactions} transaction(s), "
                f"{updated_ledger_rows} tank stock ledger row(s), "
                f"{updated_vessel_rows} vessel stock ledger row(s)"
            )
    except Exception as error:  # pragma: no cover - start-up must not fail
        session.rollback()
        logger.warning("[migrations] payload operation date backfill skipped (error_type=%s)", type(error).__name__)
    finally:
        session.close()


def ensure_asset_calibration_unique_asset_index():
    """Enforce one calibration chart per asset (case-insensitive asset code).

    Idempotent and additive only. Installations that already contain
    duplicate charts for the same asset are reported and left untouched --
    no user data is ever modified or deleted here. The application-level
    guard in the calibration endpoints prevents new duplicates regardless;
    this unique index closes the remaining race window. If duplicates are
    found the index is skipped (an administrator must decide which chart to
    keep) instead of failing start-up.
    """
    inspector = inspect(engine)
    if "asset_calibration_tables" not in inspector.get_table_names():
        return

    try:
        with engine.begin() as connection:
            duplicates = connection.execute(
                text(
                    "SELECT lower(asset_code) AS asset_code, count(*) AS chart_count "
                    "FROM asset_calibration_tables "
                    "GROUP BY lower(asset_code) "
                    "HAVING count(*) > 1"
                )
            ).fetchall()
            if duplicates:
                summary = ", ".join(
                    f"{row.asset_code} ({row.chart_count} charts)"
                    for row in duplicates[:20]
                )
                logger.info(
                    "[migrations] Asset calibration one-chart-per-asset unique index "
                    f"skipped: duplicate calibration charts already exist for: {summary}. "
                    "Merge or delete the duplicates, then restart to enforce the index."
                )
                return
            connection.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_asset_calibration_tables_lower_asset_code "
                    "ON asset_calibration_tables (lower(asset_code));"
                )
            )
    except Exception as error:  # pragma: no cover - start-up must not fail
        logger.warning("[migrations] asset calibration unique asset index skipped (error_type=%s)", type(error).__name__)


def ensure_asset_calibration_table_indexes():
    """Indexes for asset calibration table lookups.

    The asset calibration list endpoint filters tables by asset/location scope
    and loads every data row for the visible tables. Without indexes PostgreSQL
    sequentially scans ``asset_calibration_tables`` and ``asset_calibration_data``
    as history grows, which is what made loading asset calibration tables time
    out. These indexes keep the scoped lookup and per-table row fetch fast.
    """
    inspector = inspect(engine)
    table_names = inspector.get_table_names()

    statements = []

    if "asset_calibration_tables" in table_names:
        statements += [
            "CREATE INDEX IF NOT EXISTS ix_asset_calibration_tables_asset_code "
            "ON asset_calibration_tables (asset_code);",
            "CREATE INDEX IF NOT EXISTS ix_asset_calibration_tables_status "
            "ON asset_calibration_tables (status);",
        ]

    if "asset_calibration_data" in table_names:
        statements += [
            "CREATE INDEX IF NOT EXISTS ix_asset_calibration_data_table_row "
            "ON asset_calibration_data (calibration_table_id, row_number);",
        ]

    if not statements:
        return

    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def ensure_book_stock_tables():
    """Book Data — Book Stock Management tables + default settings.

    Idempotent: safe on fresh databases (Base.metadata.create_all already
    created the tables) and on existing installations.
    """
    from app.services.book_stock_calculations import DEFAULT_SETTINGS, SETTING_DESCRIPTIONS

    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS book_stock_products (
                id SERIAL PRIMARY KEY,
                product_code VARCHAR(50) NOT NULL UNIQUE,
                product_name VARCHAR(150) NOT NULL,
                unit VARCHAR(30) NOT NULL DEFAULT 'BBL',
                description TEXT,
                display_order INTEGER NOT NULL DEFAULT 0,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_by VARCHAR(150),
                updated_by VARCHAR(150),
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS book_stock_fields (
                id SERIAL PRIMARY KEY,
                field_code VARCHAR(50) NOT NULL UNIQUE,
                field_name VARCHAR(200) NOT NULL,
                entity_code VARCHAR(50) NOT NULL,
                block_code VARCHAR(50) NOT NULL,
                description TEXT,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_by VARCHAR(150),
                updated_by VARCHAR(150),
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
                CONSTRAINT unique_book_stock_field_name UNIQUE (entity_code, block_code, field_name)
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS book_stock_field_products (
                id SERIAL PRIMARY KEY,
                field_id INTEGER NOT NULL REFERENCES book_stock_fields(id) ON DELETE CASCADE,
                product_code VARCHAR(50) NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                CONSTRAINT unique_book_stock_field_product UNIQUE (field_id, product_code)
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS book_stock_daily_entries (
                id SERIAL PRIMARY KEY,
                entry_date DATE NOT NULL,
                entity_code VARCHAR(50) NOT NULL,
                block_code VARCHAR(50) NOT NULL,
                product_code VARCHAR(50) NOT NULL,
                opening_stock DOUBLE PRECISION NOT NULL DEFAULT 0,
                production DOUBLE PRECISION NOT NULL DEFAULT 0,
                dispatch DOUBLE PRECISION NOT NULL DEFAULT 0,
                adjustment DOUBLE PRECISION NOT NULL DEFAULT 0,
                closing_stock DOUBLE PRECISION NOT NULL DEFAULT 0,
                opening_carried VARCHAR(10) NOT NULL DEFAULT 'No',
                remarks TEXT,
                created_by VARCHAR(150),
                updated_by VARCHAR(150),
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
                CONSTRAINT unique_book_stock_daily_entry UNIQUE (entry_date, entity_code, block_code, product_code)
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS book_stock_field_productions (
                id SERIAL PRIMARY KEY,
                entry_id INTEGER NOT NULL REFERENCES book_stock_daily_entries(id) ON DELETE CASCADE,
                field_id INTEGER,
                field_code VARCHAR(50) NOT NULL,
                field_name VARCHAR(200) NOT NULL,
                entity_code VARCHAR(50) NOT NULL,
                block_code VARCHAR(50) NOT NULL,
                product_code VARCHAR(50) NOT NULL,
                production_qty DOUBLE PRECISION NOT NULL DEFAULT 0,
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                CONSTRAINT unique_book_stock_entry_field UNIQUE (entry_id, field_code)
            );
        """))
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS book_stock_configs (
                id SERIAL PRIMARY KEY,
                config_key VARCHAR(100) NOT NULL UNIQUE,
                config_value TEXT,
                description TEXT,
                status VARCHAR(20) NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """))
        for statement in (
            "CREATE INDEX IF NOT EXISTS ix_book_stock_fields_entity_block ON book_stock_fields(entity_code, block_code);",
            "CREATE INDEX IF NOT EXISTS ix_book_stock_field_products_product ON book_stock_field_products(product_code);",
            "CREATE INDEX IF NOT EXISTS ix_book_stock_daily_entries_date ON book_stock_daily_entries(entry_date);",
            "CREATE INDEX IF NOT EXISTS ix_book_stock_daily_entries_entity ON book_stock_daily_entries(entity_code);",
            "CREATE INDEX IF NOT EXISTS ix_book_stock_daily_entries_block ON book_stock_daily_entries(block_code);",
            "CREATE INDEX IF NOT EXISTS ix_book_stock_daily_entries_product ON book_stock_daily_entries(product_code);",
            "CREATE INDEX IF NOT EXISTS ix_book_stock_field_productions_entry ON book_stock_field_productions(entry_id);",
            "CREATE INDEX IF NOT EXISTS ix_book_stock_field_productions_entity ON book_stock_field_productions(entity_code);",
        ):
            connection.execute(text(statement))
        for key, value in DEFAULT_SETTINGS.items():
            connection.execute(
                text("""
                    INSERT INTO book_stock_configs (config_key, config_value, description, status)
                    VALUES (:key, :value, :description, 'Active')
                    ON CONFLICT (config_key) DO NOTHING;
                """),
                {"key": key, "value": value, "description": SETTING_DESCRIPTIONS.get(key)},
            )


def ensure_ai_intelligence_tables():
    """Create the additive AI memory, review and asset-profile tables."""
    from app.models import (
        AssetMetricProfile,
        AssistantConversation,
        AssistantMemory,
        EntryCheckReview,
    )

    for model in (
        AssistantMemory,
        AssistantConversation,
        EntryCheckReview,
        AssetMetricProfile,
    ):
        model.__table__.create(bind=engine, checkfirst=True)



def ensure_reconciliation_infrastructure():
    """Create the additive Product master and reconciliation tables/indexes.

    Idempotent on new and existing installations. ``Base.metadata.create_all``
    creates them on a fresh database; this helper guarantees the same result on
    an existing deployment without touching any operational table, column or row.
    """
    from app.models import (
        Product,
        ReconciliationCoverage,
        ReconciliationDecision,
        ReconciliationEvidence,
        ReconciliationLine,
        ReconciliationPolicy,
        ReconciliationRun,
        ReconciliationSourceMapping,
    )

    tables = [
        Product.__table__,
        ReconciliationPolicy.__table__,
        ReconciliationSourceMapping.__table__,
        ReconciliationRun.__table__,
        ReconciliationLine.__table__,
        ReconciliationEvidence.__table__,
        ReconciliationDecision.__table__,
        ReconciliationCoverage.__table__,
    ]
    for table in tables:
        try:
            table.create(bind=engine, checkfirst=True)
            for index in table.indexes:
                index.create(bind=engine, checkfirst=True)
        except Exception as exc:  # pragma: no cover - defensive startup log
            logger.warning(
                "Reconciliation infrastructure: could not ensure %s/indexes: %s",
                table.name,
                exc,
            )


def ensure_product_default_column():
    """Add the single-default-product flag used to preload entry forms.

    ``products.is_default`` is new: on an existing deployment ``create_all``
    does not alter an already-created table, so the nullable-safe ALTER runs
    here (idempotent). Fresh databases get the column from the model itself.
    """
    inspector = inspect(engine)
    if "products" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("products")}
    if "is_default" in columns:
        return
    with engine.begin() as connection:
        connection.execute(
            text(
                "ALTER TABLE products ADD COLUMN is_default "
                "BOOLEAN NOT NULL DEFAULT FALSE"
            )
        )
    logger.info("Product master: added products.is_default default-product flag")
