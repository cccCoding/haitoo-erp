"""Persist matrix order settlements and automatic export coverage."""
from alembic import op
import sqlalchemy as sa

revision = "20261124_85"
down_revision = "20261123_84"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "matrix_settlement_orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("environment_id", sa.Integer(), nullable=False),
        sa.Column("order_number", sa.String(120), nullable=False),
        sa.UniqueConstraint("company_id", "owner_id", "environment_id", "order_number", name="uq_matrix_settlement_order"),
    )
    op.create_index("ix_matrix_settlement_orders_company_id", "matrix_settlement_orders", ["company_id"])
    sku_number = sa.String(120).with_variant(sa.String(120, collation="utf8mb4_bin"), "mysql", "mariadb")
    op.create_table(
        "matrix_settlement_lines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("matrix_settlement_orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("statement_number", sa.String(120), nullable=False),
        sa.Column("sku_number", sku_number, nullable=False),
        sa.Column("settled_on", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("revenue", sa.Numeric(24, 6), nullable=False),
        sa.Column("settlement", sa.Numeric(24, 6), nullable=False),
        sa.Column("source_details", sa.JSON(), nullable=False),
        sa.UniqueConstraint("order_id", "statement_number", "sku_number", name="uq_matrix_settlement_line"),
    )
    op.create_table(
        "matrix_settlement_syncs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("environment_id", sa.Integer(), nullable=False),
        sa.Column("covered_from", sa.Date(), nullable=False),
        sa.Column("covered_through", sa.Date(), nullable=False),
        sa.Column("synced_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("company_id", "owner_id", "environment_id", name="uq_matrix_settlement_sync"),
    )
    op.create_index("ix_matrix_settlement_syncs_company_id", "matrix_settlement_syncs", ["company_id"])


def downgrade():
    op.drop_table("matrix_settlement_syncs")
    op.drop_table("matrix_settlement_lines")
    op.drop_table("matrix_settlement_orders")
