"""平台只读排障。按设备查队首，避免为每个排队环境重复查询。"""
from datetime import timedelta
from sqlalchemy import select, func
from ..models import HubAgent, HubRuntimeLock, HubUploadTask, User
from . import service as s, permissions
from .models import (MatrixAccess, MatrixAttentionCheck, MatrixCompany, MatrixDevice,
                     MatrixEnvironment, MatrixEvent, MatrixItem, MatrixRun)


def head_reason(db, agent, device, item, run, now):
    from . import flash_sales
    if not agent or agent.company_id != run.company_id or not agent.is_active:
        return "设备授权已撤销"
    if not device:
        return "等待连接器完成注册"
    if not agent.last_seen_at or agent.last_seen_at < now - timedelta(seconds=45):
        return "设备离线，等待原设备上线或迁移任务"
    if device.paused: return "管理端已暂停接收"
    if device.local_paused: return "本机已暂停接收"
    company = db.get(MatrixCompany, run.company_id)
    if not company or not company.enabled: return "公司未启用矩阵"
    config = run.frozen["config"]
    if agent.user_id != run.owner_id or not permissions.tasks_allowed(db, db.get(User, run.owner_id), config["tasks"]):
        return "设备归属或成员矩阵权限已变化"
    if run.stop_requested: return "已请求停止"
    running = db.scalar(select(MatrixItem.id).where(MatrixItem.agent_id == agent.id, MatrixItem.status == "running"))
    if running: return f"设备正在执行任务项 #{running}"
    upload = db.scalar(select(HubUploadTask.id).where(HubUploadTask.agent_id == agent.id, HubUploadTask.status == "running"))
    if upload: return f"设备正在执行上品任务 #{upload}"
    env = db.get(MatrixEnvironment, item.environment_id)
    if not env or env.company_id != run.company_id: return "环境已不可用"
    check = db.scalar(select(MatrixAttentionCheck.id).join(MatrixItem, MatrixItem.id == MatrixAttentionCheck.item_id)
        .join(MatrixEnvironment, MatrixEnvironment.id == MatrixItem.environment_id).where(
            MatrixAttentionCheck.company_id == run.company_id, MatrixAttentionCheck.status.in_(("queued", "running")),
            MatrixAttentionCheck.expires_at > now, (MatrixAttentionCheck.agent_id == agent.id) |
            ((MatrixAttentionCheck.status == "running") & (MatrixEnvironment.container_code == env.container_code))))
    if check: return f"等待只读检查 #{check} 完成"
    if not item.result.get("retransmit_only"):
        if not device.hub_connected: return "HubStudio 未连接，请检查登录与本地 API"
        if env.hub_identity != device.hub_identity: return "Hub 团队已变化"
        cutoff = now - timedelta(minutes=5)
        if not device.sync_at or device.sync_at <= cutoff: return "等待完整同步环境目录"
        expected = item.result.get("attention_executor") or run.frozen.get("executor")
        if expected and expected != s.executor_snapshot(device): return "连接器或插件版本已变化，请重新预览"
        target = next((e for e in run.frozen.get("environments", []) if e["id"] == env.id), {})
        if target.get("revision") != env.revision: return "环境已变化，请重新预览"
        if not db.scalar(select(MatrixAccess.id).where(MatrixAccess.agent_id == agent.id,
                MatrixAccess.environment_id == env.id, MatrixAccess.available.is_(True), MatrixAccess.seen_at >= cutoff)):
            return "环境授权失效或目录过期，请重新同步"
        if "ads" in (config.get("collection_steps") or []) and not device.update_state.get("ad_overview"):
            return "连接器不支持广告采集，请更新后重新预览"
        if {"product_list", "analysis"}.intersection(config.get("collection_steps") or []) and not device.update_state.get("split_products"):
            return "连接器不支持独立商品采集，请更新后重新预览"
        if any(config.get(k) and not device.update_state.get(k) for k in
               ("manual_flash_selection", "manual_flash_recheck", "products_only", "collection_steps")):
            return "连接器缺少所需功能，请更新后重新预览"
        key = s.profile_key(target) if target.get("site") else None
        if not key or any(not s.device_supports(device, task, key, env.container_code)
                          for task in s.execution_tasks(config, item.result.get("collection_retry_steps"))):
            return "连接器不支持所需任务或店铺类型"
    lock = db.scalar(select(HubRuntimeLock).where(HubRuntimeLock.company_id == run.company_id,
                                                  HubRuntimeLock.container_code == env.container_code))
    if lock and lock.task_id: return f"环境被上品任务 #{lock.task_id} 占用"
    previous = lock.matrix_item_id if lock else None
    previous = previous or flash_sales.pending_lock_item_id(db, env, excluding=item.id, read_only=True)
    if previous and not flash_sales.can_take_flash_lock(db, previous, item, run):
        return f"环境被任务项 #{previous} 占用，请核对执行结果"
    return "等待连接器领取"


def queue_status(db, company_id, run_ids):
    queued = db.execute(select(MatrixItem.id, MatrixItem.agent_id, MatrixItem.run_id, MatrixRun.created_at)
        .join(MatrixRun, MatrixRun.id == MatrixItem.run_id).where(MatrixItem.company_id == company_id,
        MatrixItem.run_id.in_(run_ids), MatrixItem.status == "queued").order_by(MatrixItem.id)).all()
    if not queued: return {}
    times = {}
    for payload, created in db.execute(select(MatrixEvent.payload, MatrixEvent.created_at).where(
            MatrixEvent.run_id.in_({r.run_id for r in queued}),
            MatrixEvent.kind.in_(("collection.retry", "listing.retry", "manual.resolve", "attention.resolved")))
            .order_by(MatrixEvent.id)):
        times[payload.get("item_id")] = created
    heads = dict(db.execute(select(MatrixItem.agent_id, func.min(MatrixItem.id)).where(
        MatrixItem.agent_id.in_({r.agent_id for r in queued}), MatrixItem.company_id == company_id,
        MatrixItem.status == "queued").group_by(MatrixItem.agent_id)).all())
    result, reasons, now = {}, {}, s.utcnow()
    for row in queued:
        head = heads[row.agent_id]
        if head not in reasons:
            agent = db.get(HubAgent, row.agent_id)
            item = db.get(MatrixItem, head)
            reason = head_reason(db, agent, db.get(MatrixDevice, row.agent_id), item, db.get(MatrixRun, item.run_id), now)
            reasons[head] = (reason, s.instant(agent.last_seen_at) if agent else None)
        reason, heartbeat = reasons[head]
        result[row.id] = {"reason": reason if row.id == head else f"前序任务项 #{head} · {reason}",
                          "since": s.instant(times.get(row.id, row.created_at)), "last_seen_at": heartbeat,
                          "run_id": row.run_id, "item_id": row.id}
    return result
