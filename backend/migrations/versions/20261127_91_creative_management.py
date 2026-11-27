"""Allow company administrators to delegate creative management."""

from alembic import op
import sqlalchemy as sa

revision = "20261127_91"
down_revision = "20261127_90"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("creative_admin", sa.Boolean(), server_default="0", nullable=False))


def downgrade():
    with op.batch_alter_table("users") as batch:
        batch.drop_column("creative_admin")
