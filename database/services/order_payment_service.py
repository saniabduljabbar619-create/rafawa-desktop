# database/services/order_payment_service.py
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy import func

from database.session import get_session
from database.models.order_payment import OrderPayment


class OrderPaymentService:
    """
    Payments against a Sales Order (or, later, a Purchase Order) -
    entirely within OrderPayment, never the shared Payment table, never
    PartyBalanceService. See OrderPayment's own docstring for the full
    isolation and shared-table reasoning.

    Only ever meaningful once an order is confirmed and genuinely
    priced - see _get_order_final_total below.
    """

    ZERO_EPS = 0.005

    @staticmethod
    def _get_order_final_total(order_type: str, order_id: int):
        """
        Resolves an order's own final total, based on order_type. Only
        "sales_order" exists today; adding Purchase Order support later
        means adding one branch here, not building a second, parallel
        payment service. Returns None if the order isn't confirmed/
        priced yet, or doesn't exist.
        """
        if order_type == "sales_order":
            from database.models.sales_order import SalesOrder
            with get_session() as s:
                order = s.get(SalesOrder, order_id)
                if not order:
                    raise ValueError("Sales Order not found.")
                if order.status != "confirmed":
                    # Not an error - "not yet priced" is a legitimate,
                    # expected state for a draft/in-transit order. Raising
                    # here instead of returning None used to short-circuit
                    # get_balance() before it could ever report
                    # status="not_yet_priced" - which is exactly the signal
                    # record_payment()'s is_advance branch depends on to
                    # allow a pre-confirmation advance through. Raising
                    # made every draft-order advance payment fail with
                    # this same message, regardless of is_advance.
                    return None
                return float(order.final_total_amount) if order.final_total_amount is not None else None
        if order_type == "purchase_order":
            from database.models.purchase_order import PurchaseOrder
            with get_session() as s:
                order = s.get(PurchaseOrder, order_id)
                if not order:
                    raise ValueError("Purchase Order not found.")
                if order.status != "confirmed":
                    # See the identical note in the sales_order branch above.
                    return None
                return float(order.final_total_amount) if order.final_total_amount is not None else None
        raise ValueError(f"Unsupported order_type: {order_type!r}")

    @staticmethod
    def get_balance(order_type: str, order_id: int) -> Dict:
        order_id = int(order_id or 0)
        total = OrderPaymentService._get_order_final_total(order_type, order_id)

        with get_session() as s:
            paid = float(
                s.query(func.coalesce(func.sum(OrderPayment.amount), 0))
                .filter(OrderPayment.order_type == order_type)
                .filter(OrderPayment.order_id == order_id)
                .filter(OrderPayment.status != "voided")
                .scalar() or 0.0
            )

        if total is None:
            return {
                "order_type": order_type, "order_id": order_id, "total": None,
                "paid": paid, "balance": None, "status": "not_yet_priced",
            }

        balance = max(total - paid, 0.0)
        if total <= OrderPaymentService.ZERO_EPS:
            status = "paid"
        elif paid <= OrderPaymentService.ZERO_EPS:
            status = "unpaid"
        elif balance > OrderPaymentService.ZERO_EPS:
            status = "partial"
        else:
            status = "paid"

        return {
            "order_type": order_type, "order_id": order_id, "total": total,
            "paid": paid, "balance": balance, "status": status,
        }

    @staticmethod
    def record_payment(order_type: str, order_id: int, amount: float, created_by_user_id: int,
                       method: str = "", notes: str = "", is_advance: bool = False) -> int:
        """
        Records a payment against an order. Normally only meaningful once
        an order is confirmed and genuinely priced (see
        _get_order_final_total) - the balance check below caps the
        amount against what's actually still owed.

        is_advance=True is the one deliberate exception: money the
        supplier/company was actually handed at DRAFT creation time,
        before any final price exists to validate against. There's
        nothing to cap it against yet, so it's recorded as-is and simply
        counts toward `paid` the moment get_balance() has a real total
        to subtract against (get_balance already sums every non-voided
        OrderPayment row regardless of order status, so this reconciles
        itself automatically at confirmation - no separate merge step
        needed). Tagged in `notes` rather than a new column, so it's
        visible in the payment history without a schema change.
        """
        order_id = int(order_id or 0)
        amount = float(amount or 0.0)
        created_by_user_id = int(created_by_user_id or 0)

        if order_id <= 0:
            raise ValueError("order_id is required.")
        if amount <= 0:
            raise ValueError("amount must be greater than zero.")
        if created_by_user_id <= 0:
            raise ValueError("created_by_user_id is required.")

        bal = OrderPaymentService.get_balance(order_type, order_id)
        if bal["status"] == "not_yet_priced":
            if not is_advance:
                raise ValueError(
                    "This order isn't confirmed yet - there's no final price "
                    "to pay against until it is."
                )
            # No cap possible yet - recorded as entered, reconciled once confirmed.
        elif amount > bal["balance"] + OrderPaymentService.ZERO_EPS:
            raise ValueError(
                f"Amount (\u20a6{amount:,.2f}) exceeds the remaining "
                f"balance (\u20a6{bal['balance']:,.2f})."
            )

        notes = (notes or "").strip()
        if is_advance:
            tag = "Advance (paid at order creation)"
            notes = f"{tag} - {notes}" if notes else tag

        with get_session() as s:
            pay = OrderPayment(
                order_type=order_type,
                order_id=order_id,
                amount=amount,
                method=(method or "").strip() or None,
                notes=notes or None,
                created_by_user_id=created_by_user_id,
            )
            s.add(pay)
            s.flush()
            return int(pay.id)

    @staticmethod
    def list_payments(order_type: str, order_id: int) -> List[Dict]:
        order_id = int(order_id or 0)
        with get_session() as s:
            from database.models.user import User
            rows = (
                s.query(OrderPayment, User.username)
                .join(User, User.id == OrderPayment.created_by_user_id)
                .filter(OrderPayment.order_type == order_type)
                .filter(OrderPayment.order_id == order_id)
                .order_by(OrderPayment.created_at.desc(), OrderPayment.id.desc())
                .all()
            )
            return [
                {
                    "id": int(p.id), "amount": float(p.amount or 0),
                    "method": p.method or "", "notes": p.notes or "",
                    "status": p.status, "created_at": p.created_at,
                    "created_by": username,
                }
                for p, username in rows
            ]

    @staticmethod
    def _restore_linked_advances(session, payment_id: int) -> tuple[List[int], float]:
        """Restore any OrderMoney advance rows applied to this payment back to available ('completed')."""
        from database.models.order_money import OrderMoney
        linked = (
            session.query(OrderMoney)
            .filter(
                OrderMoney.applied_payment_id == int(payment_id),
                OrderMoney.status == "applied",
            )
            .all()
        )
        restored_ids: List[int] = []
        restored_amt = 0.0
        for adv in linked:
            adv.status = "completed"
            adv.applied_payment_id = None
            adv.order_id = None
            restored_ids.append(int(adv.id))
            restored_amt += float(adv.amount or 0.0)
        return restored_ids, round(restored_amt, 2)

    @staticmethod
    def void_order_payments_in_session(
        session,
        order_type: str,
        order_id: int,
        voided_by_user_id: int,
        reason: str,
    ) -> Dict:
        """
        Void all active OrderPayment rows on an order (e.g. when reverting or cancelling)
        and restore any linked OrderMoney advances back to available ('completed') in the
        same transaction so every balance returns to its exact pre-order state.
        """
        active_pays = (
            session.query(OrderPayment)
            .filter(
                OrderPayment.order_type == order_type,
                OrderPayment.order_id == int(order_id),
                OrderPayment.status != "voided",
            )
            .all()
        )
        voided_count = 0
        voided_total = 0.0
        restored_ids: List[int] = []
        restored_amt = 0.0
        now = datetime.now()
        for pay in active_pays:
            pay.status = "voided"
            pay.voided_at = now
            pay.voided_by_user_id = int(voided_by_user_id)
            pay.void_reason = reason
            voided_count += 1
            voided_total += float(pay.amount or 0.0)
            r_ids, r_amt = OrderPaymentService._restore_linked_advances(session, int(pay.id))
            restored_ids.extend(r_ids)
            restored_amt += r_amt
        return {
            "voided_payments": voided_count,
            "voided_amount": round(voided_total, 2),
            "restored_advance_ids": restored_ids,
            "restored_advance_amount": round(restored_amt, 2),
        }

    @staticmethod
    def void_payment(payment_id: int, voided_by_user_id: int, reason: str = "") -> Dict:
        """
        Deliberately stricter than the main Payment table's void_payment:
        a reason is required here, not optional. Sales/Purchase Order
        payments are large, infrequent, high-value transactions - a void
        without an explained reason leaves a real gap in exactly the
        history that matters most for these.

        If this payment came from an applied OrderMoney advance, that advance
        is atomically restored to status='completed' (available) so the partner's
        advance balance returns to what it was before the payment was applied.
        """
        from database.services.audit_service import AuditService

        payment_id = int(payment_id or 0)
        voided_by_user_id = int(voided_by_user_id or 0)
        reason = (reason or "").strip()
        if not reason:
            raise ValueError(
                "A reason is required to void this payment - this "
                "history is too important to leave unexplained."
            )

        with get_session() as s:
            pay = s.get(OrderPayment, payment_id)
            if not pay:
                raise ValueError("Payment not found.")
            if pay.status == "voided":
                # Self-heal any legacy advance still stuck as 'applied' for an already-voided payment
                restored_ids, restored_amt = OrderPaymentService._restore_linked_advances(s, payment_id)
                return {
                    "ok": True,
                    "payment_id": payment_id,
                    "already_voided": True,
                    "restored_advance_ids": restored_ids,
                    "restored_advance_amount": restored_amt,
                }

            pay.status = "voided"
            pay.voided_at = datetime.now()
            pay.voided_by_user_id = voided_by_user_id
            pay.void_reason = reason
            restored_ids, restored_amt = OrderPaymentService._restore_linked_advances(s, payment_id)

            summary = f"Voided {pay.order_type}#{pay.order_id} payment {float(pay.amount or 0):,.2f}: {reason}"
            if restored_ids:
                summary += f" (restored advance #{restored_ids[0]}: {restored_amt:,.2f})"
            AuditService.record(
                "order_payment.void",
                "order_payment",
                payment_id,
                summary,
                {
                    "order_type": pay.order_type,
                    "order_id": int(pay.order_id),
                    "amount": float(pay.amount or 0),
                    "reason": reason,
                    "restored_advance_ids": restored_ids,
                    "restored_advance_amount": restored_amt,
                },
                session=s,
            )

        return {
            "ok": True,
            "payment_id": payment_id,
            "restored_advance_ids": restored_ids,
            "restored_advance_amount": restored_amt,
        }