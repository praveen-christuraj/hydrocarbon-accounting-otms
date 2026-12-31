import re
from datetime import date, datetime, time
from typing import Any, Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field, ValidationInfo, field_validator

from app.utils.helpers import normalize_yes_no


# ---------------------------------------------------------------------------
# Auth schemas
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)

    model_config = ConfigDict(extra="forbid")


class TwoFAVerifyRequest(BaseModel):
    challenge_id: str = Field(min_length=20, max_length=200)
    code: str = Field(min_length=1, max_length=32)

    model_config = ConfigDict(extra="forbid")


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=128)
    confirm_password: str = Field(min_length=12, max_length=128)

    model_config = ConfigDict(extra="forbid")


class ForgotPasswordRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    reason: str | None = Field(default=None, max_length=500)
    reset_2fa: bool = False

    model_config = ConfigDict(extra="forbid")


class AdminResetPasswordRequest(BaseModel):
    new_password: str = Field(min_length=12, max_length=128)
    # Retained for client compatibility; the server always forces a change.
    force_password_change: bool = True
    reset_2fa: bool = False
    remarks: str | None = Field(default=None, max_length=500)

    model_config = ConfigDict(extra="forbid")


class TwoFASetupVerifyRequest(BaseModel):
    code: str = Field(min_length=1, max_length=32)

    model_config = ConfigDict(extra="forbid")


class TwoFADisableRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    code: str = Field(min_length=1, max_length=32)

    model_config = ConfigDict(extra="forbid")


class DevResetPasswordRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    new_password: str = Field(min_length=12, max_length=128)


class DeclinePasswordResetRequest(BaseModel):
    notes: Optional[str] = Field(default=None, max_length=500)


class RefreshTokenRequest(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=4096)

    model_config = ConfigDict(extra="forbid")


class LogoutRequest(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=4096)

    model_config = ConfigDict(extra="forbid")


class PasswordPolicyUpdate(BaseModel):
    """Administrator-controlled per-account password expiry policy."""

    password_expiry_days: int = Field(ge=1, le=730)
    password_never_expires: bool | str = False

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# User schemas
# ---------------------------------------------------------------------------

USER_STATUS_VALUES = ("Active", "Inactive", "Blocked")
USERNAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,79}$"


class UserBase(BaseModel):
    full_name: str = Field(min_length=1, max_length=150)
    username: str = Field(min_length=3, max_length=80)
    email: EmailStr = Field(max_length=150)
    phone: Optional[str] = Field(default=None, max_length=50)
    department: Optional[str] = Field(default=None, max_length=100)
    designation: Optional[str] = Field(default=None, max_length=100)
    status: str = Field(default="Active", max_length=20)

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if cleaned not in USER_STATUS_VALUES:
            raise ValueError(f"Status must be one of {', '.join(USER_STATUS_VALUES)}")
        return cleaned


class UserCreate(UserBase):
    password: str = Field(min_length=12, max_length=128)

    @field_validator("username")
    @classmethod
    def _validate_new_username(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if not re.match(USERNAME_PATTERN, cleaned):
            raise ValueError(
                "Username must be 3-80 characters using letters, numbers, dot, underscore or hyphen"
            )
        return cleaned


class UserUpdate(UserBase):
    password: Optional[str] = Field(default=None, max_length=128)
    # Required only when an administrator rotates their own password through
    # User Master; the standard flow is POST /auth/change-password.
    current_password: Optional[str] = Field(default=None, max_length=256)


class UserResponse(UserBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)



class RoleBase(BaseModel):
    role_name: str
    description: Optional[str] = None
    status: str = "Active"


class RoleCreate(RoleBase):
    pass


class RoleResponse(RoleBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PermissionBase(BaseModel):
    permission_name: str
    module_name: str
    description: Optional[str] = None
    status: str = "Active"


class PermissionCreate(PermissionBase):
    pass


class PermissionResponse(PermissionBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class RolePermissionSaveRequest(BaseModel):
    permission_ids: list[int]


class RolePermissionItem(BaseModel):
    id: int
    permission_id: int
    permission_name: str
    module_name: str
    description: Optional[str] = None
    status: str


class RolePermissionResponse(BaseModel):
    role_id: int
    role_name: str
    permissions: list[RolePermissionItem]


class UserRoleSaveRequest(BaseModel):
    user_id: int
    role_id: int


class UserRolesReplaceRequest(BaseModel):
    role_ids: list[int] = Field(default_factory=list)


class UserRoleResponse(BaseModel):
    id: int
    user_id: int
    full_name: str
    username: str
    role_id: int
    role_name: str


class UserLocationSaveRequest(BaseModel):
    location_codes: list[str]
    report_location_codes: Optional[list[str]] = None


class UserLocationItem(BaseModel):
    id: int
    user_id: int
    full_name: str
    username: str
    location_code: str
    location_name: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UserLocationResponse(BaseModel):
    user_id: int
    full_name: str
    username: str
    all_locations_access: str
    location_codes: list[str] = Field(default_factory=list)
    report_location_codes: list[str] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class UserAllLocationsUpdateRequest(BaseModel):
    all_locations_access: str


class RoleLocationSaveRequest(BaseModel):
    location_codes: list[str]
    report_location_codes: Optional[list[str]] = None


class RoleLocationResponse(BaseModel):
    """Per-role location scope (PERMISSION_CRITERIA_MODEL.md section 7.2)."""

    role_id: int
    role_name: str
    status: str = "Active"
    location_codes: list[str] = Field(default_factory=list)
    report_location_codes: list[str] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class OperationWorkflowPolicyBase(BaseModel):
    policy_name: str
    action_code: str
    operation_type_code: Optional[str] = None
    operation_template_id: Optional[int] = None
    asset_type_code: Optional[str] = None
    location_code: Optional[str] = None
    priority: int = 100
    status: str = "Active"


class OperationWorkflowPolicyRoleAssignRequest(BaseModel):
    role_ids: list[int] = []


class OperationWorkflowPolicyUserAssignItem(BaseModel):
    user_id: int
    mode: str = "ALLOW"


class OperationWorkflowPolicyUserAssignRequest(BaseModel):
    users: list[OperationWorkflowPolicyUserAssignItem] = []


class OperationWorkflowPolicyCreate(OperationWorkflowPolicyBase):
    role_ids: list[int] = []
    users: list[OperationWorkflowPolicyUserAssignItem] = []


class OperationWorkflowPolicyUpdate(BaseModel):
    policy_name: Optional[str] = None
    action_code: Optional[str] = None
    operation_type_code: Optional[str] = None
    operation_template_id: Optional[int] = None
    asset_type_code: Optional[str] = None
    location_code: Optional[str] = None
    priority: Optional[int] = None
    status: Optional[str] = None


class OperationWorkflowPolicyRoleItem(BaseModel):
    role_id: int
    role_name: str


class OperationWorkflowPolicyUserItem(BaseModel):
    user_id: int
    username: str
    full_name: str
    mode: str


class OperationWorkflowPolicyResponse(OperationWorkflowPolicyBase):
    id: int
    roles: list[OperationWorkflowPolicyRoleItem] = []
    users: list[OperationWorkflowPolicyUserItem] = []
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class OperationWorkflowPolicyCheckRequest(BaseModel):
    action_code: str
    operation_type_code: Optional[str] = None
    operation_template_id: Optional[int] = None
    asset_type_code: Optional[str] = None
    location_code: Optional[str] = None


class OperationWorkflowPolicyCheckResponse(BaseModel):
    allowed: bool
    reason: str
    matched_policy_id: Optional[int] = None
    matched_policy_name: Optional[str] = None


class OperationTaskActionRequest(BaseModel):
    remarks: Optional[str] = None


class OperationTaskResponse(BaseModel):
    id: int
    task_number: str
    task_type: str
    transaction_id: Optional[int] = None
    ticket_number: Optional[str] = None
    operation_number: Optional[str] = None
    operation_type_code: Optional[str] = None
    operation_template_id: Optional[int] = None
    asset_type_code: Optional[str] = None
    primary_asset_code: Optional[str] = None
    location_code: Optional[str] = None
    raised_by_user_id: Optional[int] = None
    assigned_policy_id: Optional[int] = None
    assigned_role_ids_json: Optional[Any] = None
    assigned_user_ids_json: Optional[Any] = None
    status: str
    priority: str
    due_at: Optional[datetime] = None
    taken_by_user_id: Optional[int] = None
    taken_at: Optional[datetime] = None
    acted_by_user_id: Optional[int] = None
    acted_at: Optional[datetime] = None
    action_taken: Optional[str] = None
    remarks: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    transaction: Optional[Any] = None

    model_config = ConfigDict(from_attributes=True)


class OperationTaskPageResponse(BaseModel):
    rows: list[OperationTaskResponse]
    total_rows: int
    page: int
    page_size: int
    has_more: bool
    status_counts: dict[str, int] = Field(default_factory=dict)


class OperationTaskEventResponse(BaseModel):
    id: int
    task_id: int
    event_type: str
    old_status: Optional[str] = None
    new_status: Optional[str] = None
    actor_user_id: Optional[int] = None
    actor_display: Optional[str] = None
    notes: Optional[str] = None
    details: Optional[Any] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class HistoricalCorrectionDecision(BaseModel):
    approve: bool = Field(strict=True)
    remarks: str


class ApprovedTransactionCorrectionRequestCreate(BaseModel):
    historical: bool = False
    request_type: str
    suggested_action: str
    reason: str


class ApprovedTransactionCorrectionAdminAction(BaseModel):
    remarks: Optional[str] = None


class ApprovedTransactionCorrectionRequestResponse(BaseModel):
    id: int
    request_number: str
    transaction_id: int
    task_id: Optional[int] = None
    ticket_number: Optional[str] = None
    operation_number: Optional[str] = None
    request_type: str
    suggested_action: str
    reason: str
    status: str
    requested_by_user_id: Optional[int] = None
    requested_by_display: Optional[str] = None
    requested_at: datetime
    admin_action: Optional[str] = None
    admin_remarks: Optional[str] = None
    admin_user_id: Optional[int] = None
    admin_action_at: Optional[datetime] = None
    previous_status_before_revoke: Optional[str] = None
    new_status_after_revoke: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class LocationBase(BaseModel):
    location_name: str
    location_code: str
    location_type: str
    parent_location_code: Optional[str] = None
    description: Optional[str] = None
    status: str = "Active"


class LocationCreate(LocationBase):
    pass


class LocationResponse(LocationBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# -------------------------
# Location Accounting Day Setting Schemas
# -------------------------

class LocationAccountingDaySettingBase(BaseModel):
    location_code: str
    day_start_time: time
    day_end_time: time
    effective_from: date
    effective_to: Optional[date] = None
    timezone_name: str = "Africa/Lagos"
    description: Optional[str] = None
    status: str = "Active"


class LocationAccountingDaySettingCreate(LocationAccountingDaySettingBase):
    pass


class LocationAccountingDaySettingResponse(LocationAccountingDaySettingBase):
    id: int
    location_name: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AssetTypeBase(BaseModel):
    asset_type_name: str
    asset_type_code: str
    description: Optional[str] = None
    status: str = "Active"


class AssetTypeCreate(AssetTypeBase):
    pass


class AssetTypeResponse(AssetTypeBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AssetBase(BaseModel):
    asset_name: str
    asset_code: str
    asset_scope: str
    asset_type_code: str
    location_code: Optional[str] = None
    serial_number: Optional[str] = None
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    commission_date: Optional[date] = None
    description: Optional[str] = None
    status: str = "Active"


class AssetCreate(AssetBase):
    pass


class AssetResponse(AssetBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

class CalibrationTemplateColumnBase(BaseModel):
    column_name: str
    data_type: str
    unit: Optional[str] = None
    is_required: str = "Yes"
    interpolation_role: str = "None"
    sort_order: int = 1


class CalibrationTemplateColumnCreate(CalibrationTemplateColumnBase):
    pass


class CalibrationTemplateColumnResponse(CalibrationTemplateColumnBase):
    id: int

    model_config = ConfigDict(from_attributes=True)


class CalibrationTemplateBase(BaseModel):
    template_name: str
    asset_type_code: str
    calibration_type: str
    description: Optional[str] = None
    status: str = "Active"


class CalibrationTemplateCreate(CalibrationTemplateBase):
    columns: list[CalibrationTemplateColumnCreate]


class CalibrationTemplateResponse(CalibrationTemplateBase):
    id: int
    created_at: datetime
    updated_at: datetime
    columns: list[CalibrationTemplateColumnResponse]

    model_config = ConfigDict(from_attributes=True)


class AssetCalibrationDataRowBase(BaseModel):
    row_number: int
    row_data: dict


class AssetCalibrationDataRowCreate(AssetCalibrationDataRowBase):
    pass


class AssetCalibrationDataRowResponse(AssetCalibrationDataRowBase):
    id: int

    model_config = ConfigDict(from_attributes=True)


class AssetCalibrationTableBase(BaseModel):
    calibration_name: str
    asset_code: str
    template_id: int
    effective_date: Optional[date] = None
    remarks: Optional[str] = None
    status: str = "Active"


class AssetCalibrationTableCreate(AssetCalibrationTableBase):
    rows: list[AssetCalibrationDataRowCreate]


class AssetCalibrationTableResponse(AssetCalibrationTableBase):
    id: int
    asset_name: str
    template_name: str
    created_at: datetime
    updated_at: datetime
    rows: list[AssetCalibrationDataRowResponse]

    model_config = ConfigDict(from_attributes=True)


class AssetCalibrationTableSummaryResponse(AssetCalibrationTableBase):
    """List row for the calibration table master.

    Deliberately excludes the calibration data rows: a single tank chart can
    hold thousands of dip entries and shipping every row of every table made
    the list endpoint slow enough to hit the client request timeout. Callers
    that need the data (the edit form, the operation entry layouts) request it
    per table instead.
    """

    id: int
    asset_name: str
    template_name: str
    row_count: int = 0
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AssetCalibrationDataRowsResponse(BaseModel):
    """Calibration data rows for a single table (used for interpolation)."""

    table_id: int
    rows: list[AssetCalibrationDataRowResponse]


class AssetAssignmentBase(BaseModel):
    asset_code: str
    asset_scope: str
    assignment_location_code: str
    assigned_to_type: str
    assigned_to: str
    assignment_date: date
    return_date: Optional[date] = None
    remarks: Optional[str] = None
    status: str = "Active"


class AssetAssignmentCreate(AssetAssignmentBase):
    pass


class AssetAssignmentResponse(AssetAssignmentBase):
    id: int
    asset_name: str
    assignment_location_name: str
    assigned_to_display: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

# -------------------------
# Prime Mover - Tanker Link Schemas
# -------------------------

class PrimeMoverTankerLinkBase(BaseModel):
    prime_mover_asset_code: str
    tanker_asset_code: str
    linked_from: date
    linked_to: Optional[date] = None
    remarks: Optional[str] = None
    status: str = "Active"


class PrimeMoverTankerLinkCreate(PrimeMoverTankerLinkBase):
    pass


class PrimeMoverTankerLinkResponse(PrimeMoverTankerLinkBase):
    id: int

    prime_mover_asset_name: Optional[str] = None
    prime_mover_asset_type_code: Optional[str] = None

    tanker_asset_name: Optional[str] = None
    tanker_asset_type_code: Optional[str] = None
    tanker_chassis_number: Optional[str] = None

    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CurrentPrimeMoverTankerLinkResponse(BaseModel):
    has_active_link: bool
    link: Optional[PrimeMoverTankerLinkResponse] = None

class OperationTypeBase(BaseModel):
    operation_type_name: str
    operation_type_code: str
    applicable_asset_type_code: str
    operation_category: str
    requires_sender_location: str = "No"
    requires_receiver_location: str = "No"
    requires_comparison: str = "No"
    requires_approval: str = "No"
    description: Optional[str] = None
    status: str = "Active"


class OperationTypeCreate(OperationTypeBase):
    pass


class OperationTypeResponse(OperationTypeBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# -------------------------
# Tank Operation Master Schemas
# -------------------------

class TankOperationBase(BaseModel):
    location_code: str
    operation_code: str
    operation_label: str
    operation_category: str
    operation_sign: str
    sort_order: int = 1
    description: Optional[str] = None
    status: str = "Active"


class TankOperationCreate(TankOperationBase):
    pass


class TankOperationResponse(TankOperationBase):
    id: int
    location_name: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

# -------------------------
# Vessel Operation Schemas
# -------------------------

class VesselOperationBase(BaseModel):
    location_code: str
    applicable_asset_type_code: str

    operation_code: str
    operation_label: str

    operation_category: str
    operation_sign: str
    show_in: str = "Both"  # Entry / Tracking / Both

    sort_order: int = 1
    description: Optional[str] = None
    status: str = "Active"


class VesselOperationCreate(VesselOperationBase):
    pass


class VesselOperationResponse(VesselOperationBase):
    id: int
    location_name: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# -------------------------
# Vessel Stock Ledger Schemas
# -------------------------

class VesselStockLedgerResponse(BaseModel):
    id: int
    transaction_id: int

    ticket_number: Optional[str] = None
    operation_number: Optional[str] = None
    status: str

    location_code: str
    location_name: Optional[str] = None

    vessel_asset_code: str
    vessel_asset_name: Optional[str] = None
    vessel_asset_type_code: Optional[str] = None

    operation_date: date
    product_name: Optional[str] = None

    movement_reference: Optional[str] = None

    vessel_operation_code: Optional[str] = None
    vessel_operation_label: Optional[str] = None
    vessel_operation_category: Optional[str] = None
    vessel_operation_sign: Optional[str] = None

    qty_bbl: Optional[float] = 0
    water_bbl: Optional[float] = 0
    nsv_bbl: Optional[float] = 0

    opening_stock: Optional[float] = 0
    opening_water: Optional[float] = 0
    closing_stock: Optional[float] = 0
    closing_water: Optional[float] = 0
    net_stock: Optional[float] = 0
    net_water: Optional[float] = 0
    net_nsv: Optional[float] = 0

    created_by: Optional[str] = None
    remarks: Optional[str] = None

    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# -------------------------
# Movement Mapping Schemas
# -------------------------

class MovementMappingCreate(BaseModel):
    mapping_type: str
    location_code: str
    reference_number: str
    product_name: Optional[str] = None
    remarks: Optional[str] = None


class MovementMappingUpdate(BaseModel):
    mapping_type: Optional[str] = None
    location_code: Optional[str] = None
    reference_number: Optional[str] = None
    product_name: Optional[str] = None
    remarks: Optional[str] = None


class MovementMappingItemAddRequest(BaseModel):
    role: str  # SOURCE / TARGET
    transaction_ids: list[int]


class MovementMappingItemResponse(BaseModel):
    id: int
    mapping_id: int
    transaction_id: int
    role: str

    asset_code: Optional[str] = None
    asset_type_code: Optional[str] = None

    ticket_number: Optional[str] = None
    operation_date: Optional[date] = None

    qty_bbl: Optional[float] = 0
    gsv_bbl: Optional[float] = None
    water_bbl: Optional[float] = 0
    nsv_bbl: Optional[float] = 0

    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MovementMappingComparisonResponse(BaseModel):
    id: int
    mapping_id: int

    source_qty_bbl: Optional[float] = 0
    source_gsv_bbl: Optional[float] = None
    source_water_bbl: Optional[float] = 0
    source_nsv_bbl: Optional[float] = 0

    target_qty_bbl: Optional[float] = 0
    target_gsv_bbl: Optional[float] = None
    target_water_bbl: Optional[float] = 0
    target_nsv_bbl: Optional[float] = 0

    diff_qty_bbl: Optional[float] = None
    diff_qty_percent: Optional[float] = None
    diff_gsv_bbl: Optional[float] = None
    diff_gsv_percent: Optional[float] = None
    diff_water_bbl: Optional[float] = None
    diff_water_percent: Optional[float] = None
    diff_nsv_bbl: Optional[float] = 0
    diff_nsv_percent: Optional[float] = 0

    summary_json: Optional[dict] = None

    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MovementMappingResponse(BaseModel):
    id: int
    mapping_type: str
    location_code: str
    reference_number: str
    product_name: Optional[str] = None
    status: str
    remarks: Optional[str] = None

    created_by: Optional[str] = None
    closed_by: Optional[str] = None
    closed_at: Optional[datetime] = None
    archived_at: Optional[datetime] = None
    archived_by: Optional[str] = None

    created_at: datetime
    updated_at: datetime

    items: list[MovementMappingItemResponse] = []
    comparison: Optional[MovementMappingComparisonResponse] = None

    model_config = ConfigDict(from_attributes=True)

class ShuttleVoyageCloseRequest(BaseModel):
    location_code: str
    shuttle_number: str
    shuttle_asset_code: str
    closure_remarks: Optional[str] = None


class ShuttleVoyageReopenRequest(BaseModel):
    location_code: str
    shuttle_number: str
    shuttle_asset_code: str
    remarks: Optional[str] = None


class ShuttleVoyageResponse(BaseModel):
    id: int
    location_code: str
    shuttle_number: str
    shuttle_asset_code: str
    status: str

    created_by: Optional[str] = None
    remarks: Optional[str] = None

    closed_by: Optional[str] = None
    closed_at: Optional[datetime] = None
    closure_remarks: Optional[str] = None

    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ShuttleTrackingTicketResponse(BaseModel):
    transaction_id: int
    ticket_number: Optional[str] = None
    operation_number: Optional[str] = None

    location_code: str
    location_name: str

    shuttle_number: str
    shuttle_asset_code: str
    shuttle_asset_name: str

    product_name: Optional[str] = None
    operation_date: Optional[date] = None
    event_time: Optional[str] = None

    opening_stock_bbl: float = 0
    opening_water_bbl: float = 0
    closing_stock_bbl: float = 0
    closing_water_bbl: float = 0

    net_stock_bbl: float = 0
    net_water_bbl: float = 0

    barge_reference: Optional[str] = None
    remarks: Optional[str] = None

    vessel_operation_code: Optional[str] = None
    vessel_operation_label: Optional[str] = None
    vessel_operation_category: Optional[str] = None
    vessel_operation_sign: Optional[str] = None

    tov_bbl: float = 0
    free_water_bbl: float = 0
    nsv_bbl: float = 0

    status: str = ""
    created_by: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ShuttleTrackingGroupResponse(BaseModel):
    group_key: str

    location_code: str
    location_name: str

    shuttle_number: str
    shuttle_asset_code: str
    shuttle_asset_name: str

    voyage_status: str = "OPEN"
    closed_by: Optional[str] = None
    closed_at: Optional[datetime] = None
    closure_remarks: Optional[str] = None

    total_tov_bbl: float = 0
    total_free_water_bbl: float = 0
    total_nsv_bbl: float = 0

    net_receipt_bbl: float = 0
    net_discharge_bbl: float = 0

    transfer_in_bbl: float = 0
    transfer_out_bbl: float = 0

    pending_tickets: list[dict] = []
    tickets: list[ShuttleTrackingTicketResponse] = []


class ShuttleTrackingResponse(BaseModel):
    rows: list[ShuttleTrackingGroupResponse] = []
    total_groups: int = 0

    # ✅ NEW: pagination metadata
    page: int = 1
    page_size: int = 20
    has_more: bool = False

class FSOVoyageCloseRequest(BaseModel):
    location_code: str
    shuttle_number: str
    fso_asset_code: str
    closure_remarks: Optional[str] = None


class FSOVoyageReopenRequest(BaseModel):
    location_code: str
    shuttle_number: str
    fso_asset_code: str
    remarks: Optional[str] = None


class FSOVoyageResponse(BaseModel):
    id: int
    location_code: str
    shuttle_number: str
    fso_asset_code: str
    status: str

    created_by: Optional[str] = None
    remarks: Optional[str] = None

    closed_by: Optional[str] = None
    closed_at: Optional[datetime] = None
    closure_remarks: Optional[str] = None

    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class FSOTrackingTicketResponse(BaseModel):
    transaction_id: int
    ticket_number: Optional[str] = None
    operation_number: Optional[str] = None

    location_code: str
    location_name: str

    shuttle_number: str
    fso_asset_code: str
    fso_asset_name: str

    product_name: Optional[str] = None
    operation_date: Optional[date] = None
    event_time: Optional[str] = None

    operation_label: Optional[str] = None  # Receipt / Export / Stock Opening (soft-coded)
    vessel_name: Optional[str] = None
    vessel_quantity_bbl: float = 0

    opening_stock_bbl: float = 0
    opening_water_bbl: float = 0
    closing_stock_bbl: float = 0
    closing_water_bbl: float = 0

    net_stock_bbl: float = 0
    net_water_bbl: float = 0
    variance_bbl: float = 0

    remarks: Optional[str] = None

    status: str = ""
    created_by: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class FSOTrackingGroupResponse(BaseModel):
    group_key: str

    location_code: str
    location_name: str

    shuttle_number: str
    fso_asset_code: str
    fso_asset_name: str

    voyage_status: str = "OPEN"
    closed_by: Optional[str] = None
    closed_at: Optional[datetime] = None
    closure_remarks: Optional[str] = None

    # OTR-style summary (like old fso_operations.py)
    total_receipts_bbl: float = 0
    total_exports_bbl: float = 0
    total_water_in_bbl: float = 0
    total_water_out_bbl: float = 0
    net_water_bbl: float = 0
    loss_gain_bbl: float = 0
    total_variance_bbl: float = 0

    # ✅ Compare fields

    shuttle_discharge_bbl: float = 0
    fso_receipt_bbl: float = 0
    variance_bbl: float = 0

    tickets: list[FSOTrackingTicketResponse] = []


class FSOTrackingResponse(BaseModel):
    rows: list[FSOTrackingGroupResponse] = []
    total_groups: int = 0

    page: int = 1
    page_size: int = 20
    has_more: bool = False

# -------------------------
# Tank Stock Ledger Schemas
# -------------------------

class TankStockLedgerResponse(BaseModel):
    id: int

    transaction_id: int
    ticket_number: str
    operation_number: str

    location_code: str
    location_name: Optional[str] = None

    tank_asset_code: str
    tank_asset_name: Optional[str] = None

    operation_date: date
    gauging_date: Optional[date] = None
    gauging_time: Optional[str] = None
    gauging_datetime: Optional[datetime] = None
    product_name: Optional[str] = None

    accounting_date: Optional[date] = None
    accounting_day_start: Optional[datetime] = None
    accounting_day_end: Optional[datetime] = None
    accounting_day_setting_id: Optional[int] = None

    tank_operation_code: str
    tank_operation_label: str
    tank_operation_category: str
    tank_operation_sign: str

    movement_gsv_bbl: Optional[float] = 0
    movement_nsv_bbl: Optional[float] = 0
    movement_lt: Optional[float] = 0
    movement_mt: Optional[float] = 0

    stock_gsv_bbl: Optional[float] = 0
    stock_nsv_bbl: Optional[float] = 0
    stock_lt: Optional[float] = 0
    stock_mt: Optional[float] = 0

    previous_stock_gsv_bbl: Optional[float] = 0
    previous_stock_nsv_bbl: Optional[float] = 0
    previous_stock_lt: Optional[float] = 0
    previous_stock_mt: Optional[float] = 0

    running_balance_gsv_bbl: Optional[float] = 0
    running_balance_nsv_bbl: Optional[float] = 0
    running_balance_lt: Optional[float] = 0
    running_balance_mt: Optional[float] = 0

    status: str
    created_by: Optional[str] = None
    remarks: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TankStockLedgerSummaryResponse(BaseModel):
    location_code: str
    location_name: Optional[str] = None
    tank_asset_code: str
    tank_asset_name: Optional[str] = None
    product_name: Optional[str] = None

    opening_nsv_bbl: float = 0
    total_in_nsv_bbl: float = 0
    total_out_nsv_bbl: float = 0
    closing_nsv_bbl: float = 0

    opening_lt: float = 0
    total_in_lt: float = 0
    total_out_lt: float = 0
    closing_lt: float = 0

    opening_mt: float = 0
    total_in_mt: float = 0
    total_out_mt: float = 0
    closing_mt: float = 0


class TankStockLedgerDailySummaryResponse(BaseModel):
    accounting_date: date

    location_code: str
    location_name: Optional[str] = None

    tank_asset_code: str
    tank_asset_name: Optional[str] = None

    product_name: Optional[str] = None

    opening_gsv_bbl: float = 0
    opening_nsv_bbl: float = 0
    opening_lt: float = 0
    opening_mt: float = 0

    total_in_gsv_bbl: float = 0
    total_in_nsv_bbl: float = 0
    total_in_lt: float = 0
    total_in_mt: float = 0

    total_out_gsv_bbl: float = 0
    total_out_nsv_bbl: float = 0
    total_out_lt: float = 0
    total_out_mt: float = 0

    book_closing_gsv_bbl: float = 0
    book_closing_nsv_bbl: float = 0
    book_closing_lt: float = 0
    book_closing_mt: float = 0

    actual_closing_gsv_bbl: float = 0
    actual_closing_nsv_bbl: float = 0
    actual_closing_lt: float = 0
    actual_closing_mt: float = 0

    loss_gain_gsv_bbl: float = 0
    loss_gain_nsv_bbl: float = 0
    loss_gain_lt: float = 0
    loss_gain_mt: float = 0

    rows_count: int = 0
    last_ticket_number: Optional[str] = None

# -------------------------
# Out-Turn Report Schemas
# -------------------------

class OutTurnReportResponse(BaseModel):
    ledger_id: int
    transaction_id: int

    ticket_number: str
    operation_number: str

    accounting_date: Optional[date] = None
    gauging_date: Optional[date] = None
    gauging_time: Optional[str] = None
    operation_datetime: Optional[datetime] = None

    location_code: str
    location_name: Optional[str] = None

    tank_asset_code: str
    tank_asset_name: Optional[str] = None

    product_name: Optional[str] = None

    tank_operation_code: str
    tank_operation_label: str
    tank_operation_category: str
    tank_operation_sign: str

    previous_stock_gsv_bbl: float = 0
    previous_stock_nsv_bbl: float = 0
    previous_stock_lt: float = 0
    previous_stock_mt: float = 0

    stock_after_gsv_bbl: float = 0
    stock_after_nsv_bbl: float = 0
    stock_after_lt: float = 0
    stock_after_mt: float = 0

    receipt_gsv_bbl: float = 0
    receipt_nsv_bbl: float = 0
    receipt_lt: float = 0
    receipt_mt: float = 0

    production_gsv_bbl: float = 0
    production_nsv_bbl: float = 0
    production_lt: float = 0
    production_mt: float = 0

    draining_gsv_bbl: float = 0
    draining_nsv_bbl: float = 0
    draining_lt: float = 0
    draining_mt: float = 0

    dispatch_gsv_bbl: float = 0
    dispatch_nsv_bbl: float = 0
    dispatch_lt: float = 0
    dispatch_mt: float = 0

    other_in_gsv_bbl: float = 0
    other_in_nsv_bbl: float = 0
    other_in_lt: float = 0
    other_in_mt: float = 0

    other_out_gsv_bbl: float = 0
    other_out_nsv_bbl: float = 0
    other_out_lt: float = 0
    other_out_mt: float = 0

    signed_net_movement_gsv_bbl: float = 0
    signed_net_movement_nsv_bbl: float = 0
    signed_net_movement_lt: float = 0
    signed_net_movement_mt: float = 0

    status: str
    remarks: Optional[str] = None

# -------------------------
# FSO Report Schemas (FINAL)
# -------------------------

class FSOOTRRowResponse(BaseModel):
    transaction_id: int
    ticket_number: str
    operation_number: Optional[str] = None

    accounting_date: date
    operation_date: date
    event_time: Optional[str] = None

    location_code: str
    location_name: Optional[str] = None

    fso_asset_code: str
    fso_asset_name: Optional[str] = None

    operation_label: str
    operation_sign: str  # IN / OUT / SET / NEUTRAL

    shuttle_number: Optional[str] = None

    vessel_name: Optional[str] = None
    vessel_quantity_bbl: float = 0

    opening_stock_bbl: float = 0
    opening_water_bbl: float = 0
    closing_stock_bbl: float = 0
    closing_water_bbl: float = 0

    net_stock_bbl: float = 0
    net_water_bbl: float = 0

    movement_qty_bbl: float = 0
    variance_bbl: float = 0

    source_shuttle_discharge_bbl: float = 0
    compare_variance_bbl: float = 0

    remarks: Optional[str] = None


class FSOOTRReportResponse(BaseModel):
    rows: list[FSOOTRRowResponse] = []

    total_receipt_bbl: float = 0
    total_export_bbl: float = 0
    total_movement_bbl: float = 0
    total_variance_bbl: float = 0
    total_compare_variance_bbl: float = 0


class FSOMaterialBalanceRowResponse(BaseModel):
    accounting_date: date

    opening_stock_bbl: float = 0
    receipt_bbl: float = 0
    export_bbl: float = 0

    book_closing_bbl: float = 0
    physical_closing_bbl: float = 0
    physical_closing_water_bbl: float = 0

    loss_gain_bbl: float = 0


class FSOMaterialBalanceReportResponse(BaseModel):
    rows: list[FSOMaterialBalanceRowResponse] = []


class FSOOutturnRowResponse(BaseModel):
    accounting_date: date
    shuttle_number: str

    shuttle_discharge_bbl: float = 0
    fso_receipt_bbl: float = 0
    variance_bbl: float = 0
    variance_pct: float = 0


class FSOOutturnReportResponse(BaseModel):
    rows: list[FSOOutturnRowResponse] = []

    total_shuttle_discharge_bbl: float = 0
    total_fso_receipt_bbl: float = 0
    total_variance_bbl: float = 0
    total_variance_pct: float = 0

# -------------------------
# Material Balance Template Configuration Schemas
# -------------------------

class MaterialBalanceTemplateBase(BaseModel):
    location_code: str
    template_name: str
    description: Optional[str] = None
    status: str = "Active"


class MaterialBalanceTemplateCreate(MaterialBalanceTemplateBase):
    pass


class MaterialBalanceTemplateUpdate(MaterialBalanceTemplateBase):
    pass


class MaterialBalanceTemplateResponse(MaterialBalanceTemplateBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MaterialBalanceTemplateColumnBase(BaseModel):
    column_label: str
    column_key: str
    column_order: int = 1
    column_type: str
    movement_direction: Optional[str] = None
    mapped_operation_codes: list[str] = []
    excluded_operation_codes: list[str] = []
    include_in_material_balance: str = "Yes"
    include_in_book_closing: str = "Yes"
    is_internal_transfer: str = "No"
    formula_json: Optional[Any] = None
    remarks: Optional[str] = None
    status: str = "Active"


class MaterialBalanceTemplateColumnCreate(MaterialBalanceTemplateColumnBase):
    pass


class MaterialBalanceTemplateColumnUpdate(MaterialBalanceTemplateColumnBase):
    pass


class MaterialBalanceTemplateColumnResponse(MaterialBalanceTemplateColumnBase):
    id: int
    template_id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MaterialBalanceTemplateDetailResponse(MaterialBalanceTemplateResponse):
    columns: list[MaterialBalanceTemplateColumnResponse] = []

# -------------------------
# Material Balance Report Schemas
# -------------------------

class MaterialBalanceDynamicTemplateResponse(BaseModel):
    id: int
    location_code: str
    template_name: str


class MaterialBalanceDynamicColumnResponse(BaseModel):
    column_key: str
    column_label: str
    column_order: int
    column_type: str
    movement_direction: Optional[str] = None
    include_in_material_balance: str = "Yes"
    include_in_book_closing: str = "Yes"
    is_internal_transfer: str = "No"


class MaterialBalanceDynamicRowResponse(BaseModel):
    accounting_date: date

    location_code: str
    location_name: Optional[str] = None

    tank_asset_code: Optional[str] = None
    tank_asset_name: Optional[str] = None

    product_name: Optional[str] = None

    values: dict[str, Any] = {}

    rows_count: int = 0
    last_ticket_number: Optional[str] = None


class MaterialBalanceCoverageOperation(BaseModel):
    operation_code: str
    operation_label: str
    operation_category: Optional[str] = None
    operation_sign: Optional[str] = None


class MaterialBalanceCoverageResponse(BaseModel):
    unmapped_operations: list[MaterialBalanceCoverageOperation] = []
    unmapped_ledger_rows_count: int = 0


class MaterialBalanceDynamicReportResponse(BaseModel):
    template: MaterialBalanceDynamicTemplateResponse
    columns: list[MaterialBalanceDynamicColumnResponse]
    rows: list[MaterialBalanceDynamicRowResponse]
    coverage: Optional[MaterialBalanceCoverageResponse] = None
    # Additive observed free-water draining section (owner decision 2026-12-09).
    # Water is a separate volume measure — never NSV/GSV of hydrocarbon and, by
    # default, excluded from the hydrocarbon book closing.
    water: Optional[dict] = None

class MaterialBalanceReportResponse(BaseModel):
    accounting_date: date

    location_code: str
    location_name: Optional[str] = None

    tank_asset_code: Optional[str] = None
    tank_asset_name: Optional[str] = None

    product_name: Optional[str] = None

    opening_gsv_bbl: float = 0
    opening_nsv_bbl: float = 0
    opening_lt: float = 0
    opening_mt: float = 0

    receipt_gsv_bbl: float = 0
    receipt_nsv_bbl: float = 0
    receipt_lt: float = 0
    receipt_mt: float = 0

    production_gsv_bbl: float = 0
    production_nsv_bbl: float = 0
    production_lt: float = 0
    production_mt: float = 0

    dispatch_gsv_bbl: float = 0
    dispatch_nsv_bbl: float = 0
    dispatch_lt: float = 0
    dispatch_mt: float = 0

    draining_gsv_bbl: float = 0
    draining_nsv_bbl: float = 0
    draining_lt: float = 0
    draining_mt: float = 0

    other_in_gsv_bbl: float = 0
    other_in_nsv_bbl: float = 0
    other_in_lt: float = 0
    other_in_mt: float = 0

    other_out_gsv_bbl: float = 0
    other_out_nsv_bbl: float = 0
    other_out_lt: float = 0
    other_out_mt: float = 0

    total_in_gsv_bbl: float = 0
    total_in_nsv_bbl: float = 0
    total_in_lt: float = 0
    total_in_mt: float = 0

    total_out_gsv_bbl: float = 0
    total_out_nsv_bbl: float = 0
    total_out_lt: float = 0
    total_out_mt: float = 0

    book_closing_gsv_bbl: float = 0
    book_closing_nsv_bbl: float = 0
    book_closing_lt: float = 0
    book_closing_mt: float = 0

    actual_closing_gsv_bbl: float = 0
    actual_closing_nsv_bbl: float = 0
    actual_closing_lt: float = 0
    actual_closing_mt: float = 0

    loss_gain_gsv_bbl: float = 0
    loss_gain_nsv_bbl: float = 0
    loss_gain_lt: float = 0
    loss_gain_mt: float = 0

    rows_count: int = 0
    last_ticket_number: Optional[str] = None

class LocationOperationAvailabilityBase(BaseModel):
    location_code: str
    operation_type_code: str
    status: str = "Active"
    remarks: Optional[str] = None


class LocationOperationAvailabilityCreate(LocationOperationAvailabilityBase):
    pass


class LocationOperationAvailabilityResponse(LocationOperationAvailabilityBase):
    id: int
    location_name: str
    operation_type_name: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
    
class OperationTransactionBase(BaseModel):
    operation_type_code: str
    primary_asset_code: str
    convoy_number: Optional[str] = None
    origin_location_code: str
    destination_location_code: Optional[str] = None
    sender_location_code: Optional[str] = None
    receiver_location_code: Optional[str] = None
    operation_date: date
    operation_start_datetime: Optional[datetime] = None
    operation_end_datetime: Optional[datetime] = None
    product_name: Optional[str] = None
    created_by: Optional[str] = None
    remarks: Optional[str] = None
    status: str = "Draft"


class OperationTransactionCreate(OperationTransactionBase):
    pass


class OperationTransactionResponse(OperationTransactionBase):
    id: int
    operation_number: str
    operation_template_id: Optional[int] = None
    operation_ticket_number: Optional[str] = None
    ticket_number: Optional[str] = None
    primary_asset_type_code: str
    operation_type_name: str
    primary_asset_name: str
    origin_location_name: Optional[str] = None
    destination_location_name: Optional[str] = None
    sender_location_name: Optional[str] = None
    receiver_location_name: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

# -------------------------
# Operation Transaction Register (Paged) Schemas
# -------------------------

class OperationTransactionRegisterRowResponse(BaseModel):
    id: int
    ticket_number: Optional[str] = None
    operation_number: Optional[str] = None
    convoy_number: Optional[str] = None

    operation_date: Optional[date] = None

    operation_type_id: Optional[int] = None
    operation_type_code: Optional[str] = None
    operation_type_name: Optional[str] = None

    location_id: Optional[int] = None
    location_code: Optional[str] = None
    location_name: Optional[str] = None

    primary_asset_id: Optional[int] = None
    primary_asset_code: Optional[str] = None
    primary_asset_name: Optional[str] = None

    status: Optional[str] = None
    field_count: int = 0
    created_at: Optional[datetime] = None


class OperationTransactionStatusCountResponse(BaseModel):
    status: str
    count: int


class OperationTransactionRegisterPagedResponse(BaseModel):
    personal_view: dict = Field(default_factory=dict)
    rows: list[OperationTransactionRegisterRowResponse] = []
    total_rows: int = 0

    page: int = 1
    page_size: int = 20
    has_more: bool = False

    status_counts: list[OperationTransactionStatusCountResponse] = []

class OperationTransactionStatusHistoryResponse(BaseModel):
    id: int
    transaction_id: int
    old_status: Optional[str] = None
    new_status: str
    changed_by: Optional[str] = None
    remarks: Optional[str] = None
    changed_at: datetime

    model_config = ConfigDict(from_attributes=True)

class OperationTransactionStatusUpdate(BaseModel):
    status: str
    remarks: Optional[str] = None
    changed_by: Optional[str] = None

    # ✅ Enterprise enforcement: must be true for Submitted/Approved
    review_confirmed: Optional[bool] = False

# -------------------------
# Trip / Convoy Tracking Schemas
# -------------------------

class TripBase(BaseModel):
    convoy_number: str
    primary_barge_asset_code: Optional[str] = None
    status: str = "OPEN"
    remarks: Optional[str] = None


class TripCreate(TripBase):
    pass


class TripResponse(TripBase):
    id: int
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TripEventCreate(BaseModel):
    convoy_number: str
    event_type: str
    location_code: Optional[str] = None
    asset_code: str
    operation_transaction_id: Optional[int] = None
    sequence_no: Optional[int] = None
    event_datetime: Optional[datetime] = None
    remarks: Optional[str] = None


class TripEventResponse(BaseModel):
    id: int
    trip_id: int
    convoy_number: str
    event_type: str
    location_code: Optional[str] = None
    asset_code: str
    operation_transaction_id: Optional[int] = None
    sequence_no: int
    event_datetime: Optional[datetime] = None
    created_by: Optional[str] = None
    remarks: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class TripComparisonCreate(BaseModel):
    convoy_number: str
    comparison_type: str
    left_transaction_id: int
    right_transaction_id: int
    summary_json: Optional[Any] = None
    per_tank_json: Optional[Any] = None
    remarks: Optional[str] = None


class TripComparisonResponse(BaseModel):
    id: int
    trip_id: int
    convoy_number: str
    comparison_type: str
    left_transaction_id: int
    right_transaction_id: int
    summary_json: Optional[Any] = None
    per_tank_json: Optional[Any] = None
    created_by: Optional[str] = None
    remarks: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class ConvoyTrackerTicket(BaseModel):
    transaction_id: int
    ticket_number: str
    operation_type_code: str
    operation_type_name: str
    operation_date: date
    origin_location_code: str
    origin_location_name: Optional[str] = None
    destination_location_code: Optional[str] = None
    destination_location_name: Optional[str] = None
    sender_location_code: Optional[str] = None
    receiver_location_code: Optional[str] = None
    # Clubbed Sender / Receiver pairing (Operation Entry): resolved single
    # Sender (sender_location_code, else origin_location_code) and single
    # Receiver (receiver_location_code, else destination_location_code) of
    # the ticket, with their names. Tracking reads these so tickets created
    # before the clubbing behave exactly like new ones.
    sender_code: Optional[str] = None
    sender_name: Optional[str] = None
    receiver_code: Optional[str] = None
    receiver_name: Optional[str] = None
    status: str
    # Tracking Module Configuration: SENDER / RECEIVER. For barge tickets the
    # link decides: a ticket created against an approved sender ticket is the
    # RECEIVER side even when both sides share one operation type.
    movement_role: Optional[str] = None
    # Receiver ticket created against this approved sender ticket
    receiver_transaction_id: Optional[int] = None
    receiver_ticket_number: Optional[str] = None
    receiver_status: Optional[str] = None
    # Sender ticket this receiver ticket was created against
    linked_sender_transaction_id: Optional[int] = None
    linked_sender_ticket_number: Optional[str] = None


class ConvoyTrackerAssetGroup(BaseModel):
    asset_code: str
    asset_name: str
    tickets: list[ConvoyTrackerTicket]


class ConvoyTrackerResponse(BaseModel):
    convoy_number: str
    total_tickets: int
    assets: list[ConvoyTrackerAssetGroup]

# -------------------------
# Audit Log Schemas
# -------------------------

class AuditLogResponse(BaseModel):
    id: int
    module_name: str
    action: str
    entity_type: Optional[str] = None
    entity_id: Optional[int] = None
    entity_label: Optional[str] = None
    ticket_number: Optional[str] = None
    operation_number: Optional[str] = None
    old_status: Optional[str] = None
    new_status: Optional[str] = None
    performed_by: Optional[str] = None
    remarks: Optional[str] = None
    request_path: Optional[str] = None
    details: Optional[Any] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SystemNotificationBase(BaseModel):
    title: str
    message: str
    notification_type: str = "Info"
    priority: str = "Normal"
    delivery_mode: str = "Banner + Inbox"
    target_scope: str = "All Users"
    target_role_ids: Optional[list[int]] = None
    target_user_ids: Optional[list[int]] = None
    target_location_codes: Optional[list[str]] = None
    display_from: Optional[datetime] = None
    display_until: Optional[datetime] = None
    requires_acknowledgement: bool = False
    popup_enabled: bool = False
    banner_enabled: bool = True
    auto_dismiss_seconds: Optional[int] = None

    @field_validator(
        "requires_acknowledgement", "popup_enabled", "banner_enabled", mode="before"
    )
    @classmethod
    def _coerce_yes_no_flag(cls, value, info: ValidationInfo):
        """Accept real booleans plus legacy Yes/No style strings; null falls back
        to the field default. The frontend sends JSON booleans for these flags."""
        if value is None:
            return cls.model_fields[info.field_name].default
        return normalize_yes_no(value) == "Yes"


class SystemNotificationCreate(SystemNotificationBase):
    status: str = "Draft"


class SystemNotificationUpdate(SystemNotificationBase):
    status: Optional[str] = None


class SystemNotificationActionRequest(BaseModel):
    remarks: Optional[str] = None


class SystemNotificationResponse(BaseModel):
    id: int
    notification_number: str
    title: str
    message: str
    notification_type: str
    priority: str
    delivery_mode: str
    target_scope: str
    target_role_ids: Optional[list[int]] = None
    target_user_ids: Optional[list[int]] = None
    target_location_codes: Optional[list[str]] = None
    display_from: Optional[datetime] = None
    display_until: Optional[datetime] = None
    requires_acknowledgement: bool
    popup_enabled: bool
    banner_enabled: bool
    auto_dismiss_seconds: Optional[int] = None
    status: str
    created_by_user_id: Optional[int] = None
    created_by_display: Optional[str] = None
    published_at: Optional[datetime] = None
    deactivated_at: Optional[datetime] = None
    deactivation_reason: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    receipt_status: Optional[str] = None
    first_seen_at: Optional[datetime] = None
    dismissed_at: Optional[datetime] = None
    acknowledged_at: Optional[datetime] = None
    delivery_count: int = 0
    seen_count: int = 0
    acknowledged_count: int = 0
    dismissed_count: int = 0

    model_config = ConfigDict(from_attributes=True)


class SystemNotificationReceiptResponse(BaseModel):
    id: int
    notification_id: int
    user_id: int
    username: Optional[str] = None
    delivered_at: datetime
    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    dismissed_at: Optional[datetime] = None
    acknowledged_at: Optional[datetime] = None
    acknowledgement_remarks: Optional[str] = None
    status: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class BackupSettingsUpdate(BaseModel):
    # The SPA sends booleans; Pydantic also accepts "yes"/"no" strings, so
    # older callers keep working.
    enabled: bool = False
    schedule_mode: str = "Daily"
    interval_value: int = 24
    run_time: str = "02:00"
    retention_days: int = 30
    keep_minimum: int = 5
    backup_directory: Optional[str] = None
    compression_enabled: bool = True


class BackupSettingsResponse(BaseModel):
    id: int
    enabled: bool
    schedule_mode: str
    interval_value: int
    run_time: str
    retention_days: int
    keep_minimum: int
    backup_directory: Optional[str] = None
    compression_enabled: bool
    status: str
    next_run_at: Optional[datetime] = None
    last_run_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class BackupManualCreate(BaseModel):
    description: Optional[str] = None


class BackupJobResponse(BaseModel):
    id: int
    backup_number: str
    backup_type: str
    trigger_source: str
    status: str
    description: Optional[str] = None
    file_name: Optional[str] = None
    file_size_bytes: Optional[int] = None
    checksum_sha256: Optional[str] = None
    database_name: Optional[str] = None
    backup_format: str
    requested_by_user_id: Optional[int] = None
    requested_by_display: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    error_message: Optional[str] = None
    metadata_json: Optional[Any] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class BackupRestoreRequestCreate(BaseModel):
    backup_job_id: int
    reason: str
    business_impact: Optional[str] = None


class BackupRestoreRequestAction(BaseModel):
    remarks: Optional[str] = None


class BackupRestoreExecuteRequest(BaseModel):
    confirmation_text: str
    remarks: Optional[str] = None


class BackupRestoreRequestResponse(BaseModel):
    id: int
    request_number: str
    backup_job_id: int
    backup_number: str
    status: str
    reason: str
    business_impact: Optional[str] = None
    requested_by_user_id: Optional[int] = None
    requested_by_display: Optional[str] = None
    requested_at: datetime
    approved_by_user_id: Optional[int] = None
    approved_by_display: Optional[str] = None
    approved_at: Optional[datetime] = None
    rejected_by_user_id: Optional[int] = None
    rejected_by_display: Optional[str] = None
    rejected_at: Optional[datetime] = None
    cancelled_by_user_id: Optional[int] = None
    cancelled_by_display: Optional[str] = None
    cancelled_at: Optional[datetime] = None
    action_remarks: Optional[str] = None
    metadata_json: Optional[Any] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class BackupRestoreValidationResponse(BaseModel):
    id: int
    validation_number: str
    restore_request_id: int
    backup_job_id: int
    backup_number: str
    status: str
    validation_database_name: Optional[str] = None
    started_by_user_id: Optional[int] = None
    started_by_display: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    error_message: Optional[str] = None
    table_counts_json: Optional[Any] = None
    validation_report_json: Optional[Any] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class OperationEntryValueCreate(BaseModel):
    field_code: str
    field_value: Optional[Any] = None


class OperationEntryCreate(BaseModel):
    operation_template_id: int
    transaction: OperationTransactionCreate
    values: list[OperationEntryValueCreate]
    # Receiver ticket created against an approved sender ticket (barge / tanker
    # tracking). When set, the server takes the locations and convoy from it.
    linked_ticket_id: Optional[int] = None


class OperationEntryValueResponse(BaseModel):
    id: int
    field_code: str
    field_name: str
    field_group: str
    data_type: str
    unit: Optional[str] = None
    input_mode: str
    calculation_role: str
    field_value: Optional[Any] = None
    sort_order: int

    model_config = ConfigDict(from_attributes=True)


class OperationEntryResponse(BaseModel):
    transaction: OperationTransactionResponse
    operation_template_id: int
    operation_template_name: str
    linked_ticket_id: Optional[int] = None
    values: list[OperationEntryValueResponse]

# -------------------------
# Tanker Transaction Report Schemas
# -------------------------

class TankerTransactionReportRow(BaseModel):
    transaction_id: int
    operation_number: str
    ticket_number: Optional[str] = None

    operation_date: date
    operation_start_datetime: Optional[datetime] = None
    operation_end_datetime: Optional[datetime] = None

    operation_type_code: str
    operation_type_name: Optional[str] = None

    location_code: str
    location_name: Optional[str] = None

    asset_code: str
    asset_name: Optional[str] = None
    asset_type_code: Optional[str] = None

    convoy_number: Optional[str] = None
    tanker_name: Optional[str] = None
    prime_mover_number: Optional[str] = None
    chassis_number: Optional[str] = None

    cargo: Optional[str] = None
    tanker_operation: Optional[str] = None
    destination: Optional[str] = None
    loading_bay: Optional[str] = None
    compartment: Optional[str] = None

    total_dip_cm: float = 0
    water_dip_cm: float = 0
    bsw_percent: float = 0

    tank_temperature: Optional[float] = None
    tank_temperature_unit: Optional[str] = None
    sample_temperature: Optional[float] = None
    sample_temperature_unit: Optional[str] = None

    observed_input_type: Optional[str] = None
    observed_api: Optional[float] = None
    observed_density: Optional[float] = None
    api60: Optional[float] = None
    vcf: Optional[float] = None

    tov_bbl: float = 0
    free_water_bbl: float = 0
    gov_bbl: float = 0
    gsv_bbl: float = 0
    bsw_bbl: float = 0
    nsv_bbl: float = 0

    lt_factor: Optional[float] = None
    lt: float = 0
    mt: float = 0

    seal_c1: Optional[str] = None
    seal_c2: Optional[str] = None
    seal_m1: Optional[str] = None
    seal_m2: Optional[str] = None

    remarks: Optional[str] = None
    status: str
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class TankerTransactionReportTotals(BaseModel):
    rows_count: int = 0
    total_tov_bbl: float = 0
    total_free_water_bbl: float = 0
    total_gov_bbl: float = 0
    total_gsv_bbl: float = 0
    total_bsw_bbl: float = 0
    total_nsv_bbl: float = 0
    total_lt: float = 0
    total_mt: float = 0


class TankerTransactionReportResponse(BaseModel):
    rows: list[TankerTransactionReportRow]
    totals: TankerTransactionReportTotals

# -------------------------
# Tanker Tracking Schemas
# -------------------------

class TankerTrackingSealCheckResponse(BaseModel):
    seal_name: str
    sender_value: Optional[str] = None
    receiver_value: Optional[str] = None
    status: str


class TankerTrackingQuantityComparisonResponse(BaseModel):
    sender_transaction_id: Optional[int] = None
    receiver_transaction_id: Optional[int] = None

    sender_gov_bbl: float = 0
    receiver_gov_bbl: float = 0
    gov_variance_bbl: float = 0

    sender_gsv_bbl: float = 0
    receiver_gsv_bbl: float = 0
    gsv_variance_bbl: float = 0

    sender_nsv_bbl: float = 0
    receiver_nsv_bbl: float = 0
    nsv_variance_bbl: float = 0
    nsv_variance_percent: float = 0

    sender_lt: float = 0
    receiver_lt: float = 0
    lt_variance: float = 0

    sender_mt: float = 0
    receiver_mt: float = 0
    mt_variance: float = 0


class TankerTrackingTicketResponse(BaseModel):
    transaction_id: int
    ticket_number: Optional[str] = None
    operation_number: str

    movement_role: str

    operation_date: date
    operation_type_code: str
    operation_type_name: Optional[str] = None

    origin_location_code: str
    origin_location_name: Optional[str] = None
    destination_location_code: Optional[str] = None
    destination_location_name: Optional[str] = None
    sender_location_code: Optional[str] = None
    sender_location_name: Optional[str] = None
    receiver_location_code: Optional[str] = None
    receiver_location_name: Optional[str] = None

    # Clubbed Sender / Receiver pairing (Operation Entry): the single Sender
    # of the record (sender_location_code, else origin_location_code) and its
    # single Receiver (receiver_location_code, else
    # destination_location_code). The four columns above are kept as they are
    # - these two are the resolved values every tracking decision uses, so
    # records created before the clubbing read exactly like new ones.
    sender_code: Optional[str] = None
    sender_name: Optional[str] = None
    receiver_code: Optional[str] = None
    receiver_name: Optional[str] = None

    primary_asset_code: str
    primary_asset_name: Optional[str] = None
    primary_asset_type_code: Optional[str] = None

    prime_mover_asset_code: Optional[str] = None
    prime_mover_asset_name: Optional[str] = None

    tanker_asset_code: Optional[str] = None
    tanker_asset_name: Optional[str] = None
    tanker_chassis_number: Optional[str] = None

    convoy_number: Optional[str] = None
    product_name: Optional[str] = None

    compartment: Optional[str] = None
    total_dip_cm: float = 0
    water_dip_cm: float = 0
    bsw_percent: float = 0

    tank_temperature: Optional[float] = None
    tank_temperature_unit: Optional[str] = None
    sample_temperature: Optional[float] = None
    sample_temperature_unit: Optional[str] = None

    observed_input_type: Optional[str] = None
    observed_api: Optional[float] = None
    observed_density: Optional[float] = None
    api60: Optional[float] = None
    vcf: Optional[float] = None

    tov_bbl: float = 0
    free_water_bbl: float = 0
    gov_bbl: float = 0
    gsv_bbl: float = 0
    bsw_bbl: float = 0
    nsv_bbl: Optional[float] = None
    lt: float = 0
    mt: float = 0

    seal_c1: Optional[str] = None
    seal_c2: Optional[str] = None
    seal_m1: Optional[str] = None
    seal_m2: Optional[str] = None

    remarks: Optional[str] = None
    status: str
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class TankerTrackingGroupResponse(BaseModel):
    group_key: str
    convoy_number: str

    tanker_asset_code: Optional[str] = None
    tanker_asset_name: Optional[str] = None
    tanker_chassis_number: Optional[str] = None

    prime_mover_asset_code: Optional[str] = None
    prime_mover_asset_name: Optional[str] = None

    product_name: Optional[str] = None

    sender_ticket: Optional[TankerTrackingTicketResponse] = None
    receiver_tickets: list[TankerTrackingTicketResponse] = []
    latest_receiver_ticket: Optional[TankerTrackingTicketResponse] = None
    linked_receiver_ticket_number: Optional[str] = None
    linked_receiver_status: Optional[str] = None

    acknowledgement_id: Optional[int] = None
    acknowledged_by: Optional[str] = None
    acknowledged_at: Optional[datetime] = None
    acknowledgement_remarks: Optional[str] = None
    closed_by: Optional[str] = None
    closed_at: Optional[datetime] = None
    closure_remarks: Optional[str] = None

    seal_checks: list[TankerTrackingSealCheckResponse] = []
    quantity_comparison: Optional[TankerTrackingQuantityComparisonResponse] = None

    tracking_status: str
    warning_messages: list[str] = []


class TankerTrackingResponse(BaseModel):
    rows: list[TankerTrackingGroupResponse]
    total_groups: int = 0
    pending_receipts: int = 0
    received_groups: int = 0
    compared_groups: int = 0
    seal_mismatch_groups: int = 0
    quantity_variance_groups: int = 0

# -------------------------
# Tanker Receipt Acknowledgement Schemas
# -------------------------

class TankerReceiptAcknowledgementCreate(BaseModel):
    sender_transaction_id: int
    receiver_location_code: Optional[str] = None
    remarks: Optional[str] = None


class TankerReceiptAcknowledgementResponse(BaseModel):
    id: int
    sender_transaction_id: int

    convoy_number: str
    tanker_asset_code: Optional[str] = None
    tanker_asset_name: Optional[str] = None
    tanker_chassis_number: Optional[str] = None

    prime_mover_asset_code: Optional[str] = None
    prime_mover_asset_name: Optional[str] = None

    receiver_location_code: Optional[str] = None
    receiver_location_name: Optional[str] = None

    acknowledged_by: Optional[str] = None
    acknowledged_at: datetime

    remarks: Optional[str] = None
    status: str
    closed_by: Optional[str] = None
    closed_at: Optional[datetime] = None
    closure_remarks: Optional[str] = None

    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TankerClosureMember(BaseModel):
    acknowledgement_id: int
    sender_transaction_id: int
    receiver_transaction_id: int


class TankerTrackingClosureCreate(BaseModel):
    convoy_number: str = Field(min_length=1, max_length=80)
    members: list[TankerClosureMember] = Field(min_length=1)
    closure_remarks: Optional[str] = None


class OperationTemplateFieldBase(BaseModel):
    field_name: str
    field_code: str
    field_group: str = "General"
    data_type: str
    unit: Optional[str] = None
    is_required: str = "Yes"
    input_mode: str = "Manual"
    calculation_role: str = "Input"
    sort_order: int = 1
    status: str = "Active"


class OperationTemplateFieldCreate(OperationTemplateFieldBase):
    pass


class OperationTemplateFieldResponse(OperationTemplateFieldBase):
    id: int

    model_config = ConfigDict(from_attributes=True)


class OperationTemplateBase(BaseModel):
    template_name: str
    operation_type_code: str
    entry_layout_type: str = "Standard Form"
    calculation_engine: str = "None"
    description: Optional[str] = None
    status: str = "Active"


class OperationTemplateCreate(OperationTemplateBase):
    fields: list[OperationTemplateFieldCreate]


class OperationTemplateResponse(OperationTemplateBase):
    id: int
    operation_type_name: str
    created_at: datetime
    updated_at: datetime
    fields: list[OperationTemplateFieldResponse]

    model_config = ConfigDict(from_attributes=True)

# -------------------------
# Common Table 11 Factor Schemas
# -------------------------

class Table11FactorCreate(BaseModel):
    api60: float
    lt_factor: float


class Table11FactorBulkCreate(BaseModel):
    rows: list[Table11FactorCreate]


class Table11FactorResponse(BaseModel):
    id: int
    api60: float
    lt_factor: float
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class Table11LookupResponse(BaseModel):
    api60: float
    lower_api60: float | None = None
    upper_api60: float | None = None
    lt_factor: float
    lookup_method: str

# -------------------------
# Company Report Profile Schemas
# -------------------------

class CompanyReportProfileBase(BaseModel):
    profile_name: str
    company_name: str
    system_name: str = "Hydrocarbon Accounting System"
    report_subtitle: str = "Tank Gauging Quantity Report"
    logo_data_url: Optional[str] = None
    logo_text: str = "LOGO"
    footer_formula: Optional[str] = None
    footer_note: Optional[str] = None
    status: str = "Active"


class CompanyReportProfileCreate(CompanyReportProfileBase):
    pass


class CompanyReportProfileResponse(CompanyReportProfileBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DashboardConfigCreate(BaseModel):
    name: str
    scope_type: str
    location_code: Optional[str] = None
    remarks: Optional[str] = None


class DashboardConfigUpdate(BaseModel):
    name: Optional[str] = None
    scope_type: Optional[str] = None
    location_code: Optional[str] = None
    status: Optional[str] = None
    remarks: Optional[str] = None


class DashboardConfigResponse(BaseModel):
    id: int
    name: str
    scope_type: str
    location_code: Optional[str] = None
    status: str
    active_version_id: Optional[int] = None
    created_by: Optional[str] = None
    remarks: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class OperationTemplateLayoutSectionBase(BaseModel):
    section_key: str
    title: str
    sort_order: int = 1
    collapsible: str = "No"
    default_open: str = "Yes"
    visibility_rule_json: Optional[dict[str, Any]] = None


class OperationTemplateLayoutSectionCreate(OperationTemplateLayoutSectionBase):
    pass


class OperationTemplateLayoutSectionResponse(OperationTemplateLayoutSectionBase):
    id: int
    layout_id: int

    model_config = ConfigDict(from_attributes=True)


class OperationTemplateLayoutItemBase(BaseModel):
    section_id: int
    field_id: int
    row_no: int = 1
    col_start: int = 1
    col_span: int = 1
    sort_order: int = 1
    label_override: Optional[str] = None
    placeholder_override: Optional[str] = None
    read_only_override: Optional[str] = None
    width_mode: Optional[str] = None
    rule_json: Optional[dict[str, Any]] = None


class OperationTemplateLayoutItemCreate(OperationTemplateLayoutItemBase):
    pass


class OperationTemplateLayoutItemResponse(OperationTemplateLayoutItemBase):
    id: int
    layout_id: int

    model_config = ConfigDict(from_attributes=True)


class OperationTemplateLayoutBase(BaseModel):
    layout_name: str
    version_no: int = 1
    status: str = "Draft"
    is_default: str = "No"


class OperationTemplateLayoutCreate(OperationTemplateLayoutBase):
    sections: list[OperationTemplateLayoutSectionCreate] = []
    items: list[OperationTemplateLayoutItemCreate] = []


class OperationTemplateLayoutUpdate(BaseModel):
    layout_name: Optional[str] = None
    status: Optional[str] = None
    is_default: Optional[str] = None
    sections: Optional[list[OperationTemplateLayoutSectionCreate]] = None
    items: Optional[list[OperationTemplateLayoutItemCreate]] = None


class OperationTemplateLayoutResponse(OperationTemplateLayoutBase):
    id: int
    template_id: int
    created_at: datetime
    updated_at: datetime
    sections: list[OperationTemplateLayoutSectionResponse] = []
    items: list[OperationTemplateLayoutItemResponse] = []

    model_config = ConfigDict(from_attributes=True)


class DashboardVersionResponse(BaseModel):
    id: int
    config_id: int
    version_number: int
    config_json: Any
    change_note: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DashboardPublishRequest(BaseModel):
    config_json: dict
    change_note: Optional[str] = None


class DashboardRevertRequest(BaseModel):
    version_id: int
    change_note: Optional[str] = None


class DashboardDataSourceCreate(BaseModel):
    data_source_code: str
    data_source_name: str
    description: Optional[str] = None
    handler_key: str
    allowed_params_json: dict
    status: str = "Active"
    remarks: Optional[str] = None


class DashboardDataSourceUpdate(BaseModel):
    data_source_code: Optional[str] = None
    data_source_name: Optional[str] = None
    description: Optional[str] = None
    handler_key: Optional[str] = None
    allowed_params_json: Optional[dict] = None
    status: Optional[str] = None
    remarks: Optional[str] = None


class DashboardDataSourceResponse(BaseModel):
    id: int
    data_source_code: str
    data_source_name: str
    description: Optional[str] = None
    handler_key: str
    allowed_params_json: Any
    status: str
    created_by: Optional[str] = None
    remarks: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DashboardDataRequest(BaseModel):
    data_source_code: str
    params: dict


class DashboardDataResponse(BaseModel):
    data_source_code: str
    rows: list[dict]
    meta: dict

# -------------------------
# Barge Seal Master Schemas
# -------------------------

class BargeSealMasterRowBase(BaseModel):
    tank_id: str
    seal_position: str
    seal_number: str
    remarks: Optional[str] = None
    status: str = "Active"


class BargeSealMasterRowCreate(BargeSealMasterRowBase):
    pass


class BargeSealMasterBulkSaveRequest(BaseModel):
    asset_code: str
    effective_date: Optional[date] = None
    rows: list[BargeSealMasterRowCreate]


class BargeSealMasterResponse(BargeSealMasterRowBase):
    id: int
    asset_code: str
    effective_date: Optional[date] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# -------------------------
# Flowmeter Config Schemas
# -------------------------

class FlowmeterConfigBase(BaseModel):
    location_code: Optional[str] = None
    asset_code: str
    stream_name: str = "Default"
    meter_asset_code: Optional[str] = None
    meter_label: str
    meter_factor: float = 1.0
    meter_unit: str = "bbls"  # bbls or m3
    calibration_date: Optional[date] = None
    remarks: Optional[str] = None
    status: str = "Active"


class FlowmeterConfigCreate(FlowmeterConfigBase):
    pass


class FlowmeterConfigResponse(FlowmeterConfigBase):
    id: int
    location_name: Optional[str] = None
    asset_name: Optional[str] = None
    meter_asset_name: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# -------------------------
# Flowmeter Record Schemas
# -------------------------

class FlowmeterRecordBase(BaseModel):
    location_code: str
    asset_code: str
    stream_name: Optional[str] = None
    meter_label: str
    reading_date: date
    opening_reading: float
    closing_reading: float
    meter_factor: float = 1.0
    meter_unit: str = "bbls"
    remarks: Optional[str] = None
    status: str = "Active"


class FlowmeterRecordCreate(FlowmeterRecordBase):
    pass


class FlowmeterRecordResponse(FlowmeterRecordBase):
    id: int
    location_name: Optional[str] = None
    asset_name: Optional[str] = None

    gross_observed: float = 0
    net_standard: float = 0
    net_standard_bbl: float = 0

    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class FlowmeterConfigHistoryResponse(BaseModel):
    id: int
    config_id: int
    location_code: str
    asset_code: str
    stream_name: str
    meter_asset_code: Optional[str] = None
    meter_label: str
    old_meter_factor: Optional[float] = None
    new_meter_factor: Optional[float] = None
    old_meter_unit: Optional[str] = None
    new_meter_unit: Optional[str] = None
    old_calibration_date: Optional[date] = None
    new_calibration_date: Optional[date] = None
    old_status: Optional[str] = None
    new_status: Optional[str] = None
    change_action: str
    changed_by: Optional[str] = None
    remarks: Optional[str] = None
    changed_at: datetime

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# Export Operations Schemas
# ---------------------------------------------------------------------------

class ExportLocationBase(BaseModel):
    location_name: str
    location_code: str
    description: Optional[str] = None
    status: str = "Active"


class ExportLocationCreate(ExportLocationBase):
    pass


class ExportLocationResponse(ExportLocationBase):
    id: int
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class ExportEntityBase(BaseModel):
    entity_name: str
    entity_code: str
    description: Optional[str] = None
    status: str = "Active"


class ExportEntityCreate(ExportEntityBase):
    pass


class ExportEntityResponse(ExportEntityBase):
    id: int
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class ExportBlockBase(BaseModel):
    block_name: str
    block_code: str
    description: Optional[str] = None
    status: str = "Active"


class ExportBlockCreate(ExportBlockBase):
    pass


class ExportBlockResponse(ExportBlockBase):
    id: int
    entity_names: list[str] = []
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class ExportEntityBlockBase(BaseModel):
    entity_code: str
    block_code: str
    status: str = "Active"


class ExportEntityBlockCreate(ExportEntityBlockBase):
    pass


class ExportEntityBlockResponse(ExportEntityBlockBase):
    id: int
    entity_name: Optional[str] = None
    block_name: Optional[str] = None
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class ExportPermitBase(BaseModel):
    permit_number: str
    location_code: str
    entity_code: str
    block_code: str
    quarter: str
    permit_volume: float = 0
    supplementary_permit: str = "No"
    remarks: Optional[str] = None
    status: str = "Active"
    block_codes: list[str] = []


class ExportPermitCreate(ExportPermitBase):
    pass


class ExportPermitUpdate(BaseModel):
    permit_number: Optional[str] = None
    location_code: Optional[str] = None
    entity_code: Optional[str] = None
    block_code: Optional[str] = None
    quarter: Optional[str] = None
    permit_volume: Optional[float] = None
    supplementary_permit: Optional[str] = None
    remarks: Optional[str] = None
    status: Optional[str] = None
    block_codes: Optional[list[str]] = None


class ExportPermitResponse(ExportPermitBase):
    id: int
    location_name: Optional[str] = None
    entity_name: Optional[str] = None
    block_name: Optional[str] = None
    block_names: list[str] = []
    used_volume: Optional[float] = None
    remaining_volume: Optional[float] = None
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class ExportConsigneeBase(BaseModel):
    consignee_name: str
    description: Optional[str] = None


class ExportConsigneeCreate(ExportConsigneeBase):
    pass


class ExportConsigneeUpdate(BaseModel):
    consignee_name: Optional[str] = None
    description: Optional[str] = None


class ExportConsigneeResponse(ExportConsigneeBase):
    id: int
    status: str
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class ExportTransactionBlockEntryCreate(BaseModel):
    block_code: str
    volume: float = 0


class ExportTransactionBase(BaseModel):
    bl_date: date
    location_code: str
    entity_code: str
    block_code: str
    volume: float = 0
    consignee: str
    destination: str
    country: str
    vessel_name: Optional[str] = None
    permit_number: Optional[str] = None
    remarks: Optional[str] = None
    block_entries: Optional[list[ExportTransactionBlockEntryCreate]] = None
    override: bool = False


class ExportTransactionCreate(ExportTransactionBase):
    pass


class ExportTransactionUpdate(BaseModel):
    bl_date: Optional[date] = None
    location_code: Optional[str] = None
    entity_code: Optional[str] = None
    block_code: Optional[str] = None
    volume: Optional[float] = None
    consignee: Optional[str] = None
    destination: Optional[str] = None
    country: Optional[str] = None
    vessel_name: Optional[str] = None
    permit_number: Optional[str] = None
    remarks: Optional[str] = None
    block_entries: Optional[list[ExportTransactionBlockEntryCreate]] = None
    override: Optional[bool] = None


class ExportTransactionResponse(ExportTransactionBase):
    id: int
    quarter: str
    location_name: Optional[str] = None
    entity_name: Optional[str] = None
    block_name: Optional[str] = None
    created_by: Optional[str] = None
    status: str
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class ExportTransactionBulkDeleteRequest(BaseModel):
    transaction_ids: list[int] = Field(min_length=1, max_length=500)


class ExportConfigBase(BaseModel):
    config_key: str
    config_value: Optional[str] = None
    description: Optional[str] = None


class ExportConfigCreate(ExportConfigBase):
    pass


class ExportConfigResponse(ExportConfigBase):
    id: int
    status: str
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class LocationKPIData(BaseModel):
    location_code: str
    location_name: Optional[str] = None
    total_export_volume: float = 0
    total_permit_volume: float = 0
    total_remaining_volume: float = 0


class BlockSummaryData(BaseModel):
    location_code: str
    location_name: Optional[str] = None
    entity_code: Optional[str] = None
    entity_name: Optional[str] = None
    block_code: str
    block_name: Optional[str] = None
    quarter: Optional[str] = None
    export_volume: float = 0
    permit_volume: float = 0
    used_permit_volume: float = 0
    remaining_permit_volume: float = 0
    usage_pct: float = 0
    permit_count: int = 0


class ExportDashboardResponse(BaseModel):
    locations_kpi: list[LocationKPIData] = []
    blocks_summary: list[BlockSummaryData] = []
    total_export_volume: float = 0
    total_permits: int = 0
    total_permit_volume: float = 0
    total_used_permit_volume: float = 0
    total_remaining_permit_volume: float = 0
    permit_insufficient_count: int = 0
    insufficient_threshold_pct: float = 0
    recent_exports: list[ExportTransactionResponse] = []


class BulkUploadItem(BaseModel):
    bl_date: date
    location_code: str
    entity_code: str
    block_code: str
    volume: float
    consignee: str
    destination: str
    country: str
    vessel_name: Optional[str] = None
    permit_number: Optional[str] = None
    remarks: Optional[str] = None


class BulkUploadRequest(BaseModel):
    items: list[BulkUploadItem]


class PermitBulkUploadItem(BaseModel):
    permit_number: str
    location_code: str
    entity_code: str
    block_code: str
    quarter: str
    year: int
    permit_volume: float
    supplementary_permit: str = "No"
    status: str = "Active"
    remarks: Optional[str] = None


class PermitBulkUploadRequest(BaseModel):
    items: list[PermitBulkUploadItem]


# -------------------------
# Out-Turn Summary Schemas
# -------------------------

class OutTurnSummaryColumnConfig(BaseModel):
    key: str
    label: str
    group: str = "Base"
    enabled: bool = True
    order: int = 0


class OutTurnSummaryConfigUpdate(BaseModel):
    columns: list[OutTurnSummaryColumnConfig]

# -------------------------
# Tracking Module Configuration
# -------------------------

class TrackingModuleConfigBase(BaseModel):
    module_code: str
    operation_type_code: str
    movement_role: str
    status: str = "Active"
    remarks: Optional[str] = None


class TrackingModuleConfigCreate(TrackingModuleConfigBase):
    pass


class TrackingModuleConfigResponse(TrackingModuleConfigBase):
    id: int
    module_label: str
    operation_type_name: str
    applicable_asset_type_code: Optional[str] = None
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# -------------------------
# Report Builder
# -------------------------

class ReportAccessGrantIn(BaseModel):
    grant_type: str  # USER | ROLE | LOCATION
    user_id: Optional[int] = None
    role_id: Optional[int] = None
    location_code: Optional[str] = None
    access_level: str = "VIEW"  # VIEW | EDIT


class ReportAccessGrantResponse(ReportAccessGrantIn):
    id: Optional[int] = None
    label: Optional[str] = None


class AnalyticsDashboardGrantIn(BaseModel):
    grant_type: str
    user_id: Optional[int] = None
    role_id: Optional[int] = None
    location_code: Optional[str] = None
    access_level: str = "VIEW"


class AnalyticsDashboardCreate(BaseModel):
    dashboard_name: str = Field(min_length=2, max_length=200)
    description: Optional[str] = None
    scope_type: str = "LOCATION"
    location_code: Optional[str] = None
    definition: dict[str, Any]
    visibility: str = "PRIVATE"
    is_published: bool = False
    status: str = "Active"
    grants: list[AnalyticsDashboardGrantIn] = []
    change_note: Optional[str] = None


class AnalyticsDashboardUpdate(AnalyticsDashboardCreate):
    pass


class AnalyticsBatchRunRequest(BaseModel):
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    location_codes: list[str] = Field(default_factory=list)
    # "SELECTED" (default, back-compatible) or "ALL". An explicit ALL means the
    # caller deliberately sent an empty/broad location selection ("whole
    # reporting scope"); the API then never treats the empty list as "nothing
    # is in scope". Older clients omit it and keep the previous behaviour.
    scope_mode: str = "SELECTED"
    runtime_values: dict[str, Any] = Field(default_factory=dict)
    selection_filters: list[dict[str, Any]] = Field(default_factory=list)
    visual_ids: Optional[list[str]] = None
    format: str = "xlsx"
    page: int = 1
    page_size: int = 50
    search: Optional[str] = None

    @field_validator("scope_mode", mode="before")
    @classmethod
    def _normalise_scope_mode(cls, value):
        text = str(value or "SELECTED").strip().upper()
        return text if text in {"SELECTED", "ALL"} else "SELECTED"

    @field_validator("location_codes", "selection_filters", mode="before")
    @classmethod
    def _coerce_null_list(cls, value):
        return [] if value is None else value

    @field_validator("runtime_values", mode="before")
    @classmethod
    def _coerce_null_dict(cls, value):
        return {} if value is None else value


class ReportDefinitionCreate(BaseModel):
    report_name: str = Field(min_length=2, max_length=200)
    description: Optional[str] = None
    definition: dict[str, Any]
    visibility: str = "PRIVATE"  # PRIVATE | INTERNAL
    is_published: bool = False
    status: str = "Active"
    grants: list[ReportAccessGrantIn] = []
    change_note: Optional[str] = None


class ReportDefinitionUpdate(ReportDefinitionCreate):
    pass


class ReportDefinitionResponse(BaseModel):
    id: int
    report_code: str
    report_name: str
    description: Optional[str] = None
    report_type: str
    source_kind: str
    source_table: Optional[str] = None
    definition: dict[str, Any]
    visibility: str
    is_published: bool
    status: str
    version: int
    owner_user_id: Optional[int] = None
    owner_name: Optional[str] = None
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    grants: list[ReportAccessGrantResponse] = []
    my_access: str = "VIEW"  # OWNER | EDIT | VIEW
    column_count: int = 0


class ReportDefinitionSummary(BaseModel):
    id: int
    report_code: str
    report_name: str
    description: Optional[str] = None
    report_type: str
    source_kind: str
    visibility: str
    is_published: bool
    status: str
    version: int
    owner_name: Optional[str] = None
    created_by: Optional[str] = None
    updated_at: datetime
    my_access: str = "VIEW"
    column_count: int = 0


class ReportRunRequest(BaseModel):
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    location_codes: list[str] = []
    runtime_values: dict[str, Any] = {}
    search: Optional[str] = None
    page: int = 1
    page_size: int = 50
    sort: Optional[list[dict[str, Any]]] = None
    date_drill: Optional[dict[str, Any]] = None


class ReportPreviewRequest(ReportRunRequest):
    definition: dict[str, Any]


class ReportExportRequest(ReportRunRequest):
    format: str = "xlsx"  # xlsx | csv


class FormulaValidateRequest(BaseModel):
    formula: str
    column_keys: list[str] = []


class JsonPathsRequest(BaseModel):
    source_kind: str  # operation_tickets | tank_stock_ledger | table
    table: Optional[str] = None
    json_column: Optional[str] = None
    field_code: Optional[str] = None
    operation_type_codes: list[str] = []
    sample_size: int = 100


class ReportFromStarterRequest(BaseModel):
    starter_id: str
    report_name: Optional[str] = None


# ---------------------------------------------------------------------------
# Book Data — Book Stock Management
# ---------------------------------------------------------------------------

class BookStockProductBase(BaseModel):
    product_code: str = Field(min_length=1, max_length=50)
    product_name: str = Field(min_length=1, max_length=150)
    unit: str = Field(default="BBL", max_length=30)
    description: Optional[str] = None
    display_order: int = 0
    status: str = "Active"


class BookStockProductCreate(BookStockProductBase):
    pass


class BookStockProductUpdate(BookStockProductBase):
    pass


class BookStockProductResponse(BookStockProductBase):
    id: int
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class BookStockFieldBase(BaseModel):
    field_code: str = Field(min_length=1, max_length=50)
    field_name: str = Field(min_length=1, max_length=200)
    entity_code: str = Field(min_length=1, max_length=50)
    block_code: str = Field(min_length=1, max_length=50)
    product_codes: list[str] = Field(default_factory=list)
    description: Optional[str] = None
    status: str = "Active"


class BookStockFieldCreate(BookStockFieldBase):
    pass


class BookStockFieldUpdate(BookStockFieldBase):
    pass


class BookStockFieldResponse(BookStockFieldBase):
    id: int
    entity_name: Optional[str] = None
    block_name: Optional[str] = None
    product_names: list[str] = Field(default_factory=list)
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class BookStockSubFieldInput(BaseModel):
    field_id: int
    sub_field_code: str = Field(min_length=1, max_length=50)
    sub_field_name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    status: str = "Active"


class BookStockSubFieldProductionInput(BaseModel):
    sub_field_id: int
    production_qty: float = Field(default=0, ge=0, allow_inf_nan=False)


class BookStockFieldStockInput(BaseModel):
    field_id: int
    opening_stock: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    dispatch: float = Field(default=0, ge=0, allow_inf_nan=False)
    adjustment: float = Field(default=0, allow_inf_nan=False)
    carry_opening: bool = True
    sub_field_productions: list[BookStockSubFieldProductionInput] = Field(default_factory=list)


class BookStockFieldProductionInput(BaseModel):
    field_code: str = Field(min_length=1, max_length=50)
    production_qty: float = 0


class BookStockFieldProductionResponse(BaseModel):
    id: int
    field_id: Optional[int] = None
    field_code: str
    field_name: str
    product_code: str
    production_qty: float


class BookStockDailyEntryCreate(BaseModel):
    entry_date: date
    entity_code: str = Field(min_length=1, max_length=50)
    block_code: str = Field(min_length=1, max_length=50)
    product_code: str = Field(min_length=1, max_length=50)
    opening_stock: Optional[float] = None
    dispatch: float = 0
    adjustment: float = 0
    carry_opening: bool = True
    remarks: Optional[str] = None
    field_productions: list[BookStockFieldProductionInput] = Field(default_factory=list)
    field_stocks: Optional[list[BookStockFieldStockInput]] = None


class BookStockDailyEntryUpdate(BaseModel):
    entry_date: Optional[date] = None
    entity_code: Optional[str] = None
    block_code: Optional[str] = None
    product_code: Optional[str] = None
    opening_stock: Optional[float] = None
    dispatch: Optional[float] = None
    adjustment: Optional[float] = None
    carry_opening: Optional[bool] = None
    remarks: Optional[str] = None
    field_productions: Optional[list[BookStockFieldProductionInput]] = None
    field_stocks: Optional[list[BookStockFieldStockInput]] = None


class BookStockSubFieldProductionResponse(BaseModel):
    id: int
    sub_field_id: int
    sub_field_code: str
    sub_field_name: str
    production_qty: float


class BookStockFieldStockResponse(BaseModel):
    id: int
    field_id: int
    field_code: str
    field_name: str
    opening_stock: float
    production: float
    dispatch: float
    adjustment: float
    closing_stock: float
    opening_carried: str
    sub_field_productions: list[BookStockSubFieldProductionResponse] = Field(default_factory=list)


class BookStockDailyEntryResponse(BaseModel):
    id: int
    entry_date: date
    entity_code: str
    block_code: str
    product_code: str
    entity_name: Optional[str] = None
    block_name: Optional[str] = None
    product_name: Optional[str] = None
    unit: Optional[str] = None
    opening_stock: float
    production: float
    dispatch: float
    adjustment: float
    closing_stock: float
    opening_carried: str = "No"
    remarks: Optional[str] = None
    field_productions: list[BookStockFieldProductionResponse] = Field(default_factory=list)
    field_stocks: list[BookStockFieldStockResponse] = Field(default_factory=list)
    legacy_block_entry: bool = False
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class BookStockConfigItem(BaseModel):
    config_key: str
    config_value: Optional[str] = None
    description: Optional[str] = None
    status: str = "Active"


class BookStockSettingsUpdate(BaseModel):
    settings: list[BookStockConfigItem]


class BookStockBulkUploadRequest(BaseModel):
    items: list[BookStockDailyEntryCreate]


class BookStockFieldBulkUploadRequest(BaseModel):
    items: list[BookStockFieldCreate]


class BookStockFieldProductionBulkRow(BaseModel):
    """Bulk-upload row for a daily stock entry.

    ``field_productions`` accepts either structured rows or the compact text
    form ``FIELD_CODE=QTY; FIELD_CODE=QTY`` used in the upload template.
    """

    entry_date: date
    entity_code: str
    block_code: str
    product_code: str
    opening_stock: Optional[float] = None
    dispatch: float = 0
    adjustment: float = 0
    remarks: Optional[str] = None
    field_productions: list[BookStockFieldProductionInput] | str | None = None


# ---------------------------------------------------------------------------
# Product master (Configurations) and reconciliation
# ---------------------------------------------------------------------------

class ProductBase(BaseModel):
    product_code: str = Field(min_length=1, max_length=50)
    product_name: str = Field(min_length=1, max_length=150)
    product_category: str = Field(default="Hydrocarbon", max_length=80)
    base_unit: str = Field(default="BBL", max_length=20)
    default_density_kg_m3: Optional[float] = Field(default=None, ge=0, le=5000)
    display_order: int = 0
    description: Optional[str] = Field(default=None, max_length=1000)
    status: str = "Active"

    model_config = ConfigDict(extra="forbid")


class ProductCreate(ProductBase):
    pass


class ProductUpdate(BaseModel):
    product_code: Optional[str] = Field(default=None, min_length=1, max_length=50)
    product_name: Optional[str] = Field(default=None, min_length=1, max_length=150)
    product_category: Optional[str] = Field(default=None, max_length=80)
    base_unit: Optional[str] = Field(default=None, max_length=20)
    default_density_kg_m3: Optional[float] = Field(default=None, ge=0, le=5000)
    display_order: Optional[int] = None
    description: Optional[str] = Field(default=None, max_length=1000)
    status: Optional[str] = None

    model_config = ConfigDict(extra="forbid")


class ProductDefaultUpdate(BaseModel):
    """Set (or clear) a product as the single application default product."""

    is_default: bool = True

    model_config = ConfigDict(extra="forbid")


class ProductResponse(ProductBase):
    id: int
    is_default: bool = False
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ReconciliationSourceMappingInput(BaseModel):
    stage: str = "PRODUCTION"
    source_family: str
    entry_layout_type: Optional[str] = None
    operation_type_code: Optional[str] = None
    tank_operation_code: Optional[str] = None
    asset_code: Optional[str] = None
    asset_type_code: Optional[str] = None
    stream_name: Optional[str] = None
    product_name: Optional[str] = None
    accounting_role: str
    measure_code: str = "NSV_BBL"
    measurement_group: Optional[str] = None
    authority: str = "AUTHORITATIVE"
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    status: str = "Active"
    remarks: Optional[str] = None

    model_config = ConfigDict(extra="forbid")


class ReconciliationPolicyBase(BaseModel):
    location_code: str = Field(min_length=1, max_length=50)
    policy_name: str = Field(default="Default Policy", max_length=150)
    effective_from: date
    effective_to: Optional[date] = None
    sign_off_timeline_days: int = Field(default=60, ge=0, le=3650)
    stock_allow_non_closing_fallback: str = "Yes"
    stock_allow_carry_forward: str = "Yes"
    stock_allow_first_day_opening_override: str = "Yes"
    water_include_in_book_closing: str = "No"
    water_density_kg_m3: float = Field(default=1000.0, gt=0, le=5000)
    mapping_mode: str = "AUTO_CATEGORY"
    enforce_maker_checker: str = "Yes"
    allow_daily_under_aggregate: str = "No"
    accounting_mode_enabled: str = "No"
    status: str = "Active"
    remarks: Optional[str] = None

    model_config = ConfigDict(extra="forbid")


class ReconciliationPolicyCreate(ReconciliationPolicyBase):
    mappings: list[ReconciliationSourceMappingInput] = Field(default_factory=list)


class ReconciliationPolicyUpdate(BaseModel):
    policy_name: Optional[str] = Field(default=None, max_length=150)
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    sign_off_timeline_days: Optional[int] = Field(default=None, ge=0, le=3650)
    stock_allow_non_closing_fallback: Optional[str] = None
    stock_allow_carry_forward: Optional[str] = None
    stock_allow_first_day_opening_override: Optional[str] = None
    water_include_in_book_closing: Optional[str] = None
    water_density_kg_m3: Optional[float] = Field(default=None, gt=0, le=5000)
    mapping_mode: Optional[str] = None
    enforce_maker_checker: Optional[str] = None
    allow_daily_under_aggregate: Optional[str] = None
    accounting_mode_enabled: Optional[str] = None
    status: Optional[str] = None
    remarks: Optional[str] = None
    mappings: Optional[list[ReconciliationSourceMappingInput]] = None
    increment_version: bool = True

    model_config = ConfigDict(extra="forbid")


class ReconciliationPreviewRequest(BaseModel):
    location_code: str
    stage: str
    period_type: str = "DAY"
    period_start: date
    period_end: Optional[date] = None
    policy_id: Optional[int] = None
    asset_code: Optional[str] = None
    product_name: Optional[str] = None
    measures: Optional[list[str]] = None
    source_families: Optional[list[str]] = None

    model_config = ConfigDict(extra="forbid")


class ReconciliationLineDecision(BaseModel):
    line_key: Optional[str] = None
    decision: str = "ACCEPT_CAPTURED"
    entered_quantity: Optional[float] = None
    reason: Optional[str] = None

    model_config = ConfigDict(extra="forbid")


class ReconciliationRunCreate(ReconciliationPreviewRequest):
    comments: Optional[str] = Field(default=None, max_length=2000)
    lines: list[ReconciliationLineDecision] = Field(default_factory=list)


class ReconciliationLineUpdate(BaseModel):
    line_id: int
    decision: str = "ACCEPT_CAPTURED"
    entered_quantity: Optional[float] = None
    reason: Optional[str] = Field(default=None, max_length=2000)

    model_config = ConfigDict(extra="forbid")


class ReconciliationLinesUpdateRequest(BaseModel):
    lines: list[ReconciliationLineUpdate]

    model_config = ConfigDict(extra="forbid")


class ReconciliationRunActionRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=2000)
    supersede: bool = False
    confirm_incomplete: bool = False

    model_config = ConfigDict(extra="forbid")


class ReconciliationWaterQuery(BaseModel):
    location_code: str
    date_from: date
    date_to: date
    asset_code: Optional[str] = None

    model_config = ConfigDict(extra="forbid")
