# apps\product_management_app\features\profiling\dialogs\purchase_payment_dialog.py

from datetime import datetime

from PySide2.QtWidgets import (
    QDialog, QVBoxLayout, QLabel, QTableWidget, QTableWidgetItem,
    QPushButton, QHBoxLayout, QHeaderView, QLineEdit, QMessageBox,
    QRadioButton, QButtonGroup, QMenu
)

from PySide2.QtCore import Qt

from database.session import get_session
from database.models.purchase import Purchase
from database.models.purchase_return import PurchaseReturn
from database.models.payment import Payment
from database.models.advance_allocations import AdvanceAllocation
from database.services.purchase_adjustment_service import PurchaseAdjustmentService
from database.models.purchase_price_adjustment import PurchasePriceAdjustment
from database.services.payment_service import PaymentService

from sqlalchemy import func, true as sa_true


class PurchasePaymentDialog(QDialog):

    def __init__(self, party, user_id, parent=None, print_slip=True, walkin_name=None):
        super().__init__(parent)

        self.party = party
        # a walk-in is the shared account told apart by name: list only that person's purchases
        self.walkin_name = (walkin_name or "").strip() or None
        self.user_id = user_id
        self._last_payment_id: int = 0   # set after each recorded payment, used by Print Receipt
        self._selected_purchase_id: int = 0  # set whenever a row is selected, so Print Receipt
                                              # can print that purchase's current receipt on demand
        # print_slip kept for backward compatibility with existing callers -
        # no longer drives auto-print (that's been removed entirely); the
        # operator now prints on demand via the Print Receipt button below.

        self.setWindowTitle("Purchase Payment")
        self.setMinimumWidth(700)
        self.setMinimumHeight(450)

        layout = QVBoxLayout(self)

        name = getattr(party, "full_name", None) \
            or getattr(party, "name", None) \
            or getattr(party, "display_name", None) \
            or getattr(party, "party_name", "Supplier")

        if self.walkin_name:
            name = self.walkin_name
        title = QLabel(f"Pay Supplier: {name}")
        
        title.setStyleSheet("font-size:16px; font-weight:600;")
        layout.addWidget(title)

        from apps.product_management_app.features.profiling.dialogs.cash_shortage_banner import CashShortageBanner
        self.shortage_banner = CashShortageBanner(
            party_id=int(self.party.id), party_name=name, created_by_user_id=self.user_id,
            reference_type="purchase",
        )
        layout.addWidget(self.shortage_banner)

        # Total outstanding balance across EVERY purchase shown below,
        # computed fresh each time load_purchases() runs.
        self.total_balance_label = QLabel("Total outstanding: \u20a60.00")
        self.total_balance_label.setStyleSheet(
            "font-size:14px; font-weight:600; color:#b02a2a; padding: 4px 0;")
        layout.addWidget(self.total_balance_label)

        self._total_outstanding = 0.0

        mode_box = QHBoxLayout()
        self.mode_group = QButtonGroup(self)
        self.rb_select_row = QRadioButton("Pay selected purchase")
        self.rb_lump_sum = QRadioButton("Pay a lump sum across oldest purchases")
        self.rb_select_row.setChecked(True)
        self.mode_group.addButton(self.rb_select_row)
        self.mode_group.addButton(self.rb_lump_sum)
        mode_box.addWidget(self.rb_select_row)
        mode_box.addWidget(self.rb_lump_sum)
        mode_box.addStretch(1)
        layout.addLayout(mode_box)

        self.rb_select_row.toggled.connect(self._on_mode_changed)

        # --------------------------------------------------
        # PURCHASE TABLE
        # --------------------------------------------------

        self.table = QTableWidget(0, 7)

        self.table.setHorizontalHeaderLabels([
            "Purchase ID",
            "Booked Date",
            "Date Weighed",
            "Ticket",
            "Total",
            "Paid",
            "Balance"
        ])

        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self.autofill_amount)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._row_menu)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)

        layout.addWidget(self.table)

        self.lbl_selected_info = QLabel("")
        self.lbl_selected_info.setStyleSheet("font-size:12px; color:#4b5563; font-weight:600; padding:2px;")
        layout.addWidget(self.lbl_selected_info)

        # --------------------------------------------------
        # PAYMENT INPUT
        # --------------------------------------------------

        pay_box = QHBoxLayout()

        lbl = QLabel("Payment Amount:")
        self.amount_input = QLineEdit()
        self.amount_input.setPlaceholderText("Enter amount")

        pay_box.addWidget(lbl)
        pay_box.addWidget(self.amount_input)

        layout.addLayout(pay_box)

        # Same as SalePaymentDialog - free-text context for this specific
        # payment, useful when a partial payment gets completed weeks or
        # days later.
        note_box = QHBoxLayout()
        note_box.addWidget(QLabel("Note:"))
        self.note_input = QLineEdit()
        self.note_input.setPlaceholderText(
            "Optional - e.g. \"10% discount agreed\", \"balance due next week\"")
        note_box.addWidget(self.note_input)
        layout.addLayout(note_box)

        # --------------------------------------------------
        # ACTION BUTTONS
        # --------------------------------------------------

        btns = QHBoxLayout()

        self.btn_record = QPushButton("Record Payment")
        self.btn_close = QPushButton("Close")

        btns.addWidget(self.btn_record)
        self.btn_print_receipt = QPushButton("Print Receipt")
        self.btn_print_receipt.setEnabled(False)
        btns.addWidget(self.btn_print_receipt)
        self.btn_print_balance = QPushButton("Print Balance...")
        self.btn_print_balance.setToolTip("Print what is left (this purchase and/or the total still pending), "
                                          "in Hausa or English")
        btns.addWidget(self.btn_print_balance)
        self.btn_counter_shortage = QPushButton("Counter Shortage")
        btns.addWidget(self.btn_counter_shortage)
        self.btn_edit = QPushButton("Edit prices")
        self.btn_edit_prices = self.btn_edit
        btns.addWidget(self.btn_edit)
        self.btn_price_adjustment = QPushButton("Price Adjustment")
        btns.addWidget(self.btn_price_adjustment)
        btns.addWidget(self.btn_close)

        layout.addLayout(btns)

        self.btn_close.clicked.connect(self.reject)
        self.btn_record.clicked.connect(self.record_payment)
        self.btn_print_receipt.clicked.connect(self._print_receipt)
        self.btn_print_balance.clicked.connect(self._print_balance)
        self.btn_counter_shortage.clicked.connect(self._open_counter_shortage)
        self.btn_edit.clicked.connect(lambda: self.edit_prices())
        self.btn_price_adjustment.clicked.connect(self._open_price_adjustment)

        # --------------------------------------------------
        # LOAD DATA
        # --------------------------------------------------

        self.load_purchases()

    # --------------------------------------------------
    # LOAD PURCHASES WITH BALANCE > 0
    # --------------------------------------------------

    def load_purchases(self):

        with get_session() as s:

            purchases = (
                s.query(Purchase)
                .filter(Purchase.supplier_party_id == int(self.party.id))
                .filter(Purchase.walkin_name == self.walkin_name if self.walkin_name else sa_true())
                .order_by(Purchase.completed_at.asc())   # FIFO
                .all()
            )

            from database.models.weigh_ticket import WeighTicket
            weigh_tickets = {
                int(wt.purchase_id): wt
                for wt in s.query(WeighTicket).filter(WeighTicket.purchase_id.in_([p.id for p in purchases])).all()
            } if purchases else {}

            self.table.setRowCount(0)
            total_outstanding = 0.0

            for p in purchases:

                # One shared definition of "what is still owed" (cash, advances, swaps/set-offs, returns,
                # price adjustments; voided = nothing) - the same numbers every other screen shows.
                nums = PurchaseAdjustmentService._purchase_balance(s, p)
                total_paid, net_total, balance = nums["paid"], nums["net_total"], nums["balance"]

                if balance <= 0.005:
                    continue

                total_outstanding += balance

                r = self.table.rowCount()
                self.table.insertRow(r)

                wt = weigh_tickets.get(int(p.id))
                weighed_str = wt.created_at.strftime("%Y-%m-%d %H:%M") if wt and wt.created_at else "-"
                ticket_str = (wt.ticket_no or f"WT-{wt.id:05d}") if wt else "-"
                booked_str = str(p.completed_at)[:19] if p.completed_at else "-"

                cols = [
                    str(p.id),
                    booked_str,
                    weighed_str,
                    ticket_str,
                    f"{net_total:,.2f}",
                    f"{total_paid:,.2f}",
                    f"{balance:,.2f}"
                ]

                for c, val in enumerate(cols):

                    it = QTableWidgetItem(val)

                    if c >= 2:
                        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                    self.table.setItem(r, c, it)

        self.total_balance_label.setText(f"Total outstanding: \u20a6{total_outstanding:,.2f}")
        self._total_outstanding = total_outstanding


    def autofill_amount(self):

        r = self.table.currentRow()

        if r < 0:
            self._selected_purchase_id = 0
            self.lbl_selected_info.setText("")
            return

        balance = self.table.item(r, 6).text()
        balance = balance.replace(",", "")

        self.amount_input.setText(balance)

        pid = int(self.table.item(r, 0).text())
        b_date = self.table.item(r, 1).text()
        w_date = self.table.item(r, 2).text()
        t_no = self.table.item(r, 3).text()
        if w_date and w_date != "-":
            self.lbl_selected_info.setText(f"Selected: PUR-{pid} • Weighed on {w_date} (Ticket: {t_no}) • Booked: {b_date}")
        else:
            self.lbl_selected_info.setText(f"Selected: PUR-{pid} • Booked: {b_date}")

        self._selected_purchase_id = pid
        self._last_payment_id = 0
        self.btn_print_receipt.setEnabled(True)

    def _on_mode_changed(self, _checked):
        if self.rb_select_row.isChecked():
            self.table.setEnabled(True)
            self.amount_input.setPlaceholderText("Enter amount")
            self.autofill_amount()
        else:
            self.table.clearSelection()
            self.table.setEnabled(False)
            self.amount_input.clear()
            self.amount_input.setPlaceholderText(
                f"Enter total to distribute (max \u20a6{self._total_outstanding:,.2f})")
            self._selected_purchase_id = 0
            self._last_payment_id = 0
            self.btn_print_receipt.setEnabled(False)

    # --------------------------------------------------
    # RECORD PAYMENT
    # --------------------------------------------------

    def record_payment(self):
        if self.rb_lump_sum.isChecked():
            self._record_lump_sum_payment()
            return

        r = self.table.currentRow()

        if r < 0:
            QMessageBox.information(self, "Select Purchase", "Select a purchase first.")
            return

        try:
            amount = round(float(self.amount_input.text().replace(",", "").strip()), 2)
        except Exception:
            QMessageBox.warning(self, "Invalid Amount", "Enter a valid amount.")
            return

        if amount <= 0:
            QMessageBox.warning(self, "Invalid Amount", "Amount must be greater than zero.")
            return

        purchase_id = int(self.table.item(r, 0).text())

        # Always fetch the authoritative remaining balance from the database
        # (never trust a stale table cell; column 4 was Total while Balance is column 6).
        with get_session() as s:
            pur = s.get(Purchase, purchase_id)
            if pur is None:
                QMessageBox.warning(self, "Purchase Not Found", f"Purchase #{purchase_id} was not found.")
                self.load_purchases()
                return
            balance = round(float(PurchaseAdjustmentService._purchase_balance(s, pur)["balance"]), 2)

        if balance <= 0.005:
            QMessageBox.information(
                self,
                "Already Paid",
                f"PUR-{purchase_id} is already fully settled. Remaining balance: \u20a60.00."
            )
            self.load_purchases()
            self.amount_input.clear()
            return

        if amount > balance + 0.005:
            QMessageBox.warning(
                self,
                "Overpayment",
                f"Amount (\u20a6{amount:,.2f}) exceeds the remaining balance (\u20a6{balance:,.2f})."
            )
            return
        amount = min(amount, balance)

        # Offer the supplier's advance before paying cash (no auto deduction).
        if not self.walkin_name:
            from apps.product_management_app.features.profiling.dialogs.advance_choice_dialog import (
                prompt_and_apply_advance_detail,
            )
            _pname = getattr(self.party, "display_name", "") or getattr(self.party, "full_name", "") or ""
            adv_res = prompt_and_apply_advance_detail(
                self,
                party_id=int(self.party.id),
                entity_type="purchase",
                entity_id=purchase_id,
                balance=balance,
                user_id=self.user_id,
                party_name=_pname,
            )
            if adv_res["cancelled"]:
                return

            used = float(adv_res["advance_used"] or 0.0)
            if used > 0.004:
                remaining_balance = round(float(adv_res["remaining_balance"] or 0.0), 2)
                intended_cash = round(max(min(amount - used, remaining_balance), 0.0), 2)

                self.load_purchases()
                for idx in range(self.table.rowCount()):
                    if int(self.table.item(idx, 0).text()) == purchase_id:
                        self.table.setCurrentCell(idx, 0)
                        break

                if remaining_balance <= 0.005:
                    QMessageBox.information(
                        self, "Advance Applied",
                        f"Advance of \u20a6{used:,.2f} covered the full balance on PUR-{purchase_id}.\n"
                        f"Remaining balance: \u20a60.00."
                    )
                    self.amount_input.clear()
                    return

                if intended_cash <= 0.005:
                    QMessageBox.information(
                        self, "Advance Applied",
                        f"Advance of \u20a6{used:,.2f} applied to PUR-{purchase_id}.\n"
                        f"Remaining balance: \u20a6{remaining_balance:,.2f}.\n\n"
                        "No extra cash payment was recorded."
                    )
                    self.autofill_amount()
                    return

                confirm_cash = QMessageBox.question(
                    self,
                    "Confirm Remaining Cash Payment",
                    f"Advance applied to PUR-{purchase_id}: \u20a6{used:,.2f}\n"
                    f"Remaining purchase balance: \u20a6{remaining_balance:,.2f}\n\n"
                    f"Record cash payment of \u20a6{intended_cash:,.2f} now?\n"
                    f"(Choose No to keep only the advance applied and leave \u20a6{remaining_balance:,.2f} remaining.)",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.Yes,
                )
                if confirm_cash != QMessageBox.Yes:
                    self.autofill_amount()
                    return

                balance = remaining_balance
                amount = intended_cash

        try:

            # -----------------------------------------
            # RECORD PAYMENT
            # -----------------------------------------

            # Track date weighed / booked in payment metadata note
            wt_note = ""
            with get_session() as s:
                from database.models.weigh_ticket import WeighTicket
                wt = s.query(WeighTicket).filter(WeighTicket.purchase_id == purchase_id).first()
                if wt and wt.created_at:
                    days = (datetime.now().date() - wt.created_at.date()).days
                    wt_note = f"[Weighed: {wt.created_at.strftime('%Y-%m-%d')}, {wt.ticket_no or f'WT-{wt.id:05d}'}, {days}d ago] "
                else:
                    pur = s.get(Purchase, purchase_id)
                    if pur and pur.completed_at:
                        days = (datetime.now().date() - pur.completed_at.date()).days
                        wt_note = f"[Booked: {pur.completed_at.strftime('%Y-%m-%d')}, {days}d ago] "

            user_note = self.note_input.text().strip()
            final_note = (wt_note + (user_note or "Manual supplier payment from Payment Tab"))[:255]

            payment_id = PaymentService.record_purchase_payment(
                purchase_id=purchase_id,
                party_id=int(self.party.id),
                amount=amount,
                created_by_user_id=self.user_id,
                method="manual",
                notes=final_note
            )

            # -----------------------------------------
            # -----------------------------------------
            # No auto-print - track this payment so Print Receipt (enabled
            # right below) can print it whenever the operator is ready.
            # -----------------------------------------

            self._last_payment_id = int(payment_id or 0)
            self.btn_print_receipt.setEnabled(self._last_payment_id > 0)

            QMessageBox.information(self, "Success", "Payment recorded successfully.")

            self.load_purchases()
            self.amount_input.clear()
            self.note_input.clear()

        except Exception as e:

            QMessageBox.critical(self, "Payment Failed", str(e))

    def _record_lump_sum_payment(self):
        try:
            amount = round(float(self.amount_input.text().replace(",", "").strip()), 2)
        except Exception:
            QMessageBox.warning(self, "Invalid Amount", "Enter a valid amount.")
            return

        if amount <= 0:
            QMessageBox.warning(self, "Invalid Amount", "Amount must be greater than zero.")
            return

        with get_session() as s:
            purchases = (
                s.query(Purchase)
                .filter(Purchase.supplier_party_id == int(self.party.id))
                .filter(Purchase.walkin_name == self.walkin_name if self.walkin_name else sa_true())
                .order_by(Purchase.completed_at.asc())  # oldest first
                .all()
            )
            outstanding = []
            total = 0.0
            for p in purchases:
                balance = round(float(PurchaseAdjustmentService._purchase_balance(s, p)["balance"]), 2)
                if balance > 0.005:
                    outstanding.append((int(p.id), balance))
                    total += balance
            total = round(total, 2)

        if amount > total + 0.005:
            QMessageBox.warning(
                self, "Amount Too High",
                f"\u20a6{amount:,.2f} exceeds the total outstanding balance "
                f"(\u20a6{total:,.2f}) across all of this supplier's purchases."
            )
            return
        amount = min(amount, total)

        confirm = QMessageBox.question(
            self, "Confirm Lump Sum Payment",
            f"Distribute \u20a6{amount:,.2f} across the oldest outstanding "
            f"purchases, one at a time, until fully applied?",
            QMessageBox.Yes | QMessageBox.No
        )
        if confirm != QMessageBox.Yes:
            return

        note = self.note_input.text().strip()
        remaining = amount
        applied = []
        try:
            for purchase_id, balance in outstanding:
                if remaining <= 0:
                    break
                pay_this = min(remaining, balance)
                PaymentService.record_purchase_payment(
                    purchase_id=purchase_id,
                    party_id=int(self.party.id),
                    amount=pay_this,
                    created_by_user_id=self.user_id,
                    method="manual",
                    notes=(
                        f"Part of a \u20a6{amount:,.2f} lump-sum payment "
                        f"across multiple purchases"
                        + (f" - {note}" if note else "")
                    ),
                )
                applied.append((purchase_id, pay_this))
                remaining -= pay_this
        except Exception as e:
            summary = "\n".join(f"  Purchase #{pid}: \u20a6{amt:,.2f}" for pid, amt in applied)
            QMessageBox.critical(
                self, "Distribution Interrupted",
                f"An error occurred partway through: {e}\n\n"
                f"Successfully applied before the error:\n{summary or '  (none)'}"
            )
            self.load_purchases()
            self.amount_input.clear()
            self.note_input.clear()
            return

        summary = "\n".join(f"  Purchase #{pid}: \u20a6{amt:,.2f}" for pid, amt in applied)
        QMessageBox.information(
            self, "Payment Distributed",
            f"\u20a6{amount:,.2f} distributed across {len(applied)} purchase(s):\n\n{summary}"
        )

        self.load_purchases()
        self.amount_input.clear()
        self.note_input.clear()

    # --------------------------------------------------
    # PRINT RECEIPT (manual, on demand - no auto-print)
    # --------------------------------------------------

    def _open_counter_shortage(self):
        from apps.product_management_app.features.profiling.dialogs.shortage_activity_picker_dialog import (
            ShortageActivityPickerDialog,
        )
        name = getattr(self.party, "full_name", None) or getattr(self.party, "display_name", None) or "Supplier"
        dlg = ShortageActivityPickerDialog(
            party_id=int(self.party.id), party_name=name, reference_type="purchase",
            created_by_user_id=self.user_id, parent=self,
        )
        dlg.exec_()
        self.shortage_banner.refresh()

    def _row_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if not 0 <= row < self.table.rowCount():
            return
        self.table.setCurrentCell(row, 0)
        menu = QMenu(self)
        menu.addAction("Edit prices…").triggered.connect(lambda: self.edit_prices(row))
        menu.exec_(self.table.viewport().mapToGlobal(pos))

    def edit_prices(self, row: int = -1) -> bool:
        from apps.product_management_app.features.profiling.dialogs.purchase_price_edit_dialog import (
            PurchasePriceEditDialog,
        )
        r = self.table.currentRow() if row < 0 else row
        if not 0 <= r < self.table.rowCount():
            QMessageBox.information(self, "Edit prices", "Select a purchase row first.")
            return False
        purchase_id = int(self.table.item(r, 0).text())
        dlg = PurchasePriceEditDialog(
            self, purchase_id=purchase_id, ref=f"PUR-{purchase_id}", user_id=self.user_id, kind="purchase"
        )
        if dlg.exec_() != dlg.Accepted or not dlg.saved:
            return False
        self.load_purchases()
        for idx in range(self.table.rowCount()):
            if int(self.table.item(idx, 0).text()) == purchase_id:
                self.table.setCurrentCell(idx, 0)
                break
        self.autofill_amount()
        return True

    def _open_price_adjustment(self):
        if 0 <= self.table.currentRow() < self.table.rowCount():
            self.edit_prices(self.table.currentRow())
            return
        from apps.product_management_app.features.profiling.dialogs.purchase_price_adjustment_dialog import (
            PurchasePriceAdjustmentDialog,
        )
        name = getattr(self.party, "full_name", None) or getattr(self.party, "display_name", None) or "Supplier"
        dlg = PurchasePriceAdjustmentDialog(
            party_id=int(self.party.id), party_name=name,
            created_by_user_id=self.user_id, parent=self,
        )
        dlg.exec_()
        # load_purchases() now correctly accounts for adjustments itself
        # (see the fix in that method), so reloading it in place is
        # genuinely automatic - the affected row's balance updates
        # immediately, without closing this dialog or requiring the
        # operator to reopen it as a second action.
        self.load_purchases()

    def _print_balance(self):
        """Balance slip: the last payment's purchase, else the selected row, else the supplier's total."""
        from apps.product_management_app.features.receipts_v2 import open_balance_slip, open_party_balance_slip
        if self._last_payment_id > 0:
            open_balance_slip(self, "payment", self._last_payment_id)
        elif self._selected_purchase_id > 0:
            open_balance_slip(self, "purchase", self._selected_purchase_id)
        else:
            open_party_balance_slip(self, int(self.party.id), self.walkin_name or "")

    def _print_receipt(self):
        if self._last_payment_id > 0:
            try:
                from apps.product_management_app.features.receipts_v2 import (
                    print_receipt as print_receipt_doc, PAYMENT, MODE_FULL,
                )
                print_receipt_doc(self, PAYMENT, self._last_payment_id, MODE_FULL)
            except Exception as e:
                QMessageBox.warning(self, "Print Error", f"Could not print receipt:\n{e}")
            return

        if self._selected_purchase_id > 0:
            try:
                from apps.product_management_app.features.receipts_v2 import (
                    print_receipt as print_receipt_doc, PURCHASE, MODE_FULL,
                )
                print_receipt_doc(self, PURCHASE, self._selected_purchase_id, MODE_FULL)
            except Exception as e:
                QMessageBox.warning(self, "Print Error", f"Could not print receipt:\n{e}")
            return

        QMessageBox.information(
            self, "Print Receipt", "Select a purchase first, or record a payment to print."
        )