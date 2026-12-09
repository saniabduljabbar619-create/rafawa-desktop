# apps/product_management_app/features/closings/views/closings_tab.py
# -*- coding: utf-8 -*-
"""
Customer Profile Closings Tab:
  - Displays ONLY the 4 remaining ("left") balances matching the Customer Profile KPIs:
      1. Payables Left     (remaining unpaid Purchases)
      2. Receivables Left  (remaining unpaid Sales)
      3. Advance IN Left   (remaining unused Customer Deposits)
      4. Advance OUT Left  (remaining unused Advances Given)
  - Option C Date & Time filter (From -> To, default To = Now) with scope selector:
      * Cumulative Left (As of To)
      * Within From -> To Window
  - Closings History table showing each recorded closing's 4 remaining balances
    with Details & Slip actions.
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, Optional

from PySide2.QtCore import QDateTime, QTimer, Qt
from PySide2.QtGui import QColor
from PySide2.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateTimeEdit,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from apps.product_management_app.features.closings.closing_detail_dialog import ClosingDetailDialog
from apps.product_management_app.features.closings.new_closing_dialog import NewClosingDialog
from apps.product_management_app.features.receipts_v2.closing_slip_dialog import open_closing_slip
from database.services.closing_service import ClosingService


def _money(val: float) -> str:
    return f"\u20a6{float(val or 0):,.2f}"


def _parse_dt(text: str) -> Optional[datetime]:
    raw = (text or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw[:len(fmt) + 2].strip(), fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(raw.replace("Z", ""))
    except ValueError:
        return None


def _qdt_to_py(qdt: QDateTime) -> datetime:
    d = qdt.date()
    t = qdt.time()
    return datetime(d.year(), d.month(), d.day(), t.hour(), t.minute(), t.second())


def _make_kpi_card(title: str, subtitle: str, accent_hex: str) -> tuple:
    card = QFrame()
    card.setStyleSheet(
        f"QFrame {{ background-color: #ffffff; border: 1px solid #e2e8f0; "
        f"border-top: 3px solid {accent_hex}; border-radius: 8px; }}"
        "QLabel { border: none; background: transparent; padding: 0px; }"
    )
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 10, 14, 10)
    lay.setSpacing(4)

    lbl_title = QLabel(title)
    lbl_title.setStyleSheet("font-size: 11px; font-weight: 700; color: #475569; letter-spacing: 0.4px;")

    lbl_val = QLabel(_money(0.0))
    lbl_val.setStyleSheet(f"font-size: 19px; font-weight: 800; color: {accent_hex};")

    lbl_sub = QLabel(subtitle)
    lbl_sub.setStyleSheet("font-size: 11px; color: #64748b;")

    lay.addWidget(lbl_title)
    lay.addWidget(lbl_val)
    lay.addWidget(lbl_sub)
    return card, lbl_val


class ClosingsTab(QWidget):
    def __init__(self, party_id: int, session_user_id: int, parent=None):
        super().__init__(parent)
        self.party_id = int(party_id)
        self.session_user_id = int(session_user_id)
        self._filter_active = False

        main_lay = QVBoxLayout(self)
        main_lay.setContentsMargins(12, 12, 12, 12)
        main_lay.setSpacing(12)

        # -------------------------------------------------------------
        # 1. Option C Date & Time Filter Bar + Record Closing Action
        # -------------------------------------------------------------
        filter_box = QFrame()
        filter_box.setStyleSheet(
            "QFrame { background-color: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; } "
            "QLabel { border: none; background: transparent; color: #334155; font-size: 12px; }"
        )
        f_outer = QVBoxLayout(filter_box)
        f_outer.setContentsMargins(12, 10, 12, 10)
        f_outer.setSpacing(8)

        row_top = QHBoxLayout()
        row_top.setSpacing(8)

        lbl_from = QLabel("<b>From:</b>")
        self.dt_from = QDateTimeEdit()
        self.dt_from.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.dt_from.setCalendarPopup(True)
        self.dt_from.setMinimumWidth(148)
        self.dt_from.setMinimumHeight(30)

        lbl_to = QLabel("<b>To (As of):</b>")
        self.dt_to = QDateTimeEdit()
        self.dt_to.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.dt_to.setCalendarPopup(True)
        self.dt_to.setMinimumWidth(148)
        self.dt_to.setMinimumHeight(30)

        lbl_scope = QLabel("<b>Scope:</b>")
        self.cmb_scope = QComboBox()
        self.cmb_scope.addItem("Cumulative Left (As of To)", "cumulative")
        self.cmb_scope.addItem("Within From -> To Window", "window")
        self.cmb_scope.setMinimumWidth(195)
        self.cmb_scope.setMinimumHeight(30)

        self.btn_apply = QPushButton("Apply")
        self.btn_apply.setMinimumHeight(30)
        self.btn_apply.setMinimumWidth(72)
        self.btn_apply.setStyleSheet(
            "QPushButton { background-color: #1e293b; color: white; font-weight: 600; "
            "padding: 4px 12px; border-radius: 5px; }"
            "QPushButton:hover { background-color: #334155; }"
        )
        self.btn_apply.clicked.connect(self._on_apply_filter)

        self.btn_reset = QPushButton("Reset / Now")
        self.btn_reset.setMinimumHeight(30)
        self.btn_reset.setMinimumWidth(96)
        self.btn_reset.setStyleSheet(
            "QPushButton { background-color: #ffffff; color: #334155; font-weight: 600; "
            "border: 1px solid #cbd5e1; padding: 4px 10px; border-radius: 5px; }"
            "QPushButton:hover { background-color: #f1f5f9; }"
        )
        self.btn_reset.clicked.connect(self._on_reset_filter)

        self.btn_close_now = QPushButton("Record Closing Now")
        self.btn_close_now.setToolTip("Rufe Lissafin Lokaci")
        self.btn_close_now.setMinimumHeight(30)
        self.btn_close_now.setMinimumWidth(148)
        self.btn_close_now.setStyleSheet(
            "QPushButton { background-color: #059669; color: white; font-weight: 700; "
            "padding: 4px 14px; border-radius: 5px; }"
            "QPushButton:hover { background-color: #047857; }"
        )
        self.btn_close_now.clicked.connect(self._on_record_closing)

        row_top.addWidget(lbl_from)
        row_top.addWidget(self.dt_from)
        row_top.addWidget(lbl_to)
        row_top.addWidget(self.dt_to)
        row_top.addWidget(lbl_scope)
        row_top.addWidget(self.cmb_scope)
        row_top.addWidget(self.btn_apply)
        row_top.addWidget(self.btn_reset)
        row_top.addStretch()
        row_top.addWidget(self.btn_close_now)
        f_outer.addLayout(row_top)

        self.lbl_filter_status = QLabel("")
        self.lbl_filter_status.setStyleSheet("font-size: 11.5px; color: #475569;")
        f_outer.addWidget(self.lbl_filter_status)

        main_lay.addWidget(filter_box)

        # -------------------------------------------------------------
        # 2. 4 Remaining-Balance KPI Cards (ONLY remaining balances)
        # -------------------------------------------------------------
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)

        card_pay, self.lbl_payable_left = _make_kpi_card(
            "PAYABLES LEFT", "Remaining unpaid Purchases", "#dc2626"
        )
        card_rec, self.lbl_receivable_left = _make_kpi_card(
            "RECEIVABLES LEFT", "Remaining unpaid Sales", "#2563eb"
        )
        card_ain, self.lbl_adv_in_left = _make_kpi_card(
            "ADVANCE IN LEFT", "Remaining unused Customer Deposits", "#059669"
        )
        card_aout, self.lbl_adv_out_left = _make_kpi_card(
            "ADVANCE OUT LEFT", "Remaining unused Advances Given", "#7c3aed"
        )

        kpi_row.addWidget(card_pay, 1)
        kpi_row.addWidget(card_rec, 1)
        kpi_row.addWidget(card_ain, 1)
        kpi_row.addWidget(card_aout, 1)
        main_lay.addLayout(kpi_row)

        # -------------------------------------------------------------
        # 3. Closings History Table (Remaining Balances at Each Closing)
        # -------------------------------------------------------------
        hist_header = QHBoxLayout()
        hist_title = QLabel("<b>Closings History — Remaining Balances at Each Closing</b>")
        hist_title.setStyleSheet("font-size: 13px; color: #0f172a;")
        self.lbl_hist_count = QLabel("")
        self.lbl_hist_count.setStyleSheet("font-size: 11.5px; color: #64748b;")
        hist_header.addWidget(hist_title)
        hist_header.addStretch()
        hist_header.addWidget(self.lbl_hist_count)
        main_lay.addLayout(hist_header)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "Closing #",
            "Closed Date & Time",
            "Payables Left",
            "Receivables Left",
            "Advance IN Left",
            "Advance OUT Left",
            "Actions",
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.verticalHeader().setMinimumSectionSize(40)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.Stretch)
        hdr.setSectionResizeMode(6, QHeaderView.Fixed)
        self.table.setColumnWidth(6, 162)
        self.table.setAlternatingRowColors(True)
        self.table.setStyleSheet("QTableWidget { background-color: white; border: 1px solid #e2e8f0; }")
        main_lay.addWidget(self.table, 1)

        self._reset_datetime_defaults()
        self._last_day = datetime.now().date()
        self._midnight_timer = QTimer(self)
        self._midnight_timer.timeout.connect(self._check_midnight_rollover)
        self._midnight_timer.start(60_000)
        self.refresh_data()

    def _check_midnight_rollover(self):
        today = datetime.now().date()
        if today != self._last_day:
            self._last_day = today
            self.refresh_data()

    # ------------------------------------------------------------------
    # Filter helpers
    # ------------------------------------------------------------------
    def _reset_datetime_defaults(self):
        now_qdt = QDateTime.currentDateTime()
        from_qdt = now_qdt.addDays(-30)
        from_qdt.setTime(from_qdt.time().fromString("00:00", "HH:mm"))
        self.dt_from.setDateTime(from_qdt)
        self.dt_to.setDateTime(now_qdt)
        self.cmb_scope.setCurrentIndex(0)
        self._filter_active = False

    def _on_apply_filter(self):
        from_dt = _qdt_to_py(self.dt_from.dateTime())
        to_dt = _qdt_to_py(self.dt_to.dateTime())
        if from_dt > to_dt:
            QMessageBox.warning(
                self,
                "Invalid Date Range",
                "'From' date/time cannot be later than 'To' date/time.",
            )
            return
        self._filter_active = True
        self.refresh_data()

    def _on_reset_filter(self):
        self._reset_datetime_defaults()
        self._last_day = datetime.now().date()
        self._midnight_timer = QTimer(self)
        self._midnight_timer.timeout.connect(self._check_midnight_rollover)
        self._midnight_timer.start(60_000)
        self.refresh_data()

    def _check_midnight_rollover(self):
        today = datetime.now().date()
        if today != self._last_day:
            self._last_day = today
            self.refresh_data()

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------
    def refresh_data(self):
        try:
            ClosingService.ensure_daily_midnight_snapshot(self.party_id, self.session_user_id)
        except Exception:
            pass

        if not self._filter_active:
            # Keep "To" synced to current time on live refresh
            self.dt_to.setDateTime(QDateTime.currentDateTime())

        from_dt = _qdt_to_py(self.dt_from.dateTime())
        to_dt = _qdt_to_py(self.dt_to.dateTime())
        scope = self.cmb_scope.currentData() or "cumulative"
        period_start = from_dt if scope == "window" else None

        # 1. Update 4 Remaining-Balance KPI Cards
        try:
            rem = ClosingService.compute_remaining_balances(
                self.party_id,
                as_of=to_dt,
                period_start=period_start,
            )
            self.lbl_payable_left.setText(_money(rem.get("payable", 0.0)))
            self.lbl_receivable_left.setText(_money(rem.get("receivable", 0.0)))
            self.lbl_adv_in_left.setText(_money(rem.get("advance_in", 0.0)))
            self.lbl_adv_out_left.setText(_money(rem.get("advance_out", 0.0)))

            if scope == "window":
                self.lbl_filter_status.setText(
                    f"Showing remaining balances for transactions in "
                    f"<b>{from_dt.strftime('%Y-%m-%d %H:%M')}</b> -> "
                    f"<b>{to_dt.strftime('%Y-%m-%d %H:%M')}</b> (settled up to To)"
                )
            else:
                mode_tag = "Live (Now)" if not self._filter_active else "Filtered"
                self.lbl_filter_status.setText(
                    f"Showing cumulative remaining balances as of "
                    f"<b>{to_dt.strftime('%Y-%m-%d %H:%M')}</b> ({mode_tag})"
                )
        except Exception:
            self.lbl_payable_left.setText(_money(0.0))
            self.lbl_receivable_left.setText(_money(0.0))
            self.lbl_adv_in_left.setText(_money(0.0))
            self.lbl_adv_out_left.setText(_money(0.0))

        # 2. Update Closings History Table (remaining balances at each closing)
        try:
            closings = ClosingService.list_closings(party_id=self.party_id, limit=200)
            filtered = []
            for c in closings:
                c_dt = _parse_dt(c.get("period_end") or c.get("created_at") or "")
                if self._filter_active and c_dt is not None:
                    if c_dt < from_dt or c_dt > to_dt:
                        continue
                filtered.append((c, c_dt))

            self.lbl_hist_count.setText(f"{len(filtered)} closing(s)")
            self.table.setRowCount(len(filtered))

            for row, (c, c_dt) in enumerate(filtered):
                cid = int(c.get("id"))
                cno = c.get("closing_no", "")
                closed_str = c.get("period_end") or c.get("created_at") or ""

                it_no = QTableWidgetItem(cno)
                it_no.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                self.table.setItem(row, 0, it_no)

                it_dt = QTableWidgetItem(closed_str)
                it_dt.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                self.table.setItem(row, 1, it_dt)

                rem_snap = self._extract_row_remaining(cid, c_dt)
                self._set_money_cell(row, 2, rem_snap.get("payable", 0.0), "#dc2626")
                self._set_money_cell(row, 3, rem_snap.get("receivable", 0.0), "#2563eb")
                self._set_money_cell(row, 4, rem_snap.get("advance_in", 0.0), "#059669")
                self._set_money_cell(row, 5, rem_snap.get("advance_out", 0.0), "#7c3aed")

                act_widget = QWidget()
                act_lay = QHBoxLayout(act_widget)
                act_lay.setContentsMargins(6, 4, 6, 4)
                act_lay.setSpacing(6)

                btn_view = QPushButton("Details")
                btn_view.setMinimumHeight(28)
                btn_view.setMinimumWidth(68)
                btn_view.setStyleSheet(
                    "QPushButton { font-size: 11px; font-weight: 600; padding: 3px 10px; "
                    "background-color: #f1f5f9; color: #0f172a; border: 1px solid #cbd5e1; border-radius: 4px; }"
                    "QPushButton:hover { background-color: #e2e8f0; }"
                )
                btn_view.clicked.connect(lambda checked=False, x=cid: self._on_view_details(x))

                btn_print = QPushButton("Slip")
                btn_print.setMinimumHeight(28)
                btn_print.setMinimumWidth(56)
                btn_print.setStyleSheet(
                    "QPushButton { font-size: 11px; font-weight: 600; padding: 3px 10px; "
                    "background-color: #1e3a8a; color: white; border: none; border-radius: 4px; }"
                    "QPushButton:hover { background-color: #1d4ed8; }"
                )
                btn_print.clicked.connect(lambda checked=False, x=cid: self._on_print_slip(x))

                act_lay.addWidget(btn_view)
                act_lay.addWidget(btn_print)
                self.table.setCellWidget(row, 6, act_widget)
                self.table.setRowHeight(row, 42)
        except Exception:
            self.table.setRowCount(0)
            self.lbl_hist_count.setText("0 closing(s)")

    def _extract_row_remaining(self, closing_id: int, as_of_dt: Optional[datetime]) -> Dict[str, float]:
        full = ClosingService.get_closing_by_id(closing_id) or {}
        det = full.get("details") or {}
        saved = det.get("remaining_balances")
        if isinstance(saved, dict) and any(k in saved for k in ("payable", "receivable", "advance_in", "advance_out")):
            return {
                "payable": float(saved.get("payable") or 0.0),
                "receivable": float(saved.get("receivable") or 0.0),
                "advance_in": float(saved.get("advance_in") or 0.0),
                "advance_out": float(saved.get("advance_out") or 0.0),
            }
        # Fallback for historical closings recorded before remaining_balances snapshot was stored
        return ClosingService.compute_remaining_balances(
            self.party_id,
            as_of=as_of_dt or datetime.now(),
        )

    def _set_money_cell(self, row: int, col: int, amount: float, accent_hex: str):
        val = float(amount or 0.0)
        it = QTableWidgetItem(_money(val))
        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        if val > 0.005:
            it.setForeground(QColor(accent_hex))
        else:
            it.setForeground(QColor("#64748b"))
        self.table.setItem(row, col, it)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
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
