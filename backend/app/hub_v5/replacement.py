"""平台管理员预览并确认离线设备的排队迁移或整机替换。"""
from datetime import timedelta
from sqlalchemy import select
from pydantic import PositiveInt, Field
from ..models import HubAgent, HubUploadTask, User
from ..supply_common import digest
from . import service as s, permissions, flash_sales
from .models import (MatrixAttempt, MatrixAccess, MatrixAttentionCheck, MatrixDevice, MatrixEnvironment,
                     MatrixItem, MatrixPlan, MatrixPlanVersion, MatrixRun)
from .schemas import Input, COLLECTION_REPORTS_CAPABILITY


class Transfer(Input):
    target_id: PositiveInt
    replace: bool = False
    confirmation: str | None = Field(None, min_length=64, max_length=64)


def validate_config(device, env, config, retry=None):
    key = s.PROFILE_KEYS.get((s.environment_site(env), env.shop_type))
    required = ("manual_flash_selection", "manual_flash_recheck", "products_only", "collection_steps")
    if (not key or (config.get("collection_steps") and not s.collection_steps_supported(
            device, retry or config["collection_steps"], key, env.container_code))
            or any(config.get(k) and not device.update_state.get(k) for k in required)
            or any(not s.device_supports(device, task, key, env.container_code)
                   for task in s.execution_tasks(config, retry))):
        s.fail(f"目标设备不支持环境 {env.name} 所需的操作，请更新连接器或重新预览")


def transfer(db, actor, source_id, payload):
    s.guard(db, actor.company_id)
    s.enabled(db, actor.company_id)
    old, new = [s.owned(db, HubAgent, identity, actor) for identity in (source_id, payload.target_id)]
    if old.id == new.id or old.user_id != new.user_id:
        s.fail("只允许在同一成员的不同设备间迁移")
    owner = s.owned(db, User, new.user_id, actor)
    permissions.require_access(db, owner)
    previous, device = [db.get(MatrixDevice, agent.id) for agent in (old, new)]
    if not previous or not device or not device.hub_identity or previous.hub_identity != device.hub_identity:
        s.fail("请先确认两台设备属于同一 Hub 团队")
    now = s.utcnow()
    cutoff = now - timedelta(minutes=5)
    if old.is_active and old.last_seen_at and old.last_seen_at >= now - timedelta(seconds=45):
        s.fail("原设备已在线，请先核对执行状态")
    if not new.is_active or not new.last_seen_at or new.last_seen_at < now - timedelta(seconds=45):
        s.fail("目标设备不在线")
    if device.paused or device.local_paused or not device.hub_connected or not device.sync_at or device.sync_at <= cutoff:
        s.fail("请恢复目标设备接收、连接 HubStudio 并完整同步环境")
    s.require_stable(device)
    if (db.scalar(select(MatrixItem.id).where(MatrixItem.agent_id == old.id,
            (MatrixItem.status.in_(("running","awaiting_attention"))) | MatrixItem.submission.in_(("unknown","request_sent"))))
        or db.scalar(select(MatrixAttempt.id).where(MatrixAttempt.agent_id == old.id,
            MatrixAttempt.status == "running", MatrixAttempt.lease_until > now))
        or db.scalar(select(HubUploadTask.id).where(HubUploadTask.agent_id == old.id, HubUploadTask.status.in_(s.ACTIVE)))
        or db.scalar(select(MatrixAttentionCheck.id).where(MatrixAttentionCheck.agent_id == old.id,
            MatrixAttentionCheck.status.in_(("queued","running")), MatrixAttentionCheck.expires_at > now))):
        s.fail("原设备有执行中、待核对或上品任务，请先处理")
    queued = list(db.scalars(select(MatrixItem).where(MatrixItem.company_id == actor.company_id,
        MatrixItem.agent_id == old.id, MatrixItem.status == "queued").order_by(MatrixItem.id)))
    plans = list(db.scalars(select(MatrixPlan).where(MatrixPlan.company_id == actor.company_id,
        MatrixPlan.agent_id == old.id, MatrixPlan.deleted.is_(False)).order_by(MatrixPlan.id))) if payload.replace else []
    if not queued and not plans and (not payload.replace or not old.is_active):
        s.fail("没有可迁移的排队任务或设备")
    ids = {i.environment_id for i in queued}
    for plan in plans: ids.update(plan.config["environment_ids"])
    envs = {e.id:e for e in db.scalars(select(MatrixEnvironment).join(MatrixAccess,
        MatrixAccess.environment_id == MatrixEnvironment.id).where(MatrixEnvironment.company_id == actor.company_id,
        MatrixEnvironment.hub_identity == device.hub_identity, MatrixEnvironment.id.in_(ids),
        MatrixAccess.agent_id == new.id, MatrixAccess.available.is_(True), MatrixAccess.seen_at >= cutoff))}
    if ids != envs.keys(): s.fail("目标设备的环境权限不完整，请同步目录并核对团队")
    unresolved = set(db.scalars(select(flash_sales.Renewal.item_id).where(
        flash_sales.Renewal.company_id == actor.company_id, flash_sales.Renewal.item_id.in_([i.id for i in queued]),
        flash_sales.Renewal.stage.not_in(flash_sales.TERMINAL))))
    runs, snapshots = {}, {}
    for item in queued:
        if item.run_id not in runs:
            run = s.owned(db, MatrixRun, item.run_id, owner, "owner_id")
            if run.agent_id != old.id or run.stop_requested or run.status != "queued":
                s.fail(f"运行 #{run.id} 状态已变化，请刷新")
            runs[run.id] = run
            snapshots[run.id] = {e["id"]:e for e in run.frozen["environments"]}
        run, env = runs[item.run_id], envs[item.environment_id]
        if (item.submission != "not_started" or item.upload_task_id or item.supply_job_id
                or item.result.get("retransmit_only") or item.result.get("attention_resume")
                or item.id in unresolved):
            s.fail(f"任务项 #{item.id} 依赖原设备数据或已有提交记录，请在原设备核对")
        target = snapshots[run.id].get(env.id)
        if (not target or target.get("revision") != env.revision or target.get("container_code") != env.container_code
                or target.get("hub_identity") != env.hub_identity or target.get("shop_type") != env.shop_type
                or target.get("site") != s.environment_site(env)):
            s.fail(f"环境 {env.name} 已变化，请重新预览创建运行")
        validate_config(device, env, run.frozen["config"], item.result.get("collection_retry_steps"))
        if item.result.get("collect_reports") and not s.device_supports(device, COLLECTION_REPORTS_CAPABILITY,
                                                                      s.profile_key(target), env.container_code):
            s.fail("目标设备不支持继续同步订单和结算单")
    for plan in plans:
        if plan.owner_id != owner.id: s.fail("计划归属已变化")
        operation = s.get_operation(db, owner, plan.config["operation_id"])
        for identity in plan.config["environment_ids"]:
            validate_config(device, envs[identity], operation.config)
    executor = s.executor_snapshot(device)
    summary = {"source_id": old.id, "target_id": new.id, "replace": payload.replace,
               "run_ids": list(runs), "item_ids": [i.id for i in queued], "plan_ids": [p.id for p in plans],
               "version": device.version}
    fingerprint = digest([actor.company_id, actor.id, owner.id, device.hub_identity, summary, executor,
        [(i.id, i.attempt_id, i.result) for i in queued], [(p.id,p.revision) for p in plans],
        sorted((e.id,e.revision) for e in envs.values())])
    if payload.confirmation is None:
        return {**summary, "confirmation": fingerprint}
    if payload.confirmation != fingerprint: s.fail("迁移范围或版本已变化，请重新预览")
    for run in runs.values():
        run.agent_id = new.id
        # 保留原始预览和已结束项，只有排队项使用管理员确认的目标执行器。
        s.audit(db, actor, "run.transfer", run.id, {"source_id": old.id, "target_id": new.id, **executor})
    for item in queued:
        item.agent_id = new.id
        item.result = {**item.result, "attention_executor": executor}
        s.event(db, item, "device.transferred", {"message": f"排队任务由设备 #{old.id} 迁移至 #{new.id}",
                                                 "source_id":old.id, "target_id":new.id, **executor})
    for plan in plans:
        plan.agent_id, plan.revision, plan.updated_at = new.id, plan.revision+1, now
        db.add(MatrixPlanVersion(plan_id=plan.id, revision=plan.revision, payload=s.plan_view(plan)))
    if payload.replace:
        old.is_active = False
        for access in db.scalars(select(MatrixAccess).where(MatrixAccess.agent_id == old.id)):
            access.available = False
    s.audit(db, actor, "device.replace" if payload.replace else "queue.transfer", old.id, summary)
    db.commit()
    return summary
