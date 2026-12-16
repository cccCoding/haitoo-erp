"""独立 TK 采集箱、插件授权和公司权限。"""
from alembic import op
import sqlalchemy as sa

revision = "20261215_105"
down_revision = "20261215_104"
branch_labels = depends_on = None


def col(name, typ=sa.Integer, **kw):
    return sa.Column(name, typ, nullable=False, **kw)


def upgrade():
    op.add_column("companies", col("tk_collection_enabled", sa.Boolean, server_default="0"))
    op.create_table("tk_collection_logs", col("id", primary_key=True), col("company_id"),
                    col("changed_by"), col("enabled", sa.Boolean), col("created_at", sa.DateTime))
    op.create_table("tk_collection_grants", col("id", primary_key=True), col("company_id"),
                    col("user_id", index=True), col("token_version"), col("secret_hash", sa.String(64), unique=True),
                    col("paired", sa.Boolean), col("expires_at", sa.DateTime))
    op.create_table("tk_collection_items", col("id", primary_key=True), col("company_id"), col("owner_id"),
                    col("product_id", sa.String(32)), col("original_title", sa.Text), col("title", sa.Text),
                    col("created_at", sa.DateTime), col("version"), sa.Column("template_id", sa.Integer),
                    sa.Column("draft_id", sa.Integer, unique=True),
                    sa.UniqueConstraint("company_id", "product_id", name="uq_tk_company_product"))
    op.create_index("ix_tk_owner", "tk_collection_items", ["company_id", "owner_id", "id"])
    op.create_table("tk_collection_pictures", col("id", primary_key=True),
                    sa.Column("item_id", sa.Integer, sa.ForeignKey("tk_collection_items.id"), nullable=False, index=True),
                    sa.Column("file_id", sa.Integer, sa.ForeignKey("image_files.id"), nullable=False),
                    col("kind", sa.String(10)), col("label", sa.String(255)), sa.Column("position", sa.Integer))


def downgrade():
    for suffix in ("pictures", "items", "grants", "logs"):
        op.drop_table("tk_collection_" + suffix)
    op.drop_column("companies", "tk_collection_enabled")
