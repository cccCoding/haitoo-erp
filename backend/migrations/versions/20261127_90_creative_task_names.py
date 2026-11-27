"""Name creative assignments while preserving existing unnamed assignments."""

from alembic import op
import sqlalchemy as sa

revision = "20261127_90"
down_revision = "20261127_89"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("creative_tasks", sa.Column("name", sa.String(100), nullable=True))


def downgrade():
    with op.batch_alter_table("creative_tasks") as batch:
        batch.drop_column("name")
