"""Independent Warehouse Inventory & Custody Management (quantity-only).

Revision ID: 0021
Revises: 0020
"""
from alembic import op
import sqlalchemy as sa

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if "warehouse_owners" not in existing:
        op.create_table(
            "warehouse_owners",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("owner_type", sa.String(30), nullable=False),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column("phone", sa.String(40), nullable=True),
            sa.Column("address", sa.String(255), nullable=True),
            sa.Column("notes", sa.Text, nullable=True),
            sa.Column("is_archived", sa.Boolean, nullable=False, server_default="0"),
            sa.Column("created_by_user_id", sa.Integer, nullable=False),
            sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        )
        op.create_index("idx_wh_owners_type", "warehouse_owners", ["owner_type"])
        op.create_index("idx_wh_owners_name", "warehouse_owners", ["name"])

    if "warehouse_items" not in existing:
        op.create_table(
            "warehouse_items",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("name", sa.String(160), nullable=False, unique=True),
            sa.Column("category", sa.String(80), nullable=False, server_default="General"),
            sa.Column("default_unit", sa.String(30), nullable=False, server_default="Bags"),
            sa.Column("notes", sa.Text, nullable=True),
            sa.Column("is_archived", sa.Boolean, nullable=False, server_default="0"),
            sa.Column("created_by_user_id", sa.Integer, nullable=False),
            sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        )
        op.create_index("idx_wh_items_category", "warehouse_items", ["category"])
        op.create_index("idx_wh_items_name", "warehouse_items", ["name"])

    if "warehouse_balances" not in existing:
        op.create_table(
            "warehouse_balances",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("owner_id", sa.Integer, sa.ForeignKey("warehouse_owners.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("item_id", sa.Integer, sa.ForeignKey("warehouse_items.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("unit", sa.String(30), nullable=False),
            sa.Column("available_qty", sa.Numeric(14, 3), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("owner_id", "item_id", "unit", name="uq_wh_balance_owner_item_unit"),
            sa.CheckConstraint("available_qty >= 0", name="ck_wh_balance_nonneg"),
        )
        op.create_index("idx_wh_bal_owner", "warehouse_balances", ["owner_id"])
        op.create_index("idx_wh_bal_item", "warehouse_balances", ["item_id"])

    if "warehouse_borrows" not in existing:
        op.create_table(
            "warehouse_borrows",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("borrow_no", sa.String(32), nullable=False, unique=True),
            sa.Column("owner_id", sa.Integer, sa.ForeignKey("warehouse_owners.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("item_id", sa.Integer, sa.ForeignKey("warehouse_items.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("unit", sa.String(30), nullable=False),
            sa.Column("original_qty", sa.Numeric(14, 3), nullable=False),
            sa.Column("returned_qty", sa.Numeric(14, 3), nullable=False, server_default="0"),
            sa.Column("status", sa.String(20), nullable=False, server_default="open"),
            sa.Column("borrow_date", sa.Date, nullable=False),
            sa.Column("due_date", sa.Date, nullable=True),
            sa.Column("taken_by", sa.String(120), nullable=True),
            sa.Column("reason", sa.String(255), nullable=True),
            sa.Column("notes", sa.Text, nullable=True),
            sa.Column("recorded_by_user_id", sa.Integer, nullable=False),
            sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column("is_voided", sa.Boolean, nullable=False, server_default="0"),
            sa.Column("voided_by_user_id", sa.Integer, nullable=True),
            sa.Column("voided_at", sa.DateTime, nullable=True),
            sa.Column("void_reason", sa.String(255), nullable=True),
            sa.CheckConstraint("original_qty > 0", name="ck_wh_borrow_orig_pos"),
            sa.CheckConstraint("returned_qty >= 0", name="ck_wh_borrow_ret_nonneg"),
        )
        op.create_index("idx_wh_borrows_owner", "warehouse_borrows", ["owner_id"])
        op.create_index("idx_wh_borrows_status", "warehouse_borrows", ["status"])
        op.create_index("idx_wh_borrows_date", "warehouse_borrows", ["borrow_date"])

    if "warehouse_movements" not in existing:
        op.create_table(
            "warehouse_movements",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("txn_code", sa.String(32), nullable=False, unique=True),
            sa.Column("txn_date", sa.Date, nullable=False),
            sa.Column("txn_type", sa.String(24), nullable=False),
            sa.Column("owner_id", sa.Integer, sa.ForeignKey("warehouse_owners.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("counterparty_owner_id", sa.Integer, sa.ForeignKey("warehouse_owners.id", ondelete="RESTRICT"), nullable=True),
            sa.Column("item_id", sa.Integer, sa.ForeignKey("warehouse_items.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("unit", sa.String(30), nullable=False),
            sa.Column("quantity", sa.Numeric(14, 3), nullable=False),
            sa.Column("signed_delta", sa.Numeric(14, 3), nullable=False),
            sa.Column("balance_after", sa.Numeric(14, 3), nullable=False),
            sa.Column("borrow_id", sa.Integer, sa.ForeignKey("warehouse_borrows.id", ondelete="RESTRICT"), nullable=True),
            sa.Column("transfer_group_id", sa.String(36), nullable=True),
            sa.Column("bay_location", sa.String(120), nullable=True),
            sa.Column("person_name", sa.String(120), nullable=True),
            sa.Column("purpose", sa.String(160), nullable=True),
            sa.Column("notes", sa.Text, nullable=True),
            sa.Column("recorded_by_user_id", sa.Integer, nullable=False),
            sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column("is_voided", sa.Boolean, nullable=False, server_default="0"),
            sa.Column("voided_by_user_id", sa.Integer, nullable=True),
            sa.Column("voided_at", sa.DateTime, nullable=True),
            sa.Column("void_reason", sa.String(255), nullable=True),
            sa.Column("reverses_movement_id", sa.Integer, nullable=True),
            sa.CheckConstraint("quantity > 0", name="ck_wh_move_qty_pos"),
        )
        op.create_index("idx_wh_moves_owner", "warehouse_movements", ["owner_id"])
        op.create_index("idx_wh_moves_item", "warehouse_movements", ["item_id"])
        op.create_index("idx_wh_moves_type", "warehouse_movements", ["txn_type"])
        op.create_index("idx_wh_moves_date", "warehouse_movements", ["txn_date"])
        op.create_index("idx_wh_moves_borrow", "warehouse_movements", ["borrow_id"])
        op.create_index("idx_wh_moves_transfer", "warehouse_movements", ["transfer_group_id"])


def downgrade() -> None:
    for tbl in (
        "warehouse_movements",
        "warehouse_borrows",
        "warehouse_balances",
        "warehouse_items",
        "warehouse_owners",
    ):
        op.drop_table(tbl)
