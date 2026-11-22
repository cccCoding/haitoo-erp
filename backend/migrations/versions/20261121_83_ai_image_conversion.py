"""Grsai 审核前图片处理队列及限速配置。"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "20261121_83"
down_revision = "20261116_82"
branch_labels = None
depends_on = None

OLD_STATUS = ("QUEUED", "RUNNING", "AWAITING_SELECTION", "COMPLETED", "FAILED")
NEW_STATUS = (*OLD_STATUS, "PROCESSING_IMAGES")
DEFAULTS = {"image_conversion_concurrency": "2", "image_download_mbps": "8", "image_upload_mbps": "2"}


def upgrade():
    if op.get_bind().dialect.name in {"mysql", "mariadb"}:
        op.alter_column("pod_tasks", "status", existing_type=mysql.ENUM(*OLD_STATUS),
                        type_=mysql.ENUM(*NEW_STATUS), existing_nullable=False)
    for name, default in DEFAULTS.items():
        op.add_column("task_queue_settings", sa.Column(name, sa.Integer(), server_default=default, nullable=False))
    op.create_table("ai_image_conversions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("lease_token", sa.String(32)),
        sa.Column("lease_expires_at", sa.DateTime()),
        sa.Column("original_only", sa.Boolean(), nullable=False),
        sa.Column("source", sa.JSON()),
        sa.Column("output", sa.JSON()),
        sa.Column("error", sa.String(500)),
        sa.Column("source_unavailable", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime()),
        sa.UniqueConstraint("task_id", "run_id", "position", name="uq_ai_conversion_result"))
    op.create_index("ix_ai_conversion_queue", "ai_image_conversions", ["state", "lease_expires_at", "created_at", "id"])
    op.create_index("ix_ai_conversion_completed", "ai_image_conversions", ["finished_at"])


def downgrade():
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT 1 FROM pod_tasks WHERE status = 'PROCESSING_IMAGES' LIMIT 1")):
        raise RuntimeError("仍有 AI 图片正在处理，请等待转换队列清空后再降级")
    if bind.dialect.name in {"mysql", "mariadb"}:
        op.alter_column("pod_tasks", "status", existing_type=mysql.ENUM(*NEW_STATUS),
                        type_=mysql.ENUM(*OLD_STATUS), existing_nullable=False)
    op.drop_table("ai_image_conversions")
    for name in DEFAULTS:
        op.drop_column("task_queue_settings", name)
