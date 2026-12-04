# apps/product_management_app/features/warehouse/dialogs.py
"""All operational dialogs for Warehouse & Custody Management (quantity-only, zero prices)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Dict, List, Optional

from PySide2.QtCore import QDate, Qt
from PySide2.QtGui import QTextDocument
from PySide2.QtPrintSupport import QPrintDialog, QPrinter
from PySide2.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from database.models.warehouse import (
    DEFAULT_CATEGORIES,
    DEFAULT_UNITS,
    OWNER_TYPE_LABELS,
    OWNER_TYPES,
)
from database.services.warehouse_service import WarehouseService, fmt_qty
from apps.product_management_app.features.warehouse.style import (
    AMBER,
    BLUE,
    DARK_GREEN,
    PRIMARY,
    RED,
    WAREHOUSE_STYLE,
    make_kpi_card,
    set_kpi,
)


def _qdate_to_date(qd: QDate) -> date:
    return date(qd.year(), qd.month(), qd.day())


def _date_picker(default: Optional[date] = None) -> QDateEdit:
    d = default or date.today()
    w = QDateEdit()
    w.setCalendarPopup(True)
    w.setDisplayFormat("yyyy-MM-dd")
    w.setDate(QDate(d.year, d.month, d.day))
    return w


def _preview_banner(text: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setStyleSheet(
        "background: #ecfdf5; border: 1px solid #a7f3d0; border-radius: 8px; "
        "padding: 8px 10px; color: #065f46; font-weight: 700; font-size: 12px;"
    )
    return lbl


def _set_banner(lbl: QLabel, text: str, danger: bool = False, warn: bool = False) -> None:
    lbl.setText(text)
    if danger:
        lbl.setStyleSheet(
            "background: #fef2f2; border: 1px solid #fecaca; border-radius: 8px; "
            "padding: 8px 10px; color: #b91c1c; font-weight: 700; font-size: 12px;"
        )
    elif warn:
        lbl.setStyleSheet(
            "background: #fffbeb; border: 1px solid #fde68a; border-radius: 8px; "
            "padding: 8px 10px; color: #92400e; font-weight: 700; font-size: 12px;"
        )
    else:
        lbl.setStyleSheet(
            "background: #ecfdf5; border: 1px solid #a7f3d0; border-radius: 8px; "
            "padding: 8px 10px; color: #065f46; font-weight: 700; font-size: 12px;"
        )


# ------------------------------------------------------------------
# Optional Contact Picker (copies plain name/phone/address only)
# ------------------------------------------------------------------
class ContactImportDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import Name & Phone from Customers / Suppliers")
        self.setModal(True)
        self.setMinimumSize(540, 420)
        self.selected: Optional[Dict[str, str]] = None

        lay = QVBoxLayout(self)
        info = QLabel(
            "Copies only the person's name, phone, and address into Warehouse Owners. "
            "No financial balance or commercial account is linked."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #4b5563; font-size: 11.5px;")
        lay.addWidget(info)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search by name or phone...")
        self.search.textChanged.connect(self._reload)
        lay.addWidget(self.search)

        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["Name", "Phone", "Address"])
        self.tbl.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl.setSelectionMode(QTableWidget.SingleSelection)
        self.tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        self.tbl.cellDoubleClicked.connect(lambda _r, _c: self._pick())
        lay.addWidget(self.tbl, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_ok = QPushButton("Use Selected Contact")
        b_ok.setDefault(True)
        b_cancel.clicked.connect(self.reject)
        b_ok.clicked.connect(self._pick)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        lay.addLayout(btns)

        self._rows: List[Dict[str, str]] = []
        self._reload()

    def _reload(self):
        self._rows = WarehouseService.list_importable_contacts(self.search.text())
        self.tbl.setRowCount(len(self._rows))
        for r, item in enumerate(self._rows):
            self.tbl.setItem(r, 0, QTableWidgetItem(item["name"]))
            self.tbl.setItem(r, 1, QTableWidgetItem(item["phone"]))
            self.tbl.setItem(r, 2, QTableWidgetItem(item["address"]))

    def _pick(self):
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._rows):
            QMessageBox.information(self, "Select Contact", "Please select a contact row first.")
            return
        self.selected = self._rows[row]
        self.accept()


# ------------------------------------------------------------------
# Create / Edit Owner Dialog
# ------------------------------------------------------------------
class OwnerFormDialog(QDialog):
    def __init__(self, parent=None, owner: Optional[Dict[str, Any]] = None):
        super().__init__(parent)
        self.owner = owner
        self.created_owner_id: Optional[int] = None
        self.setWindowTitle("Edit Warehouse Owner" if owner else "Add Warehouse Owner")
        self.setModal(True)
        self.setMinimumWidth(440)

        root = QVBoxLayout(self)
        if not owner:
            imp_row = QHBoxLayout()
            imp_lbl = QLabel("Need to copy a Customer or Supplier's name/phone?")
            imp_lbl.setStyleSheet("color: #4b5563; font-size: 11.5px;")
            b_imp = QPushButton("Import Contact...")
            b_imp.clicked.connect(self._import_contact)
            imp_row.addWidget(imp_lbl, 1)
            imp_row.addWidget(b_imp)
            root.addLayout(imp_row)

        form = QFormLayout()
        self.cb_type = QComboBox()
        for key in OWNER_TYPES:
            self.cb_type.addItem(OWNER_TYPE_LABELS[key], key)

        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("e.g., Malam Musa (Farmer) or Kano Agro Dealers")
        self.ed_phone = QLineEdit()
        self.ed_phone.setPlaceholderText("Optional phone number")
        self.ed_address = QLineEdit()
        self.ed_address.setPlaceholderText("Optional village / market / address")
        self.ed_notes = QTextEdit()
        self.ed_notes.setMaximumHeight(75)

        if owner:
            idx = self.cb_type.findData(owner["owner_type"])
            if idx >= 0:
                self.cb_type.setCurrentIndex(idx)
            self.ed_name.setText(owner.get("name", ""))
            self.ed_phone.setText(owner.get("phone", ""))
            self.ed_address.setText(owner.get("address", ""))
            self.ed_notes.setPlainText(owner.get("notes", ""))
        else:
            self.cb_type.setCurrentIndex(1)  # default to Farmer Stock

        form.addRow("Owner Type *", self.cb_type)
        form.addRow("Owner Name *", self.ed_name)
        form.addRow("Phone", self.ed_phone)
        form.addRow("Address", self.ed_address)
        form.addRow("Notes", self.ed_notes)
        root.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_save = QPushButton("Save Owner")
        b_save.setDefault(True)
        b_cancel.clicked.connect(self.reject)
        b_save.clicked.connect(self._save)
        row.addWidget(b_cancel)
        row.addWidget(b_save)
        root.addLayout(row)

    def _import_contact(self):
        dlg = ContactImportDialog(self)
        if dlg.exec_() == QDialog.Accepted and dlg.selected:
            c = dlg.selected
            self.ed_name.setText(c.get("name", ""))
            self.ed_phone.setText(c.get("phone", ""))
            self.ed_address.setText(c.get("address", ""))
            idx = self.cb_type.findData(c.get("suggested_owner_type", "farmer"))
            if idx >= 0:
                self.cb_type.setCurrentIndex(idx)

    def _save(self):
        try:
            if self.owner:
                WarehouseService.update_owner(
                    int(self.owner["id"]),
                    owner_type=self.cb_type.currentData(),
                    name=self.ed_name.text(),
                    phone=self.ed_phone.text(),
                    address=self.ed_address.text(),
                    notes=self.ed_notes.toPlainText(),
                )
                self.created_owner_id = int(self.owner["id"])
            else:
                self.created_owner_id = WarehouseService.create_owner(
                    owner_type=self.cb_type.currentData(),
                    name=self.ed_name.text(),
                    phone=self.ed_phone.text(),
                    address=self.ed_address.text(),
                    notes=self.ed_notes.toPlainText(),
                )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Save Owner", str(exc))


# ------------------------------------------------------------------
# Create / Edit Product (Quantity-Only Catalog Item)
# ------------------------------------------------------------------
class ItemFormDialog(QDialog):
    def __init__(self, parent=None, item: Optional[Dict[str, Any]] = None):
        super().__init__(parent)
        self.item = item
        self.created_item_id: Optional[int] = None
        self.setWindowTitle("Edit Warehouse Product" if item else "Add Warehouse Product (Quantity-Only)")
        self.setModal(True)
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        note = QLabel("Quantity-only catalog: no prices or monetary values are recorded here.")
        note.setStyleSheet("color: #4b5563; font-size: 11.5px;")
        root.addWidget(note)

        form = QFormLayout()
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("e.g., NPK Fertilizer, Maize, Paddy Rice")
        self.cb_cat = QComboBox()
        self.cb_cat.setEditable(True)
        for cat in WarehouseService.list_categories():
            self.cb_cat.addItem(cat)

        self.cb_unit = QComboBox()
        self.cb_unit.setEditable(True)
        for u in DEFAULT_UNITS:
            self.cb_unit.addItem(u)

        self.ed_notes = QTextEdit()
        self.ed_notes.setMaximumHeight(70)

        if item:
            self.ed_name.setText(item.get("name", ""))
            self.cb_cat.setCurrentText(item.get("category", "General"))
            self.cb_unit.setCurrentText(item.get("default_unit", "Bags"))
            self.ed_notes.setPlainText(item.get("notes", ""))

        form.addRow("Product Name *", self.ed_name)
        form.addRow("Category *", self.cb_cat)
        form.addRow("Default Unit *", self.cb_unit)
        form.addRow("Notes", self.ed_notes)
        root.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_save = QPushButton("Save Product")
        b_save.setDefault(True)
        b_cancel.clicked.connect(self.reject)
        b_save.clicked.connect(self._save)
        row.addWidget(b_cancel)
        row.addWidget(b_save)
        root.addLayout(row)

    def _save(self):
        try:
            if self.item:
                WarehouseService.update_item(
                    int(self.item["id"]),
                    name=self.ed_name.text(),
                    category=self.cb_cat.currentText(),
                    default_unit=self.cb_unit.currentText(),
                    notes=self.ed_notes.toPlainText(),
                )
                self.created_item_id = int(self.item["id"])
            else:
                self.created_item_id = WarehouseService.create_item(
                    name=self.ed_name.text(),
                    category=self.cb_cat.currentText(),
                    default_unit=self.cb_unit.currentText(),
                    notes=self.ed_notes.toPlainText(),
                )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Save Product", str(exc))


# ------------------------------------------------------------------
# 1. RECEIVE PRODUCT (SHIGOWAR KAYA)
# ------------------------------------------------------------------
class ReceiveProductDialog(QDialog):
    def __init__(self, parent=None, preset_owner_id: Optional[int] = None, preset_item_id: Optional[int] = None):
        super().__init__(parent)
        self.setWindowTitle("Receive Product into Warehouse (Shigowar Kaya)")
        self.setModal(True)
        self.setMinimumWidth(480)

        root = QVBoxLayout(self)
        form = QFormLayout()

        owner_row = QHBoxLayout()
        self.cb_owner = QComboBox()
        b_new_owner = QPushButton("+ New")
        b_new_owner.setFixedWidth(68)
        b_new_owner.clicked.connect(self._add_owner)
        owner_row.addWidget(self.cb_owner, 1)
        owner_row.addWidget(b_new_owner)

        item_row = QHBoxLayout()
        self.cb_item = QComboBox()
        self.cb_item.currentIndexChanged.connect(self._on_item_changed)
        b_new_item = QPushButton("+ New")
        b_new_item.setFixedWidth(68)
        b_new_item.clicked.connect(self._add_item)
        item_row.addWidget(self.cb_item, 1)
        item_row.addWidget(b_new_item)

        self.ed_qty = QLineEdit()
        self.ed_qty.setPlaceholderText("e.g., 100")

        self.cb_unit = QComboBox()
        self.cb_unit.setEditable(True)
        for u in DEFAULT_UNITS:
            self.cb_unit.addItem(u)

        self.dt_date = _date_picker()
        self.ed_person = QLineEdit()
        self.ed_person.setPlaceholderText("Delivered by / Received from (name)")
        self.ed_bay = QLineEdit()
        self.ed_bay.setPlaceholderText("Optional Bay / Section (e.g., Store A / Row 2)")
        self.ed_notes = QTextEdit()
        self.ed_notes.setMaximumHeight(68)

        form.addRow("Product Owner *", owner_row)
        form.addRow("Product Name *", item_row)
        form.addRow("Quantity *", self.ed_qty)
        form.addRow("Unit *", self.cb_unit)
        form.addRow("Date Received *", self.dt_date)
        form.addRow("Delivered By", self.ed_person)
        form.addRow("Bay / Location", self.ed_bay)
        form.addRow("Notes", self.ed_notes)
        root.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_ok = QPushButton("Confirm Receive")
        b_ok.setDefault(True)
        b_cancel.clicked.connect(self.reject)
        b_ok.clicked.connect(self._submit)
        row.addWidget(b_cancel)
        row.addWidget(b_ok)
        root.addLayout(row)

        self._load_combos(preset_owner_id, preset_item_id)

    def _load_combos(self, owner_id=None, item_id=None):
        self.cb_owner.clear()
        for o in WarehouseService.list_owners():
            self.cb_owner.addItem(f"{o['name']} ({o['owner_type_label']})", o["id"])
        if owner_id:
            idx = self.cb_owner.findData(owner_id)
            if idx >= 0:
                self.cb_owner.setCurrentIndex(idx)

        self._items_by_id: Dict[int, Dict[str, Any]] = {}
        self.cb_item.blockSignals(True)
        self.cb_item.clear()
        for it in WarehouseService.list_items():
            self._items_by_id[it["id"]] = it
            self.cb_item.addItem(f"{it['name']} [{it['category']}]", it["id"])
        self.cb_item.blockSignals(False)
        if item_id:
            idx = self.cb_item.findData(item_id)
            if idx >= 0:
                self.cb_item.setCurrentIndex(idx)
        self._on_item_changed()

    def _on_item_changed(self):
        iid = self.cb_item.currentData()
        it = self._items_by_id.get(iid) if iid else None
        if it and it.get("default_unit"):
            self.cb_unit.setCurrentText(it["default_unit"])

    def _add_owner(self):
        dlg = OwnerFormDialog(self)
        if dlg.exec_() == QDialog.Accepted and dlg.created_owner_id:
            self._load_combos(dlg.created_owner_id, self.cb_item.currentData())

    def _add_item(self):
        dlg = ItemFormDialog(self)
        if dlg.exec_() == QDialog.Accepted and dlg.created_item_id:
            self._load_combos(self.cb_owner.currentData(), dlg.created_item_id)

    def _submit(self):
        oid = self.cb_owner.currentData()
        iid = self.cb_item.currentData()
        if not oid:
            QMessageBox.warning(self, "Missing Owner", "Please select or add a Product Owner.")
            return
        if not iid:
            QMessageBox.warning(self, "Missing Product", "Please select or add a Product.")
            return
        try:
            res = WarehouseService.receive_product(
                owner_id=int(oid),
                item_id=int(iid),
                quantity=self.ed_qty.text(),
                unit=self.cb_unit.currentText(),
                txn_date=_qdate_to_date(self.dt_date.date()),
                person_name=self.ed_person.text(),
                bay_location=self.ed_bay.text(),
                notes=self.ed_notes.toPlainText(),
            )
            QMessageBox.information(
                self,
                "Stock Received",
                f"Recorded {res['txn_code']}.\nOwner's new available balance: {fmt_qty(res['balance_after'])} {self.cb_unit.currentText().strip()}.",
            )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Receive Stock", str(exc))


# ------------------------------------------------------------------
# 2. RELEASE PRODUCT (FITAR DA KAYAN MAI SU)
# ------------------------------------------------------------------
class ReleaseProductDialog(QDialog):
    def __init__(self, parent=None, preset_owner_id: Optional[int] = None, preset_item_id: Optional[int] = None):
        super().__init__(parent)
        self.setWindowTitle("Release Product to Owner (Fitar da Kayan Mai Su)")
        self.setModal(True)
        self.setMinimumWidth(480)
        self._preset_item_id = preset_item_id

        root = QVBoxLayout(self)
        self.banner = _preview_banner("Select an owner and product to view live available quantity.")
        root.addWidget(self.banner)

        form = QFormLayout()
        self.cb_owner = QComboBox()
        for o in WarehouseService.list_owners():
            self.cb_owner.addItem(f"{o['name']} ({o['owner_type_label']})", o["id"])
        self.cb_owner.currentIndexChanged.connect(self._reload_stock_lines)

        self.cb_stock = QComboBox()
        self.cb_stock.currentIndexChanged.connect(self._update_preview)

        self.ed_qty = QLineEdit()
        self.ed_qty.setPlaceholderText("Quantity to release (e.g., 20)")
        self.ed_qty.textChanged.connect(self._update_preview)

        self.ed_purpose = QLineEdit("Owner Collection")
        self.ed_person = QLineEdit()
        self.ed_person.setPlaceholderText("Name of person collecting the goods")
        self.dt_date = _date_picker()
        self.ed_notes = QTextEdit()
        self.ed_notes.setMaximumHeight(65)

        form.addRow("Product Owner *", self.cb_owner)
        form.addRow("Available Stock *", self.cb_stock)
        form.addRow("Quantity Released *", self.ed_qty)
        form.addRow("Purpose", self.ed_purpose)
        form.addRow("Collected By", self.ed_person)
        form.addRow("Date *", self.dt_date)
        form.addRow("Notes", self.ed_notes)
        root.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = QPushButton("Cancel")
        self.b_ok = QPushButton("Confirm Release")
        self.b_ok.setDefault(True)
        b_cancel.clicked.connect(self.reject)
        self.b_ok.clicked.connect(self._submit)
        row.addWidget(b_cancel)
        row.addWidget(self.b_ok)
        root.addLayout(row)

        if preset_owner_id:
            idx = self.cb_owner.findData(preset_owner_id)
            if idx >= 0:
                self.cb_owner.setCurrentIndex(idx)
        self._reload_stock_lines()

    def _reload_stock_lines(self):
        self.cb_stock.clear()
        oid = self.cb_owner.currentData()
        lines = WarehouseService.get_owner_available(int(oid)) if oid else []
        for ln in lines:
            self.cb_stock.addItem(f"{ln['item_name']} — {ln['available_fmt']} {ln['unit']} available", ln)
        if self._preset_item_id:
            for i in range(self.cb_stock.count()):
                d = self.cb_stock.itemData(i)
                if d and d["item_id"] == self._preset_item_id:
                    self.cb_stock.setCurrentIndex(i)
                    break
            self._preset_item_id = None
        self._update_preview()

    def _update_preview(self):
        ln = self.cb_stock.currentData()
        if not ln:
            _set_banner(self.banner, "This owner has no available stock in the warehouse.", warn=True)
            self.b_ok.setEnabled(False)
            return
        avail = Decimal(str(ln["available_qty"]))
        unit = ln["unit"]
        raw = self.ed_qty.text().strip()
        if not raw:
            _set_banner(self.banner, f"Available Quantity: {fmt_qty(avail)} {unit}")
            self.b_ok.setEnabled(True)
            return
        try:
            q = Decimal(raw)
        except Exception:
            _set_banner(self.banner, "Enter a valid number for quantity.", danger=True)
            self.b_ok.setEnabled(False)
            return
        if q <= 0:
            _set_banner(self.banner, "Quantity must be greater than zero.", danger=True)
            self.b_ok.setEnabled(False)
        elif q > avail:
            _set_banner(
                self.banner,
                f"Blocked: Requested {fmt_qty(q)} {unit} exceeds Available ({fmt_qty(avail)} {unit}).",
                danger=True,
            )
            self.b_ok.setEnabled(False)
        else:
            rem = avail - q
            _set_banner(
                self.banner,
                f"Available: {fmt_qty(avail)} {unit}  |  Releasing: {fmt_qty(q)} {unit}  |  Remaining: {fmt_qty(rem)} {unit}",
            )
            self.b_ok.setEnabled(True)

    def _submit(self):
        ln = self.cb_stock.currentData()
        if not ln:
            return
        try:
            res = WarehouseService.release_product(
                owner_id=int(self.cb_owner.currentData()),
                item_id=int(ln["item_id"]),
                quantity=self.ed_qty.text(),
                unit=ln["unit"],
                txn_date=_qdate_to_date(self.dt_date.date()),
                person_name=self.ed_person.text(),
                purpose=self.ed_purpose.text(),
                notes=self.ed_notes.toPlainText(),
            )
            QMessageBox.information(
                self,
                "Stock Released",
                f"Recorded {res['txn_code']}.\nRemaining available stock: {fmt_qty(res['balance_after'])} {ln['unit']}.",
            )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Release Stock", str(exc))


# ------------------------------------------------------------------
# 3. BORROW PRODUCT (ARON KAYA — Company borrows from Owner)
# ------------------------------------------------------------------
class BorrowProductDialog(QDialog):
    def __init__(self, parent=None, preset_owner_id: Optional[int] = None, preset_item_id: Optional[int] = None):
        super().__init__(parent)
        self.setWindowTitle("Borrow Product from Owner (Aron Kaya)")
        self.setModal(True)
        self.setMinimumWidth(500)
        self._preset_item_id = preset_item_id

        root = QVBoxLayout(self)
        info = QLabel(
            "Company borrows quantity directly from an owner's stock. "
            "Creates an open Borrowing Obligation (never a Purchase or Payment, and does not alter Company Stock)."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #4b5563; font-size: 11.5px;")
        root.addWidget(info)

        self.banner = _preview_banner("Select an owner and product.")
        root.addWidget(self.banner)

        form = QFormLayout()
        self.cb_owner = QComboBox()
        for o in WarehouseService.list_owners():
            if o["owner_type"] == "company":
                continue
            self.cb_owner.addItem(f"{o['name']} ({o['owner_type_label']})", o["id"])
        self.cb_owner.currentIndexChanged.connect(self._reload_stock_lines)

        self.cb_stock = QComboBox()
        self.cb_stock.currentIndexChanged.connect(self._update_preview)

        self.ed_qty = QLineEdit()
        self.ed_qty.setPlaceholderText("Quantity company is borrowing (e.g., 20)")
        self.ed_qty.textChanged.connect(self._update_preview)

        self.dt_date = _date_picker()
        self.ed_taken_by = QLineEdit()
        self.ed_taken_by.setPlaceholderText("Staff / Officer taking the borrowed stock")
        self.ed_reason = QLineEdit()
        self.ed_reason.setPlaceholderText("Reason for borrowing (optional)")
        self.ed_notes = QTextEdit()
        self.ed_notes.setMaximumHeight(65)

        form.addRow("Lending Owner *", self.cb_owner)
        form.addRow("Owner's Stock *", self.cb_stock)
        form.addRow("Borrow Quantity *", self.ed_qty)
        form.addRow("Borrow Date *", self.dt_date)
        form.addRow("Taken By", self.ed_taken_by)
        form.addRow("Reason", self.ed_reason)
        form.addRow("Notes", self.ed_notes)
        root.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = QPushButton("Cancel")
        self.b_ok = QPushButton("Confirm Borrow")
        self.b_ok.setDefault(True)
        b_cancel.clicked.connect(self.reject)
        self.b_ok.clicked.connect(self._submit)
        row.addWidget(b_cancel)
        row.addWidget(self.b_ok)
        root.addLayout(row)

        if preset_owner_id:
            idx = self.cb_owner.findData(preset_owner_id)
            if idx >= 0:
                self.cb_owner.setCurrentIndex(idx)
        self._reload_stock_lines()

    def _reload_stock_lines(self):
        self.cb_stock.clear()
        oid = self.cb_owner.currentData()
        lines = WarehouseService.get_owner_available(int(oid)) if oid else []
        for ln in lines:
            self.cb_stock.addItem(f"{ln['item_name']} — {ln['available_fmt']} {ln['unit']} available", ln)
        if self._preset_item_id:
            for i in range(self.cb_stock.count()):
                d = self.cb_stock.itemData(i)
                if d and d["item_id"] == self._preset_item_id:
                    self.cb_stock.setCurrentIndex(i)
                    break
            self._preset_item_id = None
        self._update_preview()

    def _update_preview(self):
        ln = self.cb_stock.currentData()
        if not ln:
            _set_banner(self.banner, "No available stock for this owner to borrow.", warn=True)
            self.b_ok.setEnabled(False)
            return
        avail = Decimal(str(ln["available_qty"]))
        unit = ln["unit"]
        raw = self.ed_qty.text().strip()
        if not raw:
            _set_banner(self.banner, f"Owner Available: {fmt_qty(avail)} {unit}", warn=True)
            self.b_ok.setEnabled(True)
            return
        try:
            q = Decimal(raw)
        except Exception:
            _set_banner(self.banner, "Enter a valid number for borrow quantity.", danger=True)
            self.b_ok.setEnabled(False)
            return
        if q <= 0 or q > avail:
            _set_banner(
                self.banner,
                f"Blocked: Borrow quantity must be between 0 and {fmt_qty(avail)} {unit}.",
                danger=True,
            )
            self.b_ok.setEnabled(False)
        else:
            rem = avail - q
            _set_banner(
                self.banner,
                f"Owner Available: {fmt_qty(avail)} → {fmt_qty(rem)} {unit}  |  Company Will Owe Owner: {fmt_qty(q)} {unit}",
                warn=True,
            )
            self.b_ok.setEnabled(True)

    def _submit(self):
        ln = self.cb_stock.currentData()
        if not ln:
            return
        try:
            res = WarehouseService.borrow_product(
                owner_id=int(self.cb_owner.currentData()),
                item_id=int(ln["item_id"]),
                quantity=self.ed_qty.text(),
                unit=ln["unit"],
                borrow_date=_qdate_to_date(self.dt_date.date()),
                taken_by=self.ed_taken_by.text(),
                reason=self.ed_reason.text(),
                notes=self.ed_notes.toPlainText(),
            )
            QMessageBox.information(
                self,
                "Borrow Recorded",
                f"Created {res['borrow_no']} ({res['txn_code']}).\n"
                f"Owner's remaining available stock: {fmt_qty(res['balance_after'])} {ln['unit']}\n"
                f"Company owes owner: {fmt_qty(res['outstanding_qty'])} {ln['unit']}",
            )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Record Borrow", str(exc))


# ------------------------------------------------------------------
# 4. RETURN BORROWED PRODUCT (MAYAR DA KAYAN ARO — Full or Partial)
# ------------------------------------------------------------------
class ReturnBorrowedDialog(QDialog):
    def __init__(self, parent=None, preset_borrow_id: Optional[int] = None):
        super().__init__(parent)
        self.setWindowTitle("Return Borrowed Product (Mayar da Kayan da Aka Ari)")
        self.setModal(True)
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)
        self.banner = _preview_banner("Select an open borrowing record.")
        root.addWidget(self.banner)

        form = QFormLayout()
        self.cb_borrow = QComboBox()
        active = WarehouseService.list_borrows(status="active")
        for br in active:
            self.cb_borrow.addItem(
                f"{br['borrow_no']} | {br['owner_name']} | {br['item_name']} — "
                f"Owed: {br['outstanding_fmt']} / {br['original_fmt']} {br['unit']}",
                br,
            )
        self.cb_borrow.currentIndexChanged.connect(self._update_preview)

        qty_row = QHBoxLayout()
        self.ed_qty = QLineEdit()
        self.ed_qty.setPlaceholderText("Partial or full quantity returning now")
        self.ed_qty.textChanged.connect(self._update_preview)
        b_full = QPushButton("Full Remaining")
        b_full.clicked.connect(self._fill_full)
        qty_row.addWidget(self.ed_qty, 1)
        qty_row.addWidget(b_full)

        self.dt_date = _date_picker()
        self.ed_person = QLineEdit()
        self.ed_person.setPlaceholderText("Person returning the stock")
        self.ed_bay = QLineEdit()
        self.ed_bay.setPlaceholderText("Optional Bay / Location")
        self.ed_notes = QTextEdit()
        self.ed_notes.setMaximumHeight(65)

        form.addRow("Borrow Record *", self.cb_borrow)
        form.addRow("Quantity Returned *", qty_row)
        form.addRow("Return Date *", self.dt_date)
        form.addRow("Returned By", self.ed_person)
        form.addRow("Bay / Location", self.ed_bay)
        form.addRow("Notes", self.ed_notes)
        root.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = QPushButton("Cancel")
        self.b_ok = QPushButton("Confirm Return")
        self.b_ok.setDefault(True)
        b_cancel.clicked.connect(self.reject)
        self.b_ok.clicked.connect(self._submit)
        row.addWidget(b_cancel)
        row.addWidget(self.b_ok)
        root.addLayout(row)

        if preset_borrow_id:
            for i in range(self.cb_borrow.count()):
                d = self.cb_borrow.itemData(i)
                if d and d["id"] == preset_borrow_id:
                    self.cb_borrow.setCurrentIndex(i)
                    break
        self._update_preview()

    def _fill_full(self):
        br = self.cb_borrow.currentData()
        if br:
            self.ed_qty.setText(br["outstanding_fmt"])

    def _update_preview(self):
        br = self.cb_borrow.currentData()
        if not br:
            _set_banner(self.banner, "There are no open company borrow obligations to return.", warn=True)
            self.b_ok.setEnabled(False)
            return
        orig = Decimal(str(br["original_qty"]))
        ret = Decimal(str(br["returned_qty"]))
        out = orig - ret
        unit = br["unit"]
        raw = self.ed_qty.text().strip()
        if not raw:
            _set_banner(
                self.banner,
                f"Borrowed: {fmt_qty(orig)} {unit}  |  Returned So Far: {fmt_qty(ret)} {unit}  |  Outstanding: {fmt_qty(out)} {unit}",
                warn=True,
            )
            self.b_ok.setEnabled(True)
            return
        try:
            q = Decimal(raw)
        except Exception:
            _set_banner(self.banner, "Enter a valid number.", danger=True)
            self.b_ok.setEnabled(False)
            return
        if q <= 0 or q > out:
            _set_banner(
                self.banner,
                f"Blocked: Return quantity must be between 0 and outstanding ({fmt_qty(out)} {unit}).",
                danger=True,
            )
            self.b_ok.setEnabled(False)
        else:
            rem = out - q
            st = "CLOSED (Fully Returned)" if rem == 0 else f"PARTIAL ({fmt_qty(rem)} {unit} still owed)"
            _set_banner(
                self.banner,
                f"Returning: {fmt_qty(q)} {unit}  |  New Total Returned: {fmt_qty(ret + q)}/{fmt_qty(orig)} {unit}  |  {st}",
            )
            self.b_ok.setEnabled(True)

    def _submit(self):
        br = self.cb_borrow.currentData()
        if not br:
            return
        try:
            res = WarehouseService.return_borrowed_product(
                borrow_id=int(br["id"]),
                quantity=self.ed_qty.text(),
                return_date=_qdate_to_date(self.dt_date.date()),
                person_name=self.ed_person.text(),
                bay_location=self.ed_bay.text(),
                notes=self.ed_notes.toPlainText(),
            )
            QMessageBox.information(
                self,
                "Return Recorded",
                f"Recorded {res['txn_code']} against {res['borrow_no']}.\n"
                f"Status: {res['status'].upper()}  |  Remaining owed: {fmt_qty(res['outstanding_qty'])} {br['unit']}\n"
                f"{br['owner_name']}'s Available Stock: {fmt_qty(res['balance_after'])} {br['unit']}",
            )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Record Return", str(exc))


# ------------------------------------------------------------------
# 5. STOCK TRANSFER (Owner From -> Owner To)
# ------------------------------------------------------------------
class TransferStockDialog(QDialog):
    def __init__(self, parent=None, preset_from_owner_id: Optional[int] = None, preset_item_id: Optional[int] = None):
        super().__init__(parent)
        self.setWindowTitle("Stock Transfer Between Owners (Canja Mallakar Kaya)")
        self.setModal(True)
        self.setMinimumWidth(500)
        self._preset_item_id = preset_item_id

        root = QVBoxLayout(self)
        self.banner = _preview_banner("Select Owner From, Product, and Owner To.")
        root.addWidget(self.banner)

        form = QFormLayout()
        self._owners = WarehouseService.list_owners()
        self.cb_from = QComboBox()
        self.cb_to = QComboBox()
        for o in self._owners:
            lbl = f"{o['name']} ({o['owner_type_label']})"
            self.cb_from.addItem(lbl, o["id"])
            self.cb_to.addItem(lbl, o["id"])
        self.cb_from.currentIndexChanged.connect(self._reload_from_stock)
        self.cb_to.currentIndexChanged.connect(self._update_preview)

        self.cb_stock = QComboBox()
        self.cb_stock.currentIndexChanged.connect(self._update_preview)

        self.ed_qty = QLineEdit()
        self.ed_qty.setPlaceholderText("Quantity to transfer")
        self.ed_qty.textChanged.connect(self._update_preview)

        self.dt_date = _date_picker()
        self.ed_reason = QLineEdit()
        self.ed_reason.setPlaceholderText("Reason for transfer (required)")
        self.ed_person = QLineEdit()
        self.ed_person.setPlaceholderText("Authorized / witness person (optional)")
        self.ed_notes = QTextEdit()
        self.ed_notes.setMaximumHeight(65)

        form.addRow("Owner From *", self.cb_from)
        form.addRow("Available Stock *", self.cb_stock)
        form.addRow("Owner To *", self.cb_to)
        form.addRow("Quantity *", self.ed_qty)
        form.addRow("Date *", self.dt_date)
        form.addRow("Reason *", self.ed_reason)
        form.addRow("Authorized By", self.ed_person)
        form.addRow("Notes", self.ed_notes)
        root.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = QPushButton("Cancel")
        self.b_ok = QPushButton("Confirm Transfer")
        self.b_ok.setDefault(True)
        b_cancel.clicked.connect(self.reject)
        self.b_ok.clicked.connect(self._submit)
        row.addWidget(b_cancel)
        row.addWidget(self.b_ok)
        root.addLayout(row)

        if preset_from_owner_id:
            idx = self.cb_from.findData(preset_from_owner_id)
            if idx >= 0:
                self.cb_from.setCurrentIndex(idx)
        if self.cb_to.count() > 1 and self.cb_to.currentData() == self.cb_from.currentData():
            self.cb_to.setCurrentIndex(1)
        self._reload_from_stock()

    def _reload_from_stock(self):
        self.cb_stock.clear()
        oid = self.cb_from.currentData()
        lines = WarehouseService.get_owner_available(int(oid)) if oid else []
        for ln in lines:
            self.cb_stock.addItem(f"{ln['item_name']} — {ln['available_fmt']} {ln['unit']} available", ln)
        if self._preset_item_id:
            for i in range(self.cb_stock.count()):
                d = self.cb_stock.itemData(i)
                if d and d["item_id"] == self._preset_item_id:
                    self.cb_stock.setCurrentIndex(i)
                    break
            self._preset_item_id = None
        self._update_preview()

    def _update_preview(self):
        ln = self.cb_stock.currentData()
        if not ln:
            _set_banner(self.banner, "Selected Owner From has no available stock to transfer.", warn=True)
            self.b_ok.setEnabled(False)
            return
        if self.cb_from.currentData() == self.cb_to.currentData():
            _set_banner(self.banner, "Owner From and Owner To must be different.", danger=True)
            self.b_ok.setEnabled(False)
            return
        avail = Decimal(str(ln["available_qty"]))
        unit = ln["unit"]
        raw = self.ed_qty.text().strip()
        if not raw:
            _set_banner(self.banner, f"Available on Owner From: {fmt_qty(avail)} {unit}")
            self.b_ok.setEnabled(True)
            return
        try:
            q = Decimal(raw)
        except Exception:
            _set_banner(self.banner, "Enter a valid number.", danger=True)
            self.b_ok.setEnabled(False)
            return
        if q <= 0 or q > avail:
            _set_banner(
                self.banner,
                f"Blocked: Transfer quantity cannot exceed available ({fmt_qty(avail)} {unit}).",
                danger=True,
            )
            self.b_ok.setEnabled(False)
        else:
            _set_banner(
                self.banner,
                f"Transferring {fmt_qty(q)} {unit}  |  Source Remaining: {fmt_qty(avail - q)} {unit}",
            )
            self.b_ok.setEnabled(True)

    def _submit(self):
        ln = self.cb_stock.currentData()
        if not ln:
            return
        try:
            res = WarehouseService.transfer_stock(
                from_owner_id=int(self.cb_from.currentData()),
                to_owner_id=int(self.cb_to.currentData()),
                item_id=int(ln["item_id"]),
                quantity=self.ed_qty.text(),
                unit=ln["unit"],
                txn_date=_qdate_to_date(self.dt_date.date()),
                reason=self.ed_reason.text(),
                person_name=self.ed_person.text(),
                notes=self.ed_notes.toPlainText(),
            )
            QMessageBox.information(
                self,
                "Stock Transferred",
                f"Recorded {res['out_code']} → {res['in_code']}.\n"
                f"Source Remaining: {fmt_qty(res['from_balance_after'])} {ln['unit']}\n"
                f"Destination Available: {fmt_qty(res['to_balance_after'])} {ln['unit']}",
            )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Transfer Stock", str(exc))


# ------------------------------------------------------------------
# 6. OWNER STATEMENT DIALOG (Bayani + Print + Export PDF + Export CSV)
# ------------------------------------------------------------------
class OwnerStatementDialog(QDialog):
    def __init__(self, owner_id: int, parent=None):
        super().__init__(parent)
        self.owner_id = int(owner_id)
        self.setWindowTitle("Owner Custody Statement (Bayanin Asusun Mai Kaya)")
        self.setModal(True)
        self.resize(1020, 700)
        self.setStyleSheet(WAREHOUSE_STYLE)
        self._stmt: Dict[str, Any] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header & Export Buttons
        top = QHBoxLayout()
        hdr_col = QVBoxLayout()
        self.lbl_title = QLabel("Owner Statement")
        self.lbl_title.setObjectName("whTitle")
        self.lbl_sub = QLabel("")
        self.lbl_sub.setObjectName("whSub")
        hdr_col.addWidget(self.lbl_title)
        hdr_col.addWidget(self.lbl_sub)
        top.addLayout(hdr_col, 1)

        b_print = QPushButton("Print Statement")
        b_print.setObjectName("whPrimary")
        b_pdf = QPushButton("Export PDF")
        b_pdf.setObjectName("whBlue")
        b_csv = QPushButton("Export CSV")
        b_csv.setObjectName("whGhost")
        b_close = QPushButton("Close")
        b_close.setObjectName("whGhost")
        b_print.clicked.connect(self._print)
        b_pdf.clicked.connect(self._export_pdf)
        b_csv.clicked.connect(self._export_csv)
        b_close.clicked.connect(self.accept)
        for b in (b_print, b_pdf, b_csv, b_close):
            top.addWidget(b)
        root.addLayout(top)

        # 6 Required KPI Cards
        kpi_row1 = QHBoxLayout()
        self.k_recv = make_kpi_card("1. Total Received", PRIMARY)
        self.k_rel = make_kpi_card("2. Total Released (Collected)", BLUE)
        self.k_avail = make_kpi_card("6. Available in Warehouse Now", PRIMARY, dark=True)
        for c in (self.k_recv, self.k_rel, self.k_avail):
            kpi_row1.addWidget(c, 1)
        root.addLayout(kpi_row1)

        kpi_row2 = QHBoxLayout()
        self.k_brw = make_kpi_card("3. Borrowed by Company", AMBER)
        self.k_ret = make_kpi_card("4. Returned by Company", PRIMARY)
        self.k_owed = make_kpi_card("5. Outstanding Company Owes", RED)
        for c in (self.k_brw, self.k_ret, self.k_owed):
            kpi_row2.addWidget(c, 1)
        root.addLayout(kpi_row2)

        # Tabs: Balance by Product | Borrows | Movement History
        tabs = QTabWidget()

        self.tbl_prod = QTableWidget(0, 9)
        self.tbl_prod.setHorizontalHeaderLabels([
            "Product", "Unit", "Received", "Released", "Borrowed",
            "Returned", "Company Owes", "Transfers (+/-)", "Available Now",
        ])
        self.tbl_prod.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_prod.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        tabs.addTab(self.tbl_prod, "Custody Summary by Product")

        self.tbl_brw = QTableWidget(0, 7)
        self.tbl_brw.setHorizontalHeaderLabels([
            "Borrow #", "Date", "Product", "Borrowed", "Returned", "Outstanding", "Status",
        ])
        self.tbl_brw.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_brw.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        tabs.addTab(self.tbl_brw, "Borrowing & Returns")

        self.tbl_mov = QTableWidget(0, 8)
        self.tbl_mov.setHorizontalHeaderLabels([
            "Txn ID", "Date & Time", "Type", "Product", "Change", "Balance After", "Person", "Staff & Notes",
        ])
        self.tbl_mov.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_mov.horizontalHeader().setSectionResizeMode(7, QHeaderView.Stretch)
        tabs.addTab(self.tbl_mov, "Movement History")

        root.addWidget(tabs, 1)
        self._load()

    def _load(self):
        self._stmt = WarehouseService.owner_statement(self.owner_id)
        o = self._stmt["owner"]
        self.lbl_title.setText(f"{o['name']} — Custody Statement")
        self.lbl_sub.setText(
            f"{o['owner_type_label']}  •  Phone: {o['phone'] or '-'}  •  Quantity-Only Record (No Prices)"
        )

        def _fmt_sum(key: str) -> str:
            parts = [
                f"{fmt_qty(v[key])} {u}"
                for u, v in sorted(self._stmt["totals_by_unit"].items())
                if v[key] != 0
            ]
            return " · ".join(parts) if parts else "0"

        set_kpi(self.k_recv, _fmt_sum("received"))
        set_kpi(self.k_rel, _fmt_sum("released"))
        set_kpi(self.k_avail, _fmt_sum("available"), "Physical stock held for owner")
        set_kpi(self.k_brw, _fmt_sum("borrowed"))
        set_kpi(self.k_ret, _fmt_sum("returned"))
        set_kpi(self.k_owed, _fmt_sum("outstanding"), "Company obligation to return")

        lines = self._stmt["product_lines"]
        self.tbl_prod.setRowCount(len(lines))
        for r, ln in enumerate(lines):
            net_tr = ln["transfer_in"] - ln["transfer_out"]
            tr_txt = f"+{fmt_qty(net_tr)}" if net_tr > 0 else fmt_qty(net_tr)
            vals = [
                f"{ln['item_name']} ({ln['category']})",
                ln["unit"],
                fmt_qty(ln["received"]),
                fmt_qty(ln["released"]),
                fmt_qty(ln["borrowed"]),
                fmt_qty(ln["returned"]),
                fmt_qty(ln["outstanding_borrow"]),
                tr_txt,
                fmt_qty(ln["available_qty"]),
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c >= 2:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.tbl_prod.setItem(r, c, it)

        brws = self._stmt["borrows"]
        self.tbl_brw.setRowCount(len(brws))
        for r, br in enumerate(brws):
            vals = [
                br["borrow_no"], br["borrow_date"], br["item_name"],
                f"{br['original_fmt']} {br['unit']}",
                f"{br['returned_fmt']} {br['unit']}",
                f"{br['outstanding_fmt']} {br['unit']}",
                br["status"].upper(),
            ]
            for c, v in enumerate(vals):
                self.tbl_brw.setItem(r, c, QTableWidgetItem(v))

        movs = self._stmt["movements"]
        self.tbl_mov.setRowCount(len(movs))
        for r, m in enumerate(movs):
            staff_note = f"{m['staff_name']}" + (f" — {m['notes'] or m['purpose']}" if (m["notes"] or m["purpose"]) else "")
            if m["is_voided"]:
                staff_note = f"[VOIDED: {m['void_reason']}] {staff_note}"
            vals = [
                m["txn_code"], m["datetime_str"], m["txn_type_label"], m["item_name"],
                m["delta_fmt"], m["balance_after_fmt"], m["person_name"] or "-", staff_note,
            ]
            for c, v in enumerate(vals):
                self.tbl_mov.setItem(r, c, QTableWidgetItem(v))

    def _print(self):
        printer = QPrinter(QPrinter.HighResolution)
        dlg = QPrintDialog(printer, self)
        if dlg.exec_() == QDialog.Accepted:
            doc = QTextDocument()
            doc.setHtml(WarehouseService.render_owner_statement_html(self._stmt))
            doc.print_(printer)

    def _export_pdf(self):
        safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in self._stmt["owner"]["name"])
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Owner Statement PDF", f"Warehouse_Statement_{safe_name}.pdf", "PDF Files (*.pdf)"
        )
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        printer = QPrinter(QPrinter.HighResolution)
        printer.setOutputFormat(QPrinter.PdfFormat)
        printer.setOutputFileName(path)
        doc = QTextDocument()
        doc.setHtml(WarehouseService.render_owner_statement_html(self._stmt))
        doc.print_(printer)
        QMessageBox.information(self, "PDF Exported", f"Saved Owner Statement PDF to:\n{path}")

    def _export_csv(self):
        safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in self._stmt["owner"]["name"])
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Owner Statement CSV", f"Warehouse_Statement_{safe_name}.csv", "CSV Files (*.csv)"
        )
        if not path:
            return
        WarehouseService.export_owner_statement_csv(self._stmt, path)
        QMessageBox.information(self, "CSV Exported", f"Saved Owner Statement CSV to:\n{path}")
