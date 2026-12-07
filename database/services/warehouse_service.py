# database/services/warehouse_service.py
"""
Transactional service layer for Independent Warehouse & Custody Management.

Core invariants enforced on every call:
1. Completely isolated from Purchases, Sales, Payments, Advances, and Drawer.
2. Quantity-only: zero price, cost, or currency fields.
3. Strict ownership separation per (owner_id, item_id, unit).
4. Never allows releasing, borrowing, or transferring more than an owner's available quantity.
5. Company Borrow deducts from the owner's available stock and opens a WarehouseBorrow
   obligation WITHOUT touching Company Stock (Option A).
6. Partial and full Borrow Returns restore stock to the lending owner and decrement the
   borrow obligation WITHOUT touching Company Stock; a borrow closes ONLY at 0 outstanding.
7. Immutable movement ledger: no hard deletes; corrections are Admin-only `void_reversal` entries.
"""
from __future__ import annotations

import csv
import html
import uuid
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, select

from database.models.party import Party
from database.models.user import User
from database.models.warehouse import (
    DEFAULT_CATEGORIES,
    DEFAULT_UNITS,
    OWNER_TYPE_LABELS,
    OWNER_TYPES,
    TXN_TYPE_LABELS,
    WarehouseBalance,
    WarehouseBorrow,
    WarehouseItem,
    WarehouseMovement,
    WarehouseOwner,
)
from database.services.audit_service import AuditService
from database.session import get_session
from shared.auth.permissions import require_admin, require_warehouse
from shared.auth.session import get_session as get_user_session

_ZERO = Decimal("0.000")
_QUANT = Decimal("0.001")


def _dec(val: Any, field_name: str = "Quantity") -> Decimal:
    try:
        d = Decimal(str(val).strip())
    except (InvalidOperation, ValueError, TypeError, AttributeError):
        raise ValueError(f"{field_name} must be a valid number.")
    if d.is_nan() or d.is_infinite():
        raise ValueError(f"{field_name} must be a finite number.")
    return d.quantize(_QUANT, rounding=ROUND_HALF_UP)


def fmt_qty(val: Any) -> str:
    """Format Decimal quantity cleanly: 100.000 -> '100', 12.500 -> '12.5', 2.250 -> '2.25'."""
    try:
        d = Decimal(str(val or 0)).quantize(_QUANT, rounding=ROUND_HALF_UP)
    except Exception:
        return "0"
    norm = d.normalize()
    s = format(norm, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _actor_user_id(explicit_user_id: Optional[int] = None) -> int:
    if explicit_user_id and int(explicit_user_id) > 0:
        return int(explicit_user_id)
    sess = get_user_session()
    if sess and getattr(sess, "user_id", None):
        return int(sess.user_id)
    return 1


def _next_code(session, model_cls, col, prefix: str, ref_date: date) -> str:
    """Generate sequential human-readable code like WH-2026-0001 or BRW-2026-0001."""
    yr = ref_date.year
    like_pat = f"{prefix}-{yr}-%"
    max_code = session.execute(
        select(func.max(col)).where(col.like(like_pat))
    ).scalar()
    seq = 1
    if max_code:
        try:
            seq = int(str(max_code).rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}-{yr}-{seq:04d}"


def _lock_or_create_balance(session, owner_id: int, item_id: int, unit: str) -> WarehouseBalance:
    stmt = select(WarehouseBalance).where(
        WarehouseBalance.owner_id == owner_id,
        WarehouseBalance.item_id == item_id,
        WarehouseBalance.unit == unit,
    )
    # Use row-level lock on engines that support it (MySQL/Postgres); SQLite ignores silently via try.
    try:
        bal = session.execute(stmt.with_for_update()).scalar_one_or_none()
    except Exception:
        bal = session.execute(stmt).scalar_one_or_none()
    if bal is None:
        bal = WarehouseBalance(
            owner_id=owner_id,
            item_id=item_id,
            unit=unit,
            available_qty=_ZERO,
        )
        session.add(bal)
        session.flush()
    return bal


def _user_map(session) -> Dict[int, str]:
    rows = session.execute(select(User.id, User.username)).all()
    return {int(uid): str(uname) for uid, uname in rows}


def _clean_unit(unit: str) -> str:
    u = " ".join((unit or "").strip().split())
    if not u:
        raise ValueError("Unit is required (e.g., Bags, Kg, Ton).")
    return u[:30]


def _clean_date(d: Optional[date]) -> date:
    if d is None:
        return date.today()
    if isinstance(d, datetime):
        return d.date()
    return d


class WarehouseService:
    """Independent Warehouse & Custody Management operations (quantity-only)."""

    # ------------------------------------------------------------------
    # Bootstrap & Reference Data
    # ------------------------------------------------------------------
    @staticmethod
    @require_warehouse
    def ensure_default_company_owner(user_id: Optional[int] = None) -> int:
        """Ensure a default 'Company Stock' custody owner exists. Safe to call repeatedly."""
        uid = _actor_user_id(user_id)
        with get_session() as s:
            existing = s.execute(
                select(WarehouseOwner)
                .where(WarehouseOwner.owner_type == "company", WarehouseOwner.is_archived.is_(False))
                .order_by(WarehouseOwner.id.asc())
                .limit(1)
            ).scalar_one_or_none()
            if existing:
                return int(existing.id)
            owner = WarehouseOwner(
                owner_type="company",
                name="Company Stock",
                notes="Default custody account for company-owned warehouse goods.",
                created_by_user_id=uid,
            )
            s.add(owner)
            s.commit()
            return int(owner.id)

    @staticmethod
    @require_warehouse
    def list_importable_contacts(search: str = "") -> List[Dict[str, str]]:
        """
        Read-only convenience helper to copy plain name/phone/address from existing
        Customers/Suppliers when registering a new Warehouse Owner (zero FK link).
        """
        q = (search or "").strip().lower()
        with get_session() as s:
            stmt = select(Party).order_by(Party.display_name.asc())
            rows = s.execute(stmt).scalars().all()
            out: List[Dict[str, str]] = []
            for p in rows:
                if (getattr(p, "party_type", "") or "").lower() == "walkin":
                    continue
                name = (getattr(p, "display_name", "") or "").strip()
                phone = (getattr(p, "phone", "") or "").strip()
                addr = (getattr(p, "address", "") or "").strip()
                if not name:
                    continue
                if q and q not in name.lower() and q not in phone.lower():
                    continue
                ptype = (getattr(p, "party_type", "") or "").lower()
                if getattr(p, "is_supplier", False) and not getattr(p, "is_customer", False):
                    suggested = "fertilizer_dealer"
                else:
                    suggested = "farmer"
                out.append({
                    "name": name,
                    "phone": phone,
                    "address": addr,
                    "source_type": ptype or "party",
                    "suggested_owner_type": suggested,
                })
            return out

    # ------------------------------------------------------------------
    # Owners
    # ------------------------------------------------------------------
    @staticmethod
    @require_warehouse
    def create_owner(
        *,
        owner_type: str,
        name: str,
        phone: str = "",
        address: str = "",
        notes: str = "",
        user_id: Optional[int] = None,
    ) -> int:
        otype = (owner_type or "").strip().lower()
        if otype not in OWNER_TYPES:
            raise ValueError(f"Invalid owner type. Must be one of: {', '.join(OWNER_TYPES)}.")
        clean_name = " ".join((name or "").strip().split())
        if len(clean_name) < 2:
            raise ValueError("Owner name must be at least 2 characters.")
        uid = _actor_user_id(user_id)
        with get_session() as s:
            dup = s.execute(
                select(WarehouseOwner.id).where(
                    func.lower(WarehouseOwner.name) == clean_name.lower(),
                    WarehouseOwner.owner_type == otype,
                    WarehouseOwner.is_archived.is_(False),
                )
            ).first()
            if dup:
                raise ValueError(f"An active {OWNER_TYPE_LABELS[otype]} owner named '{clean_name}' already exists.")
            owner = WarehouseOwner(
                owner_type=otype,
                name=clean_name[:160],
                phone=(phone or "").strip()[:40] or None,
                address=(address or "").strip()[:255] or None,
                notes=(notes or "").strip() or None,
                created_by_user_id=uid,
            )
            s.add(owner)
            s.flush()
            AuditService.record(
                "warehouse.owner_create", "warehouse_owner", int(owner.id),
                f"Added warehouse owner {clean_name!r} ({OWNER_TYPE_LABELS[otype]})",
                {"owner_type": otype}, session=s,
            )
            s.commit()
            return int(owner.id)

    @staticmethod
    @require_warehouse
    def update_owner(
        owner_id: int,
        *,
        owner_type: Optional[str] = None,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        address: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> None:
        with get_session() as s:
            owner = s.get(WarehouseOwner, int(owner_id))
            if not owner:
                raise ValueError("Warehouse owner not found.")
            if owner_type is not None:
                otype = owner_type.strip().lower()
                if otype not in OWNER_TYPES:
                    raise ValueError("Invalid owner type.")
                owner.owner_type = otype
            if name is not None:
                clean_name = " ".join(name.strip().split())
                if len(clean_name) < 2:
                    raise ValueError("Owner name must be at least 2 characters.")
                owner.name = clean_name[:160]
            if phone is not None:
                owner.phone = phone.strip()[:40] or None
            if address is not None:
                owner.address = address.strip()[:255] or None
            if notes is not None:
                owner.notes = notes.strip() or None
            owner.updated_at = datetime.utcnow()
            AuditService.record(
                "warehouse.owner_update", "warehouse_owner", int(owner.id),
                f"Updated warehouse owner {owner.name!r}", session=s,
            )
            s.commit()

    @staticmethod
    @require_admin
    def archive_owner(owner_id: int, archived: bool = True) -> None:
        with get_session() as s:
            owner = s.get(WarehouseOwner, int(owner_id))
            if not owner:
                raise ValueError("Warehouse owner not found.")
            if archived:
                rem = s.execute(
                    select(func.sum(WarehouseBalance.available_qty)).where(
                        WarehouseBalance.owner_id == owner.id,
                        WarehouseBalance.available_qty > 0,
                    )
                ).scalar() or _ZERO
                if Decimal(str(rem)) > _ZERO:
                    raise ValueError("Cannot archive an owner who still has available stock in the warehouse.")
                open_brw = s.execute(
                    select(func.count(WarehouseBorrow.id)).where(
                        WarehouseBorrow.owner_id == owner.id,
                        WarehouseBorrow.is_voided.is_(False),
                        WarehouseBorrow.status != "closed",
                    )
                ).scalar() or 0
                if open_brw > 0:
                    raise ValueError("Cannot archive an owner with unreturned company borrow obligations.")
            owner.is_archived = bool(archived)
            owner.updated_at = datetime.utcnow()
            AuditService.record(
                "warehouse.owner_archive" if archived else "warehouse.owner_restore",
                "warehouse_owner", int(owner.id),
                f"{'Archived' if archived else 'Restored'} warehouse owner {owner.name!r}",
                session=s,
            )
            s.commit()

    @staticmethod
    @require_admin
    def delete_owner(owner_id: int, reason: str = "") -> Dict[str, Any]:
        """
        Admin-only customer/owner deletion in Warehouse & Custody.
        - Refuses deleting the Company Stock account.
        - Refuses deleting if available stock > 0 or unreturned borrows exist.
        - If the owner has zero historical movements/borrows, hard-deletes the owner
          and any 0-qty balance rows.
        - If historical movements/borrows exist (immutable custody ledger), archives
          (soft-deletes) the owner so history remains intact while removing them from
          active lists.
        Always writes an AuditLog entry so Admin can see who deleted what.
        """
        clean_reason = (reason or "").strip()[:255]
        with get_session() as s:
            owner = s.get(WarehouseOwner, int(owner_id))
            if not owner:
                raise ValueError("Warehouse owner not found.")
            if owner.owner_type == "company":
                raise ValueError("Cannot delete the default Company Stock account.")

            rem = s.execute(
                select(func.sum(WarehouseBalance.available_qty)).where(
                    WarehouseBalance.owner_id == owner.id,
                    WarehouseBalance.available_qty > 0,
                )
            ).scalar() or _ZERO
            if Decimal(str(rem)) > _ZERO:
                raise ValueError(
                    f"Cannot delete '{owner.name}' because they still have available stock "
                    f"({fmt_qty(rem)}) in the warehouse. Release or transfer all stock first."
                )

            open_brw = s.execute(
                select(func.count(WarehouseBorrow.id)).where(
                    WarehouseBorrow.owner_id == owner.id,
                    WarehouseBorrow.is_voided.is_(False),
                    WarehouseBorrow.status != "closed",
                )
            ).scalar() or 0
            if open_brw > 0:
                raise ValueError(
                    f"Cannot delete '{owner.name}' because there are {open_brw} unreturned "
                    f"company borrow obligation(s). Close or void them first."
                )

            has_moves = (s.execute(
                select(func.count(WarehouseMovement.id)).where(
                    or_(
                        WarehouseMovement.owner_id == owner.id,
                        WarehouseMovement.counterparty_owner_id == owner.id,
                    )
                )
            ).scalar() or 0) > 0
            has_borrows = (s.execute(
                select(func.count(WarehouseBorrow.id)).where(
                    WarehouseBorrow.owner_id == owner.id
                )
            ).scalar() or 0) > 0

            owner_name = owner.name
            owner_type = owner.owner_type
            oid = int(owner.id)

            if not has_moves and not has_borrows:
                s.query(WarehouseBalance).filter(
                    WarehouseBalance.owner_id == oid
                ).delete(synchronize_session=False)
                s.delete(owner)
                mode = "hard"
                summary = f"Deleted warehouse owner {owner_name!r} ({OWNER_TYPE_LABELS.get(owner_type, owner_type)})"
            else:
                owner.is_archived = True
                owner.updated_at = datetime.utcnow()
                mode = "archived"
                summary = (
                    f"Removed warehouse owner {owner_name!r} from active list "
                    f"(archived to preserve custody ledger history)"
                )
            if clean_reason:
                summary = f"{summary}: {clean_reason}"

            AuditService.record(
                "warehouse.owner_delete",
                "warehouse_owner",
                oid,
                summary,
                {"owner_name": owner_name, "owner_type": owner_type, "mode": mode, "reason": clean_reason},
                session=s,
            )
            s.commit()
            return {"ok": True, "owner_id": oid, "owner_name": owner_name, "mode": mode}

    @staticmethod
    @require_admin
    def list_audit_logs(
        limit: int = 300,
        username: str = "",
        action: str = "",
        search: str = "",
    ) -> List[Dict[str, Any]]:
        """Admin-only Warehouse Audit Log showing who did what (Cashier, Warehouse, Admin)."""
        from database.models.audit_log import AuditLog
        import json

        action_labels = {
            "warehouse.owner_create": "Add Owner",
            "warehouse.owner_update": "Edit Owner",
            "warehouse.owner_archive": "Archive Owner",
            "warehouse.owner_restore": "Restore Owner",
            "warehouse.owner_delete": "Delete Owner",
            "warehouse.item_create": "Add Product",
            "warehouse.item_update": "Edit Product",
            "warehouse.item_archive": "Archive Product",
            "warehouse.item_restore": "Restore Product",
            "warehouse.receive": "Receive Stock",
            "warehouse.release": "Release Stock",
            "warehouse.borrow": "Company Borrow",
            "warehouse.return_borrow": "Return Borrow",
            "warehouse.transfer": "Transfer Stock",
            "warehouse.void": "Admin Void / Reversal",
        }
        q_user = (username or "").strip().lower()
        q_act = (action or "").strip().lower()
        q_txt = (search or "").strip().lower()

        with get_session() as s:
            q = s.query(AuditLog).filter(AuditLog.action.like("warehouse.%"))
            if q_act and q_act != "all":
                q = q.filter(AuditLog.action == q_act)
            rows = q.order_by(AuditLog.id.desc()).limit(max(1, min(int(limit), 2000))).all()
            out: List[Dict[str, Any]] = []
            for r in rows:
                uname = str(r.username or "system")
                role = str(r.role or "-")
                summary = str(r.summary or "")
                if q_user and q_user not in uname.lower():
                    continue
                if q_txt and (
                    q_txt not in uname.lower()
                    and q_txt not in role.lower()
                    and q_txt not in str(r.action or "").lower()
                    and q_txt not in summary.lower()
                ):
                    continue
                when_str = r.created_at.strftime("%Y-%m-%d %H:%M:%S") if r.created_at else "-"
                details = None
                if r.details:
                    try:
                        details = json.loads(r.details)
                    except Exception:
                        details = r.details
                out.append({
                    "id": int(r.id),
                    "when": r.created_at,
                    "when_str": when_str,
                    "user_id": r.user_id,
                    "username": uname,
                    "role": role,
                    "action": str(r.action or ""),
                    "action_label": action_labels.get(str(r.action or ""), str(r.action or "")),
                    "entity_type": str(r.entity_type or ""),
                    "entity_id": r.entity_id,
                    "summary": summary,
                    "details": details,
                })
            return out

    @staticmethod
    @require_warehouse
    def list_owners(
        owner_type: Optional[str] = None,
        search: str = "",
        include_archived: bool = False,
    ) -> List[Dict[str, Any]]:
        q = (search or "").strip().lower()
        with get_session() as s:
            stmt = select(WarehouseOwner).order_by(WarehouseOwner.owner_type.asc(), WarehouseOwner.name.asc())
            if owner_type and owner_type != "all":
                stmt = stmt.where(WarehouseOwner.owner_type == owner_type.strip().lower())
            if not include_archived:
                stmt = stmt.where(WarehouseOwner.is_archived.is_(False))
            owners = s.execute(stmt).scalars().all()

            bals = s.execute(
                select(WarehouseBalance).where(WarehouseBalance.available_qty > 0)
            ).scalars().all()
            bal_by_owner: Dict[int, Dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: _ZERO))
            lines_by_owner: Dict[int, int] = defaultdict(int)
            for b in bals:
                bal_by_owner[int(b.owner_id)][str(b.unit)] += Decimal(str(b.available_qty or 0))
                lines_by_owner[int(b.owner_id)] += 1

            borrows = s.execute(
                select(WarehouseBorrow).where(
                    WarehouseBorrow.is_voided.is_(False),
                    WarehouseBorrow.status != "closed",
                )
            ).scalars().all()
            owed_by_owner: Dict[int, Dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: _ZERO))
            for br in borrows:
                out_q = Decimal(str(br.original_qty or 0)) - Decimal(str(br.returned_qty or 0))
                if out_q > _ZERO:
                    owed_by_owner[int(br.owner_id)][str(br.unit)] += out_q

            out: List[Dict[str, Any]] = []
            for o in owners:
                if q and q not in o.name.lower() and q not in (o.phone or "").lower():
                    continue
                oid = int(o.id)
                avail_summary = ", ".join(
                    f"{fmt_qty(qty)} {u}" for u, qty in sorted(bal_by_owner[oid].items()) if qty > _ZERO
                ) or "0"
                owed_summary = ", ".join(
                    f"{fmt_qty(qty)} {u}" for u, qty in sorted(owed_by_owner[oid].items()) if qty > _ZERO
                ) or "0"
                out.append({
                    "id": oid,
                    "owner_type": o.owner_type,
                    "owner_type_label": OWNER_TYPE_LABELS.get(o.owner_type, o.owner_type),
                    "name": o.name,
                    "phone": o.phone or "",
                    "address": o.address or "",
                    "notes": o.notes or "",
                    "is_archived": bool(o.is_archived),
                    "product_lines": lines_by_owner[oid],
                    "available_summary": avail_summary,
                    "outstanding_borrow_summary": owed_summary,
                })
            return out

    # ------------------------------------------------------------------
    # Items Catalog
    # ------------------------------------------------------------------
    @staticmethod
    @require_warehouse
    def create_item(
        *,
        name: str,
        category: str = "General",
        default_unit: str = "Bags",
        notes: str = "",
        user_id: Optional[int] = None,
    ) -> int:
        clean_name = " ".join((name or "").strip().split())
        if len(clean_name) < 2:
            raise ValueError("Product name must be at least 2 characters.")
        cat = " ".join((category or "General").strip().split()) or "General"
        unit = _clean_unit(default_unit or "Bags")
        uid = _actor_user_id(user_id)
        with get_session() as s:
            dup = s.execute(
                select(WarehouseItem.id).where(func.lower(WarehouseItem.name) == clean_name.lower())
            ).first()
            if dup:
                raise ValueError(f"Warehouse product '{clean_name}' already exists.")
            item = WarehouseItem(
                name=clean_name[:160],
                category=cat[:80],
                default_unit=unit,
                notes=(notes or "").strip() or None,
                created_by_user_id=uid,
            )
            s.add(item)
            s.flush()
            AuditService.record(
                "warehouse.item_create", "warehouse_item", int(item.id),
                f"Added warehouse product {clean_name!r} ({cat}, {unit})", session=s,
            )
            s.commit()
            return int(item.id)

    @staticmethod
    @require_warehouse
    def update_item(
        item_id: int,
        *,
        name: Optional[str] = None,
        category: Optional[str] = None,
        default_unit: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> None:
        with get_session() as s:
            item = s.get(WarehouseItem, int(item_id))
            if not item:
                raise ValueError("Warehouse product not found.")
            if name is not None:
                clean_name = " ".join(name.strip().split())
                if len(clean_name) < 2:
                    raise ValueError("Product name must be at least 2 characters.")
                dup = s.execute(
                    select(WarehouseItem.id).where(
                        func.lower(WarehouseItem.name) == clean_name.lower(),
                        WarehouseItem.id != item.id,
                    )
                ).first()
                if dup:
                    raise ValueError(f"Warehouse product '{clean_name}' already exists.")
                item.name = clean_name[:160]
            if category is not None:
                item.category = (" ".join(category.strip().split()) or "General")[:80]
            if default_unit is not None:
                item.default_unit = _clean_unit(default_unit)
            if notes is not None:
                item.notes = notes.strip() or None
            item.updated_at = datetime.utcnow()
            s.commit()

    @staticmethod
    @require_admin
    def archive_item(item_id: int, archived: bool = True) -> None:
        with get_session() as s:
            item = s.get(WarehouseItem, int(item_id))
            if not item:
                raise ValueError("Warehouse product not found.")
            if archived:
                rem = s.execute(
                    select(func.sum(WarehouseBalance.available_qty)).where(
                        WarehouseBalance.item_id == item.id,
                        WarehouseBalance.available_qty > 0,
                    )
                ).scalar() or _ZERO
                if Decimal(str(rem)) > _ZERO:
                    raise ValueError("Cannot archive a product that still has stock in the warehouse.")
                open_brw = s.execute(
                    select(func.count(WarehouseBorrow.id)).where(
                        WarehouseBorrow.item_id == item.id,
                        WarehouseBorrow.is_voided.is_(False),
                        WarehouseBorrow.status != "closed",
                    )
                ).scalar() or 0
                if open_brw > 0:
                    raise ValueError("Cannot archive a product with open borrow records.")
            item.is_archived = bool(archived)
            item.updated_at = datetime.utcnow()
            s.commit()

    @staticmethod
    @require_warehouse
    def list_items(
        category: Optional[str] = None,
        search: str = "",
        include_archived: bool = False,
    ) -> List[Dict[str, Any]]:
        q = (search or "").strip().lower()
        with get_session() as s:
            stmt = select(WarehouseItem).order_by(WarehouseItem.name.asc())
            if category and category != "all":
                stmt = stmt.where(WarehouseItem.category == category.strip())
            if not include_archived:
                stmt = stmt.where(WarehouseItem.is_archived.is_(False))
            items = s.execute(stmt).scalars().all()

            bals = s.execute(
                select(WarehouseBalance).where(WarehouseBalance.available_qty > 0)
            ).scalars().all()
            qty_by_item: Dict[int, Dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: _ZERO))
            owners_by_item: Dict[int, set] = defaultdict(set)
            for b in bals:
                qty_by_item[int(b.item_id)][str(b.unit)] += Decimal(str(b.available_qty or 0))
                owners_by_item[int(b.item_id)].add(int(b.owner_id))

            out: List[Dict[str, Any]] = []
            for it in items:
                if q and q not in it.name.lower() and q not in (it.category or "").lower():
                    continue
                iid = int(it.id)
                total_summary = ", ".join(
                    f"{fmt_qty(qty)} {u}" for u, qty in sorted(qty_by_item[iid].items()) if qty > _ZERO
                ) or "0"
                out.append({
                    "id": iid,
                    "name": it.name,
                    "category": it.category,
                    "default_unit": it.default_unit,
                    "notes": it.notes or "",
                    "is_archived": bool(it.is_archived),
                    "owner_count": len(owners_by_item[iid]),
                    "total_stock_summary": total_summary,
                })
            return out

    @staticmethod
    @require_warehouse
    def list_categories() -> List[str]:
        with get_session() as s:
            cats = set(DEFAULT_CATEGORIES)
            rows = s.execute(select(WarehouseItem.category).distinct()).scalars().all()
            for c in rows:
                if c and str(c).strip():
                    cats.add(str(c).strip())
            return sorted(cats)

    # ------------------------------------------------------------------
    # Core Stock Operations
    # ------------------------------------------------------------------
    @staticmethod
    @require_warehouse
    def receive_product(
        *,
        owner_id: int,
        item_id: int,
        quantity: Any,
        unit: str,
        txn_date: Optional[date] = None,
        person_name: str = "",
        bay_location: str = "",
        notes: str = "",
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Receive goods into warehouse under an explicit owner's custody account."""
        qty = _dec(quantity, "Quantity")
        if qty <= _ZERO:
            raise ValueError("Quantity received must be greater than zero.")
        clean_unit = _clean_unit(unit)
        dt = _clean_date(txn_date)
        uid = _actor_user_id(user_id)

        with get_session() as s:
            owner = s.get(WarehouseOwner, int(owner_id))
            if not owner or owner.is_archived:
                raise ValueError("Selected product owner is not found or is archived.")
            item = s.get(WarehouseItem, int(item_id))
            if not item or item.is_archived:
                raise ValueError("Selected product is not found or is archived.")

            bal = _lock_or_create_balance(s, owner.id, item.id, clean_unit)
            new_qty = Decimal(str(bal.available_qty or 0)) + qty
            bal.available_qty = new_qty
            bal.updated_at = datetime.utcnow()

            code = _next_code(s, WarehouseMovement, WarehouseMovement.txn_code, "WH", dt)
            mv = WarehouseMovement(
                txn_code=code,
                txn_date=dt,
                txn_type="receive",
                owner_id=owner.id,
                item_id=item.id,
                unit=clean_unit,
                quantity=qty,
                signed_delta=qty,
                balance_after=new_qty,
                bay_location=(bay_location or "").strip()[:120] or None,
                person_name=(person_name or "").strip()[:120] or None,
                purpose="Stock Received",
                notes=(notes or "").strip() or None,
                recorded_by_user_id=uid,
            )
            s.add(mv)
            s.flush()
            AuditService.record(
                "warehouse.receive", "warehouse_movement", int(mv.id),
                f"{code}: Received {fmt_qty(qty)} {clean_unit} of {item.name} for {owner.name}",
                {"owner_id": owner.id, "item_id": item.id, "qty": str(qty), "unit": clean_unit},
                session=s,
            )
            s.commit()
            return {"movement_id": int(mv.id), "txn_code": code, "balance_after": new_qty}

    @staticmethod
    @require_warehouse
    def release_product(
        *,
        owner_id: int,
        item_id: int,
        quantity: Any,
        unit: str,
        txn_date: Optional[date] = None,
        person_name: str = "",
        purpose: str = "Owner Collection",
        notes: str = "",
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Release part or all of an owner's own stock. Strictly prevents overdraft."""
        qty = _dec(quantity, "Quantity Released")
        if qty <= _ZERO:
            raise ValueError("Quantity released must be greater than zero.")
        clean_unit = _clean_unit(unit)
        dt = _clean_date(txn_date)
        uid = _actor_user_id(user_id)

        with get_session() as s:
            owner = s.get(WarehouseOwner, int(owner_id))
            if not owner:
                raise ValueError("Product owner not found.")
            item = s.get(WarehouseItem, int(item_id))
            if not item:
                raise ValueError("Product not found.")

            bal = _lock_or_create_balance(s, owner.id, item.id, clean_unit)
            avail = Decimal(str(bal.available_qty or 0))
            if qty > avail:
                raise ValueError(
                    f"Cannot release {fmt_qty(qty)} {clean_unit}: {owner.name} only has "
                    f"{fmt_qty(avail)} {clean_unit} of {item.name} available."
                )
            new_qty = avail - qty
            bal.available_qty = new_qty
            bal.updated_at = datetime.utcnow()

            code = _next_code(s, WarehouseMovement, WarehouseMovement.txn_code, "WH", dt)
            mv = WarehouseMovement(
                txn_code=code,
                txn_date=dt,
                txn_type="release",
                owner_id=owner.id,
                item_id=item.id,
                unit=clean_unit,
                quantity=qty,
                signed_delta=-qty,
                balance_after=new_qty,
                person_name=(person_name or "").strip()[:120] or None,
                purpose=(purpose or "Owner Collection").strip()[:160] or "Owner Collection",
                notes=(notes or "").strip() or None,
                recorded_by_user_id=uid,
            )
            s.add(mv)
            s.flush()
            AuditService.record(
                "warehouse.release", "warehouse_movement", int(mv.id),
                f"{code}: Released {fmt_qty(qty)} {clean_unit} of {item.name} to {owner.name}",
                {"owner_id": owner.id, "item_id": item.id, "qty": str(qty), "unit": clean_unit},
                session=s,
            )
            s.commit()
            return {
                "movement_id": int(mv.id),
                "txn_code": code,
                "available_before": avail,
                "balance_after": new_qty,
            }

    @staticmethod
    @require_warehouse
    def borrow_product(
        *,
        owner_id: int,
        item_id: int,
        quantity: Any,
        unit: str,
        borrow_date: Optional[date] = None,
        due_date: Optional[date] = None,
        taken_by: str = "",
        reason: str = "",
        notes: str = "",
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Company borrows goods from a non-company custody owner (Option A).
        Deducts from the owner's available stock and creates an open WarehouseBorrow record.
        NEVER touches Company Stock, Purchases, or Payments.
        """
        qty = _dec(quantity, "Borrow Quantity")
        if qty <= _ZERO:
            raise ValueError("Borrow quantity must be greater than zero.")
        clean_unit = _clean_unit(unit)
        dt = _clean_date(borrow_date)
        uid = _actor_user_id(user_id)

        with get_session() as s:
            owner = s.get(WarehouseOwner, int(owner_id))
            if not owner:
                raise ValueError("Product owner not found.")
            if owner.owner_type == "company":
                raise ValueError("Company cannot borrow from Company Stock. Use Release instead.")
            item = s.get(WarehouseItem, int(item_id))
            if not item:
                raise ValueError("Product not found.")

            bal = _lock_or_create_balance(s, owner.id, item.id, clean_unit)
            avail = Decimal(str(bal.available_qty or 0))
            if qty > avail:
                raise ValueError(
                    f"Cannot borrow {fmt_qty(qty)} {clean_unit}: {owner.name} only has "
                    f"{fmt_qty(avail)} {clean_unit} of {item.name} available."
                )
            new_qty = avail - qty
            bal.available_qty = new_qty
            bal.updated_at = datetime.utcnow()

            borrow_no = _next_code(s, WarehouseBorrow, WarehouseBorrow.borrow_no, "BRW", dt)
            brw = WarehouseBorrow(
                borrow_no=borrow_no,
                owner_id=owner.id,
                item_id=item.id,
                unit=clean_unit,
                original_qty=qty,
                returned_qty=_ZERO,
                status="open",
                borrow_date=dt,
                due_date=_clean_date(due_date) if due_date else None,
                taken_by=(taken_by or "").strip()[:120] or None,
                reason=(reason or "").strip()[:255] or None,
                notes=(notes or "").strip() or None,
                recorded_by_user_id=uid,
            )
            s.add(brw)
            s.flush()

            code = _next_code(s, WarehouseMovement, WarehouseMovement.txn_code, "WH", dt)
            mv = WarehouseMovement(
                txn_code=code,
                txn_date=dt,
                txn_type="borrow",
                owner_id=owner.id,
                item_id=item.id,
                unit=clean_unit,
                quantity=qty,
                signed_delta=-qty,
                balance_after=new_qty,
                borrow_id=brw.id,
                person_name=(taken_by or "").strip()[:120] or None,
                purpose=(reason or "Company Borrowing").strip()[:160] or "Company Borrowing",
                notes=(notes or "").strip() or None,
                recorded_by_user_id=uid,
            )
            s.add(mv)
            s.flush()
            AuditService.record(
                "warehouse.borrow", "warehouse_borrow", int(brw.id),
                f"{borrow_no}: Company borrowed {fmt_qty(qty)} {clean_unit} of {item.name} from {owner.name}",
                {"owner_id": owner.id, "item_id": item.id, "qty": str(qty), "unit": clean_unit},
                session=s,
            )
            s.commit()
            return {
                "borrow_id": int(brw.id),
                "borrow_no": borrow_no,
                "movement_id": int(mv.id),
                "txn_code": code,
                "balance_after": new_qty,
                "outstanding_qty": qty,
            }

    @staticmethod
    @require_warehouse
    def return_borrowed_product(
        *,
        borrow_id: int,
        quantity: Any,
        return_date: Optional[date] = None,
        person_name: str = "",
        bay_location: str = "",
        notes: str = "",
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Return part or all of a borrowed quantity to the lending owner (Option A).
        Supports unlimited partial returns; closes the borrow record ONLY at 0 outstanding.
        """
        qty = _dec(quantity, "Return Quantity")
        if qty <= _ZERO:
            raise ValueError("Return quantity must be greater than zero.")
        dt = _clean_date(return_date)
        uid = _actor_user_id(user_id)

        with get_session() as s:
            stmt = select(WarehouseBorrow).where(WarehouseBorrow.id == int(borrow_id))
            try:
                brw = s.execute(stmt.with_for_update()).scalar_one_or_none()
            except Exception:
                brw = s.execute(stmt).scalar_one_or_none()
            if not brw or brw.is_voided:
                raise ValueError("Borrow record not found or has been voided.")
            if brw.status == "closed":
                raise ValueError(f"Borrow record {brw.borrow_no} is already fully returned and closed.")

            orig = Decimal(str(brw.original_qty or 0))
            already_ret = Decimal(str(brw.returned_qty or 0))
            outstanding = orig - already_ret
            if qty > outstanding:
                raise ValueError(
                    f"Cannot return {fmt_qty(qty)} {brw.unit}: only {fmt_qty(outstanding)} {brw.unit} "
                    f"is still outstanding on {brw.borrow_no}."
                )

            new_returned = already_ret + qty
            new_outstanding = orig - new_returned
            brw.returned_qty = new_returned
            brw.status = "closed" if new_outstanding == _ZERO else "partial"
            brw.updated_at = datetime.utcnow()

            bal = _lock_or_create_balance(s, brw.owner_id, brw.item_id, brw.unit)
            new_bal = Decimal(str(bal.available_qty or 0)) + qty
            bal.available_qty = new_bal
            bal.updated_at = datetime.utcnow()

            owner = s.get(WarehouseOwner, brw.owner_id)
            item = s.get(WarehouseItem, brw.item_id)

            code = _next_code(s, WarehouseMovement, WarehouseMovement.txn_code, "WH", dt)
            mv = WarehouseMovement(
                txn_code=code,
                txn_date=dt,
                txn_type="return_borrow",
                owner_id=brw.owner_id,
                item_id=brw.item_id,
                unit=brw.unit,
                quantity=qty,
                signed_delta=qty,
                balance_after=new_bal,
                borrow_id=brw.id,
                bay_location=(bay_location or "").strip()[:120] or None,
                person_name=(person_name or "").strip()[:120] or None,
                purpose=f"Return for {brw.borrow_no}",
                notes=(notes or "").strip() or None,
                recorded_by_user_id=uid,
            )
            s.add(mv)
            s.flush()
            AuditService.record(
                "warehouse.borrow_return", "warehouse_borrow", int(brw.id),
                f"{code}: Returned {fmt_qty(qty)} {brw.unit} of {item.name if item else ''} to "
                f"{owner.name if owner else ''} ({brw.borrow_no}, remaining {fmt_qty(new_outstanding)})",
                {"borrow_id": brw.id, "qty": str(qty), "outstanding": str(new_outstanding)},
                session=s,
            )
            s.commit()
            return {
                "borrow_id": int(brw.id),
                "borrow_no": brw.borrow_no,
                "movement_id": int(mv.id),
                "txn_code": code,
                "total_returned": new_returned,
                "outstanding_qty": new_outstanding,
                "status": brw.status,
                "balance_after": new_bal,
            }

    @staticmethod
    @require_warehouse
    def transfer_stock(
        *,
        from_owner_id: int,
        to_owner_id: int,
        item_id: int,
        quantity: Any,
        unit: str,
        txn_date: Optional[date] = None,
        reason: str = "",
        person_name: str = "",
        notes: str = "",
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Transfer custody of goods from one owner to another inside the warehouse."""
        if int(from_owner_id) == int(to_owner_id):
            raise ValueError("Owner From and Owner To must be different.")
        qty = _dec(quantity, "Transfer Quantity")
        if qty <= _ZERO:
            raise ValueError("Transfer quantity must be greater than zero.")
        clean_unit = _clean_unit(unit)
        dt = _clean_date(txn_date)
        uid = _actor_user_id(user_id)
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ValueError("Transfer reason is required.")

        with get_session() as s:
            owner_from = s.get(WarehouseOwner, int(from_owner_id))
            owner_to = s.get(WarehouseOwner, int(to_owner_id))
            item = s.get(WarehouseItem, int(item_id))
            if not owner_from:
                raise ValueError("Source owner (Owner From) not found.")
            if not owner_to or owner_to.is_archived:
                raise ValueError("Destination owner (Owner To) not found or is archived.")
            if not item:
                raise ValueError("Product not found.")

            # Lock in deterministic owner_id order to prevent deadlocks
            first_id, second_id = sorted((owner_from.id, owner_to.id))
            b_first = _lock_or_create_balance(s, first_id, item.id, clean_unit)
            b_second = _lock_or_create_balance(s, second_id, item.id, clean_unit)
            bal_from = b_first if owner_from.id == first_id else b_second
            bal_to = b_second if owner_to.id == second_id else b_first

            avail_from = Decimal(str(bal_from.available_qty or 0))
            if qty > avail_from:
                raise ValueError(
                    f"Cannot transfer {fmt_qty(qty)} {clean_unit}: {owner_from.name} only has "
                    f"{fmt_qty(avail_from)} {clean_unit} of {item.name} available."
                )

            new_from = avail_from - qty
            new_to = Decimal(str(bal_to.available_qty or 0)) + qty
            now_utc = datetime.utcnow()
            bal_from.available_qty = new_from
            bal_from.updated_at = now_utc
            bal_to.available_qty = new_to
            bal_to.updated_at = now_utc

            grp = str(uuid.uuid4())
            code_out = _next_code(s, WarehouseMovement, WarehouseMovement.txn_code, "WH", dt)
            mv_out = WarehouseMovement(
                txn_code=code_out,
                txn_date=dt,
                txn_type="transfer_out",
                owner_id=owner_from.id,
                counterparty_owner_id=owner_to.id,
                item_id=item.id,
                unit=clean_unit,
                quantity=qty,
                signed_delta=-qty,
                balance_after=new_from,
                transfer_group_id=grp,
                person_name=(person_name or "").strip()[:120] or None,
                purpose=clean_reason[:160],
                notes=(notes or "").strip() or None,
                recorded_by_user_id=uid,
            )
            s.add(mv_out)
            s.flush()

            code_in = _next_code(s, WarehouseMovement, WarehouseMovement.txn_code, "WH", dt)
            mv_in = WarehouseMovement(
                txn_code=code_in,
                txn_date=dt,
                txn_type="transfer_in",
                owner_id=owner_to.id,
                counterparty_owner_id=owner_from.id,
                item_id=item.id,
                unit=clean_unit,
                quantity=qty,
                signed_delta=qty,
                balance_after=new_to,
                transfer_group_id=grp,
                person_name=(person_name or "").strip()[:120] or None,
                purpose=clean_reason[:160],
                notes=(notes or "").strip() or None,
                recorded_by_user_id=uid,
            )
            s.add(mv_in)
            s.flush()
            AuditService.record(
                "warehouse.transfer", "warehouse_movement", int(mv_out.id),
                f"{code_out}/{code_in}: Transferred {fmt_qty(qty)} {clean_unit} of {item.name} "
                f"from {owner_from.name} to {owner_to.name} ({clean_reason})",
                {"from_owner_id": owner_from.id, "to_owner_id": owner_to.id, "qty": str(qty), "unit": clean_unit},
                session=s,
            )
            s.commit()
            return {
                "transfer_group_id": grp,
                "out_code": code_out,
                "in_code": code_in,
                "from_balance_after": new_from,
                "to_balance_after": new_to,
            }

    @staticmethod
    @require_admin
    def void_movement(movement_id: int, reason: str, user_id: Optional[int] = None) -> Dict[str, Any]:
        """
        Admin-only compensating reversal of a warehouse movement.
        Preserves 100% audit history (never deletes rows) and refuses reversals that would
        drive any balance negative or orphan active borrow returns.
        """
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 3:
            raise ValueError("A clear reason (at least 3 characters) is required to void a transaction.")
        uid = _actor_user_id(user_id)
        now_utc = datetime.utcnow()
        today = date.today()

        with get_session() as s:
            mv = s.get(WarehouseMovement, int(movement_id))
            if not mv:
                raise ValueError("Movement record not found.")
            if mv.is_voided:
                raise ValueError("This transaction has already been voided.")
            if mv.txn_type == "void_reversal":
                raise ValueError("A reversal entry cannot be voided directly.")

            # Paired transfer reversal
            if mv.txn_type in ("transfer_out", "transfer_in") and mv.transfer_group_id:
                pair = s.execute(
                    select(WarehouseMovement)
                    .where(WarehouseMovement.transfer_group_id == mv.transfer_group_id)
                    .order_by(WarehouseMovement.id.asc())
                ).scalars().all()
                out_leg = next((x for x in pair if x.txn_type == "transfer_out"), None)
                in_leg = next((x for x in pair if x.txn_type == "transfer_in"), None)
                if not out_leg or not in_leg or out_leg.is_voided or in_leg.is_voided:
                    raise ValueError("Transfer pair is incomplete or already voided.")

                qty = Decimal(str(out_leg.quantity))
                first_id, second_id = sorted((out_leg.owner_id, in_leg.owner_id))
                b1 = _lock_or_create_balance(s, first_id, out_leg.item_id, out_leg.unit)
                b2 = _lock_or_create_balance(s, second_id, out_leg.item_id, out_leg.unit)
                bal_from = b1 if out_leg.owner_id == first_id else b2
                bal_to = b2 if in_leg.owner_id == second_id else b1

                if Decimal(str(bal_to.available_qty or 0)) < qty:
                    raise ValueError(
                        "Cannot void transfer: the receiving owner no longer has enough available stock."
                    )
                bal_to.available_qty = Decimal(str(bal_to.available_qty or 0)) - qty
                bal_from.available_qty = Decimal(str(bal_from.available_qty or 0)) + qty
                bal_to.updated_at = now_utc
                bal_from.updated_at = now_utc

                for leg, bal_row, rev_delta in (
                    (out_leg, bal_from, qty),
                    (in_leg, bal_to, -qty),
                ):
                    leg.is_voided = True
                    leg.voided_by_user_id = uid
                    leg.voided_at = now_utc
                    leg.void_reason = clean_reason[:255]
                    leg.updated_at = now_utc
                    rev_code = _next_code(s, WarehouseMovement, WarehouseMovement.txn_code, "WH", today)
                    s.add(WarehouseMovement(
                        txn_code=rev_code,
                        txn_date=today,
                        txn_type="void_reversal",
                        owner_id=leg.owner_id,
                        counterparty_owner_id=leg.counterparty_owner_id,
                        item_id=leg.item_id,
                        unit=leg.unit,
                        quantity=qty,
                        signed_delta=rev_delta,
                        balance_after=bal_row.available_qty,
                        transfer_group_id=leg.transfer_group_id,
                        purpose=f"Void reversal of {leg.txn_code}",
                        notes=clean_reason,
                        recorded_by_user_id=uid,
                        reverses_movement_id=leg.id,
                    ))
                    s.flush()
                AuditService.record(
                    "warehouse.void_transfer", "warehouse_movement", int(mv.id),
                    f"Voided transfer {out_leg.txn_code}/{in_leg.txn_code}: {clean_reason}", session=s,
                )
                s.commit()
                return {"voided_ids": [int(out_leg.id), int(in_leg.id)]}

            # Single-owner movements: receive, release, borrow, return_borrow
            qty = Decimal(str(mv.quantity))
            delta = Decimal(str(mv.signed_delta))
            rev_delta = -delta
            bal = _lock_or_create_balance(s, mv.owner_id, mv.item_id, mv.unit)
            new_bal = Decimal(str(bal.available_qty or 0)) + rev_delta
            if new_bal < _ZERO:
                raise ValueError(
                    f"Cannot void {mv.txn_code}: reversing {fmt_qty(qty)} {mv.unit} would make "
                    f"the owner's available stock negative."
                )

            if mv.txn_type == "borrow" and mv.borrow_id:
                brw = s.get(WarehouseBorrow, mv.borrow_id)
                if brw:
                    active_returns = s.execute(
                        select(func.count(WarehouseMovement.id)).where(
                            WarehouseMovement.borrow_id == brw.id,
                            WarehouseMovement.txn_type == "return_borrow",
                            WarehouseMovement.is_voided.is_(False),
                        )
                    ).scalar() or 0
                    if active_returns > 0:
                        raise ValueError(
                            f"Cannot void borrow {brw.borrow_no} while it has active return entries. "
                            f"Void the return entries first."
                        )
                    brw.is_voided = True
                    brw.voided_by_user_id = uid
                    brw.voided_at = now_utc
                    brw.void_reason = clean_reason[:255]
                    brw.updated_at = now_utc

            elif mv.txn_type == "return_borrow" and mv.borrow_id:
                brw = s.get(WarehouseBorrow, mv.borrow_id)
                if brw:
                    new_ret = Decimal(str(brw.returned_qty or 0)) - qty
                    if new_ret < _ZERO:
                        new_ret = _ZERO
                    brw.returned_qty = new_ret
                    brw.status = "open" if new_ret == _ZERO else "partial"
                    brw.updated_at = now_utc

            bal.available_qty = new_bal
            bal.updated_at = now_utc
            mv.is_voided = True
            mv.voided_by_user_id = uid
            mv.voided_at = now_utc
            mv.void_reason = clean_reason[:255]
            mv.updated_at = now_utc

            rev_code = _next_code(s, WarehouseMovement, WarehouseMovement.txn_code, "WH", today)
            rev = WarehouseMovement(
                txn_code=rev_code,
                txn_date=today,
                txn_type="void_reversal",
                owner_id=mv.owner_id,
                item_id=mv.item_id,
                unit=mv.unit,
                quantity=qty,
                signed_delta=rev_delta,
                balance_after=new_bal,
                borrow_id=mv.borrow_id,
                purpose=f"Void reversal of {mv.txn_code}",
                notes=clean_reason,
                recorded_by_user_id=uid,
                reverses_movement_id=mv.id,
            )
            s.add(rev)
            s.flush()
            AuditService.record(
                "warehouse.void_movement", "warehouse_movement", int(mv.id),
                f"Voided {mv.txn_code} via {rev_code}: {clean_reason}", session=s,
            )
            s.commit()
            return {"voided_ids": [int(mv.id)], "reversal_code": rev_code, "balance_after": new_bal}

    # ------------------------------------------------------------------
    # Queries, Dashboard & Owner Statement
    # ------------------------------------------------------------------
    @staticmethod
    @require_warehouse
    def get_owner_available(owner_id: int, item_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Available stock lines for an owner (used for live Available/Remaining previews)."""
        with get_session() as s:
            stmt = (
                select(WarehouseBalance, WarehouseItem)
                .join(WarehouseItem, WarehouseBalance.item_id == WarehouseItem.id)
                .where(
                    WarehouseBalance.owner_id == int(owner_id),
                    WarehouseBalance.available_qty > 0,
                )
                .order_by(WarehouseItem.name.asc(), WarehouseBalance.unit.asc())
            )
            if item_id is not None:
                stmt = stmt.where(WarehouseBalance.item_id == int(item_id))
            rows = s.execute(stmt).all()
            return [
                {
                    "balance_id": int(b.id),
                    "item_id": int(it.id),
                    "item_name": it.name,
                    "category": it.category,
                    "unit": b.unit,
                    "available_qty": Decimal(str(b.available_qty or 0)),
                    "available_fmt": fmt_qty(b.available_qty),
                }
                for b, it in rows
            ]

    @staticmethod
    @require_warehouse
    def list_balances(
        *,
        owner_id: Optional[int] = None,
        owner_type: Optional[str] = None,
        item_id: Optional[int] = None,
        category: Optional[str] = None,
        search: str = "",
        include_zero: bool = False,
    ) -> List[Dict[str, Any]]:
        q = (search or "").strip().lower()
        with get_session() as s:
            stmt = (
                select(WarehouseBalance, WarehouseOwner, WarehouseItem)
                .join(WarehouseOwner, WarehouseBalance.owner_id == WarehouseOwner.id)
                .join(WarehouseItem, WarehouseBalance.item_id == WarehouseItem.id)
                .order_by(WarehouseOwner.name.asc(), WarehouseItem.name.asc(), WarehouseBalance.unit.asc())
            )
            if not include_zero:
                stmt = stmt.where(WarehouseBalance.available_qty > 0)
            if owner_id:
                stmt = stmt.where(WarehouseBalance.owner_id == int(owner_id))
            if owner_type and owner_type != "all":
                stmt = stmt.where(WarehouseOwner.owner_type == owner_type.strip().lower())
            if item_id:
                stmt = stmt.where(WarehouseBalance.item_id == int(item_id))
            if category and category != "all":
                stmt = stmt.where(WarehouseItem.category == category.strip())

            rows = s.execute(stmt).all()

            # Attach outstanding company borrow per (owner_id, item_id, unit)
            brws = s.execute(
                select(WarehouseBorrow).where(
                    WarehouseBorrow.is_voided.is_(False),
                    WarehouseBorrow.status != "closed",
                )
            ).scalars().all()
            owed_map: Dict[Tuple[int, int, str], Decimal] = defaultdict(lambda: _ZERO)
            for br in brws:
                rem = Decimal(str(br.original_qty or 0)) - Decimal(str(br.returned_qty or 0))
                if rem > _ZERO:
                    owed_map[(int(br.owner_id), int(br.item_id), str(br.unit))] += rem

            out: List[Dict[str, Any]] = []
            for b, o, it in rows:
                if q and q not in o.name.lower() and q not in it.name.lower() and q not in (it.category or "").lower():
                    continue
                avail = Decimal(str(b.available_qty or 0))
                owed = owed_map[(int(o.id), int(it.id), str(b.unit))]
                out.append({
                    "owner_id": int(o.id),
                    "owner_name": o.name,
                    "owner_type": o.owner_type,
                    "owner_type_label": OWNER_TYPE_LABELS.get(o.owner_type, o.owner_type),
                    "item_id": int(it.id),
                    "item_name": it.name,
                    "category": it.category,
                    "unit": b.unit,
                    "available_qty": avail,
                    "available_fmt": fmt_qty(avail),
                    "company_owes_qty": owed,
                    "company_owes_fmt": fmt_qty(owed),
                    "total_entitlement_qty": avail + owed,
                    "total_entitlement_fmt": fmt_qty(avail + owed),
                })
            return out

    @staticmethod
    @require_warehouse
    def list_borrows(
        *,
        owner_id: Optional[int] = None,
        status: Optional[str] = None,
        item_id: Optional[int] = None,
        search: str = "",
        include_voided: bool = False,
    ) -> List[Dict[str, Any]]:
        q = (search or "").strip().lower()
        with get_session() as s:
            umap = _user_map(s)
            stmt = (
                select(WarehouseBorrow, WarehouseOwner, WarehouseItem)
                .join(WarehouseOwner, WarehouseBorrow.owner_id == WarehouseOwner.id)
                .join(WarehouseItem, WarehouseBorrow.item_id == WarehouseItem.id)
                .order_by(WarehouseBorrow.borrow_date.desc(), WarehouseBorrow.id.desc())
            )
            if not include_voided:
                stmt = stmt.where(WarehouseBorrow.is_voided.is_(False))
            if owner_id:
                stmt = stmt.where(WarehouseBorrow.owner_id == int(owner_id))
            if item_id:
                stmt = stmt.where(WarehouseBorrow.item_id == int(item_id))
            if status and status != "all":
                if status == "active":
                    stmt = stmt.where(WarehouseBorrow.status.in_(["open", "partial"]))
                else:
                    stmt = stmt.where(WarehouseBorrow.status == status.strip().lower())

            rows = s.execute(stmt).all()
            out: List[Dict[str, Any]] = []
            for br, o, it in rows:
                if q and q not in o.name.lower() and q not in it.name.lower() and q not in br.borrow_no.lower():
                    continue
                orig = Decimal(str(br.original_qty or 0))
                ret = Decimal(str(br.returned_qty or 0))
                rem = orig - ret
                out.append({
                    "id": int(br.id),
                    "borrow_no": br.borrow_no,
                    "owner_id": int(o.id),
                    "owner_name": o.name,
                    "owner_type_label": OWNER_TYPE_LABELS.get(o.owner_type, o.owner_type),
                    "item_id": int(it.id),
                    "item_name": it.name,
                    "category": it.category,
                    "unit": br.unit,
                    "original_qty": orig,
                    "original_fmt": fmt_qty(orig),
                    "returned_qty": ret,
                    "returned_fmt": fmt_qty(ret),
                    "outstanding_qty": rem,
                    "outstanding_fmt": fmt_qty(rem),
                    "status": "voided" if br.is_voided else br.status,
                    "borrow_date": br.borrow_date.strftime("%Y-%m-%d") if br.borrow_date else "",
                    "due_date": br.due_date.strftime("%Y-%m-%d") if br.due_date else "",
                    "taken_by": br.taken_by or "",
                    "reason": br.reason or "",
                    "notes": br.notes or "",
                    "recorded_by": umap.get(int(br.recorded_by_user_id), f"User #{br.recorded_by_user_id}"),
                    "is_voided": bool(br.is_voided),
                })
            return out

    @staticmethod
    @require_warehouse
    def list_movements(
        *,
        owner_id: Optional[int] = None,
        owner_type: Optional[str] = None,
        item_id: Optional[int] = None,
        category: Optional[str] = None,
        txn_type: Optional[str] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        search: str = "",
        include_voided: bool = True,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        q = (search or "").strip().lower()
        with get_session() as s:
            umap = _user_map(s)
            owner_names = {
                int(oid): str(oname)
                for oid, oname in s.execute(select(WarehouseOwner.id, WarehouseOwner.name)).all()
            }
            borrow_nos = {
                int(bid): str(bno)
                for bid, bno in s.execute(select(WarehouseBorrow.id, WarehouseBorrow.borrow_no)).all()
            }
            stmt = (
                select(WarehouseMovement, WarehouseOwner, WarehouseItem)
                .join(WarehouseOwner, WarehouseMovement.owner_id == WarehouseOwner.id)
                .join(WarehouseItem, WarehouseMovement.item_id == WarehouseItem.id)
                .order_by(WarehouseMovement.created_at.desc(), WarehouseMovement.id.desc())
            )
            if not include_voided:
                stmt = stmt.where(WarehouseMovement.is_voided.is_(False))
            if owner_id:
                stmt = stmt.where(
                    or_(
                        WarehouseMovement.owner_id == int(owner_id),
                        WarehouseMovement.counterparty_owner_id == int(owner_id),
                    )
                )
            if owner_type and owner_type != "all":
                stmt = stmt.where(WarehouseOwner.owner_type == owner_type.strip().lower())
            if item_id:
                stmt = stmt.where(WarehouseMovement.item_id == int(item_id))
            if category and category != "all":
                stmt = stmt.where(WarehouseItem.category == category.strip())
            if txn_type and txn_type != "all":
                stmt = stmt.where(WarehouseMovement.txn_type == txn_type.strip().lower())
            if date_from:
                stmt = stmt.where(WarehouseMovement.txn_date >= _clean_date(date_from))
            if date_to:
                stmt = stmt.where(WarehouseMovement.txn_date <= _clean_date(date_to))

            rows = s.execute(stmt.limit(max(1, int(limit or 500)))).all()
            out: List[Dict[str, Any]] = []
            for mv, o, it in rows:
                cp_name = owner_names.get(int(mv.counterparty_owner_id), "") if mv.counterparty_owner_id else ""
                if q:
                    hay = " ".join([
                        mv.txn_code, o.name, cp_name, it.name, it.category or "",
                        mv.person_name or "", mv.purpose or "", mv.notes or "",
                        mv.bay_location or "",
                    ]).lower()
                    if q not in hay:
                        continue
                dt_str = mv.created_at.strftime("%Y-%m-%d %H:%M") if mv.created_at else str(mv.txn_date)
                delta = Decimal(str(mv.signed_delta or 0))
                sign_prefix = "+" if delta > _ZERO else ""
                out.append({
                    "id": int(mv.id),
                    "txn_code": mv.txn_code,
                    "txn_date": mv.txn_date.strftime("%Y-%m-%d") if mv.txn_date else "",
                    "datetime_str": dt_str,
                    "owner_id": int(o.id),
                    "owner_name": o.name,
                    "owner_type_label": OWNER_TYPE_LABELS.get(o.owner_type, o.owner_type),
                    "counterparty_name": cp_name,
                    "item_id": int(it.id),
                    "item_name": it.name,
                    "category": it.category,
                    "txn_type": mv.txn_type,
                    "txn_type_label": TXN_TYPE_LABELS.get(mv.txn_type, mv.txn_type),
                    "unit": mv.unit,
                    "quantity": Decimal(str(mv.quantity or 0)),
                    "quantity_fmt": f"{fmt_qty(mv.quantity)} {mv.unit}",
                    "signed_delta": delta,
                    "delta_fmt": f"{sign_prefix}{fmt_qty(delta)} {mv.unit}",
                    "balance_after": Decimal(str(mv.balance_after or 0)),
                    "balance_after_fmt": f"{fmt_qty(mv.balance_after)} {mv.unit}",
                    "borrow_no": borrow_nos.get(int(mv.borrow_id), "") if mv.borrow_id else "",
                    "bay_location": mv.bay_location or "",
                    "person_name": mv.person_name or "",
                    "purpose": mv.purpose or "",
                    "staff_name": umap.get(int(mv.recorded_by_user_id), f"User #{mv.recorded_by_user_id}"),
                    "notes": mv.notes or "",
                    "is_voided": bool(mv.is_voided),
                    "void_reason": mv.void_reason or "",
                })
            return out

    @staticmethod
    @require_warehouse
    def dashboard_summary(
        *,
        search: str = "",
        category: Optional[str] = None,
        owner_type: Optional[str] = None,
        txn_type: Optional[str] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
    ) -> Dict[str, Any]:
        """KPI summary + filtered stock & recent activity feed for the Warehouse Dashboard."""
        with get_session() as s:
            active_owners = s.execute(
                select(func.count(WarehouseOwner.id)).where(WarehouseOwner.is_archived.is_(False))
            ).scalar() or 0
            active_items = s.execute(
                select(func.count(WarehouseItem.id)).where(WarehouseItem.is_archived.is_(False))
            ).scalar() or 0

            bals = s.execute(select(WarehouseBalance).where(WarehouseBalance.available_qty > 0)).scalars().all()
            stock_by_unit: Dict[str, Decimal] = defaultdict(lambda: _ZERO)
            for b in bals:
                stock_by_unit[str(b.unit)] += Decimal(str(b.available_qty or 0))

            brws = s.execute(
                select(WarehouseBorrow).where(WarehouseBorrow.is_voided.is_(False))
            ).scalars().all()
            borrowed_by_unit: Dict[str, Decimal] = defaultdict(lambda: _ZERO)
            outstanding_by_unit: Dict[str, Decimal] = defaultdict(lambda: _ZERO)
            open_borrow_count = 0
            for br in brws:
                orig = Decimal(str(br.original_qty or 0))
                rem = orig - Decimal(str(br.returned_qty or 0))
                borrowed_by_unit[str(br.unit)] += orig
                if rem > _ZERO:
                    outstanding_by_unit[str(br.unit)] += rem
                    open_borrow_count += 1

        def _fmt_unit_map(m: Dict[str, Decimal]) -> str:
            parts = [f"{fmt_qty(q)} {u}" for u, q in sorted(m.items()) if q > _ZERO]
            return " · ".join(parts) if parts else "0"

        stock_rows = WarehouseService.list_balances(
            owner_type=owner_type, category=category, search=search,
        )
        recent = WarehouseService.list_movements(
            owner_type=owner_type,
            category=category,
            txn_type=txn_type,
            date_from=date_from,
            date_to=date_to,
            search=search,
            limit=120,
        )
        return {
            "total_owners": int(active_owners),
            "total_catalog_items": int(active_items),
            "total_stock_text": _fmt_unit_map(stock_by_unit),
            "total_stock_lines": len(bals),
            "total_borrowed_text": _fmt_unit_map(borrowed_by_unit),
            "total_outstanding_returns_text": _fmt_unit_map(outstanding_by_unit),
            "open_borrows_count": int(open_borrow_count),
            "stock_rows": stock_rows,
            "recent_activities": recent,
        }

    @staticmethod
    @require_warehouse
    def owner_statement(
        owner_id: int,
        *,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
    ) -> Dict[str, Any]:
        """
        Full custody statement for one owner, reconciling all 6 required figures per (item, unit):
          1. Total Received
          2. Total Released (Owner Collection)
          3. Total Borrowed by Company
          4. Total Returned by Company
          5. Outstanding Company Debt to Owner (Borrowed - Returned)
          6. Available Stock in Warehouse
        """
        with get_session() as s:
            owner = s.get(WarehouseOwner, int(owner_id))
            if not owner:
                raise ValueError("Warehouse owner not found.")

            # Pull ALL non-voided movements for this owner (optional date filter applies to movement display;
            # live balances & borrow reconciliation are always exact over non-voided ledger rows).
            mv_stmt = (
                select(WarehouseMovement, WarehouseItem)
                .join(WarehouseItem, WarehouseMovement.item_id == WarehouseItem.id)
                .where(
                    WarehouseMovement.owner_id == owner.id,
                    WarehouseMovement.is_voided.is_(False),
                    WarehouseMovement.txn_type != "void_reversal",
                )
                .order_by(WarehouseMovement.txn_date.asc(), WarehouseMovement.id.asc())
            )
            if date_from:
                mv_stmt = mv_stmt.where(WarehouseMovement.txn_date >= _clean_date(date_from))
            if date_to:
                mv_stmt = mv_stmt.where(WarehouseMovement.txn_date <= _clean_date(date_to))

            rows = s.execute(mv_stmt).all()

            agg: Dict[Tuple[int, str, str, str], Dict[str, Decimal]] = {}
            for mv, it in rows:
                key = (int(it.id), str(it.name), str(it.category or "General"), str(mv.unit))
                if key not in agg:
                    agg[key] = {
                        "received": _ZERO,
                        "released": _ZERO,
                        "borrowed": _ZERO,
                        "returned": _ZERO,
                        "transfer_in": _ZERO,
                        "transfer_out": _ZERO,
                    }
                q = Decimal(str(mv.quantity or 0))
                if mv.txn_type == "receive":
                    agg[key]["received"] += q
                elif mv.txn_type == "release":
                    agg[key]["released"] += q
                elif mv.txn_type == "borrow":
                    agg[key]["borrowed"] += q
                elif mv.txn_type == "return_borrow":
                    agg[key]["returned"] += q
                elif mv.txn_type == "transfer_in":
                    agg[key]["transfer_in"] += q
                elif mv.txn_type == "transfer_out":
                    agg[key]["transfer_out"] += q

            # Also include current authoritative available_qty from WarehouseBalance
            bal_rows = s.execute(
                select(WarehouseBalance, WarehouseItem)
                .join(WarehouseItem, WarehouseBalance.item_id == WarehouseItem.id)
                .where(WarehouseBalance.owner_id == owner.id)
            ).all()
            bal_map: Dict[Tuple[int, str], Decimal] = {}
            for b, it in bal_rows:
                bal_map[(int(it.id), str(b.unit))] = Decimal(str(b.available_qty or 0))
                key = (int(it.id), str(it.name), str(it.category or "General"), str(b.unit))
                if key not in agg and Decimal(str(b.available_qty or 0)) > _ZERO:
                    agg[key] = {
                        "received": _ZERO,
                        "released": _ZERO,
                        "borrowed": _ZERO,
                        "returned": _ZERO,
                        "transfer_in": _ZERO,
                        "transfer_out": _ZERO,
                    }

            owner_dict = {
                "id": int(owner.id),
                "name": owner.name,
                "owner_type": owner.owner_type,
                "owner_type_label": OWNER_TYPE_LABELS.get(owner.owner_type, owner.owner_type),
                "phone": owner.phone or "",
                "address": owner.address or "",
                "notes": owner.notes or "",
            }

        product_lines: List[Dict[str, Any]] = []
        totals_by_unit: Dict[str, Dict[str, Decimal]] = defaultdict(
            lambda: {
                "received": _ZERO, "released": _ZERO, "borrowed": _ZERO,
                "returned": _ZERO, "outstanding": _ZERO, "available": _ZERO,
                "transfer_in": _ZERO, "transfer_out": _ZERO,
            }
        )
        for (iid, iname, icat, unit), vals in sorted(agg.items(), key=lambda x: (x[0][1].lower(), x[0][3])):
            outstanding = vals["borrowed"] - vals["returned"]
            if date_from or date_to:
                avail = (
                    vals["received"] + vals["transfer_in"] - vals["transfer_out"]
                    - vals["released"] - vals["borrowed"] + vals["returned"]
                )
            else:
                avail = bal_map.get((iid, unit), _ZERO)
            entitlement = avail + max(_ZERO, outstanding)
            product_lines.append({
                "item_id": iid,
                "item_name": iname,
                "category": icat,
                "unit": unit,
                "received": vals["received"],
                "released": vals["released"],
                "borrowed": vals["borrowed"],
                "returned": vals["returned"],
                "outstanding_borrow": outstanding,
                "transfer_in": vals["transfer_in"],
                "transfer_out": vals["transfer_out"],
                "available_qty": avail,
                "total_entitlement": entitlement,
            })
            t = totals_by_unit[unit]
            t["received"] += vals["received"]
            t["released"] += vals["released"]
            t["borrowed"] += vals["borrowed"]
            t["returned"] += vals["returned"]
            t["outstanding"] += outstanding
            t["available"] += avail
            t["transfer_in"] += vals["transfer_in"]
            t["transfer_out"] += vals["transfer_out"]

        borrows = WarehouseService.list_borrows(owner_id=owner_id, include_voided=False)
        movements = WarehouseService.list_movements(
            owner_id=owner_id, date_from=date_from, date_to=date_to, include_voided=True, limit=1000,
        )

        return {
            "owner": owner_dict,
            "date_from": date_from.strftime("%Y-%m-%d") if date_from else "",
            "date_to": date_to.strftime("%Y-%m-%d") if date_to else "",
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "product_lines": product_lines,
            "totals_by_unit": dict(totals_by_unit),
            "borrows": borrows,
            "movements": movements,
        }

    # ------------------------------------------------------------------
    # Printable HTML (for QPrinter / PDF) & CSV Exports
    # ------------------------------------------------------------------
    @staticmethod
    def render_owner_statement_html(stmt: Dict[str, Any]) -> str:
        """Render an A4-ready, quantity-only Owner Statement HTML document for printing or PDF."""
        e = html.escape
        o = stmt["owner"]
        period = (
            f"{stmt['date_from'] or 'Start'} to {stmt['date_to'] or 'Present'}"
            if (stmt.get("date_from") or stmt.get("date_to"))
            else "All-Time Custody Statement"
        )

        def _sum_str(key: str) -> str:
            parts = [
                f"{fmt_qty(vals[key])} {u}"
                for u, vals in sorted(stmt["totals_by_unit"].items())
                if vals[key] != _ZERO
            ]
            return " | ".join(parts) if parts else "0"

        prod_rows_html = "".join(
            f"<tr>"
            f"<td><b>{e(r['item_name'])}</b><br><span class='muted'>{e(r['category'])}</span></td>"
            f"<td>{e(r['unit'])}</td>"
            f"<td class='num'>{fmt_qty(r['received'])}</td>"
            f"<td class='num'>{fmt_qty(r['released'])}</td>"
            f"<td class='num'>{fmt_qty(r['borrowed'])}</td>"
            f"<td class='num'>{fmt_qty(r['returned'])}</td>"
            f"<td class='num warn'>{fmt_qty(r['outstanding_borrow'])}</td>"
            f"<td class='num ok'><b>{fmt_qty(r['available_qty'])}</b></td>"
            f"</tr>"
            for r in stmt["product_lines"]
        ) or "<tr><td colspan='8' class='muted'>No stock records yet for this owner.</td></tr>"

        borrow_rows_html = "".join(
            f"<tr>"
            f"<td>{e(b['borrow_no'])}</td>"
            f"<td>{e(b['borrow_date'])}</td>"
            f"<td>{e(b['item_name'])}</td>"
            f"<td class='num'>{e(b['original_fmt'])} {e(b['unit'])}</td>"
            f"<td class='num'>{e(b['returned_fmt'])} {e(b['unit'])}</td>"
            f"<td class='num warn'><b>{e(b['outstanding_fmt'])} {e(b['unit'])}</b></td>"
            f"<td>{e(b['status'].upper())}</td>"
            f"</tr>"
            for b in stmt["borrows"]
        ) or "<tr><td colspan='7' class='muted'>No company borrowing records for this owner.</td></tr>"

        move_rows_html = "".join(
            f"<tr class='{'voided' if m['is_voided'] else ''}'>"
            f"<td>{e(m['txn_code'])}</td>"
            f"<td>{e(m['datetime_str'])}</td>"
            f"<td>{e(m['txn_type_label'])}</td>"
            f"<td>{e(m['item_name'])}</td>"
            f"<td class='num'>{e(m['delta_fmt'])}</td>"
            f"<td class='num'>{e(m['balance_after_fmt'])}</td>"
            f"<td>{e(m['person_name'] or '-')}</td>"
            f"<td>{e(m['staff_name'])}</td>"
            f"<td>{e(m['notes'] or m['purpose'] or '')}</td>"
            f"</tr>"
            for m in stmt["movements"]
        ) or "<tr><td colspan='9' class='muted'>No movements recorded in this period.</td></tr>"

        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
  body {{ font-family: 'Segoe UI', Arial, sans-serif; color: #111827; font-size: 11px; margin: 16px; }}
  .hdr {{ border-bottom: 3px solid #0b2a24; padding-bottom: 10px; margin-bottom: 14px; }}
  .hdr h1 {{ margin: 0; font-size: 18px; color: #0b2a24; }}
  .hdr p {{ margin: 3px 0 0; color: #4b5563; font-size: 11px; }}
  .meta {{ width: 100%; margin-bottom: 12px; border-collapse: collapse; }}
  .meta td {{ padding: 4px 8px; vertical-align: top; }}
  .kpi-tbl {{ width: 100%; border-collapse: separate; border-spacing: 6px; margin-bottom: 14px; }}
  .kpi-tbl td {{ border: 1px solid #d1d5db; border-radius: 6px; padding: 8px 10px; background: #f9fafb; width: 33%; }}
  .kpi-lbl {{ font-size: 9.5px; text-transform: uppercase; color: #6b7280; font-weight: 700; }}
  .kpi-val {{ font-size: 14px; font-weight: 800; color: #0b2a24; margin-top: 3px; }}
  .kpi-val.warn {{ color: #b45309; }}
  h2 {{ font-size: 13px; color: #0b2a24; margin: 14px 0 6px; border-bottom: 1px solid #e5e7eb; padding-bottom: 3px; }}
  table.grid {{ width: 100%; border-collapse: collapse; margin-bottom: 10px; }}
  table.grid th {{ background: #0b2a24; color: #ffffff; text-align: left; padding: 6px 7px; font-size: 10px; }}
  table.grid td {{ border-bottom: 1px solid #e5e7eb; padding: 5px 7px; font-size: 10.5px; }}
  .num {{ text-align: right; white-space: nowrap; }}
  .warn {{ color: #b45309; }}
  .ok {{ color: #047857; }}
  .muted {{ color: #6b7280; font-size: 9.5px; }}
  tr.voided td {{ color: #9ca3af; text-decoration: line-through; }}
  .sig {{ width: 100%; margin-top: 26px; border-collapse: collapse; }}
  .sig td {{ width: 50%; padding-top: 26px; text-align: center; }}
  .sig-line {{ border-top: 1px solid #374151; display: inline-block; width: 75%; padding-top: 4px; font-size: 10px; color: #374151; }}
</style>
</head>
<body>
  <div class="hdr">
    <h1>WAREHOUSE &amp; CUSTODY OWNER STATEMENT</h1>
    <p>Quantity-Only Custody Record (No Prices / No Monetary Amounts) &middot; Generated {e(stmt['generated_at'])}</p>
  </div>
  <table class="meta">
    <tr>
      <td><b>Owner:</b> {e(o['name'])}<br><b>Category:</b> {e(o['owner_type_label'])}</td>
      <td><b>Phone:</b> {e(o['phone'] or '-')}<br><b>Address:</b> {e(o['address'] or '-')}</td>
      <td><b>Statement Period:</b><br>{e(period)}</td>
    </tr>
  </table>
  <table class="kpi-tbl">
    <tr>
      <td><div class="kpi-lbl">1. Total Received</div><div class="kpi-val">{e(_sum_str('received'))}</div></td>
      <td><div class="kpi-lbl">2. Total Released (Collected)</div><div class="kpi-val">{e(_sum_str('released'))}</div></td>
      <td><div class="kpi-lbl">6. Available in Warehouse Now</div><div class="kpi-val ok">{e(_sum_str('available'))}</div></td>
    </tr>
    <tr>
      <td><div class="kpi-lbl">3. Borrowed by Company</div><div class="kpi-val">{e(_sum_str('borrowed'))}</div></td>
      <td><div class="kpi-lbl">4. Returned by Company</div><div class="kpi-val">{e(_sum_str('returned'))}</div></td>
      <td><div class="kpi-lbl">5. Outstanding Company Owes Owner</div><div class="kpi-val warn">{e(_sum_str('outstanding'))}</div></td>
    </tr>
  </table>

  <h2>Custody Balance by Product</h2>
  <table class="grid">
    <thead>
      <tr>
        <th>Product</th><th>Unit</th><th class="num">Received</th><th class="num">Released</th>
        <th class="num">Borrowed</th><th class="num">Returned</th>
        <th class="num">Company Owes</th><th class="num">Available Now</th>
      </tr>
    </thead>
    <tbody>{prod_rows_html}</tbody>
  </table>

  <h2>Company Borrowing &amp; Partial Return Records</h2>
  <table class="grid">
    <thead>
      <tr>
        <th>Borrow #</th><th>Date</th><th>Product</th>
        <th class="num">Borrowed</th><th class="num">Returned</th><th class="num">Outstanding</th><th>Status</th>
      </tr>
    </thead>
    <tbody>{borrow_rows_html}</tbody>
  </table>

  <h2>Stock Movement History</h2>
  <table class="grid">
    <thead>
      <tr>
        <th>Txn ID</th><th>Date &amp; Time</th><th>Type</th><th>Product</th>
        <th class="num">Change</th><th class="num">Balance After</th>
        <th>Person</th><th>Staff</th><th>Notes / Purpose</th>
      </tr>
    </thead>
    <tbody>{move_rows_html}</tbody>
  </table>

  <table class="sig">
    <tr>
      <td><span class="sig-line">Warehouse Officer Signature &amp; Date</span></td>
      <td><span class="sig-line">Owner / Representative Signature &amp; Date</span></td>
    </tr>
  </table>
</body>
</html>"""

    @staticmethod
    def export_owner_statement_csv(stmt: Dict[str, Any], file_path: str) -> str:
        with open(file_path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            o = stmt["owner"]
            w.writerow(["Warehouse & Custody Owner Statement (Quantity Only)"])
            w.writerow(["Owner", o["name"], "Type", o["owner_type_label"], "Phone", o["phone"]])
            w.writerow(["Generated", stmt["generated_at"]])
            w.writerow([])
            w.writerow([
                "Product", "Category", "Unit", "Total Received", "Total Released",
                "Borrowed by Company", "Returned by Company", "Company Owes Owner",
                "Transfer In", "Transfer Out", "Available in Warehouse",
            ])
            for r in stmt["product_lines"]:
                w.writerow([
                    r["item_name"], r["category"], r["unit"],
                    fmt_qty(r["received"]), fmt_qty(r["released"]),
                    fmt_qty(r["borrowed"]), fmt_qty(r["returned"]),
                    fmt_qty(r["outstanding_borrow"]), fmt_qty(r["transfer_in"]),
                    fmt_qty(r["transfer_out"]), fmt_qty(r["available_qty"]),
                ])
            w.writerow([])
            w.writerow([
                "Txn ID", "Date & Time", "Type", "Product", "Unit",
                "Quantity", "Signed Change", "Balance After", "Person", "Staff", "Purpose", "Notes", "Voided",
            ])
            for m in stmt["movements"]:
                w.writerow([
                    m["txn_code"], m["datetime_str"], m["txn_type_label"], m["item_name"], m["unit"],
                    fmt_qty(m["quantity"]), m["delta_fmt"], m["balance_after_fmt"],
                    m["person_name"], m["staff_name"], m["purpose"], m["notes"],
                    "YES" if m["is_voided"] else "NO",
                ])
        return file_path

    @staticmethod
    def export_movements_csv(movements: List[Dict[str, Any]], file_path: str) -> str:
        with open(file_path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([
                "Txn ID", "Date & Time", "Owner", "Owner Type", "Type", "Product", "Category",
                "Quantity", "Change", "Balance After", "Bay/Location", "Person", "Staff", "Purpose", "Notes", "Voided",
            ])
            for m in movements:
                w.writerow([
                    m["txn_code"], m["datetime_str"], m["owner_name"], m["owner_type_label"],
                    m["txn_type_label"], m["item_name"], m["category"],
                    m["quantity_fmt"], m["delta_fmt"], m["balance_after_fmt"],
                    m["bay_location"], m["person_name"], m["staff_name"],
                    m["purpose"], m["notes"], "YES" if m["is_voided"] else "NO",
                ])
        return file_path
