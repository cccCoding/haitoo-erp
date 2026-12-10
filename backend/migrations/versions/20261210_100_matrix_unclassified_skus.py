"""支持将矩阵卖家 SKU 手动设为未归类。"""

from alembic import context, op
import sqlalchemy as sa


revision = "20261210_100"
down_revision = "20261210_99"
branch_labels = None
depends_on = None

TABLE = "matrix_shop_sku_templates"


def set_nullable(nullable):
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("template_id", existing_type=sa.Integer(), existing_nullable=not nullable, nullable=nullable)


def upgrade():
    set_nullable(True)


def downgrade():
    if not context.is_offline_mode() and op.get_bind().execute(
        sa.text(f"SELECT 1 FROM {TABLE} WHERE template_id IS NULL LIMIT 1")
    ).scalar():
        raise RuntimeError("存在手动设为未归类的卖家 SKU，无法安全降级")
    set_nullable(False)
