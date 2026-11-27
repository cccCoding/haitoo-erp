"""Add creative assignments and their SKU task associations."""

from alembic import op
import sqlalchemy as sa

revision = "20261127_89"
down_revision = "20261125_88"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "creative_tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("folder_id", sa.Integer(), sa.ForeignKey(
            "creative_material_folders.id", name="fk_creative_tasks_folder", ondelete="SET NULL")),
        sa.Column("original_folder_path", sa.String(306), nullable=False),
        sa.Column("target_count", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("claimed_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_creative_tasks_company", "creative_tasks", ["company_id", "id"])
    op.create_index("ix_creative_tasks_folder", "creative_tasks", ["folder_id", "company_id"])
    with op.batch_alter_table("pod_tasks") as batch:
        batch.add_column(sa.Column("creative_task_id", sa.Integer(), nullable=True))
        batch.create_index("ix_pod_tasks_creative_task", ["creative_task_id", "company_id", "task_type"])
        batch.create_foreign_key("fk_pod_tasks_creative_task", "creative_tasks", ["creative_task_id"], ["id"])
    op.create_index("ix_creative_event_task_kind", "creative_image_events", ["company_id", "task_id", "kind"])


def downgrade():
    op.drop_index("ix_creative_event_task_kind", table_name="creative_image_events")
    with op.batch_alter_table("pod_tasks") as batch:
        batch.drop_constraint("fk_pod_tasks_creative_task", type_="foreignkey")
        batch.drop_index("ix_pod_tasks_creative_task")
        batch.drop_column("creative_task_id")
    op.drop_table("creative_tasks")
