"""矩阵目录、方案与执行状态；所有写事务先取公司协调锁。"""
import copy
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from sqlalchemy import select, func, or_, and_, String
from sqlalchemy.orm import load_only
from fastapi import HTTPException
from .. import hub
from ..security import validate_supply_user_access
from ..models import Company, User, Role, HubAgent, HubUploadTask, HubRuntimeLock, SupplyStrategy, SupplyJob, TiktokCategoryCatalog
from ..supply_common import digest, validate_strategy, supply_title_snapshot
from ..supply_personal_titles import MY_TITLES, WORD_LIBRARY, choose_titles, public_template, selection_still_current
from .models import *
from . import permissions
from .schemas import COLLECTION_REPORTS_CAPABILITY, ORDERS_TASK, REPORTS_TASK, SETTLEMENT_TASK

ACTIVE = ("queued", "running", "awaiting_attention")
TERMINAL = ("succeeded", "partial_success", "failed", "cancelled")
TASK_LABELS = {
    "shop.collect": "店铺采集",
    "listing.catalog": "自动上品",
    "promotion.flash_sale.renew": "秒杀续期",
    "promotion.flash_sale.collect": "同步秒杀活动",
    SETTLEMENT_TASK: "同步结算单",
    ORDERS_TASK: "同步订单",
    REPORTS_TASK: "同步订单和结算单",
}
COLLECTION_TASKS = {"ads": "shop.collect", "orders": ORDERS_TASK, "products": "shop.collect", "product_list": "shop.collect", "analysis": "shop.collect", "settlements": SETTLEMENT_TASK}
COLLECTION_LABELS = {"ads": "广告数据", "orders": "订单", "products": "商品", "product_list": "商品列表", "analysis": "商品分析", "settlements": "结算单"}
MARKETS = {"MY", "ID"}
SHOP_TYPES = {"cross_border": "跨境店", "local": "本土店"}
PROFILE_KEYS = {("MY", "cross_border"): "MY", ("MY", "local"): "MY:local"}
CATALOG_TYPES = {"MY": "tiktok_cross_border", "MY:local": "tiktok_local"}


def frozen_target(run, item):
    return next(e for e in run.frozen['environments'] if e['id'] == item.environment_id)


def profile_key(target):
    return PROFILE_KEYS.get((target['site'], target.get('shop_type', 'cross_border')))


def device_supports(device, task, key, container_code):
    pilot = device.update_state.get('my_local_pilot_environment') if key == 'MY:local' else None
    return key in device.capabilities.get(task, []) and (not pilot or pilot == container_code)


def execution_tasks(config, steps=None):
    selected = steps if steps is not None else config.get("collection_steps")
    if selected:
        others = () if steps is not None else (task for task in config["tasks"] if task != "shop.collect")
        return list(dict.fromkeys([*others, *(COLLECTION_TASKS[step] for step in selected)]))
    return config["tasks"]


def collection_steps_supported(device, steps, key, container_code):
    if "ads" in steps and not device.update_state.get("ad_overview"):
        return False
    if {"product_list", "analysis"}.intersection(steps) and not device.update_state.get("split_products"):
        return False
    return device.update_state.get("collection_steps") and all(
        device_supports(device, COLLECTION_TASKS[step], key, container_code) for step in steps)


def environment_site(env):
    return env.override_site or env.observed_site


def require_idle_shop_types(db, actor, environments):
    if not environments:
        return
    from .flash_sales import TERMINAL as FLASH_TERMINAL
    items = select(MatrixItem.id).where(MatrixItem.company_id == actor.company_id,
        MatrixItem.environment_id.in_([env.id for env in environments]))
    if (db.scalar(items.where(or_(MatrixItem.status.in_(('running', 'awaiting_attention')),
            MatrixItem.submission.in_(('request_sent', 'unknown')))).limit(1))
        or db.scalar(select(MatrixFlashRenewal.id).where(MatrixFlashRenewal.item_id.in_(items),
            MatrixFlashRenewal.stage.not_in(FLASH_TERMINAL)).limit(1))
        or db.scalar(select(MatrixAttentionCheck.id).where(MatrixAttentionCheck.item_id.in_(items),
            MatrixAttentionCheck.status.in_(('queued', 'running')), MatrixAttentionCheck.expires_at > utcnow()).limit(1))):
        fail('所选环境有运行中或待核对的任务，请先处理后再修改店铺类型')


def utcnow():
    return datetime.utcnow()


def instant(value):
    return value.replace(tzinfo=timezone.utc) if value else None


def fail(message, status=409):
    raise HTTPException(status, message)


def require_local_agent(db, agent_id):
    current = db.info.get("matrix_local_agent_id")
    if current and current != agent_id:
        fail("该设备不是当前电脑的连接器", 404)


def guard(db, company_id):
    transaction = db.get_transaction()
    # 鉴权的普通读可能已建立MySQL快照；首次写锁前结束它。嵌套服务调用保留事务。
    if db.info.get("matrix_write_transaction") is not transaction or transaction is None:
        if db.new or db.dirty or db.deleted:
            raise RuntimeError("矩阵协调锁必须在业务写入之前获取")
        db.rollback()
    company = hub.lock_row(db, Company, company_id)
    db.info["matrix_write_transaction"] = db.get_transaction()
    if not company or not company.is_active:
        fail("公司不可用", 403)
    authenticated = db.info.get("matrix_authenticated")
    if authenticated:
        user = hub.lock_row(db, User, authenticated["user_id"])
        if not user or not user.is_active or user.company_id != company_id or user.role not in permissions.ROLES:
            fail("账号权限已变更", 401)
        validate_supply_user_access(user, db)
        if "token_version" in authenticated:
            if user.token_version != authenticated["token_version"]: fail("登录凭证已失效", 401)
            permissions.require_access(db, user)
        if "agent_id" in authenticated:
            agent = hub.lock_row(db, HubAgent, authenticated["agent_id"])
            if not agent or not agent.is_active or agent.user_id != user.id or agent.company_id != company_id or agent.token_hash != authenticated["token_hash"]:
                fail("设备授权已失效", 401)
    return company


def enabled(db, company_id, listing=False):
    config = db.get(MatrixCompany, company_id)
    if not config or not config.enabled:
        fail("矩阵功能尚未启用" if not listing else "自动上品尚未启用", 403)
    return config


def owned(db, model, identity, actor, owner_field=None):
    row = db.get(model, identity)
    if not row or row.company_id != actor.company_id:
        fail("记录不存在", 404)
    if owner_field and getattr(row, owner_field) != actor.id:
        fail("记录不存在", 404)
    if model in (MatrixPlan, MatrixRun): require_local_agent(db, row.agent_id)
    return row


def audit(db, actor, action, identity, payload):
    db.add(MatrixAudit(company_id=actor.company_id, actor_id=actor.id, action=action, subject_id=identity, payload=payload))


def executor_snapshot(device):
    return {"agent_version": device.version, "plugin_version": device.update_state.get("plugin_version", "builtin"),
            "plugin_digest": device.update_state.get("plugin_digest", "builtin")}


def update_blocked(db, agent_id):
    # 不使用领取队列判断空闲，暂停、权限过滤及队列分页都不能隐藏尚未结束的任务。
    return any(db.scalar(select(model.id).where(model.agent_id == agent_id,
        model.status.in_(("queued", "running")), *conditions).limit(1)) is not None
        for model, conditions in ((MatrixItem, ()), (HubUploadTask, ()),
                                  (MatrixAttentionCheck, (MatrixAttentionCheck.expires_at > utcnow(),))))


def updating(device):
    return bool(device and device.update_state.get("activation_until", "") > utcnow().isoformat())


def require_stable(device):
    if updating(device):
        fail("连接器正在切换版本，请等待更新后重新预览")


def require_retry_device(item, run):
    # 迁移只改变待执行项的归属。旧设备上的历史结果不能随同其他环境重新入队。
    if item.agent_id != run.agent_id:
        fail("该环境由迁移前的设备执行，请核对历史结果后在新设备重新预览")


def device_view(db, agent):
    device = db.get(MatrixDevice, agent.id)
    owner = db.get(User, agent.user_id)
    return {"id": agent.id, "name": agent.name, "user_id": agent.user_id, "user_name": owner.name if owner else "", "platform": agent.platform,
        "online": bool(agent.is_active and agent.last_seen_at and agent.last_seen_at > utcnow() - timedelta(seconds=45)),
        "last_seen_at": instant(agent.last_seen_at), "version": device.version if device else "协议4", "capabilities": device.capabilities if device else {},
        "hub_identity": device.hub_identity if device else None, "hub_connected": bool(device and device.hub_connected),
        "paused": bool(device and (device.paused or device.local_paused)), "sync_at": instant(device.sync_at) if device else None,
        "update_state": device.update_state if device else {}, "is_active": agent.is_active,
        "permissions": permissions.access(db, owner)}


def accessible_ids(db, actor, agent_id=None):
    query = select(MatrixAccess.environment_id).join(HubAgent, HubAgent.id == MatrixAccess.agent_id).where(
        MatrixAccess.available.is_(True), HubAgent.company_id == actor.company_id, HubAgent.is_active.is_(True))
    query = query.where(HubAgent.user_id == actor.id)
    if db.info.get("matrix_local_agent_id"):
        query = query.where(HubAgent.id == db.info["matrix_local_agent_id"])
    if agent_id:
        query = query.where(HubAgent.id == agent_id)
    return query


def environment_query(db, actor, filters=None):
    f = dict(filters or {})
    if isinstance(f.get("exact"), str): f["exact"] = f["exact"].splitlines()
    query = select(MatrixEnvironment).where(MatrixEnvironment.company_id == actor.company_id, MatrixEnvironment.id.in_(accessible_ids(db, actor, f.get("agent_id"))))
    if f.get("q"):
        term = str(f["q"])[:200]
        shop_ids = select(MatrixShop.id).where(MatrixShop.company_id == actor.company_id, or_(MatrixShop.name.contains(term, autoescape=True), MatrixShop.external_id.contains(term, autoescape=True)))
        query = query.where(or_(MatrixEnvironment.name.contains(term, autoescape=True), MatrixEnvironment.container_code.contains(term, autoescape=True),
            MatrixEnvironment.serial.contains(term, autoescape=True), MatrixEnvironment.shop_id.in_(shop_ids),
            MatrixEnvironment.id.in_(select(MatrixEnvironment.id).where(MatrixEnvironment.company_id == actor.company_id, MatrixEnvironment.account_names.cast(String).contains(term, autoescape=True)))))
    if f.get("site") == "unknown":
        query = query.where(func.coalesce(MatrixEnvironment.override_site, MatrixEnvironment.observed_site).is_(None))
    elif f.get("site"):
        query = query.where(func.coalesce(MatrixEnvironment.override_site, MatrixEnvironment.observed_site) == f["site"])
    if f.get('shop_type') == 'unknown':
        query = query.where(MatrixEnvironment.shop_type.is_(None))
    elif f.get('shop_type'):
        query = query.where(MatrixEnvironment.shop_type == f['shop_type'])
    if f.get("executable"):
        company=db.get(MatrixCompany,actor.company_id)
        grant=permissions.access(db,actor)
        pilot = MatrixDevice.update_state['my_local_pilot_environment'].as_string()
        capability = or_(*(and_(func.coalesce(MatrixEnvironment.override_site, MatrixEnvironment.observed_site) == site,
            MatrixEnvironment.shop_type == shop_type,
            or_(pilot.is_(None), pilot == MatrixEnvironment.container_code) if shop_type == 'local' else True,
            or_(and_(grant['collect_enabled'], MatrixDevice.capabilities['shop.collect'].contains(f'"{key}"')),
                and_(bool(company and company.enabled and grant['listing_enabled']), MatrixDevice.capabilities['listing.catalog'].contains(f'"{key}"'))))
            for (site, shop_type), key in PROFILE_KEYS.items()))
        ready=select(MatrixAccess.environment_id).join(HubAgent,HubAgent.id==MatrixAccess.agent_id).join(MatrixDevice,MatrixDevice.agent_id==HubAgent.id).join(MatrixEnvironment,MatrixEnvironment.id==MatrixAccess.environment_id).where(
            MatrixAccess.available.is_(True),MatrixAccess.seen_at>utcnow()-timedelta(minutes=5),HubAgent.company_id==actor.company_id,
            HubAgent.is_active.is_(True),HubAgent.last_seen_at>utcnow()-timedelta(seconds=45),MatrixDevice.hub_connected.is_(True),
            MatrixDevice.paused.is_(False),MatrixDevice.local_paused.is_(False),MatrixDevice.hub_identity==MatrixEnvironment.hub_identity,
            capability,HubAgent.user_id==actor.id,
            True if not f.get('agent_id') else HubAgent.id==f['agent_id'],
            ~HubAgent.id.in_(select(MatrixItem.agent_id).where(MatrixItem.status=='running')),
            ~HubAgent.id.in_(select(HubUploadTask.agent_id).where(HubUploadTask.status=='running',HubUploadTask.agent_id.is_not(None))),
            ~MatrixEnvironment.container_code.in_(select(HubRuntimeLock.container_code).where(HubRuntimeLock.company_id==actor.company_id,or_(HubRuntimeLock.task_id.is_not(None),HubRuntimeLock.matrix_item_id.is_not(None)))))
        available=MatrixEnvironment.id.in_(ready)
        if not company or not company.enabled:available=MatrixEnvironment.id.in_([])
        query=query.where(available if f['executable']=='ready' else ~available)
    if f.get("ungrouped"):
        query = query.where(MatrixEnvironment.group_name == "")
    elif f.get("group"):
        query = query.where(MatrixEnvironment.group_name == f["group"])
    if f.get("exact"):
        values = list(dict.fromkeys(str(x).strip() for x in f["exact"] if str(x).strip()))[:500]
        query = query.where(or_(MatrixEnvironment.name.in_(values), MatrixEnvironment.container_code.in_(values), MatrixEnvironment.serial.in_(values)))
    latest = select(func.max(MatrixItem.id)).join(MatrixRun, MatrixRun.id == MatrixItem.run_id).join(
        MatrixEnvironment, MatrixEnvironment.id == MatrixItem.environment_id).where(
        MatrixItem.company_id == actor.company_id, MatrixItem.shop_type == MatrixEnvironment.shop_type)
    latest = latest.where(MatrixRun.owner_id == actor.id)
    latest = latest.group_by(MatrixItem.environment_id)
    if f.get("status"):
        query = query.where(MatrixEnvironment.id.in_(select(MatrixItem.environment_id).where(MatrixItem.id.in_(latest), MatrixItem.status == f["status"])))
    if f.get("collected") is not None:
        # 与列表快照一致：按当前账号已保存的店铺采集结果判断，不受最近运行状态影响。
        has_snapshot = select(MatrixCollection.id).join(MatrixItem, MatrixItem.id == MatrixCollection.item_id).join(
            MatrixRun, MatrixRun.id == MatrixItem.run_id).where(
                MatrixCollection.company_id == actor.company_id, MatrixCollection.shop_id == MatrixEnvironment.shop_id,
                MatrixCollection.status == "committed", MatrixRun.company_id == actor.company_id,
                MatrixRun.owner_id == actor.id).exists()
        query = query.where(has_snapshot if f["collected"] else ~has_snapshot)
    if f.get("collection"):
        condition = MatrixEnvironment.id.in_(select(MatrixItem.environment_id).where(MatrixItem.id.in_(latest), MatrixItem.collection_status == f["collection"]))
        if f["collection"] == "not_requested":
            condition = or_(condition, ~MatrixEnvironment.id.in_(select(MatrixItem.environment_id).where(MatrixItem.id.in_(latest))))
        query = query.where(condition)
    return query.order_by(MatrixEnvironment.group_name, MatrixEnvironment.name, MatrixEnvironment.id)


def own_snapshot(db, actor, shop_id):
    # 店铺身份在公司内去重，但采集结果必须按运行所有者隔离。
    return db.scalar(select(MatrixCollection).join(MatrixItem, MatrixItem.id == MatrixCollection.item_id)
        .join(MatrixRun, MatrixRun.id == MatrixItem.run_id).where(
            MatrixCollection.company_id == actor.company_id, MatrixCollection.shop_id == shop_id,
            MatrixCollection.status == "committed", MatrixRun.company_id == actor.company_id,
            MatrixRun.owner_id == actor.id)
        .order_by(MatrixCollection.committed_at.desc(), MatrixCollection.id.desc()).limit(1))


def environment_items(db, environment_ids, actor):
    query = select(MatrixItem.id).join(MatrixRun, MatrixRun.id == MatrixItem.run_id).join(
        MatrixEnvironment, MatrixEnvironment.id == MatrixItem.environment_id).where(
        MatrixItem.company_id == actor.company_id, MatrixRun.company_id == actor.company_id,
        MatrixItem.shop_type == MatrixEnvironment.shop_type,
        MatrixRun.owner_id == actor.id, MatrixItem.environment_id.in_(environment_ids))
    if agent_id := db.info.get("matrix_local_agent_id"):
        query = query.where(MatrixItem.agent_id == agent_id)
    return query


def operation_views(db, environment_ids, actor):
    """按任务类型读取最近进度和历史成功记录，按当前账号与本机设备隔离。"""
    views = {identity: {} for identity in environment_ids}
    if not views:
        return views
    for name, task in (("listing", "listing.catalog"), ("collection", "shop.collect")):
        base = environment_items(db, environment_ids, actor).where(
            MatrixRun.frozen["config"]["tasks"].cast(String).contains('"' + task + '"'))
        success = MatrixItem.submission == "confirmed" if name == "listing" else MatrixItem.collection_status == "committed"
        for historical in (False, True):
            if historical:
                completed_at = HubUploadTask.completed_at if name == "listing" else MatrixCollection.committed_at
                query = base.where(success).join(HubUploadTask, HubUploadTask.id == MatrixItem.upload_task_id) if name == "listing" else base.where(success).join(
                    MatrixCollection, and_(MatrixCollection.item_id == MatrixItem.id, MatrixCollection.status == "committed"))
                ranked = query.where(completed_at.is_not(None)).with_only_columns(MatrixItem.id,
                    func.row_number().over(partition_by=MatrixItem.environment_id,
                        order_by=(completed_at.desc(), MatrixItem.id.desc())).label("position")).subquery()
                latest = select(ranked.c.id).where(ranked.c.position == 1)
            else:
                latest = base.with_only_columns(func.max(MatrixItem.id)).group_by(MatrixItem.environment_id)
            collection_id = select(func.max(MatrixCollection.id)).where(
                MatrixCollection.item_id == MatrixItem.id, MatrixCollection.status == "committed").correlate(MatrixItem).scalar_subquery()
            rows = db.execute(select(MatrixItem, HubUploadTask, MatrixCollection, SupplyJob.state).outerjoin(
                HubUploadTask, HubUploadTask.id == MatrixItem.upload_task_id).outerjoin(
                MatrixCollection, MatrixCollection.id == collection_id).outerjoin(
                SupplyJob, SupplyJob.id == MatrixItem.supply_job_id
            ).where(MatrixItem.id.in_(latest))).all()
            for item, upload, collection, supply_state in rows:
                view = views[item.environment_id].setdefault(name, {})
                receipt = item.result.get("listing", {})
                partial = bool(receipt.get("rejected") or receipt.get("details_unverified")) or (
                    receipt.get("accepted_count") is not None and receipt.get("imported_count") is not None
                    and receipt["accepted_count"] < receipt["imported_count"])
                if historical:
                    completed = upload.completed_at if name == "listing" and upload else collection.committed_at if collection else None
                    view.update(last_success_at=instant(completed), last_success_partial=partial if name == "listing" else False)
                else:
                    view.update(item_view(item), partial=partial if name == "listing" else False)
                    if name == "listing" and item.stage == "waiting_supply" and supply_state in {"queued", "running", "retry_wait"}:
                        view["stage"] = "generating_file"
    return views


def env_view(db, env, actor, operations=None):
    from .collections import snapshot_view
    agents = db.scalars(select(HubAgent).join(MatrixAccess, MatrixAccess.agent_id == HubAgent.id).where(MatrixAccess.environment_id == env.id,
        MatrixAccess.available.is_(True), HubAgent.company_id == actor.company_id, HubAgent.is_active.is_(True),
        HubAgent.user_id == actor.id,
        HubAgent.id == db.info["matrix_local_agent_id"] if db.info.get("matrix_local_agent_id") else True)).all()
    # 先取最近一次执行，成功或取消也会遮蔽更早的异常。
    latest = db.execute(environment_items(db, [env.id], actor)
        .with_only_columns(MatrixItem, MatrixRun.frozen["config"]["tasks"])
        .order_by(MatrixItem.id.desc()).limit(1)).one_or_none()
    item, tasks = latest if latest else (None, None)
    shop = db.get(MatrixShop, env.shop_id) if env.shop_id else None
    snap = own_snapshot(db, actor, shop.id) if shop else None
    return {"id": env.id, "name": env.name, "container_code": env.container_code, "serial": env.serial, "group": env.group_name,
        "site": environment_site(env), "site_source": "manual" if env.override_site else "observed", "shop_type": env.shop_type, "revision": env.revision,
        "activity_status": env.activity_status or ("normal" if snap and snap.header.get("metrics", {}).get("shop_status") == "normal" else "unchecked"),
        "account_names": env.account_names, "hub_identity": env.hub_identity, "observed_at": instant(env.observed_at),
        "shop": {"id": shop.id, "external_id": shop.external_id, "name": shop.name} if shop else None,
        "devices": [device_view(db, a) for a in agents], "latest_item": item_view(item) if item else None,
        "current_tasks": [{"tasks": tasks or [], "status": item.status, "stage": item.stage,
                           "submission": item.submission}] if item else [],
        "snapshot": snapshot_view(db, snap) if snap else None,
        "operations": operations if operations is not None else operation_views(db, [env.id], actor)[env.id]}


def item_view(item):
    return {key: getattr(item, key) for key in ("id", "run_id", "environment_id", "agent_id", "status", "stage", "shop_id", "submission", "collection_status", "error", "result", "supply_job_id", "upload_task_id")}


def plan_view(plan):
    from .scheduling import daily_times
    config = {k:v for k,v in plan.config.items() if k not in {'schedule_mode', 'interval_hours'}}
    config['times'] = daily_times(plan.config)
    return {"id": plan.id, "name": plan.name, "owner_id": plan.owner_id, "agent_id": plan.agent_id, "revision": plan.revision, **config}


def operation_view(operation):
    return {"id": operation.id, "name": operation.name, "revision": operation.revision, **operation.config}


def get_operation(db, actor, identity):
    operation = owned(db, MatrixOperation, identity, actor, "owner_id")
    if operation.deleted: fail("操作方案已删除", 404)
    return operation


def validate_operation(db, actor, config, *, require_strategy=True):
    permissions.require_tasks(db, actor, config["tasks"])
    if set(config["strategies"]) - CATALOG_TYPES.keys(): fail("当前仅支持马来西亚货盘策略", 422)
    for key, strategy_id in config["strategies"].items():
        strategy = owned(db, SupplyStrategy, strategy_id, actor, "user_id")
        _, catalog, _, _ = validate_strategy(db, actor, copy.deepcopy(strategy.parameters))
        require_strategy_profile(key, catalog, strategy.parameters)
    if require_strategy and "listing.catalog" in config["tasks"] and not config["strategies"]:
        fail("请选择站点对应的货盘策略", 422)


def configure_settlement_range(config, selected, operation=None):
    steps = config.get("collection_steps")
    if "ads" in (steps or []):
        config.setdefault("ad_range", operation.config.get("ad_range", 30) if operation else 30)
    elif "ad_range" in config:
        fail("仅广告采集可指定广告周期", 422)
    enabled = ("shop.collect" in config["tasks"] and (steps is None or "settlements" in steps)
               and not config.get("products_only"))
    if enabled or SETTLEMENT_TASK in config["tasks"] or REPORTS_TASK in config["tasks"]:
        default = operation.config.get("settlement_range", "incremental") if operation else 90
        config["settlement_range"] = selected or default
    elif selected is not None:
        fail("仅结算单采集可选择结算范围", 422)


def save_operation(db, actor, payload, identity=None):
    guard(db, actor.company_id); enabled(db, actor.company_id)
    operation = get_operation(db, actor, identity) if identity else None
    if operation and operation.revision != payload.expected_revision: fail("操作方案已修改，请刷新后重试")
    config = payload.model_dump(exclude={"name", "expected_revision"}, exclude_none=True)
    configure_settlement_range(config, payload.settlement_range, operation)
    validate_operation(db, actor, config)
    from .scheduling import daily_times, maximum_gap, RENEW_TASK
    linked_plans = list(db.scalars(select(MatrixPlan).where(MatrixPlan.company_id==actor.company_id, MatrixPlan.owner_id==actor.id, MatrixPlan.deleted.is_(False)))) if operation else []
    linked_plans = [p for p in linked_plans if p.config['operation_id']==operation.id]
    for linked in linked_plans:
        times = daily_times(linked.config)
        if RENEW_TASK in config['tasks'] and len(times)==2 and maximum_gap(times)>config.get('flash_sale', {}).get('threshold_hours',24):
            fail('关联计划的检查间隔超过此临期阈值，请先调整计划时间', 422)
    if not operation:
        operation = MatrixOperation(company_id=actor.company_id, owner_id=actor.id, name=payload.name, config=config, revision=1)
        db.add(operation); db.flush()
    else:
        operation.name, operation.config, operation.revision = payload.name, config, operation.revision + 1
        # 修改模板使关联计划的旧预览失效，已创建运行继续使用冻结输入。
        for plan in linked_plans:
            times = daily_times(plan.config)
            wanted = 2 if RENEW_TASK in config['tasks'] else 1
            if len(times) != wanted:
                times = ['09:00','21:00'] if wanted==2 else times[:1]
                plan.config = {**plan.config, 'times': times}
                plan.updated_at = utcnow()
            plan.revision += 1
            db.add(MatrixPlanVersion(plan_id=plan.id, revision=plan.revision, payload=plan_view(plan)))
    audit(db, actor, "operation.save", operation.id, {"revision": operation.revision})
    db.commit()
    return operation_view(operation)


def scheduled_environment_ids(db, actor, agent_id, config):
    query = environment_query(db, actor, {"agent_id": agent_id}).where(MatrixEnvironment.id.in_(config["environment_ids"]))
    return list(db.scalars(query.with_only_columns(MatrixEnvironment.id)))


def save_plan(db, actor, payload, identity=None):
    guard(db, actor.company_id); enabled(db, actor.company_id)
    plan = owned(db, MatrixPlan, identity, actor, "owner_id") if identity else None
    if plan and (plan.deleted or payload.expected_revision != plan.revision): fail("运营计划已修改，请刷新后重试")
    operation = get_operation(db, actor, payload.operation_id)
    validate_operation(db, actor, operation.config)
    agent = db.get(HubAgent, payload.agent_id)
    require_local_agent(db, payload.agent_id)
    device = db.get(MatrixDevice, payload.agent_id)
    if not agent or agent.company_id != actor.company_id or agent.user_id != actor.id or not agent.is_active or not device:
        fail("请选择自己已注册协议5的设备", 422)
    from .scheduling import daily_times, maximum_gap, RENEW_TASK
    config = payload.model_dump(exclude={"name", "agent_id", "expected_revision", "time"})
    config['times'] = payload.times or daily_times({'time': payload.time}, operation.config['tasks'])
    if RENEW_TASK not in operation.config['tasks'] and len(config['times']) != 1:
        fail('此操作方案仅支持每日一个执行时间', 422)
    if RENEW_TASK in operation.config['tasks']:
        if len(config['times']) != 2: fail('秒杀续期计划须设置每日两个检查时间', 422)
        if maximum_gap(config['times']) > operation.config.get('flash_sale', {}).get('threshold_hours', 24):
            fail('两次检查的最大间隔超过续期窗口，请调整检查时间或临期阈值', 422)
    if set(scheduled_environment_ids(db, actor, agent.id, config)) != set(config["environment_ids"]):
        fail("所选店铺已不可用或不属于执行设备，请重新选择", 422)
    if not plan:
        plan = MatrixPlan(company_id=actor.company_id, owner_id=actor.id, agent_id=agent.id, name=payload.name, config=config, revision=1)
        db.add(plan); db.flush()
    else:
        plan.name, plan.agent_id, plan.config, plan.revision, plan.updated_at = payload.name, agent.id, config, plan.revision + 1, utcnow()
    db.add(MatrixPlanVersion(plan_id=plan.id, revision=plan.revision, payload=plan_view(plan)))
    audit(db, actor, "plan.save", plan.id, {"revision": plan.revision})
    db.commit()
    return plan_view(plan)


def require_strategy_profile(key, catalog, parameters):
    if catalog.template_type != CATALOG_TYPES[key] or catalog.site != 'MY' or parameters.get('title_site', 'MY') != 'MY':
        shop_label = '本土' if key == 'MY:local' else '跨境'
        fail(f'自动上品仅支持马来西亚{shop_label}类目库的策略', 422)


def preview_strategy(db, actor, strategy_id, key='MY'):
    strategy = owned(db, SupplyStrategy, strategy_id, actor, "user_id")
    parameters = copy.deepcopy(strategy.parameters)
    parameters.setdefault("title_site", "MY")
    template, catalog, snapshot, rows = validate_strategy(db, actor, parameters)
    require_strategy_profile(key, catalog, parameters)
    selection = choose_titles(db, actor, parameters)
    if selection["mode"] == WORD_LIBRARY:
        supply_title_snapshot(db, actor.company_id, snapshot, parameters["title_site"])
    return {"strategy_id": strategy.id, "name": strategy.name, "parameters": parameters,
            "title_selection": selection, "strategy_digest": digest(strategy.parameters)}


def confirm_title_selections(db, actor, strategy_refs):
    for reference in strategy_refs.values():
        selection = reference.get("title_selection")
        if not selection:
            continue
        strategy = db.get(SupplyStrategy, reference["strategy_id"])
        if not strategy or strategy.company_id != actor.company_id or strategy.user_id != actor.id:
            fail("货盘策略已变更，请重新预览")
        if strategy.parameters.get("title_mode", WORD_LIBRARY) != selection["mode"]:
            fail("货盘策略的标题方式已变更，请重新预览")
        if selection["mode"] == MY_TITLES:
            try:
                public_template(db, actor, selection["template_id"])
            except HTTPException:
                fail("货盘模板已取消公开，请重新预览")
            if (digest(strategy.parameters) != reference["strategy_digest"]
                    or not selection_still_current(db, actor, selection)):
                fail("货盘策略或已选标题已变更，请重新预览")


def preview(db, actor, plan_id, payload, operation_id=None, manual_config=None, manual_agent_id=None, commit=True):
    guard(db, actor.company_id); enabled(db, actor.company_id)
    plan = owned(db, MatrixPlan, plan_id, actor, "owner_id") if plan_id else None
    if plan and plan.deleted: fail("运营计划已删除", 404)
    operation = get_operation(db, actor, plan.config["operation_id"] if plan else operation_id) if plan or operation_id else None
    config = operation.config if operation else manual_config
    revision = plan.revision if plan else operation.revision if operation else 1
    permissions.require_tasks(db, actor, config["tasks"])
    agent_id = plan.agent_id if plan else manual_agent_id or payload.agent_id
    require_local_agent(db, agent_id)
    device = db.get(MatrixDevice, agent_id)
    agent = db.get(HubAgent, agent_id)
    if not device or not agent or not agent.is_active or agent.company_id != actor.company_id or agent.user_id != actor.id: fail("设备授权已变更")
    # 计划立即运行和定时触发始终使用同一份固定名单。
    target_ids = plan.config["environment_ids"] if plan else payload.environment_ids
    all_filtered = not plan and payload.all_filtered
    f = {**({} if plan else payload.filters.model_dump()), "agent_id": agent_id}
    query = environment_query(db, actor, f)
    if all_filtered:
        selected_ids = list(db.scalars(environment_query(db, actor, payload.filters.model_dump()).with_only_columns(MatrixEnvironment.id).limit(1001)))
        if len(selected_ids) > 1000: fail("请选择1至1000个有权环境", 422)
        available_ids = set(db.scalars(query.with_only_columns(MatrixEnvironment.id)))
        if not set(selected_ids) <= available_ids: fail("所选环境不全部属于执行设备，请按设备筛选后重试", 422)
    if not all_filtered: query = query.where(MatrixEnvironment.id.in_(target_ids))
    envs = db.scalars(query.limit(1001)).all()
    if not envs or len(envs) > 1000: fail("请选择1至1000个有权环境", 422)
    if not all_filtered and set(target_ids) != {e.id for e in envs}: fail("所选环境不再可用")
    errors, summaries, strategies = [], [], {}
    if not agent.last_seen_at or agent.last_seen_at<utcnow()-timedelta(seconds=45):errors.append('执行设备离线')
    if updating(device): errors.append("连接器正在切换版本，请更新后重新预览")
    if not device.hub_connected:errors.append('HubStudio连接异常')
    if device.paused or device.local_paused:errors.append('执行设备已暂停领取')
    if config.get("manual_flash_selection") and not device.update_state.get("manual_flash_selection"):
        errors.append('执行设备需要更新连接器才能手动续期所选活动')
    elif config.get("manual_flash_recheck") and not device.update_state.get("manual_flash_recheck"):
        errors.append('执行设备需要更新连接器才能逐条复核所选活动')
    if config.get("products_only") and not device.update_state.get("products_only"):
        errors.append('请更新本机连接器后再同步商品')
    for env in envs:
        site = environment_site(env)
        key = PROFILE_KEYS.get((site, env.shop_type))
        if site not in MARKETS: errors.append(f"{env.name}：站点未确认")
        elif site != 'MY': errors.append(f"{env.name}：当前仅支持马来西亚（MY）跨境店和本土店")
        if not env.shop_type: errors.append(f'{env.name}：请先设置店铺类型')
        if env.hub_identity != device.hub_identity: errors.append(f"{env.name}：Hub身份不匹配")
        access=db.scalar(select(MatrixAccess).where(MatrixAccess.agent_id==agent.id,MatrixAccess.environment_id==env.id))
        if not access or access.seen_at<utcnow()-timedelta(minutes=5):errors.append(f'{env.name}：目录已过期，请同步环境')
        if key and config.get("collection_steps") and not collection_steps_supported(device, config["collection_steps"], key, env.container_code):
            errors.append(f"{env.name}：请更新连接器以执行所选采集步骤")
        for task in execution_tasks(config):
            if key and not device_supports(device, task, key, env.container_code):
                action = TASK_LABELS[task]
                market = '马来西亚本土店的' if env.shop_type == 'local' else '马来西亚站'
                errors.append(f"{env.name}：连接器暂未提供{market}{action}能力，请更新或重启连接器后重试")
        if key and "listing.catalog" in config["tasks"]:
            enabled(db, actor.company_id, listing=True)
            sid = config.get("strategies", {}).get(key)
            if not sid: errors.append(f"{env.name}：缺少马来西亚{SHOP_TYPES[env.shop_type]}货盘策略")
            elif key not in strategies: strategies[key] = preview_strategy(db, actor, sid, key)
        summaries.append({"id": env.id, "name": env.name, "site": site, "shop_type": env.shop_type, "revision": env.revision,
            "container_code": env.container_code, "hub_identity": env.hub_identity,
            "strategy_name": strategies[key]['name'] if key in strategies else None})
    raw = secrets.token_urlsafe(32)
    strategy_refs = {key: {"strategy_id": value["strategy_id"], "name": value["name"],
        **({"title_selection": value["title_selection"], "strategy_digest": value["strategy_digest"]}
           if value["title_selection"]["mode"] == MY_TITLES else {}),
        "parameters": {field: value["parameters"][field]
                       for field in ("template_id", "category_catalog_id", "link_count")}}
        for key, value in strategies.items()}
    operation_name = operation.name if operation else "同步商品" if config.get("products_only") else "临时执行"
    frozen = {"environments": summaries, "config": copy.deepcopy(config), "operation_id": operation.id if operation else None, "operation_revision": operation.revision if operation else None, "operation_name": operation_name, "agent_id": agent_id, "strategies": strategy_refs, "errors": errors,
        "executor": executor_snapshot(device)}
    row = MatrixPreview(company_id=actor.company_id, owner_id=actor.id, plan_id=plan.id if plan else None, revision=revision,
        token_hash=digest(raw), payload=frozen, expires_at=utcnow() + timedelta(minutes=5))
    db.add(row)
    if commit: db.commit()
    return {"preview_token": raw, "plan_id": plan.id if plan else None, "operation_id": operation.id if operation else None, "operation_name": operation_name, "revision": revision, "environments": summaries, "errors": errors,
        "strategies": {key: {"name": value["name"], **value["parameters"],
            "title_mode": value["title_selection"]["mode"],
            "available_count": value["title_selection"].get("available_count"),
            "sync_enabled": value["title_selection"].get("sync_enabled", False),
            "title_origins": [row.get("title_origin", "personal") for row in value["title_selection"].get("titles", [])],
            "selected_titles": [row["title"] for row in value["title_selection"].get("titles", [])]}
            for key, value in strategies.items()}, "tasks": config["tasks"],
        "flash_sale": config.get("flash_sale", {"threshold_hours":24}), "agent_id": agent_id,
        "ad_range": config.get("ad_range"), "collection_steps": config.get("collection_steps")}


def create_run(db, actor, plan_id, payload, key, operation_id=None, commit=True, request_context=None):
    if not key or not 8 <= len(key) <= 128: fail("缺少有效 Idempotency-Key", 422)
    guard(db, actor.company_id); enabled(db, actor.company_id)
    request_hash = digest({"plan_id": plan_id, "operation_id": operation_id, "context": request_context, **payload.model_dump()})
    previous = db.scalar(select(MatrixRun).where(MatrixRun.company_id == actor.company_id, MatrixRun.owner_id == actor.id, MatrixRun.idempotency_key == key))
    if previous:
        require_local_agent(db, previous.agent_id)
        if previous.request_hash != request_hash: fail("幂等键已用于不同请求")
        return run_view(db, previous)
    plan = owned(db, MatrixPlan, plan_id, actor, "owner_id") if plan_id else None
    operation = get_operation(db, actor, plan.config["operation_id"] if plan else operation_id) if plan or operation_id else None
    pv = db.scalar(select(MatrixPreview).where(MatrixPreview.token_hash == digest(payload.preview_token), MatrixPreview.company_id == actor.company_id, MatrixPreview.owner_id == actor.id, MatrixPreview.plan_id == plan_id))
    revision = plan.revision if plan else operation.revision if operation else 1
    if (plan and plan.deleted) or not pv or pv.expires_at < utcnow() or pv.revision != revision or payload.expected_revision != revision or pv.payload["operation_id"] != (operation.id if operation else None) or pv.payload["operation_revision"] != (operation.revision if operation else None):
        fail("执行预览已过期或配置已修改，请重新预览")
    permissions.require_tasks(db, actor, pv.payload["config"]["tasks"])
    if pv.payload["errors"]: fail("预览包含阻止项", 422)
    agent = db.get(HubAgent, pv.payload["agent_id"]); device = db.get(MatrixDevice, pv.payload["agent_id"])
    require_local_agent(db, pv.payload["agent_id"])
    if not agent or not agent.is_active or agent.user_id != actor.id or not device: fail("设备授权已变更")
    require_stable(device)
    if pv.payload.get("executor") and pv.payload["executor"] != executor_snapshot(device):
        fail("连接器或插件已更新，请重新预览")
    if "listing.catalog" in pv.payload["config"]["tasks"]: enabled(db, actor.company_id, True)
    confirm_title_selections(db, actor, pv.payload["strategies"])
    for target in pv.payload["environments"]:
        if not profile_key(target): fail('站点或店铺类型不受支持，请重新预览', 422)
        env = db.get(MatrixEnvironment, target["id"])
        access = db.scalar(select(MatrixAccess.id).where(MatrixAccess.agent_id == agent.id, MatrixAccess.environment_id == target["id"], MatrixAccess.available.is_(True)))
        if not env or env.revision != target["revision"] or not access or env.hub_identity != device.hub_identity: fail("环境目录已变化，请重新预览")
    frozen = copy.deepcopy(pv.payload)
    if request_context: frozen["batch_key"] = request_context
    run = MatrixRun(company_id=actor.company_id, owner_id=actor.id, agent_id=agent.id, plan_id=plan_id, plan_revision=revision,
        idempotency_key=key, request_hash=request_hash, frozen=frozen)
    db.add(run); db.flush()
    for env in pv.payload["environments"]:
        db.add(MatrixItem(company_id=actor.company_id, run_id=run.id, environment_id=env["id"], agent_id=agent.id,
            shop_type=env.get('shop_type', 'cross_border')))
    audit(db, actor, "run.create", run.id, {"plan_revision": revision, "count": len(pv.payload["environments"])})
    if commit: db.commit()
    else: db.flush()
    return run_view(db, run)


def manual_preview(db, actor, payload, selected_flash_ids=None, *, manual_flash_selection=False, manual_flash_recheck=False, products_only=False, commit=True):
    from .schemas import PreviewInput
    guard(db, actor.company_id); enabled(db, actor.company_id)
    config = {"tasks": payload.tasks, "strategies": payload.strategies if "listing.catalog" in payload.tasks else {}, "flash_sale": payload.flash_sale.model_dump()}
    if payload.collection_steps is not None: config["collection_steps"] = payload.collection_steps
    if payload.ad_range is not None: config["ad_range"] = payload.ad_range
    if selected_flash_ids is not None: config["selected_flash_ids"] = selected_flash_ids
    if manual_flash_selection: config["manual_flash_selection"] = True
    if manual_flash_recheck: config["manual_flash_recheck"] = True
    if products_only: config["products_only"] = True
    configure_settlement_range(config, payload.settlement_range)
    validate_operation(db, actor, config, require_strategy=False)
    query = environment_query(db, actor, payload.filters.model_dump())
    if not payload.all_filtered: query = query.where(MatrixEnvironment.id.in_(payload.environment_ids))
    envs = db.scalars(query.limit(1001)).all()
    if not envs or len(envs)>1000: fail("请选择1至1000个有权环境", 422)
    if not payload.all_filtered and {e.id for e in envs} != set(payload.environment_ids): fail("所选环境不再可用", 422)
    candidates = db.execute(select(MatrixAccess, HubAgent, MatrixDevice).join(HubAgent, HubAgent.id==MatrixAccess.agent_id)
        .join(MatrixDevice, MatrixDevice.agent_id==HubAgent.id).where(MatrixAccess.environment_id.in_([e.id for e in envs]),
        MatrixAccess.available.is_(True), HubAgent.company_id==actor.company_id, HubAgent.user_id==actor.id, HubAgent.is_active.is_(True))).all()
    groups = {}
    now = utcnow()
    for env in envs:
        choices = [(access, agent, device) for access, agent, device in candidates if access.environment_id==env.id and device.hub_identity==env.hub_identity]
        if db.info.get("matrix_local_agent_id"):
            choices = [choice for choice in choices if choice[1].id == db.info["matrix_local_agent_id"]]
        if not choices: fail(f"{env.name}：没有自己已授权且可访问此环境的设备，请同步环境", 422)
        key = PROFILE_KEYS.get((environment_site(env), env.shop_type))
        def rank(choice):
            access, agent, device = choice
            ready = bool(not updating(device) and agent.last_seen_at and agent.last_seen_at>now-timedelta(seconds=45) and device.hub_connected and not device.paused and not device.local_paused
                and (not manual_flash_selection or device.update_state.get("manual_flash_selection"))
                and (not manual_flash_recheck or device.update_state.get("manual_flash_recheck"))
                and (not products_only or device.update_state.get("products_only"))
                and (not config.get("collection_steps") or collection_steps_supported(device, config["collection_steps"], key, env.container_code))
                and access.seen_at>now-timedelta(minutes=5) and all(device_supports(device, t, key, env.container_code) for t in execution_tasks(config)))
            return (not ready, agent.id not in groups, agent.id)
        _, agent, _ = min(choices, key=rank)
        groups.setdefault(agent.id, []).append(env.id)
    batches = [preview(db, actor, None, PreviewInput(environment_ids=ids), manual_config=config, manual_agent_id=agent_id, commit=False) for agent_id, ids in groups.items()]
    if commit: db.commit()
    return {"batches": batches, "tasks": config["tasks"], "errors": [error for batch in batches for error in batch["errors"]],
        "environment_count": len(envs), "ad_range": config.get("ad_range"), "collection_steps": config.get("collection_steps")}


def manual_runs(db, actor, payload, key):
    if not key or not 8<=len(key)<=128: fail("缺少有效 Idempotency-Key", 422)
    guard(db, actor.company_id); enabled(db, actor.company_id)
    context = digest(payload.model_dump())
    runs = [create_run(db, actor, None, pv, f"manual-{digest(key)}-{index}", commit=False, request_context=context) for index, pv in enumerate(payload.previews)]
    db.commit()
    return {"items": runs}


def require_run_access(db, actor, run):
    if run is None or run.company_id != actor.company_id:
        fail("记录不存在", 404)
    require_local_agent(db, run.agent_id)
    if run.owner_id != actor.id:
        fail("运行不存在", 404)


def run_access(db, actor, identity, manage=False):
    run = db.get(MatrixRun, identity)
    require_run_access(db, actor, run)
    return run


def run_view(db, run, item_ids=None, *, frozen=None, actor=None):
    from . import listing

    require_local_agent(db, run.agent_id)
    if frozen is None:
        frozen = run.frozen
    query = select(MatrixItem).where(MatrixItem.run_id == run.id)
    if item_ids is not None: query = query.where(MatrixItem.id.in_(item_ids))
    items = db.scalars(query.order_by(MatrixItem.id)).all()
    attempts = db.scalars(select(MatrixAttempt).where(MatrixAttempt.item_id.in_([i.id for i in items])).order_by(MatrixAttempt.item_id, MatrixAttempt.number)).all()
    shops = {shop.id: shop for shop in db.scalars(select(MatrixShop).where(MatrixShop.id.in_([i.shop_id for i in items if i.shop_id])))}
    frozen_envs = {e["id"]: e for e in frozen.get("environments") or []}
    current_attempts = {a.id: a for a in attempts if any(i.attempt_id == a.id for i in items)}
    latest_events = select(func.max(MatrixEvent.id)).where(
        MatrixEvent.run_id == run.id, MatrixEvent.attempt_id.in_(current_attempts),
        MatrixEvent.kind.in_(("progress", "claimed", "item.result"))
    ).group_by(MatrixEvent.attempt_id, MatrixEvent.kind)
    execution_events = {(e.attempt_id, e.kind): e for e in db.scalars(
        select(MatrixEvent).where(MatrixEvent.id.in_(latest_events)))} if current_attempts else {}
    views = []
    for item in items:
        view = item_view(item)
        env = frozen_envs.get(item.environment_id, {})
        tasks = frozen["config"]["tasks"]
        if actor and listing.TASK in tasks:
            denial, _ = listing.retry_status(db, item, run, actor, tasks, env)
            view["can_retry_listing"] = denial is None
            if denial is None:
                view["listing_retry_revision"] = listing.retry_revision(item)
            elif denial[0] == 410:
                view["error"] = denial[1]
        attempt = current_attempts.get(item.attempt_id)
        progress = execution_events.get((item.attempt_id, "progress")) or execution_events.get((item.attempt_id, "claimed"))
        result = execution_events.get((item.attempt_id, "item.result"))
        if result and result.payload.get("status") != item.status:
            result = None
        stopped = item.status in TERMINAL or item.status == "awaiting_attention"
        stop_stage = (result.payload.get("stage") if result else None) or (progress.payload.get("stage") if progress else None)
        not_started = item.status == "queued" or (item.status == "cancelled" and stop_stage == "queued")
        view["execution"] = {
            "started_at": instant(attempt.started_at) if attempt and not not_started else None,
            "ended_at": instant(result.created_at) if result and stopped and not not_started else None,
            "stop_stage": stop_stage if stopped else None,
        }
        shop = shops.get(item.shop_id)
        view.update(environment_name=env.get("name"), container_code=env.get("container_code"), site=env.get('site'),
            shop_type=env.get('shop_type', 'cross_border'),
            shop={"name": shop.name, "external_id": shop.external_id, "site": shop.site} if shop else None,
            attempts=[{"id": a.id, "number": a.number, "status": a.status, "started_at": instant(a.started_at)} for a in attempts if a.item_id == item.id])
        views.append(view)
    agent = db.get(HubAgent, run.agent_id)
    owner = db.get(User, run.owner_id)
    version = db.scalar(select(MatrixPlanVersion).where(MatrixPlanVersion.plan_id==run.plan_id,MatrixPlanVersion.revision==run.plan_revision))
    scheduled = db.scalar(select(MatrixFire.id).where(MatrixFire.run_id==run.id).limit(1)) is not None
    executor = frozen.get("executor") or {}
    return {"id": run.id, "plan_id": run.plan_id, "plan_revision": run.plan_revision, "owner_id": run.owner_id, "agent_id": run.agent_id,
        "status": run.status, "stop_requested": run.stop_requested, "created_at": instant(run.created_at), "completed_at": instant(run.completed_at),
        "plan_name": version.payload.get("name") if version else None, "operation_name": frozen.get("operation_name"), "trigger": "scheduled" if scheduled else "manual", "device_name": agent.name if agent else None,
        "owner_name": owner.name if owner else None,
        "executor": {key: executor.get(key) for key in ("agent_version", "plugin_version", "plugin_digest")},
        "tasks": frozen["config"]["tasks"], "collection_steps": frozen["config"].get("collection_steps"), "items": views}


def event(db, item, kind, payload, source_id=None):
    attempt_id = item.attempt_id
    if source_id and attempt_id:
        old = db.scalar(select(MatrixEvent).where(MatrixEvent.attempt_id == attempt_id, MatrixEvent.source_id == source_id))
        if old:
            if old.payload not in (payload, {**payload, "item_id": item.id}) or old.kind != kind: fail("事件幂等内容不一致")
            return old
    seq = (db.scalar(select(func.max(MatrixEvent.seq)).where(MatrixEvent.run_id == item.run_id)) or 0) + 1
    row = MatrixEvent(run_id=item.run_id, attempt_id=attempt_id, source_id=source_id or secrets.token_hex(16), seq=seq, kind=kind, payload={**payload, "item_id": item.id})
    db.add(row); db.flush()
    return row


def recompute(db, run):
    db.flush()
    states = db.scalars(select(MatrixItem.status).where(MatrixItem.run_id == run.id)).all()
    if "awaiting_attention" in states: run.status = "awaiting_attention"
    elif any(s in {"running", "queued"} for s in states): run.status = "running" if "running" in states else "queued"
    elif all(s == "succeeded" for s in states): run.status = "succeeded"
    elif all(s == "cancelled" for s in states): run.status = "cancelled"
    elif all(s == "failed" for s in states): run.status = "failed"
    else: run.status = "partial_success"
    if not any(s in ACTIVE for s in states): run.completed_at = utcnow()


def release_guard(db, item):
    from . import flash_sales
    env = db.get(MatrixEnvironment, item.environment_id)
    lock = hub.runtime_guard(db, item.company_id, env.container_code)
    if lock and lock.matrix_item_id == item.id:
        lock.matrix_item_id = flash_sales.pending_lock_item_id(
            db, env, excluding=item.id, preferred=item.result.get("previous_flash_lock_item_id"))
        if lock.task_id == item.upload_task_id: lock.task_id = None


def collection_step_done(item, step):
    if step in ("product_list", "analysis", "ads"):
        return bool(item.result.get(step + "_saved_at"))
    if step == "products":
        return item.collection_status == "committed"
    if step == "orders":
        return bool(item.result.get("order_sync"))
    return bool(item.result.get("settlement_sync", {}).get("complete"))


def require_collection_step(item, run, step):
    selected = run.frozen["config"].get("collection_steps")
    if selected is None and step in ("analysis", "product_list", "ads"):
        fail("任务未选择独立采集步骤", 403)
    if selected is not None and (step not in selected or step not in item.result.get("collection_retry_steps", selected)):
        fail("本次执行未选择该采集步骤", 403)


def has_saved_result(item):
    return bool(item.submission == "confirmed" or item.collection_status == "committed"
        or item.result.get("flash_sale", {}).get("complete") or item.result.get("settlement_sync", {}).get("batches")
        or item.result.get("ads_saved_at") or item.result.get("order_sync"))


def collection_result(db, item, run, message):
    from . import listing

    config = run.frozen["config"]
    pending = [step for step in config["collection_steps"] if not collection_step_done(item, step)]
    states = dict(item.result.get("collection_progress", {}))
    for step in pending:
        if states.get(step, {}).get("status") == "running":
            states[step] = {"status": "failed", "error": message}
    item.result = {**item.result, "collection_progress": states}
    listing_done = listing.TASK not in config["tasks"] or listing.succeeded(item)
    from . import flash_sales
    flash_done = not set(config["tasks"]) & {flash_sales.TASK, flash_sales.COLLECT_TASK} or (
        item.result.get("flash_sale", {}).get("complete") and not flash_sales.has_failures(db, item.id))
    if not pending and listing_done and flash_done:
        return "succeeded"
    return "partial_success" if has_saved_result(item) else "failed"


def export_result(item, tasks, status):
    if status not in TERMINAL and status != "awaiting_attention":
        return status
    if tasks == [ORDERS_TASK] and item.result.get("order_sync"):
        return "succeeded"
    if tasks == [REPORTS_TASK] and item.result.get("order_sync"):
        if item.result.get("settlement_sync", {}).get("complete"):
            return "succeeded"
        if status in {"failed", "awaiting_attention"}:
            return "partial_success"
    if tasks == [SETTLEMENT_TASK]:
        receipt = item.result.get("settlement_sync", {})
        if receipt.get("complete"):
            return "succeeded"
        if receipt.get("batches") and status in {"failed", "awaiting_attention"}:
            return "partial_success"
    return status


def sweep(db, company_id=None):
    from . import attention, flash_sales, listing

    query = select(MatrixItem.company_id, MatrixItem.id).join(MatrixAttempt, MatrixAttempt.id == MatrixItem.attempt_id).where(
        MatrixItem.status == "running", MatrixAttempt.lease_until <= utcnow())
    if company_id is not None: query = query.where(MatrixItem.company_id == company_id)
    candidates = db.execute(query.order_by(MatrixItem.company_id, MatrixItem.id)).all()
    for company_id, identity in candidates:
        guard(db, company_id)
        item = hub.lock_row(db, MatrixItem, identity)
        attempt = hub.lock_row(db, MatrixAttempt, item.attempt_id)
        if item.status != "running" or attempt.lease_until > utcnow(): continue
        run = db.get(MatrixRun, item.run_id)
        tasks = run.frozen["config"]["tasks"]
        if (listing.TASK in tasks and item.submission not in {"request_sent", "unknown"}
                and not flash_sales.has_unresolved(db, item.id)):
            message = "连接器失联，已保存的文件和结果可继续使用"
            if run.frozen["config"].get("collection_steps"):
                item.status = item.stage = collection_result(db, item, run, message)
            else:
                attention.settle(db, item, run)
            attempt.status = item.status
            item.error = None if item.status == "succeeded" else message
            if item.upload_task_id and item.submission == "not_started":
                task = db.get(HubUploadTask, item.upload_task_id)
                if task and task.status in {"queued", "running"}:
                    if task.status == "running":
                        hub.finish_attempt(db, task, "failed")
                    task.status, task.stage, task.failure_reason = "failed", "connection_lost", message
                    task.claim_token = task.lease_expires_at = None
            release_guard(db, item)
            event(db, item, "lease.expired", {"status": item.status, "message": item.error or "结果已保存"})
            recompute(db, run)
            continue
        if (run.frozen["config"].get("collection_steps")
                and (not item.upload_task_id or item.submission == "confirmed")
                and item.submission not in {"request_sent", "unknown"}):
            from . import flash_sales
            if not flash_sales.has_unresolved(db, item.id):
                message = "连接器失联，已保存的数据可继续使用"
                result = collection_result(db, item, run, message)
                item.status = item.stage = attempt.status = result
                item.error = None if result == "succeeded" else message
                release_guard(db, item)
                event(db, item, "lease.expired", {"status": result, "message": item.error or "采集结果已保存"})
                recompute(db, run)
                continue
        if run.frozen["config"].get("products_only"):
            committed = item.collection_status == "committed"
            item.status = item.stage = attempt.status = "succeeded" if committed else "failed"
            item.error = None if committed else "连接器失联，请重新同步商品"
            release_guard(db, item)
            event(db, item, "lease.expired", {"status": item.status, "message": item.error or "商品快照已保存"})
            recompute(db, run)
            continue
        if tasks in ([SETTLEMENT_TASK], [ORDERS_TASK], [REPORTS_TASK]):
            item.status = item.stage = attempt.status = export_result(item, tasks, "failed")
            item.error = None if item.status == "succeeded" else "连接器失联，已保存的报表可继续使用，请重试同步"
            release_guard(db, item)
            event(db, item, "lease.expired", {"status": item.status, "message": item.error or "报表已保存"})
            recompute(db, run)
            continue
        if (item.result.get("collect_reports") and item.collection_status == "committed"
                and ("listing.catalog" not in tasks or item.submission == "confirmed")):
            from . import flash_sales
            if not flash_sales.has_unresolved(db, item.id):
                item.status = item.stage = attempt.status = "partial_success"
                item.error = "连接器失联，已保存的采集和报表数据可继续使用"
                release_guard(db, item)
                event(db, item, "lease.expired", {"status": item.status, "message": item.error})
                recompute(db, run)
                continue
        if run.frozen["config"].get("manual_flash_recheck"):
            from . import flash_sales
            renewals = flash_sales.rows(db, item.id, lock=True)
            if all(row.stage in flash_sales.TERMINAL for row in renewals):
                env = db.get(MatrixEnvironment, item.environment_id)
                if item.result.get("previous_flash_lock_item_id") or flash_sales.pending_lock_item_id(db, env, excluding=item.id):
                    summary = item.result.get("flash_sale", {})
                    has_failures = summary.get("blocked") or any(row.stage in {"failed", "cancelled"} for row in renewals)
                    if summary.get("complete") and not has_failures:
                        result = "succeeded"
                    else:
                        result = "partial_success" if any(row.stage == "published" for row in renewals) else "failed"
                    item.status = item.stage = attempt.status = result
                    item.error = None if result == "succeeded" else "复核任务失联，请查看已保存的活动结果"
                    release_guard(db, item)
                    event(db, item, "lease.expired", {"status": result, "message": item.error or "复核结果已保存"})
                    recompute(db, run)
                    continue
        item.status, item.stage, item.error = "awaiting_attention", "connection_lost", "执行器失联，请核对提交及采集状态"
        attempt.status = "awaiting_attention"
        if item.submission == "request_sent": item.submission = "unknown"
        if item.upload_task_id:
            task = db.get(HubUploadTask, item.upload_task_id)
            task.status, task.stage, task.claim_token, task.lease_expires_at = "awaiting_attention", "connection_lost", None, None
        event(db, item, "lease.expired", {"message": item.error})
        recompute(db, run)
    db.commit()


def claim(db, agent, item_id):
    guard(db, agent.company_id); enabled(db, agent.company_id)
    device = db.get(MatrixDevice, agent.id)
    item = db.get(MatrixItem, item_id)
    if not item or item.company_id != agent.company_id or item.agent_id != agent.id: fail("任务不存在", 404)
    run = db.get(MatrixRun, item.run_id); env = db.get(MatrixEnvironment, item.environment_id)
    permissions.require_tasks(db, db.get(User, agent.user_id), run.frozen["config"]["tasks"])
    retransmit = item.result.get("retransmit_only", False)
    if run.owner_id != agent.user_id or not device or device.paused or device.local_paused or not retransmit and not device.hub_connected: fail("设备当前不可领取")
    if item.status != "queued" or run.stop_requested: fail("任务已领取或已取消")
    if not agent.last_seen_at or agent.last_seen_at < utcnow() - timedelta(seconds=45): fail("设备已离线")
    if not retransmit and env.hub_identity != device.hub_identity: fail("Hub身份已变更")
    target = frozen_target(run, item)
    key = profile_key(target)
    if not retransmit and not key: fail('站点或店铺类型不受支持', 422)
    config = run.frozen["config"]
    tasks = config["tasks"]
    collection_retry = item.result.get("collection_retry_steps")
    steps = collection_retry or config.get("collection_steps")
    expected_executor = item.result.get("attention_executor") or run.frozen.get("executor")
    actual_executor = executor_snapshot(device)
    if not retransmit and expected_executor and expected_executor != actual_executor: reject_queued(db, item, "执行器或插件版本已变化，请重新预览创建运行")
    if run.frozen["config"].get("manual_flash_selection") and not device.update_state.get("manual_flash_selection"):
        reject_queued(db, item, "执行设备需要更新连接器才能手动续期所选活动")
    if run.frozen["config"].get("manual_flash_recheck") and not device.update_state.get("manual_flash_recheck"):
        reject_queued(db, item, "执行设备需要更新连接器才能逐条复核所选活动")
    products_only = run.frozen["config"].get("products_only") is True
    if not retransmit and products_only and not device.update_state.get("products_only"):
        reject_queued(db, item, "请更新本机连接器后重新同步商品")
    if not retransmit and env.revision != target["revision"]: reject_queued(db, item, "环境已变化，请重新创建运行")
    access = db.scalar(select(MatrixAccess).where(MatrixAccess.agent_id == agent.id, MatrixAccess.environment_id == env.id, MatrixAccess.available.is_(True)))
    if not retransmit and (not access or access.seen_at < utcnow() - timedelta(minutes=5)): fail("目录已过期，请先完整同步")
    if not retransmit and steps and not collection_steps_supported(device, steps, key, target["container_code"]):
        reject_queued(db, item, "请更新连接器以执行所选采集步骤")
    for task in execution_tasks(config, collection_retry):
        if not retransmit and not device_supports(device, task, key, target['container_code']): fail("设备能力已变化，请更新连接器或重新预览")
    collect_reports = (not retransmit and not products_only and not steps and "shop.collect" in tasks
                       and device_supports(device, COLLECTION_REPORTS_CAPABILITY, key, target["container_code"]))
    if not retransmit and item.result.get("collect_reports") and not collect_reports:
        fail("继续同步订单和结算单需要更新连接器")
    if not retransmit and not collection_retry and "listing.catalog" in tasks:
        enabled(db, agent.company_id, True)
        strategy = run.frozen.get('strategies', {}).get(key)
        if not strategy or not strategy.get('strategy_id'):
            reject_queued(db, item, '缺少该店铺类型的货盘策略，请重新预览')
    if db.scalar(select(MatrixItem.id).where(MatrixItem.agent_id == agent.id, MatrixItem.status == "running")) or db.scalar(select(HubUploadTask.id).where(HubUploadTask.agent_id == agent.id, HubUploadTask.status == "running")):
        fail("设备正在执行其他任务")
    from .attention import active as active_checks
    for check in active_checks(db, company_id=agent.company_id):
        checked_item = db.get(MatrixItem, check.item_id)
        if check.agent_id == agent.id or check.company_id == agent.company_id and db.get(MatrixEnvironment, checked_item.environment_id).container_code == env.container_code:
            fail('设备或环境正在进行只读检查')
    lock = hub.runtime_guard(db, agent.company_id, env.container_code, create=True)
    from . import flash_sales
    if lock.task_id:
        fail("环境已被其他任务占用")
    previous_id = lock.matrix_item_id or flash_sales.pending_lock_item_id(db, env, excluding=item.id)
    if previous_id:
        if not flash_sales.can_take_flash_lock(db, previous_id, item, run):
            if lock.matrix_item_id is None:
                # 旧版本可能已丢失环境锁，领取任务前按待核对台账补回。
                lock.matrix_item_id = previous_id
                db.commit()
            fail("环境已被其他任务占用")
        item.result = {**item.result, "previous_flash_lock_item_id": previous_id}
    raw = secrets.token_urlsafe(32)
    lock.fencing += 1
    attempt = MatrixAttempt(item_id=item.id, agent_id=agent.id, number=(db.scalar(select(func.max(MatrixAttempt.number)).where(MatrixAttempt.item_id == item.id)) or 0)+1,
        token_hash=digest(raw), fencing=lock.fencing, lease_until=utcnow()+timedelta(seconds=90))
    db.add(attempt); db.flush()
    item.attempt_id, item.status, item.stage = attempt.id, "running", "prechecking"
    if collect_reports:
        item.result = {**item.result, "collect_reports": True}
    lock.matrix_item_id = item.id
    run.status = "running"
    event(db, item, "claimed", {"stage": item.stage, **actual_executor})
    db.commit()
    config=copy.deepcopy(run.frozen['config'])
    if config.get('selected_flash_ids') is not None:
        config['flash_sale_targets']=[{'external_id':a.external_id,'name':a.name} for a in db.scalars(
            select(MatrixFlashActivity).where(MatrixFlashActivity.company_id==agent.company_id,
                MatrixFlashActivity.environment_id==item.environment_id, MatrixFlashActivity.shop_type==target.get('shop_type', 'cross_border'),
                MatrixFlashActivity.id.in_(config['selected_flash_ids'])))]
    attention_renewals = []
    if item.result.get('attention_resume'):
        attention_renewals = [flash_sales.view(db, row) for row in flash_sales.rows(db, item.id)
            if row.stage not in flash_sales.TERMINAL
            and (not item.result.get('attention_direct_resume') or not flash_sales.is_unstarted(item, row))]
    return {"item": item_view(item), "attempt_id": attempt.id, "claim_token": raw, "fencing": attempt.fencing, "environment": target,
        "tasks": tasks, "config": config, "lease_seconds": 90,
        "attention_renewals": attention_renewals}


def reject_queued(db, item, message):
    item.status, item.stage, item.error = "failed", "precheck_failed", message
    event(db, item, "precheck.failed", {"message": message})
    recompute(db, db.get(MatrixRun, item.run_id))
    db.commit()
    fail(message)


def cancel_queued(db, item, message):
    item.status, item.stage, item.error = 'cancelled', 'cancelled', message
    if item.upload_task_id and item.submission == 'not_started':
        task = db.get(HubUploadTask, item.upload_task_id)
        if task and task.status == 'queued':
            task.status, task.stage, task.completed_at = 'cancelled', 'cancelled', utcnow()
            task.claim_token = task.lease_expires_at = None
    release_guard(db, item)
    event(db, item, 'item.result', {'status':'cancelled', 'stage':'queued', 'message':message})


def checked_attempt(db, agent, item_id, payload, allow_attention=False, *, load_frozen=True):
    guard(db, agent.company_id)
    item = db.get(MatrixItem, item_id)
    if not item or item.company_id != agent.company_id or item.agent_id != agent.id: fail("任务不存在", 404)
    attempt = db.get(MatrixAttempt, item.attempt_id) if item.attempt_id else None
    run_options = () if load_frozen else (load_only(MatrixRun.owner_id, MatrixRun.stop_requested, raiseload=True),)
    run = db.get(MatrixRun, item.run_id, options=run_options)
    env = db.get(MatrixEnvironment, item.environment_id)
    device = db.get(MatrixDevice, agent.id)
    lock = hub.runtime_guard(db, agent.company_id, env.container_code)
    if not attempt or not hmac.compare_digest(attempt.token_hash, digest(payload.claim_token)) or attempt.fencing != payload.fencing or attempt.agent_id != agent.id:
        fail("领取凭证已失效")
    if not lock or lock.matrix_item_id != item.id or lock.fencing != attempt.fencing or attempt.status != "running" or attempt.lease_until <= utcnow() or item.status != "running":
        fail("租约已失效，请核对平台")
    if run.owner_id != agent.user_id or not device or not item.result.get("retransmit_only") and device.hub_identity != env.hub_identity: fail("设备身份已变化")
    if not item.result.get("retransmit_only") and not db.scalar(select(MatrixAccess.id).where(MatrixAccess.agent_id == agent.id, MatrixAccess.environment_id == env.id, MatrixAccess.available.is_(True))):
        fail("环境访问权限已撤销，禁止继续执行")
    return item, attempt, run


def bind_environment_target(db, agent, item_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    permissions.require_tasks(db, db.get(User, agent.user_id), run.frozen["config"]["tasks"])
    env = db.get(MatrixEnvironment, item.environment_id)
    target = frozen_target(run, item)
    if not profile_key(target): fail('站点或店铺类型不受支持', 422)
    if env.revision != target["revision"]: fail('执行环境已变化，请重新创建运行')
    shop_type = target.get('shop_type', 'cross_border')
    shop = db.scalar(select(MatrixShop).where(MatrixShop.company_id==agent.company_id, MatrixShop.environment_id==env.id, MatrixShop.shop_type==shop_type))
    if shop_type == 'local' and (not payload.seller_id or shop and shop.verified_seller_id not in (None, payload.seller_id)):
        fail('本土店的平台身份未确认或与历史绑定不一致，请核对 HubStudio 环境')
    if not shop:
        shop = MatrixShop(company_id=agent.company_id, environment_id=env.id, external_id=None, site=target["site"], shop_type=shop_type, name=env.name)
        db.add(shop); db.flush()
    shop.name, shop.site = env.name, target["site"]
    if shop_type == 'local': shop.verified_seller_id = payload.seller_id
    env.shop_id, item.shop_id = shop.id, shop.id
    identity = {"site": target["site"], "environment_id": env.id, "name": env.name}
    if shop_type == 'local': identity['shop_type'] = shop_type
    event(db, item, "environment.bound", {"environment_id": env.id, "message": "采集和上品结果按所选环境归档"})
    db.commit()
    return {"shop_id": shop.id, "identity": identity}


def bind_identity(db, agent, item_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    env = db.get(MatrixEnvironment, item.environment_id)
    target = frozen_target(run, item)
    site, shop_type = target['site'], target.get('shop_type', 'cross_border')
    if shop_type == 'local': fail('本土店请使用环境绑定接口', 422)
    identity = payload.identity
    if identity.site != site: fail("平台站点与方案不一致")
    shop = db.scalar(select(MatrixShop).where(MatrixShop.company_id == agent.company_id, MatrixShop.site == site,
        MatrixShop.shop_type == shop_type, MatrixShop.external_id == identity.external_id))
    if not shop:
        shop = MatrixShop(company_id=agent.company_id, site=site, shop_type=shop_type, external_id=identity.external_id, name=identity.name)
        db.add(shop); db.flush()
    if env.shop_id and env.shop_id != shop.id: fail("店铺身份与历史绑定冲突，请人工核对")
    env.shop_id, env.observed_site, item.shop_id, shop.name = shop.id, site, shop.id, identity.name
    event(db, item, "identity.confirmed", {"shop_id": shop.id, "site": site})
    db.commit()
    return {"shop_id": shop.id}


def report(db, agent, item_id, payload):
    from . import flash_sales, listing

    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    requested = payload.status
    tasks = run.frozen["config"]["tasks"]
    if listing.TASK in tasks and item.submission == "not_started" and not item.result.get("collection_retry_steps"):
        issue = payload.listing_issue
        if not issue and "此文件已存在" in payload.message:
            issue = "duplicate_file"  # 旧连接器尚未上报结构化原因。
        if issue:
            item.result = {**item.result, "listing_issue": issue}
            if issue == "duplicate_file" and item.upload_task_id:
                item.submission = "unknown"
    if item.submission == "rejected" and requested in {"awaiting_attention", "succeeded"}:
        requested = "partial_success" if has_saved_result(item) else "failed"
    requested = export_result(item, tasks, requested)
    collect_reports = item.result.get("collect_reports") is True
    if requested == "failed" and collect_reports and item.collection_status == "committed":
        requested = "partial_success"
    if flash_sales.has_unresolved(db, item.id): requested = "awaiting_attention"
    if item.submission in {"request_sent", "unknown"}: requested = "awaiting_attention"
    explicit = run.frozen["config"].get("collection_steps")
    if explicit and requested not in {"awaiting_attention", "cancelled"}:
        requested = collection_result(db, item, run, payload.message)
    if requested == "succeeded" and not explicit:
        require_collection_reports = collect_reports and not item.result.get("report_skip_reason")
        if (ORDERS_TASK in tasks or REPORTS_TASK in tasks or require_collection_reports) and not item.result.get("order_sync"):
            fail("订单报表尚未保存")
        if (SETTLEMENT_TASK in tasks or REPORTS_TASK in tasks or require_collection_reports) and not item.result.get("settlement_sync", {}).get("complete"):
            fail("结算单同步尚未完整提交")
        if any(t in tasks for t in ("promotion.flash_sale.renew","promotion.flash_sale.collect")):
            if not item.result.get("flash_sale", {}).get("complete"): fail("秒杀续期缺少完整扫描及完成回执")
            if flash_sales.has_failures(db, item.id):
                requested = "partial_success" if (item.result["flash_sale"].get("succeeded",0)>0 or item.submission=="confirmed" or item.collection_status=="committed") else "failed"
        if listing.TASK in tasks and item.submission != "confirmed": fail("上品缺少持久化确认")
        if listing.TASK in tasks and not listing.succeeded(item):
            requested = "partial_success"
        if "shop.collect" in tasks and item.collection_status != "committed": fail("采集数据尚未提交")
        if "shop.collect" in tasks:
            from .models import MatrixCollection
            snap = db.scalar(select(MatrixCollection).where(MatrixCollection.item_id == item.id, MatrixCollection.status == "committed").order_by(MatrixCollection.id.desc()))
            if snap and snap.quality.get("optional_errors"): requested = "partial_success"
    if requested == "partial_success" and not has_saved_result(item):
        requested = "failed"
    message = payload.message
    if item.result.get("listing_issue") == "file_unavailable":
        message = listing.FILE_UNAVAILABLE
    elif item.result.get("listing_issue") == "duplicate_file" and item.submission == "unknown":
        message = "平台提示文件已存在，请核对原店铺的上传记录"
    elif item.submission == "rejected" and payload.status == "awaiting_attention":
        message = "平台拒绝本次导入的全部商品"
    if requested == "succeeded" and tasks in ([ORDERS_TASK], [SETTLEMENT_TASK], [REPORTS_TASK]):
        message = {ORDERS_TASK: "订单报表已保存", SETTLEMENT_TASK: "所有结算报表已保存",
                   REPORTS_TASK: "订单和结算报表已保存"}[tasks[0]]
    flash_summary=item.result.get('flash_sale',{})
    blocked=flash_summary.get('blocked',[])
    if blocked and any(t in tasks for t in ('promotion.flash_sale.renew','promotion.flash_sale.collect')):
        message=(f"秒杀续期已完成 {item.result.get('flash_sale',{}).get('succeeded',0)} 个，受阻 {len(blocked)} 个："+'；'.join(b['reason'] for b in blocked))[:500]
    elif tasks==['promotion.flash_sale.renew'] and payload.status=='succeeded' and flash_summary.get('complete'):
        message=f"秒杀活动检查完成：已续期 {flash_summary.get('succeeded',0)} 个，失败 {flash_summary.get('failed',0)} 个，跳过 {flash_summary.get('skipped',0)} 个"
    final_stage = item.stage
    item.status, item.error = requested, None if requested == "succeeded" else message or None
    if requested == "awaiting_attention" and item.submission == "request_sent": item.submission = "unknown"
    item.stage = requested
    attempt.status = requested
    if item.upload_task_id:
        task = db.get(HubUploadTask, item.upload_task_id)
        if task and task.status in {"queued", "running"}:
            upload_status = "awaiting_attention" if requested == "awaiting_attention" else "failed"
            if task.status == "running":
                hub.finish_attempt(db, task, upload_status)
            task.status = upload_status
            task.stage, task.failure_reason = item.stage, item.error
            task.claim_token, task.lease_expires_at = None, None
    if requested != "awaiting_attention": release_guard(db, item)
    event(db, item, "item.result", {"status": requested, "message": message, "stage": final_stage})
    recompute(db, run); db.commit()
    return item_view(item)
