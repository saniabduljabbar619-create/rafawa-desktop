#apps/product_management_app/features/cashier/dialogs/intake_crops_dialog.py
from __future__ import annotations

from PySide2.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QLineEdit,
    QPushButton, QDoubleSpinBox, QSpinBox, QTextEdit, QMessageBox
)

from apps.product_management_app.app_state import state
from apps.product_management_app.features.cashier.dialogs.product_picker import (
    populate_product_picker, resolve_selected_product,
)


class CropsIntakeDialog(QDialog):
    def __init__(self, parent=None, ctx: dict | None = None):
        super().__init__(parent)
        self.setModal(True)
        self.resize(560, 360)
        self.setWindowTitle("Crops Intake")

        self.ctx = dict(ctx or {})

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        title = QLabel("Crops Intake")
        title.setObjectName("Title")
        root.addWidget(title)

        # Product - read from the real Product table, not a hardcoded list.
        # "+ New Crop..." creates one properly if it genuinely isn't there
        # yet, with a sku generated once and kept forever after.
        r1 = QHBoxLayout()
        root.addLayout(r1)
        r1.addWidget(QLabel("Crop:"))
        self.crop_cb = QComboBox()
        populate_product_picker(self.crop_cb, "crops")
        r1.addWidget(self.crop_cb, 1)

        # Crops are kg-only, always - there used to be a "Unit: kg/bag"
        # selector here that did nothing (submit hardcoded "kg" regardless
        # of what was picked). Removed rather than leave a control that lies.

        # Qty + bags + rate
        r3 = QHBoxLayout()
        root.addLayout(r3)
        r3.addWidget(QLabel("Qty (kg):"))
        self.qty = QDoubleSpinBox()
        self.qty.setDecimals(2)
        self.qty.setMinimum(0.01)
        self.qty.setMaximum(1_000_000_000.0)
        self.qty.setValue(1.0)
        r3.addWidget(self.qty, 1)

        # Crops are dual-tracked everywhere else in this app (SaleItemBag
        # stores a weight per bag; PurchaseItem carries qty_bags alongside
        # total_weight_kg) - this field was simply missing here before.
        r3.addWidget(QLabel("Bags qty:"))
        self.qty_bags = QSpinBox()
        self.qty_bags.setMinimum(1)
        self.qty_bags.setMaximum(1_000_000)
        self.qty_bags.setValue(1)
        r3.addWidget(self.qty_bags, 1)

        r3.addWidget(QLabel("Price Per Kg:"))
        self.rate = QDoubleSpinBox()
        self.rate.setDecimals(2)
        self.rate.setMinimum(0.0)
        self.rate.setMaximum(1_000_000_000.0)
        self.rate.setValue(0.0)
        r3.addWidget(self.rate, 1)

        # Empty-bag weight (tare) deduction per bag (0.5 kg, 1.0 kg, 1.5 kg, or custom)
        rt = QHBoxLayout()
        root.addLayout(rt)
        rt.addWidget(QLabel("Empty-Bag Deduction (Tare):"))
        self.tare_preset = QComboBox()
        self.tare_preset.addItem("None (0 kg/bag)", 0.0)
        self.tare_preset.addItem("0.5 kg / bag", 0.5)
        self.tare_preset.addItem("1.0 kg / bag", 1.0)
        self.tare_preset.addItem("1.5 kg / bag", 1.5)
        self.tare_preset.addItem("Custom...", None)
        rt.addWidget(self.tare_preset)

        self.tare_custom = QDoubleSpinBox()
        self.tare_custom.setDecimals(2)
        self.tare_custom.setMinimum(0.0)
        self.tare_custom.setMaximum(50.0)
        self.tare_custom.setSingleStep(0.5)
        self.tare_custom.setSuffix(" kg/bag")
        self.tare_custom.setValue(0.0)
        self.tare_custom.setEnabled(False)
        rt.addWidget(self.tare_custom)
        rt.addStretch(1)

        self.lbl_summary = QLabel("")
        self.lbl_summary.setStyleSheet("color:#0f766e; font-weight:600;")
        root.addWidget(self.lbl_summary)

        # Selling price removed: it was collected here but never actually
        # used downstream (PurchaseService.record_intake's item payload
        # doesn't carry it) - and pricing for a sale belongs at checkout
        # time, not baked in at intake.

        # Note
        root.addWidget(QLabel("Note (optional):"))
        self.note = QTextEdit()
        self.note.setFixedHeight(90)
        root.addWidget(self.note)

        # Buttons
        btns = QHBoxLayout()
        root.addLayout(btns)
        btns.addStretch(1)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_ok = QPushButton("Record Intake")
        self.btn_ok.setObjectName("PrimaryButton")
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_ok)

        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self._submit)
        self.tare_preset.currentIndexChanged.connect(self._on_tare_preset_changed)
        self.tare_custom.valueChanged.connect(self._update_summary)
        self.qty.valueChanged.connect(self._update_summary)
        self.qty_bags.valueChanged.connect(self._update_summary)
        self.rate.valueChanged.connect(self._update_summary)
        self._update_summary()

    def tare_per_bag(self) -> float:
        val = self.tare_preset.currentData()
        if val is None:
            return round(float(self.tare_custom.value()), 2)
        return round(float(val), 2)

    def _on_tare_preset_changed(self):
        val = self.tare_preset.currentData()
        if val is None:
            self.tare_custom.setEnabled(True)
            self.tare_custom.setFocus()
        else:
            self.tare_custom.blockSignals(True)
            self.tare_custom.setValue(float(val))
            self.tare_custom.blockSignals(False)
            self.tare_custom.setEnabled(False)
        self._update_summary()

    def _update_summary(self):
        gross = round(float(self.qty.value()), 2)
        bags = int(self.qty_bags.value())
        rate = float(self.rate.value())
        tare = self.tare_per_bag()
        tare_tot = round(bags * tare, 2) if tare > 0 else 0.0
        net = round(gross - tare_tot, 2)
        if net <= 0:
            self.lbl_summary.setStyleSheet("color:#b91c1c; font-weight:600;")
            self.lbl_summary.setText(
                f"Invalid weight: Gross {gross:,.2f} kg - Tare {tare_tot:,.2f} kg = {net:,.2f} kg (must be > 0)"
            )
            return
        self.lbl_summary.setStyleSheet("color:#0f766e; font-weight:600;")
        amt = round(net * rate, 2)
        if tare > 0:
            self.lbl_summary.setText(
                f"Gross: {gross:,.2f} kg  -  Tare: {tare_tot:,.2f} kg ({bags} x {tare:g} kg)  =  "
                f"Net: {net:,.2f} kg   |   Total: \u20a6{amt:,.2f}"
            )
        else:
            self.lbl_summary.setText(f"Net Weight: {net:,.2f} kg   |   Total: \u20a6{amt:,.2f}")

    def _submit(self):
        from database.services.purchase_service import PurchaseService

        gross_qty = float(self.qty.value())
        qty_bags = int(self.qty_bags.value())
        rate = float(self.rate.value())
        tare = self.tare_per_bag()

        if gross_qty <= 0:
            QMessageBox.warning(self, "Validation", "Qty must be greater than zero.")
            return
        if qty_bags <= 0:
            QMessageBox.warning(self, "Validation", "Bags qty must be greater than zero.")
            return

        try:
            w = PurchaseService.compute_net_weight(gross_qty, qty_bags, tare)
        except ValueError as e:
            QMessageBox.warning(self, "Validation", str(e))
            return

        net_qty = w["net_kg"]
        tare_note = PurchaseService.format_tare_note(w["gross_kg"], qty_bags, w["tare_per_bag_kg"], net_qty)
        user_note = self.note.toPlainText().strip()
        final_note = (f"{user_note} | {tare_note}" if user_note and tare_note else (tare_note or user_note))

        prod = resolve_selected_product(self.crop_cb, "crops", parent=self)
        if prod is None:
            return  # cancelled the new-product prompt

        # ✅ FIX: Read the verified source_party_id from context
        supplier_party_id = int(self.ctx.get("source_party_id") or 0) or state.get_internal_supplier_party_id()

        try:
            res = state.record_intake_db({
                "intake_type": "crops",
                "product_name": prod["name"],
                "sku": prod["sku"],   # the product's REAL, stable sku - never regenerated
                "unit": "kg",
                "qty": net_qty,
                "qty_bags": qty_bags,
                "total_weight_kg": net_qty,
                "unit_cost": rate,
                "unit_sale_price": None,
                "note": final_note,
                "supplier_party_id": supplier_party_id,
                "created_by_user_id": state.require_user_id(),
            })

            ref = res.get("purchase_id") or res.get("_id") or "recorded"
            QMessageBox.information(self, "Recorded", f"Crops intake recorded. Ref: {ref}")
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to record intake: {str(e)}")
            return