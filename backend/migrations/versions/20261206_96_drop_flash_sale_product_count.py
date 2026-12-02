"""删除秒杀活动的商品数字段。"""

from alembic import op
import sqlalchemy as sa


revision = "20261206_96"
down_revision = "20261201_95"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_column("matrix_flash_activities", "product_count")


def downgrade():
    op.add_column("matrix_flash_activities", sa.Column("product_count", sa.Integer(), nullable=True))
