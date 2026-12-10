"""TK 矩阵店铺产品模板及卖家 SKU 固定归类。"""

from alembic import context, op
import sqlalchemy as sa


revision = "20261210_99"
down_revision = "20261208_98"
branch_labels = None
depends_on = None

TEMPLATES = "matrix_shop_product_templates"
ASSIGNMENTS = "matrix_shop_sku_templates"
SCOPE = ("company_id", "owner_id", "environment_id", "shop_type")


def scope_columns():
    return (
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("environment_id", sa.Integer(), nullable=False),
        sa.Column("shop_type", sa.String(16), nullable=False),
    )


def exact_text(length):
    return sa.String(length).with_variant(sa.String(length, collation="utf8mb4_bin"), "mysql", "mariadb")


def upgrade():
    existing = set() if context.is_offline_mode() else set(sa.inspect(op.get_bind()).get_table_names())
    if TEMPLATES not in existing:
        op.create_table(
            TEMPLATES, *scope_columns(),
            sa.Column("name", exact_text(120), nullable=False),
            sa.Column("auto_match", sa.Boolean(), nullable=False, server_default="1"),
            sa.UniqueConstraint(*SCOPE, "name", name="uq_matrix_shop_template_name"),
        )
    if ASSIGNMENTS not in existing:
        op.create_table(
            ASSIGNMENTS, *scope_columns(),
            sa.Column("seller_sku", exact_text(255), nullable=False),
            sa.Column("template_id", sa.Integer(), sa.ForeignKey(f"{TEMPLATES}.id"), nullable=False),
            sa.UniqueConstraint(*SCOPE, "seller_sku", name="uq_matrix_shop_sku_template"),
        )


def downgrade():
    if not context.is_offline_mode() and op.get_bind().execute(sa.text(f"SELECT 1 FROM {TEMPLATES} LIMIT 1")).scalar():
        raise RuntimeError("存在店铺产品模板，无法安全降级")
    op.drop_table(ASSIGNMENTS)
    op.drop_table(TEMPLATES)
