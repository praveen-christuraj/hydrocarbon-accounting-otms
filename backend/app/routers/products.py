"""Product master (Configurations).

Every place where a user enters a product now offers this master as a dropdown,
so the text stored on operational tickets stays consistent. The master is
global (like the Company Report Profile master): a product created once is
available to every location and every module.

Permissions
-----------
* ``View Product`` / ``Create Product`` / ``Edit Product`` / ``Delete Product``
  gate the master CRUD.
* ``GET /products/options`` requires only a valid login so read-only operators
  can populate a product dropdown in an entry/filter form — the same explicit,
  narrowly scoped exception already used by the print-profile options endpoint.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user_from_token
from app.dependencies.permissions import require_user_permission
from app.models import (
    MovementMapping,
    OperationTransaction,
    Product,
    TankStockLedger,
    User,
    VesselStockLedger,
)
from app.schemas import ProductCreate, ProductDefaultUpdate, ProductResponse, ProductUpdate
from app.services.audit_service import create_audit_log
from app.utils.helpers import clean_optional_text, normalize_code

router = APIRouter(prefix="/products", tags=["Product Master"])

VALID_STATUSES = ("Active", "Inactive")


def build_product_response(product: Product) -> dict:
    return {
        "id": product.id,
        "product_code": product.product_code,
        "product_name": product.product_name,
        "product_category": product.product_category,
        "base_unit": product.base_unit,
        "default_density_kg_m3": product.default_density_kg_m3,
        "display_order": product.display_order,
        "description": product.description,
        "status": product.status,
        "is_default": bool(getattr(product, "is_default", False)),
        "created_by": product.created_by,
        "updated_by": product.updated_by,
        "created_at": product.created_at,
        "updated_at": product.updated_at,
    }


def _find_duplicate(
    db: Session,
    field: str,
    value: str,
    *,
    exclude_id: int | None = None,
) -> Product | None:
    column = Product.product_code if field == "product_code" else Product.product_name
    query = db.query(Product).filter(func.lower(func.trim(column)) == value.strip().casefold())
    if exclude_id is not None:
        query = query.filter(Product.id != exclude_id)
    return query.first()


def _validate(db: Session, *, product_code: str, product_name: str, status: str, product_id: int | None = None):
    if not product_code:
        raise HTTPException(status_code=400, detail="Product Code is required")
    if not product_name:
        raise HTTPException(status_code=400, detail="Product Name is required")
    if status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail="Status must be Active or Inactive")
    if _find_duplicate(db, "product_code", product_code, exclude_id=product_id):
        raise HTTPException(status_code=409, detail="A product with this code already exists")
    if _find_duplicate(db, "product_name", product_name, exclude_id=product_id):
        raise HTTPException(status_code=409, detail="A product with this name already exists")


@router.get("", response_model=list[ProductResponse])
def list_products(
    status: str | None = None,
    search_text: str | None = None,
    product_category: str | None = None,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "View Product", db)
    query = db.query(Product)
    if status:
        query = query.filter(Product.status.ilike(status.strip()))
    if product_category:
        query = query.filter(Product.product_category.ilike(product_category.strip()))
    if search_text:
        like = f"%{search_text.strip()}%"
        query = query.filter(
            Product.product_code.ilike(like)
            | Product.product_name.ilike(like)
            | Product.product_category.ilike(like)
        )
    rows = query.order_by(Product.display_order.asc(), Product.product_name.asc()).all()
    return [build_product_response(row) for row in rows]


@router.get("/options")
def list_product_options(
    include_inactive: bool = Query(default=False),
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    """Dropdown options for every product input (entry, filters, reports).

    Login-only by design: an operator who may capture or filter a ticket does not
    need the master CRUD permission, and the response contains only active
    product identity fields.
    """
    query = db.query(Product)
    if not include_inactive:
        query = query.filter(Product.status == "Active")
    rows = query.order_by(Product.display_order.asc(), Product.product_name.asc()).all()
    return [
        {
            "id": row.id,
            "product_code": row.product_code,
            "product_name": row.product_name,
            "product_category": row.product_category,
            "base_unit": row.base_unit,
            "default_density_kg_m3": row.default_density_kg_m3,
            "status": row.status,
            "is_default": bool(getattr(row, "is_default", False)),
        }
        for row in rows
    ]


@router.post("/{product_id}/default", response_model=ProductResponse)
def set_default_product(
    product_id: int,
    payload: ProductDefaultUpdate,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    """Mark (or unmark) a product as the application-wide default product.

    Exactly one Active product holds the flag at a time. Entry pages preload
    it into the Product field of a brand-new form; the user can still change
    it before saving. Requires ``Edit Product``.
    """
    require_user_permission(current_user, "Edit Product", db)
    row = db.query(Product).filter(Product.id == product_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Product not found")

    want_default = bool(payload.is_default)
    if want_default and str(row.status or "").strip().lower() != "active":
        raise HTTPException(
            status_code=400,
            detail="Only an Active product can be set as the default product",
        )

    before = build_product_response(row)
    if want_default:
        # Single-default invariant: clear the flag everywhere else first.
        db.query(Product).filter(
            Product.is_default.is_(True), Product.id != row.id
        ).update(
            {
                "is_default": False,
                "updated_by": getattr(current_user, "username", None),
            },
            synchronize_session=False,
        )
    row.is_default = want_default
    row.updated_by = getattr(current_user, "username", None)

    create_audit_log(
        db=db,
        module_name="Product Master",
        action="Set Default Product" if want_default else "Clear Default Product",
        current_user=current_user,
        entity_type="Product",
        entity_id=row.id,
        entity_label=f"{row.product_code} · {row.product_name}",
        request_path=f"/products/{product_id}/default",
        details={"before": before, "after": build_product_response(row)},
    )
    db.commit()
    db.refresh(row)
    return build_product_response(row)


@router.post("", response_model=ProductResponse)
def create_product(
    payload: ProductCreate,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Create Product", db)

    product_code = normalize_code(payload.product_code)
    product_name = clean_optional_text(payload.product_name) or ""
    _validate(db, product_code=product_code, product_name=product_name, status=payload.status)

    row = Product(
        product_code=product_code,
        product_name=product_name,
        product_category=clean_optional_text(payload.product_category) or "Hydrocarbon",
        base_unit=normalize_code(payload.base_unit) or "BBL",
        default_density_kg_m3=payload.default_density_kg_m3,
        display_order=payload.display_order,
        description=clean_optional_text(payload.description),
        status=payload.status,
        created_by=getattr(current_user, "username", None),
        updated_by=getattr(current_user, "username", None),
    )
    db.add(row)
    db.flush()
    create_audit_log(
        db=db,
        module_name="Product Master",
        action="Create Product",
        current_user=current_user,
        entity_type="Product",
        entity_id=row.id,
        entity_label=f"{row.product_code} · {row.product_name}",
        request_path="/products",
        details=build_product_response(row),
    )
    db.commit()
    db.refresh(row)
    return build_product_response(row)


@router.put("/{product_id}", response_model=ProductResponse)
def update_product(
    product_id: int,
    payload: ProductUpdate,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Edit Product", db)
    row = db.query(Product).filter(Product.id == product_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Product not found")

    changes = payload.model_dump(exclude_unset=True)
    before = build_product_response(row)
    product_code = normalize_code(changes.get("product_code", row.product_code))
    product_name = clean_optional_text(changes.get("product_name", row.product_name)) or row.product_name
    status = changes.get("status", row.status)
    _validate(db, product_code=product_code, product_name=product_name, status=status, product_id=row.id)

    row.product_code = product_code
    row.product_name = product_name
    if "product_category" in changes:
        row.product_category = clean_optional_text(changes["product_category"]) or row.product_category
    if "base_unit" in changes:
        row.base_unit = normalize_code(changes["base_unit"]) or row.base_unit
    if "default_density_kg_m3" in changes:
        row.default_density_kg_m3 = changes["default_density_kg_m3"]
    if "display_order" in changes:
        row.display_order = changes["display_order"]
    if "description" in changes:
        row.description = clean_optional_text(changes["description"])
    row.status = status
    row.updated_by = getattr(current_user, "username", None)

    create_audit_log(
        db=db,
        module_name="Product Master",
        action="Edit Product",
        current_user=current_user,
        entity_type="Product",
        entity_id=row.id,
        entity_label=f"{row.product_code} · {row.product_name}",
        request_path=f"/products/{product_id}",
        details={"before": before, "after": build_product_response(row)},
    )
    db.commit()
    db.refresh(row)
    return build_product_response(row)


def _reference_counts(db: Session, product_name: str) -> dict:
    name = product_name.strip()
    return {
        "operation_transactions": db.query(OperationTransaction.id)
        .filter(func.lower(func.trim(OperationTransaction.product_name)) == name.casefold())
        .count(),
        "tank_stock_ledger": db.query(TankStockLedger.id)
        .filter(func.lower(func.trim(TankStockLedger.product_name)) == name.casefold())
        .count(),
        "vessel_stock_ledger": db.query(VesselStockLedger.id)
        .filter(func.lower(func.trim(VesselStockLedger.product_name)) == name.casefold())
        .count(),
        "movement_mappings": db.query(MovementMapping.id)
        .filter(func.lower(func.trim(MovementMapping.product_name)) == name.casefold())
        .count(),
    }


@router.delete("/{product_id}")
def delete_product(
    product_id: int,
    current_user: User = Depends(get_current_user_from_token),
    db: Session = Depends(get_db),
):
    require_user_permission(current_user, "Delete Product", db)
    row = db.query(Product).filter(Product.id == product_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Product not found")

    references = _reference_counts(db, row.product_name)
    if any(references.values()):
        raise HTTPException(
            status_code=409,
            detail=(
                "This product is used by existing operational records and cannot be deleted. "
                "Set its status to Inactive instead. References: "
                + ", ".join(f"{key}={value}" for key, value in references.items() if value)
            ),
        )

    snapshot = build_product_response(row)
    create_audit_log(
        db=db,
        module_name="Product Master",
        action="Delete Product",
        current_user=current_user,
        entity_type="Product",
        entity_id=row.id,
        entity_label=f"{row.product_code} · {row.product_name}",
        request_path=f"/products/{product_id}",
        details=snapshot,
    )
    db.delete(row)
    db.commit()
    return {"message": "Product deleted successfully"}
