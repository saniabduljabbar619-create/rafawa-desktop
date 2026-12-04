# apps/product_management_app/features/warehouse/style.py
"""Shared visual palette and KPI helpers for the Warehouse & Custody workspace."""
from __future__ import annotations

from PySide2.QtCore import Qt
from PySide2.QtWidgets import QFrame, QLabel, QVBoxLayout

DARK_GREEN = "#0b2a24"
PRIMARY = "#1f8f6b"
PRIMARY_HOVER = "#177a5b"
AMBER = "#b45309"
BLUE = "#1d4ed8"
RED = "#b91c1c"

WAREHOUSE_STYLE = """
QWidget#whRoot {
    background: #f6f7fb;
}
QLabel#whTitle {
    font-size: 20px;
    font-weight: 800;
    color: #0b2a24;
}
QLabel#whSub {
    font-size: 12px;
    color: #4b5563;
}
QFrame#whCard {
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 12px;
}
QFrame#whKpi {
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 12px;
}
QFrame#whKpiDark {
    background: #0b2a24;
    border: 1px solid #0b2a24;
    border-radius: 12px;
}
QPushButton#whPrimary {
    background: #1f8f6b;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 8px 14px;
    font-weight: 700;
    font-size: 12.5px;
}
QPushButton#whPrimary:hover { background: #177a5b; }
QPushButton#whWarn {
    background: #b45309;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 8px 14px;
    font-weight: 700;
    font-size: 12.5px;
}
QPushButton#whWarn:hover { background: #92400e; }
QPushButton#whBlue {
    background: #1d4ed8;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 8px 14px;
    font-weight: 700;
    font-size: 12.5px;
}
QPushButton#whBlue:hover { background: #1e40af; }
QPushButton#whGhost {
    background: #ffffff;
    color: #111827;
    border: 1px solid #d1d5db;
    border-radius: 8px;
    padding: 7px 12px;
    font-weight: 600;
    font-size: 12px;
}
QPushButton#whGhost:hover { border-color: #1f8f6b; color: #0b2a24; }
QPushButton#whDanger {
    background: #fef2f2;
    color: #b91c1c;
    border: 1px solid #fecaca;
    border-radius: 7px;
    padding: 5px 10px;
    font-weight: 700;
    font-size: 11.5px;
}
QPushButton#whDanger:hover { background: #fee2e2; }
QTableWidget QPushButton#whPrimary,
QTableWidget QPushButton#whBlue,
QTableWidget QPushButton#whWarn,
QTableWidget QPushButton#whGhost,
QTableWidget QPushButton#whDanger {
    min-height: 22px;
    max-height: 28px;
    padding: 3px 10px;
    border-radius: 6px;
    font-size: 11.5px;
}
QTableWidget {
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 10px;
    gridline-color: #f3f4f6;
    font-size: 12.5px;
}
QHeaderView::section {
    background: #0b2a24;
    color: #ffffff;
    font-weight: 700;
    font-size: 11.5px;
    padding: 7px 8px;
    border: none;
}
"""


def make_kpi_card(title: str, accent: str = PRIMARY, dark: bool = False) -> QFrame:
    card = QFrame()
    card.setObjectName("whKpiDark" if dark else "whKpi")
    if not dark:
        card.setStyleSheet(f"QFrame#whKpi {{ border-top: 4px solid {accent}; }}")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(4)

    lbl = QLabel(title.upper())
    lbl.setStyleSheet(
        f"font-size: 10px; font-weight: 800; letter-spacing: 0.5px; "
        f"color: {'#a7f3d0' if dark else '#6b7280'}; background: transparent;"
    )
    val = QLabel("0")
    val.setWordWrap(True)
    val.setStyleSheet(
        f"font-size: 18px; font-weight: 800; "
        f"color: {'#ffffff' if dark else accent}; background: transparent;"
    )
    sub = QLabel("")
    sub.setWordWrap(True)
    sub.setStyleSheet(
        f"font-size: 11px; color: {'#d1fae5' if dark else '#6b7280'}; background: transparent;"
    )
    lay.addWidget(lbl)
    lay.addWidget(val)
    lay.addWidget(sub)
    card.val_label = val  # type: ignore[attr-defined]
    card.sub_label = sub  # type: ignore[attr-defined]
    card.setMinimumHeight(88)
    return card


def set_kpi(card: QFrame, value: str, subtitle: str = "") -> None:
    card.val_label.setText(str(value or "0"))  # type: ignore[attr-defined]
    card.sub_label.setText(str(subtitle or ""))  # type: ignore[attr-defined]
