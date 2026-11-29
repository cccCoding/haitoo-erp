"""移除货盘类目文件副本和矩阵组合预占表。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMBLOB

from app.supply_cutover import assert_supply_cutover_ready


revision = "20261129_93"
down_revision = "20261127_92"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    assert_supply_cutover_ready(connection)
    schema = sa.inspect(connection)
    if "category_blob" in {column["name"] for column in schema.get_columns("supply_jobs")}:
        op.drop_column("supply_jobs", "category_blob")
    if schema.has_table("matrix_allocations"):
        op.drop_table("matrix_allocations")


def downgrade():
    # 仅恢复旧结构，旧模板副本和组合记录需从发布前的备份恢复。
    blob_type = sa.LargeBinary().with_variant(MEDIUMBLOB(), "mysql", "mariadb")
    op.add_column("supply_jobs", sa.Column("category_blob", blob_type, nullable=True))
    jobs = sa.table("supply_jobs", sa.column("category_blob", blob_type))
    op.execute(jobs.update().values(category_blob=op.inline_literal(b"", type_=blob_type)))
    with op.batch_alter_table("supply_jobs") as batch:
        batch.alter_column("category_blob", existing_type=blob_type, nullable=False)
    op.create_table("matrix_allocations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("shop_id", sa.Integer(), nullable=False),
        sa.Column("combination_hash", sa.String(64), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("shop_id", "combination_hash", name="uq_matrix_shop_combination"))
    op.create_index("ix_matrix_allocations_company_id", "matrix_allocations", ["company_id"])
    op.create_index("ix_matrix_allocations_item_id", "matrix_allocations", ["item_id"])
