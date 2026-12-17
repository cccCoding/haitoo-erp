"""保存浏览器批量采集结果，独立于商品生命周期。"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

revision = "20261217_110"
down_revision = "20261217_109"
branch_labels = depends_on = None


def upgrade():
    op.create_table("tk_capture_batches",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime().with_variant(DATETIME(fsp=6), "mysql"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("items", sa.JSON(), nullable=False))
    op.create_index("ix_tk_capture_owner", "tk_capture_batches", ["company_id", "owner_id", "created_at"])


def downgrade():
    op.drop_table("tk_capture_batches")
