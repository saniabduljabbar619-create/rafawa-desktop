# apps/product_management_app/features/profiling/dialogs/advance_choice_dialog.py
# -*- coding: utf-8 -*-
"""
Advance-choice dialog + helper.

Advances are NEVER applied automatically. Whenever a payment is about to be
taken and the party has a usable advance, the caller invokes
`prompt_and_apply_advance(...)`. If (and only if) an advance exists, this shows
a dialog with two choices:

    1. Use the advance first (the user types how much - never more than the advance or the balance),
       then pay the remaining balance.
    2. Skip the advance and pay the full amount.
"""

from __future__ import annotations

from PySide2.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QRadioButton, QButtonGroup,
    QPushButton, QFrame, QLineEdit
)
from PySide2.QtCore import Qt

from database.services.advance_service import AdvanceService
from database.services.payment_center import PaymentCenter


class AdvanceChoiceDialog(QDialog):
    def __init__(self, parent, *, party_name: str, entity_type: str,
                 available: float, balance: float):
        super().__init__(parent)
        self.setWindowTitle("Use Advance?")
        self.setMinimumWidth(380)

        applied = min(available, balance)
        remaining_if_used = max(balance - applied, 0.0)
        noun = "customer" if entity_type == "sale" else "supplier"

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        title = QLabel("This party has an advance on record")
        title.setStyleSheet("font-weight: bold; font-size: 14px;")
        root.addWidget(title)

        def _line(label, value):
            row = QHBoxLayout()
            l = QLabel(label)
            v = QLabel(value)
            v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            v.setStyleSheet("font-weight: bold;")
            row.addWidget(l)
            row.addStretch(1)
            row.addWidget(v)
            root.addLayout(row)

        _line(f"{noun.capitalize()}:", party_name or "-")
        _line("Advance available:", f"{available:,.2f}")
        _line("Transaction balance:", f"{balance:,.2f}")

        rule = QFrame()
        rule.setFrameShape(QFrame.HLine)
        root.addWidget(rule)

        self.group = QButtonGroup(self)

        self.available, self.balance = round(float(available), 2), round(float(balance), 2)
        self.rb_use = QRadioButton("Use this much of the advance first:")
        self.amount = QLineEdit(f"{applied:.2f}")
        self.amount.setAlignment(Qt.AlignRight)
        adv_left = max(self.available - applied, 0.0)
        self.lbl_then = QLabel(
            f"Remaining balance: {remaining_if_used:,.2f}  |  Advance left: {adv_left:,.2f}"
        )
        self.amount.textChanged.connect(self._recount)
        self.rb_skip = QRadioButton(
            f"Skip advance, pay full {balance:,.2f}"
        )
        self.rb_use.setChecked(True)

        self.group.addButton(self.rb_use, 1)
        self.group.addButton(self.rb_skip, 2)
        use_row = QHBoxLayout()
        use_row.addWidget(self.rb_use)
        use_row.addWidget(self.amount)
        root.addLayout(use_row)
        self.lbl_then.setStyleSheet("color:#0f766e; font-weight:600; padding-left:22px;")
        root.addWidget(self.lbl_then)
        root.addWidget(self.rb_skip)
        self.lbl_err = QLabel("")
        self.lbl_err.setStyleSheet("color:#a23b34;")
        root.addWidget(self.lbl_err)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_ok = QPushButton("Continue")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        btns.addWidget(self.btn_ok)
        root.addLayout(btns)
        self.rb_use.toggled.connect(self._recount)

    def _typed(self) -> float:
        try:
            return float(self.amount.text().replace(",", "").strip() or 0)
        except ValueError:
            return -1.0

    def _recount(self, *_a) -> None:
        a = self._typed()
        if a < 0:
            msg = "Type a number."
        elif a > self.available + 0.005:
            msg = f"The advance is only {self.available:,.2f}."
        elif a > self.balance + 0.005:
            msg = f"Only {self.balance:,.2f} is owed here."
        else:
            msg = ""
            rem_bal = max(self.balance - a, 0.0)
            rem_adv = max(self.available - a, 0.0)
            self.lbl_then.setText(
                f"Remaining balance: {rem_bal:,.2f}  |  Advance left: {rem_adv:,.2f}"
            )
        self.lbl_err.setText(msg)
        self.btn_ok.setEnabled(not msg or not self.rb_use.isChecked())

    def use_advance(self) -> bool:
        return self.rb_use.isChecked() and self.amount_to_use() > 0.004

    def amount_to_use(self) -> float:
        """How much of the advance to use - what was typed, never more than the advance or the balance."""
        return round(max(min(self._typed(), self.available, self.balance), 0.0), 2)


def prompt_and_apply_advance_detail(parent, *, party_id: int, entity_type: str,
                                    entity_id: int, balance: float,
                                    user_id: int, party_name: str = "") -> dict:
    """
    Authoritative advance chooser + applier.

    Always reads the document's REAL remaining balance from the database (never
    trusting a potentially stale UI cell), asks how much advance to apply, and
    returns a structured breakdown:
        {
            "balance_before": float,
            "advance_used": float,
            "remaining_balance": float,
            "cancelled": bool,
            "prompted": bool,
        }
    """
    kind = "sale" if entity_type == "sale" else "purchase"
    fallback_bal = round(max(float(balance or 0.0), 0.0), 2)
    if party_id <= 0 or entity_id <= 0:
        return {
            "balance_before": fallback_bal,
            "advance_used": 0.0,
            "remaining_balance": fallback_bal,
            "cancelled": False,
            "prompted": False,
        }

    # Always read the authoritative remaining balance from the books.
    try:
        owing = {d["id"]: float(d["balance"]) for d in PaymentCenter.open_documents(party_id, kind)}.get(
            int(entity_id), 0.0
        )
        owing = round(max(owing, 0.0), 2)
    except Exception:
        owing = fallback_bal

    if owing <= 0.005:
        return {
            "balance_before": 0.0,
            "advance_used": 0.0,
            "remaining_balance": 0.0,
            "cancelled": False,
            "prompted": False,
        }

    direction = "received" if kind == "sale" else "given"
    try:
        fifo = AdvanceService.get_fifo_advances(party_id, direction)
        available = round(sum(float(a.get("remaining") or 0) for a in fifo), 2)
    except Exception:
        available = 0.0

    if available <= 0.005:
        return {
            "balance_before": owing,
            "advance_used": 0.0,
            "remaining_balance": owing,
            "cancelled": False,
            "prompted": False,
        }

    dlg = AdvanceChoiceDialog(
        parent,
        party_name=party_name,
        entity_type=kind,
        available=available,
        balance=owing,
    )
    if dlg.exec_() != QDialog.Accepted:
        return {
            "balance_before": owing,
            "advance_used": 0.0,
            "remaining_balance": owing,
            "cancelled": True,
            "prompted": True,
        }

    if not dlg.use_advance():
        return {
            "balance_before": owing,
            "advance_used": 0.0,
            "remaining_balance": owing,
            "cancelled": False,
            "prompted": True,
        }

    # Apply exactly the amount the user chose, bounded by both the advance and what the document truly owes.
    amount = round(min(dlg.amount_to_use(), owing, available), 2)
    if amount <= 0.004:
        return {
            "balance_before": owing,
            "advance_used": 0.0,
            "remaining_balance": owing,
            "cancelled": False,
            "prompted": True,
        }

    used = round(float(PaymentCenter.apply_advance(party_id, kind, [(entity_id, amount)], user_id)), 2)
    remaining = round(max(owing - used, 0.0), 2)
    return {
        "balance_before": owing,
        "advance_used": used,
        "remaining_balance": remaining,
        "cancelled": False,
        "prompted": True,
    }


def prompt_and_apply_advance(parent, *, party_id: int, entity_type: str,
                             entity_id: int, balance: float,
                             user_id: int, party_name: str = "") -> float:
    """
    If the party has a usable advance, ask whether to apply it. Applies it only
    on explicit choice. Returns the authoritative balance still to pay afterwards.

    entity_type: "sale" (uses received advances) or "purchase" (uses given).
    """
    res = prompt_and_apply_advance_detail(
        parent,
        party_id=party_id,
        entity_type=entity_type,
        entity_id=entity_id,
        balance=balance,
        user_id=user_id,
        party_name=party_name,
    )
    return res["remaining_balance"]
