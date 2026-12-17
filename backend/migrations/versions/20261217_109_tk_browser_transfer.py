"""解除旧版移入队列占用，保留已转存文件、模板、草稿以及失败记录。"""
from alembic import op
import sqlalchemy as sa

revision = "20261217_109"
down_revision = "20261217_108"
branch_labels = depends_on = None


def upgrade():
    op.execute(sa.text("""
        UPDATE tk_collection_items
        SET move_by = NULL, move_due = NULL, version = version + 1
        WHERE move_by IS NOT NULL OR move_due IS NOT NULL
    """))


def downgrade():
    # 不重新提交已经取消的任务，以免重复创建草稿。
    pass
