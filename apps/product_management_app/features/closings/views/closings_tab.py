# apps/product_management_app/features/closings/views/closings_tab.py
# -*- coding: utf-8 -*-
"""
Customer Profile Tab: live unclosed period calculation (line-by-line Sales,
Purchase, Advances, Payments with their paid amounts), record closing button,
and historical closings audit table with line-by-line breakdown & print slip actions.
"""
from __future__ import annotations

from typing import Optional
from PySide2.QtCore import Qt
from PySide2.QtWidgets import (
    QAbstractItemView, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QFrame, QMessageBox,
)

from database.services.closing_service import ClosingService
from apps.product_management_app.features.closings.closing_detail_dialog import ClosingDetailDialog
from apps.product_management_app.features.closings.new_closing_dialog import NewClosingDialog
from apps.product_management_app.features.receipts_v2.closing_slip_dialog import open_closing_slip


def _money(val: float) -> str:
    return f"\u20a6{float(val or 0):,.2f}"


class ClosingsTab(QWidget):
    def __init__(self, party_id: int, session_user_id: int, parent=None):
        super().__init__(parent)
        self.party_id = int(party_id)
        self.session_user_id = int(session_user_id)

        main_lay = QVBoxLayout(self)
        main_lay.setContentsMargins(12, 12, 12, 12)
        main_lay.setSpacing(12)

        # -------------------------------------------------------------
        # 1. Top Section: Live Unclosed Period Line-by-Line Statement
        # -------------------------------------------------------------
        preview_box = QFrame()
        preview_box.setStyleSheet(
            "QFrame { background-color: #f8fafc; border: 1.5px solid #cbd5e1; border-radius: 8px; } "
            "QLabel { border: none; background: transparent; padding: 0px; }"
        )
        p_lay = QVBoxLayout(preview_box)
        p_lay.setContentsMargins(12, 10, 12, 10)
        p_lay.setSpacing(8)

        title_row = QHBoxLayout()
        self.lbl_period_info = QLabel("<b>Current Period Activity (Unclosed)</b>")
        self.lbl_period_info.setStyleSheet("font-size: 14px; color: #0f172a;")

        self.btn_close_now = QPushButton("Record Closing Now (Rufe Lissafin Lokaci)")
        self.btn_close_now.setStyleSheet(
            "background-color: #059669; color: white; font-weight: bold; padding: 6px 14px; border-radius: 4px;"
        )
        self.btn_close_now.clicked.connect(self._on_record_closing)

        title_row.addWidget(self.lbl_period_info)
        title_row.addStretch()
        title_row.addWidget(self.btn_close_now)
        p_lay.addLayout(title_row)

        # Line-by-line breakdown display (Sales : ..., Purchase : ..., Advances, Payments)
        self.lbl_live_lines = QLabel("")
        self.lbl_live_lines.setWordWrap(True)
        self.lbl_live_lines.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_live_lines.setStyleSheet(
            "background: #ffffff; border: 1px solid #e2e8f0; border-radius: 6px; padding: 10px; "
            "font-size: 12.5px; color: #1e293b;"
        )
        p_lay.addWidget(self.lbl_live_lines)

        main_lay.addWidget(preview_box)

        # -------------------------------------------------------------
        # 2. Bottom Section: Historical Closings Table (Row-by-row breakdown)
        # -------------------------------------------------------------
        hist_title = QLabel("<b>Closings History / Tarihin Rufewar Lissafi</b>")
        hist_title.setStyleSheet("font-size: 13px; color: #334155; margin-top: 4px;")
        main_lay.addWidget(hist_title)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            "Closing #", "Closed Date", "Period",
            "Closing Breakdown (Sales / Purchase / Payments / Advances)",
            "Closing Balance", "Actions",
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setAlternatingRowColors(True)
        self.table.setStyleSheet("QTableWidget { background-color: white; border: 1px solid #e2e8f0; }")
        main_lay.addWidget(self.table, 1)

        self.refresh_data()

    def refresh_data(self):
        # 1. Update live preview line-by-line
        try:
            live = ClosingService.compute_closing(self.party_id)
            p_start = live.get("period_start")
            p_str = p_start.strftime("%Y-%m-%d %H:%M") if hasattr(p_start, "strftime") else str(p_start)[:16]
            self.lbl_period_info.setText(
                f"<b>Current Period (Unclosed)</b> &nbsp;|&nbsp; "
                f"<span style='font-size: 12px; color: #475569;'>Period since: {p_str} -> Now "
                f"({live.get('activity_count', 0)} activities)</span>"
            )

            sales_paid = sum(float(s.get("settled") or 0) for s in live.get("sales", []))
            purch_paid = sum(float(p.get("settled") or 0) for p in live.get("purchases", []))
            close_bal = float(live.get("closing_balance") or 0)
            bal_color = "#dc2626" if close_bal > 0.005 else ("#059669" if close_bal < -0.005 else "#475569")
            tag = " (Owes us)" if close_bal > 0.005 else (" (We owe)" if close_bal < -0.005 else " (Settled)")

            self.lbl_live_lines.setText(
                f"<b>Opening Balance :</b> {_money(live.get('opening_balance', 0))}<br>"
                f"<b>Sales :</b> {_money(live.get('total_sales', 0))} &nbsp;&nbsp;"
                f"<span style='color:#059669;'>(Payments on Sales: {_money(sales_paid)})</span><br>"
                f"<b>Purchase :</b> {_money(live.get('total_purchases', 0))} &nbsp;&nbsp;"
                f"<span style='color:#0284c7;'>(Payments on Purchases: {_money(purch_paid)})</span><br>"
                f"<b>Advances Out :</b> {_money(live.get('total_advance_out', 0))} &nbsp;&nbsp;|&nbsp;&nbsp; "
                f"<b>Advances In :</b> {_money(live.get('total_advance_in', 0))}<br>"
                f"<b>Payments In :</b> {_money(live.get('total_payments_in', 0))} &nbsp;&nbsp;|&nbsp;&nbsp; "
                f"<b>Payments Out :</b> {_money(live.get('total_payments_out', 0))} &nbsp;&nbsp;|&nbsp;&nbsp; "
                f"<b>Returns :</b> {_money(live.get('total_returns', 0))}<br>"
                f"<b>Projected Closing Balance :</b> "
                f"<span style='color:{bal_color}; font-weight:bold;'>{_money(close_bal)}{tag}</span>"
            )
        except Exception:
            pass

        # 2. Update historical table with line-by-line breakdown
        try:
            closings = ClosingService.list_closings(party_id=self.party_id, limit=200)
            self.table.setRowCount(len(closings))
            for row, c in enumerate(closings):
                cid = int(c.get("id"))
                cno = c.get("closing_no", "")
                self.table.setItem(row, 0, QTableWidgetItem(cno))
                self.table.setItem(row, 1, QTableWidgetItem(c.get("created_at", "")))
                p_range = f"{c.get('period_start', '')[:10]} -> {c.get('period_end', '')[:10]}"
                self.table.setItem(row, 2, QTableWidgetItem(p_range))

                full = ClosingService.get_closing_by_id(cid) or {}
                det = full.get("details") or {}
                s_paid = sum(float(s.get("settled") or 0) for s in det.get("sales", []))
                p_paid = sum(float(p.get("settled") or 0) for p in det.get("purchases", []))

                lines = [
                    f"Sales : {_money(c.get('total_sales', 0))}  (Paid: {_money(s_paid)})",
                    f"Purchase : {_money(c.get('total_purchases', 0))}  (Paid: {_money(p_paid)})",
                    f"Payments In : {_money(c.get('total_payments_in', 0))}  |  Payments Out : {_money(c.get('total_payments_out', 0))}",
                    f"Advances Out : {_money(c.get('total_advance_out', 0))}  |  Advances In : {_money(c.get('total_advance_in', 0))}",
                ]
                self.table.setItem(row, 3, QTableWidgetItem("\n".join(lines)))

                c_bal = float(c.get("closing_balance") or 0)
                bal_it = QTableWidgetItem(_money(c_bal))
                bal_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c_bal > 0.005:
                    bal_it.setForeground(Qt.red)
                elif c_bal < -0.005:
                    bal_it.setForeground(Qt.darkGreen)
                self.table.setItem(row, 4, bal_it)

                act_widget = QWidget()
                act_lay = QHBoxLayout(act_widget)
                act_lay.setContentsMargins(4, 4, 4, 4)
                act_lay.setSpacing(6)

                btn_view = QPushButton("Details")
                btn_view.setStyleSheet("font-size: 11px; padding: 4px 10px;")
                btn_view.clicked.connect(lambda checked=False, x=cid: self._on_view_details(x))

                btn_print = QPushButton("Slip")
                btn_print.setStyleSheet("font-size: 11px; padding: 4px 10px; background-color: #1e3a8a; color: white;")
                btn_print.clicked.connect(lambda checked=False, x=cid: self._on_print_slip(x))

                act_lay.addWidget(btn_view)
                act_lay.addWidget(btn_print)
                self.table.setCellWidget(row, 5, act_widget)

            self.table.resizeRowsToContents()
        except Exception:
            pass

    def _on_record_closing(self):
        dlg = NewClosingDialog(self.party_id, self.session_user_id, parent=self)
        if dlg.exec_() == NewClosingDialog.Accepted:
            self.refresh_data()

    def _on_view_details(self, closing_id: int):
        data = ClosingService.get_closing_by_id(closing_id)
        if not data:
            QMessageBox.warning(self, "Not Found", "Could not load closing details.")
            return
        dlg = ClosingDetailDialog(data, parent=self)
        dlg.exec_()

    def _on_print_slip(self, closing_id: int):
        data = ClosingService.get_closing_by_id(closing_id)
        if not data:
            QMessageBox.warning(self, "Not Found", "Could not load closing data for printing.")
            return
        open_closing_slip(self, data)
