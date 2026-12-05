"""Regression tests for Customer Profile Closing Tab remaining balances & Option C date/time filter."""
from __future__ import annotations

from datetime import datetime, timedelta

from database.models.advance import Advance
from database.models.advance_allocations import AdvanceAllocation
from database.models.payment import Payment
from database.models.purchase import Purchase
from database.models.sale import Sale
from database.services.advance_service import AdvanceService
from database.services.closing_service import ClosingService
from database.services.party_balance_service import PartyBalanceService
from database.services.payment_service import PaymentService
from database.services.purchase_service import PurchaseService
from database.session import get_session
from tests.conftest import ADMIN_ID, CASHIER_A, CROP_ID, CUSTOMER_ID, make_sale


def _make_purchase(party_id: int, kg: float = 1000.0, cost: float = 100.0) -> int:
    return PurchaseService.record({
        "supplier_party_id": party_id,
        "created_by_user_id": CASHIER_A,
        "items": [{
            "sku": "CROP-MAIZE",
            "product_name": "Maize",
            "product_type": "crops",
            "qty_bags": 10,
            "total_weight_kg": kg,
            "unit_cost": cost,
        }],
    })["purchase_id"]


def test_point_in_time_remaining_balances_and_window_filter():
    t1 = datetime(2026, 11, 1, 10, 0, 0)
    t2 = datetime(2026, 11, 10, 14, 30, 0)
    t3 = datetime(2026, 11, 20, 9, 15, 0)

    # Create T1 documents for CUSTOMER_ID
    pid1 = _make_purchase(CUSTOMER_ID, kg=1000.0, cost=100.0)  # 100,000 payable
    sid1 = make_sale(
        items=[{"product_id": CROP_ID, "qty_bags": 8, "total_weight_kg": 800, "unit_price": 100}],
        buyer=CUSTOMER_ID,
    )["sale_id"]  # 80,000 receivable
    adv_in = AdvanceService.record_advance_in(CUSTOMER_ID, 50000.0, ADMIN_ID)
    adv_out = AdvanceService.record_advance_out(CUSTOMER_ID, 40000.0, ADMIN_ID)
    adv_in_id = int(adv_in["advance_id"]) if isinstance(adv_in, dict) else int(adv_in)
    adv_out_id = int(adv_out["advance_id"]) if isinstance(adv_out, dict) else int(adv_out)

    # Backdate T1 documents to t1
    with get_session() as s:
        p = s.query(Purchase).get(pid1)
        p.created_at = t1
        p.completed_at = t1
        sa = s.query(Sale).get(sid1)
        sa.created_at = t1
        sa.completed_at = t1
        ai = s.query(Advance).get(adv_in_id)
        ai.created_at = t1
        ao = s.query(Advance).get(adv_out_id)
        ao.created_at = t1

    # Record T2 settlements:
    # - 30,000 cash payment on Purchase 1
    # - 20,000 Advance IN allocation on Sale 1
    # - 15,000 Advance OUT allocation on Purchase 1
    pay_res = PaymentService.record_purchase_payment(pid1, CUSTOMER_ID, 30000.0, ADMIN_ID, method="cash")
    pay_id = int(pay_res["payment_id"]) if isinstance(pay_res, dict) else int(pay_res)

    with get_session() as s:
        pay = s.query(Payment).get(pay_id)
        if pay:
            pay.created_at = t2

        alloc_sale = AdvanceAllocation(
            advance_id=adv_in_id,
            entity_type="sale",
            entity_id=sid1,
            amount=20000.0,
            created_at=t2,
            created_by_user_id=ADMIN_ID,
        )
        alloc_purch = AdvanceAllocation(
            advance_id=adv_out_id,
            entity_type="purchase",
            entity_id=pid1,
            amount=15000.0,
            created_at=t2,
            created_by_user_id=ADMIN_ID,
        )
        s.add(alloc_sale)
        s.add(alloc_purch)

    # 1. Point-in-time at T1: no T2 settlements yet
    rem_t1 = ClosingService.compute_remaining_balances(CUSTOMER_ID, as_of=t1)
    assert rem_t1["payable"] == 100000.0
    assert rem_t1["receivable"] == 80000.0
    assert rem_t1["advance_in"] == 50000.0
    assert rem_t1["advance_out"] == 40000.0

    # 2. Point-in-time at T2: settlements applied
    rem_t2 = ClosingService.compute_remaining_balances(CUSTOMER_ID, as_of=t2)
    assert rem_t2["payable"] == 55000.0      # 100k - 30k cash - 15k adv_out
    assert rem_t2["receivable"] == 60000.0   # 80k - 20k adv_in
    assert rem_t2["advance_in"] == 30000.0   # 50k - 20k allocated
    assert rem_t2["advance_out"] == 25000.0  # 40k - 15k allocated

    # 3. Create a T3 purchase (45,000) and verify window filter [t2 + 1h, t3]
    pid2 = _make_purchase(CUSTOMER_ID, kg=450.0, cost=100.0)
    with get_session() as s:
        p2 = s.query(Purchase).get(pid2)
        p2.created_at = t3
        p2.completed_at = t3

    rem_win = ClosingService.compute_remaining_balances(
        CUSTOMER_ID,
        as_of=t3,
        period_start=t2 + timedelta(hours=1),
    )
    assert rem_win["payable"] == 45000.0
    assert rem_win["receivable"] == 0.0
    assert rem_win["advance_in"] == 0.0
    assert rem_win["advance_out"] == 0.0

    # 4. Cumulative as_of=Now matches PartyBalanceService overall remaining balances
    rem_now = ClosingService.compute_remaining_balances(CUSTOMER_ID)
    overall = PartyBalanceService.compute(CUSTOMER_ID, ADMIN_ID, "")["overall"]
    assert rem_now["payable"] == 100000.0  # 55k + 45k
    assert abs(rem_now["payable"] - float(overall["payable"])) < 0.01
    assert abs(rem_now["receivable"] - float(overall["receivable"])) < 0.01
    assert abs(rem_now["advance_in"] - float(overall["advance_in"])) < 0.01
    assert abs(rem_now["advance_out"] - float(overall["advance_out"])) < 0.01


def test_record_closing_persists_remaining_balances_snapshot():
    _make_purchase(CUSTOMER_ID, kg=500.0, cost=100.0)  # 50,000
    make_sale(
        items=[{"product_id": CROP_ID, "qty_bags": 3, "total_weight_kg": 300, "unit_price": 100}],
        buyer=CUSTOMER_ID,
    )  # 30,000
    AdvanceService.record_advance_in(CUSTOMER_ID, 12000.0, ADMIN_ID)
    AdvanceService.record_advance_out(CUSTOMER_ID, 8000.0, ADMIN_ID)

    created = ClosingService.record_closing(CUSTOMER_ID, ADMIN_ID, notes="Month-end snapshot")
    cid = int(created["id"])

    loaded = ClosingService.get_closing_by_id(cid)
    assert loaded is not None
    rem = (loaded.get("details") or {}).get("remaining_balances")
    assert isinstance(rem, dict)
    assert rem["payable"] == 50000.0
    assert rem["receivable"] == 30000.0
    assert rem["advance_in"] == 12000.0
    assert rem["advance_out"] == 8000.0
