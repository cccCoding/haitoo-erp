"""记录店铺产品模板的公开货盘来源。"""

from alembic import op
import sqlalchemy as sa


revision = "20261210_101"
down_revision = "20261210_100"
branch_labels = None
depends_on = None

TABLE = "matrix_shop_product_templates"


def upgrade():
    op.add_column(TABLE, sa.Column("supply_template_id", sa.Integer(), nullable=True))
    templates = sa.table(TABLE, sa.column("id", sa.Integer), sa.column("company_id", sa.Integer),
                         sa.column("owner_id", sa.Integer), sa.column("environment_id", sa.Integer),
                         sa.column("supply_template_id", sa.Integer))
    audits = sa.table("matrix_audits", sa.column("id", sa.Integer), sa.column("company_id", sa.Integer),
                      sa.column("actor_id", sa.Integer), sa.column("subject_id", sa.Integer),
                      sa.column("action", sa.String), sa.column("payload", sa.JSON))
    source = audits.c.payload["supply_template_id"].as_integer()
    original_source = sa.select(source).where(
        audits.c.action == "shop_templates.create", source > 0,
        audits.c.company_id == templates.c.company_id, audits.c.actor_id == templates.c.owner_id,
        audits.c.subject_id == templates.c.environment_id, audits.c.payload["id"].as_integer() == templates.c.id,
    ).order_by(audits.c.id.desc()).limit(1).scalar_subquery()
    op.execute(templates.update().values(supply_template_id=original_source))


def downgrade():
    op.drop_column(TABLE, "supply_template_id")
