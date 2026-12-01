"""保存按用户、公开模板和站点归属的个人标题。"""
from alembic import op
import sqlalchemy as sa


revision = "20261201_95"
down_revision = "20261201_94"
branch_labels = None
depends_on = None

TABLE = "supply_personal_titles"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("template_id", sa.Integer(), sa.ForeignKey("product_templates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("site", sa.String(2), nullable=False),
        sa.Column("title", sa.String(230), nullable=False),
        sa.Column("title_digest", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("company_id", "user_id", "template_id", "site", "title_digest",
                            name="uq_supply_personal_title_scope"),
    )
    op.create_index("ix_supply_personal_titles_template_id", TABLE, ["template_id"])


def downgrade():
    op.drop_table(TABLE)
