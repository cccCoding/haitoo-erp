"""矩阵货盘入队、固定文件与平台回执。"""
from datetime import timedelta
from sqlalchemy import func, inspect, select
from .. import hub
from ..models import SupplyJob, SupplyAgent, User, Company, Role, HubAgent, HubUploadTask, HubUploadAttempt
from ..supply_common import ACTIVE_STATES, digest, user_can_run
from ..supply_files import ExportMissingError, SupplyExportIntegrityError, read_supply_export
from . import permissions
from .models import MatrixAccess, MatrixAttempt, MatrixCompany, MatrixDevice, MatrixItem, MatrixRun, MatrixEnvironment
from .service import require_stable, guard, enabled, fail, checked_attempt, utcnow, event, frozen_target, profile_key, device_supports, release_guard

TASK = "listing.catalog"
FINAL_SUBMISSIONS = {"confirmed", "rejected"}
MAX_FILE_SIZE = 20 * 1024 * 1024
FILE_UNAVAILABLE = "原上品表格已过期或不可用"


def has_accepted(item):
    receipt = item.result.get("listing", {})
    return bool(receipt.get("accepted") or receipt.get("accepted_count"))


def succeeded(item):
    receipt = item.result.get("listing", {})
    return (item.submission == "confirmed" and not receipt.get("details_unverified")
            and not receipt.get("rejected") and (receipt.get("accepted_count") is None
            or receipt["accepted_count"] == receipt.get("imported_count")))


def valid_output(job):
    return (job.output_key and len(job.output_sha256 or "") == 64 and job.output_size
            and 0 < job.output_size <= MAX_FILE_SIZE and not job.output_deleted_at
            and job.link_count and 0 < job.link_count <= 50
            and job.output_expires_at and job.output_expires_at > utcnow())


def retry_revision(item):
    return digest([item.id, item.attempt_id, item.status, item.stage, item.submission,
                   item.supply_job_id, item.result.get("listing_issue"), item.result.get("listing_retry_count", 0)])


def retry_status(db, item, run, actor, tasks, target):
    """Return a denial (status, message), or the failed generation job to replace on claim."""
    from . import flash_sales

    if item.agent_id != run.agent_id:
        return (409, "该环境已更换设备，请核对原上品结果后重新预览"), None
    if actor.id != run.owner_id:
        return (403, "仅任务所有者可重试上品"), None
    if (TASK not in tasks or run.stop_requested or item.status not in {"failed", "partial_success", "awaiting_attention"}
            or item.submission != "not_started" or has_accepted(item)):
        return (409, "当前状态不能重试上品"), None
    if item.result.get("listing_issue") == "file_unavailable":
        return (410, FILE_UNAVAILABLE), None
    failed_job_id = None
    if item.supply_job_id:
        job = db.execute(select(SupplyJob.state, SupplyJob.output_key, SupplyJob.output_expires_at,
            SupplyJob.output_deleted_at, SupplyJob.output_sha256, SupplyJob.output_size,
            SupplyJob.snapshot["strategy"]["link_count"].as_integer().label("link_count"),
            SupplyJob.progress["listing_generation_retryable"].as_boolean().label("retryable")).where(
                SupplyJob.id == item.supply_job_id, SupplyJob.company_id == item.company_id,
                SupplyJob.user_id == run.owner_id)).one_or_none()
        if not job or (job.state == "completed" and not valid_output(job)):
            return (410, FILE_UNAVAILABLE), None
        if item.upload_task_id:
            task = db.get(HubUploadTask, item.upload_task_id)
            if (job.state != "completed" or not task or task.matrix_item_id != item.id
                    or task.supply_job_id != item.supply_job_id or task.export_sha256 != job.output_sha256
                    or task.export_size != job.output_size):
                return (410, FILE_UNAVAILABLE), None
        if job.state == "failed" and job.retryable and not job.output_key and not item.upload_task_id:
            failed_job_id = item.supply_job_id
        elif job.state not in (*ACTIVE_STATES, "completed"):
            return (409, item.error or "原货盘无法继续生成"), None
    elif item.upload_task_id:
        return (410, FILE_UNAVAILABLE), None

    company = db.get(MatrixCompany, item.company_id)
    if not company or not company.enabled or not permissions.tasks_allowed(db, actor, tasks):
        return (403, "当前没有自动上品权限"), None
    env = db.get(MatrixEnvironment, item.environment_id)
    agent, device = db.get(HubAgent, item.agent_id), db.get(MatrixDevice, item.agent_id)
    profile = profile_key(target) if target else None
    if (not agent or not agent.is_active or agent.user_id != run.owner_id or agent.company_id != item.company_id
            or not device or not env or not profile or env.revision != target["revision"]
            or env.hub_identity != device.hub_identity or env.container_code != target["container_code"]
            or not device_supports(device, TASK, profile, env.container_code)
            or not db.scalar(select(MatrixAccess.id).where(MatrixAccess.agent_id == item.agent_id,
                MatrixAccess.environment_id == env.id, MatrixAccess.available.is_(True)))):
        return (409, "原设备或店铺已不可执行上品"), None
    attempt = db.get(MatrixAttempt, item.attempt_id) if item.attempt_id else None
    if (attempt and attempt.status == "running" and attempt.lease_until > utcnow()) or flash_sales.has_unresolved(db, item.id):
        return (409, "请先处理本店铺的未完成操作"), None
    return None, failed_job_id


def queue_retry(db, item, run, actor, revision):
    denial, failed_job_id = retry_status(db, item, run, actor, run.frozen["config"]["tasks"], frozen_target(run, item))
    if denial:
        fail(denial[1], denial[0])
    if revision != retry_revision(item):
        fail("任务状态已变化，请刷新后重试")
    from . import attention
    attention.invalidate(db, item)
    device = db.get(MatrixDevice, item.agent_id)
    require_stable(device)
    previous_receipt = item.result.get("listing")
    item.result = {key: value for key, value in item.result.items() if key not in {
        "listing", "listing_receipt_hash", "listing_issue", "listing_intent_attempt_id",
        "collection_retry_steps", "retransmit_only", "attention_resume", "attention_direct_resume",
        "listing_generation_retry_job_id"}}
    item.result = {**item.result, "listing_retry_count": item.result.get("listing_retry_count", 0) + 1,
        "attention_executor": {"agent_version": device.version,
        "plugin_version": device.update_state.get("plugin_version", "builtin"),
        "plugin_digest": device.update_state.get("plugin_digest", "builtin")}}
    if failed_job_id:
        item.result = {**item.result, "listing_generation_retry_job_id": failed_job_id}
    if item.upload_task_id:
        task = db.get(HubUploadTask, item.upload_task_id)
        task.status, task.stage, task.claim_token, task.lease_expires_at = "queued", "queued", None, None
        task.completed_at, task.failure_reason = None, None
    item.status, item.stage, item.error = "queued", "queued", None
    run.completed_at = None
    release_guard(db, item)
    event(db, item, "listing.retry", {"job_id": item.supply_job_id, "message": "已安排重试上品",
        **({"previous_receipt": previous_receipt} if previous_receipt else {})})


def expected_links(db, item):
    count = db.scalar(select(SupplyJob.snapshot["strategy"]["link_count"].as_integer())
        .where(SupplyJob.id == item.supply_job_id, SupplyJob.company_id == item.company_id))
    if not count:
        fail("原货盘商品数量记录不完整")
    return set(range(count))


def manual_confirmation(item, evidence):
    receipt = item.result.get("listing", {})
    message = "人工核对：" + evidence if evidence else "人工核对确认平台已处理"
    item.result = {**item.result, "manual_confirmation": evidence, "listing": {
        **receipt, "details_unverified": True, "receipt": receipt.get("receipt") or message}}


def _supply_agent_for_item(db, item, owner, company_id):
    if not user_can_run(owner, db.get(Company, company_id)):
        fail("任务所有者不可用", 403)
    supply_agent = db.get(SupplyAgent, owner.supply_agent_id) if owner.role == Role.SUPPLY_USER and owner.supply_agent_id else None
    if owner.role == Role.SUPPLY_USER and (not supply_agent or supply_agent.company_id != owner.company_id):
        fail("货盘账号缺少有效代理，请联系公司管理员", 422)
    if not item.shop_id:
        fail("请先关联本次执行环境")
    return supply_agent


def enqueue(db, item, run):
    guard(db, item.company_id)
    enabled(db, item.company_id, True)
    owner = db.get(User, run.owner_id)
    permissions.require_tasks(db, owner, run.frozen["config"]["tasks"])
    supply_agent = _supply_agent_for_item(db, item, owner, run.company_id)
    if item.supply_job_id and not generation_retry_pending(item):
        return db.get(SupplyJob, item.supply_job_id)
    return _enqueue_new_job(db, item, run, owner, supply_agent)


def generation_retry_pending(item):
    return item.supply_job_id and item.result.get("listing_generation_retry_job_id") == item.supply_job_id


def _enqueue_new_job(db, item, run, owner, supply_agent):
    if db.scalar(select(SupplyJob.id).where(SupplyJob.company_id == item.company_id, SupplyJob.user_id == run.owner_id, SupplyJob.state.in_(ACTIVE_STATES))):
        item.stage = "waiting_supply"
        return None
    earlier = db.scalar(select(MatrixItem.id).join(MatrixRun, MatrixRun.id == MatrixItem.run_id).where(MatrixRun.owner_id == run.owner_id,
        MatrixItem.status == "running", MatrixItem.stage == "waiting_supply", MatrixItem.id < item.id).limit(1))
    if earlier:
        item.stage = "waiting_supply"
        return None
    if "frozen" in inspect(run).unloaded:
        db.refresh(run, ["frozen"])
    profile = profile_key(frozen_target(run, item))
    strategy = run.frozen["strategies"][profile]
    params = strategy["parameters"]
    previous_id = item.supply_job_id if generation_retry_pending(item) else None
    job = SupplyJob(company_id=item.company_id, user_id=run.owner_id, strategy_id=strategy["strategy_id"],
        agent_id=supply_agent.id if supply_agent else None, agent_name=supply_agent.name if supply_agent else None,
        template_id=params["template_id"], category_catalog_id=params["category_catalog_id"],
        idempotency_key=f"matrix-item-{item.id}-after-{previous_id}" if previous_id else f"matrix-item-{item.id}",
        request_hash=digest({"strategy_id": strategy["strategy_id"]}),
        snapshot={"strategy": {"name": strategy["name"]}, "user_name": owner.name, "matrix_profile": profile,
                  **({"title_selection": strategy["title_selection"]} if "title_selection" in strategy else {})},
        progress={"links_done": 0, "links_total": params["link_count"]})
    db.add(job)
    db.flush()
    item.supply_job_id, item.stage = job.id, "generating_file"
    details = {"job_id": job.id}
    if previous_id:
        item.result = {key: value for key, value in item.result.items() if key != "listing_generation_retry_job_id"}
        details["previous_job_id"] = previous_id
    event(db, item, "listing.preparing", details)
    return job


def prepare(db, agent, item_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload, load_frozen=False)
    company_id, tasks = db.execute(select(MatrixRun.company_id, MatrixRun.frozen["config"]["tasks"].label("tasks"))
        .where(MatrixRun.id == run.id)).one()
    owner = db.get(User, run.owner_id)
    permissions.require_tasks(db, owner, tasks)
    if TASK not in tasks: fail("任务不含自动上品")
    if run.stop_requested: fail("任务已请求停止")
    if item.submission != "not_started" or item.result.get("collection_retry_steps"):
        fail("当前尝试不能准备上品文件")
    enabled(db, item.company_id, True)
    supply_agent = _supply_agent_for_item(db, item, owner, company_id)

    if item.supply_job_id and not generation_retry_pending(item):
        job = db.execute(select(SupplyJob.id, SupplyJob.state, SupplyJob.progress, SupplyJob.error)
            .where(SupplyJob.id == item.supply_job_id, SupplyJob.company_id == item.company_id,
                   SupplyJob.user_id == run.owner_id)).one_or_none()
        if not job: fail(FILE_UNAVAILABLE, 410)
    else:
        job = _enqueue_new_job(db, item, run, owner, supply_agent)
    if not job:
        db.commit(); return {"status": "waiting_supply"}
    if job.state != "completed":
        if job.state in {"failed", "cancelled"}: fail(job.error or "货盘生成失败", 422)
        response = {"status": job.state, "job_id": job.id, "progress": job.progress}
        db.commit()
        return response

    export = db.execute(select(SupplyJob.template_id, SupplyJob.output_sha256, SupplyJob.output_size,
        SupplyJob.output_expires_at, SupplyJob.output_key, SupplyJob.output_deleted_at,
        SupplyJob.snapshot["template"]["name"].as_string().label("template_name"),
        SupplyJob.snapshot["strategy"]["link_count"].as_integer().label("link_count"))
        .where(SupplyJob.id == job.id)).one()
    if not valid_output(export): fail(FILE_UNAVAILABLE, 410)
    env = db.get(MatrixEnvironment, item.environment_id)
    if not item.upload_task_id:
        task = HubUploadTask(company_id=item.company_id, created_by=run.owner_id, agent_id=agent.id, source_kind="supply",
            matrix_item_id=item.id, supply_job_id=job.id, environment_name=env.name, container_code=env.container_code,
            template_id=export.template_id, template_name=export.template_name,
            export_filename=f"TK矩阵_{item.id}.xlsx", export_sha256=export.output_sha256, export_size=export.output_size,
            export_expires_at=export.output_expires_at, parameters={"source": "supply", "link_count": export.link_count},
            status="running", stage="file_ready", claim_token=payload.claim_token, lease_expires_at=attempt.lease_until)
        db.add(task); db.flush()
        legacy_attempt = HubUploadAttempt(task_id=task.id, agent_id=agent.id, container_code=env.container_code, environment_name=env.name, number=1)
        db.add(legacy_attempt); db.flush(); task.attempt_id = legacy_attempt.id
        item.upload_task_id = task.id
    task = db.get(HubUploadTask, item.upload_task_id)
    if (not task or task.matrix_item_id != item.id or task.supply_job_id != job.id
            or task.container_code != env.container_code
            or task.export_sha256 != export.output_sha256 or task.export_size != export.output_size):
        fail(FILE_UNAVAILABLE, 410)
    hub.runtime_guard(db, item.company_id, env.container_code).task_id = task.id
    if task.status != "running" or task.claim_token != payload.claim_token:
        legacy_attempt = HubUploadAttempt(task_id=task.id, agent_id=agent.id, container_code=task.container_code, environment_name=task.environment_name,
            number=(db.scalar(select(func.max(HubUploadAttempt.number)).where(HubUploadAttempt.task_id == task.id)) or 0) + 1)
        db.add(legacy_attempt); db.flush(); task.attempt_id = legacy_attempt.id
    task.status, task.claim_token, task.lease_expires_at = "running", payload.claim_token, attempt.lease_until
    item.stage = "file_ready"
    response = {"status": "ready", "filename": task.export_filename, "sha256": task.export_sha256, "size": task.export_size,
        "expires_at": task.export_expires_at, "expected_count": export.link_count}
    db.commit()
    return response


def download(db, agent, item_id, payload):
    item, _, run = checked_attempt(db, agent, item_id, payload)
    if item.submission != "not_started" or item.result.get("collection_retry_steps"):
        fail("当前尝试不能下载上品文件")
    file = db.execute(select(SupplyJob.output_key, SupplyJob.output_sha256, SupplyJob.output_size).where(
        SupplyJob.id == item.supply_job_id, SupplyJob.company_id == item.company_id, SupplyJob.state == "completed",
        SupplyJob.user_id == run.owner_id, SupplyJob.output_deleted_at.is_(None), SupplyJob.output_expires_at > utcnow())).one_or_none()
    if not file:
        fail(FILE_UNAVAILABLE, 410)
    if file.output_size > MAX_FILE_SIZE:
        fail("文件超过20MB", 413)
    db.commit()
    try:
        return read_supply_export(*file)
    except (ExportMissingError, SupplyExportIntegrityError):
        item, _, _ = checked_attempt(db, agent, item_id, payload)
        item.result = {**item.result, "listing_issue": "file_unavailable"}
        db.commit()
        fail(FILE_UNAVAILABLE, 410)


def submission(db, agent, item_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    enabled(db, item.company_id, True)
    if run.stop_requested: fail("已请求停止，禁止开始提交")
    if (not item.upload_task_id or item.submission != "not_started" or has_accepted(item)
            or item.result.get("listing_issue") or item.result.get("collection_retry_steps")):
        fail("已提交或状态不确定，禁止再次提交")
    task = db.get(HubUploadTask, item.upload_task_id)
    if not task or task.status != "running" or task.claim_token != payload.claim_token:
        fail("本次尝试尚未准备固定文件")
    available = db.scalar(select(SupplyJob.id).where(SupplyJob.id == item.supply_job_id,
        SupplyJob.company_id == item.company_id, SupplyJob.state == "completed",
        SupplyJob.output_sha256 == task.export_sha256, SupplyJob.output_size == task.export_size,
        SupplyJob.output_deleted_at.is_(None), SupplyJob.output_expires_at > utcnow()))
    if not available:
        fail("固定文件已过期", 410)
    item.submission, item.stage = "request_sent", "submission_pending"
    item.result = {**item.result, "listing_intent_attempt_id": attempt.id}
    task.stage = "importing"
    event(db, item, "submission.intent", {"task_id": task.id})
    db.commit()
    return {"persisted": True}


def confirm(db, agent, item_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    return apply_receipt(db, item, payload)


def apply_receipt(db, item, payload, commit=True):
    if item.submission not in {"request_sent", "unknown", "confirmed", "rejected"}:
        fail("未记录本次提交意图")
    expected = expected_links(db, item)
    previous = item.result.get("listing", {})
    finalized = item.submission in FINAL_SUBMISSIONS
    if payload.accepted_count is not None or payload.imported_count is not None:
        if (payload.accepted or payload.rejected or payload.accepted_count is None
                or payload.imported_count != len(expected)
                or payload.accepted_count > len(expected)):
            fail("平台数量回执无效", 422)
        result = {"accepted": [], "rejected": [], "accepted_count": payload.accepted_count,
                  "imported_count": payload.imported_count, "receipt": payload.receipt}
        if finalized:
            if previous != result: fail("上品确认内容冲突")
            return {"status": item.submission, "partial": payload.accepted_count != len(expected)}
        if (payload.accepted_count < len(previous.get("accepted", []))
                or payload.accepted_count > len(expected) - len(previous.get("rejected", []))):
            fail("平台回执与已确认的商品结果冲突", 422)
        item.submission = "confirmed" if payload.accepted_count else "rejected"
        item.result = {**item.result, "listing": result}
        task = db.get(HubUploadTask, item.upload_task_id)
        task.status, task.stage = ("completed", "imported") if payload.accepted_count else ("failed", "partial_import")
        task.submitted_at = task.completed_at = utcnow()
        task.claim_token = task.lease_expires_at = None
        hub.finish_attempt(db, task, task.status)
        event(db, item, "listing.result", result)
        if commit: db.commit()
        return {"status": item.submission, "partial": payload.accepted_count != len(expected)}
    accepted, rejected = set(payload.accepted), set(payload.rejected)
    if accepted & rejected or len(accepted) != len(payload.accepted) or len(rejected) != len(payload.rejected) or not (accepted | rejected) <= expected:
        fail("平台逐商品结果无效", 422)
    receipt = {"accepted": sorted(accepted), "rejected": sorted(rejected), "receipt": payload.receipt}
    if finalized:
        if previous != receipt and item.result.get("listing_receipt_hash") != digest(receipt):
            fail("上品确认内容冲突")
        return {"status": item.submission, "partial": set(previous["accepted"]) != expected}
    old_accepted, old_rejected = set(previous.get("accepted", [])), set(previous.get("rejected", []))
    if accepted & old_rejected or rejected & old_accepted:
        fail("平台回执与已确认的商品结果冲突", 422)
    accepted |= old_accepted
    rejected |= old_rejected
    result = {**receipt, "accepted": sorted(accepted), "rejected": sorted(rejected)}
    item.submission = ("confirmed" if accepted else "rejected") if accepted | rejected == expected else "unknown"
    item.result = {**item.result, "listing": result}
    if item.submission != "unknown" and result != receipt:
        # 用最后一段原回执的摘要识别响应丢失后的重发。
        item.result = {**item.result, "listing_receipt_hash": digest(receipt)}
    task = db.get(HubUploadTask, item.upload_task_id)
    task.status = ("completed" if accepted else "failed") if accepted | rejected == expected else "awaiting_attention"
    task.stage = "imported" if accepted == expected else "partial_import"
    task.submitted_at, task.claim_token, task.lease_expires_at = utcnow(), None, None
    if accepted | rejected == expected: task.completed_at = utcnow()
    hub.finish_attempt(db, task, task.status)
    event(db, item, "listing.result", {"accepted": len(accepted), "rejected": len(rejected), "unknown": len(expected - accepted - rejected)})
    if commit: db.commit()
    return {"status": item.submission, "partial": accepted != expected}
