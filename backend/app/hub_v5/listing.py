"""矩阵货盘入队、固定文件与平台回执。"""
from datetime import timedelta
from sqlalchemy import inspect, select
from ..models import SupplyJob, SupplyAgent, User, Company, Role, HubUploadTask, HubUploadAttempt
from ..supply_common import ACTIVE_STATES, digest, user_can_run
from ..supply_files import read_supply_export
from . import permissions
from .models import MatrixItem, MatrixRun, MatrixEnvironment
from .service import guard, enabled, fail, checked_attempt, utcnow, event, frozen_target, profile_key


def has_accepted(item):
    receipt = item.result.get("listing", {})
    return bool(receipt.get("accepted") or receipt.get("accepted_count"))


def require_retryable_file(db, item):
    if item.submission in {"request_sent", "unknown", "confirmed"} or has_accepted(item):
        fail("上品已提交或结果未核对，禁止重试整份原文件")
    if not item.supply_job_id:
        return
    job = db.execute(select(SupplyJob.state, SupplyJob.output_key, SupplyJob.output_expires_at,
        SupplyJob.output_deleted_at).where(SupplyJob.id == item.supply_job_id,
        SupplyJob.company_id == item.company_id)).one_or_none()
    if (not job or job.state != "completed" or not job.output_key or job.output_deleted_at
            or not job.output_expires_at or job.output_expires_at <= utcnow()):
        fail("原货盘未生成有效固定文件或文件已过期，请创建新运行", 410)


def reset_for_retry(item):
    item.submission = "not_started"
    item.result = {key: value for key, value in item.result.items()
                   if key not in {"listing", "listing_receipt_hash", "retransmit_only"}}


def expected_links(db, item):
    count = db.scalar(select(SupplyJob.snapshot["strategy"]["link_count"].as_integer())
        .where(SupplyJob.id == item.supply_job_id, SupplyJob.company_id == item.company_id))
    if not count:
        fail("原货盘商品数量记录不完整")
    return set(range(count))


def manual_confirmation(db, item, evidence):
    expected = expected_links(db, item)
    rejected = set(item.result.get("listing", {}).get("rejected", []))
    item.result = {**item.result, "manual_confirmation": evidence, "listing": {
        "accepted": sorted(expected - rejected), "rejected": sorted(rejected),
        "receipt": "人工核对：" + evidence if evidence else "人工核对确认提交"}}
    return bool(rejected)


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
    if item.supply_job_id:
        return db.get(SupplyJob, item.supply_job_id)
    return _enqueue_new_job(db, item, run, owner, supply_agent)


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
    job = SupplyJob(company_id=item.company_id, user_id=run.owner_id, strategy_id=strategy["strategy_id"],
        agent_id=supply_agent.id if supply_agent else None, agent_name=supply_agent.name if supply_agent else None,
        template_id=params["template_id"], category_catalog_id=params["category_catalog_id"],
        idempotency_key=f"matrix-item-{item.id}", request_hash=digest({"strategy_id": strategy["strategy_id"]}),
        snapshot={"strategy": {"name": strategy["name"]}, "user_name": owner.name, "matrix_profile": profile,
                  **({"title_selection": strategy["title_selection"]} if "title_selection" in strategy else {})},
        progress={"links_done": 0, "links_total": params["link_count"]})
    db.add(job)
    db.flush()
    item.supply_job_id, item.stage = job.id, "generating_file"
    event(db, item, "listing.preparing", {"job_id": job.id})
    return job


def prepare(db, agent, item_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload, load_frozen=False)
    company_id, tasks = db.execute(select(MatrixRun.company_id, MatrixRun.frozen["config"]["tasks"].label("tasks"))
        .where(MatrixRun.id == run.id)).one()
    owner = db.get(User, run.owner_id)
    permissions.require_tasks(db, owner, tasks)
    if "listing.catalog" not in tasks: fail("任务不含自动上品")
    if run.stop_requested: fail("任务已请求停止")
    enabled(db, item.company_id, True)
    supply_agent = _supply_agent_for_item(db, item, owner, company_id)

    if item.supply_job_id:
        job = db.execute(select(SupplyJob.id, SupplyJob.state, SupplyJob.progress, SupplyJob.error)
            .where(SupplyJob.id == item.supply_job_id)).one_or_none()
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
        SupplyJob.output_expires_at, SupplyJob.snapshot["template"]["name"].as_string().label("template_name"),
        SupplyJob.snapshot["strategy"]["link_count"].as_integer().label("link_count"))
        .where(SupplyJob.id == job.id)).one()
    if not export.output_expires_at or export.output_expires_at <= utcnow(): fail("货盘文件已过期，请创建新运行", 410)
    if export.output_size > 20 * 1024 * 1024: fail("货盘表格超过20MB", 413)
    if not item.upload_task_id:
        env = db.get(MatrixEnvironment, item.environment_id)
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
        from .. import hub
        lock = hub.runtime_guard(db, item.company_id, env.container_code)
        lock.task_id = task.id
    task = db.get(HubUploadTask, item.upload_task_id)
    if task.status != "running" or task.claim_token != payload.claim_token:
        from sqlalchemy import func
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
    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    file = db.execute(select(SupplyJob.output_key, SupplyJob.output_sha256, SupplyJob.output_size).where(
        SupplyJob.id == item.supply_job_id, SupplyJob.company_id == item.company_id, SupplyJob.state == "completed",
        SupplyJob.output_deleted_at.is_(None), SupplyJob.output_expires_at > utcnow())).one_or_none()
    if not file:
        fail("固定文件不可用", 410)
    if file.output_size > 20 * 1024 * 1024:
        fail("文件超过20MB", 413)
    db.commit()
    return read_supply_export(*file)


def submission(db, agent, item_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    enabled(db, item.company_id, True)
    if run.stop_requested: fail("已请求停止，禁止开始提交")
    if not item.upload_task_id or item.submission != "not_started" or has_accepted(item):
        fail("已提交或状态不确定，禁止再次提交")
    available = db.scalar(select(SupplyJob.id).where(SupplyJob.id == item.supply_job_id,
        SupplyJob.company_id == item.company_id, SupplyJob.state == "completed",
        SupplyJob.output_deleted_at.is_(None), SupplyJob.output_expires_at > utcnow()))
    if not available:
        fail("固定文件已过期", 410)
    item.submission, item.stage = "request_sent", "submission_pending"
    task = db.get(HubUploadTask, item.upload_task_id)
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
    finalized = item.submission in {"confirmed", "rejected"}
    if payload.accepted_count is not None or payload.imported_count is not None:
        if (payload.accepted or payload.rejected or payload.accepted_count is None
                or payload.imported_count != len(expected)
                or payload.accepted_count > len(expected)):
            fail("平台数量回执无效", 422)
        result = {"accepted": [], "rejected": [], "accepted_count": payload.accepted_count,
                  "imported_count": payload.imported_count, "receipt": payload.receipt}
        if finalized:
            if previous != result: fail("上品确认内容冲突")
            return {"status": "confirmed", "partial": payload.accepted_count != len(expected)}
        if (payload.accepted_count < len(previous.get("accepted", []))
                or payload.accepted_count > len(expected) - len(previous.get("rejected", []))):
            fail("平台回执与已确认的商品结果冲突", 422)
        item.submission = "confirmed"
        item.result = {**item.result, "listing": result}
        task = db.get(HubUploadTask, item.upload_task_id)
        task.status, task.stage = "completed", "imported"
        task.submitted_at = task.completed_at = utcnow()
        task.claim_token = task.lease_expires_at = None
        from .. import hub
        hub.finish_attempt(db, task, task.status)
        event(db, item, "listing.result", result)
        if commit: db.commit()
        return {"status": "confirmed", "partial": payload.accepted_count != len(expected)}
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
    from .. import hub
    hub.finish_attempt(db, task, task.status)
    event(db, item, "listing.result", {"accepted": len(accepted), "rejected": len(rejected), "unknown": len(expected - accepted - rejected)})
    if commit: db.commit()
    return {"status": item.submission, "partial": accepted != expected}
