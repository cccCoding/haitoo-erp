"""Backfill historical matrix records and keep new environment types unset."""
from alembic import op
import sqlalchemy as sa

revision = '20261123_84'
down_revision = '20261121_83'
branch_labels = None
depends_on = None

CONSTRAINTS = {
    'matrix_shops': {
        'uq_matrix_shop': ('company_id', 'site', 'external_id'),
        'uq_matrix_shop_environment': ('company_id', 'environment_id'),
    },
    'matrix_flash_activities': {'uq_matrix_flash_activity': ('company_id', 'environment_id', 'external_id')},
    'matrix_flash_snapshots': {'uq_matrix_flash_snapshot': ('company_id', 'environment_id')},
}


def upgrade():
    op.add_column('matrix_environments', sa.Column('shop_type', sa.String(20), nullable=True))
    op.execute("UPDATE matrix_environments SET shop_type = 'cross_border'")
    op.add_column('matrix_shops', sa.Column('verified_seller_id', sa.String(30), nullable=True))
    op.add_column('matrix_items', sa.Column('shop_type', sa.String(20), nullable=False, server_default='cross_border'))
    for table, constraints in CONSTRAINTS.items():
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column('shop_type', sa.String(20), nullable=False, server_default='cross_border'))
            for name, columns in constraints.items():
                batch.drop_constraint(name, type_='unique')
                batch.create_unique_constraint(name, (*columns, 'shop_type'))


def downgrade():
    for table in (*CONSTRAINTS, 'matrix_environments', 'matrix_items'):
        if op.get_bind().scalar(sa.text(f"SELECT 1 FROM {table} WHERE shop_type = 'local' LIMIT 1")):
            raise RuntimeError('已有本土店矩阵数据，降级会丢失店铺类型，请保留当前数据库版本')
    for table, constraints in CONSTRAINTS.items():
        with op.batch_alter_table(table) as batch:
            for name, columns in constraints.items():
                batch.drop_constraint(name, type_='unique')
                batch.create_unique_constraint(name, columns)
            batch.drop_column('shop_type')
    op.drop_column('matrix_environments', 'shop_type')
    op.drop_column('matrix_shops', 'verified_seller_id')
    op.drop_column('matrix_items', 'shop_type')
