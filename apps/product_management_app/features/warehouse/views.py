# apps/product_management_app/features/warehouse/views.py
"""
The 6 screens of Workspace #4: Independent Warehouse & Custody Management.
All screens are strictly quantity-only (no prices, unit prices, or currency amounts).
"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional

from PySide2.QtCore import QDate, Qt
from PySide2.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from database.models.warehouse import OWNER_TYPE_LABELS, OWNER_TYPES, TXN_TYPE_LABELS, TXN_TYPES
from database.services.warehouse_service import WarehouseService
from shared.auth.permissions import ADMIN_ROLES, has_role
from apps.product_management_app.features.warehouse.dialogs import (
    BorrowProductDialog,
    ItemFormDialog,
    OwnerFormDialog,
    OwnerStatementDialog,
    ReceiveProductDialog,
    ReleaseProductDialog,
    ReturnBorrowedDialog,
    TransferStockDialog,
)
from apps.product_management_app.features.warehouse.style import (
    AMBER,
    BLUE,
    PRIMARY,
    RED,
    WAREHOUSE_STYLE,
    make_kpi_card,
    set_kpi,
)


def _is_admin() -> bool:
    return has_role(*ADMIN_ROLES)


def _qdate_to_date(qd: QDate) -> date:
    return date(qd.year(), qd.month(), qd.day())


def _setup_table(
    tbl: QTableWidget,
    headers: List[str],
    stretch_col: int = 0,
    action_col: Optional[int] = None,
    action_width: int = 130,
) -> None:
    tbl.setColumnCount(len(headers))
    tbl.setHorizontalHeaderLabels(headers)
    tbl.setEditTriggers(QTableWidget.NoEditTriggers)
    tbl.setSelectionBehavior(QTableWidget.SelectRows)
    tbl.setAlternatingRowColors(True)
    tbl.verticalHeader().setVisible(False)
    tbl.verticalHeader().setDefaultSectionSize(44)
    hdr = tbl.horizontalHeader()
    hdr.setSectionResizeMode(QHeaderView.ResizeToContents)
    if 0 <= stretch_col < len(headers):
        hdr.setSectionResizeMode(stretch_col, QHeaderView.Stretch)
    if action_col is not None and 0 <= action_col < len(headers):
        hdr.setSectionResizeMode(action_col, QHeaderView.Fixed)
        hdr.resizeSection(action_col, action_width)


def _fit_action_col(tbl: QTableWidget, action_col: int, min_width: int = 120) -> None:
    """Measure embedded action widgets after rows populate so buttons never clip horizontally or vertically."""
    hh = tbl.horizontalHeader()
    need_w = min_width
    for r in range(tbl.rowCount()):
        cw = tbl.cellWidget(r, action_col)
        if cw is not None:
            cw.ensurePolished()
            need_w = max(need_w, cw.sizeHint().width() + 12)
            need_h = max(44, cw.sizeHint().height() + 10)
            if tbl.rowHeight(r) < need_h:
                tbl.setRowHeight(r, need_h)
    hh.setSectionResizeMode(action_col, QHeaderView.Fixed)
    hh.resizeSection(action_col, need_w)


def _action_bar(*buttons: QPushButton) -> QWidget:
    w = QWidget()
    w.setStyleSheet("background: transparent;")
    lay = QHBoxLayout(w)
    lay.setContentsMargins(6, 4, 6, 4)
    lay.setSpacing(6)
    for b in buttons:
        b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        b.setFixedHeight(28)
        lay.addWidget(b)
    lay.addStretch(1)
    return w


# ------------------------------------------------------------------
# 1. WAREHOUSE DASHBOARD
# ------------------------------------------------------------------
class WarehouseDashboardView(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("whRoot")
        self.setStyleSheet(WAREHOUSE_STYLE)
        WarehouseService.ensure_default_company_owner()

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        # Header + Quick Operations
        top = QHBoxLayout()
        hdr = QVBoxLayout()
        t = QLabel("Warehouse & Custody Dashboard")
        t.setObjectName("whTitle")
        s = QLabel(
            "Tsarin Ajiyar Kayayyaki — quantity-only custody tracking for Company, Farmer, "
            "Fertilizer Dealer & Customer stock (no prices or financial ledger)."
        )
        s.setObjectName("whSub")
        s.setWordWrap(True)
        hdr.addWidget(t)
        hdr.addWidget(s)
        top.addLayout(hdr, 1)

        b_recv = QPushButton("+ Receive")
        b_recv.setObjectName("whPrimary")
        b_rel = QPushButton("Release")
        b_rel.setObjectName("whBlue")
        b_brw = QPushButton("Borrow")
        b_brw.setObjectName("whWarn")
        b_ret = QPushButton("Return Borrowed")
        b_ret.setObjectName("whPrimary")
        b_trf = QPushButton("Transfer")
        b_trf.setObjectName("whGhost")
        b_ref = QPushButton("Refresh")
        b_ref.setObjectName("whGhost")

        b_recv.clicked.connect(lambda: self._run_dialog(ReceiveProductDialog(self)))
        b_rel.clicked.connect(lambda: self._run_dialog(ReleaseProductDialog(self)))
        b_brw.clicked.connect(lambda: self._run_dialog(BorrowProductDialog(self)))
        b_ret.clicked.connect(lambda: self._run_dialog(ReturnBorrowedDialog(self)))
        b_trf.clicked.connect(lambda: self._run_dialog(TransferStockDialog(self)))
        b_ref.clicked.connect(self.refresh)
        for b in (b_recv, b_rel, b_brw, b_ret, b_trf, b_ref):
            top.addWidget(b)
        root.addLayout(top)

        # KPI Row
        kpis = QHBoxLayout()
        kpis.setSpacing(10)
        self.k_stock = make_kpi_card("Total Products in Warehouse", PRIMARY, dark=True)
        self.k_owners = make_kpi_card("Total Product Owners", BLUE)
        self.k_borrowed = make_kpi_card("Total Borrowed Products", AMBER)
        self.k_outstanding = make_kpi_card("Total Outstanding Returns", RED)
        for k in (self.k_stock, self.k_owners, self.k_borrowed, self.k_outstanding):
            kpis.addWidget(k, 1)
        root.addLayout(kpis)

        # Search & Filter Bar (Product, Owner, Category, Date, Transaction Type)
        flt_card = QFrame()
        flt_card.setObjectName("whCard")
        fl = QHBoxLayout(flt_card)
        fl.setContentsMargins(10, 8, 10, 8)
        fl.setSpacing(8)

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Search product, owner, person, or txn ID...")
        self.ed_search.textChanged.connect(self.refresh)

        self.cb_otype = QComboBox()
        self.cb_otype.addItem("All Owner Types", "all")
        for ot in OWNER_TYPES:
            self.cb_otype.addItem(OWNER_TYPE_LABELS[ot], ot)
        self.cb_otype.currentIndexChanged.connect(self.refresh)

        self.cb_cat = QComboBox()
        self.cb_cat.addItem("All Categories", "all")
        self.cb_cat.currentIndexChanged.connect(self.refresh)

        self.cb_txn = QComboBox()
        self.cb_txn.addItem("All Activity Types", "all")
        for tt in TXN_TYPES:
            self.cb_txn.addItem(TXN_TYPE_LABELS[tt], tt)
        self.cb_txn.currentIndexChanged.connect(self.refresh)

        self.chk_dates = QCheckBox("Date Filter")
        self.chk_dates.toggled.connect(self.refresh)
        self.dt_from = QDateEdit(QDate.currentDate().addDays(-30))
        self.dt_from.setCalendarPopup(True)
        self.dt_from.setDisplayFormat("yyyy-MM-dd")
        self.dt_from.dateChanged.connect(self.refresh)
        self.dt_to = QDateEdit(QDate.currentDate())
        self.dt_to.setCalendarPopup(True)
        self.dt_to.setDisplayFormat("yyyy-MM-dd")
        self.dt_to.dateChanged.connect(self.refresh)

        fl.addWidget(self.ed_search, 2)
        fl.addWidget(self.cb_otype)
        fl.addWidget(self.cb_cat)
        fl.addWidget(self.cb_txn)
        fl.addWidget(self.chk_dates)
        fl.addWidget(self.dt_from)
        fl.addWidget(QLabel("to"))
        fl.addWidget(self.dt_to)
        root.addWidget(flt_card)

        # Stock by Owner Table
        lbl_s = QLabel("Current Warehouse Stock by Owner (Separate Custody Accounts)")
        lbl_s.setStyleSheet("font-weight: 800; color: #0b2a24; font-size: 13px;")
        root.addWidget(lbl_s)

        self.tbl_stock = QTableWidget()
        _setup_table(
            self.tbl_stock,
            ["Owner", "Owner Type", "Product", "Category", "Available in Warehouse", "Company Owes Owner", "Actions"],
            stretch_col=2,
            action_col=6,
            action_width=130,
        )
        self.tbl_stock.setMinimumHeight(210)
        root.addWidget(self.tbl_stock, 1)

        # Recent Warehouse Activities Table
        lbl_a = QLabel("Recent Warehouse Activities")
        lbl_a.setStyleSheet("font-weight: 800; color: #0b2a24; font-size: 13px;")
        root.addWidget(lbl_a)

        self.tbl_recent = QTableWidget()
        _setup_table(
            self.tbl_recent,
            ["Txn ID", "Date & Time", "Owner", "Type", "Product", "Change", "Balance After", "Person", "Staff"],
            stretch_col=4,
        )
        self.tbl_recent.setMinimumHeight(210)
        root.addWidget(self.tbl_recent, 1)

        self._load_categories()
        self.refresh()

    def _load_categories(self):
        cur = self.cb_cat.currentData() or "all"
        self.cb_cat.blockSignals(True)
        self.cb_cat.clear()
        self.cb_cat.addItem("All Categories", "all")
        for c in WarehouseService.list_categories():
            self.cb_cat.addItem(c, c)
        idx = self.cb_cat.findData(cur)
        self.cb_cat.setCurrentIndex(max(0, idx))
        self.cb_cat.blockSignals(False)

    def _run_dialog(self, dlg: QDialog):
        if dlg.exec_() == QDialog.Accepted:
            self._load_categories()
            self.refresh()

    def refresh(self):
        d_from = _qdate_to_date(self.dt_from.date()) if self.chk_dates.isChecked() else None
        d_to = _qdate_to_date(self.dt_to.date()) if self.chk_dates.isChecked() else None
        data = WarehouseService.dashboard_summary(
            search=self.ed_search.text(),
            category=self.cb_cat.currentData(),
            owner_type=self.cb_otype.currentData(),
            txn_type=self.cb_txn.currentData(),
            date_from=d_from,
            date_to=d_to,
        )
        set_kpi(self.k_stock, data["total_stock_text"], f"{data['total_stock_lines']} active custody line(s)")
        set_kpi(self.k_owners, str(data["total_owners"]), f"{data['total_catalog_items']} catalog product(s)")
        set_kpi(self.k_borrowed, data["total_borrowed_text"], "Cumulative borrowed by company")
        set_kpi(
            self.k_outstanding,
            data["total_outstanding_returns_text"],
            f"{data['open_borrows_count']} open/partial borrow record(s)",
        )

        rows = data["stock_rows"]
        self.tbl_stock.setRowCount(len(rows))
        for r, ln in enumerate(rows):
            vals = [
                ln["owner_name"],
                ln["owner_type_label"],
                ln["item_name"],
                ln["category"],
                f"{ln['available_fmt']} {ln['unit']}",
                f"{ln['company_owes_fmt']} {ln['unit']}" if ln["company_owes_qty"] > 0 else "0",
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c in (4, 5):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.tbl_stock.setItem(r, c, it)

            b_stmt = QPushButton("Statement")
            b_stmt.setObjectName("whGhost")
            b_stmt.clicked.connect(lambda _=False, oid=ln["owner_id"]: OwnerStatementDialog(oid, self).exec_())
            self.tbl_stock.setCellWidget(r, 6, _action_bar(b_stmt))
        _fit_action_col(self.tbl_stock, 6, 130)

        recent = data["recent_activities"]
        self.tbl_recent.setRowCount(len(recent))
        for r, m in enumerate(recent):
            vals = [
                m["txn_code"], m["datetime_str"], m["owner_name"], m["txn_type_label"],
                m["item_name"], m["delta_fmt"], m["balance_after_fmt"],
                m["person_name"] or "-", m["staff_name"],
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c in (5, 6):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.tbl_recent.setItem(r, c, it)


# ------------------------------------------------------------------
# 2. STOCK & OPERATIONS HUB
# ------------------------------------------------------------------
class WarehouseOperationsView(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("whRoot")
        self.setStyleSheet(WAREHOUSE_STYLE)
        WarehouseService.ensure_default_company_owner()

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        t = QLabel("Stock Custody & Operations")
        t.setObjectName("whTitle")
        s = QLabel("Record Receive, Release, Company Borrow, Partial/Full Return, or Owner-to-Owner Stock Transfer.")
        s.setObjectName("whSub")
        root.addWidget(t)
        root.addWidget(s)

        # 5 Primary Operation Cards
        ops = QHBoxLayout()
        ops.setSpacing(10)
        for title, sub, btn_txt, obj, factory in (
            ("Receive Product", "Shigowar Kaya (+)", "+ Receive", "whPrimary", lambda: ReceiveProductDialog(self)),
            ("Release Product", "Owner Collection (-)", "Release", "whBlue", lambda: ReleaseProductDialog(self)),
            ("Borrow Product", "Aron Kaya (Company)", "Borrow", "whWarn", lambda: BorrowProductDialog(self)),
            ("Return Borrowed", "Partial / Full Return", "Return", "whPrimary", lambda: ReturnBorrowedDialog(self)),
            ("Stock Transfer", "Owner → Owner", "Transfer", "whGhost", lambda: TransferStockDialog(self)),
        ):
            card = QFrame()
            card.setObjectName("whCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(6)
            lt = QLabel(title)
            lt.setStyleSheet("font-weight: 800; color: #0b2a24; font-size: 13px;")
            ls = QLabel(sub)
            ls.setStyleSheet("color: #6b7280; font-size: 11px;")
            b = QPushButton(btn_txt)
            b.setObjectName(obj)
            b.clicked.connect(lambda _=False, f=factory: self._run(f()))
            cl.addWidget(lt)
            cl.addWidget(ls)
            cl.addWidget(b)
            ops.addWidget(card, 1)
        root.addLayout(ops)

        # Filter bar
        flt = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Filter by owner name, product name, or category...")
        self.ed_search.textChanged.connect(self.refresh)
        self.cb_otype = QComboBox()
        self.cb_otype.addItem("All Owner Types", "all")
        for ot in OWNER_TYPES:
            self.cb_otype.addItem(OWNER_TYPE_LABELS[ot], ot)
        self.cb_otype.currentIndexChanged.connect(self.refresh)
        flt.addWidget(self.ed_search, 2)
        flt.addWidget(self.cb_otype)
        root.addLayout(flt)

        self.tbl = QTableWidget()
        _setup_table(
            self.tbl,
            ["Owner", "Category", "Product", "Available Qty", "Company Owes", "Quick Actions"],
            stretch_col=2,
            action_col=5,
            action_width=260,
        )
        root.addWidget(self.tbl, 1)
        self.refresh()

    def _run(self, dlg: QDialog):
        if dlg.exec_() == QDialog.Accepted:
            self.refresh()

    def refresh(self):
        rows = WarehouseService.list_balances(
            owner_type=self.cb_otype.currentData(),
            search=self.ed_search.text(),
        )
        self.tbl.setRowCount(len(rows))
        for r, ln in enumerate(rows):
            vals = [
                f"{ln['owner_name']} ({ln['owner_type_label']})",
                ln["category"],
                ln["item_name"],
                f"{ln['available_fmt']} {ln['unit']}",
                f"{ln['company_owes_fmt']} {ln['unit']}" if ln["company_owes_qty"] > 0 else "0",
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c in (3, 4):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.tbl.setItem(r, c, it)

            oid, iid = ln["owner_id"], ln["item_id"]
            b_rel = QPushButton("Release")
            b_rel.setObjectName("whBlue")
            b_rel.clicked.connect(
                lambda _=False, o=oid, i=iid: self._run(ReleaseProductDialog(self, preset_owner_id=o, preset_item_id=i))
            )
            btns = [b_rel]
            if ln["owner_type"] != "company":
                b_brw = QPushButton("Borrow")
                b_brw.setObjectName("whWarn")
                b_brw.clicked.connect(
                    lambda _=False, o=oid, i=iid: self._run(BorrowProductDialog(self, preset_owner_id=o, preset_item_id=i))
                )
                btns.append(b_brw)
            b_trf = QPushButton("Transfer")
            b_trf.setObjectName("whGhost")
            b_trf.clicked.connect(
                lambda _=False, o=oid, i=iid: self._run(TransferStockDialog(self, preset_from_owner_id=o, preset_item_id=i))
            )
            btns.append(b_trf)
            self.tbl.setCellWidget(r, 5, _action_bar(*btns))
        _fit_action_col(self.tbl, 5, 260)


# ------------------------------------------------------------------
# 3. BORROWS & PARTIAL RETURNS TRACKER
# ------------------------------------------------------------------
class WarehouseBorrowsView(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("whRoot")
        self.setStyleSheet(WAREHOUSE_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        top = QHBoxLayout()
        hdr = QVBoxLayout()
        t = QLabel("Company Borrowings & Returns (Aron Kaya)")
        t.setObjectName("whTitle")
        s = QLabel("Every borrow record stays OPEN / PARTIAL until 100% of the borrowed quantity is returned.")
        s.setObjectName("whSub")
        hdr.addWidget(t)
        hdr.addWidget(s)
        top.addLayout(hdr, 1)

        b_new = QPushButton("+ New Borrow")
        b_new.setObjectName("whWarn")
        b_new.clicked.connect(lambda: self._run(BorrowProductDialog(self)))
        b_ret = QPushButton("Record Return")
        b_ret.setObjectName("whPrimary")
        b_ret.clicked.connect(lambda: self._run(ReturnBorrowedDialog(self)))
        top.addWidget(b_new)
        top.addWidget(b_ret)
        root.addLayout(top)

        flt = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Search borrow #, owner, or product...")
        self.ed_search.textChanged.connect(self.refresh)
        self.cb_status = QComboBox()
        self.cb_status.addItem("Open & Partial (Unreturned)", "active")
        self.cb_status.addItem("All Borrow Records", "all")
        self.cb_status.addItem("Open Only", "open")
        self.cb_status.addItem("Partial Only", "partial")
        self.cb_status.addItem("Closed (Fully Returned)", "closed")
        self.cb_status.currentIndexChanged.connect(self.refresh)
        flt.addWidget(self.ed_search, 2)
        flt.addWidget(self.cb_status)
        root.addLayout(flt)

        self.tbl = QTableWidget()
        _setup_table(
            self.tbl,
            ["Borrow #", "Date", "Owner", "Product", "Borrowed", "Returned", "Outstanding", "Status", "Actions"],
            stretch_col=2,
            action_col=8,
            action_width=200,
        )
        root.addWidget(self.tbl, 1)
        self.refresh()

    def _run(self, dlg: QDialog):
        if dlg.exec_() == QDialog.Accepted:
            self.refresh()

    def refresh(self):
        rows = WarehouseService.list_borrows(
            status=self.cb_status.currentData(),
            search=self.ed_search.text(),
        )
        self.tbl.setRowCount(len(rows))
        for r, br in enumerate(rows):
            vals = [
                br["borrow_no"],
                br["borrow_date"],
                f"{br['owner_name']} ({br['owner_type_label']})",
                br["item_name"],
                f"{br['original_fmt']} {br['unit']}",
                f"{br['returned_fmt']} {br['unit']}",
                f"{br['outstanding_fmt']} {br['unit']}",
                br["status"].upper(),
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c in (4, 5, 6):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.tbl.setItem(r, c, it)

            btns: List[QPushButton] = []
            if br["status"] in ("open", "partial"):
                b_ret = QPushButton("Return")
                b_ret.setObjectName("whPrimary")
                b_ret.clicked.connect(
                    lambda _=False, bid=br["id"]: self._run(ReturnBorrowedDialog(self, preset_borrow_id=bid))
                )
                btns.append(b_ret)
            b_st = QPushButton("Statement")
            b_st.setObjectName("whGhost")
            b_st.clicked.connect(lambda _=False, oid=br["owner_id"]: OwnerStatementDialog(oid, self).exec_())
            btns.append(b_st)
            self.tbl.setCellWidget(r, 8, _action_bar(*btns))
        _fit_action_col(self.tbl, 8, 200)


# ------------------------------------------------------------------
# 4. OWNERS & STATEMENTS
# ------------------------------------------------------------------
class WarehouseOwnersView(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("whRoot")
        self.setStyleSheet(WAREHOUSE_STYLE)
        WarehouseService.ensure_default_company_owner()

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        top = QHBoxLayout()
        hdr = QVBoxLayout()
        t = QLabel("Product Owners & Custody Statements")
        t.setObjectName("whTitle")
        s = QLabel("Manage Company, Farmer, Fertilizer Dealer & Other Customer accounts. Double-click any owner for their PDF statement.")
        s.setObjectName("whSub")
        hdr.addWidget(t)
        hdr.addWidget(s)
        top.addLayout(hdr, 1)

        b_add = QPushButton("+ Add Owner")
        b_add.setObjectName("whPrimary")
        b_add.clicked.connect(self._add_owner)
        top.addWidget(b_add)
        root.addLayout(top)

        flt = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Search owner name or phone...")
        self.ed_search.textChanged.connect(self.refresh)
        self.cb_otype = QComboBox()
        self.cb_otype.addItem("All Owner Types", "all")
        for ot in OWNER_TYPES:
            self.cb_otype.addItem(OWNER_TYPE_LABELS[ot], ot)
        self.cb_otype.currentIndexChanged.connect(self.refresh)
        flt.addWidget(self.ed_search, 2)
        flt.addWidget(self.cb_otype)
        root.addLayout(flt)

        self.tbl = QTableWidget()
        _setup_table(
            self.tbl,
            ["Owner Name", "Owner Type", "Phone", "Available Stock", "Company Owes Owner", "Actions"],
            stretch_col=0,
            action_col=5,
            action_width=290,
        )
        self.tbl.cellDoubleClicked.connect(self._on_dbl_click)
        root.addWidget(self.tbl, 1)

        self._rows: List[Dict[str, Any]] = []
        self.refresh()

    def _add_owner(self):
        if OwnerFormDialog(self).exec_() == QDialog.Accepted:
            self.refresh()

    def _edit_owner(self, owner: Dict[str, Any]):
        if OwnerFormDialog(self, owner=owner).exec_() == QDialog.Accepted:
            self.refresh()

    def _archive_owner(self, owner: Dict[str, Any]):
        if QMessageBox.question(
            self, "Archive Owner", f"Archive '{owner['name']}'? (Only allowed when stock and borrows are 0.)"
        ) != QMessageBox.Yes:
            return
        try:
            WarehouseService.archive_owner(int(owner["id"]), archived=True)
            self.refresh()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot Archive Owner", str(exc))

    def _delete_owner(self, owner: Dict[str, Any]):
        reason, ok = QInputDialog.getText(
            self,
            f"Delete Customer / Owner — {owner['name']}",
            f"Delete '{owner['name']}' from Warehouse & Custody?\n"
            f"(Only allowed when available stock and open borrows are 0.)\n\n"
            f"Optional audit reason:",
        )
        if not ok:
            return
        try:
            res = WarehouseService.delete_owner(int(owner["id"]), reason=reason)
            if res.get("mode") == "hard":
                QMessageBox.information(self, "Deleted", f"'{owner['name']}' has been permanently deleted.")
            else:
                QMessageBox.information(
                    self,
                    "Removed from Active List",
                    f"'{owner['name']}' had past custody movements, so they have been removed "
                    f"from active lists while preserving the immutable movement ledger.",
                )
            self.refresh()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot Delete Customer", str(exc))

    def _on_dbl_click(self, row: int, _col: int):
        if 0 <= row < len(self._rows):
            OwnerStatementDialog(int(self._rows[row]["id"]), self).exec_()

    def refresh(self):
        self._rows = WarehouseService.list_owners(
            owner_type=self.cb_otype.currentData(),
            search=self.ed_search.text(),
        )
        self.tbl.setRowCount(len(self._rows))
        is_adm = _is_admin()
        for r, o in enumerate(self._rows):
            vals = [
                o["name"],
                o["owner_type_label"],
                o["phone"] or "-",
                o["available_summary"],
                o["outstanding_borrow_summary"],
            ]
            for c, v in enumerate(vals):
                self.tbl.setItem(r, c, QTableWidgetItem(v))

            b_st = QPushButton("Statement / PDF")
            b_st.setObjectName("whPrimary")
            b_st.clicked.connect(lambda _=False, oid=o["id"]: OwnerStatementDialog(oid, self).exec_())
            b_ed = QPushButton("Edit")
            b_ed.setObjectName("whGhost")
            b_ed.clicked.connect(lambda _=False, ow=o: self._edit_owner(ow))
            btns = [b_st, b_ed]
            if is_adm and o["owner_type"] != "company":
                b_del = QPushButton("Delete")
                b_del.setObjectName("whDanger")
                b_del.clicked.connect(lambda _=False, ow=o: self._delete_owner(ow))
                btns.append(b_del)
            self.tbl.setCellWidget(r, 5, _action_bar(*btns))
        _fit_action_col(self.tbl, 5, 300)


# ------------------------------------------------------------------
# 5. STOCK MOVEMENT HISTORY (TARIHIN MATSIN KAYA)
# ------------------------------------------------------------------
class WarehouseHistoryView(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("whRoot")
        self.setStyleSheet(WAREHOUSE_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        top = QHBoxLayout()
        hdr = QVBoxLayout()
        t = QLabel("Stock Movement History (Tarihin Matsin Kaya)")
        t.setObjectName("whTitle")
        s = QLabel("Immutable audit trail of every warehouse movement. Only Administrators can void/reverse an entry with a logged reason.")
        s.setObjectName("whSub")
        hdr.addWidget(t)
        hdr.addWidget(s)
        top.addLayout(hdr, 1)

        b_csv = QPushButton("Export CSV")
        b_csv.setObjectName("whGhost")
        b_csv.clicked.connect(self._export_csv)
        b_ref = QPushButton("Refresh")
        b_ref.setObjectName("whGhost")
        b_ref.clicked.connect(self.refresh)
        top.addWidget(b_csv)
        top.addWidget(b_ref)
        root.addLayout(top)

        flt = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Search Txn ID, owner, product, person, bay, or notes...")
        self.ed_search.textChanged.connect(self.refresh)

        self.cb_txn = QComboBox()
        self.cb_txn.addItem("All Types", "all")
        for tt in TXN_TYPES:
            self.cb_txn.addItem(TXN_TYPE_LABELS[tt], tt)
        self.cb_txn.currentIndexChanged.connect(self.refresh)

        self.chk_dates = QCheckBox("Date Range")
        self.chk_dates.toggled.connect(self.refresh)
        self.dt_from = QDateEdit(QDate.currentDate().addDays(-30))
        self.dt_from.setCalendarPopup(True)
        self.dt_from.setDisplayFormat("yyyy-MM-dd")
        self.dt_from.dateChanged.connect(self.refresh)
        self.dt_to = QDateEdit(QDate.currentDate())
        self.dt_to.setCalendarPopup(True)
        self.dt_to.setDisplayFormat("yyyy-MM-dd")
        self.dt_to.dateChanged.connect(self.refresh)

        flt.addWidget(self.ed_search, 2)
        flt.addWidget(self.cb_txn)
        flt.addWidget(self.chk_dates)
        flt.addWidget(self.dt_from)
        flt.addWidget(QLabel("to"))
        flt.addWidget(self.dt_to)
        root.addLayout(flt)

        self.tbl = QTableWidget()
        _setup_table(
            self.tbl,
            ["Txn ID", "Date & Time", "Owner", "Product", "Type", "Change", "Balance After", "Person", "Staff", "Notes / Bay", "Admin"],
            stretch_col=9,
            action_col=10,
            action_width=100,
        )
        root.addWidget(self.tbl, 1)

        self._rows: List[Dict[str, Any]] = []
        self.refresh()

    def _void_row(self, mv: Dict[str, Any]):
        reason, ok = QInputDialog.getText(
            self,
            f"Admin Void / Reverse {mv['txn_code']}",
            f"Enter the mandatory audit reason to reverse {mv['txn_code']} ({mv['quantity_fmt']} {mv['item_name']}):",
        )
        if not ok:
            return
        try:
            WarehouseService.void_movement(int(mv["id"]), reason=reason)
            QMessageBox.information(self, "Reversed", f"{mv['txn_code']} has been reversed with a full audit entry.")
            self.refresh()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot Void Transaction", str(exc))

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Movement History CSV", "Warehouse_Movements.csv", "CSV Files (*.csv)")
        if not path:
            return
        WarehouseService.export_movements_csv(self._rows, path)
        QMessageBox.information(self, "Exported", f"Saved movement history CSV to:\n{path}")

    def refresh(self):
        d_from = _qdate_to_date(self.dt_from.date()) if self.chk_dates.isChecked() else None
        d_to = _qdate_to_date(self.dt_to.date()) if self.chk_dates.isChecked() else None
        self._rows = WarehouseService.list_movements(
            txn_type=self.cb_txn.currentData(),
            date_from=d_from,
            date_to=d_to,
            search=self.ed_search.text(),
            include_voided=True,
            limit=500,
        )
        self.tbl.setRowCount(len(self._rows))
        is_adm = _is_admin()
        for r, m in enumerate(self._rows):
            note_parts = []
            if m["bay_location"]:
                note_parts.append(f"[{m['bay_location']}]")
            if m["purpose"]:
                note_parts.append(m["purpose"])
            if m["notes"]:
                note_parts.append(m["notes"])
            if m["is_voided"]:
                note_parts.insert(0, f"VOIDED ({m['void_reason']})")
            vals = [
                m["txn_code"], m["datetime_str"], m["owner_name"], m["item_name"],
                m["txn_type_label"], m["delta_fmt"], m["balance_after_fmt"],
                m["person_name"] or "-", m["staff_name"], " · ".join(note_parts),
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c in (5, 6):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.tbl.setItem(r, c, it)

            if is_adm and not m["is_voided"] and m["txn_type"] != "void_reversal":
                b_v = QPushButton("Void")
                b_v.setObjectName("whDanger")
                b_v.clicked.connect(lambda _=False, mv=m: self._void_row(mv))
                self.tbl.setCellWidget(r, 10, _action_bar(b_v))
            else:
                self.tbl.setItem(r, 10, QTableWidgetItem("VOIDED" if m["is_voided"] else "-"))
        _fit_action_col(self.tbl, 10, 100)


# ------------------------------------------------------------------
# 6. WAREHOUSE PRODUCTS CATALOG (QUANTITY-ONLY)
# ------------------------------------------------------------------
class WarehouseItemsView(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("whRoot")
        self.setStyleSheet(WAREHOUSE_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        top = QHBoxLayout()
        hdr = QVBoxLayout()
        t = QLabel("Warehouse Products Catalog (Quantity-Only)")
        t.setObjectName("whTitle")
        s = QLabel("Independent custody product list — no prices, unit costs, or commercial values.")
        s.setObjectName("whSub")
        hdr.addWidget(t)
        hdr.addWidget(s)
        top.addLayout(hdr, 1)

        b_add = QPushButton("+ Add Product")
        b_add.setObjectName("whPrimary")
        b_add.clicked.connect(self._add_item)
        top.addWidget(b_add)
        root.addLayout(top)

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Search product name or category...")
        self.ed_search.textChanged.connect(self.refresh)
        root.addWidget(self.ed_search)

        self.tbl = QTableWidget()
        _setup_table(
            self.tbl,
            ["Product Name", "Category", "Default Unit", "Total in Warehouse", "Owners Holding", "Actions"],
            stretch_col=0,
            action_col=5,
            action_width=175,
        )
        root.addWidget(self.tbl, 1)
        self.refresh()

    def _add_item(self):
        if ItemFormDialog(self).exec_() == QDialog.Accepted:
            self.refresh()

    def _edit_item(self, item: Dict[str, Any]):
        if ItemFormDialog(self, item=item).exec_() == QDialog.Accepted:
            self.refresh()

    def _archive_item(self, item: Dict[str, Any]):
        if QMessageBox.question(
            self, "Archive Product", f"Archive '{item['name']}'? (Only allowed when total stock and open borrows are 0.)"
        ) != QMessageBox.Yes:
            return
        try:
            WarehouseService.archive_item(int(item["id"]), archived=True)
            self.refresh()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot Archive Product", str(exc))

    def refresh(self):
        rows = WarehouseService.list_items(search=self.ed_search.text())
        self.tbl.setRowCount(len(rows))
        is_adm = _is_admin()
        for r, it in enumerate(rows):
            vals = [
                it["name"],
                it["category"],
                it["default_unit"],
                it["total_stock_summary"],
                str(it["owner_count"]),
            ]
            for c, v in enumerate(vals):
                self.tbl.setItem(r, c, QTableWidgetItem(v))

            b_ed = QPushButton("Edit")
            b_ed.setObjectName("whGhost")
            b_ed.clicked.connect(lambda _=False, x=it: self._edit_item(x))
            btns = [b_ed]
            if is_adm:
                b_ar = QPushButton("Archive")
                b_ar.setObjectName("whDanger")
                b_ar.clicked.connect(lambda _=False, x=it: self._archive_item(x))
                btns.append(b_ar)
            self.tbl.setCellWidget(r, 5, _action_bar(*btns))
        _fit_action_col(self.tbl, 5, 175)


# ------------------------------------------------------------------
# 7. WAREHOUSE AUDIT LOG (ADMIN ONLY — WHO DID WHAT)
# ------------------------------------------------------------------
class WarehouseAuditLogView(QWidget):
    """Admin-only view showing every Warehouse action with staff username, role, and timestamp."""

    def __init__(self):
        super().__init__()
        self.setObjectName("whRoot")
        self.setStyleSheet(WAREHOUSE_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        top = QHBoxLayout()
        hdr = QVBoxLayout()
        t = QLabel("Warehouse Audit Log (Admin)")
        t.setObjectName("whTitle")
        s = QLabel("Complete accountability trail of every Warehouse action by Cashiers, Warehouse Staff, and Admins.")
        s.setObjectName("whSub")
        hdr.addWidget(t)
        hdr.addWidget(s)
        top.addLayout(hdr, 1)

        if not _is_admin():
            root.addLayout(top)
            msg = QLabel("Administrator access is required to view the Warehouse Audit Log.")
            msg.setObjectName("whSub")
            msg.setStyleSheet("padding: 24px; font-size: 14px; font-weight: 700; color: #991b1b;")
            root.addWidget(msg)
            root.addStretch(1)
            return

        b_csv = QPushButton("Export CSV")
        b_csv.setObjectName("whGhost")
        b_csv.clicked.connect(self._export_csv)
        b_ref = QPushButton("Refresh")
        b_ref.setObjectName("whGhost")
        b_ref.clicked.connect(self.refresh)
        top.addWidget(b_csv)
        top.addWidget(b_ref)
        root.addLayout(top)

        flt = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Search by staff username, role, action, or summary...")
        self.ed_search.textChanged.connect(self.refresh)

        self.cb_action = QComboBox()
        self.cb_action.addItem("All Actions", "all")
        for act_key, act_lbl in [
            ("warehouse.receive", "Receive Stock"),
            ("warehouse.release", "Release Stock"),
            ("warehouse.borrow", "Company Borrow"),
            ("warehouse.return_borrow", "Return Borrow"),
            ("warehouse.transfer", "Transfer Stock"),
            ("warehouse.void", "Admin Void / Reversal"),
            ("warehouse.owner_create", "Add Owner"),
            ("warehouse.owner_update", "Edit Owner"),
            ("warehouse.owner_delete", "Delete Owner"),
            ("warehouse.item_create", "Add Product"),
            ("warehouse.item_update", "Edit Product"),
        ]:
            self.cb_action.addItem(act_lbl, act_key)
        self.cb_action.currentIndexChanged.connect(self.refresh)

        flt.addWidget(self.ed_search, 2)
        flt.addWidget(self.cb_action)
        root.addLayout(flt)

        self.tbl = QTableWidget()
        _setup_table(
            self.tbl,
            ["Date & Time", "Staff (User)", "Role", "Action", "Summary"],
            stretch_col=4,
        )
        root.addWidget(self.tbl, 1)

        self._rows: List[Dict[str, Any]] = []
        self.refresh()

    def _export_csv(self):
        import csv
        path, _ = QFileDialog.getSaveFileName(self, "Export Warehouse Audit Log CSV", "Warehouse_Audit_Log.csv", "CSV Files (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["Date & Time", "Staff", "Role", "Action", "Summary"])
            for r in self._rows:
                w.writerow([r["when_str"], r["username"], r["role"], r["action_label"], r["summary"]])
        QMessageBox.information(self, "Exported", f"Saved audit log CSV to:\n{path}")

    def refresh(self):
        if not _is_admin():
            return
        self._rows = WarehouseService.list_audit_logs(
            limit=500,
            action=self.cb_action.currentData() or "",
            search=self.ed_search.text(),
        )
        self.tbl.setRowCount(len(self._rows))
        for r, row in enumerate(self._rows):
            vals = [
                row["when_str"],
                row["username"],
                row["role"].title(),
                row["action_label"],
                row["summary"],
            ]
            for c, v in enumerate(vals):
                self.tbl.setItem(r, c, QTableWidgetItem(v))
