"""秒杀续期台账及手动选择、临期执行规则。"""
import re
from datetime import timedelta, timezone
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import and_, case, select, func, or_, update
from sqlalchemy.orm import aliased
from .models import MatrixDevice, MatrixFlashActivity as Activity, MatrixFlashRenewal as Renewal, MatrixFlashSnapshot as Snapshot, MatrixItem, MatrixRun, MatrixEnvironment, MatrixAttempt, MatrixShop
from ..models import User
from . import service as s, permissions

TASK = "promotion.flash_sale.renew"
COLLECT_TASK = "promotion.flash_sale.collect"
TERMINAL = {"published", "failed", "skipped", "cancelled"}
ACTIVE_FOR_RENEWAL = {"scheduled", "ongoing"}
ENDED_FOR_RENEWAL = {"expired", "terminated"}
NUMBERED_SUFFIX = re.compile(r'\[HT-([0-9]+)\]$')
TRANSITIONS = {
    "pending": {"prepared", "terminate_intent", "copy_intent", "skipped", "failed"},
    "prepared": {"terminate_intent", "publish_intent", "skipped", "failed"},
    "terminate_intent": {"terminated", "unknown", "failed"},
    "terminated": {"prepared", "copy_intent", "publish_intent", "unknown", "failed"},
    "copy_intent": {"draft_confirmed", "unknown"},
    "draft_confirmed": {"publish_intent", "unknown"},
    "publish_intent": {"created", "published", "unknown", "failed"},
    "created": {"published", "unknown"},
}


def utc(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value else None


def is_unstarted(item, row):
    return (row.stage == 'pending' and not row.terminated and not row.new_activity_id
        and row.starts_at is None and row.ends_at is None
        and not item.result.get('attention_recovery', {}).get(str(row.id)))


def view(db, row):
    activity = db.get(Activity, row.activity_id)
    item = db.get(MatrixItem, row.item_id)
    preparation=item.result.get('flash_sale',{}).get('preparations',{}).get(str(row.id))
    return {"id": row.id, "activity_id": row.activity_id, "external_id": activity.external_id,
        "name": activity.name, "environment_id": activity.environment_id, "original_ends_at":s.instant(activity.ends_at), "stage": row.stage,
        "new_activity_id": row.new_activity_id, "starts_at": s.instant(row.starts_at), "ends_at": s.instant(row.ends_at),
        "terminated": row.terminated, "unstarted": is_unstarted(item, row),
        "recovery_requires_match": bool(item.result.get("attention_recovery", {}).get(str(row.id))), "evidence": row.evidence, "error": row.error, "item_id": row.item_id, "preparation":preparation}


def review_view(db, row):
    """手选已取消活动时按新请求复核原活动，旧台账直到复核通过才移交。"""
    record = view(db, row)
    if row.stage != 'cancelled':
        return record
    # 旧草稿、准备数据和终止标记不属于本次执行，但仍需校验复核期间旧记录未变化。
    return {**record, 'stage': 'pending', 'previous_stage': 'cancelled',
            'previous_digest': s.digest(jsonable_encoder(record)),
            'new_activity_id': None, 'starts_at': None, 'ends_at': None, 'preparation': None,
            'terminated': False, 'recovery_requires_match': False, 'unstarted': True,
            'evidence': '', 'error': None}


def rows(db, item_id, *, lock=False):
    query = select(Renewal).where(Renewal.item_id == item_id).order_by(Renewal.id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(query))


def result_row(row, activity, item_status, summary, observed_name=None):
    status = {'published': 'succeeded', 'failed': 'failed', 'skipped': 'skipped', 'cancelled': 'cancelled'}.get(row.stage)
    if status is None:
        needs_review = row.stage == 'unknown' or (item_status == 'awaiting_attention' and row.stage not in {'pending', 'prepared'})
        status = 'awaiting_attention' if needs_review else 'pending'
    # 已核对发布的准备名称反映本次实际创建，旧记录可用同店铺已同步的后继活动补齐。
    prepared_name = (summary.get('preparations', {}).get(str(row.id)) or {}).get('promotion_name')
    return {
        'activity_id': activity.id, 'external_id': activity.external_id, 'name': activity.name,
        'status': status, 'stage': row.stage, 'terminated': row.terminated,
        'new_activity_id': row.new_activity_id, 'new_activity_name': prepared_name or observed_name,
        'starts_at': s.instant(row.starts_at), 'ends_at': s.instant(row.ends_at),
        'reason': row.error or (row.evidence if status != 'succeeded' else None),
    }


def remember_transferred_result(previous, row, activity, next_run_id):
    summary = previous.result.get('flash_sale', {})
    outcome = jsonable_encoder(result_row(row, activity, previous.status, summary))
    if outcome['status'] in {'pending', 'awaiting_attention'}:
        outcome['status'] = 'skipped'
    outcome['continued_run_id'] = next_run_id
    previous.result = {**previous.result, 'flash_sale': {**summary, 'transferred_results': {
        **summary.get('transferred_results', {}), str(row.id): outcome,
    }}}


def add_run_results(db, detail, company_id, environment_query=None, *, include_attention=False):
    if TASK not in detail['tasks'] or not detail['items']:
        return detail
    items = detail['items']
    if environment_query is not None:
        allowed = set(db.scalars(environment_query.where(MatrixEnvironment.id.in_({item['environment_id'] for item in items}))))
        items = [item for item in items if item['environment_id'] in allowed]
    if not items:
        return detail

    summaries = {item['id']: item['result'].get('flash_sale', {}) for item in items}
    previous_activity_ids = {outcome['activity_id'] for summary in summaries.values()
                             for outcome in summary.get('selection_skipped', []) if outcome['stage'] == 'published'}
    unnamed_ids = {outcome['activity_id'] for summary in summaries.values()
                   for outcome in summary.get('blocked', []) if not outcome.get('name')}
    activity_names = dict(db.execute(select(Activity.id, Activity.name).where(
        Activity.company_id == company_id, Activity.id.in_(unnamed_ids),
    )).all()) if unnamed_ids else {}
    successor = aliased(Activity)
    query = select(Renewal, Activity, successor.name).join(Activity, and_(
        Activity.id == Renewal.activity_id, Activity.company_id == Renewal.company_id,
    )).outerjoin(successor, and_(
        successor.company_id == Activity.company_id, successor.environment_id == Activity.environment_id,
        successor.shop_type == Activity.shop_type, successor.external_id == Renewal.new_activity_id,
    )).where(Renewal.company_id == company_id, or_(
        Renewal.item_id.in_(summaries), and_(Renewal.activity_id.in_(previous_activity_ids), Renewal.stage == 'published'),
    )).order_by(Renewal.id)
    records = db.execute(query).all()
    previous_item_ids = {row.item_id for row, _, _ in records if row.item_id not in summaries}
    if previous_item_ids:
        for item_id, summary in db.execute(select(MatrixItem.id, MatrixItem.result['flash_sale']).where(
            MatrixItem.company_id == company_id, MatrixItem.id.in_(previous_item_ids),
        )):
            summaries[item_id] = summary or {}

    results = {item['id']: {} for item in items}
    item_statuses = {item['id']: item['status'] for item in items}
    attention_renewals = {item['id']: [] for item in items} if include_attention else {}
    published = {}
    for row, activity, name in records:
        outcome = result_row(row, activity, item_statuses.get(row.item_id), summaries.get(row.item_id, {}), name)
        if row.item_id in results:
            results[row.item_id][activity.id] = outcome
        if row.item_id in attention_renewals and row.stage not in {'published', 'cancelled', 'skipped'}:
            attention_renewals[row.item_id].append({'id': row.id, 'name': activity.name, 'external_id': activity.external_id})
        if row.stage == 'published':
            published[activity.id] = outcome

    for item in items:
        summary = summaries[item['id']]
        outcomes = results[item['id']]
        for saved in summary.get('transferred_results', {}).values():
            outcomes.setdefault(saved['activity_id'], saved)
        for field, status in (('selection_skipped', 'skipped'), ('blocked', 'awaiting_attention')):
            for saved in summary.get(field, []):
                activity_id = saved['activity_id']
                if activity_id in outcomes:
                    continue
                if saved['stage'] == 'published':
                    existing = published.get(activity_id, {})
                    outcomes[activity_id] = {**existing, **saved, 'status': 'already_renewed',
                                             'new_activity_id': saved.get('new_activity_id') or existing.get('new_activity_id')}
                else:
                    outcomes[activity_id] = {**saved, 'status': status, 'name': saved.get('name') or activity_names.get(activity_id)}
        item['flash_sale_results'] = list(outcomes.values())
        if include_attention:
            item['attention_renewals'] = attention_renewals[item['id']]
    return detail


def renewal_number(db, activity):
    """追溯同店铺已发布的活动 ID，并保留平台名称中已有的续期序号。"""
    published = select(Activity.external_id).join(Renewal, Renewal.activity_id == Activity.id).where(
        Activity.company_id == activity.company_id, Renewal.company_id == activity.company_id,
        Activity.environment_id == activity.environment_id, Activity.shop_type == activity.shop_type,
        Renewal.stage == 'published')
    seen = {activity.external_id}
    external = activity.external_id
    while ancestors := list(db.scalars(published.where(Renewal.new_activity_id == external).limit(2))):
        if len(ancestors) != 1 or ancestors[0] in seen:
            s.fail('原活动关联的 ERP 续期记录有冲突，请核对后重试')
        external = ancestors[0]
        seen.add(external)
    suffix = NUMBERED_SUFFIX.search(activity.name)
    return max(len(seen), int(suffix.group(1)) + 1) if suffix else len(seen)


def has_unresolved(db, item_id):
    return any(r.stage not in TERMINAL for r in rows(db, item_id))


def pending_lock_item_id(db, environment, *, excluding, preferred=None, read_only=False):
    # 复核过程中旧台账可能已确认或转交，按当前未完成台账恢复锁。
    db.flush()
    query = (
        select(MatrixItem.id)
        .join(MatrixEnvironment, MatrixEnvironment.id == MatrixItem.environment_id)
        .join(Renewal, Renewal.item_id == MatrixItem.id)
        .where(
            MatrixEnvironment.company_id == environment.company_id,
            MatrixEnvironment.container_code == environment.container_code,
            MatrixItem.company_id == environment.company_id,
            MatrixItem.id != excluding,
            MatrixItem.status == "awaiting_attention",
            Renewal.company_id == environment.company_id,
            Renewal.stage.not_in(TERMINAL),
        )
    )
    if preferred is not None:
        query = query.order_by((MatrixItem.id == preferred).desc())
    query = query.order_by(MatrixItem.id.desc()).limit(1)
    return db.scalar(query if read_only else query.with_for_update())


def has_failures(db, item_id):
    return bool(db.get(MatrixItem,item_id).result.get('flash_sale',{}).get('blocked')) or any(r.stage in {"failed", "cancelled"} for r in rows(db, item_id))


def can_reassign(db,renewal,item,run,now):
    if renewal.stage not in {'pending','prepared','failed','skipped'} or renewal.terminated or renewal.new_activity_id:return False
    old_item=db.get(MatrixItem,renewal.item_id)
    old_run=db.get(MatrixRun,old_item.run_id) if old_item else None
    ended={'succeeded','failed','cancelled','partial_success'}
    return bool(old_item and old_run and old_item.company_id==item.company_id and old_item.environment_id==item.environment_id
        and old_item.status in ended and old_run.status in ended
        and old_run.owner_id==run.owner_id and old_item.agent_id==item.agent_id
        and not db.scalar(select(MatrixAttempt.id).where(MatrixAttempt.item_id==old_item.id,
            MatrixAttempt.status=='running',MatrixAttempt.lease_until>now)))


def previous_flash_item(db, previous_id, item, run):
    previous = db.get(MatrixItem, previous_id)
    if not previous or (previous.company_id, previous.environment_id, previous.shop_type) != (item.company_id, item.environment_id, item.shop_type):
        return None
    old_run = db.get(MatrixRun, previous.run_id)
    if not old_run or old_run.owner_id != run.owner_id or previous.status in {'queued', 'running'}:
        return None
    if db.scalar(select(MatrixAttempt.id).where(MatrixAttempt.item_id == previous.id,
            MatrixAttempt.status == 'running', MatrixAttempt.lease_until > s.utcnow())):
        return None
    return previous, old_run


def can_take_flash_lock(db, previous_id, item, run):
    if not run.frozen['config'].get('manual_flash_recheck'):
        return False
    previous = previous_flash_item(db, previous_id, item, run)
    # 运行中租约与上品等组合任务的待核对锁仍由原流程持有。
    return bool(previous and previous[0].status == 'awaiting_attention' and previous[1].frozen['config']['tasks'] == [TASK])


def checked(db, agent, item_id, payload, writing=False):
    item, attempt, run = s.checked_attempt(db, agent, item_id, payload)
    if not {TASK,COLLECT_TASK}&set(run.frozen["config"]["tasks"]): s.fail("运行未包含秒杀活动任务", 403)
    if item.shop_type == 'local':
        shop = db.get(MatrixShop, item.shop_id) if item.shop_id else None
        if not shop or shop.shop_type != 'local' or not shop.verified_seller_id:
            s.fail('请先确认本次秒杀任务的马来西亚本土店身份')
    s.enabled(db, agent.company_id)
    permissions.require_tasks(db, db.get(User, run.owner_id), [TASK])
    if writing and run.stop_requested: s.fail("运行已请求停止，禁止开始新的平台写操作")
    return item, attempt, run


def eligible(activity, config, now):
    selected = config.get("selected_flash_ids")
    if selected is not None:
        if activity.id not in selected:
            return False
        if config.get("manual_flash_selection"):
            if activity.status in ACTIVE_FOR_RENEWAL:
                return now < activity.ends_at
            if activity.status == "terminated":
                return True
        return activity.status == "expired" and activity.ends_at <= now
    return activity.status=="ongoing" and now < activity.ends_at <= now+timedelta(hours=config.get("flash_sale", {}).get("threshold_hours",24))


def scan(db, agent, item_id, payload, *, refresh_only=False):
    item, attempt, run = checked(db, agent, item_id, payload, writing=True)
    now = s.utcnow()
    records, blocked, skipped, reviews = [], [], [], []
    read_only=TASK not in run.frozen["config"]["tasks"]
    selected=run.frozen['config'].get('selected_flash_ids')
    manual_review=bool(run.frozen['config'].get('manual_flash_recheck'))
    shop_type = s.frozen_target(run, item).get('shop_type', 'cross_border')
    scope = (Activity.company_id==agent.company_id, Activity.environment_id==item.environment_id, Activity.shop_type==shop_type)
    if refresh_only:
        if read_only or not item.result.get('flash_sale', {}).get('complete'):
            s.fail('仅允许已完成续期的任务刷新活动')
        if payload.scope != 'all':
            s.fail('续期后同步必须提交完整快照', 422)
        # 平台列表可能落后于发布回执，不能把刚核验的新活动标为消失。
        published = {r.new_activity_id for r in rows(db, item.id) if r.stage == 'published' and r.new_activity_id}
        if not published.issubset({a.external_id for a in payload.activities}):
            s.fail('平台列表尚未返回全部新活动，请稍后同步')
    if read_only and payload.scope!='all':s.fail('独立活动同步必须提交完整快照',422)
    if payload.scope=='ongoing' and (selected is not None or any(a.status!='ongoing' for a in payload.activities)):
        s.fail('进行中查询与运行范围不符',422)
    if payload.scope=='selected':
        if selected is None:s.fail('运行没有已选择活动',422)
        allowed=set(db.scalars(select(Activity.external_id).where(*scope, Activity.id.in_(selected))))
        observed_ids={a.external_id for a in payload.activities}
        if not observed_ids.union(payload.lookup_errors) <= allowed or observed_ids.intersection(payload.lookup_errors):
            s.fail('提交了选择范围外或重复的活动结果',422)
    elif payload.lookup_errors:
        s.fail('只有所选活动可以提交逐条查询结果',422)
    # 局部查询只更新返回记录；只有全量快照可使未出现的历史记录失效。
    if payload.scope=='all':
        db.execute(update(Activity).where(*scope).values(present=False))
    for observed in payload.activities:
        activity = db.scalar(select(Activity).where(*scope, Activity.external_id==observed.external_id))
        if not activity:
            activity = Activity(company_id=agent.company_id, environment_id=item.environment_id, external_id=observed.external_id, shop_type=shop_type)
            db.add(activity)
        activity.present=True
        if observed.starts_at is not None:activity.starts_at=utc(observed.starts_at)
        activity.name, activity.status, activity.ends_at = observed.name, observed.status, utc(observed.ends_at)
        activity.observed_at, activity.source_item_id = now, item.id
        if refresh_only:
            continue
        db.flush()
        renewal = db.scalar(select(Renewal).where(Renewal.activity_id==activity.id))
        if manual_review and renewal and renewal.item_id!=item.id and activity.id in selected:
            previous = previous_flash_item(db, renewal.item_id, item, run)
            outcome = {'activity_id':activity.id, 'external_id':activity.external_id, 'name':activity.name}
            if renewal.stage == 'published':
                skipped.append({**outcome, 'stage':'published', 'new_activity_id':renewal.new_activity_id,
                    'reason':'已有完成的续期记录'})
                s.event(db,item,'flash.skipped',{'stage':'flash_skipped','message':f'{activity.name}：已有完成的续期记录'})
            elif previous:
                reviews.append(review_view(db, renewal))
            else:
                blocked.append({**outcome, 'stage':'unknown', 'reason':f'{activity.name}：原续期仍在处理或不可接续，请核对原运行'})
            continue
        if not read_only and eligible(activity, run.frozen["config"], now):
            if not renewal:
                renewal = Renewal(company_id=agent.company_id, activity_id=activity.id, item_id=item.id, stage="pending")
                db.add(renewal); db.flush()
            if renewal.item_id!=item.id and can_reassign(db,renewal,item,run,now):
                old_item=db.get(MatrixItem,renewal.item_id)
                remember_transferred_result(old_item, renewal, activity, item.run_id)
                detail={'stage':'flash_scan','renewal_id':renewal.id,'old_run_id':old_item.run_id,'new_run_id':item.run_id,
                    'message':f'{activity.name}：从已结束的运行 #{old_item.run_id} 接续已确认未执行的活动，本次仍需重新核对平台状态'}
                s.event(db,old_item,'flash.reassigned',detail)
                s.event(db,item,'flash.reassigned',detail)
                renewal.item_id,renewal.stage,renewal.error=item.id,"pending",None
            elif renewal.item_id==item.id and renewal.stage in {'failed','skipped'} and not renewal.terminated:
                renewal.stage,renewal.error='pending',None
            if renewal.item_id==item.id: records.append(renewal)
            elif renewal.stage!='published':
                old_item=db.get(MatrixItem,renewal.item_id)
                reason=f'{activity.name}被原运行 #{old_item.run_id} 的续期记录阻挡（阶段：{renewal.stage}），请在原运行核对或恢复'
                blocked.append({'activity_id':activity.id,'external_id':activity.external_id,'name':activity.name,'renewal_id':renewal.id,
                    'run_id':old_item.run_id,'stage':renewal.stage,'reason':reason})
                s.event(db,item,'flash.blocked',{'stage':'flash_attention','renewal_id':renewal.id,'message':reason})
    if payload.scope=='all':
        snapshot=db.scalar(select(Snapshot).where(Snapshot.company_id==agent.company_id,Snapshot.environment_id==item.environment_id,Snapshot.shop_type==shop_type))
        if not snapshot:
            snapshot=Snapshot(company_id=agent.company_id,environment_id=item.environment_id,shop_type=shop_type)
            db.add(snapshot)
        snapshot.observed_at,snapshot.source_item_id,snapshot.activity_count=now,item.id,len(payload.activities)
        if refresh_only:
            db.flush()
            reconcile_manual_links(db, item, payload.activities)
            s.event(db,item,"flash.refresh",{"stage":"flash_scan","message":f"续期后已同步全店秒杀活动 {len(payload.activities)} 个"})
            db.commit()
            return {"activity_count":len(payload.activities)}
    # 重试不能丢掉旧记录；失联前的意图仍需只读核对。
    for renewal in rows(db,item.id):
        if renewal not in records: records.append(renewal)
    ids = [r.id for r in records]
    if selected is not None:
        observed={a.external_id for a in payload.activities}
        handled={r.activity_id for r in records} | {r['activity_id'] for r in (*reviews, *blocked, *skipped)}
        for activity in db.scalars(select(Activity).where(*scope, Activity.id.in_(selected))):
            if activity.id not in handled:
                lookup_error = payload.lookup_errors.get(activity.external_id)
                if lookup_error or manual_review and activity.external_id in observed and activity.status == 'unknown':
                    reason=f"{activity.name}：{lookup_error or '无法确认平台当前活动状态'}"
                    blocked.append({'activity_id':activity.id,'external_id':activity.external_id,'name':activity.name,'stage':'unknown','reason':reason})
                    s.event(db,item,'flash.blocked',{'stage':'flash_attention','message':reason})
                    continue
                reason="活动已处理、状态变化或已有续期过程，未重复创建"
                if activity.external_id not in observed:
                    activity.status="unknown"
                    reason="完整活动列表未找到所选活动，未执行续期"
                skipped.append({"activity_id":activity.id,"external_id":activity.external_id,"name":activity.name,"stage":"skipped","reason":reason})
                s.event(db,item,"flash.skipped",{"stage":"flash_skipped","message":f"{activity.name}：{reason}"})
    item.result = {**item.result, "flash_sale": {**item.result.get('flash_sale',{}),"scan_complete":True, "scan_scope":payload.scope, "complete":False, "renewal_ids":ids,'blocked':blocked,
        "observed_at":now.isoformat()+"Z","selection_skipped":skipped,
        'pending_reviews':{str(r['id']):s.digest(jsonable_encoder(r)) for r in reviews},'review_results':{}}}
    if payload.scope == 'all':
        reconcile_manual_links(db, item, payload.activities)
        db.flush()
    s.event(db,item,"flash.scan",{"stage":"flash_scan","scope":payload.scope,"message":f"{'完整同步' if payload.scope=='all' else '局部查询'}商家秒杀活动 {len(payload.activities)} 个，可处理 {len(records)} 个，受阻 {len(blocked)} 个"})
    renewals = []
    for row in records:
        record = view(db, row)
        if row.stage in {'pending', 'terminated'} and not record['preparation']:
            record['renewal_number'] = renewal_number(db, db.get(Activity, row.activity_id))
        renewals.append(record)
    db.commit()
    return {"renewals":renewals,'blocked':blocked,'reviews':reviews}


def record_published_activity(db, item, row, source):
    preparation = item.result.get('flash_sale', {}).get('preparations', {}).get(str(row.id)) or {}
    name = preparation.get('promotion_name')
    if not name or not row.new_activity_id or not row.starts_at or not row.ends_at:
        return
    existing = db.scalar(select(Activity.id).where(
        Activity.company_id == source.company_id, Activity.environment_id == source.environment_id,
        Activity.shop_type == source.shop_type, Activity.external_id == row.new_activity_id,
    ))
    # 同店铺已有的平台采集记录保留其名称、状态、时间及可见性。
    if existing is not None:
        return
    db.add(Activity(
        company_id=source.company_id, environment_id=source.environment_id, shop_type=source.shop_type,
        external_id=row.new_activity_id, name=name, source_item_id=item.id, present=True,
        starts_at=row.starts_at, ends_at=row.ends_at, observed_at=row.updated_at,
        status='scheduled' if row.updated_at < row.starts_at else 'ongoing',
    ))


def confirm_successor(db, item, row, payload):
    activity = db.get(Activity, row.activity_id)
    start, end = utc(payload.starts_at), utc(payload.ends_at)
    new_id = payload.new_activity_id
    if not new_id or new_id == activity.external_id or not start or not end or end-start != timedelta(hours=72):
        s.fail('检查回报缺少唯一活动或有效的72小时窗口', 422)
    if (row.new_activity_id and row.new_activity_id != new_id or row.starts_at and row.starts_at != start
            or row.ends_at and row.ends_at != end):
        s.fail('检查结果与已保存活动不一致')
    scope = select(Activity.id).where(Activity.company_id == row.company_id, Activity.environment_id == activity.environment_id,
                                      Activity.shop_type == activity.shop_type)
    if db.scalar(select(Renewal.id).where(Renewal.company_id == row.company_id, Renewal.id != row.id,
            Renewal.new_activity_id == new_id, Renewal.activity_id.in_(scope))):
        s.fail('活动已关联其他续期')
    row.new_activity_id, row.starts_at, row.ends_at = new_id, start, end
    row.stage, row.error, row.evidence, row.updated_at = 'published', None, payload.message, s.utcnow()
    record_published_activity(db, item, row, activity)


def adopt_reviewed_renewal(db, row, item, summary, previous, old_run, outcome):
    from . import attention
    old = view(db, row)
    remember_transferred_result(previous, row, db.get(Activity, row.activity_id), item.run_id)
    if row.stage == 'cancelled':
        row.new_activity_id = None
        row.evidence = ''
    row.item_id = item.id
    row.stage = 'terminated' if outcome == 'terminated' else 'pending'
    row.terminated = outcome == 'terminated'
    row.starts_at = row.ends_at = None
    row.error = None
    row.updated_at = s.utcnow()
    summary['renewal_ids'] = [*summary['renewal_ids'], row.id]
    if old['stage'] != 'cancelled' and row.terminated and old['preparation']:
        summary['preparations'] = {**summary.get('preparations', {}), str(row.id): old['preparation']}
    detail = {'stage':'flash_scan', 'renewal_id':row.id, 'old_run_id':old_run.id, 'new_run_id':item.run_id,
              'message':f"{old['name']}：平台复核后在运行 #{item.run_id} 接续原续期记录"}
    s.event(db, previous, 'flash.reassigned', detail)
    s.event(db, item, 'flash.reassigned', detail)
    attention.invalidate(db, previous)
    if previous.status == 'awaiting_attention':
        db.flush()
        if not rows(db, previous.id):
            previous.result = {**previous.result, 'flash_sale':{**previous.result.get('flash_sale', {}), 'complete':True, 'awaiting_attention':0}}
            if old_run.frozen['config']['tasks'] == [TASK]:
                previous.status = previous.stage = 'cancelled'
                previous.error = detail['message']
                s.recompute(db, old_run)
                return
        attention.settle(db, previous, old_run)


def review(db, agent, item_id, renewal_id, payload):
    from . import attention
    item, _, run = checked(db, agent, item_id, payload, writing=True)
    if not run.frozen['config'].get('manual_flash_recheck'):
        s.fail('本次运行没有安排所选活动复核', 403)
    summary = dict(item.result.get('flash_sale', {}))
    key = str(renewal_id)
    version = summary.get('pending_reviews', {}).get(key)
    previous_result = summary.get('review_results', {}).get(key)
    if not version and previous_result is None:
        s.fail('活动不在本次复核范围', 404)
    row = s.owned(db, Renewal, renewal_id, agent)
    activity = db.get(Activity, row.activity_id)
    if previous_result is not None:
        if previous_result != payload.model_dump(mode='json', exclude={'claim_token','fencing'}):
            s.fail('重复复核内容不一致')
        if row.item_id != item.id:
            return {'renewal':None}
    else:
        previous = previous_flash_item(db, row.item_id, item, run)
        old = review_view(db, row)
        outcome, reason = payload.outcome, payload.message
        result = {'activity_id':activity.id, 'external_id':activity.external_id, 'name':activity.name, 'renewal_id':row.id}
        if previous:
            result['run_id'] = previous[1].id
        if not previous or s.digest(jsonable_encoder(old)) != version:
            outcome, reason = 'unknown', '原续期记录已变化，请重新复核'
        elif outcome == 'completed':
            try:
                if not old['preparation']:
                    s.fail('缺少原创建配置，无法确认新活动')
                confirm_successor(db, previous[0], row, payload)
            except HTTPException as exc:
                outcome, reason = 'unknown', str(exc.detail)
            else:
                attention.invalidate(db, previous[0])
                attention.remember(db, previous[0], row, 'completed', 'system', run.owner_id)
                attention.settle(db, *previous)
                summary['selection_skipped'] = [*summary['selection_skipped'],
                    {**result, 'stage':'published', 'new_activity_id':row.new_activity_id, 'reason':reason}]
        elif outcome in {'not-executed','terminated'}:
            if (old['stage'] not in {'pending','prepared','failed','skipped','terminated'} or old['new_activity_id']
                    or old['recovery_requires_match'] or old['terminated'] and outcome != 'terminated'
                    or outcome == 'terminated' and activity.status not in ENDED_FOR_RENEWAL):
                outcome, reason = 'unknown', '上一轮平台操作结果仍待确认'
            elif eligible(activity, run.frozen['config'], s.utcnow()):
                adopt_reviewed_renewal(db, row, item, summary, *previous, outcome)
            else:
                summary['selection_skipped'] = [*summary['selection_skipped'],
                    {**result, 'stage':'skipped', 'reason':'平台最新状态不满足续期条件'}]
        if outcome == 'unknown':
            summary['blocked'] = [*summary['blocked'], {**result, 'stage':'unknown', 'reason':f'{activity.name}：{reason}'}]
        summary['pending_reviews'] = {rid: rev for rid, rev in summary['pending_reviews'].items() if rid != key}
        summary['review_results'] = {**summary.get('review_results', {}), key:payload.model_dump(mode='json', exclude={'claim_token','fencing'})}
        item.result = {**item.result, 'flash_sale':summary}
        s.event(db, item, 'flash.reviewed', {'stage':'flash_scan', 'renewal_id':row.id, 'message':f'{activity.name}：{reason}'})
    record = view(db, row) if row.item_id == item.id else None
    if record and not record['preparation']:
        record['renewal_number'] = renewal_number(db, activity)
    db.commit()
    return {'renewal':record}


def step(db, agent, item_id, renewal_id, payload):
    intent = payload.stage.endswith("_intent")
    item, attempt, run = checked(db, agent, item_id, payload, writing=intent)
    if TASK not in run.frozen["config"]["tasks"]:s.fail("只读同步任务不能操作续期台账",403)
    row = s.owned(db,Renewal,renewal_id,agent)
    if row.item_id!=item.id: s.fail("活动不属于当前执行项",404)
    activity = db.get(Activity,row.activity_id)
    preparation=item.result.get('flash_sale',{}).get('preparations',{}).get(str(row.id))
    if payload.preparation is not None and payload.stage!='prepared':s.fail('只有准备阶段可提交创建准备数据',422)
    # 相同状态仅允许完全相同的重传。
    if row.stage==payload.stage:
        if payload.preparation is not None and payload.preparation!=preparation:s.fail('已保存的创建准备数据不可替换')
        if (payload.new_activity_id and payload.new_activity_id!=row.new_activity_id
                or payload.starts_at and utc(payload.starts_at)!=row.starts_at
                or payload.ends_at and utc(payload.ends_at)!=row.ends_at): s.fail("重复回执内容不一致")
        if payload.error:
            row.error,row.updated_at=payload.error,s.utcnow()
            s.event(db,item,"flash.error",{"stage":"flash_attention","renewal_id":row.id,"message":payload.error})
            db.commit()
        return view(db,row)
    if payload.stage not in TRANSITIONS.get(row.stage,set()): s.fail("续期阶段不允许此转换")
    if row.stage in {"pending","prepared"} and intent and not row.terminated:
        if not eligible(activity,run.frozen["config"],s.utcnow()): s.fail("活动状态已变化，不能开始续期")
        if payload.stage=="terminate_intent" and activity.status not in ACTIVE_FOR_RENEWAL: s.fail("已结束或已终止活动无需终止")
        if payload.stage in {"copy_intent","publish_intent"} and activity.status not in ENDED_FOR_RENEWAL: s.fail("未开始或进行中的活动必须先终止")
    if payload.stage=='prepared':
        if not payload.preparation:s.fail('缺少可核对的创建准备数据',422)
        if preparation and preparation!=payload.preparation:s.fail('已保存的创建准备数据不可替换')
        if not preparation:
            name = payload.preparation['promotion_name']
            if not name.endswith(f'[HT-R{row.id}]') and not name.endswith(f'[HT-{renewal_number(db, activity)}]'):
                s.fail('创建准备数据的续期编号不一致',422)
        item.result={**item.result,'flash_sale':{**item.result.get('flash_sale',{}),'preparations':{
            **item.result.get('flash_sale',{}).get('preparations',{}),str(row.id):payload.preparation}}}
        preparation=payload.preparation
    if payload.stage=='publish_intent' and row.stage in {'prepared','terminated'} and not preparation:s.fail('尚未保存创建准备数据')
    if payload.stage=='failed' and row.stage.endswith('_intent'):
        if payload.request_outcome not in {'not_sent','rejected'} or not payload.error:s.fail('请求结果不确定，必须先核对平台')
    if payload.stage in {"draft_confirmed","created","published"} or payload.stage=='publish_intent' and not preparation or payload.stage=='unknown' and payload.new_activity_id:
        new_id = payload.new_activity_id or row.new_activity_id
        if not new_id or new_id==activity.external_id: s.fail("缺少可核对的新活动ID")
        if row.new_activity_id and new_id!=row.new_activity_id:s.fail('已返回的新活动ID不可替换')
        conflict = db.scalar(select(Renewal.id).where(Renewal.company_id==row.company_id, Renewal.id!=row.id,
            Renewal.new_activity_id==new_id, Renewal.activity_id.in_(select(Activity.id).where(Activity.environment_id==activity.environment_id, Activity.shop_type==activity.shop_type))))
        if conflict: s.fail("新活动已关联其他续期过程")
        row.new_activity_id = new_id
    if payload.stage=="publish_intent":
        start,end=utc(payload.starts_at),utc(payload.ends_at)
        if not start or not end or start<=s.utcnow() or end-start!=timedelta(hours=72): s.fail("新活动必须从未来有效时间开始并持续72小时",422)
        row.starts_at,row.ends_at=start,end
    if payload.stage=="published":
        if not payload.evidence or utc(payload.starts_at)!=row.starts_at or utc(payload.ends_at)!=row.ends_at:
            s.fail("发布回执缺少明确凭据或时间不匹配",422)
    row.stage,row.evidence,row.error,row.updated_at=payload.stage,payload.evidence,payload.error,s.utcnow()
    if row.stage=="terminated":
        row.terminated=True
        activity.status='terminated'
    if row.stage == 'published':
        record_published_activity(db, item, row, activity)
    s.event(db,item,"flash.step",{"stage":"flash_"+row.stage,"renewal_id":row.id,"message":payload.error or f"{activity.name}：{row.stage}"})
    db.commit()
    return view(db,row)


def complete(db,agent,item_id,payload):
    item,attempt,run=checked(db,agent,item_id,payload)
    summary=item.result.get("flash_sale",{})
    if not summary.get("scan_complete") or summary.get('pending_reviews'):s.fail("尚未完成活动范围查询及复核")
    values=rows(db,item_id)
    summary={**summary,"complete":not has_unresolved(db,item_id),'blocked_count':len(summary.get('blocked',[])),"succeeded":sum(r.stage=="published" for r in values),
        "failed":sum(r.stage in {"failed","cancelled"} for r in values),"awaiting_attention":sum(r.stage not in TERMINAL for r in values),
        "skipped":sum(r.stage=="skipped" for r in values)+len(summary.get("selection_skipped",[]))}
    item.result={**item.result,"flash_sale":summary}
    db.commit()
    return summary


def activity_query(db,actor):
    return select(Activity).where(Activity.company_id==actor.company_id,
        Activity.environment_id.in_(s.accessible_ids(db,actor)))


def renewal_candidate_query(db,actor):
    blocked = select(Renewal.activity_id).where(
        Renewal.stage != "cancelled",
        or_(Renewal.stage.not_in(["failed", "skipped"]), Renewal.terminated.is_(True),
            Renewal.new_activity_id.is_not(None)))
    busy_runs=select(MatrixItem.run_id).where(MatrixItem.company_id==actor.company_id,MatrixItem.status.in_(["queued","running"]))
    busy_batches=select(MatrixRun.frozen["batch_key"].as_string()).where(MatrixRun.company_id==actor.company_id,
        MatrixRun.id.in_(busy_runs),MatrixRun.frozen["batch_key"].as_string().is_not(None))
    return activity_query(db,actor).join(MatrixEnvironment,MatrixEnvironment.id==Activity.environment_id).join(
        MatrixItem,MatrixItem.id==Activity.source_item_id).join(MatrixRun,MatrixRun.id==MatrixItem.run_id).where(
        Activity.shop_type==MatrixEnvironment.shop_type,Activity.present.is_(True),
        Activity.id.not_in(blocked),MatrixItem.run_id.not_in(busy_runs),
        or_(MatrixRun.frozen["batch_key"].as_string().is_(None),MatrixRun.frozen["batch_key"].as_string().not_in(busy_batches)))


def activity_view(db,a,status,can_renew=False,renewal=None,successor_name=None):
    env=db.get(MatrixEnvironment,a.environment_id)
    renewal_data = view(db, renewal) if renewal else None
    if renewal_data and (renewal.new_activity_id or renewal.stage == 'published'):
        preparation = renewal_data['preparation'] or {}
        renewal_data['new_activity_name'] = preparation.get('promotion_name') or successor_name
    return {"id":a.id,"environment_id":a.environment_id,"environment_name":env.name,"container_code":env.container_code,
        "name":a.name,"external_id":a.external_id,"shop_type":a.shop_type,"status":status,"starts_at":s.instant(a.starts_at),
        "ends_at":s.instant(a.ends_at),"observed_at":s.instant(a.observed_at),
        "can_renew":can_renew,"renewal":renewal_data}


def environment_access(db,actor,identity):
    env=db.scalar(s.environment_query(db,actor).where(MatrixEnvironment.id==identity))
    if env is None:s.fail("环境不可访问",404)
    return env


def latest_manual_renewal(db, actor, env):
    config = MatrixRun.frozen['config']
    keys = ('succeeded', 'failed', 'skipped', 'awaiting_attention')
    summary = MatrixItem.result['flash_sale']
    query = select(MatrixItem.run_id, MatrixItem.id.label('item_id'), MatrixItem.status, MatrixItem.stage, MatrixItem.error,
                   config['selected_flash_ids'].label('activity_ids'), MatrixRun.frozen['environments'].label('environments'),
                   *(summary[key].as_integer().label(key) for key in keys)).join(MatrixRun, MatrixRun.id == MatrixItem.run_id).where(
        MatrixItem.company_id == actor.company_id, MatrixRun.owner_id == actor.id,
        MatrixItem.environment_id == env.id, MatrixItem.shop_type == env.shop_type,
        config['manual_flash_selection'].as_boolean().is_(True),
    )
    if agent_id := db.info.get('matrix_local_agent_id'):
        query = query.where(MatrixRun.agent_id == agent_id)
    outstanding = MatrixItem.status.in_(('queued', 'running', 'awaiting_attention'))
    row = db.execute(query.order_by(case((outstanding, 0), else_=1), MatrixItem.id.desc()).limit(1)).mappings().first()
    if row is None:
        return None
    activity_ids = row['activity_ids']
    activity_count = len(activity_ids) if activity_ids is not None and len(row['environments'] or []) == 1 else None
    return {'id': row['run_id'], 'activity_count': activity_count,
            **{key: row[key] for key in ('item_id', 'status', 'stage', 'error', *keys)}}


def display_state(now):
    # 仅推算已知有效活动的自然流转，保留平台采集状态用于执行前复核。
    return case(
        (and_(Activity.status.in_(ACTIVE_FOR_RENEWAL), Activity.ends_at <= now), 'expired'),
        (and_(Activity.status == 'scheduled', Activity.starts_at <= now), 'ongoing'),
        else_=Activity.status,
    )


def environment_activities(db,actor,identity,status="",start=None,end=None,page=1,page_size=50):
    env=environment_access(db,actor,identity)
    now = s.utcnow()
    display_status = display_state(now)
    base=activity_query(db,actor).where(Activity.environment_id==identity,Activity.shop_type==env.shop_type,Activity.present.is_(True))
    snapshot=db.scalar(select(Snapshot).where(Snapshot.company_id==actor.company_id,Snapshot.environment_id==identity,Snapshot.shop_type==env.shop_type))
    counts=dict(db.execute(base.with_only_columns(display_status,func.count()).group_by(display_status)).all())
    query=base
    if status:query=query.where(display_status==status)
    if status=="expired" and start is None and end is None:
        query=query.where(Activity.ends_at>=now-timedelta(hours=72),Activity.ends_at<=now)
    elif start is not None or end is not None:
        left,right=utc(start) if start else None,utc(end) if end else None
        if left and right and (right<left or right-left>timedelta(days=366)):s.fail("请选择不超过366天的有效日期范围",422)
        if left:query=query.where(Activity.ends_at>=left)
        if right:query=query.where(Activity.ends_at<=right)
    total=db.scalar(select(func.count()).select_from(query.subquery()))
    values=db.execute(query.add_columns(display_status).order_by(Activity.ends_at.desc(),Activity.id.desc()).offset((page-1)*page_size).limit(page_size)).all()
    ids=[activity.id for activity,_ in values]
    allowed=set(db.scalars(renewal_candidate_query(db,actor)
        .where(Activity.id.in_(ids)).with_only_columns(Activity.id)))
    renewals={r.activity_id:r for r in db.scalars(select(Renewal).where(Renewal.activity_id.in_(ids)))}
    successor_ids = {row.new_activity_id for row in renewals.values() if row.new_activity_id}
    successor_names = dict(db.execute(select(Activity.external_id, Activity.name).where(
        Activity.company_id == actor.company_id, Activity.environment_id == identity, Activity.shop_type == env.shop_type,
        Activity.external_id.in_(successor_ids),
    )).all()) if successor_ids else {}
    items = []
    for activity, state in values:
        renewal = renewals.get(activity.id)
        successor_name = successor_names.get(renewal.new_activity_id) if renewal else None
        items.append(activity_view(db, activity, state, activity.id in allowed, renewal, successor_name))
    active=db.scalar(select(MatrixItem).join(MatrixRun,MatrixRun.id==MatrixItem.run_id).where(MatrixItem.company_id==actor.company_id,
        MatrixRun.agent_id==db.info["matrix_local_agent_id"] if db.info.get("matrix_local_agent_id") else True,
        MatrixItem.environment_id==identity,MatrixItem.shop_type==env.shop_type,MatrixRun.owner_id==actor.id,MatrixItem.status.in_(["queued","running"])).order_by(MatrixItem.id.desc()).limit(1))
    return {"environment":{"id":env.id,"name":env.name,"container_code":env.container_code,"site":s.environment_site(env),"shop_type":env.shop_type},
        "as_of":s.instant(now),
        "snapshot":{"observed_at":s.instant(snapshot.observed_at),"count":snapshot.activity_count,"timezone":"Asia/Kuala_Lumpur"} if snapshot else None,
        "counts":{state:counts.get(state,0) for state in ("ongoing","scheduled","expired","terminated","unknown")} if counts or snapshot else None,
        "total":total,"items":items,"renewal_run":latest_manual_renewal(db,actor,env),
        "active_sync":{"run_id":active.run_id,"status":active.status,"stage":active.stage} if active and COLLECT_TASK in db.get(MatrixRun,active.run_id).frozen["config"]["tasks"] else None}


def sync_environment(db,actor,identity,key):
    from .schemas import ManualPreviewInput, RunInput
    from ..supply_common import digest
    if not key or not 8<=len(key)<=128:s.fail("缺少有效 Idempotency-Key",422)
    s.guard(db,actor.company_id);s.enabled(db,actor.company_id)
    environment_access(db,actor,identity)
    run_key="flash-sync-"+digest(key)
    previous=db.scalar(select(MatrixRun).where(MatrixRun.company_id==actor.company_id,MatrixRun.owner_id==actor.id,MatrixRun.idempotency_key==run_key))
    if previous:
        if previous.frozen['config']['tasks']!=[COLLECT_TASK] or [e['id'] for e in previous.frozen['environments']]!=[identity]:s.fail("幂等键已用于其他请求")
        return s.run_view(db,previous)
    # 多次点击不同幂等键也复用同环境未结束的只读同步。
    for active in db.scalars(select(MatrixRun).join(MatrixItem,MatrixItem.run_id==MatrixRun.id).where(MatrixRun.company_id==actor.company_id,
            MatrixRun.agent_id==db.info["matrix_local_agent_id"] if db.info.get("matrix_local_agent_id") else True,
            MatrixRun.owner_id==actor.id,MatrixItem.environment_id==identity,MatrixItem.status.in_(["queued","running"]))):
        if active.frozen['config']['tasks']==[COLLECT_TASK]:return s.run_view(db,active)
    preview=s.manual_preview(db,actor,ManualPreviewInput(tasks=[COLLECT_TASK],environment_ids=[identity]))
    if preview['errors']:s.fail("；".join(preview['errors']),422)
    batch=preview['batches'][0]
    return s.create_run(db,actor,None,RunInput(preview_token=batch['preview_token'],expected_revision=batch['revision']),run_key)


def selection_preview(db,actor,payload):
    from .schemas import ManualPreviewInput
    s.guard(db,actor.company_id)
    activities=list(db.scalars(activity_query(db,actor).join(MatrixEnvironment, MatrixEnvironment.id==Activity.environment_id)
        .where(Activity.id.in_(payload.activity_ids), Activity.shop_type==MatrixEnvironment.shop_type)))
    if len(activities)!=len(payload.activity_ids):
        s.fail("所选活动的店铺类型已变化或不可访问，请刷新后重选")
    return s.manual_preview(db,actor,ManualPreviewInput(tasks=[TASK],environment_ids=list({a.environment_id for a in activities})),
        selected_flash_ids=payload.activity_ids,manual_flash_selection=True,manual_flash_recheck=True)


def resolve(db,actor,identity,payload):
    s.guard(db,actor.company_id)
    row=s.owned(db,Renewal,identity,actor)
    item=s.owned(db,MatrixItem,row.item_id,actor)
    run=s.run_access(db,actor,item.run_id,manage=True)
    # 旧版人工确认可能只完成首条台账，允许以同一新ID复核并收尾尚未结束的运行。
    reconfirm=(row.stage=='published' and payload.action=='confirm-published'
        and payload.new_activity_id==row.new_activity_id and has_unresolved(db,item.id))
    if row.stage=="published" and not reconfirm or item.status in {"queued","running"}:s.fail("当前状态不能人工处理")
    if not db.scalar(activity_query(db,actor).where(Activity.id==row.activity_id)):s.fail("环境已不可访问",403)
    if payload.action=="confirm-published":
        if not payload.new_activity_id or payload.new_activity_id==db.get(Activity,row.activity_id).external_id:s.fail("请填写新活动ID",422)
        start,end=utc(payload.starts_at),utc(payload.ends_at)
        if not start or not end or end-start!=timedelta(hours=72):s.fail("请填写核对的新活动起止时间，时长须为72小时",422)
        activity=db.get(Activity,row.activity_id)
        conflict=db.scalar(select(Renewal.id).where(Renewal.company_id==actor.company_id,Renewal.id!=row.id,
            Renewal.new_activity_id==payload.new_activity_id,Renewal.activity_id.in_(select(Activity.id).where(Activity.environment_id==activity.environment_id,Activity.shop_type==activity.shop_type))))
        if conflict:s.fail("新活动已经关联其他续期过程")
        row.new_activity_id,row.starts_at,row.ends_at,row.stage=payload.new_activity_id,start,end,"published"
    elif payload.action=="resume":
        if actor.id!=run.owner_id or run.stop_requested:s.fail("仅所有者可恢复未停止的运行",403)
        permissions.require_tasks(db,actor,[TASK]);s.enabled(db,actor.company_id)
        if payload.verified_stage is None:s.fail("请明确核对平台当前阶段",422)
        if row.terminated and payload.verified_stage=="pending":s.fail("旧活动已终止，不能恢复为终止前")
        if payload.verified_stage=="draft_confirmed":
            if not payload.new_activity_id:s.fail("请填写核对后的草稿ID",422)
            row.new_activity_id=payload.new_activity_id
        else:row.new_activity_id=None
        row.stage=payload.verified_stage
        if row.stage=="terminated":row.terminated=True
        waiting=any(other.id!=row.id and other.stage in {"terminate_intent","copy_intent","publish_intent","created","unknown"} for other in rows(db,item.id))
        if not waiting:
            s.require_retry_device(item, run)
            s.require_stable(db.get(MatrixDevice, item.agent_id))
        item.status,item.stage,item.error=("awaiting_attention","awaiting_attention","请继续核对同环境其他结果未知的活动") if waiting else ("queued","queued",None)
    else:
        if row.stage in {"terminate_intent","copy_intent","publish_intent","created","unknown"}:s.fail("操作结果未知，请先核对平台状态再恢复或确认发布")
        row.stage="cancelled"
    row.evidence,row.error,row.updated_at=payload.evidence,None,s.utcnow()
    if payload.action!="resume":
        deferred=False
        remaining=[r for r in rows(db,item.id) if r.stage not in TERMINAL]
        if (payload.action=='confirm-published' and run.frozen['config']['tasks']==[TASK] and remaining
                and all(r.stage in {'pending','prepared'} and not r.terminated and not r.new_activity_id for r in remaining)
                and not db.scalar(select(MatrixAttempt.id).where(MatrixAttempt.item_id==item.id,
                    MatrixAttempt.status=='running',MatrixAttempt.lease_until>s.utcnow()))):
            # 核验中断后的剩余项没有发出写请求：明确留给后续运行，不再要求逐项人工确认。
            for pending in remaining:
                pending.stage,pending.evidence,pending.error='skipped','前一活动创建后核验中断，本活动尚未执行，可由后续运行接续',None
                s.event(db,item,'flash.deferred',{'stage':'flash_skipped','renewal_id':pending.id,'message':pending.evidence})
            deferred=True
        if not has_unresolved(db,item.id):
            values=rows(db,item.id)
            summary=item.result.get("flash_sale",{})
            item.result={**item.result,"flash_sale":{**item.result.get("flash_sale",{}),"complete":True,
                "succeeded":sum(r.stage=="published" for r in values),"failed":sum(r.stage in {"failed","cancelled"} for r in values),
                "awaiting_attention":0,"skipped":sum(r.stage=="skipped" for r in values)+len(summary.get("selection_skipped",[]))}}
            item.status="partial_success" if deferred or has_failures(db,item.id) or any(t!="promotion.flash_sale.renew" for t in run.frozen["config"]["tasks"]) else "succeeded"
            item.stage=item.status
            if item.status=='succeeded':item.error=None
            if deferred:item.error='已核对创建成功的活动；剩余活动尚未执行，可由后续运行接续'
    if not has_unresolved(db,item.id) or payload.action=="resume" and item.status=="queued":s.release_guard(db,item)
    s.audit(db,actor,"flash."+payload.action,row.id,payload.model_dump(mode="json"))
    s.event(db,item,"manual.resolve",{"stage":"flash_resolved","message":payload.evidence,"renewal_id":row.id})
    s.recompute(db,run);db.commit()
    return view(db,row)


def recheck(db,agent,item_id,renewal_id,payload):
    item,attempt,run=checked(db,agent,item_id,payload)
    row=s.owned(db,Renewal,renewal_id,agent)
    if row.item_id!=item.id:s.fail("活动不属于当前执行项",404)
    activity=db.get(Activity,row.activity_id)
    if payload.activity.external_id!=activity.external_id:s.fail("复核活动ID不一致")
    activity.status,activity.ends_at,activity.observed_at=payload.activity.status,utc(payload.activity.ends_at),s.utcnow()
    if payload.activity.starts_at is not None:activity.starts_at=utc(payload.activity.starts_at)
    activity.source_item_id=item.id
    allowed=eligible(activity,run.frozen["config"],s.utcnow())
    db.commit()
    return {"eligible":allowed,"status":activity.status}


def reconcile_manual_links(db, item, observations):
    """完整同步只补齐唯一关联，不把人工确认升级为系统验证。"""
    shop_type = item.shop_type
    query = select(Renewal).join(Activity, Activity.id == Renewal.activity_id).where(
        Renewal.company_id == item.company_id, Activity.environment_id == item.environment_id, Activity.shop_type == shop_type,
        Renewal.stage == 'published', Renewal.new_activity_id.is_(None))
    for row in db.scalars(query):
        original_item = db.get(MatrixItem, row.item_id)
        decision = original_item.result.get('attention_decisions', {}).get(str(row.id), {})
        if decision.get('source') != 'manual' or decision.get('action') != 'completed': continue
        preparation = original_item.result.get('flash_sale', {}).get('preparations', {}).get(str(row.id))
        if not preparation: continue
        name = preparation.get('promotion_name', '')
        matches = [a for a in observations if a.name == name
                   and a.external_id != db.get(Activity, row.activity_id).external_id]
        if re.search(r'\[HT-[0-9]+\]$', name):
            if not row.starts_at or not row.ends_at: continue
            matches = [a for a in matches if utc(a.starts_at) == row.starts_at and utc(a.ends_at) == row.ends_at]
        if len(matches) != 1: continue
        observed = matches[0]
        start, end = utc(observed.starts_at), utc(observed.ends_at)
        if not start or end-start != timedelta(hours=72): continue
        if row.starts_at and row.starts_at != start or row.ends_at and row.ends_at != end: continue
        if db.scalar(select(Renewal.id).where(Renewal.id != row.id, Renewal.new_activity_id == observed.external_id,
                Renewal.activity_id.in_(select(Activity.id).where(Activity.environment_id == item.environment_id, Activity.shop_type == shop_type)))): continue
        row.new_activity_id, row.starts_at, row.ends_at, row.updated_at = observed.external_id, start, end, s.utcnow()
        s.event(db, original_item, 'attention.linked', {'renewal_id': row.id, 'source': 'manual',
                'message': '完整同步已补齐唯一关联的活动ID和时间；原结果仍为人工确认'})
