# apps/product_management_app/features/orders/dialogs/apply_advance_dialog.py
from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide2.QtCore import Qt
from PySide2.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton, QVBoxLayout,
)

from database.services.order_money_service import OrderMoneyService
from database.services.order_profile_service import OrderProfileService


def _f(v) -> float:
    try:
        return float(str(v or 0).replace(",", ""))
    except Exception:
        return 0.0


class ApplyAdvanceDialog(QDialog):
    """
    Apply recorded Advance IN (for Sale Orders) or Advance OUT (for Purchase Orders):
      - Single-order mode: apply to one selected order.
      - Loop / FIFO mode: sums all confirmed unpaid orders of that kind and applies
        available advances across them oldest-first in one step.
    """

    def __init__(
        self,
        order_data: Optional[Dict[str, Any]],
        partner_name: str,
        all_orders: Optional[List[Dict[str, Any]]] = None,
        company_id: Optional[int] = None,
        supplier_id: Optional[int] = None,
        default_kind: str = "sales",
        parent=None,
    ):
        super().__init__(parent)
        self.order = order_data
        self.partner_name = partner_name
        self.all_orders = list(all_orders or ([] if order_data is None else [order_data]))
        self.company_id = company_id
        self.supplier_id = supplier_id

        if self.order is not None:
            self.kind = self.order.get("kind", "sales")
            self.partner_id = int(self.order.get("partner_id") or 0)
            self.balance = _f(self.order.get("balance") or 0.0)
        else:
            self.kind = "sales" if str(default_kind).lower() in ("sales", "sale") else "purchase"
            self.partner_id = int((company_id if self.kind == "sales" else supplier_id) or 0)
            self.balance = 0.0

        # If opened without a specific order, auto-switch kind if only the other side has advances & open orders
        if self.order is None and self.company_id and self.supplier_id:
            in_advs = OrderMoneyService.get_available_advances("sales", int(self.company_id), direction="in")
            out_advs = OrderMoneyService.get_available_advances("purchase", int(self.supplier_id), direction="out")
            if self.kind == "sales" and not in_advs and out_advs:
                self.kind = "purchase"
                self.partner_id = int(self.supplier_id)
            elif self.kind == "purchase" and not out_advs and in_advs:
                self.kind = "sales"
                self.partner_id = int(self.company_id)

        self._load_kind_data()

        title_ref = self.order.get("order_no", "") if self.order else self.partner_name
        self.setWindowTitle(f"Use Advance • {title_ref}")
        self.setMinimumWidth(520)
        self._build_ui()

    def _load_kind_data(self):
        direction = "in" if self.kind == "sales" else "out"
        self.available_advances = (
            OrderMoneyService.get_available_advances(self.kind, self.partner_id, direction=direction)
            if self.partner_id else []
        )
        self.total_avail_adv = round(sum(_f(a["amount"]) for a in self.available_advances), 2)
        self.open_orders = sorted(
            [
                o for o in self.all_orders
                if o.get("kind") == self.kind
                and o.get("status") == "confirmed"
                and _f(o.get("balance")) > 0.005
            ],
            key=lambda x: str(x.get("created_at") or ""),
        )
        self.total_open_balance = round(sum(_f(o.get("balance")) for o in self.open_orders), 2)

    def _build_ui(self):
        main_lay = QVBoxLayout(self)
        main_lay.setSpacing(12)

        info_box = QFrame()
        info_box.setObjectName("info_box")
        info_box.setStyleSheet("""
            QFrame#info_box { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; }
            QFrame#info_box QLabel { border: none; background: transparent; padding: 0px; }
        """)
        ib_lay = QVBoxLayout(info_box)
        ib_lay.setContentsMargins(12, 10, 12, 10)
        ib_lay.setSpacing(4)

        kind_lbl = "Sale Orders (Advance IN)" if self.kind == "sales" else "Purchase Orders (Advance OUT)"
        t_lbl = QLabel(f"<b>Use Advance for {self.partner_name}</b> • {kind_lbl}")
        t_lbl.setStyleSheet("font-size: 14px; color: #0f172a;")
        ib_lay.addWidget(t_lbl)

        self.lbl_avail = QLabel(
            f"Available Advance: <b style='color:#059669;'>₦{self.total_avail_adv:,.2f}</b>  |  "
            f"Total Unpaid Orders Balance ({len(self.open_orders)}): "
            f"<b style='color:#b91c1c;'>₦{self.total_open_balance:,.2f}</b>"
        )
        self.lbl_avail.setStyleSheet("font-size: 13px; color: #334155;")
        ib_lay.addWidget(self.lbl_avail)
        main_lay.addWidget(info_box)

        if not self.available_advances:
            no_lbl = QLabel("⚠️ <i>No unapplied advances found for this order type.</i>")
            no_lbl.setStyleSheet("color: #b91c1c; font-size: 13px;")
            main_lay.addWidget(no_lbl)
            btn_close = QPushButton("Close")
            btn_close.clicked.connect(self.reject)
            main_lay.addWidget(btn_close)
            return

        # Mode selector: Single order vs Loop across all unpaid orders
        mode_box = QFrame()
        mode_box.setStyleSheet("background: #f1f5f9; border-radius: 6px;")
        ml = QVBoxLayout(mode_box)
        ml.setContentsMargins(10, 8, 10, 8)
        ml.setSpacing(6)

        self.grp_mode = QButtonGroup(self)
        self.rad_single = QRadioButton(
            f"Apply to this order only ({self.order.get('order_no', '')} — Bal: ₦{self.balance:,.2f})"
            if self.order else "Apply to a single order"
        )
        self.rad_loop = QRadioButton(
            f"Apply across ALL unpaid orders (Loop / Oldest First — Total: ₦{self.total_open_balance:,.2f})"
        )
        self.grp_mode.addButton(self.rad_single)
        self.grp_mode.addButton(self.rad_loop)

        if self.order is not None:
            self.rad_single.setChecked(True)
        else:
            self.rad_loop.setChecked(True)
            if not self.open_orders:
                self.rad_single.setEnabled(False)

        self.rad_single.toggled.connect(self._on_mode_changed)
        ml.addWidget(self.rad_single)
        ml.addWidget(self.rad_loop)
        main_lay.addWidget(mode_box)

        # Form
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        form.setSpacing(10)

        self.cbo_adv = QComboBox()
        self.cbo_adv.setMinimumHeight(30)
        for adv in self.available_advances:
            d_str = adv["entry_date"].strftime("%d/%m/%Y") if adv.get("entry_date") else "-"
            note_str = f" ({adv['note']})" if adv.get("note") else ""
            self.cbo_adv.addItem(
                f"Advance #{adv['id']} • ₦{adv['amount']:,.2f} ({d_str}){note_str}",
                adv["id"],
            )
        self.cbo_adv.currentIndexChanged.connect(self._on_mode_changed)
        self.lbl_adv_row = QLabel("Select Advance:")
        form.addRow(self.lbl_adv_row, self.cbo_adv)

        self.txt_amount = QLineEdit()
        form.addRow("<b>Amount to Apply (₦):</b>", self.txt_amount)
        main_lay.addLayout(form)

        # Buttons
        btn_box = QHBoxLayout()
        btn_box.addStretch()
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        self.btn_apply = QPushButton("Apply Advance")
        self.btn_apply.setStyleSheet(
            "background-color: #0284c7; color: white; font-weight: bold; padding: 8px 20px; border-radius: 4px;"
        )
        self.btn_apply.clicked.connect(self._apply)
        btn_box.addWidget(btn_cancel)
        btn_box.addWidget(self.btn_apply)
        main_lay.addLayout(btn_box)

        self._on_mode_changed()

    def _selected_adv(self) -> Optional[Dict[str, Any]]:
        idx = self.cbo_adv.currentIndex()
        if 0 <= idx < len(self.available_advances):
            return self.available_advances[idx]
        return None

    def _on_mode_changed(self):
        is_loop = self.rad_loop.isChecked()
        self.lbl_adv_row.setVisible(not is_loop)
        self.cbo_adv.setVisible(not is_loop)
        if is_loop:
            default_amt = min(self.total_avail_adv, self.total_open_balance)
            self.txt_amount.setText(f"{default_amt:,.2f}" if default_amt > 0 else "")
        else:
            adv = self._selected_adv()
            if adv:
                target_bal = self.balance if self.order else (
                    _f(self.open_orders[0]["balance"]) if self.open_orders else 0.0
                )
                default_amt = min(_f(adv["amount"]), target_bal)
                self.txt_amount.setText(f"{default_amt:,.2f}" if default_amt > 0 else "")

    def _apply(self):
        amt = _f(self.txt_amount.text())
        if amt <= 0:
            QMessageBox.warning(self, "Validation Error", "Please enter an amount greater than zero.")
            return

        if self.rad_loop.isChecked():
            if not self.open_orders:
                QMessageBox.warning(self, "No Open Orders", "There are no confirmed unpaid orders to settle.")
                return
            if amt > self.total_avail_adv + 0.01:
                QMessageBox.warning(
                    self, "Insufficient Advance",
                    f"Amount (₦{amt:,.2f}) exceeds total available advance (₦{self.total_avail_adv:,.2f})."
                )
                return
            if amt > self.total_open_balance + 0.01:
                QMessageBox.warning(
                    self, "Exceeds Total Balance",
                    f"Amount (₦{amt:,.2f}) exceeds total unpaid order balance (₦{self.total_open_balance:,.2f})."
                )
                return

            try:
                direction = "in" if self.kind == "sales" else "out"
                remaining_to_apply = round(amt, 2)
                applied_orders = 0

                for o in self.open_orders:
                    if remaining_to_apply <= 0.005:
                        break
                    ord_bal = _f(o["balance"])
                    ord_need = min(ord_bal, remaining_to_apply)
                    while ord_need > 0.005:
                        avail = OrderMoneyService.get_available_advances(
                            self.kind, self.partner_id, direction=direction
                        )
                        if not avail:
                            break
                        cur_adv = avail[0]
                        take = round(min(ord_need, _f(cur_adv["amount"])), 2)
                        if take <= 0.005:
                            break
                        OrderProfileService.apply_advance(
                            kind=self.kind,
                            order_id=int(o["id"]),
                            money_id=int(cur_adv["id"]),
                            amount=take,
                        )
                        ord_need = round(ord_need - take, 2)
                        remaining_to_apply = round(remaining_to_apply - take, 2)
                    applied_orders += 1

                QMessageBox.information(
                    self, "Advance Applied",
                    f"Applied ₦{amt:,.2f} across {applied_orders} order(s)."
                )
                self.accept()
            except Exception as e:
                QMessageBox.critical(self, "Error Applying Advance", str(e))
        else:
            adv = self._selected_adv()
            if not adv:
                return
            target_order = self.order or (self.open_orders[0] if self.open_orders else None)
            if not target_order:
                QMessageBox.warning(self, "No Order", "No open order available to apply this advance to.")
                return
            target_bal = _f(target_order.get("balance"))
            if amt > _f(adv["amount"]) + 0.01:
                QMessageBox.warning(
                    self, "Insufficient Advance",
                    f"Amount (₦{amt:,.2f}) exceeds selected advance balance (₦{adv['amount']:,.2f})."
                )
                return
            if amt > target_bal + 0.01:
                QMessageBox.warning(
                    self, "Exceeds Order Balance",
                    f"Amount (₦{amt:,.2f}) exceeds order balance (₦{target_bal:,.2f})."
                )
                return

            try:
                OrderProfileService.apply_advance(
                    kind=self.kind,
                    order_id=int(target_order["id"]),
                    money_id=int(adv["id"]),
                    amount=amt,
                )
                QMessageBox.information(
                    self, "Advance Applied",
                    f"Successfully applied ₦{amt:,.2f} from Advance #{adv['id']} to {target_order['order_no']}."
                )
                self.accept()
            except Exception as e:
                QMessageBox.critical(self, "Error Applying Advance", str(e))
