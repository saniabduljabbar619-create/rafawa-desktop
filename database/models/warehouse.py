# database/models/warehouse.py
"""
Independent Warehouse Inventory & Custody Management models (Tsarin Ajiyar Kayayyaki).

STRICT ISOLATION:
- Completely separate from Purchase, Sales, Payments, Advances, Parties, and Drawer.
- QUANTITY ONLY: zero price, unit_price, cost, total_amount, or currency columns anywhere.
- Every unit of stock belongs to an explicit owner (Company, Farmer, Fertilizer Dealer,
  or Other Customer) and is tracked per (owner_id, item_id, unit) so identical products
  owned by different people never mix.
- Every physical movement writes an immutable row in `warehouse_movements`; corrections
  are Admin-only compensating reversals (`void_reversal`), never hard deletes.
"""
from __future__ import annotations

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import relationship

from database.base import Base

OWNER_TYPES = ("company", "farmer", "fertilizer_dealer", "other_customer")
OWNER_TYPE_LABELS = {
    "company": "Company Stock",
    "farmer": "Farmer Stock",
    "fertilizer_dealer": "Fertilizer Dealer Stock",
    "other_customer": "Other Customers",
}

TXN_TYPES = (
    "receive",
    "release",
    "borrow",
    "return_borrow",
    "transfer_out",
    "transfer_in",
    "void_reversal",
)
TXN_TYPE_LABELS = {
    "receive": "Receive Product",
    "release": "Owner Release",
    "borrow": "Company Borrow",
    "return_borrow": "Borrow Return",
    "transfer_out": "Transfer Out",
    "transfer_in": "Transfer In",
    "void_reversal": "Admin Reversal",
}

BORROW_STATUSES = ("open", "partial", "closed")
DEFAULT_UNITS = ("Bags", "Kg", "Ton", "Cartons", "Litres", "Units")
DEFAULT_CATEGORIES = ("Grains & Crops", "Fertilizer", "Seeds", "Agro-Chemicals", "General")


class WarehouseOwner(Base):
    """A custody account holder (Company, Farmer, Fertilizer Dealer, or Other Customer)."""

    __tablename__ = "warehouse_owners"

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_type = Column(String(30), nullable=False)  # company | farmer | fertilizer_dealer | other_customer
    name = Column(String(160), nullable=False)
    phone = Column(String(40), nullable=True)
    address = Column(String(255), nullable=True)
    notes = Column(Text, nullable=True)
    is_archived = Column(Boolean, nullable=False, default=False, server_default="0")

    created_by_user_id = Column(Integer, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    balances = relationship("WarehouseBalance", back_populates="owner")
    borrows = relationship("WarehouseBorrow", back_populates="owner")

    __table_args__ = (
        Index("idx_wh_owners_type", "owner_type"),
        Index("idx_wh_owners_name", "name"),
    )


class WarehouseItem(Base):
    """A custody product catalog entry (quantity-only; never priced)."""

    __tablename__ = "warehouse_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(160), nullable=False, unique=True)
    category = Column(String(80), nullable=False, default="General", server_default="General")
    default_unit = Column(String(30), nullable=False, default="Bags", server_default="Bags")
    notes = Column(Text, nullable=True)
    is_archived = Column(Boolean, nullable=False, default=False, server_default="0")

    created_by_user_id = Column(Integer, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    balances = relationship("WarehouseBalance", back_populates="item")

    __table_args__ = (
        Index("idx_wh_items_category", "category"),
        Index("idx_wh_items_name", "name"),
    )


class WarehouseBalance(Base):
    """Per-(owner, item, unit) available custody quantity; locked FOR UPDATE on mutations."""

    __tablename__ = "warehouse_balances"

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_id = Column(Integer, ForeignKey("warehouse_owners.id", ondelete="RESTRICT"), nullable=False)
    item_id = Column(Integer, ForeignKey("warehouse_items.id", ondelete="RESTRICT"), nullable=False)
    unit = Column(String(30), nullable=False)
    available_qty = Column(Numeric(14, 3), nullable=False, default=0, server_default="0")
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    owner = relationship("WarehouseOwner", back_populates="balances")
    item = relationship("WarehouseItem", back_populates="balances")

    __table_args__ = (
        UniqueConstraint("owner_id", "item_id", "unit", name="uq_wh_balance_owner_item_unit"),
        CheckConstraint("available_qty >= 0", name="ck_wh_balance_nonneg"),
        Index("idx_wh_bal_owner", "owner_id"),
        Index("idx_wh_bal_item", "item_id"),
    )


class WarehouseBorrow(Base):
    """Company borrowing contract against an owner's warehouse stock; supports partial returns."""

    __tablename__ = "warehouse_borrows"

    id = Column(Integer, primary_key=True, autoincrement=True)
    borrow_no = Column(String(32), nullable=False, unique=True)
    owner_id = Column(Integer, ForeignKey("warehouse_owners.id", ondelete="RESTRICT"), nullable=False)
    item_id = Column(Integer, ForeignKey("warehouse_items.id", ondelete="RESTRICT"), nullable=False)
    unit = Column(String(30), nullable=False)

    original_qty = Column(Numeric(14, 3), nullable=False)
    returned_qty = Column(Numeric(14, 3), nullable=False, default=0, server_default="0")
    status = Column(String(20), nullable=False, default="open", server_default="open")  # open | partial | closed

    borrow_date = Column(Date, nullable=False)
    due_date = Column(Date, nullable=True)
    taken_by = Column(String(120), nullable=True)
    reason = Column(String(255), nullable=True)
    notes = Column(Text, nullable=True)

    recorded_by_user_id = Column(Integer, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    is_voided = Column(Boolean, nullable=False, default=False, server_default="0")
    voided_by_user_id = Column(Integer, nullable=True)
    voided_at = Column(DateTime, nullable=True)
    void_reason = Column(String(255), nullable=True)

    owner = relationship("WarehouseOwner", back_populates="borrows")
    item = relationship("WarehouseItem")

    __table_args__ = (
        CheckConstraint("original_qty > 0", name="ck_wh_borrow_orig_pos"),
        CheckConstraint("returned_qty >= 0", name="ck_wh_borrow_ret_nonneg"),
        Index("idx_wh_borrows_owner", "owner_id"),
        Index("idx_wh_borrows_status", "status"),
        Index("idx_wh_borrows_date", "borrow_date"),
    )


class WarehouseMovement(Base):
    """Immutable append-only ledger of every warehouse stock movement."""

    __tablename__ = "warehouse_movements"

    id = Column(Integer, primary_key=True, autoincrement=True)
    txn_code = Column(String(32), nullable=False, unique=True)
    txn_date = Column(Date, nullable=False)
    txn_type = Column(String(24), nullable=False)

    owner_id = Column(Integer, ForeignKey("warehouse_owners.id", ondelete="RESTRICT"), nullable=False)
    counterparty_owner_id = Column(Integer, ForeignKey("warehouse_owners.id", ondelete="RESTRICT"), nullable=True)
    item_id = Column(Integer, ForeignKey("warehouse_items.id", ondelete="RESTRICT"), nullable=False)
    unit = Column(String(30), nullable=False)

    quantity = Column(Numeric(14, 3), nullable=False)       # positive magnitude
    signed_delta = Column(Numeric(14, 3), nullable=False)   # +qty or -qty on owner's available stock
    balance_after = Column(Numeric(14, 3), nullable=False)  # owner's available_qty right after this movement

    borrow_id = Column(Integer, ForeignKey("warehouse_borrows.id", ondelete="RESTRICT"), nullable=True)
    transfer_group_id = Column(String(36), nullable=True)
    bay_location = Column(String(120), nullable=True)       # optional shelf/bay/section label
    person_name = Column(String(120), nullable=True)        # delivered by / collected by / returned by
    purpose = Column(String(160), nullable=True)
    notes = Column(Text, nullable=True)

    recorded_by_user_id = Column(Integer, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    is_voided = Column(Boolean, nullable=False, default=False, server_default="0")
    voided_by_user_id = Column(Integer, nullable=True)
    voided_at = Column(DateTime, nullable=True)
    void_reason = Column(String(255), nullable=True)
    reverses_movement_id = Column(Integer, nullable=True)

    owner = relationship("WarehouseOwner", foreign_keys=[owner_id])
    counterparty_owner = relationship("WarehouseOwner", foreign_keys=[counterparty_owner_id])
    item = relationship("WarehouseItem")
    borrow = relationship("WarehouseBorrow")

    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_wh_move_qty_pos"),
        Index("idx_wh_moves_owner", "owner_id"),
        Index("idx_wh_moves_item", "item_id"),
        Index("idx_wh_moves_type", "txn_type"),
        Index("idx_wh_moves_date", "txn_date"),
        Index("idx_wh_moves_borrow", "borrow_id"),
        Index("idx_wh_moves_transfer", "transfer_group_id"),
    )
