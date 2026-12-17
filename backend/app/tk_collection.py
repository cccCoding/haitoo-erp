"""TK 商品采集。插件提交商品和图片链接，ERP 用户确认移入后由后台转存。"""
from datetime import datetime, timedelta, timezone
import re
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, PositiveInt, field_validator
from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import get_db
from .image_files import digest
from .models import (Company, ImageFile, Role,
                     TkCollectionLog, TkGrant, TkItem, TkPicture, User)
from .security import bearer, current_user, require_roles

router = APIRouter()
DB = Annotated[Session, Depends(get_db)]
Login = Annotated[User, Depends(current_user)]
ROLES = (Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)
PID = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,31}$")]
# 真实商品 ID 仅含数字。已删除的采集项用独立前缀保留草稿来源关联，释放原商品 ID。
DELETED_PREFIX = "deleted:"
MAX_GALLERY = 9


def enabled(db, user, lock=False):
    if not user.is_active or user.role not in ROLES or not user.company_id:
        return False
    stmt = select(Company.tk_collection_enabled).where(Company.id == user.company_id, Company.is_active)
    return bool(db.scalar(stmt.with_for_update() if lock else stmt))


def ensure(db, user, lock=False):
    if not enabled(db, user, lock):
        raise HTTPException(403, "当前账号未开启 TK 商品采集")
    return user


def operator(db: DB, user: Login):
    return ensure(db, user)


Operator = Annotated[User, Depends(operator)]


class Switch(BaseModel):
    enabled: bool


@router.put("/admin/companies/{company_id}/tk-collection")
def toggle(company_id: int, body: Switch, db: DB, admin=Depends(require_roles(Role.SUPER_ADMIN))):
    company = db.scalar(select(Company).where(Company.id == company_id).with_for_update())
    if not company:
        raise HTTPException(404, "公司不存在")
    if company.tk_collection_enabled != body.enabled:
        company.tk_collection_enabled = body.enabled
        db.add(TkCollectionLog(company_id=company_id, changed_by=admin.id, enabled=body.enabled))
        if not body.enabled:
            db.execute(delete(TkGrant).where(TkGrant.company_id == company_id))
        db.commit()
    return body


@router.get("/tk-collection/capability")
def capability(db: DB, user: Login):
    return {"enabled": enabled(db, user)}


@router.post("/tk-collection/authorize")
def authorize(db: DB, user: Operator):
    ensure(db, user, True)
    code = secrets.token_urlsafe(32)
    db.execute(delete(TkGrant).where(TkGrant.user_id == user.id,
        or_(~TkGrant.paired, TkGrant.expires_at <= datetime.utcnow())))
    db.add(TkGrant(company_id=user.company_id, user_id=user.id, token_version=user.token_version,
                   secret_hash=digest(code), expires_at=datetime.utcnow() + timedelta(minutes=5)))
    db.commit()
    return {"code": code}


def grant_user(db, secret, paired):
    stmt = select(TkGrant).where(TkGrant.secret_hash == digest(secret), TkGrant.paired == paired,
                                 TkGrant.expires_at > datetime.utcnow())
    grant = db.scalar(stmt if paired else stmt.with_for_update())
    user = db.get(User, grant.user_id) if grant else None
    if not user or user.token_version != grant.token_version or user.company_id != grant.company_id:
        raise HTTPException(401, "授权无效或已过期，请重新授权插件")
    return ensure(db, user), grant


def plugin(db: DB, credentials=Depends(bearer)):
    return grant_user(db, credentials.credentials, True)[0]


Plugin = Annotated[User, Depends(plugin)]


@router.post("/tk-collection/pair")
def pair(db: DB, credentials=Depends(bearer)):
    user, grant = grant_user(db, credentials.credentials, False)
    token = secrets.token_urlsafe(48)
    grant.paired = True
    grant.secret_hash = digest(token)
    grant.expires_at = datetime.utcnow() + timedelta(days=30)
    name = user.name
    db.commit()
    return {"token": token, "name": name}


@router.delete("/tk-collection/authorize")
def revoke_all(db: DB, user: Operator):
    db.execute(delete(TkGrant).where(TkGrant.user_id == user.id))
    db.commit()
    return {"ok": True}


@router.delete("/tk-collection/session")
def logout(db: DB, user: Plugin, credentials=Depends(bearer)):
    db.execute(delete(TkGrant).where(TkGrant.user_id == user.id, TkGrant.secret_hash == digest(credentials.credentials)))
    db.commit()
    return {"ok": True}


def duplicate(db, user, pid, lock=False):
    stmt = select(TkItem.id).where(TkItem.company_id == user.company_id, TkItem.product_id == pid)
    return {"exists": db.scalar(stmt.with_for_update() if lock else stmt) is not None}


@router.get("/tk-collection/check")
def check(product_id: PID, db: DB, user: Plugin):
    return duplicate(db, user, product_id)


class Picture(BaseModel):
    url: str = Field(max_length=4096)
    label: str = Field(default="", max_length=255)

    @field_validator("url")
    @classmethod
    def validate_source(cls, value):
        if not re.fullmatch(r"https://(?:[a-zA-Z0-9-]+[.])+(?:ibyteimg|tiktokcdn)[.]com/[^\s#]+", value):
            raise ValueError("不支持的 TK 图片地址")
        return value


class Capture(BaseModel):
    product_id: PID
    title: str = Field(min_length=1, max_length=5000)
    gallery: list[Picture] = Field(min_length=1, max_length=100)
    sku: list[Picture] = Field(min_length=1, max_length=100)


@router.post("/tk-collection/items")
def capture(body: Capture, db: DB, user: Plugin):
    title = body.title.strip()
    if not title:
        raise HTTPException(400, "未读取到商品标题")
    prior = duplicate(db, user, body.product_id)
    if prior["exists"]:
        return prior
    pictures = []
    for kind, group in (("gallery", body.gallery), ("sku", body.sku)):
        seen = set()
        for pic in group:
            if pic.url not in seen:
                pictures.append(TkPicture(source_url=pic.url, kind=kind, position=len(seen), label=pic.label))
                seen.add(pic.url)
                if kind == "gallery" and len(seen) == MAX_GALLERY:
                    break
    ensure(db, user, True)
    prior = duplicate(db, user, body.product_id, True)
    if prior["exists"]:
        return prior
    item = TkItem(company_id=user.company_id, owner_id=user.id, product_id=body.product_id,
                  original_title=title, title=title)
    db.add(item)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        prior = duplicate(db, user, body.product_id, True)
        if prior["exists"]:
            return prior
        raise
    for pic in pictures:
        pic.item_id = item.id
    db.add_all(pictures)
    result = {"id": item.id, "exists": False,
              **{kind: sum(p.kind == kind for p in pictures) for kind in ("gallery", "sku")}}
    db.commit()
    return result


def scoped(user):
    stmt = select(TkItem).where(TkItem.company_id == user.company_id, ~TkItem.product_id.startswith(DELETED_PREFIX))
    return stmt if user.role == Role.COMPANY_ADMIN else stmt.where(TkItem.owner_id == user.id)


def get_item(db, user, item_id, lock=False):
    stmt = scoped(user).where(TkItem.id == item_id)
    item = db.scalar(stmt.with_for_update() if lock else stmt)
    if not item:
        raise HTTPException(404, "采集记录不存在")
    return item


def images(db, company_id, ids):
    return db.execute(select(TkPicture, ImageFile).outerjoin(ImageFile, ImageFile.id == TkPicture.file_id)
        .where(TkPicture.item_id.in_(ids), or_(TkPicture.file_id.is_(None), ImageFile.company_id == company_id),
               TkPicture.position.is_not(None)).order_by(TkPicture.position, TkPicture.id)).all()


def views(db, items):
    if not items:
        return []
    owners = dict(db.execute(select(User.id, User.name).where(
        User.company_id == items[0].company_id, User.id.in_({i.owner_id for i in items}))).all())
    result = {}
    for i in items:
        result[i.id] = dict(id=i.id, product_id=i.product_id, title=i.title, original_title=i.original_title,
            url=f"https://www.tiktok.com/view/product/{i.product_id}", owner=owners.get(i.owner_id, "历史账号"),
            created_at=i.created_at.replace(tzinfo=timezone.utc), version=i.version, draft_id=i.draft_id,
            template_id=i.template_id, moving=bool(i.move_by), move_error=i.move_error,
            completed=0, gallery=[], sku=[])
    for pic, image in images(db, items[0].company_id, list(result)):
        row = result[pic.item_id]
        if pic.kind == "gallery" and pic.position >= MAX_GALLERY:
            continue
        row["completed"] += int(image is not None)
        row[pic.kind].append(dict(id=pic.id, url=image.url if image else pic.source_url, label=pic.label))
    return list(result.values())


@router.get("/tk-collection/items")
def listing(db: DB, user: Operator, q: str = "", status: Literal["all", "pending", "ready", "converted"] = "all",
            owner: str = "", owner_id: PositiveInt | None = None, template_id: PositiveInt | None = None,
            start: int | None = Query(None, ge=0, le=253402300799000),
            end: int | None = Query(None, ge=0, le=253402300799000), page: int = Query(1, ge=1),
            page_size: int = Query(20, ge=1, le=1000)):
    stmt = scoped(user)
    owners = []
    if user.role == Role.COMPANY_ADMIN:
        ids = stmt.with_only_columns(TkItem.owner_id).distinct()
        owners = [{"id": uid, "name": name} for uid, name in db.execute(
            select(User.id, User.name).where(User.company_id == user.company_id, User.id.in_(ids))
            .order_by(User.name, User.id))]
    if q.strip():
        stmt = stmt.where(or_(TkItem.product_id == q.strip(), TkItem.title.contains(q.strip(), autoescape=True),
                              TkItem.original_title.contains(q.strip(), autoescape=True)))
    if owner_id is not None:
        stmt = stmt.where(TkItem.owner_id == owner_id)
    elif owner.strip():
        stmt = stmt.join(User, User.id == TkItem.owner_id).where(User.name.contains(owner.strip(), autoescape=True))
    if start is not None:
        stmt = stmt.where(TkItem.created_at >= datetime.utcfromtimestamp(start / 1000))
    if end is not None:
        stmt = stmt.where(TkItem.created_at < datetime.utcfromtimestamp(end / 1000))
    pending_filter = TkItem.template_id.is_(None) & TkItem.draft_id.is_(None)
    ready_filter = TkItem.template_id.is_not(None) & TkItem.draft_id.is_(None)
    converted_filter = TkItem.draft_id.is_not(None)
    if status in ("ready", "converted") and template_id is not None:
        ready_filter &= TkItem.template_id == template_id
        converted_filter &= TkItem.template_id == template_id
    counts = db.execute(stmt.with_only_columns(
        func.count(TkItem.id).label("all"), func.count(case((pending_filter, 1))).label("pending"),
        func.count(case((ready_filter, 1))).label("ready"), func.count(case((converted_filter, 1))).label("converted"),
        func.count(TkItem.move_by).label("moving"))).one()._asdict()
    if status != "all":
        stmt = stmt.where({"pending": pending_filter, "ready": ready_filter, "converted": converted_filter}[status])
    total = counts[status]
    rows = db.scalars(stmt.order_by(TkItem.id.desc()).offset((page-1)*page_size).limit(page_size)).all()
    return {"total": total, "counts": counts, "items": views(db, rows), "owners": owners}


@router.get("/tk-collection/items/{item_id}")
def detail(item_id: int, db: DB, user: Operator):
    return views(db, [get_item(db, user, item_id)])[0]


class Edit(BaseModel):
    version: PositiveInt
    title: str = Field(min_length=1, max_length=5000)
    gallery: list[PositiveInt] = Field(min_length=1, max_length=100)
    sku: list[PositiveInt] = Field(min_length=1, max_length=100)


def pending(db, user, item_id, version):
    ensure(db, user, True)
    item = get_item(db, user, item_id, True)
    if item.move_by or item.draft_id or item.version != version:
        raise HTTPException(409, "记录已移入草稿或已更改，请刷新")
    return item


@router.patch("/tk-collection/items/{item_id}")
def edit(item_id: int, body: Edit, db: DB, user: Operator):
    item = pending(db, user, item_id, body.version)
    if not body.title.strip():
        raise HTTPException(400, "标题不能为空")
    current = images(db, user.company_id, [item.id])
    for kind, ids in (("gallery", body.gallery), ("sku", body.sku)):
        allowed = {p.id: p for p, _ in current if p.kind == kind}
        if len(set(ids)) != len(ids) or not set(ids) <= allowed.keys():
            raise HTTPException(400, "图片重复或不属于该分组")
        if kind == "gallery":
            ids = ids[:MAX_GALLERY]
        for pic in allowed.values():
            pic.position = ids.index(pic.id) if pic.id in ids else None
    item.move_error = None
    item.title = body.title.strip()
    item.version += 1
    db.commit()
    return {"ok": True}


class Selection(BaseModel):
    id: PositiveInt
    version: PositiveInt


class Batch(BaseModel):
    items: list[Selection] = Field(min_length=1, max_length=1000)


class SetTemplate(Batch):
    template_id: PositiveInt


def selected_items(db, user, body):
    ensure(db, user, True)
    versions = {row.id: row.version for row in body.items}
    rows = db.scalars(scoped(user).where(TkItem.id.in_(versions)).with_for_update()).all()
    if len(rows) != len(versions):
        raise HTTPException(404, "采集记录不存在")
    if any(row.move_by for row in rows):
        raise HTTPException(409, "商品移入中，请稍后操作")
    if any(row.version != versions[row.id] for row in rows):
        raise HTTPException(409, "记录已移入草稿或已更改，请刷新")
    return rows


@router.post("/tk-collection/template")
def set_template(body: SetTemplate, db: DB, user: Operator):
    from .main import get_company_template

    rows = selected_items(db, user, body)
    if any(row.draft_id for row in rows):
        raise HTTPException(409, "已移入草稿的商品不能重新设置模板")
    template = get_company_template(db, user, body.template_id)
    for item in rows:
        item.move_error = None
        item.template_id = template.id
        item.version += 1
    db.commit()
    return {"ok": True}


@router.post("/tk-collection/delete")
def delete_items(body: Batch, db: DB, user: Operator):
    rows = selected_items(db, user, body)
    db.execute(delete(TkPicture).where(TkPicture.item_id.in_([row.id for row in rows])))
    for row in rows:
        if row.draft_id is None:
            db.delete(row)
        else:
            row.product_id = f"{DELETED_PREFIX}{row.id}"
            row.original_title = row.title = ""
            row.template_id = None
            row.version += 1
    db.commit()
    return {"ok": True}


def validate_move(item, gallery_count, sku_count):
    if not item.template_id:
        raise HTTPException(400, "请先设置产品模板")
    if not 25 <= len(item.title) <= 255:
        raise HTTPException(400, "请将标题调整至 25–255 字符")
    if not sku_count or not 1 <= gallery_count <= MAX_GALLERY:
        raise HTTPException(400, f"请保留 1–{MAX_GALLERY} 张展示图及至少一张 SKU 图")


@router.post("/tk-collection/convert", status_code=202)
def convert(body: Batch, db: DB, user: Operator):
    ensure(db, user, True)
    ids = {s.id for s in body.items}
    rows = {i.id: i for i in db.scalars(scoped(user).where(TkItem.id.in_(ids)).with_for_update())}
    groups = {key: {"gallery": 0, "sku": 0} for key in rows}
    sizes = select(TkPicture.item_id, TkPicture.kind, func.count()).where(
        TkPicture.item_id.in_(rows.keys()), TkPicture.position.is_not(None),
        or_(TkPicture.kind != "gallery", TkPicture.position < MAX_GALLERY)
    ).group_by(TkPicture.item_id, TkPicture.kind)
    for item_id, kind, count in db.execute(sizes):
        groups[item_id][kind] = count
    trim_ids = []
    results = []
    for selection in body.items:
        item = rows.get(selection.id)
        try:
            if not item or item.version != selection.version or item.draft_id or item.move_by:
                raise HTTPException(409, "记录不可用、已变更或已提交，请刷新")
            validate_move(item, groups[item.id]["gallery"], groups[item.id]["sku"])
            trim_ids.append(item.id)
            item.move_by = user.id
            item.move_due = datetime.utcnow()
            item.move_error = None
            item.version += 1
            results.append({"id": item.id, "queued": True})
        except HTTPException as exc:
            results.append({"id": selection.id, "error": exc.detail})
    # 旧采集项可能未经编辑就直接移入，沿用编辑时的移除方式。
    if trim_ids:
        db.execute(update(TkPicture).where(
            TkPicture.item_id.in_(trim_ids), TkPicture.kind == "gallery", TkPicture.position >= MAX_GALLERY
        ).values(position=None))
    db.commit()
    return {"items": results}
