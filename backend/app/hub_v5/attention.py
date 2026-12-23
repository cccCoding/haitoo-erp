"""待处理能力、只读检查和结构化人工确认；写事务使用公司协调锁。"""
import hmac
import secrets
from datetime import timedelta
from sqlalchemy import select
from sqlalchemy.orm import load_only
from fastapi.encoders import jsonable_encoder
from .. import hub
from ..models import HubAgent, HubUploadTask, User, SupplyJob
from ..supply_common import digest
from . import service as s, permissions, flash_sales as flash, listing
from .models import (MatrixAttentionCheck as Check, MatrixCompany, MatrixItem, MatrixRun, MatrixEnvironment,
                     MatrixDevice, MatrixAccess, MatrixAttempt, MatrixCollection, MatrixShop, MatrixCommand)

CAPABILITY = 'attention.check'
EDITABLE = {'awaiting_attention', 'failed', 'partial_success'}
UNCONFIRMED_FLASH = {'terminate_intent', 'copy_intent', 'draft_confirmed', 'publish_intent', 'created', 'unknown'}
PLATFORM_ORIGINS = {'MY': 'https://seller.tiktokshopglobalselling.com', 'MY:local': 'https://seller-my.tiktok.com'}


def revision(db, item):
    run = db.get(MatrixRun, item.run_id, options=(load_only(MatrixRun.stop_requested),))
    return digest(jsonable_encoder({'item': s.item_view(item), 'attempt': item.attempt_id, 'stop': run.stop_requested,
                   'renewals': [flash.view(db, r) for r in flash.rows(db, item.id)]}))


def target(db, actor, item_id, renewal_id=None):
    item = s.owned(db, MatrixItem, item_id, actor)
    if getattr(actor, 'platform_management', False):
        run = s.owned(db, MatrixRun, item.run_id, actor)
        s.owned(db, MatrixEnvironment, item.environment_id, actor)
    else:
        run = s.run_access(db, actor, item.run_id, manage=True)
        if not db.scalar(select(MatrixAccess.id).where(MatrixAccess.environment_id == item.environment_id, MatrixAccess.environment_id.in_(s.accessible_ids(db, actor)))): s.fail('环境已不可访问', 403)
    row = None
    if renewal_id is not None:
        row = s.owned(db, flash.Renewal, renewal_id, actor)
        if row.item_id != item.id: s.fail('活动不属于此执行项', 404)
    return item, run, row


def original_access(db, item):
    return db.scalar(select(MatrixAccess.id).where(MatrixAccess.agent_id == item.agent_id,
        MatrixAccess.environment_id == item.environment_id, MatrixAccess.available.is_(True),
        MatrixAccess.seen_at >= s.utcnow()-timedelta(minutes=5)))


def active(db, agent_id=None, company_id=None):
    query = select(Check).where(Check.status == 'running', Check.expires_at > s.utcnow())
    if agent_id is not None: query = query.where(Check.agent_id == agent_id)
    if company_id is not None: query = query.where(Check.company_id == company_id)
    return list(db.scalars(query))


def expire(db, item):
    for check in db.scalars(select(Check).where(Check.item_id == item.id, Check.status.in_(['queued', 'running']))):
        if check.expires_at <= s.utcnow() or check.revision != revision(db, item):
            check.status = 'expired'


def require_idle(db, item):
    if item.status in {'queued', 'running'}: s.fail('任务正在执行，不能处理')
    if db.scalar(select(MatrixAttempt.id).where(MatrixAttempt.item_id == item.id,
            MatrixAttempt.status == 'running', MatrixAttempt.lease_until > s.utcnow())):
        s.fail('原执行租约尚未结束，请稍后检查')


def invalidate(db, item):
    for check in db.scalars(select(Check).where(Check.item_id == item.id, Check.status.in_(['queued', 'running', 'completed']))):
        check.status = 'expired'


def context(db, actor, item, run, row):
    platform = getattr(actor, 'platform_management', False)
    version = revision(db, item)
    unstarted = row is not None and flash.is_unstarted(item, row)
    check = db.scalar(select(Check).where(Check.item_id == item.id, Check.renewal_id == (row.id if row else None))
                      .order_by(Check.id.desc()))
    usable = not unstarted and check and check.revision == version and check.expires_at > s.utcnow() and check.status != 'expired'
    result = check.result if usable else {}
    state = check.status if usable else 'idle'
    device, agent = db.get(MatrixDevice, item.agent_id), db.get(HubAgent, item.agent_id)
    reason = None
    target_env = next((env for env in run.frozen.get('environments', []) if env['id'] == item.environment_id), {})
    key = s.profile_key(target_env) if target_env.get('site') and target_env.get('container_code') else None
    retry_label = '继续执行' if unstarted else '重新检查'
    if not key:
        reason = '当前站点或店铺类型暂不支持秒杀续期' if unstarted else '当前站点或店铺类型暂不支持处理检查'
    elif not agent or not agent.is_active or not agent.last_seen_at or agent.last_seen_at < s.utcnow()-timedelta(seconds=45):
        reason = f'设备离线，请连接原设备后{retry_label}'
    elif not device or device.hub_identity != db.get(MatrixEnvironment, item.environment_id).hub_identity:
        reason = '原设备的 Hub 团队身份已变化，请检查设备配置'
    elif device.paused or device.local_paused or not device.hub_connected:
        reason = f'请恢复原设备连接并解除暂停后{retry_label}'
    elif platform:
        owner = db.get(User, run.owner_id)
        company = db.get(MatrixCompany, item.company_id)
        if not company or not company.enabled:
            reason = '当前公司未启用矩阵，原设备无法核对'
        elif not owner or agent.user_id != run.owner_id or not permissions.tasks_allowed(db, owner, run.frozen['config']['tasks']) or not original_access(db, item):
            reason = '原设备已无此任务或环境的访问权限'
    resume_reason = reason
    if not reason and not s.device_supports(device, CAPABILITY, key, target_env['container_code']):
        reason = '原连接器不支持处理检查，请更新连接器；仍可人工确认'
    pending = state in {'queued', 'running'}
    decisions = item.result.get('attention_decisions', {})
    decision = decisions.get(str(row.id) if row else 'item', {})
    actions = []
    editable = item.status in EDITABLE and (not row or row.stage not in {'published', 'cancelled', 'skipped'})
    if editable and not pending:
        if row:
            safe = row.stage in {'pending', 'prepared', 'terminated', 'failed'} and not row.new_activity_id
            safe = safe and (not decision or decision.get('action') != 'completed')
        else:
            safe = item.submission not in {'request_sent', 'unknown'} and not flash.has_unresolved(db, item.id)
        can_manage_run = actor.id == run.owner_id and not run.stop_requested and permissions.tasks_allowed(db, actor, run.frozen['config']['tasks'])
        if unstarted:
            if not resume_reason and not s.device_supports(device, flash.TASK, key, target_env['container_code']):
                resume_reason = '原连接器不支持秒杀续期'
            if not resume_reason and not can_manage_run:
                resume_reason = '仅运行所有者可继续尚未停止且仍有权限的任务'
            if any(r.stage in UNCONFIRMED_FLASH for r in flash.rows(db, item.id)) or item.submission in {'request_sent', 'unknown'}:
                resume_reason = '请先核对同环境内结果未知的操作'
        can_continue = not (resume_reason if unstarted else reason) and safe and can_manage_run
        # 未开始的活动由正常执行流程复核，结果不明确时才需要另行核对。
        checked = usable and state == 'completed' and result.get('outcome') not in {'unknown', 'waiting_login'}
        manually_checked = decision.get('action') in {'not-executed', 'terminated'} and not (usable and state == 'completed' and result.get('outcome') in {'unknown', 'waiting_login'})
        if row and not unstarted and any(r.stage in UNCONFIRMED_FLASH for r in flash.rows(db, item.id)): can_continue = False
        tasks = run.frozen['config']['tasks']
        if not row and listing.TASK in tasks:
            if item.submission in listing.FINAL_SUBMISSIONS:
                can_continue = can_continue and (
                    'shop.collect' in tasks and not collection_done(item, run)
                    or bool(set(tasks) & {flash.TASK, flash.COLLECT_TASK}) and not item.result.get('flash_sale', {}).get('complete'))
            elif can_continue:
                denial, _ = listing.retry_status(db, item, run, actor, tasks, target_env)
                can_continue = denial is None
        if can_continue and (unstarted or checked or manually_checked) and not (listing.has_accepted(item) and item.submission not in listing.FINAL_SUBMISSIONS):
            actions.append({'action': 'continue', 'label': '继续剩余步骤' if row and row.terminated or item.submission in listing.FINAL_SUBMISSIONS else '继续执行'})
        if safe: actions.append({'action': 'end', 'label': '取消' if unstarted else '结束后续执行' if row and row.terminated or item.submission == 'confirmed' else '结束任务'})
    manual = []
    # 人工确认可以在只读检查期间保存，decide 会在同一事务中使检查失效。
    if editable and not unstarted:
        if row:
            manual = [{'action': 'completed', 'label': '已完成续期'}]
            if not row.new_activity_id:
                if not row.terminated: manual.append({'action': 'not-executed', 'label': '尚未执行'})
                manual.append({'action': 'terminated', 'label': '旧活动已结束，尚未创建新活动'})
        elif item.upload_task_id and item.submission in {'request_sent', 'unknown'}:
            manual = [{'action': 'completed', 'label': '平台已处理'}]
            if not listing.has_accepted(item):
                manual.append({'action': 'not-executed', 'label': '确认未提交'})
    return {'revision': version, 'state': state, 'check_id': check.id if usable else None,
            'problem': ('本项已完成' if row and row.stage == 'published' or not row and item.status == 'succeeded' else row.error if row and row.error else item.error or '执行中断，需要检查当前结果'),
            'message': result.get('message') or reason or ('正在读取原环境结果…' if pending else '尚未检查当前结果'),
            'outcome': result.get('outcome'), 'source': decision.get('source') or result.get('source'), 'actions': actions, 'completed': bool(row and row.stage == 'published' or not row and item.status == 'succeeded'),
            'manual_actions': manual, 'check_available': not reason and not unstarted and (editable if row or platform else item.status not in {'queued', 'running'}),
            'check_unavailable_reason': reason, 'continue_unavailable_reason': resume_reason if unstarted else None,
            'platform_url': platform_url(key, row is not None)}


def platform_url(key, flash_sale=False):
    if key not in PLATFORM_ORIGINS:
        return None
    path = '/promotion/marketing-tools/management?tab=1&' if flash_sale else '/product/manage?'
    return f'{PLATFORM_ORIGINS[key]}{path}shop_region=MY'


def start(db, actor, item_id, renewal_id=None):
    s.guard(db, actor.company_id)
    item, run, row = target(db, actor, item_id, renewal_id)
    require_idle(db, item)
    expire(db, item)
    version = revision(db, item)
    existing = db.scalar(select(Check).where(Check.item_id == item.id, Check.renewal_id == renewal_id,
        Check.revision == version, Check.status.in_(['queued', 'running']), Check.expires_at > s.utcnow()))
    if not existing:
        info = context(db, actor, item, run, row)
        if info['check_available']:
            s.require_stable(db.get(MatrixDevice, item.agent_id))
            db.add(Check(company_id=item.company_id, item_id=item.id, renewal_id=renewal_id, agent_id=item.agent_id,
                         actor_id=actor.id, revision=version, expires_at=s.utcnow()+timedelta(minutes=5)))
            s.audit(db, actor, 'attention.check', item.id, {'renewal_id': renewal_id})
    db.commit()
    return context(db, actor, item, run, row)


def open_platform(db, actor, item_id, renewal_id=None):
    s.guard(db, actor.company_id)
    item, run, row = target(db, actor, item_id, renewal_id)
    info = context(db, actor, item, run, row)
    if not info['check_available']: s.fail(info['check_unavailable_reason'] or '当前不可打开原环境')
    env = db.get(MatrixEnvironment, item.environment_id)
    existing = db.scalar(select(MatrixCommand.id).where(MatrixCommand.agent_id == item.agent_id,
        MatrixCommand.kind == 'open_platform', MatrixCommand.acknowledged_at.is_(None), MatrixCommand.expires_at > s.utcnow(),
        MatrixCommand.payload['container_code'].as_string() == env.container_code,
        MatrixCommand.payload['hub_identity'].as_string() == env.hub_identity,
        MatrixCommand.payload['url'].as_string() == info['platform_url']))
    if not existing:
        db.add(MatrixCommand(company_id=actor.company_id, agent_id=item.agent_id, kind='open_platform',
            payload={'container_code': env.container_code, 'hub_identity': env.hub_identity, 'url': info['platform_url']},
            expires_at=s.utcnow()+timedelta(minutes=2)))
    s.audit(db, actor, 'attention.open_platform', item.id, {'renewal_id': renewal_id})
    db.commit()
    return {'message': '已通知原设备打开平台，请切换到对应的 HubStudio 环境查看'}


def agent_context(db, agent, check):
    if not check or check.company_id != agent.company_id or check.agent_id != agent.id: s.fail('检查不存在', 404)
    item, run, row = target(db, db.get(User, agent.user_id), check.item_id, check.renewal_id)
    if item.agent_id != agent.id or run.owner_id != agent.user_id: s.fail('检查设备身份已变化', 403)
    s.enabled(db, agent.company_id)
    permissions.require_tasks(db, db.get(User, agent.user_id), run.frozen['config']['tasks'])
    env, device = db.get(MatrixEnvironment, item.environment_id), db.get(MatrixDevice, agent.id)
    if not device or device.hub_identity != env.hub_identity or not original_access(db, item): s.fail('原环境身份或访问权限已变化')
    require_idle(db, item)
    if not s.profile_key(s.frozen_target(run, item)): s.fail('当前站点或店铺类型暂不支持处理检查', 422)
    if check.expires_at <= s.utcnow() or check.revision != revision(db, item): s.fail('检查已过期，请重新检查')
    return item, run, row, env, device


def claim(db, agent, check_id):
    s.guard(db, agent.company_id)
    check = db.get(Check, check_id)
    item, run, row, env, device = agent_context(db, agent, check)
    target_env = s.frozen_target(run, item)
    key = s.profile_key(target_env)
    if check.status != 'queued' or device.paused or device.local_paused or not device.hub_connected or not s.device_supports(device, CAPABILITY, key, target_env['container_code']): s.fail('检查当前不可领取')
    if active(db, agent.id) or db.scalar(select(MatrixItem.id).where(MatrixItem.agent_id == agent.id, MatrixItem.status == 'running')) or db.scalar(select(HubUploadTask.id).where(HubUploadTask.agent_id == agent.id, HubUploadTask.status == 'running')): s.fail('设备正在执行其他任务')
    lock = hub.runtime_guard(db, agent.company_id, env.container_code, create=True)
    if lock.matrix_item_id not in {None, item.id} or lock.task_id not in {None, item.upload_task_id}: s.fail('环境正在执行其他任务')
    for other in active(db, company_id=agent.company_id):
        other_item = db.get(MatrixItem, other.item_id)
        if other.company_id == agent.company_id and db.get(MatrixEnvironment, other_item.environment_id).container_code == env.container_code: s.fail('环境正在检查')
    raw = secrets.token_urlsafe(32)
    lock.fencing += 1
    check.status, check.token_hash, check.fencing = 'running', digest(raw), lock.fencing
    check.expires_at = s.utcnow()+timedelta(seconds=90)
    db.commit()
    shop = db.get(MatrixShop, item.shop_id) if key == 'MY:local' and item.shop_id else None
    return {'id': check.id, 'claim_token': raw, 'fencing': check.fencing, 'environment': target_env,
            'verified_seller_id': shop.verified_seller_id if shop else None,
            'item': s.item_view(item), 'renewal': flash.view(db, row) if row else None,
            'tasks': run.frozen['config']['tasks']}


def authenticated(db, agent, identity, payload):
    s.guard(db, agent.company_id)
    check = db.get(Check, identity)
    item, run, row, env, device = agent_context(db, agent, check)
    lock = hub.runtime_guard(db, agent.company_id, env.container_code)
    if check.status != 'running' or not check.token_hash or not hmac.compare_digest(check.token_hash, digest(payload.claim_token)) or check.fencing != payload.fencing or not lock or lock.fencing != check.fencing: s.fail('检查租约已失效')
    return check, item, run, row


def remember(db, item, row, action, source, actor_id):
    key = str(row.id) if row else 'item'
    choice = {'action': action, 'source': source, 'actor_id': actor_id, 'at': s.utcnow().isoformat()+'Z'}
    item.result = {**item.result, 'attention_decisions': {**item.result.get('attention_decisions', {}), key: choice}}
    s.event(db, item, 'attention.resolved', {'renewal_id': row.id if row else None, **choice})


def collection_done(item, run):
    steps = run.frozen['config'].get('collection_steps')
    if steps:
        return all(s.collection_step_done(item, step) for step in steps)
    return (item.collection_status == 'committed' and (not item.result.get('collect_reports')
            or item.result.get('report_skip_reason')
            or item.result.get('order_sync') and item.result.get('settlement_sync', {}).get('complete')))


def settle(db, item, run):
    tasks = run.frozen['config']['tasks']
    rows = flash.rows(db, item.id)
    waiting = any(r.stage not in flash.TERMINAL for r in rows)
    if rows:
        summary = {**item.result.get('flash_sale', {}), 'complete': not waiting,
                   'succeeded': sum(r.stage == 'published' for r in rows), 'failed': sum(r.stage in {'failed','cancelled'} for r in rows),
                   'awaiting_attention': sum(r.stage not in flash.TERMINAL for r in rows), 'skipped': sum(r.stage == 'skipped' for r in rows)}
        item.result = {**item.result, 'flash_sale': summary}
    listing_done = listing.TASK not in tasks or item.submission in listing.FINAL_SUBMISSIONS
    steps = run.frozen['config'].get('collection_steps')
    collect_done = all(s.collection_step_done(item, step) for step in steps) if steps else (
        'shop.collect' not in tasks or item.collection_status == 'committed')
    reports_done = not item.result.get('collect_reports') or (
        item.result.get('order_sync') and item.result.get('settlement_sync', {}).get('complete'))
    flash_done = not set(tasks)&{flash.TASK, flash.COLLECT_TASK} or item.result.get('flash_sale', {}).get('complete', False)
    listing_failed = listing.TASK in tasks and not listing.succeeded(item)
    optional_errors = any(c.quality.get('optional_errors') for c in db.scalars(select(MatrixCollection).where(MatrixCollection.item_id == item.id, MatrixCollection.status == 'committed'))) if 'shop.collect' in tasks else False
    completed_any = s.has_saved_result(item) if steps else (
        item.submission == 'confirmed' or item.collection_status == 'committed' or any(r.stage == 'published' for r in rows))
    if waiting or item.submission in {'request_sent', 'unknown'}:
        item.status = 'awaiting_attention'
    elif listing_done and collect_done and flash_done and reports_done:
        failures = listing_failed or flash.has_failures(db, item.id) or optional_errors
        item.status = ('partial_success' if completed_any else 'failed') if failures else 'succeeded'
        if rows and all(r.stage in {'cancelled', 'skipped'} for r in rows) and not completed_any: item.status = 'cancelled'
        item.error = None
    else:
        item.status = 'partial_success' if completed_any else 'failed'
    item.stage = item.status
    if not waiting and item.submission not in {'request_sent', 'unknown'}: s.release_guard(db, item)
    s.recompute(db, run)


def report(db, agent, identity, payload):
    check, item, run, row = authenticated(db, agent, identity, payload)
    outcome = payload.outcome
    if row:
        if outcome == 'completed':
            flash.confirm_successor(db, item, row, payload)
            remember(db, item, row, 'completed', 'system', check.actor_id)
            settle(db, item, run)
        elif outcome in {'not-executed', 'terminated'}:
            # 发布意图之后“没有查到”不是未执行证明；只允许保持已知安全阶段。
            if row.stage not in {'pending', 'prepared', 'failed', 'terminated'} or row.new_activity_id: s.fail('未知写操作不能由空查询结果判为未执行')
            if row.terminated and outcome == 'not-executed': s.fail('不能退回已终止步骤')
            if outcome == 'terminated': row.terminated, row.stage = True, 'terminated'
    else:
        # 普通上品仅相信已持久化的关联回执，不采信商品数量或客户端的无关联成功声明。
        if payload.listing_receipt:
            job = db.get(SupplyJob, item.supply_job_id)
            if not job or not payload.file_sha256 or job.output_sha256 != payload.file_sha256: s.fail('本机回执与原文件不一致')
            original_attempt = item.result.get('listing_intent_attempt_id', item.attempt_id)
            attempt = db.get(MatrixAttempt, original_attempt) if original_attempt else None
            if (not attempt or attempt.id != item.attempt_id or (payload.listing_attempt_id != attempt.id
                    and (payload.listing_attempt_id is not None or attempt.number != 1))):
                s.fail('本机回执与原执行尝试不一致')
            listing.apply_receipt(db, item, payload.listing_receipt, commit=False)
            outcome = 'checked' if item.submission in listing.FINAL_SUBMISSIONS else 'unknown'
            payload.message = '已恢复原文件的持久化平台回执' if outcome == 'checked' else '原平台回执仍有未知商品，请人工确认'
        if outcome == 'completed' and item.submission != 'confirmed' and item.collection_status != 'committed': s.fail('缺少已持久化的业务回执')
        if outcome == 'not-executed' and item.submission != 'not_started': s.fail('当前提交状态不能判为未执行')
        settle(db, item, run)
    check.status = 'completed'
    check.result = {'outcome': outcome, 'message': payload.message, 'local_collection': payload.local_collection, 'source': 'system'}
    check.expires_at = s.utcnow()+timedelta(minutes=5)
    check.revision = revision(db, item)
    s.event(db, item, 'attention.checked', {'check_id': check.id, 'renewal_id': check.renewal_id, **check.result})
    db.commit()
    return {'status': 'completed'}


def decide(db, actor, item_id, payload):
    s.guard(db, actor.company_id)
    item, run, row = target(db, actor, item_id, payload.renewal_id)
    require_idle(db, item)
    if payload.revision != revision(db, item): s.fail('任务状态已变化，请刷新后处理')
    info = context(db, actor, item, run, row)
    allowed = {a['action'] for a in info['actions'] + info['manual_actions']}
    if payload.action not in allowed:
        s.fail(info['continue_unavailable_reason'] if payload.action=='continue' and info['continue_unavailable_reason'] else '当前状态不支持此处理方式')
    action = payload.action
    check = db.get(Check, info['check_id']) if info['check_id'] else None
    local_collection = bool(check and check.result.get('local_collection'))
    invalidate(db, item)
    if row:
        if action in {'not-executed', 'terminated'} and row.stage in {'terminate_intent','copy_intent','draft_confirmed','publish_intent','created','unknown'}:
            item.result = {**item.result, 'attention_recovery': {**item.result.get('attention_recovery', {}), str(row.id): True}}
        if action == 'completed': row.stage, row.error = 'published', None
        elif action in {'not-executed', 'terminated'}:
            row.stage, row.terminated, row.error = ('pending', False, None) if action == 'not-executed' else ('terminated', True, None)
            # 这是人工声明，后续执行器必须再次读取平台，不能直接重放创建。
        elif action == 'end': row.stage, row.error = 'cancelled', None
        row.updated_at = s.utcnow()
        remember(db, item, row, action, 'manual', actor.id)
        settle(db, item, run)
    elif action == 'completed':
        listing.manual_confirmation(item, '')
        item.submission = 'confirmed'
        task = db.get(HubUploadTask, item.upload_task_id)
        task.status, task.stage, task.completed_at = 'completed', 'manually_confirmed', s.utcnow()
        task.claim_token = task.lease_expires_at = None
        task.resolved_by, task.resolved_at = actor.id, s.utcnow()
        hub.finish_attempt(db, task, 'completed')
        remember(db, item, None, action, 'manual', actor.id)
        settle(db, item, run)
    elif action == 'not-executed':
        item.submission = 'not_started'
        item.status, item.stage, item.error = 'failed', 'manually_not_submitted', None
        if item.result.get('listing_issue') == 'duplicate_file':
            item.result = {key: value for key, value in item.result.items() if key != 'listing_issue'}
        task = db.get(HubUploadTask, item.upload_task_id)
        task.status, task.stage = 'failed', 'manually_not_submitted'
        task.claim_token = task.lease_expires_at = None
        task.resolved_by, task.resolved_at = actor.id, s.utcnow()
        hub.finish_attempt(db, task, 'failed')
        remember(db, item, None, action, 'manual', actor.id)
        s.release_guard(db, item)
    tasks = run.frozen['config']['tasks']
    if action == 'continue': s.require_retry_device(item, run)
    if action == 'continue' and not row and listing.TASK in tasks and item.submission == 'not_started':
        listing.queue_retry(db, item, run, actor, listing.retry_revision(item))
    elif action == 'continue':
        if flash.has_unresolved(db, item.id) and any(r.stage in UNCONFIRMED_FLASH for r in flash.rows(db, item.id)): s.fail('请先处理同环境其他结果未知的活动')
        device = db.get(MatrixDevice, item.agent_id)
        executor = {'agent_version': device.version, 'plugin_version': device.update_state.get('plugin_version', 'builtin'),
                    'plugin_digest': device.update_state.get('plugin_digest', 'builtin')}
        flash_done = not set(tasks)&{flash.TASK, flash.COLLECT_TASK} or item.result.get('flash_sale', {}).get('complete', False)
        retransmit = (not run.frozen['config'].get('collection_steps') and local_collection and 'shop.collect' in tasks
            and item.collection_status != 'committed' and not row and flash_done
            and (listing.TASK not in tasks or item.submission in listing.FINAL_SUBMISSIONS))
        item.result = {**item.result, 'attention_resume': True, 'attention_executor': executor,
                       'attention_direct_resume': bool(row and flash.is_unstarted(item, row)), 'retransmit_only': retransmit}
        s.require_stable(device)
        item.status, item.stage, item.error = 'queued', 'queued', None
        run.completed_at = None
        s.release_guard(db, item)
    elif action == 'end' and not row:
        item.status, item.stage = 'cancelled', 'cancelled'
        if item.upload_task_id:
            task = db.get(HubUploadTask, item.upload_task_id)
            if task.status != 'completed':
                task.status, task.stage, task.completed_at = 'cancelled', 'cancelled', s.utcnow()
                task.claim_token = task.lease_expires_at = None
                hub.finish_attempt(db, task, 'cancelled')
        s.release_guard(db, item)
    s.audit(db, actor, 'attention.'+action, item.id, {'renewal_id': payload.renewal_id, 'source': 'manual', 'revision': payload.revision})
    if not row and action in {'continue', 'end'}: remember(db, item, None, action, 'manual', actor.id)
    s.recompute(db, run)
    db.commit()
    return context(db, actor, item, run, row)
