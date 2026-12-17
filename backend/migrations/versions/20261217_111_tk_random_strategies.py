"""个人随机导出策略。"""
from alembic import op
import sqlalchemy as sa

revision = "20261217_111"
down_revision = "20261217_110"
branch_labels = depends_on = None


def upgrade():
    op.create_table("tk_random_strategies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False))
    op.create_index("ix_tk_random_owner", "tk_random_strategies", ["company_id", "owner_id"])


def downgrade():
    op.drop_table("tk_random_strategies")
