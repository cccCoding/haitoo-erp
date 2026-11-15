"""矩阵独立只读处理检查。"""
from alembic import op
import sqlalchemy as sa

revision = "20261115_80"
down_revision = "20261113_79"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("matrix_attention_checks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("renewal_id", sa.Integer(), nullable=True),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=True),
        sa.Column("fencing", sa.Integer(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False))
    for field in ("company_id", "item_id", "agent_id"):
        op.create_index(f"ix_matrix_attention_checks_{field}", "matrix_attention_checks", [field])

    op.create_index("ix_matrix_attention_active", "matrix_attention_checks", ["company_id", "status", "expires_at"])


def downgrade():
    op.drop_table("matrix_attention_checks")
