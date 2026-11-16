"""保留矩阵调度检查时间和未执行原因。"""
from alembic import op
import sqlalchemy as sa

revision = '20261116_82'
down_revision = '20261115_81'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('matrix_fires') as batch:
        batch.add_column(sa.Column('first_checked_at', sa.DateTime(), nullable=True))
        batch.add_column(sa.Column('checked_at', sa.DateTime(), nullable=True))
        batch.add_column(sa.Column('reason_code', sa.String(40), nullable=True))
        batch.add_column(sa.Column('reason', sa.String(500), nullable=True))
        batch.create_index('ix_matrix_fire_history', ['plan_id', 'fire_at'])


def downgrade():
    with op.batch_alter_table('matrix_fires') as batch:
        batch.drop_index('ix_matrix_fire_history')
        for column in ('reason', 'reason_code', 'checked_at', 'first_checked_at'):
            batch.drop_column(column)
