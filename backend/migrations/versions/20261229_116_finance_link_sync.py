"""财务店铺独立选择同步范围，已有关联仅同步结算单。"""
from alembic import op
import sqlalchemy as sa

revision = "20261229_116"
down_revision = "20261227_115"
branch_labels = depends_on = None


def upgrade():
    for name in ("sync_settlements", "sync_ads"):
        op.add_column("finance_links", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()))
    links = sa.table("finance_links", sa.column("sync_settlements", sa.Boolean()))
    op.execute(links.update().values(sync_settlements=True))


def downgrade():
    op.drop_column("finance_links", "sync_ads")
    op.drop_column("finance_links", "sync_settlements")
