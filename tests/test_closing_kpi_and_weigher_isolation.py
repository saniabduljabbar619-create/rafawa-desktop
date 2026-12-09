# tests/test_closing_kpi_and_weigher_isolation.py
"""Regression tests for:
1. Customer Profile Closing Tab grabbing & storing exact 4 KPI remaining balances at midnight.
2. Strict Weigher vs Admin/Cashier price isolation (submitted & finalized tickets).
"""
from __future__ import annotations

from datetime import date, timedelta

from apps.product_management_app.features.receipts_v2.weigh_slip import ShopInfo, render_weigh_slip
from database.services.closing_service import ClosingService
from database.services.purchase_service import PurchaseService
from database.services.weigh_service import WeighService
from shared.auth.session import UserSession, set_session
from tests.conftest import ADMIN_ID, CROP_ID, CUSTOMER_ID, make_sale


def test_midnight_closing_snapshot_grabs_exact_four_kpi_balances():
    """Example: 250,000 Payables, 50,000 Receivables, 0 Advance IN, 0 Advance OUT."""
    # Create a 250,000 Purchase (Payable) and a 50,000 Sale (Receivable)
    PurchaseService.record({
        "supplier_party_id": CUSTOMER_ID,
        "created_by_user_id": ADMIN_ID,
        "items": [{
            "sku": "MAIZE", "product_name": "Maize", "product_type": "crops",
            "qty_bags": 5, "total_weight_kg": 500.0, "unit_cost": 500.0,
        }],
    })
    make_sale(
        [{"product_id": CROP_ID, "qty_bags": 1, "total_weight_kg": 100.0, "unit_price": 500.0}],
        buyer=CUSTOMER_ID,
    )

    # Simulate midnight rollover into tomorrow -> grabs today's exact 4 KPI balances
    tomorrow = date.today() + timedelta(days=1)
    snap = ClosingService.ensure_daily_midnight_snapshot(CUSTOMER_ID, ADMIN_ID, today=tomorrow)
    assert snap is not None
    rem = snap["remaining_balances"]
    assert rem["payable"] == 250000.0
    assert rem["receivable"] == 50000.0
    assert rem["advance_in"] == 0.0
    assert rem["advance_out"] == 0.0

    # Idempotent: calling again on the same day does not create a duplicate snapshot
    dup = ClosingService.ensure_daily_midnight_snapshot(CUSTOMER_ID, ADMIN_ID, today=tomorrow)
    assert dup is None


def test_weigher_price_isolated_when_admin_cashier_edits_submitted_and_finalized_ticket():
    """Theirs is theirs, his is his: Admin/Cashier price edits never alter the weigher's price or receipt."""
    from database.services.user_admin_service import UserAdminService
    weigher_uid = UserAdminService.create_user(username="weigher1", password="password123", role_name="weigher")

    # Weigher creates ticket: 100 kg @ 500/kg = 50,000
    set_session(UserSession(user_id=weigher_uid, username="weigher1", role="weigher"))
    tid = WeighService.create_ticket(CUSTOMER_ID, party_role="supplier")
    lid = WeighService.add_line(tid, CROP_ID)
    WeighService.record_round(lid, bags=1, weight_kg=100.0)
    WeighService.set_ticket_prices(tid, {lid: 500.0}, for_weigher=True)
    WeighService.submit_ticket(tid, receipt_type="value")

    # Admin/Cashier manipulates price on the SUBMITTED (awaiting approval) ticket to 650/kg (65,000)
    set_session(UserSession(user_id=ADMIN_ID, username="admin", role="admin"))
    WeighService.set_line_price(lid, 650.0, for_weigher=False)

    # Admin sees 650/kg (65,000), while Weigher STILL sees 500/kg (50,000)!
    t_admin = WeighService.get_ticket(tid, for_weigher=False)
    assert t_admin["lines"][0]["unit_price"] == 650.0
    assert t_admin["total_amount"] == 65000.0

    t_weigher = WeighService.get_ticket(tid, for_weigher=True)
    assert t_weigher["lines"][0]["unit_price"] == 500.0
    assert t_weigher["lines"][0]["weigher_price"] == 500.0
    assert t_weigher["total_amount"] == 50000.0

    # Admin/Cashier finalizes at 700/kg (70,000)
    WeighService.finalize_ticket(tid, {lid: 700.0})

    # Admin sees 700/kg (70,000)
    t_admin_final = WeighService.get_ticket(tid, for_weigher=False)
    assert t_admin_final["lines"][0]["unit_price"] == 700.0
    assert t_admin_final["total_amount"] == 70000.0

    # Weigher STILL sees 500/kg (50,000) everywhere — including payment total and value receipt!
    set_session(UserSession(user_id=weigher_uid, username="weigher1", role="weigher"))
    t_weigher_final = WeighService.get_ticket(tid, for_weigher=True)
    assert t_weigher_final["lines"][0]["unit_price"] == 500.0
    assert t_weigher_final["total_amount"] == 50000.0
    assert t_weigher_final["payment"]["total"] == 50000.0

    slip = render_weigh_slip(t_weigher_final, ShopInfo(name="Rafawa"), "value")
    assert "50,000" in slip
    assert "Confirmed total" not in slip
    assert "70,000" not in slip
