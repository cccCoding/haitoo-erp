"""为产品模板的创作要求保存生图阶段。"""

from alembic import op
import sqlalchemy as sa


revision = "20261208_97"
down_revision = "20261206_96"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name in {"mysql", "mariadb"}:
        # 在同一次 DDL 中切换约束，避免分步提交造成中间状态。
        op.execute(
            "ALTER TABLE user_template_prompts "
            "ADD COLUMN stage VARCHAR(6) NOT NULL DEFAULT 'first', "
            "ADD CONSTRAINT ck_user_template_prompt_stage CHECK (stage IN ('first', 'second')), "
            "ADD CONSTRAINT uq_user_template_prompt_stage_name UNIQUE (user_id, template_id, stage, name), "
            "DROP INDEX uq_user_template_prompt_name"
        )
        return
    with op.batch_alter_table("user_template_prompts") as batch:
        batch.add_column(sa.Column("stage", sa.String(6), nullable=False, server_default="first"))
        batch.create_check_constraint("ck_user_template_prompt_stage", "stage IN ('first', 'second')")
        batch.create_unique_constraint("uq_user_template_prompt_stage_name", ["user_id", "template_id", "stage", "name"])
        batch.drop_constraint("uq_user_template_prompt_name", type_="unique")


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM user_template_prompts WHERE stage = 'second' LIMIT 1")).scalar():
        raise RuntimeError("存在二段提示词预设，无法安全降级")
    with op.batch_alter_table("user_template_prompts") as batch:
        batch.create_unique_constraint("uq_user_template_prompt_name", ["user_id", "template_id", "name"])
        batch.drop_constraint("uq_user_template_prompt_stage_name", type_="unique")
        batch.drop_constraint("ck_user_template_prompt_stage", type_="check")
        batch.drop_column("stage")
