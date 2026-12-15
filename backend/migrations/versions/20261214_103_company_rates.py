"""按公司和币种统一汇率，保留未确认的冲突店铺原值。"""
from alembic import op
import sqlalchemy as sa

revision = "20261214_103"
down_revision = "20261214_102"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "finance_company_rates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("rate", sa.Numeric(18, 8), nullable=False),
        sa.UniqueConstraint("company_id", "currency", name="uq_finance_company_currency"),
    )
    op.execute("""
        INSERT INTO finance_company_rates (company_id, currency, rate)
        SELECT s.company_id, r.currency, MIN(r.rate)
        FROM finance_exchange_rates r JOIN finance_shops s ON s.id = r.shop_id
        WHERE r.currency <> 'CNY'
        GROUP BY s.company_id, r.currency
        HAVING MIN(r.rate) = MAX(r.rate)
    """)
    # 旧表只作为待确认汇率的临时来源，避免按任意店铺的数值重算其他店铺。
    op.execute("""
        DELETE FROM finance_exchange_rates
        WHERE currency = 'CNY' OR EXISTS (
            SELECT 1 FROM finance_shops s
            JOIN finance_company_rates c ON c.company_id = s.company_id
            WHERE s.id = finance_exchange_rates.shop_id AND c.currency = finance_exchange_rates.currency
        )
    """)


def downgrade():
    op.execute("""
        INSERT INTO finance_exchange_rates (shop_id, currency, rate)
        SELECT s.id, c.currency, c.rate FROM finance_shops s
        JOIN finance_company_rates c ON c.company_id = s.company_id
    """)
    op.drop_table("finance_company_rates")
