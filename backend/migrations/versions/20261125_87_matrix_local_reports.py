"""Scope matrix reports by shop type and store local settlements by date."""
from alembic import op
import sqlalchemy as sa

revision = "20261125_87"
down_revision = "20261124_86"
branch_labels = None
depends_on = None

SCOPE = ("company_id", "owner_id", "environment_id")
ORDERS = "matrix_settlement_orders"
SYNCS = "matrix_settlement_syncs"
LOCAL_LINES = "matrix_local_settlement_lines"


def upgrade():
    with op.batch_alter_table(ORDERS) as batch:
        batch.add_column(sa.Column("shop_type", sa.String(16), nullable=False, server_default="cross_border"))
        batch.drop_constraint("uq_matrix_settlement_order", type_="unique")
        batch.create_unique_constraint("uq_matrix_settlement_order", [*SCOPE, "shop_type", "order_number"])
        batch.drop_index("ix_matrix_order_created")
        batch.create_index("ix_matrix_order_created", [*SCOPE, "shop_type", "order_created_at", "id"])
    with op.batch_alter_table(SYNCS) as batch:
        batch.add_column(sa.Column("shop_type", sa.String(16), nullable=False, server_default="cross_border"))
        batch.drop_constraint("uq_matrix_settlement_sync", type_="unique")
        batch.create_unique_constraint("uq_matrix_settlement_sync", [*SCOPE, "shop_type"])
    op.create_table(
        LOCAL_LINES,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey(f"{ORDERS}.id", ondelete="CASCADE"), nullable=False),
        sa.Column("settled_on", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("revenue", sa.Numeric(24, 6), nullable=False),
        sa.Column("settlement", sa.Numeric(24, 6), nullable=False),
        sa.Column("source_details", sa.JSON(), nullable=False),
        sa.UniqueConstraint("order_id", "settled_on", "currency", name="uq_matrix_local_settlement_line"),
    )


def downgrade():
    op.drop_table(LOCAL_LINES)
    op.execute(sa.text(f"DELETE FROM {ORDERS} WHERE shop_type = 'local'"))
    op.execute(sa.text(f"DELETE FROM {SYNCS} WHERE shop_type = 'local'"))
    with op.batch_alter_table(SYNCS) as batch:
        batch.drop_constraint("uq_matrix_settlement_sync", type_="unique")
        batch.create_unique_constraint("uq_matrix_settlement_sync", list(SCOPE))
        batch.drop_column("shop_type")
    with op.batch_alter_table(ORDERS) as batch:
        batch.drop_index("ix_matrix_order_created")
        batch.create_index("ix_matrix_order_created", [*SCOPE, "order_created_at", "id"])
        batch.drop_constraint("uq_matrix_settlement_order", type_="unique")
        batch.create_unique_constraint("uq_matrix_settlement_order", [*SCOPE, "order_number"])
        batch.drop_column("shop_type")
