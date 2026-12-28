"""店铺广告概览日数据和财务成本来源。"""
from alembic import op
import sqlalchemy as sa

revision = "20261227_115"
down_revision = "20261223_114"
branch_labels = depends_on = None


def upgrade():
    op.create_table("matrix_ad_daily",
        sa.Column("id", sa.Integer, primary_key=True),
        *(sa.Column(key, sa.Integer, nullable=False) for key in
          ("company_id", "owner_id", "matrix_shop_id", "environment_id", "item_id", "sku_orders")),
        sa.Column("seller_id", sa.String(30), nullable=False),
        sa.Column("stat_date", sa.Date, nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("cost", sa.Numeric(24, 6), nullable=False),
        sa.Column("gross_revenue", sa.Numeric(24, 6), nullable=False),
        sa.Column("cost_per_order", sa.Numeric(24, 6)),
        sa.Column("roi", sa.Numeric(24, 6)),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("company_id", "matrix_shop_id", "owner_id", "stat_date", "currency", name="uq_matrix_ad_day"))
    op.create_index("ix_matrix_ad_daily_company_id", "matrix_ad_daily", ["company_id"])
    op.create_index("ix_matrix_ad_finance", "matrix_ad_daily", ["company_id", "matrix_shop_id", "stat_date"])
    op.add_column("finance_ad_costs", sa.Column("matrix_shop_id", sa.Integer, nullable=True))


def downgrade():
    op.drop_column("finance_ad_costs", "matrix_shop_id")
    op.drop_table("matrix_ad_daily")
