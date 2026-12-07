# tests/test_warehouse_custody.py
"""End-to-end verification of the Independent Warehouse & Custody Management module."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import tempfile
import os

import pytest
from sqlalchemy import create_engine, inspect

from database.models.warehouse import (
    WarehouseBalance,
    WarehouseBorrow,
    WarehouseItem,
    WarehouseMovement,
    WarehouseOwner,
)
from database.models.purchase import Purchase
from database.models.sale import Sale
from database.models.payment import Payment
from database.services.warehouse_service import WarehouseService
from database.services.user_admin_service import UserAdminService
from database.session import get_session
from shared.auth.permissions import PermissionDenied, workspace_allowed
from shared.auth.session import UserSession, set_session


def test_warehouse_schema_is_strictly_quantity_only():
    """Rule 2: Zero price, cost, amount, or money columns anywhere in warehouse_* tables."""
    forbidden = ("price", "unit_price", "total_amount", "cost", "amount", "currency", "discount")
    for model in (WarehouseOwner, WarehouseItem, WarehouseBalance, WarehouseBorrow, WarehouseMovement):
        cols = [c.name.lower() for c in model.__table__.columns]
        for col in cols:
            for bad in forbidden:
                assert bad not in col, f"Forbidden monetary column {col!r} found on {model.__tablename__}"


def test_full_custody_lifecycle_ownership_release_borrow_partial_return_and_statement(tmp_path):
    """Exact verification of the spec's Farmer A (100 bags Maize -> release / borrow 20 -> return 12 -> return 8)."""
    comp_id = WarehouseService.ensure_default_company_owner()
    farmer_a = WarehouseService.create_owner(owner_type="farmer", name="Farmer A", phone="08011112222")
    dealer_a = WarehouseService.create_owner(owner_type="fertilizer_dealer", name="Dealer A")

    maize_id = WarehouseService.create_item(name="Maize", category="Grains & Crops", default_unit="Bags")
    npk_id = WarehouseService.create_item(name="NPK Fertilizer", category="Fertilizer", default_unit="Bags")

    # Separate ownership of identical product (NPK Fertilizer): Company 200, Dealer A 300
    WarehouseService.receive_product(
        owner_id=comp_id, item_id=npk_id, quantity=200, unit="Bags", bay_location="Bay A1", person_name="Store Staff"
    )
    WarehouseService.receive_product(
        owner_id=dealer_a, item_id=npk_id, quantity=300, unit="Bags", bay_location="Bay B2", person_name="Driver Musa"
    )
    assert WarehouseService.get_owner_available(comp_id, npk_id)[0]["available_qty"] == Decimal("200.000")
    assert WarehouseService.get_owner_available(dealer_a, npk_id)[0]["available_qty"] == Decimal("300.000")

    # Farmer A deposits 100 bags of Maize
    WarehouseService.receive_product(
        owner_id=farmer_a, item_id=maize_id, quantity=100, unit="Bags", txn_date=date(2026, 12, 1), person_name="Farmer A"
    )
    assert WarehouseService.get_owner_available(farmer_a, maize_id)[0]["available_qty"] == Decimal("100.000")

    # Rule 4: Cannot release more than available
    with pytest.raises(ValueError, match="only has 100 Bags"):
        WarehouseService.release_product(owner_id=farmer_a, item_id=maize_id, quantity=101, unit="Bags")

    # Company borrows 20 bags from Farmer A (Option A: Company Stock untouched!)
    brw = WarehouseService.borrow_product(
        owner_id=farmer_a, item_id=maize_id, quantity=20, unit="Bags",
        borrow_date=date(2026, 12, 2), taken_by="Manager", reason="Urgent dispatch"
    )
    assert brw["balance_after"] == Decimal("80.000")
    assert brw["outstanding_qty"] == Decimal("20.000")
    # Company Stock still holds ZERO Maize (Option A isolation)
    assert WarehouseService.get_owner_available(comp_id, maize_id) == []

    # Company cannot borrow from its own Company Stock
    with pytest.raises(ValueError, match="cannot borrow from Company Stock"):
        WarehouseService.borrow_product(owner_id=comp_id, item_id=npk_id, quantity=10, unit="Bags")

    # Partial return #1: 12 bags returned -> outstanding 8, Farmer A available 92, still partial
    ret1 = WarehouseService.return_borrowed_product(
        borrow_id=brw["borrow_id"], quantity=12, return_date=date(2026, 12, 3), person_name="Storekeeper"
    )
    assert ret1["total_returned"] == Decimal("12.000")
    assert ret1["outstanding_qty"] == Decimal("8.000")
    assert ret1["balance_after"] == Decimal("92.000")
    assert ret1["status"] == "partial"

    # Cannot over-return more than remaining 8
    with pytest.raises(ValueError, match="only 8 Bags"):
        WarehouseService.return_borrowed_product(borrow_id=brw["borrow_id"], quantity=9)

    # Partial return #2 (final): 8 bags returned -> outstanding 0, Farmer A available 100, closed
    ret2 = WarehouseService.return_borrowed_product(
        borrow_id=brw["borrow_id"], quantity=8, return_date=date(2026, 12, 4), person_name="Storekeeper"
    )
    assert ret2["total_returned"] == Decimal("20.000")
    assert ret2["outstanding_qty"] == Decimal("0.000")
    assert ret2["balance_after"] == Decimal("100.000")
    assert ret2["status"] == "closed"

    # Cannot return again once closed
    with pytest.raises(ValueError, match="already fully returned and closed"):
        WarehouseService.return_borrowed_product(borrow_id=brw["borrow_id"], quantity=1)

    # Multiple partial owner collections (20 + 15 = 35 released -> 65 remaining)
    WarehouseService.release_product(owner_id=farmer_a, item_id=maize_id, quantity=20, unit="Bags", person_name="Farmer A")
    WarehouseService.release_product(owner_id=farmer_a, item_id=maize_id, quantity=15, unit="Bags", person_name="Farmer A Son")

    # Owner Statement reconciles all 6 figures cleanly
    stmt = WarehouseService.owner_statement(farmer_a)
    assert len(stmt["product_lines"]) == 1
    ln = stmt["product_lines"][0]
    assert ln["received"] == Decimal("100.000")
    assert ln["released"] == Decimal("35.000")
    assert ln["borrowed"] == Decimal("20.000")
    assert ln["returned"] == Decimal("20.000")
    assert ln["outstanding_borrow"] == Decimal("0.000")
    assert ln["available_qty"] == Decimal("65.000")

    # Printable HTML & CSV export work with zero price/currency text
    html_out = WarehouseService.render_owner_statement_html(stmt)
    assert "WAREHOUSE &amp; CUSTODY OWNER STATEMENT" in html_out
    assert "Farmer A" in html_out
    assert "₦" not in html_out and "NGN" not in html_out

    csv_path = str(tmp_path / "statement.csv")
    WarehouseService.export_owner_statement_csv(stmt, csv_path)
    assert os.path.exists(csv_path) and os.path.getsize(csv_path) > 100

    # Zero financial side effects: zero purchases, sales, or payments touched
    with get_session() as s:
        assert s.query(Purchase).count() == 0
        assert s.query(Sale).count() == 0
        assert s.query(Payment).count() == 0


def test_stock_transfer_and_admin_void_reversals():
    """Transfers pair transfer_out + transfer_in; Admin void reverses cleanly without deleting history."""
    owner_from = WarehouseService.create_owner(owner_type="farmer", name="Farmer X")
    owner_to = WarehouseService.create_owner(owner_type="other_customer", name="Buyer Y")
    rice_id = WarehouseService.create_item(name="Paddy Rice", category="Grains & Crops", default_unit="Bags")

    WarehouseService.receive_product(owner_id=owner_from, item_id=rice_id, quantity=150, unit="Bags")

    # Self-transfer refused
    with pytest.raises(ValueError, match="must be different"):
        WarehouseService.transfer_stock(
            from_owner_id=owner_from, to_owner_id=owner_from, item_id=rice_id, quantity=10, unit="Bags", reason="Test"
        )

    # Transfer 40 bags Farmer X -> Buyer Y
    tr = WarehouseService.transfer_stock(
        from_owner_id=owner_from, to_owner_id=owner_to, item_id=rice_id,
        quantity=40, unit="Bags", reason="Owner settlement agreement",
    )
    assert tr["from_balance_after"] == Decimal("110.000")
    assert tr["to_balance_after"] == Decimal("40.000")

    # Admin voids the transfer -> reverses BOTH legs atomically (150 back on Farmer X, 0 on Buyer Y)
    moves = WarehouseService.list_movements(txn_type="transfer_out")
    assert len(moves) == 1
    WarehouseService.void_movement(moves[0]["id"], reason="Entered wrong recipient")
    assert WarehouseService.get_owner_available(owner_from, rice_id)[0]["available_qty"] == Decimal("150.000")
    assert WarehouseService.get_owner_available(owner_to, rice_id) == []

    # History is immutable (original rows stay with is_voided=True + void_reversal rows added)
    all_moves = WarehouseService.list_movements(include_voided=True)
    assert any(m["is_voided"] for m in all_moves)
    assert sum(1 for m in all_moves if m["txn_type"] == "void_reversal") == 2


def test_role_permissions_and_workspace_isolation():
    """Admin/PM, Warehouse staff, and Cashiers (audited) access Warehouse; Weigher is blocked."""
    assert workspace_allowed("admin", "warehouse") is True
    assert workspace_allowed("pm", "warehouse") is True
    assert workspace_allowed("warehouse", "warehouse") is True
    assert workspace_allowed("cashier", "warehouse") is True
    assert workspace_allowed("warehouse", "pm") is False
    assert workspace_allowed("warehouse", "cashier") is False
    assert workspace_allowed("warehouse", "weigher") is False
    assert workspace_allowed("weigher", "warehouse") is False

    # Admin can create a warehouse-role user
    wh_uid = UserAdminService.create_user(username="storekeeper1", password="password123", role_name="warehouse")
    assert wh_uid > 0

    # Warehouse user can perform custody operations, but CANNOT void movements or delete owners
    set_session(UserSession(user_id=wh_uid, username="storekeeper1", role="warehouse"))
    oid = WarehouseService.create_owner(owner_type="farmer", name="Farmer Z")
    iid = WarehouseService.create_item(name="Sorghum", category="Grains & Crops", default_unit="Bags")
    recv = WarehouseService.receive_product(owner_id=oid, item_id=iid, quantity=50, unit="Bags")
    with pytest.raises(PermissionDenied):
        WarehouseService.void_movement(recv["movement_id"], reason="Unauthorized attempt")
    with pytest.raises(PermissionDenied):
        WarehouseService.delete_owner(oid, reason="Unauthorized delete")

    # Cashier CAN operate in Warehouse, and every action is audited for Admin,
    # while destructive Admin actions (void, delete, audit log view) stay blocked for Cashier.
    set_session(UserSession(user_id=98, username="cashier_musa", role="cashier"))
    c_oid = WarehouseService.create_owner(owner_type="other_customer", name="Cashier Added Customer")
    WarehouseService.receive_product(owner_id=c_oid, item_id=iid, quantity=10, unit="Bags")
    with pytest.raises(PermissionDenied):
        WarehouseService.delete_owner(c_oid, reason="Cashier cannot delete")
    with pytest.raises(PermissionDenied):
        WarehouseService.list_audit_logs()

    # Weigher is completely blocked from WarehouseService
    set_session(UserSession(user_id=99, username="weigher", role="weigher"))
    with pytest.raises(PermissionDenied):
        WarehouseService.dashboard_summary()
    with pytest.raises(PermissionDenied):
        WarehouseService.list_owners()

    # Switch back to Admin: verify Admin can inspect Audit Log showing cashier_musa's actions
    set_session(UserSession(user_id=1, username="admin", role="admin"))
    logs = WarehouseService.list_audit_logs(username="cashier_musa")
    assert len(logs) >= 2
    assert any(l["action"] == "warehouse.owner_create" and l["role"] == "cashier" for l in logs)
    assert any(l["action"] == "warehouse.receive" and l["role"] == "cashier" for l in logs)


def test_warehouse_customer_deletion_rules_and_audit():
    """Admin can delete unused owners (hard delete) or zero-balance owners with history (archived); blocks non-zero."""
    comp_id = WarehouseService.ensure_default_company_owner()
    with pytest.raises(ValueError, match="Company Stock"):
        WarehouseService.delete_owner(comp_id)

    # 1. Unused customer -> hard deleted
    unused_id = WarehouseService.create_owner(owner_type="farmer", name="Mistake Farmer")
    res_hard = WarehouseService.delete_owner(unused_id, reason="Duplicate entry")
    assert res_hard["mode"] == "hard"
    assert all(o["id"] != unused_id for o in WarehouseService.list_owners(include_archived=True))

    # 2. Customer with active stock -> blocked until stock is released
    active_id = WarehouseService.create_owner(owner_type="farmer", name="Active Farmer")
    item_id = WarehouseService.create_item(name="Millet", category="Grains & Crops", default_unit="Bags")
    WarehouseService.receive_product(owner_id=active_id, item_id=item_id, quantity=20, unit="Bags")
    with pytest.raises(ValueError, match="still have available stock"):
        WarehouseService.delete_owner(active_id)

    # 3. Release all stock -> delete archives owner (preserving immutable movement ledger) and logs audit
    WarehouseService.release_product(owner_id=active_id, item_id=item_id, quantity=20, unit="Bags")
    res_arch = WarehouseService.delete_owner(active_id, reason="Account closed")
    assert res_arch["mode"] == "archived"
    assert all(o["id"] != active_id for o in WarehouseService.list_owners(include_archived=False))
    del_logs = WarehouseService.list_audit_logs(action="warehouse.owner_delete")
    assert len(del_logs) >= 2


def test_importable_contacts_copies_without_linking():
    """Convenience helper returns existing Customer/Supplier name & phone as plain strings."""
    contacts = WarehouseService.list_importable_contacts("Customer")
    assert any(c["name"] == "Customer One" for c in contacts)


def test_alembic_migration_0021_upgrade_and_downgrade():
    """Migration 0021 upgrades cleanly and drops all 5 warehouse tables on downgrade."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "mig_0021",
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "migrations", "versions", "0021_warehouse_custody.py",
        ),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    tmp_dir = tempfile.mkdtemp(prefix="rafawa-mig0021-")
    eng = create_engine(f"sqlite:///{os.path.join(tmp_dir, 'mig.db')}")
    with eng.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()
            tables = set(inspect(conn).get_table_names())
            assert {
                "warehouse_owners",
                "warehouse_items",
                "warehouse_balances",
                "warehouse_borrows",
                "warehouse_movements",
            }.issubset(tables)
            mod.downgrade()
            after = set(inspect(conn).get_table_names())
            assert "warehouse_movements" not in after
            assert "warehouse_owners" not in after
