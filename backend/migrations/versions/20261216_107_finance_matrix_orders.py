"""记录 ERP 归属依据，支持跨环境按订单号查询。"""
from alembic import op
import sqlalchemy as sa

revision = "20261216_107"
down_revision = "20261216_106"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("finance_matches", sa.Column("match_source", sa.String(20)))
    op.add_column("finance_matches", sa.Column("matched_at", sa.DateTime()))
    op.add_column("finance_matches", sa.Column("match_detail", sa.JSON()))
    op.create_index("ix_matrix_company_order", "matrix_settlement_orders", ["company_id", "order_number"])


def downgrade():
    op.drop_index("ix_matrix_company_order", table_name="matrix_settlement_orders")
    for column in ("match_detail", "matched_at", "match_source"):
        op.drop_column("finance_matches", column)
