"""Regression tests for Purchase + Advance & Payment exact deduction math."""
from __future__ import annotations

import pytest

from database.models.advance_allocations import AdvanceAllocation
from database.models.party import Party
from database.models.payment import Payment
from database.services.advance_service import AdvanceService
from database.services.document_balance import document_balances
from database.services.party_balance_service import PartyBalanceService
from database.services.payment_center import PaymentCenter
from database.services.payment_service import PaymentService
from database.services.purchase_service import PurchaseService
from database.session import get_session
from tests.conftest import ADMIN_ID, CASHIER_A, CUSTOMER_ID, SUPPLIER_ID, make_sale

try:
    from PySide2.QtWidgets import QDialog, QMessageBox
    HAS_PYSIDE2 = True
except Exception:
    HAS_PYSIDE2 = False


def _purchase(party=SUPPLIER_ID, kg=1000, cost=100):
    """Creates a purchase of kg * cost (default: 100,000)."""
    return PurchaseService.record({
        "supplier_party_id": party,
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


def _doc_bal(kind: str, doc_id: int):
    with get_session() as s:
        return document_balances(s, kind, [int(doc_id)])[int(doc_id)]


def _party_bal(party_id: int):
    return PartyBalanceService.compute(party_id, ADMIN_ID, "")["overall"]


# ------------------------------------------------------------------
# Service-level guarantees (run in any Python env)
# ------------------------------------------------------------------
def test_handle_purchase_creation_never_over_allocates_or_double_deducts():
    pid = _purchase(kg=1000, cost=100)  # 100,000
    PaymentService.record_purchase_payment(pid, SUPPLIER_ID, 40000, ADMIN_ID, method="cash")
    AdvanceService.record_advance_out(SUPPLIER_ID, 90000, ADMIN_ID)

    # Even if a caller passes the gross purchase total (100,000) instead of remaining (60,000),
    # handle_purchase_creation must clamp to the authoritative DB balance (60,000).
    res1 = PaymentCenter.handle_purchase_creation(SUPPLIER_ID, pid, 100000, ADMIN_ID)
    assert res1["advance_used"] == 60000.0
    assert res1["remaining"] == 0.0

    # Calling a second time must allocate nothing (no double-deduction).
    res2 = PaymentCenter.handle_purchase_creation(SUPPLIER_ID, pid, 100000, ADMIN_ID)
    assert res2["advance_used"] == 0.0
    assert res2["remaining"] == 0.0

    b = _doc_bal("purchase", pid)
    assert (b.net_total, b.cash_paid, b.advance_applied, b.balance) == (100000.0, 40000.0, 60000.0, 0.0)
    assert PaymentCenter.available_advance(SUPPLIER_ID, "purchase") == 30000.0


def test_handle_sale_creation_clamps_to_remaining_balance():
    sid = make_sale()["sale_id"]  # 20,000
    PaymentService.record_sale_payment(sid, CUSTOMER_ID, 8000, ADMIN_ID, method="cash")
    AdvanceService.record_advance_in(CUSTOMER_ID, 25000, ADMIN_ID)

    res = PaymentCenter.handle_sale_creation(CUSTOMER_ID, sid, 20000, ADMIN_ID)
    assert res["advance_used"] == 12000.0
    assert res["remaining"] == 0.0
    assert PaymentCenter.available_advance(CUSTOMER_ID, "sale") == 13000.0


# ------------------------------------------------------------------
# Dialog-level guarantees (require PySide2)
# ------------------------------------------------------------------
@pytest.mark.skipif(not HAS_PYSIDE2, reason="PySide2 not installed in this Python")
def test_purchase_payment_dialog_uses_real_balance_not_column4_total(qapp, monkeypatch):
    """
    Regression for the column-4 bug:
      Purchase = 100,000, prior cash = 40,000 -> real balance = 60,000.
      Supplier has 80,000 advance.
      Previously PurchasePaymentDialog read column 4 (Total = 100,000), passed
      100,000 into prompt_and_apply_advance, got 100,000 - 60,000 = 40,000 back,
      and recorded an EXTRA 40,000 cash payment on an already-settled purchase!
    """
    from apps.product_management_app.features.profiling.dialogs import advance_choice_dialog as acd
    from apps.product_management_app.features.profiling.dialogs.purchase_payment_dialog import PurchasePaymentDialog

    pid = _purchase(kg=1000, cost=100)  # 100,000
    PaymentService.record_purchase_payment(pid, SUPPLIER_ID, 40000, ADMIN_ID, method="cash")
    AdvanceService.record_advance_out(SUPPLIER_ID, 80000, ADMIN_ID)

    seen_dialog_balance = {}

    def fake_exec(self):
        seen_dialog_balance["balance"] = self.balance
        seen_dialog_balance["prefill"] = self.amount.text()
        return QDialog.Accepted

    monkeypatch.setattr(acd.AdvanceChoiceDialog, "exec_", fake_exec)
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))

    with get_session() as s:
        party = s.get(Party, SUPPLIER_ID)

    dlg = PurchasePaymentDialog(party=party, user_id=ADMIN_ID, print_slip=False)
    assert dlg.table.rowCount() == 1
    dlg.table.selectRow(0)
    dlg.autofill_amount()
    assert dlg.amount_input.text() == "60000.00"

    dlg.record_payment()

    assert seen_dialog_balance["balance"] == 60000.0
    assert seen_dialog_balance["prefill"] == "60000.00"

    b = _doc_bal("purchase", pid)
    assert b.cash_paid == 40000.0        # ZERO extra cash recorded!
    assert b.advance_applied == 60000.0  # Exact remaining balance covered by advance
    assert b.balance == 0.0
    assert PaymentCenter.available_advance(SUPPLIER_ID, "purchase") == 20000.0


@pytest.mark.skipif(not HAS_PYSIDE2, reason="PySide2 not installed in this Python")
def test_purchase_payment_dialog_partial_amount_plus_advance_computes_exact_cash(qapp, monkeypatch):
    """
    Purchase = 100,000, Advance = 40,000.
    Cashier types 50,000 and applies 40,000 advance -> remaining cash to complete
    their 50,000 payment is 10,000 (NOT 50,000 on top of 40,000!).
    """
    from apps.product_management_app.features.profiling.dialogs import advance_choice_dialog as acd
    from apps.product_management_app.features.profiling.dialogs.purchase_payment_dialog import PurchasePaymentDialog

    pid = _purchase(kg=1000, cost=100)  # 100,000
    AdvanceService.record_advance_out(SUPPLIER_ID, 40000, ADMIN_ID)

    monkeypatch.setattr(acd.AdvanceChoiceDialog, "exec_", lambda self: QDialog.Accepted)
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))

    with get_session() as s:
        party = s.get(Party, SUPPLIER_ID)

    dlg = PurchasePaymentDialog(party=party, user_id=ADMIN_ID, print_slip=False)
    dlg.table.selectRow(0)
    dlg.amount_input.setText("50000")
    dlg.record_payment()

    b = _doc_bal("purchase", pid)
    assert b.advance_applied == 40000.0
    assert b.cash_paid == 10000.0
    assert b.balance == 50000.0
    assert PaymentCenter.available_advance(SUPPLIER_ID, "purchase") == 0.0


@pytest.mark.skipif(not HAS_PYSIDE2, reason="PySide2 not installed in this Python")
def test_purchase_payment_dialog_advance_only_when_cash_declined(qapp, monkeypatch):
    """
    Purchase = 100,000, Advance = 40,000.
    User applies 40,000 advance, then clicks No to paying the remaining 60,000 in cash.
    Only the 40,000 advance is recorded; remaining balance stays 60,000.
    """
    from apps.product_management_app.features.profiling.dialogs import advance_choice_dialog as acd
    from apps.product_management_app.features.profiling.dialogs.purchase_payment_dialog import PurchasePaymentDialog

    pid = _purchase(kg=1000, cost=100)  # 100,000
    AdvanceService.record_advance_out(SUPPLIER_ID, 40000, ADMIN_ID)

    monkeypatch.setattr(acd.AdvanceChoiceDialog, "exec_", lambda self: QDialog.Accepted)
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))

    with get_session() as s:
        party = s.get(Party, SUPPLIER_ID)

    dlg = PurchasePaymentDialog(party=party, user_id=ADMIN_ID, print_slip=False)
    dlg.table.selectRow(0)
    dlg.autofill_amount()
    dlg.record_payment()

    b = _doc_bal("purchase", pid)
    assert b.advance_applied == 40000.0
    assert b.cash_paid == 0.0
    assert b.balance == 60000.0
    assert dlg.amount_input.text() == "60000.00"


@pytest.mark.skipif(not HAS_PYSIDE2, reason="PySide2 not installed in this Python")
def test_purchase_payment_dialog_cancel_advance_prompt_records_nothing(qapp, monkeypatch):
    from apps.product_management_app.features.profiling.dialogs import advance_choice_dialog as acd
    from apps.product_management_app.features.profiling.dialogs.purchase_payment_dialog import PurchasePaymentDialog

    pid = _purchase(kg=1000, cost=100)
    AdvanceService.record_advance_out(SUPPLIER_ID, 40000, ADMIN_ID)

    monkeypatch.setattr(acd.AdvanceChoiceDialog, "exec_", lambda self: QDialog.Rejected)
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Ok))

    with get_session() as s:
        party = s.get(Party, SUPPLIER_ID)

    dlg = PurchasePaymentDialog(party=party, user_id=ADMIN_ID, print_slip=False)
    dlg.table.selectRow(0)
    dlg.autofill_amount()
    dlg.record_payment()

    b = _doc_bal("purchase", pid)
    assert b.advance_applied == 0.0
    assert b.cash_paid == 0.0
    assert b.balance == 100000.0
    assert PaymentCenter.available_advance(SUPPLIER_ID, "purchase") == 40000.0
