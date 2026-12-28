"""ERP 会话与受限设备令牌使用不同的协议5入口。"""
import csv
import io
import secrets
from typing import Annotated, Literal
from uuid import UUID
from urllib.parse import quote
from decimal import Decimal
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, File, Form, Request, Query, Response, HTTPException, UploadFile
from pydantic import PositiveInt, StringConstraints
from sqlalchemy import and_, select, func, or_, String
from sqlalchemy.orm import defer
from ..database import get_db
from ..security import current_user
from ..models import HubAgent, HubUploadTask, User, Role, Company
from .. import hub
from ..supply_common import digest
from ..finance_import import MAX_BYTES
from .models import *
from .schemas import *
from . import ad_analysis, ads, service as s, collections as c, listing, orders, permissions, settlements, shop_templates

router = APIRouter(prefix="/hub-v5", tags=["TK矩阵管理"])
OrderStatusValue = Annotated[str, StringConstraints(min_length=1, max_length=120)]
ProductSort = Literal['sales_count','gmv','impressions','clicks','ctr','historical_order_count']


def internal_actor(actor=Depends(current_user), db=Depends(get_db)):
    if not actor.company_id or actor.role not in permissions.ROLES: s.fail("请使用已支持矩阵的公司账号",403)
    company=db.get(Company,actor.company_id)
    if not company or not company.is_active:s.fail("公司不可用",403)
    db.info["matrix_authenticated"] = {"user_id": actor.id, "token_version": actor.token_version}
    return actor


def matrix_user(request: Request, actor=Depends(internal_actor), db=Depends(get_db)):
    permissions.require_access(db, actor)
    db.info.pop("matrix_local_agent_id", None)
    identity = request.headers.get("X-Matrix-Install-UUID")
    if identity is not None:
        try: identity = str(UUID(identity))
        except ValueError: s.fail("本机连接器身份无效，请重启连接器", 422)
        agent = db.scalar(select(HubAgent).join(MatrixDevice, MatrixDevice.agent_id == HubAgent.id).where(
            MatrixDevice.install_uuid == identity, HubAgent.company_id == actor.company_id,
            HubAgent.user_id == actor.id, HubAgent.is_active.is_(True)))
        if not agent: s.fail("本机连接器尚未绑定当前账号，或尚未完成首次心跳，请核对授权", 403)
        db.info["matrix_local_agent_id"] = agent.id
    return actor


def matrix_admin(actor=Depends(internal_actor)):
    admin(actor)
    return actor


@router.get("/access")
def my_access(actor=Depends(internal_actor), db=Depends(get_db)):
    return permissions.access(db, actor)


def agent_auth(request: Request, db=Depends(get_db)):
    if request.headers.get("X-Hub-Protocol") != "5": s.fail("需要协议5", 426)
    from ..main import hub_agent_from_request
    agent = hub_agent_from_request(request, db)
    owner = db.get(User, agent.user_id)
    if owner.role not in permissions.ROLES: s.fail("账号不能运行矩阵任务", 403)
    db.info["matrix_authenticated"] = {"user_id": owner.id, "agent_id": agent.id, "token_hash": agent.token_hash}
    return agent


def admin(actor):
    if actor.role != Role.COMPANY_ADMIN: s.fail("仅公司管理员可操作", 403)


@router.get("/config")
def config(actor=Depends(matrix_user), db=Depends(get_db)):
    row = db.get(MatrixCompany, actor.company_id)
    return {"enabled": bool(row and row.enabled), "listing_enabled": bool(row and row.enabled)}


@router.put("/config")
def set_config(payload: CompanyInput, actor=Depends(matrix_user), db=Depends(get_db)):
    s.fail("请在 admin 公司配置中设置启用 TK 矩阵", 403)


@router.get("/agents")
def agents(actor=Depends(matrix_user), db=Depends(get_db)):
    query = select(HubAgent).where(HubAgent.company_id == actor.company_id)
    query = query.where(HubAgent.user_id == actor.id)
    if db.info.get("matrix_local_agent_id"):
        query = query.where(HubAgent.id == db.info["matrix_local_agent_id"])
    return [s.device_view(db, a) for a in db.scalars(query.order_by(HubAgent.name))]


@router.get("/local-device")
def local_device(actor=Depends(matrix_user), db=Depends(get_db)):
    identity = db.info.get("matrix_local_agent_id")
    if not identity: s.fail("请先启动并识别本机连接器", 422)
    return s.device_view(db, db.get(HubAgent, identity))


@router.get("/agent/config")
def agent_config(agent=Depends(agent_auth), db=Depends(get_db)):
    owner = db.get(User, agent.user_id)
    return {"user": {"id": owner.id, "name": owner.name}, "configured": True,
        "protocol": 5, **config(owner, db), "permissions": permissions.access(db, owner)}


@router.post("/agent/update-activation")
def reserve_update(agent=Depends(agent_auth), db=Depends(get_db)):
    # 与创建、重试、迁移共用公司锁，避免最后一次空闲检查与进程重启之间又有任务入队。
    s.guard(db, agent.company_id)
    device = db.get(MatrixDevice, agent.id)
    if not device or s.updating(device) or s.update_blocked(db, agent.id):
        return {"allowed": False}
    device.update_state = {**device.update_state, "activation_until": (s.utcnow()+timedelta(seconds=120)).isoformat()}
    db.commit()
    return {"allowed": True}


@router.post("/agent/heartbeat")
def heartbeat(payload: Heartbeat, agent=Depends(agent_auth), db=Depends(get_db)):
    s.guard(db, agent.company_id)
    device = db.get(MatrixDevice, agent.id)
    occupied = db.scalar(select(MatrixDevice).where(MatrixDevice.install_uuid == str(payload.install_uuid)))
    if occupied and occupied.agent_id != agent.id:
        previous = db.get(HubAgent, occupied.agent_id)
        if not previous or previous.is_active or previous.company_id != agent.company_id or previous.user_id != agent.user_id:
            s.fail("安装身份已被另一设备授权使用，请核对原设备授权")
        if db.scalar(select(MatrixRun.id).where(MatrixRun.agent_id == previous.id, MatrixRun.status.in_(["queued", "running", "awaiting_attention"]))):
            s.fail("请先在 ERP 处理原连接器未结束的运行")
        if db.scalar(select(HubUploadTask.id).where(HubUploadTask.agent_id == previous.id, HubUploadTask.status.in_(["running", "awaiting_attention"]))):
            s.fail("请先在 ERP 处理原连接器的旧版上品任务")
        for access in db.scalars(select(MatrixAccess).where(MatrixAccess.agent_id == previous.id)): access.available = False
        db.delete(occupied)
        db.flush()
    if device and device.install_uuid != str(payload.install_uuid): s.fail("设备安装身份不一致，请重新配对")
    if not device:
        device = MatrixDevice(agent_id=agent.id, install_uuid=str(payload.install_uuid), version=payload.version, hub_identity=payload.hub_identity or "")
        db.add(device)
    # 新连接器省略身份，始终使用 ERP 保存的配置；保留旧协议5的显式身份兼容。
    if payload.hub_identity is not None and device.hub_identity != payload.hub_identity:
        device.sync_at = None
        for access in db.scalars(select(MatrixAccess).where(MatrixAccess.agent_id == agent.id)): access.available = False
        device.hub_identity = payload.hub_identity
    reservation = device.update_state["activation_until"] if device.update_state and s.updating(device) else None
    before = s.executor_snapshot(device) if reservation else None
    device.version, device.hub_connected = payload.version, payload.hub_connected
    device.capabilities = payload.capabilities
    device.local_paused = payload.local_paused
    # 状态仅取公开枚举，不接收路径、异常原文或凭据。
    device.update_state = {k: str(v)[:100] for k,v in payload.update_state.items() if k in {"status", "version", "plugin_version", "plugin_digest", "error_code", "target_version", "progress", "distribution", "failed_sha256", "release_id"}}
    if reservation and before == s.executor_snapshot(device):
        device.update_state["activation_until"] = reservation
    device.update_state["manual_required"] = payload.update_state.get("manual_required") is True
    device.update_state["manual_flash_selection"] = payload.update_state.get("manual_flash_selection") is True
    device.update_state["manual_flash_recheck"] = payload.update_state.get("manual_flash_recheck") is True
    device.update_state["products_only"] = payload.update_state.get("products_only") is True
    device.update_state["ad_overview"] = payload.update_state.get("ad_overview") is True
    device.update_state["split_products"] = payload.update_state.get("split_products") is True
    device.update_state["collection_steps"] = payload.update_state.get("collection_steps") is True
    if payload.my_local_pilot_environment:
        device.update_state['my_local_pilot_environment'] = payload.my_local_pilot_environment
    db.commit()
    owner = db.get(User, agent.user_id)
    grant = permissions.access(db, owner)
    conf = config(owner, db)
    return {"paused": device.paused, "hub_identity": device.hub_identity, "permissions": grant,
        "enabled": conf["enabled"] and grant["enabled"], "listing_enabled": conf["listing_enabled"] and grant["listing_enabled"],
        "typed_shop_profiles": True, "settlement_exports": True, "order_exports": True, "combined_order_exports": True,
        "collection_reports": True, "local_report_exports": True}


@router.put("/agents/{identity}/connection")
def set_connection(identity: int, payload: ConnectionInput, actor=Depends(matrix_user), db=Depends(get_db)):
    s.guard(db, actor.company_id)
    s.require_local_agent(db, identity)
    agent = db.get(HubAgent, identity)
    if not agent or not agent.is_active or agent.company_id != actor.company_id or not getattr(actor, "platform_management", False) and agent.user_id != actor.id:
        s.fail("设备不存在", 404)
    device = db.get(MatrixDevice, identity)
    if not device: s.fail("请先启动新版连接器")
    if device.hub_identity != payload.hub_identity:
        if db.scalar(select(MatrixRun.id).where(MatrixRun.agent_id == identity, MatrixRun.status.in_(["queued", "running", "awaiting_attention"]))):
            s.fail("请先结束或处理此设备的运行，再修改 Hub 团队身份")
        if db.scalar(select(HubUploadTask.id).where(HubUploadTask.agent_id == identity, HubUploadTask.status.in_(["running", "awaiting_attention"]))):
            s.fail("请先处理此设备的旧版上品任务")
        before = device.hub_identity
        device.hub_identity, device.sync_at = payload.hub_identity, None
        for access in db.scalars(select(MatrixAccess).where(MatrixAccess.agent_id == identity)): access.available = False
        s.audit(db, actor, "device.connection", identity, {"before": before, "after": payload.hub_identity})
    db.commit()
    return s.device_view(db, agent)


@router.post("/agents/{identity}/commands")
def device_command(identity: int, payload: DeviceCommand, actor=Depends(matrix_user), db=Depends(get_db)):
    s.guard(db, actor.company_id)
    s.require_local_agent(db, identity)
    agent = db.get(HubAgent, identity)
    if not agent or agent.company_id != actor.company_id or not getattr(actor, "platform_management", False) and agent.user_id != actor.id: s.fail("设备不存在", 404)
    device = db.get(MatrixDevice, identity)
    if payload.kind == "revoke":
        admin(actor); agent.is_active = False
    elif payload.kind in {"pause", "resume"}:
        if not device: s.fail("设备尚未升级协议5")
        device.paused = payload.kind == "pause"
    if payload.kind == "refresh" and not s.device_view(db, agent)["online"]: s.fail("设备离线，无法刷新")
    command_payload={}
    if payload.kind=='retry_update':
        if not device or not agent.is_active or not s.device_view(db,agent)['online']:s.fail('设备离线或已撤销，无法请求重试')
        if not device.update_state.get('manual_required') or device.update_state.get('error_code') not in {'LAUNCH_PERMISSION_DENIED','NEW_VERSION_START_FAILED','UPDATE_LAUNCH_FAILED','UPDATE_INTERRUPTED'}:s.fail('当前失败不能直接重试，请下载新版或联系管理员')
        command_payload={'expected_sha256':device.update_state.get('failed_sha256','')}
        if len(command_payload['expected_sha256'])!=64:s.fail('缺少失败版本记录，请从本机托盘重试')
        pending=db.scalars(select(MatrixCommand).where(MatrixCommand.agent_id==identity,MatrixCommand.kind=='retry_update',MatrixCommand.acknowledged_at.is_(None),MatrixCommand.expires_at>s.utcnow())).all()
        for queued in pending:
            if queued.payload==command_payload:return {'command_id':queued.id,'status':'requested'}
    command = MatrixCommand(company_id=actor.company_id, agent_id=identity, kind=payload.kind, payload=command_payload, expires_at=s.utcnow()+(timedelta(days=1) if payload.kind=='retry_update' else timedelta(minutes=5)))
    db.add(command); s.audit(db, actor, "device."+payload.kind, identity, {}); db.commit()
    return {"command_id": command.id, "status": "requested"}


@router.get("/agent/commands")
def commands(agent=Depends(agent_auth), db=Depends(get_db)):
    return [{"id": r.id, "kind": r.kind, "payload": r.payload} for r in db.scalars(select(MatrixCommand).where(MatrixCommand.agent_id == agent.id,
        MatrixCommand.acknowledged_at.is_(None), MatrixCommand.expires_at > s.utcnow()).order_by(MatrixCommand.id).limit(100))]


@router.post("/agent/commands/{identity}/ack")
def ack(identity: int, agent=Depends(agent_auth), db=Depends(get_db)):
    s.guard(db, agent.company_id)
    row = db.get(MatrixCommand, identity)
    if not row or row.agent_id != agent.id or row.company_id != agent.company_id: s.fail("命令不存在", 404)
    if row.expires_at < s.utcnow(): s.fail("命令已过期")
    row.acknowledged_at = s.utcnow(); db.commit(); return {"acknowledged": True}


@router.post("/agent/environment-syncs")
def sync_start(payload: SyncInput, agent=Depends(agent_auth), db=Depends(get_db)):
    s.guard(db, agent.company_id); s.enabled(db, agent.company_id)
    permissions.require_access(db, db.get(User, agent.user_id))
    device = db.get(MatrixDevice, agent.id)
    if not device or device.hub_identity != payload.hub_identity: s.fail("Hub身份不一致")
    old = db.scalar(select(MatrixSync).where(MatrixSync.agent_id == agent.id, MatrixSync.snapshot_key == payload.snapshot_key))
    if old:
        if any(getattr(old,k) != v for k,v in payload.model_dump().items()): s.fail("目录快照幂等内容不一致")
        return {"id": old.id, "status": old.status}
    row = MatrixSync(company_id=agent.company_id, agent_id=agent.id, **payload.model_dump())
    db.add(row); db.commit(); return {"id": row.id, "status": row.status}


def get_sync(db, agent, identity):
    row = db.get(MatrixSync, identity)
    if not row or row.agent_id != agent.id or row.company_id != agent.company_id: s.fail("目录同步不存在", 404)
    return row


@router.put("/agent/environment-syncs/{identity}/parts/{number}")
def sync_part(identity: int, number: int, payload: DirectoryPart, agent=Depends(agent_auth), db=Depends(get_db)):
    s.guard(db, agent.company_id)
    row = get_sync(db, agent, identity)
    values = [v.model_dump() for v in payload.entries]
    checksum = c.part(db, "directory", row.id, number, row.part_count, values)
    db.commit(); return {"digest": checksum}


@router.post("/agent/environment-syncs/{identity}/commit")
def sync_commit(identity: int, agent=Depends(agent_auth), db=Depends(get_db)):
    s.guard(db, agent.company_id); s.enabled(db, agent.company_id)
    permissions.require_access(db, db.get(User, agent.user_id))
    row = get_sync(db, agent, identity)
    if row.status == "committed": return {"status": row.status}
    device = db.get(MatrixDevice, agent.id)
    if not device or device.hub_identity != row.hub_identity: s.fail("同步期间Hub身份发生变化")
    latest = db.scalar(select(func.max(MatrixSync.version)).where(MatrixSync.agent_id == agent.id, MatrixSync.status == "committed"))
    if latest is not None and row.version <= latest: s.fail("旧目录快照拒绝提交")
    entries = [entry for part in c.parts(db, "directory", row.id, row.part_count) for entry in part.payload]
    if len(entries) != row.expected_count or len({e["container_code"] for e in entries}) != len(entries): s.fail("目录数量或分页完整性错误", 422)
    for access in db.scalars(select(MatrixAccess).where(MatrixAccess.agent_id == agent.id)): access.available = False
    for value in entries:
        env = db.scalar(select(MatrixEnvironment).where(MatrixEnvironment.company_id == agent.company_id, MatrixEnvironment.hub_identity == row.hub_identity, MatrixEnvironment.container_code == value["container_code"]))
        values = {"name": value["name"], "group_name": value["group_name"], "serial": value["serial"], "account_names": value["account_names"]}
        if value["site"]: values["observed_site"] = value["site"]
        if not env:
            env = MatrixEnvironment(company_id=agent.company_id, hub_identity=row.hub_identity, container_code=value["container_code"], **values)
            db.add(env); db.flush()
        else:
            changed = any(getattr(env,k) != v for k,v in values.items())
            for k,v in values.items(): setattr(env,k,v)
            if changed: env.revision += 1
        env.observed_at = s.utcnow()
        access = db.scalar(select(MatrixAccess).where(MatrixAccess.agent_id == agent.id, MatrixAccess.environment_id == env.id))
        if not access:
            access = MatrixAccess(agent_id=agent.id, environment_id=env.id); db.add(access)
        access.available, access.seen_at = True, s.utcnow()
    row.status, device.sync_at = "committed", s.utcnow()
    db.commit(); return {"status": row.status, "count": len(entries)}


@router.get("/plan-environments")
def plan_environments(agent_id: int = Query(gt=0), actor=Depends(matrix_user), db=Depends(get_db)):
    s.require_local_agent(db, agent_id)
    agent = db.get(HubAgent, agent_id)
    if not agent or agent.company_id != actor.company_id or agent.user_id != actor.id or not agent.is_active:
        s.fail("请选择自己的执行设备", 422)
    query = s.environment_query(db, actor, {"agent_id": agent_id})
    shops = {shop.id: shop.name for shop in db.scalars(select(MatrixShop).where(MatrixShop.company_id == actor.company_id))}
    return {"items": [{"id": env.id, "name": env.name, "container_code": env.container_code, "site": s.environment_site(env), "shop_type": env.shop_type,
        "group": env.group_name, "shop_name": shops.get(env.shop_id), "account_names": env.account_names}
        for env in db.scalars(query)]}


@router.get("/environments")
def environments(q: str = "", site: str = "", shop_type: ShopType | Literal['', 'unknown'] = "", group: str = "", agent_id: int | None = None, status: str = "", collection: str = "", exact: str = "", executable: str = "", ungrouped: bool = False, collected: bool | None = None,
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100), actor=Depends(matrix_user), db=Depends(get_db)):
    filters = {"q": q, "site": site, "shop_type": shop_type, "group": group, "ungrouped": ungrouped, "collected": collected, "agent_id": agent_id, "status": status, "collection": collection, "executable": executable, "exact": exact.splitlines() if exact else []}
    query = s.environment_query(db, actor, filters)
    count = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    envs = db.scalars(query.offset((page-1)*page_size).limit(page_size)).all()
    exact_values = filters["exact"]
    matches = {}
    if exact_values:
        for env in db.scalars(query):
            for v in exact_values:
                if v in {env.name, env.container_code, env.serial}: matches.setdefault(v, []).append(env.id)
    groups = db.scalars(s.environment_query(db, actor).order_by(None).with_only_columns(MatrixEnvironment.group_name).distinct().order_by(MatrixEnvironment.group_name)).all()
    operations = s.operation_views(db, [env.id for env in envs], actor)
    totals = orders.latest_order_totals(db, actor, [env.id for env in envs])
    return {"groups": groups, "items": [{**s.env_view(db, env, actor, operations[env.id]), "order_summary": totals.get(env.id)} for env in envs],
        "total": count, "page": page, "page_size": page_size,
        "unmatched": [v for v in exact_values if v not in matches], "duplicates": {v: ids for v,ids in matches.items() if len(ids)>1}}


@router.patch("/environments/{identity}/overrides")
def override(identity: int, payload: Override, actor=Depends(matrix_user), db=Depends(get_db)):
    s.guard(db, actor.company_id)
    env = db.scalar(s.environment_query(db, actor).where(MatrixEnvironment.id == identity))
    if not env: s.fail("环境不存在",404)
    if payload.expected_revision != env.revision: s.fail("环境已修改，请刷新")
    s.audit(db, actor, "environment.site", identity, {"before":env.override_site,"after":payload.site,"reason":payload.reason})
    env.override_site, env.revision = payload.site, env.revision+1
    db.commit(); return {"revision":env.revision}


@router.patch("/environments/overrides")
def batch_override(payload: BatchOverride, actor=Depends(matrix_user), db=Depends(get_db)):
    s.guard(db, actor.company_id)
    fields = payload.model_fields_set & {"site", "shop_type", "activity_status"}
    if not fields or any(getattr(payload, field) is None for field in fields & {'shop_type', 'activity_status'}):
        s.fail('请选择要修改的站点、店铺类型或活跃状态', 422)
    expected={t.id:t.expected_revision for t in payload.environments}
    if len(expected)!=len(payload.environments):s.fail("环境不能重复",422)
    rows=db.scalars(s.environment_query(db,actor).where(MatrixEnvironment.id.in_(expected))).all()
    if len(rows)!=len(expected):s.fail("部分环境已不可访问",404)
    if any(row.revision!=expected[row.id] for row in rows):s.fail("部分环境已修改，整批未保存；请刷新后重新选择")
    if 'shop_type' in fields:
        changed = [row for row in rows if row.shop_type != payload.shop_type]
        s.require_idle_shop_types(db, actor, changed)
        queued = db.scalars(select(MatrixItem).where(MatrixItem.company_id == actor.company_id,
            MatrixItem.status == 'queued', MatrixItem.environment_id.in_([row.id for row in changed]))).all() if changed else []
        for item in queued:
            s.cancel_queued(db, item, '环境店铺类型已变更，请重新预览执行')
        for run_id in {item.run_id for item in queued}:
            s.recompute(db, db.get(MatrixRun, run_id))
        for row in changed:
            row.shop_id = db.scalar(select(MatrixShop.id).where(MatrixShop.company_id == actor.company_id,
                MatrixShop.environment_id == row.id, MatrixShop.shop_type == payload.shop_type))
            if row.shop_id is None:
                row.shop_id = db.scalar(select(MatrixShop.id).join(MatrixItem, MatrixItem.shop_id == MatrixShop.id).where(
                    MatrixShop.company_id == actor.company_id, MatrixItem.environment_id == row.id,
                    MatrixShop.shop_type == payload.shop_type).order_by(MatrixItem.id.desc()).limit(1))
    for row in rows:
        for field in sorted(fields):
            attr = "override_site" if field == "site" else field
            value = getattr(payload, field)
            s.audit(db,actor,"environment."+field,row.id,{"before":getattr(row,attr),"after":value,"reason":payload.reason})
            setattr(row,attr,value)
        row.revision += 1
    db.commit();return {"items":[{"id":row.id,"revision":row.revision} for row in rows]}


@router.post("/manual/preview")
def manual_preview(payload: ManualPreviewInput, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.manual_preview(db, actor, payload)


@router.post("/manual/runs")
def manual_runs(payload: ManualRunsInput, request: Request, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.manual_runs(db, actor, payload, request.headers.get("Idempotency-Key"))


@router.get("/operations")
def operations(actor=Depends(matrix_user), db=Depends(get_db)):
    rows = db.scalars(select(MatrixOperation).where(MatrixOperation.company_id==actor.company_id, MatrixOperation.owner_id==actor.id, MatrixOperation.deleted.is_(False)).order_by(MatrixOperation.id))
    plans = db.scalars(select(MatrixPlan).where(MatrixPlan.company_id==actor.company_id, MatrixPlan.owner_id==actor.id, MatrixPlan.deleted.is_(False))).all()
    return [{**s.operation_view(row), "plans": [{"id": p.id, "name": p.name} for p in plans if p.config["operation_id"]==row.id]} for row in rows]


@router.post("/operations")
def operation_create(payload: OperationInput, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.save_operation(db, actor, payload)


@router.patch("/operations/{identity}")
def operation_update(identity: int, payload: OperationInput, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.save_operation(db, actor, payload, identity)


@router.delete("/operations/{identity}")
def operation_delete(identity: int, expected_revision: int, actor=Depends(matrix_user), db=Depends(get_db)):
    s.guard(db, actor.company_id)
    operation = s.get_operation(db, actor, identity)
    if operation.revision != expected_revision: s.fail("操作方案已修改，请刷新后重试")
    plans = db.scalars(select(MatrixPlan).where(MatrixPlan.company_id==actor.company_id, MatrixPlan.owner_id==actor.id, MatrixPlan.deleted.is_(False)))
    if any(p.config["operation_id"]==identity for p in plans): s.fail("操作方案仍被运营计划引用，请先调整或删除相关计划")
    operation.deleted = True
    s.audit(db, actor, "operation.delete", identity, {})
    db.commit()
    return {"deleted": True}


@router.post("/operations/{identity}/preview")
def operation_preview(identity: int, payload: OperationPreviewInput, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.preview(db, actor, None, payload, operation_id=identity)


@router.post("/operations/{identity}/runs")
def operation_run(identity: int, payload: RunInput, request: Request, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.create_run(db, actor, None, payload, request.headers.get("Idempotency-Key"), operation_id=identity)


@router.get("/plans")
def plans(actor=Depends(matrix_user), db=Depends(get_db)):
    result=[]
    for plan in db.scalars(select(MatrixPlan).where(MatrixPlan.company_id == actor.company_id, MatrixPlan.owner_id == actor.id, MatrixPlan.deleted.is_(False)).order_by(MatrixPlan.id)):
        if db.info.get("matrix_local_agent_id") and plan.agent_id != db.info["matrix_local_agent_id"]: continue
        fire=db.scalar(select(MatrixFire).where(MatrixFire.plan_id==plan.id).order_by(MatrixFire.fire_at.desc()).limit(1))
        operation = s.get_operation(db, actor, plan.config["operation_id"])
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        from .scheduling import daily_times, daily_slots
        times = daily_times(plan.config, operation.config['tasks'])
        next_fire = next(slot for slot in daily_slots(now, times) if slot > now)
        result.append({**s.plan_view(plan), "times": times, "operation_name": operation.name, "tasks": operation.config["tasks"],
            "next_fire_at": next_fire if plan.config["scheduled"] else None,
            "last_fire":{"status":fire.status,"fire_at":s.instant(fire.fire_at),"run_id":fire.run_id} if fire else None})
    return result


@router.post("/plans")
def plan_create(payload: PlanInput, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.save_plan(db, actor, payload)


@router.patch("/plans/{identity}")
def plan_update(identity: int, payload: PlanInput, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.save_plan(db, actor, payload, identity)


@router.delete("/plans/{identity}")
def plan_delete(identity: int, expected_revision: int, actor=Depends(matrix_user), db=Depends(get_db)):
    s.guard(db, actor.company_id)
    row = s.owned(db, MatrixPlan, identity, actor, "owner_id")
    if row.revision != expected_revision: s.fail("运营计划已修改")
    row.deleted = True; s.audit(db, actor,"plan.delete",identity,{}); db.commit(); return {"deleted":True}


@router.post("/plans/{identity}/preview")
def preview(identity: int, payload: Input, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.preview(db, actor, identity, payload)


@router.post("/plans/{identity}/runs")
def create_run(identity: int, payload: RunInput, request: Request, actor=Depends(matrix_user), db=Depends(get_db)):
    return s.create_run(db, actor, identity, payload, request.headers.get("Idempotency-Key"))


def history_items(db, actor, environment_id):
    env = db.scalar(s.environment_query(db, actor).where(MatrixEnvironment.id == environment_id))
    if not env: s.fail("环境不存在", 404)
    # 包括识别店铺前失败的执行，以及同一稳定店铺在其他环境中的执行。
    condition = MatrixItem.environment_id == environment_id
    if env.shop_id: condition = or_(condition, MatrixItem.shop_id == env.shop_id)
    return select(MatrixItem.id).join(MatrixRun, MatrixRun.id == MatrixItem.run_id).where(MatrixItem.company_id == actor.company_id, MatrixRun.owner_id == actor.id, condition)


def _run_view_query(query):
    snapshot = MatrixRun.frozen
    return query.options(defer(snapshot, raiseload=True)).add_columns(
        snapshot["environments"], snapshot["operation_name"].as_string(),
        snapshot["executor"], snapshot["config"]["tasks"], snapshot["config"]["collection_steps"],
    )


def _run_view_from_row(db, row, item_ids=None, *, actor=None):
    run, environments, operation_name, executor, tasks, collection_steps = row
    return s.run_view(db, run, item_ids, actor=actor, frozen={
        "environments": environments,
        "operation_name": operation_name,
        "executor": executor,
        "config": {"tasks": tasks, "collection_steps": collection_steps},
    })


@router.get("/runs")
def runs(page: int = Query(1,ge=1), page_size: int = Query(20,ge=1,le=100), environment_id: int | None = Query(None,gt=0),
         task: Literal['promotion.flash_sale.renew'] | None = None, actor=Depends(matrix_user), db=Depends(get_db)):
    query = select(MatrixRun).where(MatrixRun.company_id == actor.company_id)
    query=query.where(MatrixRun.owner_id == actor.id)
    if db.info.get("matrix_local_agent_id"):
        query=query.where(MatrixRun.agent_id == db.info["matrix_local_agent_id"])
    item_ids = history_items(db, actor, environment_id) if environment_id else None
    if item_ids is not None:
        query = query.where(MatrixRun.id.in_(select(MatrixItem.run_id).where(MatrixItem.id.in_(item_ids))))
    if task:
        query = query.where(MatrixRun.frozen['config']['tasks'].cast(String).contains(f'"{task}"'))
    subquery = query.with_only_columns(MatrixRun.status).subquery()
    summary = dict(db.execute(select(subquery.c.status, func.count()).group_by(subquery.c.status)).all())
    # 列表只需要运行摘要。按 ID 分页后仅提取展示所需的快照字段。
    ids = query.with_only_columns(MatrixRun.id)
    active_id = db.scalar(ids.where(MatrixRun.status.in_(["running", "queued", "awaiting_attention"])).order_by(MatrixRun.id).limit(1))
    page_ids = list(db.scalars(ids.order_by(MatrixRun.id.desc()).offset((page-1)*page_size).limit(page_size)))
    run_ids = set(page_ids)
    if active_id is not None:
        run_ids.add(active_id)
    views = {}
    if run_ids:
        for row in db.execute(_run_view_query(query.where(MatrixRun.id.in_(run_ids)))):
            views[row[0].id] = _run_view_from_row(db, row, item_ids)
    return {"items": [views[identity] for identity in page_ids if identity in views],
        "total": db.scalar(select(func.count()).select_from(subquery)), "summary": summary, "active": views.get(active_id)}


@router.get("/runs/{identity}")
def run_detail(identity:int, item_id:int | None=Query(None,gt=0), include_flash_results:bool=False, flash_management:bool=False, actor=Depends(matrix_user), db=Depends(get_db)):
    row = db.execute(_run_view_query(select(MatrixRun).where(
        MatrixRun.id == identity, MatrixRun.company_id == actor.company_id,
    ))).one_or_none()
    s.require_run_access(db, actor, row[0] if row is not None else None)
    if item_id and not db.scalar(select(MatrixItem.id).where(MatrixItem.id==item_id,MatrixItem.run_id==identity)): s.fail("执行项不存在",404)
    item_ids = {item_id} if item_id else None
    if flash_management:
        from .flash_dashboard import visible_items
        item_ids = visible_items(db, actor).where(MatrixItem.run_id == identity)
        if item_id:
            item_ids = item_ids.where(MatrixItem.id == item_id)
    detail = _run_view_from_row(db, row, item_ids, actor=actor)
    if include_flash_results:
        from . import flash_sales
        return flash_sales.add_run_results(db, detail, actor.company_id, s.environment_query(db, actor).with_only_columns(MatrixEnvironment.id))
    return detail


@router.get("/runs/{identity}/events")
def events(identity:int, after_seq:int=Query(0,ge=0), item_id:int | None=Query(None,gt=0), flash_management:bool=False, actor=Depends(matrix_user), db=Depends(get_db)):
    run = db.execute(select(MatrixRun.company_id, MatrixRun.owner_id, MatrixRun.agent_id).where(
        MatrixRun.id == identity,
    )).one_or_none()
    s.require_run_access(db, actor, run)
    attempt_in_run = select(MatrixItem.id).where(
        MatrixItem.id == MatrixAttempt.item_id, MatrixItem.run_id == identity,
    ).correlate(MatrixAttempt).exists()
    query = select(MatrixEvent, MatrixAttempt.item_id, MatrixAttempt.number).outerjoin(
        MatrixAttempt, and_(MatrixAttempt.id == MatrixEvent.attempt_id, attempt_in_run),
    ).where(MatrixEvent.run_id == identity, MatrixEvent.seq > after_seq)
    if flash_management:
        from .flash_dashboard import visible_items
        visible = visible_items(db, actor).where(MatrixItem.run_id == identity)
        query = query.where(func.coalesce(MatrixAttempt.item_id, MatrixEvent.payload["item_id"].as_integer()).in_(visible))
    if item_id is not None:
        if not db.scalar(select(MatrixItem.id).where(MatrixItem.id == item_id, MatrixItem.run_id == identity)):
            s.fail("执行项不存在", 404)
        # 领取前的事件只有 payload.item_id，历史事件则可能只保存了 attempt_id。
        query = query.where(or_(MatrixAttempt.item_id == item_id, MatrixEvent.payload["item_id"].as_integer() == item_id))
    return [{
        "seq": event.seq, "kind": event.kind, "payload": event.payload, "created_at": s.instant(event.created_at),
        "item_id": attempt_item_id if attempt_item_id is not None else event.payload.get("item_id"),
        "attempt_number": attempt_number,
    } for event, attempt_item_id, attempt_number in db.execute(query.order_by(MatrixEvent.seq).limit(500))]


@router.post("/runs/{identity}/stop")
def stop(identity:int, actor=Depends(matrix_user), db=Depends(get_db)):
    s.guard(db,actor.company_id); run=s.run_access(db,actor,identity,manage=True)
    run.stop_requested=True
    for item in db.scalars(select(MatrixItem).where(MatrixItem.run_id==identity)):
        if item.status=="queued": item.status,item.stage="cancelled","cancelled"
    db.add(MatrixCommand(company_id=actor.company_id,agent_id=run.agent_id,kind="stop",payload={"run_id":run.id},expires_at=s.utcnow()+timedelta(minutes=5)))
    s.audit(db,actor,"run.stop",identity,{}); s.recompute(db,run); db.commit(); return {"status":"stop_requested"}


@router.post("/run-items/{identity}/cancel")
def cancel_queued_item(identity:int, actor=Depends(matrix_user), db=Depends(get_db)):
    s.guard(db, actor.company_id)
    item = s.owned(db, MatrixItem, identity, actor)
    run = s.run_access(db, actor, item.run_id, manage=True)
    s.require_local_agent(db, run.agent_id)
    if item.status == "cancelled":
        return s.item_view(item)
    if item.status != "queued":
        s.fail("任务状态已变化，仅排队中的任务可以取消，请刷新记录")
    if item.submission in {"request_sent", "unknown"}:
        s.fail("提交结果未知，须先核对提交结果")
    s.cancel_queued(db, item, '用户取消排队任务')
    s.audit(db, actor, "item.cancel", identity, {"reason":"queued"})
    s.recompute(db, run)
    db.commit()
    return s.item_view(item)


@router.get("/agent/queue")
def queue(agent=Depends(agent_auth), db=Depends(get_db)):
    s.sweep(db, agent.company_id)
    conf=db.get(MatrixCompany,agent.company_id); device=db.get(MatrixDevice,agent.id)
    if not conf or not conf.enabled or not device or device.paused: return {"items":[]}
    query = select(MatrixItem, MatrixRun.frozen["config"]["tasks"]).join(
        MatrixRun, MatrixRun.id == MatrixItem.run_id,
    ).where(
        MatrixItem.agent_id == agent.id,
        MatrixRun.owner_id == agent.user_id,
        MatrixItem.status == "queued",
        MatrixRun.stop_requested.is_(False),
    ).order_by(MatrixItem.id).limit(20)
    owner = db.get(User, agent.user_id)
    return {"items": [s.item_view(item) for item, tasks in db.execute(query) if permissions.tasks_allowed(db, owner, tasks)]}


@router.post("/agent/items/{identity}/claim")
def claim(identity:int, agent=Depends(agent_auth), db=Depends(get_db)):
    return s.claim(db,agent,identity)


@router.post("/agent/items/{identity}/renew")
def renew(identity: int, payload: AttemptInput, agent=Depends(agent_auth), db=Depends(get_db)):
    item, attempt, run = s.checked_attempt(db, agent, identity, payload, load_frozen=False)
    stopping = run.stop_requested or not permissions.access(db, db.get(User, agent.user_id))["enabled"]
    # 停止或收回权限后，仅保留现有租约供结果收尾，不能无限续租。
    if not stopping:
        attempt.lease_until = s.utcnow() + timedelta(seconds=90)
    if item.upload_task_id:
        task = db.get(HubUploadTask, item.upload_task_id)
        if task.status == "running":
            task.lease_expires_at = attempt.lease_until
    remaining = max(0, int((attempt.lease_until - s.utcnow()).total_seconds()))
    db.commit()
    return {"stop_requested": stopping, "lease_seconds": remaining}


@router.post("/agent/items/{identity}/events")
def append_event(identity:int,payload:EventInput,agent=Depends(agent_auth),db=Depends(get_db)):
    item, _, _ = s.checked_attempt(db, agent, identity, payload, load_frozen=False)
    s.event(db,item,"progress",{"stage":payload.stage,"message":payload.message},payload.source_id)
    item.stage=payload.stage; db.commit(); return {"persisted":True}


@router.post("/agent/items/{identity}/identity")
def bind_identity(identity:int,payload:IdentityInput,agent=Depends(agent_auth),db=Depends(get_db)):
    item,attempt,run=s.checked_attempt(db,agent,identity,payload)
    permissions.require_tasks(db,db.get(User,agent.user_id),run.frozen["config"]["tasks"])
    return s.bind_identity(db,agent,identity,payload)


@router.post("/agent/items/{identity}/environment-target")
def bind_environment_target(identity:int,payload:EnvironmentTargetInput,agent=Depends(agent_auth),db=Depends(get_db)):
    return s.bind_environment_target(db,agent,identity,payload)


@router.post("/agent/items/{identity}/listing-preparations")
def prepare(identity:int,payload:AttemptInput,agent=Depends(agent_auth),db=Depends(get_db)):
    return listing.prepare(db,agent,identity,payload)


@router.post("/agent/items/{identity}/file")
def file(identity:int,payload:AttemptInput,agent=Depends(agent_auth),db=Depends(get_db)):
    item,attempt,run=s.checked_attempt(db,agent,identity,payload)
    permissions.require_tasks(db,db.get(User,agent.user_id),run.frozen["config"]["tasks"])
    return Response(listing.download(db,agent,identity,payload),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.post("/agent/items/{identity}/submission")
def submission(identity:int,payload:AttemptInput,agent=Depends(agent_auth),db=Depends(get_db)):
    item,attempt,run=s.checked_attempt(db,agent,identity,payload)
    permissions.require_tasks(db,db.get(User,agent.user_id),run.frozen["config"]["tasks"])
    return listing.submission(db,agent,identity,payload)


@router.post("/agent/items/{identity}/listing-result")
def listing_result(identity:int,payload:ListingResult,agent=Depends(agent_auth),db=Depends(get_db)):
    return listing.confirm(db,agent,identity,payload)


@router.post("/agent/items/{identity}/report")
def report(identity:int,payload:Report,agent=Depends(agent_auth),db=Depends(get_db)):
    return s.report(db,agent,identity,payload)


@router.post("/agent/items/{identity}/collections")
def create_collection(identity:int,payload:CollectionInput,agent=Depends(agent_auth),db=Depends(get_db)):
    row = c.create(db, agent, identity, payload)
    received = list(db.scalars(select(MatrixPart.number).where(MatrixPart.kind == "collection", MatrixPart.parent_id == row.id)
                               .order_by(MatrixPart.number)))
    db.commit()
    return {"id": row.id, "status": row.status, "received_parts": received}


@router.put("/agent/items/{identity}/collections/{cid}/parts/{number}")
def collection_part(identity:int,cid:int,number:int,payload:CollectionPart,agent=Depends(agent_auth),db=Depends(get_db)):
    item, _, run = s.checked_attempt(db,agent,identity,payload)
    row=db.get(MatrixCollection,cid)
    if not row or row.item_id!=identity or row.company_id!=agent.company_id:s.fail("采集包不存在",404)
    s.require_collection_step(item, run, c.package_step(run, row.header))
    size = row.quality.get("part_size")
    if size and len(payload.products) != min(size, row.header["expected_count"] - number * size):
        s.fail("分片商品数量不一致", 422)
    checksum=c.part(db,"collection",cid,number,row.part_count,[p.model_dump(exclude_unset=True) for p in payload.products])
    db.commit();return {"digest":checksum}


@router.post("/agent/items/{identity}/collections/{cid}/commit")
def commit_collection(identity:int,cid:int,payload:AttemptInput,agent=Depends(agent_auth),db=Depends(get_db)):
    return c.commit(db,agent,identity,cid,payload)


@router.post("/run-items/{identity}/resolve")
def resolve(identity:int,payload:Resolve,actor=Depends(matrix_user),db=Depends(get_db)):
    s.guard(db,actor.company_id)
    item=s.owned(db,MatrixItem,identity,actor);run=s.run_access(db,actor,item.run_id,manage=True)
    if item.status not in {"awaiting_attention","failed","partial_success"}:s.fail("当前状态不能人工处理")
    from . import flash_sales
    if "promotion.flash_sale.renew" in run.frozen["config"]["tasks"] and flash_sales.has_unresolved(db,item.id):
        s.fail("请先在秒杀活动明细中逐项核对未解决的续期，不能整项重试或取消")
    if payload.action in {"retry","retransmit"}: s.require_retry_device(item, run)
    if payload.action=="confirm-submitted":
        if not item.upload_task_id:s.fail("没有可确认的上品文件")
        if item.submission not in {'request_sent','unknown'}:s.fail('仅结果未知的提交可以人工确认，明确未提交项不能改记成功')
        listing.manual_confirmation(item,payload.evidence)
        item.submission="confirmed"
        task=db.get(HubUploadTask,item.upload_task_id)
        task.status,task.stage,task.completed_at,task.claim_token,task.lease_expires_at="completed","manually_confirmed",s.utcnow(),None,None
        hub.finish_attempt(db,task,'completed')
        item.status,item.stage="partial_success","partial_success"
    elif payload.action=="confirm-not-submitted":
        if not item.upload_task_id or item.submission not in {"request_sent","unknown"}:s.fail("仅结果未知的上品可以核对为未提交")
        if listing.has_accepted(item):
            s.fail("已有商品确认提交，不能将整份文件确认为未提交")
        task=db.get(HubUploadTask,item.upload_task_id)
        if not task:s.fail("原上品记录不存在")
        task.status,task.stage,task.completed_at,task.claim_token,task.lease_expires_at="cancelled","manually_not_submitted",s.utcnow(),None,None
        task.resolved_by,task.resolved_at=actor.id,s.utcnow()
        hub.finish_attempt(db,task,'cancelled')
        item.status,item.stage,item.submission="failed","manually_not_submitted","not_started"
        if item.result.get("listing_issue") == "duplicate_file":
            item.result = {key: value for key, value in item.result.items() if key != "listing_issue"}
        item.result={**item.result,"manual_not_submitted":payload.evidence}
    elif payload.action=="retry" and listing.TASK in run.frozen["config"]["tasks"]:
        listing.queue_retry(db, item, run, actor, payload.revision)
    elif payload.action in {"retry","retransmit"}:
        if run.frozen["config"].get("collection_steps"):
            s.fail("请在运行详情中重试采集步骤")
        if run.owner_id!=actor.id:s.fail("仅任务所有者可重新执行",403)
        if run.stop_requested:s.fail("该运行已停止，请创建新运行")
        permissions.require_tasks(db,actor,run.frozen["config"]["tasks"])
        if payload.action=="retry" and (item.submission!="not_started" or item.upload_task_id):
            s.fail("当前执行项不能重试")
        if payload.action=="retransmit":
            if not db.scalar(select(MatrixCollection.id).where(MatrixCollection.item_id==identity)):s.fail("没有持久化采集包")
            item.result={**item.result,"retransmit_only":True}
        s.require_stable(db.get(MatrixDevice, item.agent_id))
        item.status,item.stage,item.error="queued","queued",None
    else:
        if item.submission in {"request_sent","unknown"}:s.fail("提交结果未知，须先核对已提交或未提交")
        item.status,item.stage="cancelled","cancelled"
    s.release_guard(db,item)
    s.audit(db,actor,"item."+payload.action,identity,{"evidence":payload.evidence})
    s.event(db,item,"manual.resolve",{"action":payload.action,"evidence":payload.evidence})
    s.recompute(db,run);db.commit();return s.item_view(item)


@router.post("/agent/items/{identity}/collection-step")
def update_collection_step(identity: int, payload: CollectionStepUpdate, agent=Depends(agent_auth), db=Depends(get_db)):
    item, _, run = s.checked_attempt(db, agent, identity, payload)
    if not run.frozen["config"].get("collection_steps"):
        s.fail("任务未启用独立采集步骤", 403)
    s.require_collection_step(item, run, payload.step)
    progress = item.result.get("collection_progress", {})
    status = {"status": payload.status, "error": payload.message}
    if not s.collection_step_done(item, payload.step) and progress.get(payload.step) != status:
        progress = {**progress, payload.step: status}
        item.result = {**item.result, "collection_progress": progress}
        item.stage = "collecting_" + payload.step
        s.event(db, item, "collection.step", {"step": payload.step, "stage": item.stage,
            "status": payload.status, "message": payload.message or f"开始采集{s.COLLECTION_LABELS[payload.step]}"})
    db.commit()
    return {"persisted": True}


@router.post("/runs/{identity}/collection-retry")
def retry_collection(identity: int, payload: CollectionRetry, actor=Depends(matrix_user), db=Depends(get_db)):
    s.guard(db, actor.company_id); s.enabled(db, actor.company_id)
    run = s.run_access(db, actor, identity, manage=True)
    config = run.frozen["config"]
    steps = config.get("collection_steps")
    if not steps or run.stop_requested:
        s.fail("该运行无法继续采集")
    permissions.require_tasks(db, actor, config["tasks"])
    if payload.step and (payload.item_id is None or payload.step not in steps):
        s.fail("请选择本次运行的店铺及采集步骤", 422)
    query = select(MatrixItem).where(MatrixItem.run_id == run.id)
    if payload.item_id:
        query = query.where(MatrixItem.id == payload.item_id)
    elif run.status in s.ACTIVE:
        s.fail("整次重试需要等待本次运行结束")
    device = db.get(MatrixDevice, run.agent_id)
    s.require_stable(device)
    if not device or not device.update_state.get("collection_steps") or (
            "ads" in steps and not device.update_state.get("ad_overview") or
            {"product_list", "analysis"}.intersection(steps) and not device.update_state.get("split_products")):
        s.fail("请更新原执行设备的连接器后重试")
    executor = {"agent_version": device.version, "plugin_version": device.update_state.get("plugin_version", "builtin"),
                "plugin_digest": device.update_state.get("plugin_digest", "builtin")}
    count = 0
    for item in db.scalars(query):
        if item.status not in {"failed", "partial_success"}:
            continue
        selected = [step for step in steps if (not payload.step or step == payload.step) and not s.collection_step_done(item, step)]
        if not selected:
            continue
        s.require_retry_device(item, run)
        item.result = {**item.result, "collection_retry_steps": selected, "attention_executor": executor,
                       "collection_progress": {key: value for key, value in item.result.get("collection_progress", {}).items() if key not in selected}}
        item.status, item.stage, item.error = "queued", "queued", None
        s.event(db, item, "collection.retry", {"steps": selected, "message": "已安排重试采集"})
        count += 1
    if not count:
        s.fail("没有可重试的采集步骤")
    run.completed_at = None
    s.recompute(db, run)
    s.audit(db, actor, "collection.retry", run.id, {"item_id": payload.item_id, "step": payload.step, "count": count})
    db.commit()
    return {"queued": count}


@router.get("/shops/metrics")
def metrics(q:str="",site:str="",shop_type:ShopType | Literal['', 'unknown']="",group:str="",agent_id:int|None=None,status:str="",collection:str="",exact:str="",executable:str="",ungrouped:bool=False,collected:bool|None=None,actor=Depends(matrix_user),db=Depends(get_db)):
    envs=db.scalars(s.environment_query(db,actor,{"q":q,"site":site,"shop_type":shop_type,"group":group,"ungrouped":ungrouped,"collected":collected,"agent_id":agent_id,"status":status,"collection":collection,"executable":executable,"exact":exact.splitlines() if exact else []}).limit(20001)).all()
    if len(envs)>20000:s.fail("环境数量超过汇总上限",413)
    unique={}
    for env in envs:
        if env.shop_id:unique[env.shop_id]=env
    snapshots=[]
    for env in unique.values():
        snapshot=s.own_snapshot(db,actor,env.shop_id)
        if snapshot:snapshots.append(c.snapshot_view(db,snapshot))
    groups={}
    for snap in snapshots:
        if snap["window_start"] is None or snap["window_end"] is None: continue
        key=(snap["site"],snap["window_start"],snap["window_end"])
        bucket=groups.setdefault(key,{"site":key[0],"window_start":key[1],"window_end":key[2],"shops":0,"impressions":None,"clicks":None,"covered":0,"traffic_covered":0,"traffic_unknown":0})
        bucket["shops"]+=1
        bucket["traffic_covered"]+=snap.get("traffic_covered",0)
        bucket["traffic_unknown"]+=snap.get("traffic_unknown",0)
        if snap["impressions"] is not None and snap["clicks"] is not None:
            bucket["impressions"]=(bucket["impressions"] or 0)+snap["impressions"];bucket["clicks"]=(bucket["clicks"] or 0)+snap["clicks"];bucket["covered"]+=1
    for bucket in groups.values():bucket["ctr"]=bucket["clicks"]/bucket["impressions"] if bucket["impressions"] else None
    covered=sum(v.get("traffic_covered",0) for v in snapshots)
    zero=sum(v.get("zero_impressions") or 0 for v in snapshots)
    return {"total":len(envs),"collected":len(snapshots),"active":sum(v["active"] for v in snapshots if v["active"] is not None) if any(v["active"] is not None for v in snapshots) else None,
        "sku_count":sum(v["sku_count"] for v in snapshots) if snapshots and all(v.get("sku_count") is not None for v in snapshots) else None,
        "with_impressions":covered-zero if covered else None,
        "zero_impressions":zero if covered else None,
        "traffic_covered":covered, "zero_exposure_ratio":zero/covered if covered else None,
        "violations":sum(Decimal(str(v.get("violations_score") or 0))>0 for v in snapshots),
        "violations_covered":sum(v.get("violations_score") is not None for v in snapshots),"windows":list(groups.values())}


@router.get("/shops/{identity}/snapshots")
def snapshots(identity:int,page:int=Query(1,ge=1),page_size:int=Query(50,ge=1,le=100),q:str="",
    environment_id:int|None=Query(None,gt=0),
    sort_by:ProductSort='sales_count',
    sort_order:Literal['desc','asc']='desc',actor=Depends(matrix_user),db=Depends(get_db)):
    env_query=s.environment_query(db,actor).where(MatrixEnvironment.shop_id==identity)
    if environment_id is not None:
        env_query=env_query.where(MatrixEnvironment.id==environment_id)
    environments=db.scalars(env_query.limit(2)).all()
    if not environments:s.fail("店铺不存在",404)
    env=environments[0] if len(environments)==1 and s.environment_site(environments[0])=='MY' else None
    return list_products(db,actor,identity,env,page,page_size,q,sort_by,sort_order)


@router.get("/environments/{identity}/products")
def environment_products(identity:int,page:int=Query(1,ge=1),page_size:int=Query(50,ge=1,le=100),q:str="",
    sort_by:ProductSort='sales_count',sort_order:Literal['desc','asc']='desc',actor=Depends(matrix_user),db=Depends(get_db)):
    env=c.product_environment(db,actor,identity)
    return list_products(db,actor,env.shop_id,env if s.environment_site(env)=='MY' else None,page,page_size,q,sort_by,sort_order)


def list_products(db,actor,shop_id,env,page,page_size,q,sort_by,sort_order):
    row=s.own_snapshot(db,actor,shop_id) if shop_id else None
    if not row:return {"snapshot":None,"products":[],"total":0}
    term=q.casefold()
    values=[p for p in c.snapshot_products(db,row)
            if p.get('active',True) and (not term or term in (p["name"]+p["external_id"]).casefold())]
    counts=orders.product_order_counts(db,actor,env,values) if env and sort_by=='historical_order_count' else None
    def sort_key(product):
        if sort_by == 'ctr':
            impressions, clicks = product.get('impressions'), product.get('clicks')
            value = Decimal(str(clicks)) / Decimal(str(impressions)) if impressions is not None and impressions > 0 and clicks is not None else None
        elif sort_by == 'historical_order_count':
            value = counts.get(product['external_id']) if counts is not None else None
        else:
            value = product.get(sort_by)
        if value is None:
            return (True, Decimal(0))
        number = Decimal(str(value))
        return (False, -number if sort_order == 'desc' else number)
    values.sort(key=sort_key)
    page_products=values[(page-1)*page_size:page*page_size]
    if counts is None:
        counts=orders.product_order_counts(db,actor,env,page_products) if env else {}
    return {"snapshot":c.snapshot_view(db,row),"total":len(values),"products":[
        {**c.without_sku_specs(p),'historical_order_count':counts.get(p['external_id'])} for p in page_products]}


@router.get("/environments/{identity}/products/sync")
def product_sync_status(identity:int,actor=Depends(matrix_user),db=Depends(get_db)):
    return c.product_sync_status(db,actor,identity)


@router.post("/environments/{identity}/products/sync")
def synchronize_products(identity:int,request:Request,payload:ProductSyncInput,actor=Depends(matrix_user),db=Depends(get_db)):
    return c.start_product_sync(db,actor,identity,request.headers.get("Idempotency-Key"),payload.scope)


def csv_value(value):
    text="" if value is None else str(value)
    return "'"+text if text.lstrip().startswith(("=","+","-","@","\t","\r")) else text


@router.get("/exports")
def export(q:str="",site:str="",shop_type:ShopType | Literal['', 'unknown']="",group:str="",agent_id:int|None=None,status:str="",collection:str="",exact:str="",executable:str="",ungrouped:bool=False,collected:bool|None=None,actor=Depends(matrix_user),db=Depends(get_db)):
    output=io.StringIO();writer=csv.writer(output)
    writer.writerow(["环境名 / 编号","分组","站点","店铺类型","在售商品","有曝光","零曝光","分析覆盖数","零曝光占比","动销率","曝光","点击","CTR","GMV","7日访客","违规分","采集时间"])
    envs=db.scalars(s.environment_query(db,actor,{"q":q,"site":site,"shop_type":shop_type,"group":group,"ungrouped":ungrouped,"collected":collected,"agent_id":agent_id,"status":status,"collection":collection,"executable":executable,"exact":exact.splitlines() if exact else []}).limit(20001)).all()
    if len(envs)>20000:s.fail("导出超过20000环境",413)
    for env in envs:
        snapshot=s.own_snapshot(db,actor,env.shop_id) if env.shop_id else None
        snap=c.snapshot_view(db,snapshot) if snapshot else {}
        observed = snap.get("observed_at")
        collected_at = datetime.fromisoformat(observed.replace("Z", "+00:00")).astimezone(ZoneInfo("Asia/Hong_Kong")).strftime("%Y/%m/%d %H:%M:%S") if observed else "未采集"
        writer.writerow([csv_value(v) for v in [f"{env.name}\n{env.container_code}",env.group_name or "未分组",s.environment_site(env) or "未知",s.SHOP_TYPES.get(env.shop_type, '待设置'),
            *[snap.get(k) if snap.get(k) is not None else "—" for k in ("active","with_impressions","zero_impressions","traffic_covered")],
            f"{snap['zero_exposure_ratio']:.2%}" if snap.get("zero_exposure_ratio") is not None else "—",
            f"{snap['sell_through_rate']:.2%}" if snap.get("sell_through_rate") is not None else "—",
            *[snap.get(k) if snap.get(k) is not None else "—" for k in ("impressions","clicks")],
            f"{snap['ctr']:.2%}" if snap.get("ctr") is not None else "—",
            f"{snap['gmv']} {snap['currency']}" if snap.get("gmv") is not None else "—",
            *[snap.get(k) if snap.get(k) is not None else "—" for k in ("visitors7d","violations_score")],collected_at]])
    s.audit(db,actor,"metrics.export",0,{"count":len(envs)});db.commit()
    filename = f"店铺数据-{datetime.now(ZoneInfo('Asia/Hong_Kong')):%Y-%m-%d}.csv"
    return Response("\ufeff"+output.getvalue(),media_type="text/csv; charset=utf-8",headers={"Content-Disposition":f"attachment; filename*=UTF-8''{quote(filename)}"})


# 活动级接口使用当前执行租约；用户到期选择单独冻结预览。
@router.post("/agent/items/{identity}/flash-sales/scan")
def flash_scan(identity:int,payload:FlashScan,agent=Depends(agent_auth),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.scan(db,agent,identity,payload)


@router.post("/agent/items/{identity}/flash-sales/refresh")
def flash_refresh(identity:int,payload:FlashScan,agent=Depends(agent_auth),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.scan(db,agent,identity,payload,refresh_only=True)


@router.post("/agent/items/{identity}/flash-sales/{renewal_id}/step")
def flash_step(identity:int,renewal_id:int,payload:FlashStep,agent=Depends(agent_auth),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.step(db,agent,identity,renewal_id,payload)


@router.post("/agent/items/{identity}/flash-sales/{renewal_id}/review")
def flash_review(identity:int,renewal_id:int,payload:FlashReview,agent=Depends(agent_auth),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.review(db,agent,identity,renewal_id,payload)


@router.post("/agent/items/{identity}/flash-sales/complete")
def flash_complete(identity:int,payload:AttemptInput,agent=Depends(agent_auth),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.complete(db,agent,identity,payload)


@router.post("/flash-sales/preview")
def flash_manual_selection(payload:FlashSelection,actor=Depends(matrix_user),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.selection_preview(db,actor,payload)


@router.get("/run-items/{identity}/flash-sales")
def flash_details(identity:int,actor=Depends(matrix_user),db=Depends(get_db)):
    from . import flash_sales
    item=s.owned(db,MatrixItem,identity,actor);s.run_access(db,actor,item.run_id)
    if not db.scalar(s.environment_query(db,actor).where(MatrixEnvironment.id==item.environment_id)):s.fail("环境不可访问",404)
    summary = item.result.get('flash_sale', {})
    return {"items":[flash_sales.view(db,r) for r in flash_sales.rows(db,identity)],"item_status":item.status,
            "outcomes":[*summary.get('blocked', []), *summary.get('selection_skipped', [])]}


@router.post("/flash-sales/{identity}/resolve")
def flash_resolve(identity:int,payload:FlashResolve,actor=Depends(matrix_user),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.resolve(db,actor,identity,payload)


@router.post("/agent/items/{identity}/flash-sales/{renewal_id}/recheck")
def flash_recheck(identity:int,renewal_id:int,payload:FlashRecheck,agent=Depends(agent_auth),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.recheck(db,agent,identity,renewal_id,payload)


@router.get("/environments/{identity}/flash-sales")
def environment_flash_sales(identity:int,status:Literal["","ongoing","scheduled","expired","terminated","unknown"]="",
    start:AwareDatetime|None=None,end:AwareDatetime|None=None,page:int=Query(1,ge=1),page_size:int=Query(50,ge=1,le=100),
    actor=Depends(matrix_user),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.environment_activities(db,actor,identity,status,start,end,page,page_size)


@router.post("/environments/{identity}/flash-sales/sync")
def sync_flash_sales(identity:int,request:Request,payload:Input,actor=Depends(matrix_user),db=Depends(get_db)):
    from . import flash_sales
    return flash_sales.sync_environment(db,actor,identity,request.headers.get("Idempotency-Key"))


@router.get("/environments/{identity}/settlements")
def store_settlements(identity: int, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
                      actor=Depends(matrix_user), db=Depends(get_db)):
    return settlements.list_orders(db, actor, identity, page, page_size)


@router.get("/environments/{identity}/orders")
def store_orders(identity: int, start: date | None = None, end: date | None = None,
                 order_number: str | None = Query(None, max_length=120),
                 seller_sku_prefix: str | None = Query(None, max_length=255),
                 product_template: PositiveInt | Literal["unclassified"] | None = None,
                 order_statuses: list[OrderStatusValue] | None = Query(None, max_length=100),
                 settlement_status: Literal["settled", "no_record"] | None = None,
                 page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500),
                 actor=Depends(matrix_user), db=Depends(get_db)):
    return orders.list_orders(db, actor, identity, start, end, page, page_size,
                              order_number=order_number, seller_sku_prefix=seller_sku_prefix,
                              order_statuses=order_statuses, settlement_status=settlement_status,
                              product_template=product_template)


@router.get("/environments/{identity}/orders/statuses")
def store_order_statuses(identity: int, actor=Depends(matrix_user), db=Depends(get_db)):
    return {"statuses": orders.order_statuses(db, actor, identity)}


@router.post("/orders/opportunities")
def matrix_opportunities(start: date, end: date, environment_ids: list[int],
                         actor=Depends(matrix_user), db=Depends(get_db)):
    from .opportunities import opportunities
    return opportunities(db, actor, start, end, environment_ids)


@router.get("/orders/analysis")
def matrix_order_analysis(start: date, end: date, actor=Depends(matrix_user), db=Depends(get_db)):
    return orders.order_analysis(db, actor, start, end)


@router.get("/environments/{identity}/orders/trend")
def store_order_trend(identity: int, start: date | None = None, end: date | None = None,
                      include_summary: bool = True, actor=Depends(matrix_user), db=Depends(get_db)):
    return orders.order_trend(db, actor, identity, start=start, end=end, include_summary=include_summary)


@router.get("/environments/{identity}/shop-settings")
def shop_settings(identity: int, actor=Depends(matrix_user), db=Depends(get_db)):
    return shop_templates.settings(db, actor, identity)


@router.get("/environments/{identity}/shop-settings/supply-templates")
def shop_supply_templates(identity: int, q: str = Query("", max_length=120), actor=Depends(matrix_user), db=Depends(get_db)):
    return shop_templates.search_supply_templates(db, actor, identity, q)


@router.post("/environments/{identity}/shop-settings/templates", status_code=201)
def create_shop_template(identity: int, payload: shop_templates.ProductTemplateInput,
                         actor=Depends(matrix_user), db=Depends(get_db)):
    return shop_templates.create_template(db, actor, identity, payload)


@router.post("/environments/{identity}/shop-settings/smart-match/preview")
def preview_shop_smart_match(identity: int, page: int = Query(1, ge=1), actor=Depends(matrix_user), db=Depends(get_db)):
    return shop_templates.smart_match(db, actor, identity, page)


@router.post("/environments/{identity}/shop-settings/smart-match/confirm")
def confirm_shop_smart_match(identity: int, payload: shop_templates.ConfirmPreviewInput,
                             actor=Depends(matrix_user), db=Depends(get_db)):
    return shop_templates.smart_match(db, actor, identity, version=payload.version)


@router.post("/environments/{identity}/shop-settings/templates/{template_id}/automation/preview")
def preview_shop_template_automation(identity: int, template_id: int, payload: shop_templates.AutomationInput,
                                     page: int = Query(1, ge=1), actor=Depends(matrix_user), db=Depends(get_db)):
    return shop_templates.automation(db, actor, identity, template_id, payload.enabled, page)


@router.post("/environments/{identity}/shop-settings/templates/{template_id}/automation/confirm")
def confirm_shop_template_automation(identity: int, template_id: int, payload: shop_templates.ConfirmAutomationInput,
                                     actor=Depends(matrix_user), db=Depends(get_db)):
    return shop_templates.automation(db, actor, identity, template_id, payload.enabled, version=payload.version)


@router.patch("/environments/{identity}/orders/sku-templates")
def set_order_sku_templates(identity: int, payload: shop_templates.SetSkuTemplatesInput,
                            actor=Depends(matrix_user), db=Depends(get_db)):
    return shop_templates.set_sku_templates(db, actor, identity, payload)


@router.post("/environments/{identity}/orders/sync")
def synchronize_orders(identity: int, request: Request, payload: Input,
                       actor=Depends(matrix_user), db=Depends(get_db)):
    return orders.start_sync(db, actor, identity, request.headers.get("Idempotency-Key"))


@router.post("/environments/{identity}/orders/sync-all")
def synchronize_order_reports(identity: int, request: Request, payload: SettlementSyncInput,
                              actor=Depends(matrix_user), db=Depends(get_db)):
    return orders.start_report_sync(db, actor, identity, request.headers.get("Idempotency-Key"), settlement_range=payload.settlement_range)


def order_csv(file: UploadFile):
    if not (file.filename or "").lower().endswith(".csv"):
        s.fail("仅支持订单 CSV 报表", 422)
    data = file.file.read(orders.MAX_ORDER_BYTES + 1)
    if len(data) > orders.MAX_ORDER_BYTES:
        s.fail("订单 CSV 超过 64MB", 422)
    return data


@router.post("/environments/{identity}/orders/import")
def import_order_file(identity: int, file: UploadFile = File(...), actor=Depends(matrix_user), db=Depends(get_db)):
    return orders.import_file(db, actor, identity, order_csv(file))


@router.post("/agent/items/{identity}/orders/report")
def submit_orders(identity: int, file: UploadFile = File(...),
                  claim_token: str = Form(..., min_length=20, max_length=100), fencing: int = Form(..., gt=0),
                  orders_total: int | None = Form(None, ge=0), observed_at: AwareDatetime | None = Form(None),
                  agent=Depends(agent_auth), db=Depends(get_db)):
    return orders.commit_report(db, agent, identity, AttemptInput(claim_token=claim_token, fencing=fencing), order_csv(file),
                                orders_total=orders_total, observed_at=observed_at)


@router.post("/environments/{identity}/settlements/sync")
def synchronize_settlements(identity: int, request: Request, payload: SettlementSyncInput,
                            actor=Depends(matrix_user), db=Depends(get_db)):
    return settlements.start_sync(db, actor, identity, request.headers.get("Idempotency-Key"), settlement_range=payload.settlement_range)


def settlement_xlsx(file: UploadFile):
    if not (file.filename or "").lower().endswith(".xlsx"):
        s.fail("仅支持 XLSX 文件", 422)
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        s.fail("Excel 文件不能超过 20MB", 422)
    return data


@router.post("/environments/{identity}/settlements/import")
def import_settlement_file(identity: int, file: UploadFile = File(...),
                           sheet_name: str | None = Form(None, max_length=31),
                           actor=Depends(matrix_user), db=Depends(get_db)):
    return settlements.import_file(db, actor, identity, settlement_xlsx(file), sheet_name)


@router.post("/agent/items/{identity}/settlements/prepare")
def prepare_settlements(identity: int, payload: AttemptInput, agent=Depends(agent_auth), db=Depends(get_db)):
    return settlements.prepare(db, agent, identity, payload)


@router.post("/agent/items/{identity}/settlements/batches/{index}")
def submit_settlements(identity: int, index: int, file: UploadFile = File(...),
                       claim_token: str = Form(..., min_length=20, max_length=100), fencing: int = Form(..., gt=0),
                       agent=Depends(agent_auth), db=Depends(get_db)):
    return settlements.commit_batch(db, agent, identity, AttemptInput(claim_token=claim_token, fencing=fencing),
                                    index, settlement_xlsx(file))


@router.get('/run-items/{identity}/attention')
def attention_state(identity: int, renewal_id: int | None = Query(default=None, gt=0), actor=Depends(matrix_user), db=Depends(get_db)):
    from . import attention
    item, run, row = attention.target(db, actor, identity, renewal_id)
    return attention.context(db, actor, item, run, row)


@router.post('/run-items/{identity}/attention/checks')
def attention_start(identity: int, payload: AttentionTarget, actor=Depends(matrix_user), db=Depends(get_db)):
    from . import attention
    return attention.start(db, actor, identity, payload.renewal_id)


@router.post('/run-items/{identity}/attention/resolve')
def attention_resolve(identity: int, payload: AttentionDecision, actor=Depends(matrix_user), db=Depends(get_db)):
    from . import attention
    return attention.decide(db, actor, identity, payload)


@router.get('/agent/attention-checks')
def attention_queue(agent=Depends(agent_auth), db=Depends(get_db)):
    from . import attention
    rows = db.scalars(select(MatrixAttentionCheck).where(
        MatrixAttentionCheck.company_id == agent.company_id, MatrixAttentionCheck.agent_id == agent.id,
        MatrixAttentionCheck.status == 'queued', MatrixAttentionCheck.expires_at > s.utcnow()).order_by(MatrixAttentionCheck.id)).all()
    # 状态已变的检查不阻挡其他环境；真正领取时仍在公司锁内重新验证全部条件。
    return {'items': [{'id': row.id} for row in rows if (item := db.get(MatrixItem, row.item_id))
        and item.status not in {'queued', 'running'} and row.revision == attention.revision(db, item)][:20]}


@router.post('/agent/attention-checks/{identity}/claim')
def attention_claim(identity: int, agent=Depends(agent_auth), db=Depends(get_db)):
    from . import attention
    return attention.claim(db, agent, identity)


@router.post('/agent/attention-checks/{identity}/renew')
def attention_renew(identity: int, payload: AttemptInput, agent=Depends(agent_auth), db=Depends(get_db)):
    from . import attention
    check, item, run, row = attention.authenticated(db, agent, identity, payload)
    check.expires_at = s.utcnow()+timedelta(seconds=90)
    db.commit()
    return {'lease_seconds': 90}


@router.post('/agent/attention-checks/{identity}/report')
def attention_report(identity: int, payload: AttentionReport, agent=Depends(agent_auth), db=Depends(get_db)):
    from . import attention
    return attention.report(db, agent, identity, payload)


@router.post('/run-items/{identity}/attention/platform')
def attention_open_platform(identity: int, payload: AttentionTarget, actor=Depends(matrix_user), db=Depends(get_db)):
    from . import attention
    return attention.open_platform(db, actor, identity, payload.renewal_id)


@router.post("/flash-sales/dashboard")
def flash_dashboard(payload: FlashDashboard, actor=Depends(matrix_user), db=Depends(get_db)):
    from . import flash_dashboard as dashboard
    return dashboard.query(db, actor, payload)


@router.get("/flash-sales/history")
def flash_history(sync: bool = False, page: int = Query(1, ge=1), run_id: int | None = Query(None, gt=0),
                  operation: Literal["all", "sync", "renew"] | None = None,
                  environment_ids: list[int] | None = Query(None),
                  actor=Depends(matrix_user), db=Depends(get_db)):
    from . import flash_dashboard as dashboard
    return dashboard.history(db, actor, operation or ("sync" if sync else "renew"), page, run_id, environment_ids)


@router.post("/agent/items/{identity}/ads")
def save_ads(identity: int, payload: ads.AdReport, agent=Depends(agent_auth), db=Depends(get_db)):
    return ads.save(db, agent, identity, payload)


@router.get("/environments/{identity}/ads")
def ad_days(identity: int, days: int = Query(30), actor=Depends(matrix_user), db=Depends(get_db)):
    if days not in (7, 30, 90, 180, 365):
        s.fail("广告查询周期无效", 422)
    return ads.daily(db, actor, identity, days)


@router.post("/ads/analysis")
def analyze_ads(payload: ad_analysis.AnalysisQuery, actor=Depends(matrix_user), db=Depends(get_db)):
    return ad_analysis.analysis(db, actor, payload)
