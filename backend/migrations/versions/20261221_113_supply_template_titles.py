"""公开货盘模板标题库和按用户、模板、站点隔离的同步开关。"""
from alembic import op
import sqlalchemy as sa

revision = "20261221_113"
down_revision = "20261218_112"
branch_labels = depends_on = None


def upgrade():
    for table in ("supply_template_titles", "supply_title_sync_settings"):
        columns = [
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("company_id", sa.Integer, nullable=False),
            sa.Column("template_id", sa.Integer, sa.ForeignKey("product_templates.id", ondelete="CASCADE"), nullable=False),
            sa.Column("site", sa.String(2), nullable=False),
            sa.Column("updated_at", sa.DateTime, nullable=False),
        ]
        if table == "supply_template_titles":
            columns.extend([
                sa.Column("title", sa.String(230), nullable=False),
                sa.Column("title_digest", sa.String(64), nullable=False),
                sa.Column("created_by", sa.Integer, nullable=False),
                sa.Column("updated_by", sa.Integer, nullable=False),
                sa.Column("created_at", sa.DateTime, nullable=False),
                sa.UniqueConstraint("company_id", "template_id", "site", "title_digest",
                                    name="uq_supply_template_title_scope"),
            ])
        else:
            columns.extend([
                sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
                sa.Column("enabled", sa.Boolean, nullable=False),
                sa.UniqueConstraint("company_id", "user_id", "template_id", "site", name="uq_supply_title_sync_scope"),
            ])
        op.create_table(table, *columns)
        op.create_index(f"ix_{table}_template_id", table, ["template_id"])
    op.create_index("ix_supply_title_sync_settings_user_id", "supply_title_sync_settings", ["user_id"])


def downgrade():
    op.drop_table("supply_title_sync_settings")
    op.drop_table("supply_template_titles")
