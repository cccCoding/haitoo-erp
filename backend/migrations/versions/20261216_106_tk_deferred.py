"""采集箱延迟转存与移入队列，保留原有文件关联。"""
from alembic import op
import sqlalchemy as sa

revision = "20261216_106"
down_revision = "20261215_105"
branch_labels = depends_on = None
ITEM = "tk_collection_items"
PIC = "tk_collection_pictures"


def upgrade():
    op.add_column(ITEM, sa.Column("move_by", sa.Integer))
    op.add_column(ITEM, sa.Column("move_due", sa.DateTime))
    op.add_column(ITEM, sa.Column("move_error", sa.Text))
    op.create_index("ix_tk_collection_items_move_due", ITEM, ["move_due"])
    with op.batch_alter_table(PIC) as batch:
        batch.add_column(sa.Column("source_url", sa.Text))
        batch.alter_column("file_id", existing_type=sa.Integer, nullable=True)


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT 1 FROM tk_collection_pictures WHERE file_id IS NULL LIMIT 1")):
        raise RuntimeError("仍有未转存的采集图片，无法安全回退")
    with op.batch_alter_table(PIC) as batch:
        batch.alter_column("file_id", existing_type=sa.Integer, nullable=False)
        batch.drop_column("source_url")
    op.drop_index("ix_tk_collection_items_move_due", table_name=ITEM)
    for name in ("move_error", "move_due", "move_by"):
        op.drop_column(ITEM, name)
