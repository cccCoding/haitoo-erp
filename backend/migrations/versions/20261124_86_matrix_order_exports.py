"""Add order export data to the existing per-shop order identity."""
from alembic import op
import sqlalchemy as sa

revision = "20261124_86"
down_revision = "20261124_85"
branch_labels = None
depends_on = None


def upgrade():
    table = "matrix_settlement_orders"
    op.add_column(table, sa.Column("order_created_at", sa.DateTime(), nullable=True))
    op.add_column(table, sa.Column("order_status", sa.String(120), nullable=True))
    op.add_column(table, sa.Column("order_items", sa.JSON(), nullable=True))
    op.create_index("ix_matrix_order_created", table, ["company_id", "owner_id", "environment_id", "order_created_at", "id"])


def downgrade():
    table = "matrix_settlement_orders"
    op.drop_index("ix_matrix_order_created", table_name=table)
    op.drop_column(table, "order_items")
    op.drop_column(table, "order_status")
    op.drop_column(table, "order_created_at")
