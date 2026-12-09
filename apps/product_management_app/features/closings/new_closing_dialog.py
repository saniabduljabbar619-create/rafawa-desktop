# apps/product_management_app/features/closings/new_closing_dialog.py
# -*- coding: utf-8 -*-
"""
Dialog to calculate, preview, and record a new Customer Closing period.
"""
from __future__ import annotations

from typing import Optional
from PySide2.QtCore import Qt
from PySide2.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTextEdit, QFrame, QMessageBox,
)

from database.services.closing_service import ClosingService
from apps.product_management_app.features.receipts_v2.closing_slip_dialog import open_closing_slip


def _money(val: float) -> str:
    return f"\u20a6{float(val or 0):,.2f}"


class NewClosingDialog(QDialog):
    def __init__(self, party_id: int, user_id: int, parent=None):
        super().__init__(parent)
        self.party_id = int(party_id)
        self.user_id = int(user_id)
        self.calc_data = {}
        self.recorded_result = None

        self.setWindowTitle("Record Customer Closing Period")
        self.setMinimumWidth(620)
        self.setMinimumHeight(480)

        main_lay = QVBoxLayout(self)
        main_lay.setSpacing(12)

        # Header
        self.lbl_head = QLabel("<b>Calculating live unclosed activity...</b>")
        self.lbl_head.setStyleSheet("font-size: 15px; color: #0f172a;")
        main_lay.addWidget(self.lbl_head)

        # Metrics display box
        self.metrics_box = QFrame()
        self.metrics_box.setObjectName("metrics_box")
        self.metrics_box.setStyleSheet("""
            QFrame#metrics_box {
                background-color: #f8fafc;
                border: 1.5px solid #cbd5e1;
                border-radius: 8px;
            }
            QFrame#metrics_box QLabel {
                border: none;
                background: transparent;
                padding: 0px;
            }
        """)
        self.box_lay = QVBoxLayout(self.metrics_box)
        self.box_lay.setContentsMargins(14, 12, 14, 12)
        main_lay.addWidget(self.metrics_box)

        # Notes input
        lbl_notes = QLabel("<b>Closing Notes (optional):</b>")
        main_lay.addWidget(lbl_notes)
        self.txt_notes = QTextEdit()
        self.txt_notes.setPlaceholderText("e.g. Evening closing round-up, agreed reconciliation...")
        self.txt_notes.setMaximumHeight(65)
        main_lay.addWidget(self.txt_notes)

        # Buttons
        btn_lay = QHBoxLayout()
        self.btn_confirm = QPushButton("Confirm && Record Closing")
        self.btn_confirm.setStyleSheet(
            "background-color: #059669; color: white; font-weight: bold; padding: 8px 18px; border-radius: 4px;"
        )
        self.btn_confirm.clicked.connect(self._do_record)

        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)

        btn_lay.addStretch()
        btn_lay.addWidget(btn_cancel)
        btn_lay.addWidget(self.btn_confirm)
        main_lay.addLayout(btn_lay)

        self._load_computation()

    def _load_computation(self):
        try:
            self.calc_data = ClosingService.compute_closing(self.party_id)
        except Exception as e:
            QMessageBox.critical(self, "Calculation Error", f"Failed to compute closing: {e}")
            self.reject()
            return

        name = self.calc_data.get("party_name", "Customer")
        rem = self.calc_data.get("remaining_balances") or {}
        now_str = self.calc_data.get("period_end")
        now_fmt = now_str.strftime("%Y-%m-%d %H:%M") if hasattr(now_str, "strftime") else str(now_str)[:16]
        self.lbl_head.setText(
            f"<b>KPI Balance Snapshot for {name}</b><br>"
            f"<span style='font-size: 12px; color: #475569;'>"
            f"Exact live balances left from Customer Profile KPI cards as of {now_fmt}</span>"
        )

        # Clear old widgets
        while self.box_lay.count():
            item = self.box_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        grid_lay = QVBoxLayout()
        grid_lay.setSpacing(10)

        def add_line(label: str, val_str: str, bold: bool = False, color: str = "#0f172a"):
            row = QHBoxLayout()
            row.setContentsMargins(0, 4, 0, 4)
            f_size = "15px" if bold else "14px"
            f_weight = "bold" if bold else "600"
            l = QLabel(label)
            l.setStyleSheet(f"font-size: {f_size}; font-weight: {f_weight}; color: {color}; border: none; background: transparent;")
            r = QLabel(val_str)
            r.setStyleSheet(f"font-size: {f_size}; font-weight: {f_weight}; color: {color}; border: none; background: transparent;")
            r.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row.addWidget(l)
            row.addStretch()
            row.addWidget(r)
            grid_lay.addLayout(row)

        pay_left = float(rem.get("payable") or 0.0)
        rec_left = float(rem.get("receivable") or 0.0)
        ain_left = float(rem.get("advance_in") or 0.0)
        aout_left = float(rem.get("advance_out") or 0.0)

        add_line("Payables Left (Bashi da ake bin mu):", _money(pay_left), bold=True, color="#dc2626" if pay_left > 0.005 else "#64748b")
        add_line("Receivables Left (Bashi da muke bi):", _money(rec_left), bold=True, color="#2563eb" if rec_left > 0.005 else "#64748b")
        add_line("Advance IN Left (Kudin Gaba da aka Karba):", _money(ain_left), bold=True, color="#059669" if ain_left > 0.005 else "#64748b")
        add_line("Advance OUT Left (Kudin Gaba da aka Ba shi):", _money(aout_left), bold=True, color="#7c3aed" if aout_left > 0.005 else "#64748b")

        self.box_lay.addLayout(grid_lay)

    def _do_record(self):
        notes = self.txt_notes.toPlainText().strip()
        try:
            self.recorded_result = ClosingService.record_closing(
                party_id=self.party_id,
                user_id=self.user_id,
                notes=notes,
            )
        except Exception as e:
            QMessageBox.critical(self, "Recording Error", f"Failed to record closing: {e}")
            return

        box = QMessageBox(self)
        box.setWindowTitle("Closing Recorded")
        box.setIcon(QMessageBox.Information)
        box.setText(
            f"Closing <b>{self.recorded_result.get('closing_no')}</b> recorded successfully!\n\n"
            f"Closing Balance: {_money(self.recorded_result.get('closing_balance', 0))}\n\n"
            "Would you like to print the 80mm thermal closing slip now?"
        )
        b_print = box.addButton("Print 80mm Slip", QMessageBox.AcceptRole)
        box.addButton("Close", QMessageBox.RejectRole)
        box.exec_()

        if box.clickedButton() is b_print:
            open_closing_slip(self, self.recorded_result)

        self.accept()
