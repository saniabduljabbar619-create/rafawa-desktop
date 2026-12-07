# tests/test_orders_void_revert_balances.py
"""Regression tests: Orders void & revert restore every balance (Order, Advance, Net Statement, Stock)."""
from __future__ import annotations

import pytest

from database.services.company_service import CompanyService
from database.services.order_money_service import OrderMoneyService as M
from database.services.order_payment_service import OrderPaymentService as P
from database.services.order_sheet_service import OrderSheetService as O
from database.services.purchase_order_supplier_service import PurchaseOrderSupplierService
from database.services.stock_service import sum_stock_totals
from tests.conftest import ADMIN_ID, CROP_ID


def _crop_lines(kg=500, price=100):
    return [{"product_id": CROP_ID, "name": "Maize", "type": "crops", "kg": kg, "bags": 5, "price": price}]


def test_void_payment_from_applied_advance_restores_advance_and_statement_balances():
    comp = CompanyService.create("Kano Mills Ltd", ADMIN_ID)
    so = O.create("sales", comp, _crop_lines(kg=500, price=100))
    O.dispatch("sales", so)
    line_id = O.detail("sales", so)["lines"][0]["id"]
    O.confirm("sales", so, [{"id": line_id, "type": "crops", "rcv_qty": 500, "rej_qty": 0, "rcv_price": 100}])

    # Partner gives 30,000 advance -> Net = 50,000 (order) - 30,000 (advance) = 20,000
    adv_id = M.add_money("sales", comp, "in", 30000, note="Initial advance")
    assert M.get_available_advance_balance("sales", comp, "in") == 30000.0
    assert M.statement("sales", comp)["net"] == 20000.0

    # Apply 30,000 advance to the Sales Order -> Order balance = 20,000, Advance = 0, Net still 20,000
    pay_id = M.apply_to_order(adv_id, so)
    assert M.get_available_advance_balance("sales", comp, "in") == 0.0
    assert P.get_balance("sales_order", so)["balance"] == 20000.0
    assert M.statement("sales", comp)["net"] == 20000.0

    # Void that payment -> Order balance goes back to 50,000 AND Advance is restored to 30,000!
    O.void_payment(pay_id, "Applied to wrong order")
    assert P.get_balance("sales_order", so)["balance"] == 50000.0
    assert M.get_available_advance_balance("sales", comp, "in") == 30000.0
    st = M.statement("sales", comp)
    assert st["orders_owed"] == 50000.0
    assert st["money_in"] == 30000.0
    assert st["net"] == 20000.0

    # And now the restored advance can even be voided cleanly if desired
    M.void_money(adv_id, "Mistaken advance")
    assert M.get_available_advance_balance("sales", comp, "in") == 0.0
    assert M.statement("sales", comp)["net"] == 50000.0


def test_revert_confirmed_sales_order_restores_stock_payments_advances_and_balances():
    comp = CompanyService.create("Zaria Agro", ADMIN_ID)
    stock_before = sum_stock_totals()["crops_kg"]

    adv_id = M.add_money("sales", comp, "in", 25000, note="Deposit")
    so = O.create("sales", comp, _crop_lines(kg=400, price=100))
    O.dispatch("sales", so)
    assert sum_stock_totals()["crops_kg"] == pytest.approx(stock_before - 400.0)

    # Confirm with 50 kg rejected (so 50 kg returned to stock -> net stock -350, final total 35,000)
    line_id = O.detail("sales", so)["lines"][0]["id"]
    O.confirm("sales", so, [{"id": line_id, "type": "crops", "rcv_qty": 400, "rej_qty": 50, "rcv_price": 100}])
    assert sum_stock_totals()["crops_kg"] == pytest.approx(stock_before - 350.0)
    M.apply_to_order(adv_id, so)
    assert P.get_balance("sales_order", so)["balance"] == 10000.0
    assert M.get_available_advance_balance("sales", comp, "in") == 0.0

    # Admin reverts the CONFIRMED order back to draft -> stock, order, advance, and net ALL restored!
    O.revert("sales", so)
    d = O.detail("sales", so)
    assert d["status"] == "draft"
    assert sum_stock_totals()["crops_kg"] == pytest.approx(stock_before)
    assert P.get_balance("sales_order", so)["paid"] == 0.0
    assert M.get_available_advance_balance("sales", comp, "in") == 25000.0
    st = M.statement("sales", comp)
    assert st["orders_owed"] == 0.0
    assert st["money_in"] == 25000.0
    assert st["net"] == -25000.0


def test_revert_confirmed_purchase_order_and_repaid_advance_restore_all_balances():
    supp = PurchaseOrderSupplierService.create("Kaduna Farms", ADMIN_ID)
    stock_before = sum_stock_totals()["crops_kg"]

    adv_id = M.add_money("purchase", supp, "out", 40000, note="Prepayment")
    po = O.create("purchase", supp, _crop_lines(kg=500, price=100))
    O.dispatch("purchase", po)
    line_id = O.detail("purchase", po)["lines"][0]["id"]
    O.confirm("purchase", po, [{"id": line_id, "type": "crops", "rcv_qty": 500, "rej_qty": 0, "rcv_price": 100}])
    assert sum_stock_totals()["crops_kg"] == pytest.approx(stock_before + 500.0)

    M.apply_to_order(adv_id, po)
    assert M.get_available_advance_balance("purchase", supp, "out") == 0.0

    # Revert confirmed PO -> stock back to original, advance back to 40,000, order owed = 0
    O.revert("purchase", po)
    assert sum_stock_totals()["crops_kg"] == pytest.approx(stock_before)
    assert M.get_available_advance_balance("purchase", supp, "out") == 40000.0
    assert M.statement("purchase", supp)["net"] == 40000.0

    # Direct repayment of advance, then revert repayment -> advance balance back to 40,000!
    M.repay_advance(adv_id, amount=40000, method="cash", note="Returned cash")
    assert M.get_available_advance_balance("purchase", supp, "out") == 0.0
    M.revert_advance_repayment(adv_id, reason="Keyed on wrong supplier")
    assert M.get_available_advance_balance("purchase", supp, "out") == 40000.0

    # Cancel draft order after applying advance -> advance restored to 40,000!
    M.apply_to_order(adv_id, po)
    assert M.get_available_advance_balance("purchase", supp, "out") == 0.0
    O.cancel("purchase", po, "Supplier backed out")
    assert M.get_available_advance_balance("purchase", supp, "out") == 40000.0
