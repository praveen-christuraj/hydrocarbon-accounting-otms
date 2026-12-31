from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user_from_token
from app.dependencies.permissions import require_user_permission
from app.models import PersonalTableView, User
from app.services.audit_service import create_audit_log

router = APIRouter(prefix="/me/table-views", tags=["Personal table views"])
PERMISSIONS = {
    "tank-operation-summary": "View Tank Operation Summary",
    "out-turn-summary": "View Out-Turn Summary",
    "operation-transactions": "View Operation Transaction",
}
ColumnKey = Annotated[str, Field(min_length=1, max_length=256)]


class TableView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order: list[ColumnKey] = Field(default_factory=list, max_length=1000)
    hidden: list[ColumnKey] = Field(default_factory=list, max_length=1000)
    sort_by: ColumnKey | None = None
    descending: bool = False

    @model_validator(mode="after")
    def check_columns(self):
        order, hidden = set(self.order), set(self.hidden)
        if len(order) != len(self.order) or len(hidden) != len(self.hidden):
            raise ValueError("Duplicate columns")
        if not hidden <= order or (order and not order - hidden):
            raise ValueError("Keep at least one visible column")
        if self.sort_by and self.sort_by not in order - hidden:
            raise ValueError("Choose a visible sort column")
        return self


@router.put("/{module}")
def save_view(module: str, view: TableView, user: User = Depends(get_current_user_from_token),
              db: Session = Depends(get_db)):
    if module not in PERMISSIONS:
        raise HTTPException(404, "Unknown table")
    require_user_permission(user, PERMISSIONS[module], db)
    settings = view.model_dump() if view.order else {}
    row = db.get(PersonalTableView, (user.id, module))
    if settings:
        if not row:
            row = PersonalTableView(user_id=user.id, module=module)
            db.add(row)
        row.settings = settings
    elif row:
        db.delete(row)
    create_audit_log(
        db=db, current_user=user, module_name="Personal table views",
        action="Save view" if settings else "Reset view", entity_type="PersonalTableView",
        entity_id=user.id, entity_label=module, request_path=f"/me/table-views/{module}",
        details={"module": module, "sort_by": view.sort_by, "hidden_count": len(view.hidden)},
    )
    db.commit()
    return settings
