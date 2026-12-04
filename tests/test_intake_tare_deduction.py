"""Regression tests for Empty-Bag Weight (Tare) deduction in Cashier Intake / Purchase."""
from __future__ import annotations

import pytest

from database.models.purchase_item import PurchaseItem
from database.models.stock_movement import StockMovement
from database.services.purchase_service import PurchaseService
from database.session import get_session
from tests.conftest import CASHIER_A, SUPPLIER_ID

try:
    from PySide2.QtWidgets import QMessageBox
    HAS_PYSIDE2 = True
except Exception:
    HAS_PYSIDE2 = False


# ------------------------------------------------------------------
# Service-level tare math & persistence
# ------------------------------------------------------------------
def test_compute_net_weight_presets_and_custom():
    w05 = PurchaseService.compute_net_weight(1000.0, 10, 0.5)
    assert (w05["gross_kg"], w05["tare_total_kg"], w05["net_kg"]) == (1000.0, 5.0, 995.0)

    w15 = PurchaseService.compute_net_weight(1000.0, 10, 1.5)
    assert (w15["gross_kg"], w15["tare_total_kg"], w15["net_kg"]) == (1000.0, 15.0, 985.0)

    w_custom = PurchaseService.compute_net_weight(500.0, 5, 0.75)
    assert (w_custom["gross_kg"], w_custom["tare_total_kg"], w_custom["net_kg"]) == (500.0, 3.75, 496.25)

    with pytest.raises(ValueError):
        PurchaseService.compute_net_weight(10.0, 10, 1.5)  # tare (15) >= gross (10)

    with pytest.raises(ValueError):
        PurchaseService.compute_net_weight(100.0, 2, -0.5)


def test_purchase_record_applies_tare_and_saves_net_kg_and_audit_note():
    res = PurchaseService.record({
        "supplier_party_id": SUPPLIER_ID,
        "created_by_user_id": CASHIER_A,
        "items": [{
            "sku": "CROP-MAIZE",
            "product_name": "Maize",
            "product_type": "crops",
            "qty_bags": 10,
            "total_weight_kg": 1000.0,
            "tare_per_bag_kg": 1.5,
            "unit_cost": 400.0,
        }],
    })
    # Net = 1000 - (10 * 1.5) = 985 kg -> 985 * 400 = 394,000
    assert res["total_amount"] == 394000.0

    with get_session() as s:
        item = s.get(PurchaseItem, res["purchase_item_ids"][0])
        assert float(item.total_weight_kg) == 985.0
        assert float(item.line_total) == 394000.0
        assert "Tare 15.00 kg" in (item.notes or "")
        assert "Net 985.00 kg" in (item.notes or "")

        mv = s.query(StockMovement).filter(
            StockMovement.reference_type == "purchase_item",
            StockMovement.reference_id == item.id,
        ).first()
        assert float(mv.total_weight_kg) == 985.0


# ------------------------------------------------------------------
# Dialog-level tests (require PySide2)
# ------------------------------------------------------------------
@pytest.mark.skipif(not HAS_PYSIDE2, reason="PySide2 not installed in this Python")
def test_delivery_intake_dialog_tare_across_modes(qapp, monkeypatch):
    from apps.product_management_app.app_state import state
    from shared.uix.widgets.dialogs import DeliveryIntakeDialog as D

    monkeypatch.setattr(state, "list_products_db", lambda q="", product_type=None: [
        {"id": 1, "name": "Maize" if product_type != "fertilizer" else "NPK", "sku": "SKU-1"}
    ])

    # 1. Quick (Total KG) with 1.5 kg/bag tare
    d = D()
    d.product_in.setCurrentIndex(1)
    d.bags_in.setValue(10)
    d.totalkg_in.setValue(1000.0)
    d.rate_in.setValue(400.0)
    d.tare_preset_in.setCurrentIndex(3)  # 1.5 kg / bag
    p = d.payload()
    assert p["gross_kg"] == 1000.0
    assert p["tare_per_bag_kg"] == 1.5
    assert p["tare_total_kg"] == 15.0
    assert p["total_kg"] == 985.0
    assert p["total_amount"] == 394000.0
    assert "Tare 15.00 kg" in p["note"]

    # 2. Custom tare (0.75 kg/bag) in Quick (Avg KG per bag)
    d.mode_in.setCurrentText(D.MODE_AVG)
    d.bags_in.setValue(4)
    d.avgkg_in.setValue(100.0)  # gross = 400
    d.tare_preset_in.setCurrentIndex(4)  # Custom...
    assert d.tare_custom_in.isEnabled()
    d.tare_custom_in.setValue(0.75)  # tare = 3.0 -> net = 397
    p2 = d.payload()
    assert (p2["gross_kg"], p2["tare_total_kg"], p2["total_kg"]) == (400.0, 3.0, 397.0)
    assert p2["total_amount"] == 397.0 * 400.0

    # 3. Exact mode (Rounds table) with 0.5 kg/bag tare
    d.mode_in.setCurrentText(D.MODE_EXACT)
    d.tare_preset_in.setCurrentIndex(1)  # 0.5 kg / bag
    for c, v in enumerate(("3", "300", "500")):
        d.weights_tbl.item(0, c).setText(v)
    # 3 bags * 0.5 = 1.5 kg tare -> net = 298.5 kg * 500 = 149,250.00
    assert d.weights_tbl.item(0, 3).text() == "149,250.00"
    p3 = d.payload()
    assert (p3["bags"], p3["gross_kg"], p3["tare_total_kg"], p3["total_kg"]) == (3, 300.0, 1.5, 298.5)
    assert p3["total_amount"] == 149250.0

    # 4. Bulk mode with 1.0 kg/bag tare
    d.mode_in.setCurrentText(D.MODE_BULK)
    d.tare_preset_in.setCurrentIndex(2)  # 1.0 kg / bag
    d.rate_in.setValue(100.0)
    d.bulk_in.setPlainText("10 x 50\n5 x 40")  # 15 bags, gross = 700, tare = 15, net = 685
    p4 = d.payload()
    assert (p4["bags"], p4["gross_kg"], p4["tare_total_kg"], p4["total_kg"]) == (15, 700.0, 15.0, 685.0)
    assert p4["total_amount"] == 68500.0

    # 5. Fertilizer hides tare and forces 0.0
    d.ledger_in.setCurrentText("Fertilizers")
    assert not d.tare_box.isVisible()
    assert d.tare_per_bag() == 0.0
