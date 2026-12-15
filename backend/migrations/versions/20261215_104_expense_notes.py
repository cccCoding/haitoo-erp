"""其他成本统一使用备注记录用途，保留原分类和完整备注。"""
from alembic import op
import sqlalchemy as sa

revision = "20261215_104"
down_revision = "20261214_103"
branch_labels = depends_on = None

expenses = sa.table("finance_expenses", sa.column("category", sa.String(20)), sa.column("note", sa.String(523)))
category, note = expenses.c.category, expenses.c.note
separator = " · "


def upgrade():
    # 分类最多 20 字，原备注最多 500 字，另留 3 字分隔符。
    with op.batch_alter_table("finance_expenses") as batch:
        batch.alter_column("note", existing_type=sa.String(500), type_=sa.String(523), existing_nullable=False)
    op.execute(expenses.update().where(category.not_in(["其他", ""])).ordered_values(
        (note, sa.case((note == "", category), else_=category + separator + note)),
        (category, "其他"),
    ))
    with op.batch_alter_table("finance_expenses") as batch:
        batch.drop_column("category")


def downgrade():
    # 只识别旧版已知分类。无法放回旧字段的长备注必须先人工处理，禁止截断。
    labels = ("人工", "仓储", "物流", "包装", "服务费")
    original_note = sa.case(
        (note.in_(labels), ""),
        *((note.startswith(label + separator), sa.func.substr(note, len(label + separator) + 1))
          for label in labels),
        else_=note,
    )
    if op.get_bind().scalar(sa.select(sa.func.count()).select_from(expenses).where(
            sa.func.char_length(original_note) > 500)):
        raise RuntimeError("其他成本存在超过 500 字的备注，请先缩短后再回退")
    op.add_column("finance_expenses", sa.Column("category", sa.String(20), nullable=False, server_default="其他"))
    for label in labels:
        op.execute(expenses.update().where(sa.or_(note == label, note.startswith(label + separator)))
                   .where(category == "其他").values(category=label, note=original_note))
    with op.batch_alter_table("finance_expenses") as batch:
        batch.alter_column("note", existing_type=sa.String(523), type_=sa.String(500), existing_nullable=False)
        batch.alter_column("category", existing_type=sa.String(20), existing_nullable=False, server_default=None)
