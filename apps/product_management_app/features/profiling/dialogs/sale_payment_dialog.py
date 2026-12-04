# apps\product_management_app\features\profiling\dialogs\sale_payment_dialog.py

from datetime import datetime

from PySide2.QtWidgets import (
    QDialog, QVBoxLayout, QLabel, QTableWidget, QTableWidgetItem,
    QPushButton, QHBoxLayout, QHeaderView, QLineEdit, QMessageBox,
    QRadioButton, QButtonGroup, QMenu
)

from PySide2.QtCore import Qt

from database.session import get_session
from shared.config.constants import WALKIN_PARTY_ID
from database.models.sale import Sale
from database.models.payment import Payment
from database.models.advance_allocations import AdvanceAllocation
from database.services.payment_service import PaymentService
from database.services.sale_adjustment_service import SaleAdjustmentService

from sqlalchemy import func, true as sa_true


class SalePaymentDialog(QDialog):

    def __init__(self, party, user_id, parent=None, print_slip=True, walkin_name=None):
        super().__init__(parent)
        
        self.party = party
        # a walk-in is the shared account told apart by name: list only that person's sales
        self.walkin_name = (walkin_name or "").strip() or None
        self.party_id = int(party.id) if party else WALKIN_PARTY_ID
        self.user_id = user_id
        self._last_payment_id: int = 0   # set after each recorded payment, used by Print Receipt
        self._selected_sale_id: int = 0  # set whenever a row is selected, so Print Receipt
                                          # can print that sale's current receipt on demand
        # print_slip kept for backward compatibility with existing callers -
        # no longer drives auto-print (that's been removed entirely); the
        # operator now prints on demand via the Print Receipt button below.

        self.setWindowTitle("Sale Payment")
        self.setMinimumWidth(700)
        self.setMinimumHeight(450)

        layout = QVBoxLayout(self)

        name = getattr(party, "display_name", None) \
            or getattr(party, "name", None) \
            or getattr(party, "full_name", None) \
            or "Customer"
        if self.walkin_name:
            name = self.walkin_name
        title = QLabel(f"Settle Sale for: {name}")

        title.setStyleSheet("font-size:16px; font-weight:600;")
        layout.addWidget(title)

        from apps.product_management_app.features.profiling.dialogs.cash_shortage_banner import CashShortageBanner
        self.shortage_banner = CashShortageBanner(
            party_id=self.party_id, party_name=name, created_by_user_id=self.user_id,
            reference_type="sale",
        )
        layout.addWidget(self.shortage_banner)

        # Total outstanding balance across EVERY sale shown below, computed
        # fresh each time load_sales() runs - so the operator sees the
        # full picture at a glance before deciding what to pay, not just
        # whatever one row happens to be selected.
        self.total_balance_label = QLabel("Total outstanding: \u20a60.00")
        self.total_balance_label.setStyleSheet(
            "font-size:14px; font-weight:600; color:#b02a2a; padding: 4px 0;")
        layout.addWidget(self.total_balance_label)

        self._total_outstanding = 0.0

        # Two ways to pay: select one specific sale (existing, unchanged
        # behavior), or enter one lump amount and let it distribute
        # automatically across the oldest outstanding sales first, moving
        # to the next once each one's own balance is fully covered.
        mode_box = QHBoxLayout()
        self.mode_group = QButtonGroup(self)
        self.rb_select_row = QRadioButton("Pay selected sale")
        self.rb_lump_sum = QRadioButton("Pay a lump sum across oldest sales")
        self.rb_select_row.setChecked(True)
        self.mode_group.addButton(self.rb_select_row)
        self.mode_group.addButton(self.rb_lump_sum)
        mode_box.addWidget(self.rb_select_row)
        mode_box.addWidget(self.rb_lump_sum)
        mode_box.addStretch(1)
        layout.addLayout(mode_box)

        self.rb_select_row.toggled.connect(self._on_mode_changed)

        # --------------------------------------------------
        # SALES TABLE
        # --------------------------------------------------

        self.table = QTableWidget(0, 5)

        self.table.setHorizontalHeaderLabels([
            "Sale ID",
            "Date Booked",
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

        # Free-text context for this specific payment - useful when a
        # partial payment gets completed weeks or days later, so whoever
        # handles the completion understands why the amount looks the way
        # it does (a discount, a special arrangement, etc.) without having
        # to ask around.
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
        self.btn_print_receipt = QPushButton("Print Receipt")
        self.btn_print_receipt.setEnabled(False)
        self.btn_counter_shortage = QPushButton("Counter Shortage")
        self.btn_edit = QPushButton("Edit prices")
        self.btn_edit_prices = self.btn_edit
        self.btn_price_adjustment = self.btn_edit
        self.btn_close = QPushButton("Close")

        btns.addWidget(self.btn_record)
        btns.addWidget(self.btn_print_receipt)
        self.btn_print_balance = QPushButton("Print Balance...")
        self.btn_print_balance.setToolTip("Print what is left (this sale and/or the total still pending), "
                                          "in Hausa or English")
        btns.addWidget(self.btn_print_balance)
        btns.addWidget(self.btn_counter_shortage)
        btns.addWidget(self.btn_edit)
        btns.addWidget(self.btn_close)

        layout.addLayout(btns)

        self.btn_close.clicked.connect(self.reject)
        self.btn_record.clicked.connect(self.record_payment)
        self.btn_print_receipt.clicked.connect(self._print_receipt)
        self.btn_print_balance.clicked.connect(self._print_balance)
        self.btn_counter_shortage.clicked.connect(self._open_counter_shortage)
        self.btn_edit.clicked.connect(lambda: self.edit_prices())

        # --------------------------------------------------
        # LOAD DATA
        # --------------------------------------------------

        self.load_sales()

    # --------------------------------------------------
    # LOAD SALES WITH BALANCE > 0
    # --------------------------------------------------

    def load_sales(self):

        with get_session() as s:

            sales = (
                s.query(Sale)
                .filter(Sale.buyer_party_id == self.party_id)
                .filter(Sale.walkin_name == self.walkin_name if self.walkin_name else sa_true())
                .order_by(Sale.completed_at.asc())
                .all()
            )

            self.table.setRowCount(0)
            total_outstanding = 0.0

            for sale in sales:

                # Reuses SaleAdjustmentService's own formula rather than
                # duplicating it - it already correctly nets out SaleReturn
                # amounts and any manual SaleDiscount adjustments from the
                # Payments section's discount calculator, neither of which
                # this dialog accounted for before (it only ever compared
                # total_amount against payments received).
                nums = SaleAdjustmentService._sale_balance(s, sale)
                total_paid = nums["paid"]
                balance = nums["balance"]

                if balance <= 0.005:
                    continue

                total_outstanding += balance

                r = self.table.rowCount()
                self.table.insertRow(r)

                cols = [
                    str(sale.id),
                    str(sale.completed_at)[:19],
                    f"{nums['net_total']:,.2f}",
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
            self._selected_sale_id = 0
            self.lbl_selected_info.setText("")
            return

        balance = self.table.item(r, 4).text()
        balance = balance.replace(",", "")

        self.amount_input.setText(balance)

        sid = int(self.table.item(r, 0).text())
        b_date = self.table.item(r, 1).text()
        from datetime import datetime
        try:
            d_obj = datetime.fromisoformat(b_date).date()
            days = (datetime.now().date() - d_obj).days
            days_str = f" — {days} day(s) waiting"
        except Exception:
            days_str = ""
        self.lbl_selected_info.setText(f"Selected: SAL-{sid} • Booked: {b_date}{days_str}")

        self._selected_sale_id = sid
        self._last_payment_id = 0
        self.btn_print_receipt.setEnabled(True)

    def _on_mode_changed(self, _checked):
        if self.rb_select_row.isChecked():
            self.table.setEnabled(True)
            self.amount_input.setPlaceholderText("Enter amount")
            self.autofill_amount()
        else:
            # Lump-sum mode - row selection no longer drives the amount
            # field; a single figure gets distributed across every
            # outstanding sale instead, oldest first.
            self.table.clearSelection()
            self.table.setEnabled(False)
            self.amount_input.clear()
            self.amount_input.setPlaceholderText(
                f"Enter total to distribute (max \u20a6{self._total_outstanding:,.2f})")
            self._selected_sale_id = 0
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
            QMessageBox.information(self, "Select Sale", "Select a sale first.")
            return

        try:
            amount = round(float(self.amount_input.text().replace(",", "").strip()), 2)
        except Exception:
            QMessageBox.warning(self, "Invalid Amount", "Enter a valid amount.")
            return

        if amount <= 0:
            QMessageBox.warning(self, "Invalid Amount", "Amount must be greater than zero.")
            return

        sale_id = int(self.table.item(r, 0).text())

        # Always fetch the authoritative remaining balance from the database.
        with get_session() as s:
            sale = s.get(Sale, sale_id)
            if sale is None:
                QMessageBox.warning(self, "Sale Not Found", f"Sale #{sale_id} was not found.")
                self.load_sales()
                return
            balance = round(float(SaleAdjustmentService._sale_balance(s, sale)["balance"]), 2)

        if balance <= 0.005:
            QMessageBox.information(
                self,
                "Already Paid",
                f"SAL-{sale_id} is already fully settled. Remaining balance: \u20a60.00."
            )
            self.load_sales()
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

        # Offer the customer's advance before taking cash (no auto deduction).
        if not self.walkin_name:
            from apps.product_management_app.features.profiling.dialogs.advance_choice_dialog import (
                prompt_and_apply_advance_detail,
            )
            _pname = getattr(self.party, "display_name", "") or getattr(self.party, "full_name", "") or ""
            adv_res = prompt_and_apply_advance_detail(
                self,
                party_id=self.party_id,
                entity_type="sale",
                entity_id=sale_id,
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

                self.load_sales()
                for idx in range(self.table.rowCount()):
                    if int(self.table.item(idx, 0).text()) == sale_id:
                        self.table.setCurrentCell(idx, 0)
                        break

                if remaining_balance <= 0.005:
                    QMessageBox.information(
                        self, "Advance Applied",
                        f"Advance of \u20a6{used:,.2f} covered the full balance on SAL-{sale_id}.\n"
                        f"Remaining balance: \u20a60.00."
                    )
                    self.amount_input.clear()
                    return

                if intended_cash <= 0.005:
                    QMessageBox.information(
                        self, "Advance Applied",
                        f"Advance of \u20a6{used:,.2f} applied to SAL-{sale_id}.\n"
                        f"Remaining balance: \u20a6{remaining_balance:,.2f}.\n\n"
                        "No extra cash payment was recorded."
                    )
                    self.autofill_amount()
                    return

                confirm_cash = QMessageBox.question(
                    self,
                    "Confirm Remaining Cash Payment",
                    f"Advance applied to SAL-{sale_id}: \u20a6{used:,.2f}\n"
                    f"Remaining sale balance: \u20a6{remaining_balance:,.2f}\n\n"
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

            # Track booked date in payment note
            sale_note = ""
            with get_session() as s:
                s_obj = s.get(Sale, sale_id)
                if s_obj and s_obj.completed_at:
                    days = (datetime.now().date() - s_obj.completed_at.date()).days
                    sale_note = f"[Booked: {s_obj.completed_at.strftime('%Y-%m-%d')}, {days}d ago] "

            user_note = self.note_input.text().strip()
            final_note = (sale_note + (user_note or "Manual payment from Payment Tab"))[:255]

            payment_id = PaymentService.record_sale_payment(
                sale_id=sale_id,
                party_id=self.party_id,
                amount=amount,
                created_by_user_id=self.user_id,
                method="manual",
                notes=final_note
            )

            # -----------------------------------------
            # No auto-print - track this payment so Print Receipt (enabled
            # right below) can print it whenever the operator is ready.
            # -----------------------------------------

            self._last_payment_id = int(payment_id or 0)
            self.btn_print_receipt.setEnabled(self._last_payment_id > 0)

            QMessageBox.information(self, "Success", "Payment recorded successfully.")

            self.load_sales()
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

        # Re-fetch fresh, current balances right before distributing - not
        # whatever the table showed when it was last loaded, since another
        # payment could have landed on one of these sales in the meantime.
        with get_session() as s:
            sales = (
                s.query(Sale)
                .filter(Sale.buyer_party_id == self.party_id)
                .filter(Sale.walkin_name == self.walkin_name if self.walkin_name else sa_true())
                .order_by(Sale.completed_at.asc())  # oldest first
                .all()
            )
            outstanding = []
            total = 0.0
            for sale in sales:
                nums = SaleAdjustmentService._sale_balance(s, sale)
                bal = round(float(nums["balance"]), 2)
                if bal > 0.005:
                    outstanding.append((int(sale.id), bal))
                    total += bal
            total = round(total, 2)

        if amount > total + 0.005:
            QMessageBox.warning(
                self, "Amount Too High",
                f"\u20a6{amount:,.2f} exceeds the total outstanding balance "
                f"(\u20a6{total:,.2f}) across all of this customer's sales."
            )
            return
        amount = min(amount, total)

        confirm = QMessageBox.question(
            self, "Confirm Lump Sum Payment",
            f"Distribute \u20a6{amount:,.2f} across the oldest outstanding "
            f"sales, one at a time, until fully applied?",
            QMessageBox.Yes | QMessageBox.No
        )
        if confirm != QMessageBox.Yes:
            return

        note = self.note_input.text().strip()
        remaining = amount
        applied = []
        try:
            for sale_id, balance in outstanding:
                if remaining <= 0:
                    break
                pay_this = min(remaining, balance)
                PaymentService.record_sale_payment(
                    sale_id=sale_id,
                    party_id=self.party_id,
                    amount=pay_this,
                    created_by_user_id=self.user_id,
                    method="manual",
                    notes=(
                        f"Part of a \u20a6{amount:,.2f} lump-sum payment "
                        f"across multiple sales"
                        + (f" - {note}" if note else "")
                    ),
                )
                applied.append((sale_id, pay_this))
                remaining -= pay_this
        except Exception as e:
            # Each record_sale_payment call commits independently, so
            # anything already applied above stays applied even though
            # this one failed - the summary reflects exactly that.
            summary = "\n".join(f"  Sale #{sid}: \u20a6{amt:,.2f}" for sid, amt in applied)
            QMessageBox.critical(
                self, "Distribution Interrupted",
                f"An error occurred partway through: {e}\n\n"
                f"Successfully applied before the error:\n{summary or '  (none)'}"
            )
            self.load_sales()
            self.amount_input.clear()
            self.note_input.clear()
            return

        summary = "\n".join(f"  Sale #{sid}: \u20a6{amt:,.2f}" for sid, amt in applied)
        QMessageBox.information(
            self, "Payment Distributed",
            f"\u20a6{amount:,.2f} distributed across {len(applied)} sale(s):\n\n{summary}"
        )

        self.load_sales()
        self.amount_input.clear()
        self.note_input.clear()

    # --------------------------------------------------
    # PRINT RECEIPT (manual, on demand - no auto-print)
    # --------------------------------------------------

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
            QMessageBox.information(self, "Edit prices", "Select a sale row first.")
            return False
        sale_id = int(self.table.item(r, 0).text())
        dlg = PurchasePriceEditDialog(
            self, sale_id=sale_id, ref=f"SAL-{sale_id}", user_id=self.user_id, kind="sale"
        )
        if dlg.exec_() != dlg.Accepted or not dlg.saved:
            return False
        self.load_sales()
        for idx in range(self.table.rowCount()):
            if int(self.table.item(idx, 0).text()) == sale_id:
                self.table.setCurrentCell(idx, 0)
                break
        self.autofill_amount()
        return True

    def _open_counter_shortage(self):
        from apps.product_management_app.features.profiling.dialogs.shortage_activity_picker_dialog import (
            ShortageActivityPickerDialog,
        )
        name = getattr(self.party, "display_name", None) or getattr(self.party, "full_name", None) or "Customer"
        dlg = ShortageActivityPickerDialog(
            party_id=self.party_id, party_name=name, reference_type="sale",
            created_by_user_id=self.user_id, parent=self,
        )
        dlg.exec_()
        self.shortage_banner.refresh()

    def _print_balance(self):
        """Balance slip: the last payment's sale, else the selected row, else the customer's total."""
        from apps.product_management_app.features.receipts_v2 import open_balance_slip, open_party_balance_slip
        if self._last_payment_id > 0:
            open_balance_slip(self, "payment", self._last_payment_id)
        elif self._selected_sale_id > 0:
            open_balance_slip(self, "sale", self._selected_sale_id)
        else:
            open_party_balance_slip(self, int(self.party.id), self.walkin_name or "")

    def _print_receipt(self):
        if self._last_payment_id > 0:
            # A fresh payment was just recorded - print that specific
            # transaction's receipt, the existing, more precise behavior.
            try:
                from apps.product_management_app.features.receipts_v2 import (
                    print_receipt as print_receipt_doc, PAYMENT, MODE_FULL,
                )
                print_receipt_doc(self, PAYMENT, self._last_payment_id, MODE_FULL)
            except Exception as e:
                QMessageBox.warning(self, "Print Error", f"Could not print receipt:\n{e}")
            return

        if self._selected_sale_id > 0:
            # No new payment recorded this session - print the SALE's own
            # current receipt instead, reflecting its balance as it stands
            # right now (including any manual discount applied elsewhere).
            try:
                from apps.product_management_app.features.receipts_v2 import (
                    print_receipt as print_receipt_doc, SALE, MODE_FULL,
                )
                print_receipt_doc(self, SALE, self._selected_sale_id, MODE_FULL)
            except Exception as e:
                QMessageBox.warning(self, "Print Error", f"Could not print receipt:\n{e}")
            return

        QMessageBox.information(
            self, "Print Receipt", "Select a sale first, or record a payment to print."
        )