"""采集批次内重试，保留每轮执行范围及进度。"""
from alembic import op
import sqlalchemy as sa

revision = "20261218_112"
down_revision = "20261217_111"
branch_labels = depends_on = None


def upgrade():
    op.add_column("tk_capture_batches", sa.Column("run_id", sa.String(32)))
    op.add_column("tk_capture_batches", sa.Column("runs", sa.JSON()))
    op.create_index("ix_tk_capture_batches_run_id", "tk_capture_batches", ["run_id"], unique=True)


def downgrade():
    op.drop_index("ix_tk_capture_batches_run_id", table_name="tk_capture_batches")
    op.drop_column("tk_capture_batches", "runs")
    op.drop_column("tk_capture_batches", "run_id")
