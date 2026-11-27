"""移除协议 4 专用的环境表和草稿上品字段。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMBLOB


revision = "20261127_92"
down_revision = "20261127_91"
branch_labels = None
depends_on = None

TASK_INDEXES = {
    "ix_hub_upload_tasks_shop_id": ["shop_id"],
    "ix_hub_upload_tasks_shop_status": ["shop_id", "status"],
    "ix_hub_upload_tasks_environment_id": ["environment_id"],
    "ix_hub_upload_tasks_owner_queue": ["company_id", "created_by", "status", "environment_id"],
}
OLD_TABLES = ("hub_environment_locks", "hub_environment_access", "hub_environments")
TASK_COLUMNS = ("draft_ids", "export_blob", "export_url", "shop_id", "environment_id")
COMPANY_COLUMNS = ("hubstudio_app_id", "hubstudio_secret_encrypted", "hubstudio_group_code")
SHOP_COLUMNS = ("hubstudio_container_code", "hub_agent_id")


def _check_tasks(connection):
    tasks = sa.Table("hub_upload_tasks", sa.MetaData(), autoload_with=connection)
    if connection.scalar(sa.select(tasks.c.id).where(tasks.c.source_kind != "supply").limit(1)) is not None:
        raise RuntimeError("仍有旧草稿或未知来源的 Hub 上品任务，请先核对并清理")
    for name in ("export_blob", "export_url", "shop_id", "environment_id"):
        if name in tasks.c and connection.scalar(
            sa.select(tasks.c.id).where(tasks.c[name].is_not(None)).limit(1)
        ) is not None:
            raise RuntimeError(f"矩阵上品记录仍包含待删字段 {name} 的数据，请先核对")
    if "draft_ids" in tasks.c and any(value not in (None, []) for value in connection.scalars(sa.select(tasks.c.draft_ids))):
        raise RuntimeError("矩阵上品记录仍引用商品草稿，请先核对")


def _drop_columns(connection, table, columns, indexes=(), *, source_default=None):
    inspector = sa.inspect(connection)
    existing_indexes = {index["name"] for index in inspector.get_indexes(table)}
    existing_columns = {column["name"] for column in inspector.get_columns(table)}
    with op.batch_alter_table(table) as batch:
        for index in indexes:
            if index in existing_indexes:
                batch.drop_index(index)
        for column in columns:
            if column in existing_columns:
                batch.drop_column(column)
        if source_default is not None:
            batch.alter_column("source_kind", existing_type=sa.String(24), existing_nullable=False,
                               server_default=source_default)


def upgrade():
    connection = op.get_bind()
    _check_tasks(connection)
    _drop_columns(connection, "hub_upload_tasks", TASK_COLUMNS, TASK_INDEXES, source_default="supply")
    _drop_columns(connection, "companies", COMPANY_COLUMNS)
    _drop_columns(connection, "shops", SHOP_COLUMNS, ("ix_shops_hub_agent_id",))
    for table in OLD_TABLES:
        if sa.inspect(connection).has_table(table):
            op.drop_table(table)


def downgrade():
    with op.batch_alter_table("companies") as batch:
        batch.add_column(sa.Column("hubstudio_app_id", sa.String(255)))
        batch.add_column(sa.Column("hubstudio_secret_encrypted", sa.Text()))
        batch.add_column(sa.Column("hubstudio_group_code", sa.String(120)))
    with op.batch_alter_table("shops") as batch:
        batch.add_column(sa.Column("hubstudio_container_code", sa.String(120)))
        batch.add_column(sa.Column("hub_agent_id", sa.Integer()))
        batch.create_index("ix_shops_hub_agent_id", ["hub_agent_id"])
    with op.batch_alter_table("hub_upload_tasks") as batch:
        batch.add_column(sa.Column("shop_id", sa.Integer()))
        batch.add_column(sa.Column("environment_id", sa.Integer()))
        batch.add_column(sa.Column("draft_ids", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("export_blob", sa.LargeBinary().with_variant(MEDIUMBLOB(), "mysql", "mariadb")))
        batch.add_column(sa.Column("export_url", sa.String(1024)))
        batch.alter_column("source_kind", existing_type=sa.String(24), existing_nullable=False, server_default="draft")
    op.execute(sa.text("UPDATE hub_upload_tasks SET draft_ids = '[]' WHERE draft_ids IS NULL"))
    with op.batch_alter_table("hub_upload_tasks") as batch:
        batch.alter_column("draft_ids", existing_type=sa.JSON(), nullable=False)
        for index, columns in TASK_INDEXES.items():
            batch.create_index(index, columns)
    op.create_table(
        "hub_environments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("container_code", sa.String(120), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("metadata_fields", sa.JSON(), nullable=False),
        sa.Column("auto_upload_enabled", sa.Boolean(), nullable=False),
        sa.Column("synced_at", sa.DateTime()),
        sa.UniqueConstraint("company_id", "container_code", name="uq_hub_environment_identity"),
    )
    op.create_index("ix_hub_environments_company_id", "hub_environments", ["company_id"])
    op.create_table(
        "hub_environment_access",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("environment_id", sa.Integer(), nullable=False),
        sa.Column("synced_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("agent_id", "environment_id", name="uq_hub_environment_access"),
    )
    for column in ("company_id", "user_id", "agent_id", "environment_id"):
        op.create_index(f"ix_hub_environment_access_{column}", "hub_environment_access", [column])
    op.create_table(
        "hub_environment_locks",
        sa.Column("environment_id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.Integer()),
    )
    op.create_index("ix_hub_environment_locks_company_id", "hub_environment_locks", ["company_id"])
