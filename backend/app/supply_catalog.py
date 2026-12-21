"""公司公开货盘 API。素材公开不涉及图片搬运或自动探测。"""
import copy
import re
from decimal import Decimal
from types import SimpleNamespace
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import AwareDatetime, BaseModel, ConfigDict, EmailStr, Field, PositiveInt, field_validator
from sqlalchemy import case, delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .supply_title_rules import MAXIMUM as SUPPLY_TITLE_MAXIMUM
from .title_warnings import visible_title_warnings
from .ai_providers import DEEPSEEK_TITLE_MODEL
from .credentials import decrypt_secret, encrypt_secret
from .database import get_db
from .models import (Company, MaterialAsset, OperatorGroup, ProductTemplate, Role, SupplyAgent, SupplyAudit,
                     SupplyJob, SupplyJobMaterial, SupplyPersonalTitle, SupplyStrategy, SupplyTemplateCount, TemplateGroup,
                     SupplyTemplateTitle, SupplyTitleSyncSetting,
                     TiktokCategoryCatalog, User)
from .security import current_user, hash_password
from .tiktok_export import catalog_listing_options
from .supply_accounts import add_calendar_months, as_utc_naive, supply_user_is_expired
from .supply_quota import SKU_USE_LIMIT, sku_use_counts
from . import supply_personal_titles as personal_titles
from .supply_common import (ACTIVE_STATES, audit, cancel_user_jobs, clear_title_profile,
    digest, is_manager, job_filename, job_payload,
    lock_company, now, require_admin, require_manager, sizes, template_snapshot,
    timestamp, user_can_run, validate_fallback, validate_strategy, validate_template)

router = APIRouter(prefix="/supply", tags=["公开货盘"])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AgentInput(Input):
    name: str = Field(min_length=1, max_length=120)


class UserCreate(Input):
    name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    agent_id: int = Field(gt=0)
    months: int = Field(default=12, gt=0, le=1200)

    @field_validator("password")
    @classmethod
    def password_bytes(cls, value):
        if len(value.encode()) > 72:
            raise ValueError("密码最多 72 个 UTF-8 字节")
        return value


class UserPatch(Input):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    email: EmailStr | None = None
    password: str | None = Field(default=None, min_length=8, max_length=72)
    agent_id: int | None = Field(default=None, gt=0)
    is_active: bool | None = None
    supply_expires_at: AwareDatetime | None = None

    @field_validator("password")
    @classmethod
    def password_bytes(cls, value):
        if value is not None and len(value.encode()) > 72:
            raise ValueError("密码最多 72 个 UTF-8 字节")
        return value


class RenewInput(Input):
    months: int = Field(default=12, gt=0, le=1200)


class GrantInput(Input):
    enabled: bool


class MatrixGrantInput(Input):
    enabled: bool = Field(strict=True)
    expected_revision: int = Field(ge=0)


class TemplatePatch(Input):
    supply_public: bool | None = None
    supply_fallback_title: str | None = Field(default=None, max_length=SUPPLY_TITLE_MAXIMUM)


class ListingInput(Input):
    supply_listed: bool


class BatchListingInput(ListingInput):
    material_ids: list[PositiveInt] = Field(min_length=1, max_length=1500)


class StrategyInput(Input):
    title_site: personal_titles.TitleSite = "MY"
    title_mode: personal_titles.TitleMode = personal_titles.WORD_LIBRARY
    infringement_filter: Literal["exclude", "include", "only"] = "exclude"
    name: str = Field(min_length=1, max_length=120)
    category_catalog_id: int = Field(gt=0)
    category_name: str = Field(min_length=1, max_length=255)
    template_id: int = Field(gt=0)
    price: Decimal = Field(gt=0, le=999999, decimal_places=2)
    stock: int = Field(default=999, ge=0, le=999999)
    cod: Literal["Y", "N"] = "Y"
    shipping_insurance: Literal["Optional", "Mandatory"] | None = None
    attributes: dict[str, str | list[str]] = Field(default_factory=dict)
    sku_count: int = Field(ge=5, le=9)
    link_count: int = Field(ge=10, le=50)
    # 兼容旧客户端，已停用，不再保存或用于生成。
    title_requirements: str = Field(default="", max_length=2000, exclude=True)


class JobInput(Input):
    strategy_id: int = Field(gt=0)
    idempotency_key: str = Field(min_length=8, max_length=128)


class PersonalTitleInput(Input):
    title: str


class PersonalTitleRow(PersonalTitleInput):
    row: PositiveInt


class PersonalTitleBatch(Input):
    rows: list[PersonalTitleRow] = Field(min_length=1, max_length=personal_titles.MAX_ROWS)


class AIConfig(Input):
    api_key: str | None = Field(default=None, min_length=1, max_length=2048)


def supply_actor(user: User = Depends(current_user), db: Session = Depends(get_db)):
    if user.company_id is None or user.role not in (Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER, Role.SUPPLY_USER):
        raise HTTPException(403, "当前账号不能访问公司货盘")
    company = db.get(Company, user.company_id)
    if not user_can_run(user, company):
        raise HTTPException(403, "账号或公司不可用")
    user._supply_token_version = user.token_version
    return user


def supply_material_actor(user: User = Depends(supply_actor)):
    if user.role == Role.SUPPLY_USER:
        raise HTTPException(403, "货盘用户不能查看货盘素材")
    return user


def lock_actor(db, user, *, admin=False, manager=False):
    version = getattr(user, "_supply_token_version", user.token_version)
    company = lock_company(db, user.company_id)
    actor = db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    if not user_can_run(actor, company) or actor.token_version != version:
        raise HTTPException(403, "账号权限已变更，请重新登录")
    if admin:
        require_admin(actor)
    if manager:
        require_manager(actor)
    return company


def owned(db, model, identity, user):
    item = db.scalar(select(model).where(model.id == identity, model.company_id == user.company_id))
    if item is None:
        raise HTTPException(404, "记录不存在")
    return item


def commit_unique(db, message):
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, message) from exc


def user_payload(db, user):
    from .hub_v5.models import MatrixMemberPermission
    matrix = db.get(MatrixMemberPermission, user.id)
    agent = db.get(SupplyAgent, user.supply_agent_id) if user.supply_agent_id else None
    return {"id": user.id, "name": user.name, "email": user.email, "role": user.role.value,
        "is_active": user.is_active, "supply_admin": user.supply_admin, "agent_id": user.supply_agent_id,
        "agent_name": agent.name if agent and agent.company_id == user.company_id else None,
        "agent_created_at": timestamp(agent.created_at) if agent and agent.company_id == user.company_id else None,
        "supply_expires_at": timestamp(user.supply_expires_at),
        "expired": user.role == Role.SUPPLY_USER and supply_user_is_expired(user),
        "created_at": timestamp(user.created_at),
        "matrix_enabled": bool(matrix and matrix.company_id == user.company_id and matrix.enabled),
        "matrix_revision": matrix.revision if matrix and matrix.company_id == user.company_id else 0}


def target_user(db, user, identity):
    item = db.scalar(select(User).where(User.id == identity, User.company_id == user.company_id,
        User.role == Role.SUPPLY_USER).with_for_update().execution_options(populate_existing=True))
    if item is None:
        raise HTTPException(404, "货盘用户不存在")
    return item


@router.get("/context")
def context(user=Depends(supply_actor), db: Session = Depends(get_db)):
    return {"user": user_payload(db, user), "can_manage": is_manager(user),
            "can_admin": user.role == Role.COMPANY_ADMIN, "can_view_materials": user.role != Role.SUPPLY_USER}


@router.get("/agents")
def agents(user=Depends(supply_actor), db: Session = Depends(get_db)):
    require_manager(user)
    return [{"id": item.id, "name": item.name, "created_at": timestamp(item.created_at)} for item in db.scalars(select(SupplyAgent).where(
        SupplyAgent.company_id == user.company_id).order_by(SupplyAgent.id)).all()]


@router.post("/agents")
def create_agent(payload: AgentInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, admin=True)
    item = SupplyAgent(company_id=user.company_id, name=payload.name)
    db.add(item)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "代理名称已存在") from exc
    audit(db, user, "create_agent", "agent", item.id)
    commit_unique(db, "代理名称已存在")
    return {"id": item.id, "name": item.name, "created_at": timestamp(item.created_at)}


@router.patch("/agents/{identity}")
def edit_agent(identity: int, payload: AgentInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, admin=True)
    item = owned(db, SupplyAgent, identity, user)
    item.name = payload.name
    audit(db, user, "rename_agent", "agent", identity)
    commit_unique(db, "代理名称已存在")
    return {"id": item.id, "name": item.name, "created_at": timestamp(item.created_at)}


@router.get("/users")
def users(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000),
    search: str = Query("", max_length=255), user=Depends(supply_actor), db: Session = Depends(get_db)):
    require_manager(user)
    query = select(User).where(User.company_id == user.company_id, User.role == Role.SUPPLY_USER)
    if term := search.strip():
        agent_ids = select(SupplyAgent.id).where(SupplyAgent.company_id == user.company_id,
            SupplyAgent.name.icontains(term, autoescape=True))
        query = query.where(or_(User.name.icontains(term, autoescape=True),
            User.email.icontains(term, autoescape=True), User.supply_agent_id.in_(agent_ids)))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.order_by(User.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [user_payload(db, item) for item in items],
        "total": total, "page": page, "page_size": page_size}


@router.put("/users/{identity}/matrix")
def set_user_matrix(identity: int, payload: MatrixGrantInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, admin=True)
    item = target_user(db, user, identity)
    from .hub_v5.management import set_member_permission
    from .hub_v5.schemas import MemberPermissionInput
    set_member_permission(db, user, item, MemberPermissionInput(
        enabled=payload.enabled, view_scope="own", expected_revision=payload.expected_revision))
    audit(db, user, "matrix_permission", "user", item.id, payload.model_dump())
    db.commit()
    return user_payload(db, item)


@router.post("/users")
def create_user(payload: UserCreate, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, admin=True)
    owned(db, SupplyAgent, payload.agent_id, user)
    if db.scalar(select(User.id).where(User.email == str(payload.email).lower())):
        raise HTTPException(409, "邮箱已被使用")
    at = now()
    item = User(company_id=user.company_id, name=payload.name, email=str(payload.email).lower(),
        password_hash=hash_password(payload.password), role=Role.SUPPLY_USER,
        supply_agent_id=payload.agent_id, supply_expires_at=add_calendar_months(at, payload.months), created_at=at)
    db.add(item)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "邮箱已被使用") from exc
    audit(db, user, "create_user", "user", item.id, {"agent_id": payload.agent_id, "months": payload.months})
    commit_unique(db, "邮箱已被使用")
    return user_payload(db, item)


@router.patch("/users/{identity}")
def edit_user(identity: int, payload: UserPatch, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, admin=True)
    item = target_user(db, user, identity)
    changes = payload.model_dump(exclude_unset=True)
    if any(value is None for value in changes.values()):
        raise HTTPException(400, "账号字段不能清空")
    expiry_audit = {}
    was_expired = supply_user_is_expired(item)
    if "supply_expires_at" in changes:
        changes["supply_expires_at"] = as_utc_naive(changes["supply_expires_at"])
        expiry_audit = {"previous_supply_expires_at": timestamp(item.supply_expires_at),
                        "supply_expires_at": timestamp(changes["supply_expires_at"])}
    if "agent_id" in changes:
        owned(db, SupplyAgent, changes["agent_id"], user)
        item.supply_agent_id = changes.pop("agent_id")
    if "password" in changes:
        item.password_hash = hash_password(changes.pop("password"))
    for key, value in changes.items():
        setattr(item, key, str(value).lower() if key == "email" else value)
    item.token_version += 1
    if not item.is_active:
        cancel_user_jobs(db, item.id, "账号已停用")
    elif expiry_audit and (was_expired or supply_user_is_expired(item)):
        cancel_user_jobs(db, item.id, "原账号期限已结束" if was_expired else "账号已到期")
    audit(db, user, "edit_user", "user", identity, {"fields": sorted(payload.model_fields_set), **expiry_audit})
    commit_unique(db, "邮箱已被使用")
    return user_payload(db, item)


@router.post("/users/{identity}/renew")
def renew_user(identity: int, payload: RenewInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, admin=True)
    item = target_user(db, user, identity)
    if supply_user_is_expired(item):
        cancel_user_jobs(db, item.id, "原账号期限已结束")
    item.supply_expires_at = add_calendar_months(max(item.supply_expires_at or now(), now()), payload.months)
    item.token_version += 1
    audit(db, user, "renew_user", "user", identity, {"months": payload.months})
    db.commit()
    return user_payload(db, item)


@router.get("/internal-users")
def internal_users(user=Depends(supply_actor), db: Session = Depends(get_db)):
    require_admin(user)
    return [user_payload(db, item) for item in db.scalars(select(User).where(
        User.company_id == user.company_id, User.role.in_((Role.MEMBER, Role.TEAM_LEADER))).order_by(User.id)).all()]


@router.get("/managers")
def managers(user=Depends(supply_actor), db: Session = Depends(get_db)):
    require_manager(user)
    rows = db.execute(select(User, OperatorGroup.name).outerjoin(OperatorGroup,
        (OperatorGroup.id == User.group_id) & (OperatorGroup.company_id == user.company_id)).where(
        User.company_id == user.company_id, User.role.in_((Role.MEMBER, Role.TEAM_LEADER)),
        User.supply_admin.is_(True)).order_by(User.id)).all()
    return [{"id": member.id, "name": member.name, "group_name": group_name,
             "email": member.email} for member, group_name in rows]


@router.post("/grants/{identity}")
def grant(identity: int, payload: GrantInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, admin=True)
    item = owned(db, User, identity, user)
    if item.role not in (Role.MEMBER, Role.TEAM_LEADER):
        raise HTTPException(400, "只能向本公司成员或组长分配货盘管理权限")
    item.supply_admin = payload.enabled
    audit(db, user, "grant_manager", "user", identity, {"enabled": payload.enabled})
    db.commit()
    return user_payload(db, item)


@router.get("/template-groups")
def template_groups(user=Depends(supply_actor), db: Session = Depends(get_db)):
    groups = db.scalars(select(TemplateGroup).where(
        or_(TemplateGroup.company_id == user.company_id, TemplateGroup.is_platform.is_(True)))
        .order_by(TemplateGroup.is_platform.desc(), TemplateGroup.name, TemplateGroup.id)).all()
    return [{"id": group.id, "name": group.name} for group in groups]


@router.get("/templates")
def templates(include_title_counts: bool = False, user=Depends(supply_actor), db: Session = Depends(get_db)):
    query = select(ProductTemplate, SupplyTemplateCount.material_count, SupplyTemplateCount.updated_at).outerjoin(
        SupplyTemplateCount,
            (SupplyTemplateCount.company_id == ProductTemplate.company_id)
            & (SupplyTemplateCount.template_id == ProductTemplate.id)).where(ProductTemplate.company_id == user.company_id)
    if not is_manager(user):
        query = query.where(ProductTemplate.supply_public.is_(True))
    groups = {group.id: group.name for group in db.scalars(select(TemplateGroup).where(
        or_(TemplateGroup.company_id == user.company_id, TemplateGroup.is_platform.is_(True)))).all()}
    templates_with_counts = db.execute(query.order_by(ProductTemplate.id)).all()
    if include_title_counts:
        ids = [item.id for item, _, _ in templates_with_counts if item.supply_public]
        counts = personal_titles.availability(db, user, ids)
        changes = library_changes(db, user, ids) if is_manager(user) else {}
    items = []
    for item, material_count, updated_at in templates_with_counts:
        snapshot = template_snapshot(item)
        row = {"id": item.id, "name": item.name, "cover_url": item.cover_url,
            "group_id": item.group_id if item.group_id in groups else None, "group_name": groups.get(item.group_id),
            "description": item.description, "supply_public": item.supply_public,
            "title_engine": "v2",
            "supply_fallback_title": item.supply_fallback_title if is_manager(user) else None,
            "sizes": sizes(snapshot), "material_count": material_count,
            "counts_updated_at": timestamp(updated_at)}
        if include_title_counts and item.supply_public:
            row["title_stats"] = counts[item.id]
            row["personal_title_counts"] = {site: stats["personal_count"] for site, stats in counts[item.id].items()
                                            if stats["personal_count"]}
            if is_manager(user):
                row["title_changes"] = changes.get(item.id, {})
        items.append(row)
    return items


@router.patch("/templates/{identity}")
def edit_template(identity: int, payload: TemplatePatch, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, manager=True)
    item = owned(db, ProductTemplate, identity, user)
    if "supply_fallback_title" in payload.model_fields_set:
        require_admin(user)
        item.supply_fallback_title = validate_fallback(payload.supply_fallback_title)
    if "supply_public" in payload.model_fields_set:
        if payload.supply_public is None:
            raise HTTPException(400, "公开状态不能为空")
        if payload.supply_public:
            validate_template(item)
        item.supply_public = payload.supply_public
    audit(db, user, "template_publication", "template", identity,
          {"supply_public": item.supply_public, "fields": sorted(payload.model_fields_set)})
    db.commit()
    return {"id": identity, "supply_public": item.supply_public, "supply_fallback_title": item.supply_fallback_title}


personal_title_path = "/templates/{template_id}/my-titles"


@router.get(personal_title_path)
def list_personal_titles(template_id: int, site: personal_titles.TitleSite | None = None, search: str = "",
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=500),
    user=Depends(supply_actor), db: Session = Depends(get_db)):
    personal_titles.public_template(db, user, template_id)
    scope = personal_titles.title_scope(user, template_id, site)
    if site is None:
        del scope["site"]
    query = select(SupplyPersonalTitle).filter_by(**scope)
    if search.strip():
        query = query.where(SupplyPersonalTitle.title.contains(search.strip(), autoescape=True))
    total = db.scalar(query.with_only_columns(func.count(SupplyPersonalTitle.id)))
    rows = db.scalars(query.order_by(SupplyPersonalTitle.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return {"items": [personal_titles.title_payload(row) for row in rows], "total": total,
            "page": page, "page_size": page_size}


@router.get(personal_title_path + "/import-template")
def personal_title_import_template(template_id: int, user=Depends(supply_actor), db: Session = Depends(get_db)):
    personal_titles.public_template(db, user, template_id)
    return Response(personal_titles.title_workbook(), media_type=personal_titles.WORKBOOK_CONTENT_TYPE,
                    headers={"Content-Disposition": 'attachment; filename="supply-personal-titles.xlsx"'})


@router.get(personal_title_path + "/export")
def export_personal_titles(template_id: int, site: personal_titles.TitleSite,
    user=Depends(supply_actor), db: Session = Depends(get_db)):
    template = personal_titles.public_template(db, user, template_id)
    scope = personal_titles.title_scope(user, template_id, site)
    titles = db.scalars(select(SupplyPersonalTitle.title).filter_by(**scope)
                        .order_by(SupplyPersonalTitle.id.desc()).execution_options(yield_per=1000))
    filename = quote(f"个人标题_{site}_{template.name}.xlsx", safe="")
    return Response(personal_titles.title_workbook(titles), media_type=personal_titles.WORKBOOK_CONTENT_TYPE,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                             "Cache-Control": "private, no-store"})


@router.post(personal_title_path + "/import-preview")
def preview_personal_title_import(template_id: int, site: personal_titles.TitleSite,
    file: UploadFile = File(...), user=Depends(supply_actor), db: Session = Depends(get_db)):
    personal_titles.public_template(db, user, template_id)
    content = file.file.read(personal_titles.MAX_BYTES + 1)
    rows = personal_titles.parse_excel(content, file.filename or "")
    results, additions = personal_titles.classify_rows(db, personal_titles.title_scope(user, template_id, site), rows)
    return {"rows": results, "valid": len(additions),
            "capacity": personal_titles.title_capacity(db, personal_titles.title_scope(user, template_id, site))}


@router.post(personal_title_path)
def add_personal_titles(template_id: int, site: personal_titles.TitleSite, payload: PersonalTitleBatch,
    user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user)
    personal_titles.public_template(db, user, template_id)
    rows = [(row.row, row.title, None) for row in payload.rows]
    results, additions = personal_titles.classify_rows(db, personal_titles.title_scope(user, template_id, site), rows)
    personal_titles.require_capacity(db, personal_titles.title_scope(user, template_id, site), len(additions))
    db.add_all(additions)
    commit_unique(db, "标题重复，请刷新后重试")
    return {"rows": results, "added": len(additions)}


def owned_personal_title(db, user, template_id, site, title_id):
    personal_titles.public_template(db, user, template_id)
    record = db.scalar(select(SupplyPersonalTitle).filter_by(
        id=title_id, **personal_titles.title_scope(user, template_id, site)))
    if not record:
        raise HTTPException(404, "个人标题不存在")
    return record


@router.patch(personal_title_path + "/{title_id}")
def edit_personal_title(template_id: int, title_id: int, site: personal_titles.TitleSite, payload: PersonalTitleInput,
    user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user)
    record = owned_personal_title(db, user, template_id, site, title_id)
    try:
        record.title, record.title_digest = personal_titles.validate_title(payload.title)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    commit_unique(db, "标题重复")
    return personal_titles.title_payload(record)


@router.delete(personal_title_path + "/{title_id}")
def delete_personal_title(template_id: int, title_id: int, site: personal_titles.TitleSite,
    user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user)
    db.delete(owned_personal_title(db, user, template_id, site, title_id))
    db.commit()
    return {"deleted": True}


shared_title_path = "/templates/{template_id}/template-titles"


class SyncInput(Input):
    site: personal_titles.TitleSite
    template_ids: list[PositiveInt] = Field(min_length=1, max_length=10000)
    enabled: bool


class TitleReference(Input):
    id: PositiveInt
    version: str = Field(min_length=64, max_length=64)


class CopyTitlesInput(Input):
    selected: list[TitleReference] = Field(default_factory=list, max_length=10000)
    all_version: int | None = Field(default=None, ge=0)


@router.put("/title-sync-settings")
def sync_titles(payload: SyncInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user)
    ids = set(payload.template_ids)
    visible = set(db.scalars(select(ProductTemplate.id).where(ProductTemplate.id.in_(ids),
        ProductTemplate.company_id == user.company_id, ProductTemplate.supply_public.is_(True))))
    if visible != ids:
        raise HTTPException(404, "部分模板已不可用，请刷新后重试")
    existing = {row.template_id: row for row in db.scalars(select(SupplyTitleSyncSetting).filter_by(
        company_id=user.company_id, user_id=user.id, site=payload.site).where(SupplyTitleSyncSetting.template_id.in_(ids)))}
    changed = []
    for key in ids:
        setting = existing.get(key)
        if bool(setting and setting.enabled) == payload.enabled:
            continue
        if not setting:
            setting = SupplyTitleSyncSetting(**personal_titles.title_scope(user, key, payload.site))
            db.add(setting)
        setting.enabled = payload.enabled
        changed.append(key)
    if changed:
        audit(db, user, "title_sync", "user", user.id, dict(site=payload.site, enabled=payload.enabled, ids=changed))
    db.commit()
    return {"changed": len(changed)}


@router.get("/templates/{template_id}/title-availability")
def title_availability(template_id: int, site: personal_titles.TitleSite,
                       user=Depends(supply_actor), db: Session = Depends(get_db)):
    personal_titles.public_template(db, user, template_id)
    return personal_titles.availability(db, user, [template_id], [site])[template_id][site]


def library_changes(db, user, ids):
    # 每次实际修改与审计同事务提交。即使删除最后一条也保留版本和操作者。
    latest = select(func.max(SupplyAudit.id)).where(
        SupplyAudit.company_id == user.company_id, SupplyAudit.target_id.in_(ids),
        SupplyAudit.target_type.in_(("template_titles_MY", "template_titles_ID"))
    ).group_by(SupplyAudit.target_id, SupplyAudit.target_type)
    changes = {}
    for row, name in db.execute(select(SupplyAudit, User.name).outerjoin(User, User.id == SupplyAudit.user_id)
                                .where(SupplyAudit.id.in_(latest))):
        changes.setdefault(row.target_id, {})[row.details["site"]] = dict(
            version=row.id, updated_at=timestamp(row.created_at), updated_by=name or "已删除用户")
    return changes


def library_version(db, user, template_id, site):
    return library_changes(db, user, [template_id]).get(template_id, {}).get(site, {}).get("version", 0)


def library_audit(db, user, template_id, site, action, count=1):
    audit(db, user, action, f"template_titles_{site}", template_id, dict(site=site, count=count))


@router.get(shared_title_path)
def shared_titles(template_id: int, site: personal_titles.TitleSite, search: str = "", hide_owned: bool = False,
                  page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=500),
                  user=Depends(supply_actor), db: Session = Depends(get_db)):
    personal_titles.public_template(db, user, template_id)
    model = SupplyTemplateTitle
    scope = personal_titles.shared_scope(user, template_id, site)
    owned = personal_titles.already_owned(user)
    filters = []
    if search.strip():
        filters.append(model.title.contains(search.strip(), autoescape=True))
    if hide_owned:
        filters.append(~owned)
    total = db.scalar(select(func.count(model.id)).filter_by(**scope).where(*filters))
    query = select(model, owned).filter_by(**scope).where(*filters).order_by(model.id.desc())
    items = [{**personal_titles.title_payload(row), "owned": bool(has_title)}
             for row, has_title in db.execute(query.offset((page - 1) * page_size).limit(page_size))]
    stats = personal_titles.availability(db, user, [template_id], [site])[template_id][site]
    return dict(items=items, total=total, page=page, page_size=page_size, **stats,
                version=library_version(db, user, template_id, site))


@router.get(shared_title_path + "/import-template")
def shared_workbook(template_id: int, user=Depends(supply_actor), db: Session = Depends(get_db)):
    require_manager(user)
    return personal_title_import_template(template_id, user, db)


@router.get(shared_title_path + "/export")
def export_shared(template_id: int, site: personal_titles.TitleSite,
                  user=Depends(supply_actor), db: Session = Depends(get_db)):
    require_manager(user)
    template = personal_titles.public_template(db, user, template_id)
    titles = db.scalars(select(SupplyTemplateTitle.title).filter_by(**personal_titles.shared_scope(user, template_id, site))
                        .order_by(SupplyTemplateTitle.id.desc()).execution_options(yield_per=500))
    filename = quote(f"模板标题_{site}_{template.name}.xlsx", safe="")
    return Response(personal_titles.title_workbook(titles, "模板标题"), media_type=personal_titles.WORKBOOK_CONTENT_TYPE,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                             "Cache-Control": "private, no-store"})


@router.post(shared_title_path + "/import-preview")
def preview_shared(template_id: int, site: personal_titles.TitleSite, file: UploadFile = File(...),
                   user=Depends(supply_actor), db: Session = Depends(get_db)):
    require_manager(user)
    personal_titles.public_template(db, user, template_id)
    rows = personal_titles.parse_excel(file.file.read(personal_titles.MAX_BYTES + 1), file.filename or "")
    results, additions = personal_titles.classify_rows(
        db, personal_titles.shared_scope(user, template_id, site), rows, SupplyTemplateTitle)
    return {"rows": results, "valid": len(additions),
            "capacity": personal_titles.title_capacity(
                db, personal_titles.shared_scope(user, template_id, site), SupplyTemplateTitle)}


@router.post(shared_title_path)
def add_shared(template_id: int, site: personal_titles.TitleSite, payload: PersonalTitleBatch,
               user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, manager=True)
    personal_titles.public_template(db, user, template_id)
    rows = [(row.row, row.title, None) for row in payload.rows]
    results, additions = personal_titles.classify_rows(
        db, personal_titles.shared_scope(user, template_id, site), rows, SupplyTemplateTitle)
    personal_titles.require_capacity(db, personal_titles.shared_scope(user, template_id, site),
                                     len(additions), SupplyTemplateTitle)
    for row in additions:
        row.created_by = row.updated_by = user.id
    if additions:
        db.add_all(additions)
        library_audit(db, user, template_id, site, "add_titles", len(additions))
    commit_unique(db, "标题重复，请刷新后重试")
    return {"rows": results, "added": len(additions)}


def managed_title(db, user, template_id, site, title_id):
    lock_actor(db, user, manager=True)
    personal_titles.public_template(db, user, template_id)
    row = db.scalar(select(SupplyTemplateTitle).filter_by(
        **personal_titles.shared_scope(user, template_id, site), id=title_id))
    if not row:
        raise HTTPException(404, "模板标题不存在")
    return row


@router.patch(shared_title_path + "/{title_id}")
def edit_shared(template_id: int, title_id: int, site: personal_titles.TitleSite, payload: PersonalTitleInput,
                user=Depends(supply_actor), db: Session = Depends(get_db)):
    row = managed_title(db, user, template_id, site, title_id)
    try:
        title, value = personal_titles.validate_title(payload.title)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if title != row.title:
        row.title, row.title_digest, row.updated_by = title, value, user.id
        library_audit(db, user, template_id, site, "edit_title")
    commit_unique(db, "标题重复")
    return personal_titles.title_payload(row)


@router.delete(shared_title_path + "/{title_id}")
def delete_shared(template_id: int, title_id: int, site: personal_titles.TitleSite,
                  user=Depends(supply_actor), db: Session = Depends(get_db)):
    db.delete(managed_title(db, user, template_id, site, title_id))
    library_audit(db, user, template_id, site, "delete_title")
    db.commit()
    return {"deleted": True}


class DeleteTitlesInput(Input):
    selected: list[TitleReference] = Field(min_length=1, max_length=10000)


def delete_selected_titles(db, user, template_id, site, payload, *, shared):
    lock_actor(db, user, manager=shared)
    personal_titles.public_template(db, user, template_id)
    model = SupplyTemplateTitle if shared else SupplyPersonalTitle
    scope = (personal_titles.shared_scope if shared else personal_titles.title_scope)(user, template_id, site)
    expected = {ref.id: ref.version for ref in payload.selected}
    ids = list(expected)
    # 在同一事务内核对所有页的记录，任何一条已变更或不属于该库时整批取消。
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        query = select(model.id, model.title).filter_by(**scope).where(model.id.in_(batch)).with_for_update()
        rows = db.execute(query).all()
        if len(rows) != len(batch) or any(digest(title) != expected[key] for key, title in rows):
            raise HTTPException(409, "所选标题已变更或不可用，本次未删除任何标题，请重新选择。")
    for start in range(0, len(ids), 500):
        db.execute(delete(model).filter_by(**scope).where(model.id.in_(ids[start:start + 500])))
    if shared:
        library_audit(db, user, template_id, site, "delete_titles", len(ids))
    else:
        audit(db, user, "delete_personal_titles", "template", template_id, dict(site=site, count=len(ids)))
    db.commit()
    return {"deleted": len(ids)}


@router.post(personal_title_path + "/batch-delete")
def delete_personal_batch(template_id: int, site: personal_titles.TitleSite, payload: DeleteTitlesInput,
                          user=Depends(supply_actor), db: Session = Depends(get_db)):
    return delete_selected_titles(db, user, template_id, site, payload, shared=False)


@router.post(shared_title_path + "/batch-delete")
def delete_shared_batch(template_id: int, site: personal_titles.TitleSite, payload: DeleteTitlesInput,
                        user=Depends(supply_actor), db: Session = Depends(get_db)):
    return delete_selected_titles(db, user, template_id, site, payload, shared=True)


@router.post(personal_title_path + "/import-template-titles")
def copy_shared(template_id: int, site: personal_titles.TitleSite, payload: CopyTitlesInput,
                user=Depends(supply_actor), db: Session = Depends(get_db)):
    if bool(payload.selected) == (payload.all_version is not None):
        raise HTTPException(422, "请选择部分标题或全部导入")
    lock_actor(db, user)
    personal_titles.public_template(db, user, template_id)
    versions = {ref.id: ref.version for ref in payload.selected}
    if not versions and payload.all_version != library_version(db, user, template_id, site):
        raise HTTPException(409, "模板标题库已更新，请刷新后再导入")
    model = SupplyTemplateTitle
    source = personal_titles.shared_scope(user, template_id, site)
    destination = personal_titles.title_scope(user, template_id, site)
    query = select(model.id, model.title, personal_titles.already_owned(user)).filter_by(**source)
    if versions:
        query = query.where(model.id.in_(versions))
    duplicate = valid = 0
    new_ids = []
    with db.execute(query.execution_options(yield_per=500)) as rows:
        for identity, title, owned in rows:
            if versions and versions[identity] != digest(title):
                continue
            valid += 1
            if owned:
                duplicate += 1
            else:
                new_ids.append(identity)
    personal_titles.require_capacity(db, destination, len(new_ids))
    for start in range(0, len(new_ids), 500):
        batch = select(model.title, model.title_digest).filter_by(**source).where(model.id.in_(new_ids[start:start + 500]))
        db.execute(insert(SupplyPersonalTitle), [dict(**destination, title=title, title_digest=value)
                                               for title, value in db.execute(batch)])
    result = dict(added=len(new_ids), duplicate=duplicate, invalid=len(versions) - valid if versions else 0)
    audit(db, user, "copy_titles", "template", template_id, dict(site=site, **result))
    db.commit()
    return result


@router.get("/materials")
def materials(template_id: int | None = None,
    listed: bool | None = None, search: str = "", page: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=1500),
    source: Literal["catalog", "library"] = "catalog",
    user=Depends(supply_material_actor), db: Session = Depends(get_db)):
    query = select(MaterialAsset).where(MaterialAsset.company_id == user.company_id)
    if source == "library":
        require_manager(user)
        query = query.where(MaterialAsset.supply_listed.is_(False))
    elif listed is False:
        query = query.where(MaterialAsset.supply_listed.is_(False), MaterialAsset.supply_listed_at.is_not(None))
    else:
        query = query.where(MaterialAsset.supply_listed.is_(True))
    if template_id is not None:
        query = query.where(MaterialAsset.template_id == template_id)
    if search:
        query = query.where(MaterialAsset.name.contains(search) | MaterialAsset.sku.contains(search))
    if not is_manager(user):
        query = query.join(ProductTemplate, ProductTemplate.id == MaterialAsset.template_id).where(
            ProductTemplate.company_id == user.company_id, ProductTemplate.supply_public.is_(True), MaterialAsset.supply_listed.is_(True))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    assets = db.scalars(query.order_by(MaterialAsset.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    names = {item.id: item.name for item in db.scalars(select(ProductTemplate).where(
        ProductTemplate.company_id == user.company_id, ProductTemplate.id.in_([asset.template_id for asset in assets]))).all()}
    counts = material_statistics(db, user.company_id, [asset.id for asset in assets],
        None if is_manager(user) else user.id)
    own_counts = sku_use_counts(db, user.company_id, user.id, [asset.sku for asset in assets])
    return {"items": [{"id": asset.id, "name": asset.name, "sku": asset.sku, "url": asset.url,
        "template_id": asset.template_id, "template_name": names.get(asset.template_id),
        "is_infringing": asset.is_infringing,
        "supply_listed": asset.supply_listed,
        "my_sku_use_count": own_counts.get(asset.sku, 0),
        "my_sku_remaining": max(0, SKU_USE_LIMIT - own_counts.get(asset.sku, 0)),
        "sku_use_limit": SKU_USE_LIMIT,
        **counts.get(asset.id, {"use_count": 0, "user_count": 0, "job_count": 0})} for asset in assets],
        "total": total, "page": page, "page_size": page_size}


@router.patch("/materials/batch")
def batch_list_materials(payload: BatchListingInput, user=Depends(supply_material_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, manager=True)
    ids = list(dict.fromkeys(payload.material_ids))
    assets = db.scalars(select(MaterialAsset).where(
        MaterialAsset.company_id == user.company_id, MaterialAsset.id.in_(ids)
    ).order_by(MaterialAsset.id).with_for_update()).all()
    if len(assets) != len(ids):
        raise HTTPException(404, "部分素材不存在或不属于当前公司，整批操作未执行")
    if payload.supply_listed:
        template_ids = set(db.scalars(select(ProductTemplate.id).where(
            ProductTemplate.company_id == user.company_id,
            ProductTemplate.id.in_({item.template_id for item in assets}))))
        invalid = [item for item in assets if item.template_id not in template_ids or not item.sku or not item.url]
        if invalid:
            labels = "、".join(f"{item.sku or item.name or '素材'}（ID {item.id}）" for item in invalid[:10])
            raise HTTPException(400, f"{len(invalid)} 条素材缺少有效模板、SKU 或图片：{labels}。整批操作未执行")
    at = now()
    first_listing = MaterialAsset.supply_listed_at.is_(None)
    if not payload.supply_listed:
        first_listing = first_listing & MaterialAsset.supply_listed.is_(True)
    # MySQL 按 SET 顺序赋值，须先用原上架状态计算首次上架时间。
    db.execute(update(MaterialAsset).where(
        MaterialAsset.company_id == user.company_id, MaterialAsset.id.in_(ids)
    ).ordered_values(
        (MaterialAsset.supply_listed_at, case((first_listing, at), else_=MaterialAsset.supply_listed_at)),
        (MaterialAsset.supply_listed, payload.supply_listed),
    ).execution_options(synchronize_session=False))
    db.execute(insert(SupplyAudit), [
        {"company_id": user.company_id, "user_id": user.id, "action": "material_listing",
         "target_type": "material", "target_id": item.id, "details": {"listed": payload.supply_listed}}
        for item in assets])
    db.commit()
    return {"ids": ids, "count": len(ids), "supply_listed": payload.supply_listed}


@router.patch("/materials/{identity}")
def list_material(identity: int, payload: ListingInput, user=Depends(supply_material_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, manager=True)
    item = owned(db, MaterialAsset, identity, user)
    if payload.supply_listed:
        owned(db, ProductTemplate, item.template_id, user)
        if not item.sku or not item.url:
            raise HTTPException(400, "素材缺少 SKU 或图片地址")
        if item.supply_listed_at is None:
            item.supply_listed_at = now()
    elif item.supply_listed and item.supply_listed_at is None:
        item.supply_listed_at = now()
    item.supply_listed = payload.supply_listed
    audit(db, user, "material_listing", "material", identity, {"listed": payload.supply_listed})
    db.commit()
    return {"id": identity, "supply_listed": item.supply_listed}


@router.get("/catalogs")
def catalogs(user=Depends(supply_actor), db: Session = Depends(get_db)):
    return [{"id": item.id, "name": item.name, "template_type": item.template_type, "site": item.site,
        "template_version": item.template_version} for item in db.scalars(select(TiktokCategoryCatalog).where(
            TiktokCategoryCatalog.company_id == user.company_id,
            TiktokCategoryCatalog.template_type.in_(("tiktok_local", "tiktok_cross_border"))).order_by(TiktokCategoryCatalog.id)).all()]


@router.get("/catalogs/{identity}/options")
def catalog_options(identity: int, user=Depends(supply_actor), db: Session = Depends(get_db)):
    item = owned(db, TiktokCategoryCatalog, identity, user)
    if item.template_type not in ("tiktok_local", "tiktok_cross_border"):
        raise HTTPException(400, "类目库不可用于货盘")
    return catalog_listing_options(item)


def strategy_payload(item):
    parameters = {key: value for key, value in item.parameters.items() if key != 'title_requirements'}
    return {"infringement_filter": "include", "title_site": "MY", "title_mode": personal_titles.WORD_LIBRARY,
            **parameters, "id": item.id, "name": item.name, "created_at": timestamp(item.created_at)}


@router.get("/strategies")
def strategies(user=Depends(supply_actor), db: Session = Depends(get_db)):
    return [strategy_payload(item) for item in db.scalars(select(SupplyStrategy).where(
        SupplyStrategy.company_id == user.company_id, SupplyStrategy.user_id == user.id).order_by(SupplyStrategy.id.desc())).all()]


def save_strategy(payload, user, db, identity=None):
    lock_actor(db, user)
    parameters = payload.model_dump(mode="json")
    item = owned(db, SupplyStrategy, identity, user) if identity else SupplyStrategy(company_id=user.company_id, user_id=user.id)
    if item.user_id != user.id:
        raise HTTPException(404, "策略不存在")
    if identity and "infringement_filter" not in payload.model_fields_set:
        parameters["infringement_filter"] = item.parameters.get("infringement_filter", "include")
    if identity and "title_site" not in payload.model_fields_set:
        parameters["title_site"] = item.parameters.get("title_site", "MY")
    if identity and "title_mode" not in payload.model_fields_set:
        parameters["title_mode"] = item.parameters.get("title_mode", personal_titles.WORD_LIBRARY)
    validate_strategy(db, user, parameters)
    item.name, item.parameters = payload.name, parameters
    db.add(item)
    db.commit()
    return strategy_payload(item)


@router.post("/strategies")
def create_strategy(payload: StrategyInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    return save_strategy(payload, user, db)


@router.patch("/strategies/{identity}")
def edit_strategy(identity: int, payload: StrategyInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    return save_strategy(payload, user, db, identity)


@router.delete("/strategies/{identity}")
def delete_strategy(identity: int, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user)
    item = owned(db, SupplyStrategy, identity, user)
    if item.user_id != user.id:
        raise HTTPException(404, "策略不存在")
    db.delete(item)
    db.commit()
    return {"deleted": True}


@router.post("/jobs")
def submit_job(payload: JobInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user)
    actor = db.get(User, user.id)
    if not user_can_run(actor, db.get(Company, user.company_id)):
        raise HTTPException(403, "账号不可用")
    request_hash = digest({"strategy_id": payload.strategy_id})
    previous = db.scalar(select(SupplyJob).where(SupplyJob.company_id == user.company_id,
        SupplyJob.user_id == user.id, SupplyJob.idempotency_key == payload.idempotency_key))
    if previous:
        if previous.request_hash != request_hash:
            raise HTTPException(409, "幂等键已用于不同请求")
        return job_payload(previous)
    if db.scalar(select(SupplyJob.id).where(SupplyJob.company_id == user.company_id,
        SupplyJob.user_id == user.id, SupplyJob.state.in_(ACTIVE_STATES)).limit(1)):
        raise HTTPException(409, "已有未完成任务，请等待完成或取消")
    strategy = owned(db, SupplyStrategy, payload.strategy_id, user)
    if strategy.user_id != user.id:
        raise HTTPException(404, "策略不存在")
    parameters = strategy.parameters
    agent = db.get(SupplyAgent, actor.supply_agent_id) if actor.role == Role.SUPPLY_USER else None
    if actor.role == Role.SUPPLY_USER and (not agent or agent.company_id != actor.company_id):
        raise HTTPException(400, "货盘账号缺少有效代理，请联系公司管理员")
    title_selection = personal_titles.choose_titles(db, actor, parameters)
    job = SupplyJob(company_id=user.company_id, user_id=user.id, strategy_id=strategy.id,
        agent_id=agent.id if agent else None, agent_name=agent.name if agent else None,
        template_id=parameters["template_id"], category_catalog_id=parameters["category_catalog_id"],
        idempotency_key=payload.idempotency_key, request_hash=request_hash,
        snapshot={"strategy": {"name": strategy.name}, "user_name": actor.name,
                  **({"title_selection": title_selection} if title_selection["mode"] == personal_titles.MY_TITLES else {})},
        progress={"links_done": 0, "links_total": parameters["link_count"]})
    db.add(job)
    db.flush()
    audit(db, user, "submit_job", "job", job.id, {"strategy_id": strategy.id})
    db.commit()
    return job_payload(job)


def visible_job(user):
    # 审计记录按账号标记删除，原任务继续用于 SKU 额度、统计和矩阵执行。
    removed = select(SupplyAudit.id).where(
        SupplyAudit.company_id == user.company_id, SupplyAudit.user_id == user.id,
        SupplyAudit.action == "delete_job_record", SupplyAudit.target_type == "job",
        SupplyAudit.target_id == SupplyJob.id).exists()
    return (SupplyJob.company_id == user.company_id) & ~removed


def accessible_job(db, user, identity, lock=False):
    query = select(SupplyJob).where(SupplyJob.id == identity, visible_job(user))
    if not is_manager(user):
        query = query.where(SupplyJob.user_id == user.id)
    item = db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)
    if item is None:
        raise HTTPException(404, "任务不存在")
    return item


def job_audit_actions(db, company_id, identities, actions):
    if not identities:
        return set()
    return set(db.execute(select(SupplyAudit.target_id, SupplyAudit.action).where(
        SupplyAudit.company_id == company_id, SupplyAudit.target_type == "job",
        SupplyAudit.action.in_(actions), SupplyAudit.target_id.in_(identities)).distinct()).tuples())


def matrix_source_job_ids(db, company_id, rows):
    from .hub_v5.models import MatrixItem

    # 用请求键定位矩阵主键，再确认公司和货盘关联。公开提交也能传入自定义请求键。
    candidates = {row["id"]: int(match[1]) for row in rows
                  if (match := re.fullmatch(r"matrix-item-([1-9][0-9]{0,9})", row["idempotency_key"]))}
    if not candidates:
        return set()
    linked_jobs = dict(db.execute(select(MatrixItem.id, MatrixItem.supply_job_id).where(
        MatrixItem.company_id == company_id, MatrixItem.id.in_(set(candidates.values())))).tuples().all())
    return {job_id for job_id, item_id in candidates.items() if linked_jobs.get(item_id) == job_id}


@router.get("/jobs")
def jobs(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
    scope: Literal["own", "company"] = "own",
    user=Depends(supply_actor), db: Session = Depends(get_db)):
    query = select(SupplyJob.id).where(visible_job(user))
    if scope == "company":
        require_manager(user)
    else:
        query = query.where(SupplyJob.user_id == user.id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    # 先只对 ID 分页，避免大快照和文件字段参与排序；LIMIT 阻止 MySQL 合并派生表。
    page_ids = query.order_by(SupplyJob.id.desc()).offset((page - 1) * page_size).limit(page_size).subquery()
    rows = db.execute(select(SupplyJob.id, SupplyJob.strategy_id, SupplyJob.user_id, SupplyJob.agent_name,
        SupplyJob.idempotency_key,
        SupplyJob.state, SupplyJob.stage, SupplyJob.progress, SupplyJob.error, SupplyJob.created_at,
        SupplyJob.completed_at, SupplyJob.output_expires_at, SupplyJob.output_deleted_at,
        SupplyJob.snapshot["strategy"]["name"].as_string().label("strategy_name"),
        SupplyJob.snapshot["user_name"].as_string().label("user_name"))
        .join(page_ids, page_ids.c.id == SupplyJob.id).order_by(SupplyJob.id.desc())).mappings().all()
    audits = job_audit_actions(db, user.company_id, [row["id"] for row in rows], ("download", "submit_job"))
    matrix_jobs = matrix_source_job_ids(db, user.company_id, rows)
    sources = {job_id: "manual" for job_id, action in audits if action == "submit_job"}
    sources.update(dict.fromkeys(matrix_jobs, "tk_matrix"))
    # 复用详情和下载的摘要/文件名规则，只构造它们实际需要的两个快照字段。
    items = [SimpleNamespace(**row, snapshot={"strategy": {"name": row["strategy_name"]},
        "user_name": row["user_name"]}) for row in rows]
    return {"items": [{**job_payload(item), "downloaded": (item.id, "download") in audits,
                      "source": sources.get(item.id, "unknown")} for item in items],
        "total": total, "page": page, "page_size": page_size}


class DeleteJobRecordsInput(Input):
    ids: list[PositiveInt] = Field(min_length=1, max_length=1000)
    scope: Literal["own", "company"] = "own"


@router.post("/jobs/batch-delete")
def delete_job_records(payload: DeleteJobRecordsInput, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user, manager=payload.scope == "company")
    ids = sorted(set(payload.ids))
    query = select(SupplyJob.id, SupplyJob.state).where(visible_job(user), SupplyJob.id.in_(ids))
    if payload.scope == "own":
        query = query.where(SupplyJob.user_id == user.id)
    rows = db.execute(query.order_by(SupplyJob.id).with_for_update()).all()
    if len(rows) != len(ids):
        raise HTTPException(404, "所选记录已删除或不可访问，本次未删除任何记录，请刷新后重选。")
    if any(row.state not in {"completed", "failed", "cancelled"} for row in rows):
        raise HTTPException(409, "仅可删除已结束的生成记录，请先取消未结束的任务。")
    for identity in ids:
        audit(db, user, "delete_job_record", "job", identity)
    db.commit()
    return {"deleted": len(ids)}


@router.get("/jobs/{identity}")
def job_detail(identity: int, user=Depends(supply_actor), db: Session = Depends(get_db)):
    item = accessible_job(db, user, identity)
    drafts = copy.deepcopy(item.checkpoint.get('links', []))
    for draft in drafts:
        draft.pop('unretained_confirmed_attributes', None)
        if 'title_warnings' in draft:
            draft['title_warnings'] = visible_title_warnings(draft['title_warnings'])
    if is_manager(user):
        from .title_models import TitleMarket, TitleRecord
        ids = [draft['generation_id'] for draft in drafts if draft.get('generation_id')]
        records = db.execute(select(TitleRecord.id, TitleRecord.facts)
            .join(TitleMarket, TitleMarket.id == TitleRecord.market_id).where(
                TitleRecord.id.in_(ids), TitleMarket.company_id == user.company_id,
                TitleRecord.user_id == item.user_id,
                TitleRecord.snapshot['supply_job_id'].as_integer() == item.id)).all() if ids else []
        diagnostics = {identity: facts.get('unretained_confirmed_attributes', []) for identity, facts in records}
        for draft in drafts:
            draft['unretained_confirmed_attributes'] = diagnostics.get(draft.get('generation_id'), [])
    audits = job_audit_actions(db, user.company_id, [item.id], ("download",))
    return {**job_payload(item), "downloaded": (item.id, "download") in audits,
        "drafts": drafts, "strategy": item.snapshot.get("strategy")}


@router.get("/jobs/{identity}/title-diagnostics")
def job_title_diagnostics(identity: int, user=Depends(supply_actor), db: Session = Depends(get_db)):
    """按原任务权限读取逐轮诊断；不向任务列表或常规详情复制大段模型输出。"""
    from .title_models import TitleMarket, TitleRecord

    item = accessible_job(db, user, identity)
    records = db.scalars(select(TitleRecord).join(TitleMarket, TitleMarket.id == TitleRecord.market_id).where(
        TitleMarket.company_id == user.company_id,
        TitleRecord.market_id == item.snapshot.get('title_market_id'),
        TitleRecord.user_id == item.user_id,
        TitleRecord.snapshot['supply_job_id'].as_integer() == item.id).order_by(TitleRecord.id)).all()
    link_indices = {link['generation_id']: index + 1 for index, link in
        enumerate(item.checkpoint.get('links', [])) if link.get('generation_id')}
    return {'job_id': item.id, 'records': [
        {'generation_id': record.id, 'link_index': link_indices.get(record.id),
         'state': record.state, 'source': record.source, 'title': record.title,
         'attempts': record.attempts, 'error': record.error,
         'facts': {key: value for key, value in record.facts.items()
                   if key != 'unretained_confirmed_attributes' or is_manager(user)},
         'diagnostics': record.snapshot.get('title_diagnostics')}
        for record in records]}


@router.post("/jobs/{identity}/cancel")
def cancel_job(identity: int, user=Depends(supply_actor), db: Session = Depends(get_db)):
    lock_actor(db, user)
    item = accessible_job(db, user, identity, lock=True)
    if item.state not in ACTIVE_STATES:
        raise HTTPException(409, "任务已经结束")
    item.state, item.stage, item.error, item.completed_at = "cancelled", "cancelled", "用户取消", now()
    item.lease_epoch += 1
    item.lease_owner, item.lease_expires_at = None, None
    item.export_blob = None
    clear_title_profile(item)
    audit(db, user, "cancel_job", "job", identity)
    db.commit()
    return job_payload(item)


@router.get("/jobs/{identity}/download")
def download(identity: int, user=Depends(supply_actor), db: Session = Depends(get_db)):
    from .supply_files import read_supply_export
    from .storage import StorageError
    def verify():
        company = lock_actor(db, user)
        actor = db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
        if not user_can_run(actor, company):
            raise HTTPException(403, "账号不可用")
        item = accessible_job(db, actor, identity, lock=True)
        if item.state != "completed":
            raise HTTPException(403, "文件尚未生成")
        if item.output_deleted_at or not item.output_expires_at or item.output_expires_at <= now():
            raise HTTPException(410, "文件已过期")
        if not item.output_key or not item.output_key.startswith(f"supply-exports/company/{user.company_id}/jobs/{item.id}/"):
            raise HTTPException(409, "文件归属校验失败")
        return item
    item = verify()
    key, sha, size = item.output_key, item.output_sha256, item.output_size
    db.commit()
    try:
        content = read_supply_export(key, sha, size)
    except StorageError as exc:
        raise HTTPException(502, "文件读取失败，请稍后重试") from exc
    item = verify()
    audit(db, user, "download", "job", identity, {"on_behalf": item.user_id != user.id})
    db.commit()
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(job_filename(item), safe='')}",
                 "Cache-Control": "private, no-store"})


def successful_material_conditions(company_id):
    return (SupplyJobMaterial.company_id == company_id, SupplyJob.company_id == company_id,
            SupplyJobMaterial.successful.is_(True), SupplyJob.state == "completed")


def material_statistics(db, company_id, ids=None, user_id=None):
    query = select(SupplyJobMaterial.material_id, func.count(SupplyJobMaterial.id),
        func.count(func.distinct(SupplyJob.user_id)), func.count(func.distinct(SupplyJob.id)),
        func.max(SupplyJob.completed_at)).join(SupplyJob, SupplyJob.id == SupplyJobMaterial.job_id).where(
            *successful_material_conditions(company_id))
    if ids is not None:
        query = query.where(SupplyJobMaterial.material_id.in_(ids))
    if user_id is not None:
        query = query.where(SupplyJob.user_id == user_id)
    return {row[0]: {"use_count": row[1], "user_count": row[2], "job_count": row[3],
        "last_used_at": timestamp(row[4])} for row in db.execute(query.group_by(SupplyJobMaterial.material_id))}


@router.get("/materials/{identity}/usage")
def usage(identity: int, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
          user=Depends(supply_material_actor), db: Session = Depends(get_db)):
    owned(db, MaterialAsset, identity, user)
    query = select(SupplyJobMaterial.job_id.label("job_id"),
        func.count(SupplyJobMaterial.id).label("link_count")).join(
        SupplyJob, SupplyJob.id == SupplyJobMaterial.job_id).where(
        *successful_material_conditions(user.company_id), SupplyJobMaterial.material_id == identity)
    if not is_manager(user):
        query = query.where(SupplyJob.user_id == user.id)
    grouped = query.group_by(SupplyJobMaterial.job_id).subquery()
    total = db.scalar(select(func.count()).select_from(grouped)) or 0
    rows = db.execute(select(SupplyJob.id.label("job_id"), SupplyJob.user_id,
        SupplyJob.snapshot["user_name"].as_string().label("user_name"), SupplyJob.agent_name,
        grouped.c.link_count, SupplyJob.completed_at).join(grouped, grouped.c.job_id == SupplyJob.id)
        .order_by(SupplyJob.completed_at.desc(), SupplyJob.id.desc())
        .offset((page - 1) * page_size).limit(page_size)).mappings().all()
    return {"items": [{**row, "completed_at": timestamp(row["completed_at"])} for row in rows],
            "total": total, "page": page, "page_size": page_size}


@router.get("/statistics")
def statistics(user=Depends(supply_actor), db: Session = Depends(get_db)):
    require_manager(user)
    completed = SupplyJob.state == "completed"
    summary = dict(db.execute(select(func.count(SupplyJob.id).label("job_count"),
        func.count(case((completed, SupplyJob.id))).label("success_count"),
        func.count(func.distinct(case((completed, SupplyJob.user_id)))).label("user_count"))
        .where(SupplyJob.company_id == user.company_id)).mappings().one())
    agents = (select(SupplyJob.agent_id.label("agent_id"), func.max(SupplyJob.id).label("latest_job_id"),
        func.count(SupplyJob.id).label("job_count"),
        func.count(case((completed, SupplyJob.id))).label("success_count"),
        func.count(func.distinct(case((completed, SupplyJob.user_id)))).label("user_count"))
        .where(SupplyJob.company_id == user.company_id).group_by(SupplyJob.agent_id).subquery())
    # JSON 快照可能包含大量候选素材；不要让它参与代理分组的 filesort。
    # 对每个代理单独求和，无 GROUP BY 的聚合只读取链接数，不排序快照。
    link_count = (select(func.coalesce(func.sum(SupplyJob.snapshot["strategy"]["link_count"].as_integer()), 0))
        .where(SupplyJob.company_id == user.company_id, completed,
            SupplyJob.agent_id.is_not_distinct_from(agents.c.agent_id))
        .correlate(agents).scalar_subquery())
    grouped = {row["agent_id"]: {**row, "agent_name": row["agent_name"] or "内部使用", "download_count": 0}
        for row in db.execute(select(agents.c.agent_id, agents.c.job_count, agents.c.success_count,
            agents.c.user_count, link_count.label("link_count"), SupplyJob.agent_name)
            .join(SupplyJob, SupplyJob.id == agents.c.latest_job_id)).mappings()}
    download_rows = db.execute(select(SupplyJob.agent_id, func.count(SupplyAudit.id)).join(
        SupplyAudit, SupplyAudit.target_id == SupplyJob.id).where(SupplyJob.company_id == user.company_id,
            SupplyAudit.company_id == user.company_id, SupplyAudit.target_type == "job", SupplyAudit.action == "download")
            .group_by(SupplyJob.agent_id)).all()
    for agent_id, count in download_rows:
        if agent_id in grouped:
            grouped[agent_id]["download_count"] = count
    summary["download_count"] = sum(count for _, count in download_rows)
    summary["use_count"] = db.scalar(select(func.count(SupplyJobMaterial.id)).join(
        SupplyJob, SupplyJob.id == SupplyJobMaterial.job_id).where(*successful_material_conditions(user.company_id))) or 0
    return {"summary": summary, "agents": list(grouped.values())}


@router.get("/ai-config")
def ai_config(user=Depends(supply_actor), db: Session = Depends(get_db)):
    require_admin(user)
    company = db.get(Company, user.company_id)
    return {"configured": bool(company.supply_ai_secret_encrypted), "model": DEEPSEEK_TITLE_MODEL}


@router.put("/ai-config")
def save_ai_config(payload: AIConfig, user=Depends(supply_actor), db: Session = Depends(get_db)):
    company = lock_actor(db, user, admin=True)
    if payload.api_key:
        company.supply_ai_secret_encrypted = encrypt_secret(payload.api_key)
    company.supply_ai_model = DEEPSEEK_TITLE_MODEL
    audit(db, user, "ai_config", "company", user.company_id, {"model": DEEPSEEK_TITLE_MODEL})
    db.commit()
    return ai_config(user, db)


@router.post("/ai-config/test")
async def test_ai_config(payload: AIConfig, user=Depends(supply_actor), db: Session = Depends(get_db)):
    from .supply_worker import request_title
    require_admin(user)
    company = db.get(Company, user.company_id)
    key = payload.api_key or (decrypt_secret(company.supply_ai_secret_encrypted) if company.supply_ai_secret_encrypted else None)
    if not key:
        raise HTTPException(400, "请先配置 DeepSeek 密钥")
    try:
        title = await request_title(key,
            {"name": "Printed dress", "product_description": "Printed long sleeve maxi dress"}, "")
    except Exception as exc:
        raise HTTPException(502, "DeepSeek 连接测试失败，请检查 API Key 或稍后重试") from exc
    return {"supported": True, "mode": "text", "title": title}
