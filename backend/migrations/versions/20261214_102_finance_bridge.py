"""财务矩阵关联、同步队列、对账与费用。"""
import sqlalchemy as sa
from alembic import op

revision = "20261214_102"
down_revision = "20261210_101"
branch_labels = depends_on = None


def upgrade():
    op.add_column('finance_bills', sa.Column('matrix_shop_id', sa.Integer(), nullable=True))
    op.create_index('ix_finance_company_number', 'finance_orders', ['company_id', 'order_number'], unique=False)
    op.create_table('finance_expenses',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('shop_id', sa.Integer(), nullable=False),
    sa.Column('cost_date', sa.Date(), nullable=False),
    sa.Column('category', sa.String(length=20), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('amount', sa.Numeric(precision=24, scale=6), nullable=False),
    sa.Column('note', sa.String(length=500), nullable=False),
    sa.Column('updated_by', sa.Integer(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_expense_scope', 'finance_expenses', ['company_id', 'shop_id', 'cost_date'], unique=False)
    op.create_table('finance_links',
    sa.Column('shop_id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('matrix_shop_id', sa.Integer(), nullable=False),
    sa.Column('environment_id', sa.Integer(), nullable=False),
    sa.Column('identity', sa.JSON(), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=False),
    sa.Column('synced_at', sa.DateTime(), nullable=True),
    sa.Column('error', sa.String(length=255), nullable=False),
    sa.PrimaryKeyConstraint('shop_id'),
    sa.UniqueConstraint('environment_id'),
    sa.UniqueConstraint('matrix_shop_id')
    )
    op.create_index(op.f('ix_finance_links_company_id'), 'finance_links', ['company_id'], unique=False)
    op.create_table('finance_sync_jobs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('shop_id', sa.Integer(), nullable=False),
    sa.Column('numbers', sa.JSON(), nullable=True),
    sa.Column('cursor', sa.String(length=120), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('due', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_finance_sync_jobs_due'), 'finance_sync_jobs', ['due'], unique=False)
    op.create_index(op.f('ix_finance_sync_jobs_shop_id'), 'finance_sync_jobs', ['shop_id'], unique=False)
    op.create_table('finance_matches',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('order_number', sa.String(length=120), nullable=False),
    sa.Column('shop_id', sa.Integer(), nullable=True),
    sa.Column('manual', sa.Boolean(), nullable=False),
    sa.Column('state', sa.String(length=20), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('company_id', 'order_number', name='uq_finance_match')
    )
    op.create_index(op.f('ix_finance_matches_shop_id'), 'finance_matches', ['shop_id'], unique=False)
    op.create_table('finance_disputes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('shop_id', sa.Integer(), nullable=False),
    sa.Column('order_number', sa.String(length=120), nullable=False),
    sa.Column('options', sa.JSON(), nullable=False),
    sa.Column('decision', sa.String(length=60), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('shop_id', 'order_number', name='uq_finance_dispute')
    )
    op.create_index(op.f('ix_finance_disputes_company_id'), 'finance_disputes', ['company_id'], unique=False)


def downgrade():
    op.drop_index(op.f('ix_finance_disputes_company_id'), table_name='finance_disputes')
    op.drop_table('finance_disputes')
    op.drop_index(op.f('ix_finance_matches_shop_id'), table_name='finance_matches')
    op.drop_table('finance_matches')
    op.drop_index(op.f('ix_finance_sync_jobs_shop_id'), table_name='finance_sync_jobs')
    op.drop_index(op.f('ix_finance_sync_jobs_due'), table_name='finance_sync_jobs')
    op.drop_table('finance_sync_jobs')
    op.drop_index(op.f('ix_finance_links_company_id'), table_name='finance_links')
    op.drop_table('finance_links')
    op.drop_index('ix_expense_scope', table_name='finance_expenses')
    op.drop_table('finance_expenses')
    op.drop_index('ix_finance_company_number', table_name='finance_orders')
    op.drop_column('finance_bills', 'matrix_shop_id')
