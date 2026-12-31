from contextlib import asynccontextmanager
from datetime import datetime, timedelta, date, time as datetime_time
from zoneinfo import ZoneInfo
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
import logging
import os
from pathlib import Path

from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import (
    ENVIRONMENT,
    IS_PRODUCTION,
    MAX_REQUEST_BODY_BYTES,
    TRUSTED_HOSTS,
    allowed_origins,
)
from app.dependencies.auth import get_current_user_from_token
from app.dependencies.permissions import require_user_permission
from app.utils.http_hardening import (
    RequestBodyLimitMiddleware,
    RequestContextMiddleware,
    SECURITY_HEADERS,
)
from app.utils.logging_config import configure_logging


def api_docs_path(path: str) -> str | None:
    """Expose the interactive API docs only in non-production deployments.

    ``ENABLE_API_DOCS=true`` is the single, explicit escape hatch for an
    isolated staging environment. Everything else returns ``None`` so FastAPI
    never registers the route at all (no 404-vs-401 oracle, no schema leak).
    """
    if not IS_PRODUCTION:
        return path
    enabled = str(os.getenv("ENABLE_API_DOCS", "")).strip().lower() in {"1", "true", "yes"}
    return path if enabled else None

configure_logging()
logger = logging.getLogger("app.main")

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import Base, engine, get_db
from app.models import (
    Asset, AuthLoginChallenge, AssetAssignment, PrimeMoverTankerLink,
    AssetCalibrationData, AssetCalibrationTable, AssetType,
    CalibrationTemplate, CalibrationTemplateColumn, Location,
    LocationAccountingDaySetting, LocationOperationAvailability,
    OperationTemplate, OperationTemplateField, OperationTemplateLayout,
    OperationTemplateLayoutSection, OperationTemplateLayoutItem,
    OperationTransaction, OperationTransactionValue,
    OperationTransactionStatusHistory, OperationType, TankOperation,
    VesselOperation, VesselStockLedger, MovementMapping, MovementMappingItem,
    MovementMappingComparison, TankStockLedger, TankerReceiptAcknowledgement,
    MaterialBalanceTemplate, MaterialBalanceTemplateColumn, Permission, Role,
    RolePermission, SystemNotification, SystemNotificationReceipt,
    BackupSettings, BackupJob, BackupRestoreRequest, BackupRestoreValidation,
    User, PasswordResetRequest, UserRole, UserLocation, OperationWorkflowPolicy,
    UserReportLocation, RoleReportLocation,
    OperationWorkflowPolicyRole, OperationWorkflowPolicyUser, OperationTask,
    OperationTaskEvent, ApprovedTransactionCorrectionRequest, Table11Factor,
    BargeSealMaster,     FlowmeterConfig, FlowmeterRecord, FlowmeterConfigHistory,
    CompanyReportProfile, DashboardConfig, DashboardVersion, DashboardDataSource,
    AuditLog, Trip, TripEvent, TripComparison, ShuttleVoyage, FSOVoyage,
    ExportLocation, ExportEntity, ExportLocationEntity, ExportBlock,
    ExportPermit, ExportTransaction, ExportConfig,
    ReportDefinition, ReportAccessGrant, ReportDefinitionVersion,
    AnalyticsDashboardDefinition, AnalyticsDashboardGrant, AnalyticsDashboardVersion,
    AssistantMemory, AssistantConversation, EntryCheckReview, AssetMetricProfile,
)

from app.utils.db_migrations import (
    ensure_ai_intelligence_tables,
    ensure_user_security_columns,
    ensure_security_hardening_columns,
    ensure_auth_sessions_table,
    ensure_prime_mover_tanker_link_asset_id_columns,
    ensure_case_insensitive_unique_indexes,
    ensure_auth_login_challenge_columns,
    ensure_operation_ticket_number_column,
    ensure_operation_template_layout_columns,
    ensure_tank_stock_ledger_accounting_columns,
    ensure_tank_stock_ledger_stock_snapshot_columns,
    ensure_tank_stock_ledger_multi_entry_constraint,
    ensure_vessel_operation_show_in_column,
    ensure_flowmeter_stream_columns,
    ensure_barge_event_type_template_field,
    ensure_operation_workflow_policy_tables,
    ensure_operation_task_tables,
    ensure_user_location_columns,
    ensure_role_location_table,
    ensure_report_location_scope_tables,
    ensure_export_operations_tables,
    ensure_book_stock_tables,
    ensure_reconciliation_infrastructure,
    ensure_product_default_column,
    ensure_user_role_multi_role_constraint,
    ensure_operation_transaction_indexes,
    ensure_asset_calibration_table_indexes,
    ensure_asset_calibration_unique_asset_index,
    ensure_movement_mapping_management_columns,
    ensure_sender_receiver_pairing_backfill,
    ensure_fso_shuttle_payload_operation_date,
    ensure_payload_operation_dates,
    migrate_boolean_columns,
    seed_default_permissions,
    seed_admin_role,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    ensure_user_role_multi_role_constraint()
    ensure_user_security_columns()
    ensure_security_hardening_columns()
    ensure_auth_sessions_table()
    ensure_prime_mover_tanker_link_asset_id_columns()
    ensure_case_insensitive_unique_indexes()
    ensure_auth_login_challenge_columns()
    ensure_operation_ticket_number_column()
    ensure_operation_template_layout_columns()
    ensure_tank_stock_ledger_accounting_columns()
    ensure_tank_stock_ledger_stock_snapshot_columns()
    ensure_tank_stock_ledger_multi_entry_constraint()
    ensure_vessel_operation_show_in_column()
    ensure_flowmeter_stream_columns()
    ensure_barge_event_type_template_field()
    ensure_operation_workflow_policy_tables()
    ensure_operation_task_tables()
    migrate_boolean_columns()
    ensure_user_location_columns()
    ensure_role_location_table()
    ensure_report_location_scope_tables()
    ensure_export_operations_tables()
    ensure_book_stock_tables()
    ensure_reconciliation_infrastructure()
    ensure_product_default_column()
    ensure_ai_intelligence_tables()
    # The new tables are additive. Historical block balances are left intact;
    # only reserved source masters are added for identifiable old production.
    from app.database import SessionLocal
    from app.routers.book_stock_hierarchy import backfill_legacy_subfields
    from app.services.assistant_service import seed_system_memory
    with SessionLocal() as db:
        backfill_legacy_subfields(db)
        seed_system_memory(db)
        db.commit()
    ensure_operation_transaction_indexes()
    ensure_asset_calibration_table_indexes()
    ensure_asset_calibration_unique_asset_index()
    ensure_movement_mapping_management_columns()
    ensure_sender_receiver_pairing_backfill()
    ensure_fso_shuttle_payload_operation_date()
    ensure_payload_operation_dates()
    seed_default_permissions()
    seed_admin_role()

    from app.routers.backup_restore import start_backup_scheduler
    start_backup_scheduler()

    yield


app = FastAPI(
    title="Hydrocarbon Accounting API",
    version="1.0.0",
    lifespan=lifespan,
    # Interactive documentation exposes the whole internal API surface. It is
    # disabled in production and can be re-enabled explicitly for a controlled
    # environment with ENABLE_API_DOCS=true.
    docs_url=api_docs_path("/docs"),
    redoc_url=api_docs_path("/redoc"),
    openapi_url=api_docs_path("/openapi.json"),
)

# Middleware order: the last added runs first. RequestContextMiddleware is
# outermost so every response (including 413/429/500) carries a request id;
# CORS runs before the body limit so browsers receive CORS headers on errors.
app.add_middleware(RequestBodyLimitMiddleware, max_bytes=MAX_REQUEST_BODY_BYTES)
app.add_middleware(RequestContextMiddleware)
if TRUSTED_HOSTS:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=TRUSTED_HOSTS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-Requested-With", "X-Request-ID"],
    expose_headers=["X-Request-ID", "Retry-After"],
    max_age=600,
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    for header, value in SECURITY_HEADERS.items():
        response.headers[header] = value
    # API responses can contain operational data; never let a browser or proxy
    # cache them. Static documentation, when enabled, remains cacheable.
    if not request.url.path.startswith(("/docs", "/redoc", "/openapi.json")):
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("Pragma", "no-cache")
    response.headers.setdefault("X-Request-ID", getattr(request.state, "request_id", "-"))
    return response


# Mirrors the expose_headers configured on CORSMiddleware below so that error
# responses stay consistent with normal responses.
CORS_EXPOSE_HEADERS = ["X-Request-ID", "Retry-After"]


def _apply_cors_headers_to_error(response: JSONResponse, request: Request) -> None:
    """Mirror ``CORSMiddleware`` for error responses it never sees.

    ``CORSMiddleware`` is added as the outermost *application* middleware, but
    ``ServerErrorMiddleware`` (which invokes registered exception handlers such
    as :func:`unhandled_exception_handler`) sits outside it. As a result a
    response produced here for an unhandled server error is returned to the
    browser **without** any ``Access-Control-Allow-Origin`` header, even though
    the equivalent 4xx/validation error from a route would include one.

    A browser therefore treats the response as a CORS violation and the
    fetch() promise rejects with a network ``TypeError`` ("Unable to reach the
    server"), hiding the real 500 from the client. Re-applying the CORS headers
    for an allowed origin here keeps error responses consistent with the rest of
    the API so clients receive the actual error instead of a misleading
    connection failure.
    """
    origin = request.headers.get("origin")
    if not origin or origin not in allowed_origins:
        return
    response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Access-Control-Allow-Credentials"] = "true"
    response.headers["Vary"] = "Origin"
    if CORS_EXPOSE_HEADERS:
        response.headers["Access-Control-Expose-Headers"] = ", ".join(CORS_EXPOSE_HEADERS)


@app.exception_handler(IntegrityError)
async def integrity_error_handler(request: Request, exc: IntegrityError):
    """Translate database uniqueness/FK races to a stable conflict response."""
    logger.info("Integrity conflict on %s %s", request.method, request.url.path)
    response = JSONResponse(
        status_code=409,
        content={"detail": "This change conflicts with existing data. Refresh and try again."},
    )
    _apply_cors_headers_to_error(response, request)
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Log the full error server-side and return an opaque client response."""
    request_id = getattr(request.state, "request_id", "-")
    logger.exception(
        "Unhandled error on %s %s",
        request.method,
        request.url.path,
        extra={"request_id": request_id},
    )
    response = JSONResponse(
        status_code=500,
        content={
            "detail": "An internal error occurred. Quote the request id when contacting support.",
            "request_id": request_id,
        },
    )
    _apply_cors_headers_to_error(response, request)
    return response

from app.routers import (
    admin_db_browser, analytics, asset_assignments, asset_calibration_tables, asset_types, assets,
    assistant,
    audit_logs, auth, backup_restore, barge_seal_master, barge_trip_tracking,
    calibration_templates, company_report_profiles, correction_requests, historical_revisions, dashboard,
    entry_checks,
    export_operations,
    book_stock,
    book_stock_entries,
    flowmeter_configs_records, location_operation_availability, locations,
    material_balance_templates, movement_mappings, operation_entries,
    operation_tasks, operation_templates, operation_transactions, operation_types,
    permissions, prime_mover_tanker_links, products, reconciliations, report_builder, reports, role_locations, role_permissions, roles,
    shuttle_fso_voyages, stock_anomalies, system_notifications, table11_factors, tank_operations,
    table_views, tank_operation_summary, tank_stock_ledger, tanker_tracking, tracking_module_configs, user_locations, user_roles, users, vessel_operations,
    vessel_stock_ledger, workflow_policies,
    out_turn_summary,
)

app.include_router(admin_db_browser.router)
app.include_router(assistant.router)
app.include_router(entry_checks.router)
app.include_router(stock_anomalies.router)
app.include_router(asset_assignments.router)
app.include_router(export_operations.router)
app.include_router(book_stock.router)
app.include_router(book_stock_entries.router)
app.include_router(asset_calibration_tables.router)
app.include_router(asset_types.router)
app.include_router(assets.router)
app.include_router(audit_logs.router)
app.include_router(auth.router)
app.include_router(backup_restore.router)
app.include_router(barge_seal_master.router)
app.include_router(barge_trip_tracking.router)
app.include_router(calibration_templates.router)
app.include_router(company_report_profiles.router)
app.include_router(correction_requests.router)
app.include_router(historical_revisions.router)
app.include_router(dashboard.router)
app.include_router(flowmeter_configs_records.router)
app.include_router(location_operation_availability.router)
app.include_router(locations.router)
app.include_router(material_balance_templates.router)
app.include_router(movement_mappings.router)
app.include_router(operation_entries.router)
app.include_router(operation_tasks.router)
app.include_router(operation_templates.router)
app.include_router(operation_templates.layout_detail_router)
app.include_router(operation_transactions.router)
app.include_router(operation_types.router)
app.include_router(out_turn_summary.router)
app.include_router(permissions.router)
app.include_router(prime_mover_tanker_links.router)
app.include_router(products.router)
app.include_router(reconciliations.router)
app.include_router(report_builder.router)
app.include_router(analytics.router)
app.include_router(reports.router)
app.include_router(role_locations.router)
app.include_router(role_permissions.router)
app.include_router(roles.router)
app.include_router(shuttle_fso_voyages.router)
app.include_router(system_notifications.router)
app.include_router(table11_factors.router)
app.include_router(tank_operations.router)
app.include_router(tank_operation_summary.router)
app.include_router(table_views.router)
app.include_router(tank_stock_ledger.router)
app.include_router(tanker_tracking.router)
app.include_router(tracking_module_configs.router)
app.include_router(user_locations.router)
app.include_router(user_roles.router)
app.include_router(users.router)
app.include_router(vessel_operations.router)
app.include_router(vessel_stock_ledger.router)
app.include_router(workflow_policies.router)


@app.get("/")
def root():
    return {"message": "Hydrocarbon Accounting API is running"}


# Reported by /health so a frontend can tell whether the backend serving it is
# the code in this checkout. The Docker backend image is built once and reused
# by `restart: unless-stopped`, so a stale image answers new routes with 404
# while the (bind-mounted) frontend keeps sending them. The frontend compares
# these flags after an unexpected 404 and shows one actionable banner instead
# of a wall of console errors.
_REQUIRED_ROUTE_GROUPS = {
    # feature -> OpenAPI path template that must exist
    "analytics": "/analytics/lookups",
    "analytics_records": "/analytics/my-dashboards/{dashboard_id}/visual/{visual_id}/records",
    "analytics_preview_records": "/analytics/run-preview/visual/{visual_id}/records",
    "analytics_json_paths": "/analytics/json-paths",
    "analytics_operation_fields": "/analytics/operation-fields",
}


def _registered_paths() -> set[str]:
    return {getattr(route, "path", "") for route in app.routes}


_REGISTERED_PATHS = _registered_paths()

BUILD_INFO = {
    "version": app.version,
    "git_sha": (os.getenv("GIT_SHA") or os.getenv("SOURCE_VERSION") or "").strip() or None,
    "built_at": (os.getenv("BUILD_TIME") or "").strip() or None,
    "routes": {name: template in _REGISTERED_PATHS for name, template in _REQUIRED_ROUTE_GROUPS.items()},
}


@app.get("/health")
def health_check():
    return {"status": "ok", **BUILD_INFO}


@app.get("/db-test")
def database_test(
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Edit System Settings", db)
    db.execute(text("SELECT 1"))
    return {"database": "connected"}
