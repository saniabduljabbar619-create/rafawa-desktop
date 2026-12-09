# database/services/weigh_service.py
"""
Weighing tickets - the Weigher workspace's backend.

WEIGHER   registers/selects a customer or supplier, picks product / area / grade, records each
          round (1-3 or partial bags + kg), SETS THE PRICE PER KG after weighing, and submits the
          ticket (a ticket cannot be submitted without a price on every line). Auto totals; prints a
          slip with the amounts. Until the cashier finalizes it, the weigher can still edit (rounds,
          prices) or remove (cancel) their own tickets - every change after submitting is audited.
ADMIN /   open the submitted ticket, verify and correct the rounds, confirm (or change) the price, and
CASHIER   finalize - which creates the purchase (stock, payable, receipt) through the normal
          PurchaseService. Payment then follows the normal purchase payment flow.

THE RULE this module enforces (not just the screens): the weigher has no authority over payment or
finalization - those calls are refused for that role. The price they set is a proposal the cashier
confirms at finalization.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func, or_

from database.models.party import Party
from database.models.product import Product
from database.models.user import User
from database.models.weigh_ticket import WeighRound, WeighTicket, WeighTicketLine
from database.services.audit_service import AuditService
from database.services.walkin_account import is_shared_walkin
from database.session import get_session
from shared.auth.permissions import (
    INTAKE_ROLES, WEIGH_ROLES, PermissionDenied, current_role, require_role,
)
from shared.auth.session import get_session as get_login_session

MAX_BAGS_PER_ROUND = 3            # a weigher's round is 1-3 bags (or part of a bag)
MAX_KG_PER_ROUND = 5000.0         # sanity ceiling against a mistyped weight
STATUSES = ("open", "submitted", "finalized", "cancelled")
RECEIPT_TYPES = ("weighing", "value", "full", "summary")     # the first two are the weigher's receipts; the rest are older slips

ANY_STAFF = WEIGH_ROLES | INTAKE_ROLES


def avg_kg_per_bag(kg, bags) -> Optional[float]:
    """Average weight of one bag (kg / bags); None when there are no bags yet."""
    b = _f(bags)
    return round(_f(kg) / b, 2) if b > 0 else None


def day_start(now: Optional[datetime] = None) -> datetime:
    """Midnight at the start of today - the weigher's screen starts from zero at this moment each day."""
    n = now or datetime.now()
    return n.replace(hour=0, minute=0, second=0, microsecond=0)


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _uid() -> int:
    sess = get_login_session()
    return int(getattr(sess, "user_id", 0) or 0)


def _is_weigher() -> bool:
    return current_role() == "weigher"


def _ticket_no(ticket_id: int) -> str:
    return f"WT-{int(ticket_id):05d}"


def _bags_whole(total_bags: float) -> int:
    """Whole bags for the purchase record (a delivery of 12.5 bags is booked as 13; admin can adjust)."""
    return max(int(Decimal(str(total_bags)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)), 1)


class WeighService:

    # ------------------------------------------------------------------ parties
    @staticmethod
    @require_role(*ANY_STAFF)
    def register_party(kind: str, name: str, phone: str, address: str = "") -> Dict[str, Any]:
        """Register a customer or supplier (a phone number identifies them; no duplicates)."""
        kind = (kind or "").strip().lower()
        name = (name or "").strip()
        phone = (phone or "").strip()
        address = (address or "").strip()
        if kind not in ("customer", "supplier"):
            raise ValueError("Choose customer or supplier.")
        if len(name) < 2:
            raise ValueError("Name is required.")
        if len(phone) < 7:
            raise ValueError("A valid phone number is required.")

        with get_session() as s:
            existing = s.query(Party).filter(Party.phone == phone, Party.is_active.is_(True)).first()
            if existing is not None:
                raise ValueError(
                    f"{existing.display_name} is already registered with this phone number - select them instead.")
            p = Party(party_type=kind, display_name=name, phone=phone, address=address or None,
                      is_active=True, is_customer=(kind == "customer"), is_supplier=(kind == "supplier"))
            s.add(p)
            s.flush()
            AuditService.record("party.register", "party", int(p.id),
                                f"Registered {kind} {name!r} (weigher workspace)", session=s)
            out = {"id": int(p.id), "name": p.display_name, "phone": p.phone or "", "kind": kind}
            s.commit()
        WeighService._refresh_party_cache()
        return out

    @staticmethod
    def _refresh_party_cache() -> None:
        try:
            from apps.product_management_app.app_state import state
            state._load_customers_from_db()
        except Exception:
            pass

    @staticmethod
    @require_role(*ANY_STAFF)
    def search_parties(q: str = "", limit: int = 60, customers_only: bool = False) -> List[Dict[str, Any]]:
        """Customers and suppliers (customers only when asked), matched on name or phone."""
        q = (q or "").strip().lower()
        with get_session() as s:
            query = s.query(Party).filter(Party.is_active.is_(True), Party.party_type != "walkin",
                                          Party.is_customer.is_(True) if customers_only
                                          else or_(Party.is_customer.is_(True), Party.is_supplier.is_(True)))
            if q:
                like = f"%{q}%"
                query = query.filter(or_(func.lower(Party.display_name).like(like),
                                         func.lower(func.coalesce(Party.phone, "")).like(like)))
            rows = query.order_by(Party.display_name.asc()).limit(int(limit)).all()
            return [{
                "id": int(p.id), "name": p.display_name, "phone": p.phone or "",
                "kind": "supplier" if p.is_supplier and not p.is_customer else "customer" if p.is_customer and not p.is_supplier else "both",
            } for p in rows]

    @staticmethod
    @require_role(*ANY_STAFF)
    def search_walkins(q: str = "", limit: int = 30) -> List[Dict[str, Any]]:
        """Walk-ins already on file (name, phone, WKN-/WT-WKN- code, ID number or a weighing's number)."""
        from database.services.walkin_service import WalkinService
        return WalkinService.search(q, limit=limit)

    @staticmethod
    @require_role(*WEIGH_ROLES)
    def new_walkin(name: str, phone: str = "") -> Dict[str, Any]:
        """Register someone met at the scale: their own profile and their own WT-WKN- ID."""
        from database.services.walkin_service import WalkinService
        with get_session() as s:
            w = WalkinService.create(name, phone, source="weighing", session=s)
            AuditService.record("party.register", "party", w["id"], f"Walk-in {w['code']} {w['name']!r} registered at "
                                "the scale", session=s)
            s.commit()
        return w

    @staticmethod
    @require_role(*ANY_STAFF)
    def crop_products() -> List[Dict[str, Any]]:
        """Crops the weigher can pick (the catalog is managed by admin)."""
        with get_session() as s:
            rows = (s.query(Product).filter(Product.product_type == "crops", Product.is_active.is_(True))
                    .order_by(Product.name.asc()).all())
            return [{"id": int(p.id), "name": p.name, "sku": p.sku or "",
                     "price": _f(p.default_cost_rate)} for p in rows]          # usual price per kg, 0 = none set

    @staticmethod
    @require_role(*ANY_STAFF)
    def known_areas_and_grades() -> Dict[str, List[str]]:
        """Previously used areas/grades, to speed up typing."""
        with get_session() as s:
            areas = [r[0] for r in s.query(WeighTicketLine.area).filter(WeighTicketLine.area.isnot(None))
                     .filter(WeighTicketLine.area != "").distinct().order_by(WeighTicketLine.area).limit(100)]
            grades = [r[0] for r in s.query(WeighTicketLine.grade).filter(WeighTicketLine.grade.isnot(None))
                      .filter(WeighTicketLine.grade != "").distinct().order_by(WeighTicketLine.grade).limit(50)]
        base = ["A", "B", "C", "Mixed"]
        return {"areas": areas, "grades": base + [g for g in grades if g not in base]}

    # ------------------------------------------------------------------ guards
    @staticmethod
    def _load_ticket(s, ticket_id: int, *, lock: bool = False) -> WeighTicket:
        q = s.query(WeighTicket).filter(WeighTicket.id == int(ticket_id))
        if lock:
            q = q.with_for_update()
        t = q.first()
        if t is None:
            raise ValueError("Ticket not found.")
        return t

    @staticmethod
    def _assert_can_edit(t: WeighTicket) -> None:
        """Who may change this ticket's weighing right now."""
        if t.status in ("finalized", "cancelled"):
            raise ValueError(f"This ticket is {t.status} and can no longer be changed.")
        if _is_weigher():
            if int(t.weigher_user_id) != _uid():
                raise PermissionDenied("This is another weigher's ticket.")
            # their own ticket stays correctable until the cashier finalizes it (open, or awaiting the cashier)
            return
        if t.status == "open" and current_role() == "cashier":
            raise PermissionDenied("The weigher is still weighing this ticket - wait until it is submitted.")

    @staticmethod
    def _validate_round(bags: float, weight_kg: float) -> None:
        bags, weight_kg = _f(bags), _f(weight_kg)
        if bags <= 0:
            raise ValueError("Bags must be more than zero (use a fraction for a partial bag).")
        if _is_weigher() and bags > MAX_BAGS_PER_ROUND + 1e-9:
            raise ValueError(f"A round holds at most {MAX_BAGS_PER_ROUND} bags - record another round.")
        if bags > 1000:
            raise ValueError("That many bags in one round looks like a typing mistake.")
        if weight_kg <= 0:
            raise ValueError("Weight must be more than zero.")
        if weight_kg > MAX_KG_PER_ROUND:
            raise ValueError(f"A single round over {MAX_KG_PER_ROUND:,.0f} kg looks like a typing mistake.")

    # ------------------------------------------------------------------ weigher: ticket + rounds
    @staticmethod
    @require_role(*WEIGH_ROLES)
    def create_ticket(party_id: int, party_role: str = "supplier", walkin_name: str = "") -> int:
        party_role = (party_role or "supplier").strip().lower()
        if party_role not in ("customer", "supplier"):
            raise ValueError("party_role must be customer or supplier.")
        walkin_name = (walkin_name or "").strip()
        with get_session() as s:
            if walkin_name and is_shared_walkin(party_id, s):
                # asked for "a walk-in called X": that is a new person with their own ID (not the shared account)
                from database.services.walkin_service import WalkinService
                w = WalkinService.create(walkin_name, source="weighing", session=s)
                AuditService.record("party.register", "party", w["id"],
                                    f"Walk-in {w['code']} {w['name']!r} registered at the scale", session=s)
                party_id, who = w["id"], f"{w['name']} ({w['code']})"
            elif is_shared_walkin(party_id, s):
                raise ValueError("Pick or add the walk-in first.")
            else:
                p = s.get(Party, int(party_id))
                if p is None or not p.is_active:
                    raise ValueError("Select a registered customer or a walk-in first.")
                who = p.display_name + (f" ({p.walkin_code})" if p.walkin_code else "")
            walkin_name = None
            t = WeighTicket(party_id=int(party_id), party_role=party_role, status="open",
                            weigher_user_id=_uid(), walkin_name=walkin_name)
            s.add(t)
            s.flush()
            t.ticket_no = _ticket_no(t.id)
            AuditService.record("weigh.create", "weigh_ticket", int(t.id),
                                f"Started {t.ticket_no} for {who!r}", session=s)
            s.commit()
            return int(t.id)

    @staticmethod
    @require_role(*WEIGH_ROLES)
    def add_line(ticket_id: int, product_id: int, area: str = "", grade: str = "") -> int:
        with get_session() as s:
            t = WeighService._load_ticket(s, ticket_id)
            WeighService._assert_can_edit(t)
            prod = s.get(Product, int(product_id))
            if prod is None or prod.product_type != "crops" or not prod.is_active:
                raise ValueError("Select a crop product.")
            order = (s.query(func.coalesce(func.max(WeighTicketLine.sort_order), 0))
                     .filter(WeighTicketLine.ticket_id == t.id).scalar() or 0) + 1
            line = WeighTicketLine(ticket_id=t.id, product_id=prod.id, sort_order=order,
                                   area=(area or "").strip() or None, grade=(grade or "").strip() or None)
            s.add(line)
            s.flush()
            s.commit()
            return int(line.id)

    @staticmethod
    @require_role(*ANY_STAFF)
    def record_round(line_id: int, bags: float, weight_kg: float) -> Dict[str, Any]:
        """Record one round. A weigher does this on their own open ticket; admin/cashier may add a
        missed round while verifying a submitted one."""
        WeighService._validate_round(bags, weight_kg)
        with get_session() as s:
            line = s.get(WeighTicketLine, int(line_id))
            if line is None:
                raise ValueError("Line not found.")
            t = WeighService._load_ticket(s, line.ticket_id)
            WeighService._assert_can_edit(t)
            nxt = (s.query(func.coalesce(func.max(WeighRound.round_no), 0))
                   .filter(WeighRound.line_id == line.id).scalar() or 0) + 1
            r = WeighRound(line_id=line.id, round_no=nxt, bags=_f(bags), weight_kg=_f(weight_kg),
                           recorded_by_user_id=_uid())
            s.add(r)
            s.flush()
            if t.status == "submitted":
                AuditService.record("weigh.round_added", "weigh_ticket", int(t.id),
                                    f"{t.ticket_no}: round {nxt} added ({_f(bags):g} bags, {_f(weight_kg):,.2f} kg)",
                                    session=s)
            out = {"id": int(r.id), "round_no": nxt, "bags": _f(bags), "weight_kg": _f(weight_kg)}
            s.commit()
            return out

    @staticmethod
    @require_role(*ANY_STAFF)
    def remove_round(round_id: int) -> None:
        with get_session() as s:
            r = s.get(WeighRound, int(round_id))
            if r is None:
                raise ValueError("Round not found.")
            line = s.get(WeighTicketLine, r.line_id)
            t = WeighService._load_ticket(s, line.ticket_id)
            WeighService._assert_can_edit(t)
            if t.status == "submitted":
                AuditService.record("weigh.round_removed", "weigh_ticket", int(t.id),
                                    f"{t.ticket_no}: round {r.round_no} removed ({_f(r.bags):g} bags, {_f(r.weight_kg):,.2f} kg)",
                                    session=s)
            s.delete(r)
            s.flush()
            # keep round numbers 1..n with no gaps
            for i, rr in enumerate(s.query(WeighRound).filter(WeighRound.line_id == line.id)
                                   .order_by(WeighRound.round_no).all(), start=1):
                rr.round_no = i
            s.commit()

    @staticmethod
    @require_role(*ANY_STAFF)
    def remove_line(line_id: int) -> None:
        with get_session() as s:
            line = s.get(WeighTicketLine, int(line_id))
            if line is None:
                return
            t = WeighService._load_ticket(s, line.ticket_id)
            WeighService._assert_can_edit(t)
            s.delete(line)
            s.commit()

    @staticmethod
    @require_role(*ANY_STAFF)
    def update_round(round_id: int, bags: Optional[float] = None, weight_kg: Optional[float] = None) -> None:
        """Correct a round: the weigher on their own still-open ticket, admin/cashier while verifying."""
        with get_session() as s:
            r = s.get(WeighRound, int(round_id))
            if r is None:
                raise ValueError("Round not found.")
            line = s.get(WeighTicketLine, r.line_id)
            t = WeighService._load_ticket(s, line.ticket_id)
            WeighService._assert_can_edit(t)
            new_bags = _f(bags) if bags is not None else _f(r.bags)
            new_kg = _f(weight_kg) if weight_kg is not None else _f(r.weight_kg)
            WeighService._validate_round(new_bags, new_kg)
            if abs(new_bags - _f(r.bags)) > 1e-9 or abs(new_kg - _f(r.weight_kg)) > 1e-9:
                AuditService.record(
                    "weigh.round_edited", "weigh_ticket", int(t.id),
                    f"{t.ticket_no} round {r.round_no}: {_f(r.bags):g} bags/{_f(r.weight_kg):,.2f} kg -> "
                    f"{new_bags:g} bags/{new_kg:,.2f} kg", session=s)
                r.bags, r.weight_kg, r.edited_by_user_id = new_bags, new_kg, _uid()
            s.commit()

    @staticmethod
    @require_role(*INTAKE_ROLES)
    def set_line_area_grade(line_id: int, area: str = "", grade: str = "") -> None:
        with get_session() as s:
            line = s.get(WeighTicketLine, int(line_id))
            if line is None:
                raise ValueError("Line not found.")
            WeighService._assert_can_edit(WeighService._load_ticket(s, line.ticket_id))
            line.area = (area or "").strip() or None
            line.grade = (grade or "").strip() or None
            s.commit()

    @staticmethod
    @require_role(*WEIGH_ROLES)
    def submit_ticket(ticket_id: int, receipt_type: str = "weighing") -> Dict[str, Any]:
        """Weigher is done: lock the ticket and hand it to the cashier/admin."""
        receipt_type = (receipt_type or "weighing").strip().lower()
        if receipt_type not in RECEIPT_TYPES:
            raise ValueError("Choose a receipt type.")
        with get_session() as s:
            t = WeighService._load_ticket(s, ticket_id, lock=True)
            WeighService._assert_can_edit(t)
            if t.status != "open":
                raise ValueError("This ticket was already submitted.")
            empties = [ln for ln in t.lines if not ln.rounds]
            for ln in empties:
                s.delete(ln)
            s.flush()
            if len(empties) == len(t.lines) or not t.lines:
                raise ValueError("Record at least one round before finishing.")
            unpriced = [ln.product.name if ln.product else "a product" for ln in t.lines
                        if ln.rounds and _f(ln.weigher_price if ln.weigher_price is not None else ln.unit_price) <= 0]
            if unpriced:
                raise ValueError("Set the price per kg before submitting: " + ", ".join(unpriced) + ".")
            for ln in t.lines:
                if ln.rounds:
                    if ln.weigher_price is None and ln.unit_price is not None:
                        ln.weigher_price = ln.unit_price
                    elif ln.unit_price is None and ln.weigher_price is not None:
                        ln.unit_price = ln.weigher_price
            t.status = "submitted"
            t.submitted_at = datetime.now()
            t.receipt_type = receipt_type
            tb, tk = WeighService._totals(t)
            AuditService.record("weigh.submit", "weigh_ticket", int(t.id),
                                f"{t.ticket_no} submitted: {tb:g} bags, {tk:,.2f} kg", session=s)
            s.commit()
        return WeighService.get_ticket(ticket_id, for_weigher=True)

    @staticmethod
    @require_role(*ANY_STAFF)
    def cancel_ticket(ticket_id: int, reason: str = "") -> None:
        with get_session() as s:
            t = WeighService._load_ticket(s, ticket_id, lock=True)
            if t.status in ("finalized", "cancelled"):
                raise ValueError(f"This ticket is already {t.status}.")
            if _is_weigher() and int(t.weigher_user_id) != _uid():
                raise PermissionDenied("Only your own tickets can be removed.")
            t.status = "cancelled"
            t.cancelled_by_user_id = _uid()
            t.cancel_reason = (reason or "").strip()[:255] or None
            AuditService.record("weigh.cancel", "weigh_ticket", int(t.id),
                                f"{t.ticket_no} cancelled" + (f": {t.cancel_reason}" if t.cancel_reason else ""),
                                session=s)
            s.commit()

    # ------------------------------------------------------------------ routing: weighed for the wrong person
    @staticmethod
    @require_role(*ANY_STAFF)
    def reassign_ticket(ticket_id: int, new_party_id: Optional[int] = None, new_walkin_name: str = "",
                        new_walkin_phone: str = "", reason: str = "") -> Dict[str, Any]:
        """
        Everything on this weighing belongs to someone else: move the whole ticket (every product weighed) to another
        customer / supplier / walk-in - an existing one, or a brand-new walk-in made from a name.

        Before it is finalized this just changes whose ticket it is. After finalizing, only an admin may do it, and only
        while nothing has been paid, returned or set off against the purchase (void those first): the purchase and its
        stock record move to the new person. The move is written to the audit log and the ticket notes.
        """
        from database.models.advance_allocations import AdvanceAllocation
        from database.models.document_offset import DocumentOffset
        from database.models.payment import Payment
        from database.models.purchase import Purchase
        from database.models.purchase_item import PurchaseItem
        from database.models.purchase_price_adjustment import PurchasePriceAdjustment
        from database.models.purchase_return import PurchaseReturn
        from database.models.stock_movement import StockMovement
        from database.services.walkin_service import WalkinService

        with get_session() as s:
            t = WeighService._load_ticket(s, ticket_id, lock=True)
            if t.status == "cancelled":
                raise ValueError("This ticket was removed - there is nothing to move.")
            if _is_weigher() and int(t.weigher_user_id) != _uid():
                raise PermissionDenied("Only your own tickets can be moved.")
            if t.status == "finalized":
                if current_role() not in ("admin", "pm"):
                    raise PermissionDenied("Once it is finalized only an admin can move a weighing to another person.")
            old = s.get(Party, int(t.party_id))
            old_label = (old.display_name + (f" ({old.walkin_code})" if old and old.walkin_code else "")) if old else "?"

            # ---- who it goes to
            if new_party_id:
                new = s.get(Party, int(new_party_id))
                if new is None or not new.is_active or is_shared_walkin(new.id, s):
                    raise ValueError("Pick a customer, supplier or walk-in to move it to.")
                if int(new.id) == int(t.party_id):
                    raise ValueError("That is the same person it is already on.")
            elif (new_walkin_name or "").strip():
                made = WalkinService.create(new_walkin_name, new_walkin_phone, source="weighing", session=s)
                new = s.get(Party, int(made["id"]))
                AuditService.record("party.register", "party", int(new.id),
                                    f"Walk-in {new.walkin_code} {new.display_name!r} registered at the scale", session=s)
            else:
                raise ValueError("Pick who it should move to, or type a walk-in's name.")
            new_label = new.display_name + (f" ({new.walkin_code})" if new.walkin_code else "")

            # ---- a finalized weighing is a purchase: only while nothing hangs on it
            if t.status == "finalized" and t.purchase_id:
                pid = int(t.purchase_id)
                item_ids = [int(i) for (i,) in s.query(PurchaseItem.id).filter(PurchaseItem.purchase_id == pid)]
                busy = []
                if s.query(Payment.id).filter(Payment.entity_type == "purchase", Payment.entity_id == pid,
                                              Payment.status != "voided").first():
                    busy.append("a payment")
                if s.query(AdvanceAllocation.id).filter(AdvanceAllocation.entity_type == "purchase",
                                                        AdvanceAllocation.entity_id == pid).first():
                    busy.append("an advance applied to it")
                if s.query(PurchaseReturn.id).filter(PurchaseReturn.purchase_id == pid).first():
                    busy.append("a return")
                if s.query(PurchasePriceAdjustment.id).filter(PurchasePriceAdjustment.purchase_id == pid).first():
                    busy.append("a price adjustment")
                if s.query(DocumentOffset.id).filter(DocumentOffset.purchase_id == pid).first():
                    busy.append("a set-off")
                if busy:
                    raise ValueError(f"The purchase already has {', '.join(busy)}. Void or reverse that first, "
                                     "then move the weighing.")
                pur = s.get(Purchase, pid)
                pur.supplier_party_id, pur.walkin_name = int(new.id), None
                if item_ids:
                    s.query(StockMovement).filter(StockMovement.reference_type == "purchase_item",
                                                  StockMovement.reference_id.in_(item_ids)) \
                        .update({StockMovement.party_id: int(new.id)}, synchronize_session=False)
                if t.party_role == "supplier" and new.party_type != "walkin" and not new.is_supplier:
                    new.is_supplier = True

            # ---- the ticket itself
            t.party_id, t.walkin_name = int(new.id), None
            if new.party_type == "walkin":
                t.party_role = "customer"
            elif new.is_supplier and not new.is_customer:
                t.party_role = "supplier"
            elif new.is_customer and not new.is_supplier:
                t.party_role = "customer"
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
            line = f"[{stamp}] moved from {old_label} to {new_label}" + (f": {reason.strip()}" if (reason or "").strip() else "")
            t.notes = ((t.notes + "\n") if t.notes else "") + line
            AuditService.record("weigh.reassign", "weigh_ticket", int(t.id), f"{t.ticket_no} {line[line.index(']') + 2:]}",
                                session=s)
            s.commit()
            tid = int(t.id)
        return WeighService.get_ticket(tid)

    # ------------------------------------------------------------------ reading
    @staticmethod
    def _totals(t: WeighTicket):
        bags = sum(_f(r.bags) for ln in t.lines for r in ln.rounds)
        kg = sum(_f(r.weight_kg) for ln in t.lines for r in ln.rounds)
        return bags, kg

    @staticmethod
    def _eager(q):
        """Load a ticket query's lines, rounds, products and party in a handful of queries, not one per row."""
        from sqlalchemy.orm import joinedload, selectinload
        return q.options(selectinload(WeighTicket.lines).selectinload(WeighTicketLine.rounds),
                         selectinload(WeighTicket.lines).joinedload(WeighTicketLine.product),
                         joinedload(WeighTicket.party))

    @staticmethod
    def _prefetch(s, tickets) -> Dict[str, Any]:
        """What a list of tickets needs beyond the tickets themselves, fetched once for all of them:
        user names, the finalized ones' purchase balances and the prices now in force on those purchases."""
        from database.services.document_balance import document_balances
        from database.services.purchase_adjustment_service import PurchaseAdjustmentService
        uids = {int(u) for t in tickets for u in (t.weigher_user_id, t.finalized_by_user_id) if u}
        users = {int(u.id): u.username for u in s.query(User).filter(User.id.in_(sorted(uids) or [0])).all()}
        for uid in uids:
            users.setdefault(uid, "")
        pids = sorted({int(t.purchase_id) for t in tickets if t.purchase_id})
        return {"users": users,
                "balances": document_balances(s, "purchase", pids) if pids else {},
                "line_prices": PurchaseAdjustmentService.line_prices_many(s, pids)}

    @staticmethod
    def _ticket_dict(s, t: WeighTicket, *, with_prices: bool, ctx: Optional[Dict[str, Any]] = None,
                     for_weigher: Optional[bool] = None) -> Dict[str, Any]:
        """One ticket as a dict. `ctx` (from _prefetch) lets a list of tickets share its lookups."""
        users = ctx["users"] if ctx else {}          # shared across a list, so a missing user is looked up once

        def uname(uid):
            if not uid:
                return ""
            if uid not in users:
                u = s.get(User, int(uid))
                users[uid] = u.username if u else ""
            return users[uid]

        lines, total_amt = [], 0.0
        for ln in t.lines:
            kg = sum(_f(r.weight_kg) for r in ln.rounds)
            bags = sum(_f(r.bags) for r in ln.rounds)
            price = _f(ln.unit_price) if ln.unit_price is not None else None
            amount = round(kg * price, 2) if (with_prices and price is not None) else None
            if amount:
                total_amt += amount
            wp = ln.weigher_price if ln.weigher_price is not None else ln.unit_price     # older rows: same as theirs
            wprice = _f(wp) if wp is not None else None
            lines.append({
                "weigher_price": wprice if with_prices else None,
                "weigher_amount": round(kg * wprice, 2) if (with_prices and wprice is not None) else None,
                "id": int(ln.id), "product_id": int(ln.product_id),
                "product_name": ln.product.name if ln.product else "", "sku": (ln.product.sku if ln.product else "") or "",
                "area": ln.area or "", "grade": ln.grade or "",
                "bags": bags, "kg": kg,
                "unit_price": price if with_prices else None,
                "amount": amount,
                "rounds": [{"id": int(r.id), "round_no": int(r.round_no), "bags": _f(r.bags),
                            "weight_kg": _f(r.weight_kg), "created_at": r.created_at,
                            "edited": bool(r.edited_by_user_id)} for r in ln.rounds],
            })
        if with_prices and t.purchase_id:
            # prices edited after finalizing live on the purchase: show the price now in force on each line
            from database.services.purchase_adjustment_service import PurchaseAdjustmentService
            weighed = [d for d, ln in zip(lines, t.lines) if ln.rounds]
            now_prices = (ctx["line_prices"].get(int(t.purchase_id), []) if ctx else
                          PurchaseAdjustmentService.line_prices(int(t.purchase_id), session=s))
            if len(now_prices) == len(weighed):
                total_amt = 0.0
                for d, p in zip(weighed, now_prices):
                    d["unit_price"] = p["rate"]
                    d["amount"] = round(d["kg"] * p["rate"], 2)
                    total_amt += d["amount"]
        # Two prices live side by side: the weigher's own, and the one intake confirms (the purchase's, once
        # finalized). A weigher always sees their own; everyone else sees the confirmed one.
        weigher_total = round(sum((d["weigher_amount"] or 0) for d in lines), 2) if with_prices else None
        confirmed_total = round(total_amt, 2) if with_prices else None
        for d in lines:
            d["confirmed_price"], d["confirmed_amount"] = d["unit_price"], d["amount"]
        is_w = for_weigher if for_weigher is not None else _is_weigher()
        if with_prices and is_w:
            for d in lines:
                if d["weigher_price"] is not None:
                    d["unit_price"], d["amount"] = d["weigher_price"], d["weigher_amount"]
            total_amt = weigher_total
        tb, tk = WeighService._totals(t)
        payment = {"status": "Unpaid", "paid": 0.0, "balance": round(total_amt, 2), "total": round(total_amt, 2)}
        if with_prices and t.purchase_id:                       # finalized: the real purchase's position
            from database.models.purchase import Purchase
            from database.services.purchase_adjustment_service import PurchaseAdjustmentService
            b = ctx["balances"].get(int(t.purchase_id)) if ctx else None
            if b is not None:
                n = {"balance": b.balance, "paid": b.settled, "net_total": b.net_total}
            else:
                pur = s.get(Purchase, int(t.purchase_id))
                n = PurchaseAdjustmentService._purchase_balance(s, pur) if pur is not None else None
            if n is not None:
                if is_w:
                    # Weigher's view keeps ONLY the weigher's own total & balance;
                    # Admin/Cashier price edits never overwrite the weigher's amounts.
                    w_tot = round(weigher_total or 0.0, 2)
                    w_paid = round(n["paid"], 2)
                    w_bal = max(round(w_tot - w_paid, 2), 0.0)
                    payment = {
                        "status": "Paid" if w_bal <= 0.005 else ("Part paid" if w_paid > 0.005 else "Unpaid"),
                        "paid": w_paid, "balance": w_bal, "total": w_tot,
                    }
                else:
                    payment = {"status": "Paid" if n["balance"] <= 0.005 else ("Part paid" if n["paid"] > 0.005 else "Unpaid"),
                               "paid": round(n["paid"], 2), "balance": round(n["balance"], 2),
                               "total": round(n["net_total"], 2)}
        return {
            "payment": payment,
            "id": int(t.id), "ticket_no": t.ticket_no or _ticket_no(t.id), "status": t.status,
            "party_id": int(t.party_id), "party_name": t.walkin_name or (t.party.display_name if t.party else ""),
            "walkin_name": t.walkin_name or "",
            "party_code": (t.party.walkin_code if t.party else "") or "",
            "party_phone": (t.party.phone if t.party else "") or "", "party_role": t.party_role,
            "weigher_user_id": int(t.weigher_user_id), "weigher_name": uname(t.weigher_user_id),
            "created_at": t.created_at, "submitted_at": t.submitted_at, "receipt_type": t.receipt_type or "weighing",
            "notes": t.notes or "", "purchase_id": int(t.purchase_id) if t.purchase_id else None,
            "finalized_at": t.finalized_at, "finalized_by": uname(t.finalized_by_user_id),
            "cancel_reason": t.cancel_reason or "",
            "total_bags": tb, "total_kg": tk,
            "total_amount": round(total_amt, 2) if with_prices else None,
            "weigher_total": weigher_total, "confirmed_total": confirmed_total,
            "is_walkin": bool(t.walkin_name) or bool(t.party is not None and t.party.party_type == "walkin"),
            "lines": lines,
        }

    @staticmethod
    @require_role(*ANY_STAFF)
    def get_ticket(ticket_id: int, for_weigher: Optional[bool] = None) -> Dict[str, Any]:
        with get_session() as s:
            t = WeighService._eager(s.query(WeighTicket).filter(WeighTicket.id == int(ticket_id))).first()
            if t is None:
                raise ValueError("Ticket not found.")
            if _is_weigher() and int(t.weigher_user_id) != _uid():
                raise PermissionDenied("This is another weigher's ticket.")
            return WeighService._ticket_dict(s, t, with_prices=True, ctx=WeighService._prefetch(s, [t]),
                                             for_weigher=for_weigher)

    @staticmethod
    @require_role(*ANY_STAFF)
    def list_tickets(status: Optional[Iterable[str]] = None, mine_only: bool = False,
                     limit: int = 300, since: Optional[datetime] = None, search: str = "",
                     date_from: Optional[datetime] = None, date_to: Optional[datetime] = None,
                     walkins: Optional[bool] = None,
                     for_weigher: Optional[bool] = None) -> List[Dict[str, Any]]:
        """Summaries, newest first (with amounts). A weigher only ever sees their own tickets.
        `since` keeps only tickets started at or after that moment (the weigher's screen passes today's midnight).
        `search` matches the ticket number, the person's name / phone / walk-in code, or a product on it;
        `date_from` / `date_to` keep tickets whose shown date and time (submitted, else started) falls in the range;
        `walkins` True / False keeps only walk-ins / only registered customers and suppliers."""
        statuses = [x for x in ([status] if isinstance(status, str) else list(status or [])) if x in STATUSES]
        with get_session() as s:
            q = s.query(WeighTicket)
            if statuses:
                q = q.filter(WeighTicket.status.in_(statuses))
            if since is not None:
                q = q.filter(WeighTicket.created_at >= since)
            if mine_only or _is_weigher():
                q = q.filter(WeighTicket.weigher_user_id == _uid())
            shown = func.coalesce(WeighTicket.submitted_at, WeighTicket.created_at)
            if date_from is not None:
                q = q.filter(shown >= date_from)
            if date_to is not None:
                q = q.filter(shown <= date_to)
            if walkins is not None:
                is_w = or_(WeighTicket.walkin_name.isnot(None) & (WeighTicket.walkin_name != ""),
                           WeighTicket.party_id.in_(s.query(Party.id).filter(Party.party_type == "walkin")))
                q = q.filter(is_w if walkins else ~is_w)
            text = (search or "").strip().lower()
            if text:
                like = f"%{text}%"
                from database.models.weigh_ticket import WeighTicketLine as _L
                q = q.filter(or_(
                    func.lower(func.coalesce(WeighTicket.ticket_no, "")).like(like),
                    func.lower(func.coalesce(WeighTicket.walkin_name, "")).like(like),
                    WeighTicket.party_id.in_(s.query(Party.id).filter(or_(
                        func.lower(func.coalesce(Party.display_name, "")).like(like),
                        func.lower(func.coalesce(Party.phone, "")).like(like),
                        func.lower(func.coalesce(Party.walkin_code, "")).like(like)))),
                    WeighTicket.id.in_(s.query(_L.ticket_id).join(Product, Product.id == _L.product_id)
                                       .filter(func.lower(Product.name).like(like)))))
            tickets = WeighService._eager(q).order_by(WeighTicket.id.desc()).limit(int(limit)).all()
            ctx = WeighService._prefetch(s, tickets)
            out = []
            for t in tickets:
                d = WeighService._ticket_dict(s, t, with_prices=True, ctx=ctx, for_weigher=for_weigher)
                d.pop("lines", None)
                d["products"] = ", ".join(sorted({ln.product.name for ln in t.lines if ln.product}))
                out.append(d)
            return out

    @staticmethod
    @require_role(*ANY_STAFF)
    def count_awaiting() -> int:
        with get_session() as s:
            return int(s.query(func.count(WeighTicket.id)).filter(WeighTicket.status == "submitted").scalar() or 0)

    # ------------------------------------------------------------------ admin / cashier: price + finalize
    @staticmethod
    def _price_line(s, line: WeighTicketLine, price: float, for_weigher: Optional[bool] = None) -> None:
        t = WeighService._load_ticket(s, line.ticket_id)
        if t.status in ("finalized", "cancelled"):
            raise ValueError(f"This ticket is {t.status}.")
        weigher = for_weigher if for_weigher is not None else _is_weigher()
        if weigher:
            WeighService._assert_can_edit(t)               # their own ticket only
        if _f(line.unit_price) != price:
            AuditService.record("weigh.price", "weigh_ticket", int(t.id),
                                f"{t.ticket_no}: {line.product.name if line.product else 'line'} "
                                f"{'priced by the weigher' if weigher else 'confirmed'} at {price:,.2f}/kg"
                                + ("" if weigher or line.weigher_price is None
                                   else f" (weigher's price {_f(line.weigher_price):,.2f})"), session=s)
        if weigher:
            old_wp = line.weigher_price
            line.weigher_price = price                    # weigher's own price: completely independent
            # Seed intake's starting unit_price only if Admin/Cashier hasn't set a separate price yet
            if line.unit_price is None or (old_wp is not None and abs(_f(line.unit_price) - _f(old_wp)) <= 0.005):
                line.unit_price = price
        else:
            # Admin/Cashier price edit: NEVER alters weigher_price (theirs is theirs, his is his)
            if line.weigher_price is None:
                line.weigher_price = line.unit_price
            line.unit_price = price

    @staticmethod
    @require_role(*ANY_STAFF)
    def set_line_price(line_id: int, unit_price: float, for_weigher: Optional[bool] = None) -> None:
        """Price per kg for one line: the weigher after weighing (own ticket), or admin/cashier at review."""
        price = _f(unit_price)
        if price <= 0:
            raise ValueError("Price per kg must be more than zero.")
        with get_session() as s:
            line = s.get(WeighTicketLine, int(line_id))
            if line is None:
                raise ValueError("Line not found.")
            WeighService._price_line(s, line, price, for_weigher=for_weigher)
            s.commit()

    @staticmethod
    @require_role(*ANY_STAFF)
    def set_ticket_prices(ticket_id: int, prices: Dict[int, float], for_weigher: Optional[bool] = None) -> None:
        """Price every line of a ticket at once ({line_id: price per kg}); nothing is saved unless all are valid."""
        prices = {int(k): _f(v) for k, v in (prices or {}).items()}
        with get_session() as s:
            t = WeighService._load_ticket(s, ticket_id)
            lines = [ln for ln in t.lines if ln.rounds]
            missing = [ln.product.name if ln.product else "a product" for ln in lines
                       if prices.get(int(ln.id), 0) <= 0]
            if missing:
                raise ValueError("Enter a price per kg for: " + ", ".join(missing) + ".")
            for ln in lines:
                WeighService._price_line(s, ln, prices[int(ln.id)], for_weigher=for_weigher)
            s.commit()

    @staticmethod
    @require_role(*INTAKE_ROLES)
    def pay_walkins(ticket_ids: Iterable[int], method: str = "cash") -> Dict[str, Any]:
        """
        Finalize and pay several walk-in weighings in one go: each ticket becomes its purchase at its current
        (confirmed) price and the whole amount is paid out with `method`. A ticket that cannot be done (not a
        walk-in, not awaiting intake, no price) is skipped with its reason; the others still go through.
        Returns {"paid": [{ticket_no, purchase_id, amount}], "failed": [{ticket_no, error}], "total"}.
        """
        from database.services.document_balance import document_balances
        from database.services.payment_service import PaymentService

        method = (method or "cash").strip().lower()
        paid, failed = [], []
        for tid in dict.fromkeys(int(x) for x in ticket_ids):
            no = _ticket_no(tid)
            try:
                with get_session() as s:
                    t = WeighService._load_ticket(s, tid)
                    no = t.ticket_no or no
                    walkin = bool(t.walkin_name) or (t.party is not None and t.party.party_type == "walkin")
                    status, party_id = t.status, int(t.party_id)
                if not walkin:
                    raise ValueError("Not a walk-in - pay it from its own profile.")
                if status != "submitted":
                    raise ValueError(f"It is {status}, not awaiting intake.")
                res = WeighService.finalize_ticket(tid)
                pid = int(res["purchase_id"])
                with get_session() as s:
                    owed = float(document_balances(s, "purchase", [pid])[pid].balance)
                if owed > 0.005:
                    PaymentService.record_purchase_payment(
                        pid, party_id, owed, _uid(), method=method, notes=f"Walk-in payment {no} (paid together)")
                paid.append({"ticket_no": no, "purchase_id": pid, "amount": round(owed, 2)})
            except Exception as e:
                failed.append({"ticket_no": no, "error": str(e)})
        total = round(sum(p["amount"] for p in paid), 2)
        if paid:
            AuditService.record("weigh.pay_walkins", "weigh_ticket", None,
                                f"{len(paid)} walk-in weighing(s) paid together ({method}): {total:,.2f}")
        return {"paid": paid, "failed": failed, "total": total}

    @staticmethod
    @require_role(*INTAKE_ROLES)
    def finalize_ticket(ticket_id: int, prices: Optional[Dict[int, float]] = None) -> Dict[str, Any]:
        """Confirm prices and turn the ticket into a real purchase (stock in, payable raised).
        Payment is taken afterwards through the normal purchase payment screen."""
        from database.services.purchase_service import PurchaseService

        prices = {int(k): _f(v) for k, v in (prices or {}).items()}
        with get_session() as s:
            t = WeighService._load_ticket(s, ticket_id, lock=True)       # row lock: no double-finalize
            if t.status != "submitted":
                raise ValueError(
                    "Only a submitted ticket can be finalized (this one is "
                    f"{'already finalized' if t.status == 'finalized' else t.status}).")
            items, note_bits = [], []
            for ln in t.lines:
                if not ln.rounds:
                    continue
                price = prices.get(int(ln.id), _f(ln.unit_price))
                if price <= 0:
                    raise ValueError(f"Confirm a price per kg for {ln.product.name if ln.product else 'every line'} first.")
                if ln.weigher_price is None:
                    ln.weigher_price = ln.unit_price         # the weigher's price stays as they set it
                ln.unit_price = price
                bags = sum(_f(r.bags) for r in ln.rounds)
                kg = sum(_f(r.weight_kg) for r in ln.rounds)
                tag = " / ".join(x for x in (ln.area, ln.grade and f"Grade {ln.grade}") if x)
                items.append({
                    "sku": ln.product.sku or "", "product_name": ln.product.name, "product_type": "crops",
                    "qty_bags": _bags_whole(bags), "total_weight_kg": round(kg, 2), "unit_cost": price,
                    "note": (f"{t.ticket_no}" + (f" - {tag}" if tag else ""))[:255],
                })
            if not items:
                raise ValueError("This ticket has nothing to finalize.")

            res = PurchaseService.record({
                "supplier_party_id": int(t.party_id),
                "created_by_user_id": _uid(),
                "items": items,
                "note": f"Weigh ticket {t.ticket_no} (weighed by {s.get(User, t.weigher_user_id).username})",
                "walkin_name": t.walkin_name or "",
                "auto_flag_supplier": t.party_role == "supplier",
            })
            t.status = "finalized"
            t.purchase_id = int(res["purchase_id"])
            t.finalized_by_user_id = _uid()
            t.finalized_at = datetime.now()
            AuditService.record("weigh.finalize", "weigh_ticket", int(t.id),
                                f"{t.ticket_no} finalized as purchase #{res['purchase_id']} "
                                f"({_f(res.get('total_amount')):,.2f})", session=s)
            s.commit()
            return {"purchase_id": int(res["purchase_id"]), "total_amount": _f(res.get("total_amount")),
                    "party_id": int(t.party_id)}
