"""TK 矩阵上品尝试、环境锁和文件有效期。"""
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from sqlalchemy import select, update
from .models import Company, HubRuntimeLock, HubUploadAttempt, HubUploadTask

def file_expired(task):
    return bool(task.export_deleted_at or (task.export_expires_at and task.export_expires_at <= datetime.utcnow()))

def require_file(task):
    if file_expired(task):
        raise HTTPException(410, "Excel 已超过 7 天有效期，请重新生成任务")


def milliseconds(value):
    return int(value.replace(tzinfo=timezone.utc).timestamp() * 1000) if value else None


def lock_row(db, model, identity):
    # SQLite 忽略 FOR UPDATE；先获得写锁。生产 MySQL/MariaDB 使用行锁。
    pk = next(iter(model.__table__.primary_key.columns))
    if db.bind.dialect.name == "sqlite":
        db.execute(update(model).where(pk == identity).values({pk.name: identity}))
    return db.scalar(select(model).where(pk == identity).with_for_update().execution_options(populate_existing=True))


def runtime_guard(db, company_id, container_code, create=False):
    # 公司锁保证首次插入唯一运行键和所有任务状态变更遵循同一锁顺序。
    lock_row(db, Company, company_id)
    if not container_code:
        return None
    guard = db.scalar(select(HubRuntimeLock).where(
        HubRuntimeLock.company_id == company_id, HubRuntimeLock.container_code == container_code).with_for_update())
    if not guard and create:
        guard = HubRuntimeLock(company_id=company_id, container_code=container_code)
        db.add(guard); db.flush()
    return guard


def append_log(db, task, stage, message):
    entry = {"at": milliseconds(datetime.utcnow()), "stage": stage, "message": message}
    task.logs = list(task.logs or []) + [entry]
    if task.attempt_id:
        attempt = db.get(HubUploadAttempt, task.attempt_id)
        if attempt:
            attempt.logs = list(attempt.logs or []) + [entry]


def finish_attempt(db, task, status):
    if task.attempt_id:
        attempt = db.get(HubUploadAttempt, task.attempt_id)
        if attempt:
            attempt.status, attempt.completed_at = status, datetime.utcnow()


def expire_locked_task(db, task):
    if task.status == "running" and task.lease_expires_at and task.lease_expires_at <= datetime.utcnow():
        task.status, task.stage = "awaiting_attention", "connection_lost"
        task.failure_reason = "执行器失联，提交结果未知；请核对平台后人工处理"
        task.claim_token, task.lease_expires_at = None, None
        append_log(db, task, task.stage, task.failure_reason)
        finish_attempt(db, task, "awaiting_attention")


def sweep_expired(db):
    expired = db.execute(select(HubUploadTask.company_id, HubUploadTask.id).where(
        HubUploadTask.status == "queued", HubUploadTask.export_expires_at <= datetime.utcnow()).order_by(HubUploadTask.company_id, HubUploadTask.id)).all()
    for company_id, task_id in expired:
        runtime_guard(db, company_id, None)
        task = lock_row(db, HubUploadTask, task_id)
        if task and task.status == "queued" and file_expired(task):
            task.status, task.stage = "expired", "file_expired"
            task.failure_reason = "Excel 已超过 7 天有效期，请重新生成任务"
            task.completed_at = datetime.utcnow()
            append_log(db, task, task.stage, task.failure_reason)
    rows = db.execute(select(HubUploadTask.company_id, HubUploadTask.container_code, HubUploadTask.id).where(
        HubUploadTask.status == "running", HubUploadTask.lease_expires_at <= datetime.utcnow()
    ).order_by(HubUploadTask.company_id, HubUploadTask.container_code, HubUploadTask.id)).all()
    for company_id, code, task_id in rows:
        runtime_guard(db, company_id, code)
        # 升级时同环境可能有多条历史活动任务，不能只处理锁指向的第一条。
        task = lock_row(db, HubUploadTask, task_id)
        if task:
            expire_locked_task(db, task)
    db.commit()
