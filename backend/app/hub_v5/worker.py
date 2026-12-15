"""矩阵云调度：每日定时、离线合并补查和货盘FIFO衔接。"""
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from sqlalchemy import select
from ..database import SessionLocal
from ..schema_version import assert_schema_current
from ..models import User, HubAgent, Company
from ..logging_config import configure_logging
from .models import MatrixPlan, MatrixFire, MatrixRun, MatrixDevice, MatrixItem, MatrixCompany, MatrixEnvironment
from .schemas import Input, RunInput
from . import service as s, permissions
from .listing import enqueue

logger=logging.getLogger(__name__)


def schedule_plan(db, identity, now=None):
    now=now or datetime.now(timezone.utc)
    plan=db.get(MatrixPlan,identity)
    if not plan or plan.deleted or not plan.config.get("scheduled"):return
    company_id=plan.company_id
    db.rollback()
    s.guard(db,company_id)
    from ..hub import lock_row
    plan=lock_row(db,MatrixPlan,identity)
    conf=db.get(MatrixCompany,plan.company_id)
    owner=db.get(User,plan.owner_id)
    agent=db.get(HubAgent,plan.agent_id)
    if not conf or not conf.enabled or not owner or not owner.is_active or not agent or not agent.is_active or agent.user_id!=owner.id:return
    operation=s.get_operation(db,owner,plan.config["operation_id"])
    if not permissions.tasks_allowed(db,owner,operation.config["tasks"]):return
    tz=ZoneInfo("Asia/Shanghai")
    local=now.astimezone(tz)
    from .scheduling import daily_times, daily_slots, RENEW_TASK
    catch_up = RENEW_TASK in operation.config['tasks']
    fires = [slot for slot in daily_slots(local, daily_times(plan.config, operation.config['tasks']), days=(-1, 0)) if slot <= local]
    latest = fires[-1]
    for fire_local in fires:
        fire=fire_local.astimezone(timezone.utc).replace(tzinfo=None)
        if fire < plan.updated_at:continue
        if fire>now.replace(tzinfo=None):continue
        existing=db.scalar(select(MatrixFire).where(MatrixFire.plan_id==plan.id,MatrixFire.fire_at==fire).order_by(MatrixFire.id.desc()).limit(1))
        if existing:
            if existing.status=="preparing" and now.replace(tzinfo=None)-fire>timedelta(minutes=2):
                created=db.scalar(select(MatrixRun).where(MatrixRun.company_id==plan.company_id,MatrixRun.owner_id==plan.owner_id,MatrixRun.idempotency_key==f"schedule-{existing.id}"))
                existing.status="created" if created else "missed"
                existing.run_id=created.id if created else None
                existing.checked_at=now.replace(tzinfo=None)
                existing.reason_code='created' if created else 'preparation_interrupted'
                existing.reason='已恢复关联运行' if created else '调度准备中断，未找到已创建运行；不会自动重放'
                db.commit()
            if not (catch_up and existing.status=='waiting_device'):
                continue
        age=now.replace(tzinfo=None)-fire
        busy=db.scalar(select(MatrixRun.id).where(MatrixRun.plan_id==plan.id,MatrixRun.status.in_(s.ACTIVE)))
        online=agent.last_seen_at and agent.last_seen_at>now.replace(tzinfo=None)-timedelta(seconds=45)
        device=db.get(MatrixDevice,agent.id)
        if catch_up and fire_local != latest:
            state,code,reason='missed','merged','已合并到最近一次检查，不再单独补执行'
        elif busy:
            state,code,reason='skipped_busy','previous_active',f'前次运行 #{busy} 尚未结束，本次不补执行'
        elif not device or device.paused or device.local_paused:
            state,code,reason='missed','device_paused','设备未就绪或已暂停接收，本次不补执行'
        elif not online:
            state='waiting_device' if catch_up else 'missed'
            code,reason='device_offline',('设备离线，等待上线后合并补查最近一次' if catch_up else '设备离线，本次不补执行')
        elif not catch_up and age>timedelta(seconds=60):
            state,code,reason='missed','outside_window','已超过定时执行窗口，本次不补执行'
        else:
            state,code,reason='preparing','preparing','正在校验计划并准备创建运行'
        row=existing or MatrixFire(plan_id=plan.id,revision=plan.revision,fire_at=fire,status=state)
        row.status=state
        row.first_checked_at=row.first_checked_at or now.replace(tzinfo=None)
        row.checked_at=now.replace(tzinfo=None)
        row.reason_code,row.reason=code,reason
        db.add(row);db.commit()
        if state!="preparing":continue
        # create_run 内再次校验方案、访问关系和参数，触发记录不等于执行授权。
        try:
            db.refresh(plan)
            if plan.deleted or not plan.config.get("scheduled") or plan.revision!=row.revision:
                row.status="cancelled_changed";row.reason_code="config_changed";row.reason="计划已修改或暂停，本次取消执行";db.commit();continue
            pv=s.preview(db,owner,plan.id,Input())
            if pv["revision"]!=row.revision:
                row=db.get(MatrixFire,row.id);row.status="cancelled_changed";row.reason_code="config_changed";row.reason="计划已修改或暂停，本次取消执行";db.commit();continue
            run=s.create_run(db,owner,plan.id,RunInput(preview_token=pv["preview_token"],expected_revision=pv["revision"]),f"schedule-{row.id}")
            row=db.get(MatrixFire,row.id);row.status,row.run_id="created",run["id"];row.reason_code="created";row.reason="已创建运行，执行结果请查看关联运行";db.commit()
        except Exception as exc:
            db.rollback();row=db.get(MatrixFire,row.id);row.status="failed"
            row.reason_code="preflight_failed"
            row.reason=(str(exc.detail)[:500] if isinstance(exc,HTTPException) and isinstance(exc.detail,str) else "调度预检出现内部错误，请通过调度记录 ID 查询服务日志")
            row.checked_at=now.replace(tzinfo=None)
            db.commit()
            logger.warning("定时方案预检失败 plan=%s fire=%s",identity,row.id,exc_info=True)


def cycle(factory=SessionLocal):
    from ..finance_sync import run_jobs
    try:
        run_jobs(factory)
    except Exception:
        logger.exception("财务队列暂时不可用")
    with factory() as db:
        s.sweep(db)
        plan_ids=list(db.scalars(select(MatrixPlan.id).where(MatrixPlan.deleted.is_(False))))
        items=list(db.scalars(select(MatrixItem.id).where(MatrixItem.status=="running",MatrixItem.stage=="waiting_supply").order_by(MatrixItem.id)))
    for identity in plan_ids:
        with factory() as db:
            try:schedule_plan(db,identity)
            except Exception:db.rollback();logger.exception("矩阵调度失败 plan=%s",identity)
    for identity in items:
        with factory() as db:
            try:
                item=db.get(MatrixItem,identity);s.guard(db,item.company_id);db.refresh(item)
                run=db.get(MatrixRun,item.run_id)
                if item.status=="running" and not run.stop_requested and permissions.tasks_allowed(db,db.get(User,run.owner_id),run.frozen["config"]["tasks"]):enqueue(db,item,run)
                db.commit()
            except Exception:db.rollback();logger.warning("货盘准备失败 item=%s",identity)


def main():
    from ..database import engine
    configure_logging();assert_schema_current(engine)
    while True:
        cycle();time.sleep(5)


if __name__=="__main__":main()
