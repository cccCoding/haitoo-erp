"""秒杀计划改为每日两次固定检查，续期窗口统一为24小时。"""
from datetime import datetime
from alembic import op
import sqlalchemy as sa

revision = '20261115_81'
down_revision = '20261115_80'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    operations = sa.table('matrix_operations', sa.column('id', sa.Integer), sa.column('config', sa.JSON), sa.column('revision', sa.Integer))
    plans = sa.table('matrix_plans', sa.column('id', sa.Integer), sa.column('name', sa.String), sa.column('owner_id', sa.Integer), sa.column('agent_id', sa.Integer), sa.column('revision', sa.Integer), sa.column('config', sa.JSON), sa.column('updated_at', sa.DateTime))
    versions = sa.table('matrix_plan_versions', sa.column('plan_id', sa.Integer), sa.column('revision', sa.Integer), sa.column('payload', sa.JSON))
    renewal_ids = set()
    for row in bind.execute(sa.select(operations)).mappings():
        config = dict(row['config'])
        if 'promotion.flash_sale.renew' not in config.get('tasks', []):continue
        renewal_ids.add(row['id'])
        config['flash_sale'] = {**config.get('flash_sale', {}), 'threshold_hours': 24}
        bind.execute(operations.update().where(operations.c.id == row['id']).values(config=config, revision=row['revision'] + 1))
    for row in bind.execute(sa.select(plans)).mappings():
        config = dict(row['config'])
        if not config.get('operation_id'):continue
        renewal = config['operation_id'] in renewal_ids
        config['times'] = config.get('times') or (['09:00', '21:00'] if renewal else [config.get('time', '09:00')])
        for key in ('schedule_mode', 'interval_hours', 'time'):config.pop(key, None)
        revision_no = row['revision'] + 1
        bind.execute(plans.update().where(plans.c.id == row['id']).values(config=config, revision=revision_no, updated_at=datetime.utcnow()))
        payload = {key: row[key] for key in ('id', 'name', 'owner_id', 'agent_id')}
        bind.execute(versions.insert().values(plan_id=row['id'], revision=revision_no, payload={**payload, 'revision': revision_no, **config}))


def downgrade():
    bind = op.get_bind()
    plans = sa.table('matrix_plans', sa.column('id', sa.Integer), sa.column('config', sa.JSON))
    for row in bind.execute(sa.select(plans)).mappings():
        config = dict(row['config'])
        # 旧版只支持一个每日时间，保留第一个；历史版本及已创建运行不改写。
        config['time'] = config.pop('times', ['09:00'])[0]
        config['schedule_mode'] = 'daily'
        config['interval_hours'] = 2
        bind.execute(plans.update().where(plans.c.id == row['id']).values(config=config))
