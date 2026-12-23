"""ERP 成员授权及本人数据；平台后台独立提供公司设备与执行统计。"""
from collections import Counter, defaultdict
from types import SimpleNamespace
from typing import Literal
from datetime import date, datetime, time, timedelta
from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, select, func, or_
from ..database import get_db
from ..models import User, Role, HubAgent, Company
from ..security import current_user, create_matrix_view_token
from .api import matrix_admin, config as matrix_config, set_connection as set_device_connection, device_command as run_device_command
from .installers import installers_impl, installer_download, installer_download_url
from .models import MatrixMemberPermission, MatrixRun, MatrixItem, MatrixCommand, MatrixAccess, MatrixEnvironment, MatrixShop, MatrixEvent, MatrixAttempt, MatrixPlan, MatrixPlanVersion, MatrixFire, MatrixCollection
from .schemas import MemberPermissionInput, ConnectionInput, DeviceCommand, AttentionTarget, AttentionDecision
from .queue_status import queue_status
from .replacement import Transfer, transfer
from . import service as s, permissions, attention

router = APIRouter(prefix="/hub-v5/admin", tags=["矩阵管理"])
# 平台管理员没有公司会话；按所选公司生成受限操作身份，审计仍记录平台管理员本人。
platform_router = APIRouter(prefix="/admin/matrix", tags=["平台矩阵管理"])


def platform_actor(company_id: int, actor=Depends(current_user), db=Depends(get_db)):
    if actor.role != Role.SUPER_ADMIN or actor.company_id is not None:
        s.fail("仅平台管理员可操作", 403)
    if db.get(Company, company_id) is None:
        s.fail("公司不存在", 404)
    return SimpleNamespace(id=actor.id, company_id=company_id, role=Role.COMPANY_ADMIN,
        name=actor.name, token_version=actor.token_version, is_active=True, platform_management=True)


def member_view(db, user):
    return {"id": user.id, "name": user.name, "user_code": user.user_code, "role": user.role.value,
        "is_active": user.is_active, "is_expired": user.role == Role.SUPPLY_USER and permissions.supply_user_is_expired(user), **permissions.access(db, user)}


@router.get("/members")
def members(q: str = Query("",max_length=200), actor=Depends(matrix_admin), db=Depends(get_db)):
    return members_payload(db, actor, q)


def members_payload(db, actor, q=""):
    query=select(User).where(User.company_id==actor.company_id,User.role.in_(permissions.ROLES))
    if q:query=query.where(User.name.contains(q,autoescape=True))
    return {"items":[member_view(db,u) for u in db.scalars(query.order_by(User.id))]}


@router.put("/members/{identity}")
def update_member(identity:int,payload:MemberPermissionInput,actor=Depends(matrix_admin),db=Depends(get_db)):
    s.guard(db,actor.company_id)
    if actor.role!=Role.COMPANY_ADMIN:s.fail("仅公司管理员可操作",403)
    user=db.get(User,identity)
    if not user or user.company_id!=actor.company_id or user.role not in permissions.ROLES:s.fail("成员不存在",404)
    if user.role==Role.SUPPLY_USER:s.fail("请在公开货盘的货盘用户中设置矩阵权限",404)
    result=set_member_permission(db,actor,user,payload)
    db.commit()
    return result


def set_member_permission(db,actor,user,payload):
    """调用方持有公司锁；两个账号管理入口共用授权及停止运行逻辑。"""
    identity=user.id
    if user.role==Role.COMPANY_ADMIN:s.fail("公司管理员默认拥有管理权限，不能修改",403)
    if not user.is_active and payload.enabled:s.fail("请先在成员管理启用该账号")
    if user.role==Role.SUPPLY_USER and payload.enabled:
        if permissions.supply_user_is_expired(user):s.fail("请先在货盘账号管理为该账号续期")
        if payload.view_scope!="own":s.fail("货盘用户仅可查看本人矩阵数据",422)
    row=db.get(MatrixMemberPermission,identity)
    if payload.expected_revision!=(row.revision if row else 0):s.fail("授权已被修改，请刷新后重试")
    before=permissions.access(db,user)
    if not row:
        row=MatrixMemberPermission(user_id=identity,company_id=actor.company_id,revision=0)
        db.add(row)
    row.enabled=payload.enabled
    row.collect_enabled=payload.enabled
    row.listing_enabled=payload.enabled
    row.view_scope="own"
    row.revision+=1;row.updated_at=s.utcnow()
    db.flush()
    stopped=[]
    for run in db.scalars(select(MatrixRun).where(MatrixRun.company_id==actor.company_id,MatrixRun.owner_id==identity,MatrixRun.status.in_(s.ACTIVE))):
        if permissions.tasks_allowed(db,user,run.frozen["config"]["tasks"]):continue
        run.stop_requested=True;stopped.append(run.id)
        for item in db.scalars(select(MatrixItem).where(MatrixItem.run_id==run.id,MatrixItem.status=="queued")):
            item.status,item.stage="cancelled","permission_revoked"
        db.add(MatrixCommand(company_id=actor.company_id,agent_id=run.agent_id,kind="stop",payload={"run_id":run.id},expires_at=s.utcnow()+timedelta(minutes=5)))
        s.recompute(db,run)
    s.audit(db,actor,"member.permission",identity,{"before":before,"after":permissions.access(db,user),"stop_requested_runs":stopped})
    return member_view(db,user)


@router.get("/devices")
def devices(user_id:int|None=Query(None,gt=0),actor=Depends(matrix_admin),db=Depends(get_db)):
    if user_id is not None and user_id != actor.id:s.fail("设备不存在",404)
    return devices_payload(db, actor, actor.id)


def devices_payload(db, actor, user_id=None):
    query=select(HubAgent).where(HubAgent.company_id==actor.company_id)
    if user_id:query=query.where(HubAgent.user_id==user_id)
    counts=dict(db.execute(select(MatrixAccess.agent_id,func.count(func.distinct(MatrixAccess.environment_id))).where(MatrixAccess.available.is_(True)).group_by(MatrixAccess.agent_id)).all())
    result=[]
    for agent in db.scalars(query.order_by(HubAgent.id.desc())):
        owner=db.get(User,agent.user_id)
        result.append({**s.device_view(db,agent),"permissions":permissions.access(db,owner),"environment_count":counts.get(agent.id,0)})
    return {"items":result}


@router.get("/statistics")
def statistics(start:date|None=None,end:date|None=None,user_id:int|None=Query(None,gt=0),agent_id:int|None=Query(None,gt=0),
    site:Literal["","MY","ID","unknown"]="",task:Literal["","shop.collect","listing.catalog","promotion.flash_sale.renew"]="",
    actor=Depends(matrix_admin),db=Depends(get_db)):
    if user_id is not None and user_id != actor.id:s.fail("筛选对象不存在",404)
    if agent_id is not None:
        agent=db.get(HubAgent,agent_id)
        if not agent or agent.company_id!=actor.company_id or agent.user_id!=actor.id:s.fail("筛选对象不存在",404)
    return statistics_payload(db, actor, start, end, actor.id, agent_id, site, task)


def statistics_payload(db, actor, start=None, end=None, user_id=None, agent_id=None, site="", task=""):
    today=(s.utcnow()+timedelta(hours=8)).date()
    start,end=start or today-timedelta(days=6),end or today
    if end<start or (end-start).days>365:s.fail("请选择不超过366天的有效日期范围",422)
    for model,identity in ((User,user_id),(HubAgent,agent_id)):
        if identity:
            row=db.get(model,identity)
            if not row or row.company_id!=actor.company_id:s.fail("筛选对象不存在",404)
    query=select(MatrixRun).where(MatrixRun.company_id==actor.company_id,
        MatrixRun.created_at>=datetime.combine(start,time.min)-timedelta(hours=8),
        MatrixRun.created_at<datetime.combine(end+timedelta(days=1),time.min)-timedelta(hours=8))
    if user_id:query=query.where(MatrixRun.owner_id==user_id)
    if agent_id:query=query.where(MatrixRun.agent_id==agent_id)
    if task:query=query.where(MatrixRun.frozen['config']['tasks'].contains(task))
    collection_quality = select(MatrixCollection.quality).where(
        MatrixCollection.item_id == MatrixItem.id, MatrixCollection.company_id == actor.company_id,
        MatrixCollection.status == "committed",
    ).order_by(MatrixCollection.id.desc()).limit(1).scalar_subquery()
    environment_query = query.with_only_columns(
        MatrixRun.owner_id, MatrixItem.status, MatrixItem.collection_status, MatrixRun.frozen['config']['tasks'],
        case(((MatrixItem.status == "partial_success") & (MatrixItem.collection_status == "committed"), collection_quality)),
    ).select_from(MatrixRun).join(MatrixItem, MatrixItem.run_id == MatrixRun.id).where(MatrixItem.company_id == actor.company_id)
    if site:
        env_site=func.coalesce(MatrixEnvironment.override_site,MatrixEnvironment.observed_site)
        site_filter = env_site.is_(None) if site == "unknown" else env_site == site
        ids=select(MatrixItem.run_id).join(MatrixEnvironment,MatrixEnvironment.id==MatrixItem.environment_id).where(MatrixItem.company_id==actor.company_id,
            site_filter)
        query=query.where(MatrixRun.id.in_(ids))
        environment_query = environment_query.join(MatrixEnvironment, MatrixEnvironment.id == MatrixItem.environment_id).where(site_filter)
    statuses=Counter();by_member=defaultdict(Counter);by_day=defaultdict(Counter)
    for uid,status,created in db.execute(query.with_only_columns(MatrixRun.owner_id,MatrixRun.status,MatrixRun.created_at).execution_options(yield_per=1000)):
        statuses[status]+=1;by_member[uid][status]+=1;by_day[(created+timedelta(hours=8)).date().isoformat()][status]+=1
    environment_statuses = Counter()
    environments_by_member = defaultdict(Counter)
    for uid, status, collection_status, tasks, quality in db.execute(environment_query.execution_options(yield_per=1000)):
        # 组合任务可能因上品或续期失败而部分成功，只有采集本身部分成功时才计入。
        if (status == "partial_success" and task in ("", "shop.collect") and collection_status == "committed"
                and (tasks == ["shop.collect"] or ("shop.collect" in (tasks or []) and (quality or {}).get("optional_errors")))):
            status = "succeeded"
        environment_statuses[status] += 1
        environments_by_member[uid][status] += 1

    def totals(counts):
        completed=counts['succeeded']+counts['failed']+counts['partial_success']
        return {**{status:counts[status] for status in (*s.ACTIVE,*s.TERMINAL)},"total":sum(counts.values()),"success_rate":counts['succeeded']/completed if completed else None}

    def environment_totals(counts):
        successes = counts['succeeded']
        completed = successes + counts['failed'] + counts['partial_success']
        return {"total": sum(counts.values()), "successes": successes, "completed": completed,
                "success_rate": successes / completed if completed else None}
    agent_query=select(HubAgent).where(HubAgent.company_id==actor.company_id,HubAgent.is_active.is_(True))
    if user_id:agent_query=agent_query.where(HubAgent.user_id==user_id)
    if agent_id:agent_query=agent_query.where(HubAgent.id==agent_id)
    current_agents=list(db.scalars(agent_query));agent_ids=[a.id for a in current_agents]
    env_query=select(MatrixEnvironment).where(MatrixEnvironment.company_id==actor.company_id,MatrixEnvironment.id.in_(select(MatrixAccess.environment_id).where(MatrixAccess.agent_id.in_(agent_ids),MatrixAccess.available.is_(True))))
    if site:
        env_site=func.coalesce(MatrixEnvironment.override_site,MatrixEnvironment.observed_site)
        env_query=env_query.where(env_site.is_(None) if site=="unknown" else env_site==site)
    env_count=db.scalar(select(func.count()).select_from(env_query.subquery()))
    shop_count=db.scalar(env_query.with_only_columns(func.count(func.distinct(MatrixEnvironment.shop_id))))
    people_query=select(User).where(User.company_id==actor.company_id,User.role.in_(permissions.ROLES))
    if user_id:people_query=people_query.where(User.id==user_id)
    people=list(db.scalars(people_query))
    names={u.id:u.name for u in people}
    return {"start":start,"end":end,"summary":{**totals(statuses), "environment_executions": environment_totals(environment_statuses)},
        "current":{"authorized_members":sum(permissions.access(db,u)['enabled'] for u in people),"devices":len(current_agents),
            "online_devices":sum(bool(a.last_seen_at and a.last_seen_at>s.utcnow()-timedelta(seconds=45)) for a in current_agents),"environments":env_count,"shops":shop_count},
        "by_member":[{"user_id":uid,"name":names.get(uid,"已移除成员"),**totals(counts),
                      "environment_executions": environment_totals(environments_by_member[uid])} for uid,counts in sorted(by_member.items())],
        "daily":[{"date":(start+timedelta(days=n)).isoformat(),**totals(by_day[(start+timedelta(days=n)).isoformat()])} for n in range((end-start).days+1)]}


# 平台后台复用公司范围计算；写操作仍经过公司锁、设备归属和审计校验。
@platform_router.get("/companies/{company_id}/members")
def platform_members(company_id:int,q:str=Query("",max_length=200),actor=Depends(platform_actor),db=Depends(get_db)):
    return members_payload(db,actor,q)


@platform_router.post("/companies/{company_id}/users/{identity}/view")
def platform_user_view(company_id:int,identity:int,actor=Depends(platform_actor),db=Depends(get_db)):
    company = db.get(Company, company_id)
    s.enabled(db, company_id)
    if not company.is_active:s.fail("公司已停用",403)
    user = db.get(User, identity)
    if not user or user.company_id != company_id or user.role not in permissions.ROLES:
        s.fail("用户不存在",404)
    if not user.is_active:s.fail("用户已停用",403)
    if user.role == Role.SUPPLY_USER and permissions.supply_user_is_expired(user):
        s.fail("货盘账号使用有效期已到期",403)
    admin = db.get(User, actor.id)
    s.audit(db, actor, "user.view", identity, {"read_only": True})
    db.commit()
    return {"token": create_matrix_view_token(admin, user), "user": member_view(db, user)}


@platform_router.get("/companies/{company_id}/devices")
def platform_devices(company_id:int,user_id:int|None=Query(None,gt=0),actor=Depends(platform_actor),db=Depends(get_db)):
    return devices_payload(db,actor,user_id)


@platform_router.post("/companies/{company_id}/agents/{identity}/transfer")
def platform_transfer(identity:int, payload:Transfer, actor=Depends(platform_actor), db=Depends(get_db)):
    return transfer(db, actor, identity, payload)


@platform_router.get("/companies/{company_id}/statistics")
def platform_statistics(company_id:int,start:date|None=None,end:date|None=None,user_id:int|None=Query(None,gt=0),agent_id:int|None=Query(None,gt=0),
    site:Literal["","MY","ID","unknown"]="",task:Literal["","shop.collect","listing.catalog","promotion.flash_sale.renew"]="",
    actor=Depends(platform_actor),db=Depends(get_db)):
    return statistics_payload(db,actor,start,end,user_id,agent_id,site,task)


@platform_router.get("/companies/{company_id}/config")
def platform_config(company_id:int,actor=Depends(platform_actor),db=Depends(get_db)):
    return matrix_config(actor,db)


@platform_router.put("/companies/{company_id}/agents/{identity}/connection")
def platform_connection(company_id:int,identity:int,payload:ConnectionInput,actor=Depends(platform_actor),db=Depends(get_db)):
    return set_device_connection(identity,payload,actor=actor,db=db)


@platform_router.post("/companies/{company_id}/agents/{identity}/commands")
def platform_command(company_id:int,identity:int,payload:DeviceCommand,actor=Depends(platform_actor),db=Depends(get_db)):
    return run_device_command(identity,payload,actor=actor,db=db)


@platform_router.get("/companies/{company_id}/agent-installers")
def platform_installers(company_id:int,distribution:Literal['signed','internal','all']='signed',agent_id:int|None=None,
    actor=Depends(platform_actor),db=Depends(get_db)):
    return installers_impl(actor,db,distribution,agent_id)


@platform_router.get("/companies/{company_id}/agent-installers/{platform}/{arch}/file")
def platform_installer_download(company_id:int,platform:str,arch:str,release_id:int|None=None,
    distribution:Literal["signed","internal"]="signed",agent_id:int|None=None,actor=Depends(platform_actor),db=Depends(get_db)):
    return installer_download(platform,arch,release_id,distribution,agent_id,actor=actor,db=db)


@platform_router.post("/companies/{company_id}/agent-installers/{platform}/{arch}/download-url")
def platform_installer_download_url(company_id:int,platform:str,arch:str,release_id:int|None=None,
    distribution:Literal["signed","internal"]="signed",agent_id:int|None=None,actor=Depends(platform_actor),db=Depends(get_db)):
    return installer_download_url(platform,arch,release_id,distribution,agent_id,actor=actor,db=db)


# 平台诊断使用独立的公司范围，不借用成员令牌。
def diagnostic_scope(db, actor, user_id=None, agent_id=None):
    for model, identity in ((User, user_id), (HubAgent, agent_id)):
        if identity:
            row = db.get(model, identity)
            if not row or row.company_id != actor.company_id:
                s.fail("筛选对象不存在", 404)


def diagnostic_dates(query, column, start, end):
    if start and end and (end < start or (end-start).days > 365):
        s.fail("请选择不超过366天的有效日期范围", 422)
    if start:
        query = query.where(column >= datetime.combine(start, time.min)-timedelta(hours=8))
    if end:
        query = query.where(column < datetime.combine(end+timedelta(days=1), time.min)-timedelta(hours=8))
    return query


def unresolved_items():
    return or_(MatrixItem.status == "awaiting_attention",
        (MatrixItem.status == "running") & (MatrixItem.stage == "waiting_verification"))


def diagnostic_runs(db, actor, start=None, end=None, user_id=None, agent_id=None, site="", task="",
                    status="", unresolved=False, q="", run_id=None, page=1, page_size=25):
    diagnostic_scope(db, actor, user_id, agent_id)
    query = select(MatrixRun.id).where(MatrixRun.company_id == actor.company_id)
    if user_id: query = query.where(MatrixRun.owner_id == user_id)
    if agent_id: query = query.where(MatrixRun.agent_id == agent_id)
    if task: query = query.where(MatrixRun.frozen['config']['tasks'].contains(task))
    if run_id: query = query.where(MatrixRun.id == run_id)
    if status == "waiting_verification":
        query = query.where(MatrixRun.id.in_(select(MatrixItem.run_id).where(
            MatrixItem.company_id == actor.company_id, MatrixItem.status == "running", MatrixItem.stage == "waiting_verification")))
    elif status:
        query = query.where(MatrixRun.status == status)
    if unresolved:
        query = query.where(MatrixRun.status.in_(s.ACTIVE), or_(MatrixRun.status == "awaiting_attention",
            MatrixRun.id.in_(select(MatrixItem.run_id).where(MatrixItem.company_id == actor.company_id, unresolved_items()))))
    else:
        query = diagnostic_dates(query, MatrixRun.created_at, start, end)
    if q or site:
        matches = select(MatrixItem.run_id).join(MatrixEnvironment, MatrixEnvironment.id == MatrixItem.environment_id).outerjoin(
            MatrixShop, MatrixShop.id == MatrixItem.shop_id).where(MatrixItem.company_id == actor.company_id)
        if site:
            env_site = func.coalesce(MatrixEnvironment.override_site, MatrixEnvironment.observed_site)
            matches = matches.where(env_site.is_(None) if site == "unknown" else env_site == site)
        if q:
            matches = matches.where(or_(*[column.contains(q, autoescape=True) for column in (
                MatrixEnvironment.name, MatrixEnvironment.container_code, MatrixEnvironment.serial, MatrixShop.name, MatrixShop.external_id)]))
        query = query.where(MatrixRun.id.in_(matches))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    ordered = query.order_by(MatrixRun.created_at.asc(), MatrixRun.id.asc()) if unresolved else query.order_by(MatrixRun.id.desc())
    ids = list(db.scalars(ordered.offset((page-1)*page_size).limit(page_size)))
    records = {r.id:r for r in db.scalars(select(MatrixRun).where(MatrixRun.company_id == actor.company_id, MatrixRun.id.in_(ids)))}
    environments = defaultdict(list)
    environment_rows = db.execute(select(MatrixItem.run_id, MatrixItem.environment_id, MatrixEnvironment.name,
        MatrixEnvironment.container_code).outerjoin(MatrixEnvironment,
        (MatrixEnvironment.id == MatrixItem.environment_id) & (MatrixEnvironment.company_id == actor.company_id)
    ).where(MatrixItem.company_id == actor.company_id, MatrixItem.run_id.in_(ids)).order_by(MatrixItem.id))
    frozen_names = {identity:{env['id']:env for env in run.frozen.get('environments', [])} for identity,run in records.items()}
    for run_id, environment_id, name, container_code in environment_rows:
        frozen = frozen_names[run_id].get(environment_id, {})
        environments[run_id].append({"id":environment_id,
            "name":frozen.get('name') or name or frozen.get('container_code') or container_code or f"环境 #{environment_id}"})
    counts = dict(db.execute(select(MatrixItem.run_id, func.count()).where(MatrixItem.company_id == actor.company_id,
        MatrixItem.run_id.in_(ids)).group_by(MatrixItem.run_id)).all())
    attention = dict(db.execute(select(MatrixItem.run_id, func.count()).where(MatrixItem.company_id == actor.company_id,
        MatrixItem.run_id.in_(ids), unresolved_items()).group_by(MatrixItem.run_id)).all())
    names = {u.id:u.name for u in db.scalars(select(User).where(User.company_id == actor.company_id))}
    agents = {a.id:a.name for a in db.scalars(select(HubAgent).where(HubAgent.company_id == actor.company_id))}
    pending = {}
    for info in queue_status(db, actor.company_id, ids).values():
        pending.setdefault(info["run_id"], info)
    items = []
    for identity in ids:
        run = records[identity]
        issue = db.scalar(select(MatrixItem).where(MatrixItem.run_id == identity, MatrixItem.company_id == actor.company_id,
            unresolved_items()).order_by(MatrixItem.id))
        version = db.scalar(select(MatrixPlanVersion).where(MatrixPlanVersion.plan_id == run.plan_id, MatrixPlanVersion.revision == run.plan_revision))
        items.append({"id":identity, "owner_id":run.owner_id, "owner_name":names.get(run.owner_id), "agent_id":run.agent_id,
            "device_name":agents.get(run.agent_id), "queue":pending.get(identity), "plan_id":run.plan_id, "plan_name":version.payload.get('name') if version else None,
            "tasks":run.frozen.get('config', {}).get('tasks', []), "status":run.status, "created_at":s.instant(run.created_at),
            "completed_at":s.instant(run.completed_at), "environment_count":counts.get(identity, 0),
            "environments":environments.get(identity, []),
            "attention_count":attention.get(identity, 0), "issue":issue.error or ('等待安全验证' if issue.stage == 'waiting_verification' else '等待人工核对平台结果') if issue else None,
            "issue_item_id":issue.id if issue else None})
    return {"items":items, "total":total, "page":page, "page_size":page_size, "as_of":s.instant(s.utcnow())}


@platform_router.get("/companies/{company_id}/runs")
def platform_runs(company_id:int, start:date|None=None, end:date|None=None,
    user_id:int|None=Query(None,gt=0), agent_id:int|None=Query(None,gt=0),
    site:Literal["","MY","ID","unknown"]="", task:Literal["","shop.collect","listing.catalog","promotion.flash_sale.renew"]="",
    status:Literal["","queued","running","succeeded","failed","partial_success","awaiting_attention","cancelled","waiting_verification"]="",
    unresolved:bool=False, q:str=Query("",max_length=200), run_id:int|None=Query(None,gt=0),
    page:int=Query(1,ge=1), page_size:int=Query(25,ge=1,le=50), actor=Depends(platform_actor), db=Depends(get_db)):
    return diagnostic_runs(db, actor, start, end, user_id, agent_id, site, task, status, unresolved, q, run_id, page, page_size)


def platform_run(db, actor, identity):
    run = db.get(MatrixRun, identity)
    if not run or run.company_id != actor.company_id: s.fail("运行不存在", 404)
    return run


@platform_router.get("/companies/{company_id}/runs/{identity}")
def platform_run_detail(company_id:int, identity:int, actor=Depends(platform_actor), db=Depends(get_db)):
    from . import flash_sales
    detail = s.run_view(db, platform_run(db, actor, identity))
    pending = queue_status(db, company_id, [identity])
    for item in detail["items"]:
        if item["id"] in pending:
            item["queue"] = pending[item["id"]]
    return flash_sales.add_run_results(db, detail, company_id, include_attention=True)


@platform_router.get("/companies/{company_id}/runs/{identity}/events")
def platform_run_events(company_id:int, identity:int, after_seq:int=Query(0,ge=0), item_id:int|None=Query(None,gt=0),
    actor=Depends(platform_actor), db=Depends(get_db)):
    platform_run(db, actor, identity)
    attempts = {a.id:a for a in db.scalars(select(MatrixAttempt).join(MatrixItem, MatrixItem.id == MatrixAttempt.item_id).where(
        MatrixItem.run_id == identity, MatrixItem.company_id == actor.company_id))}
    query = select(MatrixEvent).where(MatrixEvent.run_id == identity, MatrixEvent.seq > after_seq)
    if item_id:
        item = db.get(MatrixItem, item_id)
        if not item or item.run_id != identity or item.company_id != actor.company_id: s.fail("执行项不存在", 404)
        query = query.where(or_(MatrixEvent.attempt_id.in_([a.id for a in attempts.values() if a.item_id == item_id]),
            MatrixEvent.payload['item_id'].as_integer() == item_id))
    return [{"seq":e.seq,"kind":e.kind,"payload":e.payload,"created_at":s.instant(e.created_at),
        "item_id":attempts[e.attempt_id].item_id if e.attempt_id in attempts else e.payload.get('item_id'),
        "attempt_number":attempts[e.attempt_id].number if e.attempt_id in attempts else None}
        for e in db.scalars(query.order_by(MatrixEvent.seq).limit(500))]


@platform_router.get('/companies/{company_id}/run-items/{identity}/attention')
def platform_attention_state(identity: int, renewal_id: int | None = Query(None, gt=0),
    actor=Depends(platform_actor), db=Depends(get_db)):
    item, run, row = attention.target(db, actor, identity, renewal_id)
    return attention.context(db, actor, item, run, row)


@platform_router.post('/companies/{company_id}/run-items/{identity}/attention/checks')
def platform_attention_start(identity: int, payload: AttentionTarget, actor=Depends(platform_actor), db=Depends(get_db)):
    return attention.start(db, actor, identity, payload.renewal_id)


@platform_router.post('/companies/{company_id}/run-items/{identity}/attention/resolve')
def platform_attention_resolve(identity: int, payload: AttentionDecision, actor=Depends(platform_actor), db=Depends(get_db)):
    return attention.decide(db, actor, identity, payload)


@platform_router.post('/companies/{company_id}/run-items/{identity}/attention/platform')
def platform_attention_open(identity: int, payload: AttentionTarget, actor=Depends(platform_actor), db=Depends(get_db)):
    return attention.open_platform(db, actor, identity, payload.renewal_id)


@platform_router.get("/companies/{company_id}/fires")
def platform_fires(company_id:int, start:date|None=None, end:date|None=None, user_id:int|None=Query(None,gt=0),
    agent_id:int|None=Query(None,gt=0), plan_id:int|None=Query(None,gt=0),
    status:Literal["","created","missed","waiting_device","skipped_busy","failed","preparing","cancelled_changed"]="",
    page:int=Query(1,ge=1), page_size:int=Query(25,ge=1,le=50), actor=Depends(platform_actor), db=Depends(get_db)):
    diagnostic_scope(db, actor, user_id, agent_id)
    query = select(MatrixFire.id).join(MatrixPlan, MatrixPlan.id == MatrixFire.plan_id).outerjoin(
        MatrixPlanVersion, (MatrixPlanVersion.plan_id == MatrixFire.plan_id) & (MatrixPlanVersion.revision == MatrixFire.revision)
    ).where(MatrixPlan.company_id == actor.company_id)
    if user_id: query = query.where(MatrixPlan.owner_id == user_id)
    if agent_id: query = query.where(func.coalesce(MatrixPlanVersion.payload['agent_id'].as_integer(), MatrixPlan.agent_id) == agent_id)
    if plan_id:
        plan = db.get(MatrixPlan, plan_id)
        if not plan or plan.company_id != actor.company_id: s.fail("计划不存在", 404)
        query = query.where(MatrixFire.plan_id == plan_id)
    if status: query = query.where(MatrixFire.status == status)
    query = diagnostic_dates(query, MatrixFire.fire_at, start, end)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    ids = list(db.scalars(query.order_by(MatrixFire.fire_at.desc(), MatrixFire.id.desc()).offset((page-1)*page_size).limit(page_size)))
    items = []
    for identity in ids:
        fire = db.get(MatrixFire, identity)
        plan = db.get(MatrixPlan, fire.plan_id)
        version = db.scalar(select(MatrixPlanVersion).where(MatrixPlanVersion.plan_id == plan.id, MatrixPlanVersion.revision == fire.revision))
        snapshot = version.payload if version else {}
        owner, agent = db.get(User, plan.owner_id), db.get(HubAgent, snapshot.get('agent_id', plan.agent_id))
        run = db.get(MatrixRun, fire.run_id) if fire.run_id else None
        items.append({"id":fire.id,"plan_id":plan.id,"plan_name":snapshot.get('name', plan.name),"revision":fire.revision,
            "owner_name":owner.name if owner else None,"device_name":agent.name if agent else None,
            "fire_at":s.instant(fire.fire_at),"first_checked_at":s.instant(fire.first_checked_at),"checked_at":s.instant(fire.checked_at),
            "status":fire.status,"reason":fire.reason or '历史记录未保存具体原因',"reason_code":fire.reason_code,
            "will_retry":fire.status == 'waiting_device' and not plan.deleted and bool(plan.config.get('scheduled')) and plan.revision == fire.revision,
            "run_id":fire.run_id,"run_status":run.status if run and run.company_id == actor.company_id else None})
    return {"items":items,"total":total,"page":page,"page_size":page_size}
