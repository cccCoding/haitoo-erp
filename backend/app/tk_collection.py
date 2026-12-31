"""TK 商品采集。浏览器在移入草稿时直传图片，采集商品可独立导出或创建草稿。"""
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
import re
import random
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, PositiveInt, field_validator
from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import get_db
from .image_files import create_material, digest, export_image_mappings
from .schemas import (RandomExportSummary, TiktokRandomExport, ShopeeRandomExport,
                      TiktokCollectionExportInput, ShopeeCollectionExportInput)
from .tk_upload import presign_picture, register_verified, verify_upload
from .models import (Company, ImageFile, MaterialAsset, Role, TkRandomStrategy,
                     ProductDraft, TkCaptureBatch, TkCollectionLog, TkGrant, TkItem, TkPicture, User)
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


def views(db, items, *, full=False):
    if not items:
        return []
    owners = dict(db.execute(select(User.id, User.name).where(
        User.company_id == items[0].company_id, User.id.in_({i.owner_id for i in items}))).all())
    result = {}
    for i in items:
        result[i.id] = dict(id=i.id, product_id=i.product_id, title=i.title, original_title=i.original_title,
            url=f"https://www.tiktok.com/view/product/{i.product_id}", owner=owners.get(i.owner_id, "历史账号"),
            created_at=i.created_at.replace(tzinfo=timezone.utc), version=i.version, draft_id=i.draft_id,
            template_id=i.template_id,
            completed=0, gallery=[], sku=[], prepared=bool(i.prepared), temporary_skus=bool((i.prepared or {}).get("temporary_skus")))
        if full and i.prepared:
            result[i.id].update(description=i.prepared["description"], size_chart_url=i.prepared["size_chart_url"],
                                **i.prepared["template"])
    skus = {i.id: (i.prepared or {}).get("skus", {}) for i in items}
    for pic, image in images(db, items[0].company_id, list(result)):
        row = result[pic.item_id]
        if pic.kind == "gallery" and pic.position >= MAX_GALLERY:
            continue
        row["completed"] += int(image is not None)
        row[pic.kind].append(dict(id=pic.id, url=image.url if image else pic.source_url, label=pic.label,
                                  stored=bool(image), sku=skus[pic.item_id].get(str(pic.id))))
    return list(result.values())


@router.get("/tk-collection/items")
def listing(db: DB, user: Operator, q: str = "", status: Literal["all", "pending", "ready", "converted"] = "all",
            linked: bool | None = None, owner: str = "", owner_id: PositiveInt | None = None, template_id: PositiveInt | None = None,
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
    if linked is not None:
        stmt = stmt.where(TkItem.draft_id.is_not(None) if linked else TkItem.draft_id.is_(None))
    pending_filter = TkItem.template_id.is_(None)
    ready_filter = TkItem.template_id.is_not(None)
    converted_filter = TkItem.draft_id.is_not(None)
    if status in ("ready", "converted") and template_id is not None:
        ready_filter &= TkItem.template_id == template_id
        converted_filter &= TkItem.template_id == template_id
    counts = db.execute(stmt.with_only_columns(
        func.count(TkItem.id).label("all"), func.count(case((pending_filter, 1))).label("pending"),
        func.count(case((ready_filter, 1))).label("ready"), func.count(case((converted_filter, 1))).label("converted"))).one()._asdict()
    if status != "all":
        stmt = stmt.where({"pending": pending_filter, "ready": ready_filter, "converted": converted_filter}[status])
    total = counts[status]
    rows = db.scalars(stmt.order_by(TkItem.id.desc()).offset((page-1)*page_size).limit(page_size)).all()
    return {"total": total, "counts": counts, "items": views(db, rows), "owners": owners}


@router.get("/tk-collection/items/{item_id}")
def detail(item_id: int, db: DB, user: Operator):
    return views(db, [get_item(db, user, item_id)], full=True)[0]


class Edit(BaseModel):
    description: str | None = Field(default=None, max_length=50000)
    version: PositiveInt
    title: str = Field(min_length=1, max_length=5000)
    gallery: list[PositiveInt] = Field(min_length=1, max_length=100)
    sku: list[PositiveInt] = Field(min_length=1, max_length=100)


def pending(db, user, item_id, version):
    ensure(db, user, True)
    item = get_item(db, user, item_id, True)
    if item.version != version:
        raise HTTPException(409, "记录已更改，请刷新")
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
    if item.prepared:
        skus = item.prepared["skus"]
        item.prepared = {**item.prepared, "skus": {str(i): skus[str(i)] for i in body.sku if str(i) in skus},
                         "description": body.description.strip() if body.description is not None else item.prepared["description"]}
    item.title = body.title.strip()
    item.version += 1
    db.commit()
    return {"ok": True}


class Selection(BaseModel):
    id: PositiveInt
    version: PositiveInt


class Batch(BaseModel):
    items: list[Selection] = Field(min_length=1, max_length=1000)


def selected_items(db, user, body):
    ensure(db, user, True)
    versions = {row.id: row.version for row in body.items}
    rows = db.scalars(scoped(user).where(TkItem.id.in_(versions)).with_for_update()).all()
    if len(rows) != len(versions):
        raise HTTPException(404, "采集记录不存在")
    if any(row.version != versions[row.id] for row in rows):
        raise HTTPException(409, "记录已更改，请刷新")
    return rows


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
            row.prepared = None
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


class Prepare(Selection):
    template_id: PositiveInt


def preparation(db, user, body, lock):
    from .main import get_company_template, validate_material_sku_source
    item = pending(db, user, body.id, body.version) if lock else get_item(db, user, body.id)
    if item.version != body.version:
        raise HTTPException(409, "商品已变更，请刷新")
    template = get_company_template(db, user, body.template_id)
    owner = db.get(User, item.owner_id)
    if not owner or owner.company_id != user.company_id:
        raise HTTPException(400, "采集人不属于当前公司")
    if owner.user_code and (lock or (item.prepared or {}).get("temporary_skus")):
        validate_material_sku_source(template, owner)
    return item, owner, template


@router.post("/tk-collection/prepare")
def plan(body: Prepare, db: DB, user: Operator):
    item, _, _ = preparation(db, user, body, False)
    if item.draft_id or not item.prepared or item.template_id != body.template_id:
        raise HTTPException(409, "请刷新后选择已设置模板且未移入草稿的商品")
    row = views(db, [item])[0]
    validate_move(item, len(row["gallery"]), len(row["sku"]))
    return row


class PhotoSelection(Selection):
    picture_id: PositiveInt

    @property
    def category(self):
        return f"tk:{self.id}:{self.version}:{self.picture_id}"


class Sign(PhotoSelection):
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    mime: Literal["image/jpeg", "image/png", "image/webp"]
    size: int = Field(gt=0, le=3145728)


class Finish(PhotoSelection):
    upload_token: str | None = None
    file_token: str | None = None


def upload_picture(db, user, body, lock=False):
    item = pending(db, user, body.id, body.version) if lock else get_item(db, user, body.id)
    pic = db.get(TkPicture, body.picture_id)
    if (item.version != body.version or item.draft_id or not (item.prepared or {}).get("temporary_skus")
            or not pic or not pic.source_url or pic.item_id != item.id
            or pic.file_id or pic.position is None or (pic.kind == "gallery" and pic.position >= MAX_GALLERY)):
        raise HTTPException(409, "图片已转存或已变更，请重试")
    return pic


@router.post("/tk-collection/presign")
def presign(body: Sign, db: DB, user: Operator):
    upload_picture(db, user, body)
    return presign_picture(db, user, body)


@router.post("/tk-collection/finish-image")
def finish_image(body: Finish, db: DB, user: Operator):
    if bool(body.file_token) == bool(body.upload_token):
        raise HTTPException(400, "需要一份有效图片授权")
    upload_picture(db, user, body)
    # 等待 R2 确认时释放数据库连接，落库前再次检查权限和版本。
    identity = SimpleNamespace(id=user.id, company_id=user.company_id)
    db.commit()
    verified = verify_upload(identity, body.upload_token, body.category) if body.upload_token else None
    pic = upload_picture(db, user, body, True)
    image = register_verified(db, user, verified, body)
    source_url = pic.source_url
    for row in db.scalars(select(TkPicture).where(TkPicture.item_id == body.id,
            TkPicture.position.is_not(None), TkPicture.file_id.is_(None), TkPicture.source_url == source_url)):
        # MySQL 的默认排序规则可能忽略大小写，但 CDN 地址的路径区分大小写。
        if row.source_url == source_url:
            row.file_id, row.source_url = image.id, None
    db.commit()
    return {"ok": True}


def finalize_skus(db, item, owner, template, rows):
    """先按组去重，再为保留的 SKU 图生成或复用编码，保留编辑过的模板快照。"""
    groups = {"gallery": {}, "sku": {}}
    for pic, image in rows:
        if not image or not image.sha256:
            raise HTTPException(400, "图片未完成转存")
        group = groups[pic.kind]
        if image.id in group:
            pic.position = None
        else:
            group[image.id] = (pic, image)
    variants = groups["sku"].values()
    assets = []
    for pic, image in variants:
        # 公司行锁串行转换，文件行锁与常规入库保持一致。公司内非空 SHA 唯一。
        db.scalar(select(ImageFile.id).where(ImageFile.id == image.id).with_for_update())
        asset = db.scalar(select(MaterialAsset).where(
            MaterialAsset.company_id == owner.company_id,
            MaterialAsset.template_id == template.id, MaterialAsset.image_file_id == image.id,
            func.length(func.trim(MaterialAsset.sku)) > 0
        ).order_by(MaterialAsset.created_at, MaterialAsset.id).limit(1).with_for_update())
        if not asset:
            result = create_material(db, image_file=image, template=template, owner=owner,
                request_key=f"tk:{item.id}:{pic.id}:{template.id}", force_create=True, source_type="tk_collection",
                name=f"TK {item.product_id} {pic.label}"[:180], commit=False)
            asset = db.get(MaterialAsset, result["asset_id"])
        asset.usage_status = "used"
        assets.append(asset)
    item.prepared = {**item.prepared, "temporary_skus": False,
                     "skus": {str(pic.id): asset.sku for (pic, _), asset in zip(variants, assets)}}
    db.flush()  # 后续查询草稿图片时排除内容重复的记录。


@router.post("/tk-collection/template")
def set_template(body: Prepare, db: DB, user: Operator):
    from .main import SKU_ALPHABET
    item, owner, template = preparation(db, user, body, True)
    pictures = []
    for pic, image in images(db, user.company_id, [item.id]):
        if pic.kind == "gallery" and pic.position >= MAX_GALLERY:
            pic.position = None
            continue
        if not image and not pic.source_url:
            raise HTTPException(400, "商品图片缺少链接，请重新采集")
        pictures.append(pic)
    if {p.kind for p in pictures} != {"gallery", "sku"}:
        raise HTTPException(400, "缺少展示图或 SKU 图")
    # 没有成员代码的历史采集人仍可在移入时复用现有素材。
    prefix = template.name.strip().upper() + (owner.user_code or "").strip().upper()
    skus = {}
    for pic in pictures:
        if pic.kind == "sku":
            for _ in range(10):
                sku = prefix + "".join(secrets.choice(SKU_ALPHABET) for _ in range(6))
                if sku not in skus.values():
                    skus[str(pic.id)] = sku
                    break
            else:
                raise HTTPException(503, "临时 SKU 生成失败，请重试")
    item.prepared = {
        "description": template.product_description or "",
        "size_chart_url": template.size_chart_url,
        "template": template_snapshot(template),
        "temporary_skus": True,
        "skus": skus,
    }
    item.template_id = template.id
    item.version += 1
    db.commit()
    return views(db, [item])[0]


def template_snapshot(template):
    return {key: getattr(template, key) for key in (
        "sku_specifications", "package_weight", "package_length", "package_width", "package_height")}


def prepared_product(item, row):
    snapshot = item.prepared
    if (not snapshot or not {"template", "description", "size_chart_url"}.issubset(snapshot)
            or not item.template_id or not row["gallery"] or not row["sku"]
            or any(not p["url"] for p in row["gallery"] + row["sku"]) or any(not p["sku"] for p in row["sku"])):
        raise HTTPException(400, f"商品 {item.product_id} 请先完成模板设置")
    return dict(company_id=item.company_id, created_by=item.owner_id, updated_by=item.owner_id,
        template_id=item.template_id, workflow_stage="pending", title=item.title,
        product_description=snapshot["description"], size_chart_url=snapshot["size_chart_url"],
        image_urls=[p["url"] for p in row["gallery"]],
        carousel_items=[dict(image_url=p["url"], source_type="tk_collection", sku=f"tk-{p['id']}",
                             task_id=None) for p in row["gallery"]],
        sku_items=[dict(image_url=p["url"], size=None, sku=p["sku"]) for p in row["sku"]])


def source_links(row):
    return {p["url"] for p in row["gallery"] + row["sku"] if not p["stored"]}


def export_collection(db, user, ids, versions):
    ensure(db, user)
    items = {i.id: i for i in db.scalars(scoped(user).where(TkItem.id.in_(ids)))}
    if set(ids) != set(items):
        raise HTTPException(404, "采集商品不存在或无权导出")
    rows = [items[i] for i in ids]
    if [i.version for i in rows] != versions:
        raise HTTPException(409, "采集商品已变更，请刷新后重新导出")
    products = [SimpleNamespace(id=item.id, original_image_urls=source_links(row), **prepared_product(item, row))
                for item, row in zip(rows, views(db, rows))]
    snapshot = rows[0].prepared["template"]
    if any(i.template_id != rows[0].template_id or i.prepared["template"] != snapshot for i in rows):
        raise HTTPException(400, "请选用同一模板及相同尺码和物流配置的商品，或重新设置模板")
    template = SimpleNamespace(**snapshot, product_description=None, size_chart_url=None)
    return products, template


@router.post("/tk-collection/convert")
def convert(body: Batch, db: DB, user: Operator):
    results = []
    for selection in body.items:
        try:
            item = pending(db, user, selection.id, selection.version)
            if item.draft_id:
                raise HTTPException(409, "已有关联草稿")
            if not item.prepared:
                raise HTTPException(400, "请先完成模板设置")
            pictures = images(db, user.company_id, [item.id])
            if any(not image for _, image in pictures):
                raise HTTPException(400, "图片未完成转存，请重试")
            from .main import get_company_template
            template = get_company_template(db, user, item.template_id)
            owner = db.get(User, item.owner_id)
            if not owner or owner.company_id != user.company_id:
                raise HTTPException(400, "采集人不属于当前公司")
            # 旧版快照已经包含正式 SKU，无需重新入库。
            if item.prepared.get("temporary_skus"):
                finalize_skus(db, item, owner, template, pictures)
            product = prepared_product(item, views(db, [item])[0])
            validate_move(item, len(product["image_urls"]), len(product["sku_items"]))
            draft = ProductDraft(**product)
            db.add(draft)
            db.flush()
            item.draft_id = draft.id
            item.version += 1
            result = {"id": item.id, "draft_id": draft.id}
            db.commit()
            results.append(result)
        except HTTPException as exc:
            db.rollback()
            results.append({"id": selection.id, "error": exc.detail})
    return {"items": results}


class CaptureLinks(BaseModel):
    text: str = Field(max_length=200000)


def batch_owner(user):
    return select(TkCaptureBatch).where(TkCaptureBatch.company_id == user.company_id,
                                        TkCaptureBatch.owner_id == user.id)


def capture_state(batch):
    # 浏览器意外退出时没有结束通知，过期批次仍可从历史记录重试。
    if batch.state in ("waiting", "running") and datetime.utcnow() - batch.updated_at > timedelta(minutes=5):
        return "interrupted"
    return batch.state


@router.post("/tk-collection/batches")
def create_batch(body: CaptureLinks, db: DB, user: Operator):
    links = {}
    for raw in body.text.split():
        url = re.split(r"[?#]", raw, 1)[0].rstrip("/")
        match = re.fullmatch(
            r"https://(?:(?:www\.)?tiktok\.com/view/product|"
            r"shop\.tiktok\.com/my/pdp(?:/(?!\.{1,2}/)[^/\\]+)?)/([1-9][0-9]{0,31})", url
        )
        if match:
            url = "https://www.tiktok.com/view/product/" + match[1]
        elif re.fullmatch(r"https://(?:v[tm]\.tiktok\.com|(?:www\.)?tiktok\.com/t)/[a-zA-Z0-9_-]{1,128}", url):
            url += "/"
        else:
            raise HTTPException(400, "不支持的商品链接：" + raw[:80])
        links[url] = {"url": url, "status": "pending"}
    if not 1 <= len(links) <= 500:
        raise HTTPException(400, "每批请输入 1 至 500 个商品链接")
    key = secrets.token_hex(16)
    db.add(TkCaptureBatch(id=key, company_id=user.company_id, owner_id=user.id, items=list(links.values())))
    db.commit()
    return {"id": key}


def current_run(batch):
    if batch.runs:
        return batch.runs[-1]
    # 首轮沿用批次编号和原始顺序，兼容升级前已在运行的插件。
    return {"id": batch.id, "mode": "initial", "indices": list(range(len(batch.items))),
            "offset": sum(item["status"] != "pending" for item in batch.items),
            "created_at": batch.created_at.replace(tzinfo=timezone.utc).isoformat()}


def prior_results(item):
    history = item.get("history", [])
    if item["status"] == "failed":
        return history + [{k: v for k, v in item.items() if k not in ("history", "url")}]
    return history


def batch_summary(batch):
    state = capture_state(batch)
    run = current_run(batch)
    queued = set(run["indices"][run["offset"]:]) if state in ("waiting", "running") else set()
    items = [{"url": item["url"], "status": "pending", "history": prior_results(item)} if i in queued else item
             for i, item in enumerate(batch.items)]
    return {"id": batch.id, "created_at": batch.created_at.replace(tzinfo=timezone.utc),
            "state": state, "reason": batch.reason, "items": items,
            "run_id": run["id"], "mode": run["mode"]}


@router.get("/tk-collection/batches")
def capture_history(db: DB, user: Operator, page: int = Query(1, ge=1)):
    stmt = batch_owner(user).order_by(TkCaptureBatch.created_at.desc(), TkCaptureBatch.id.desc())
    rows = db.scalars(stmt.offset((page - 1) * 5).limit(6)).all()
    return {"more": len(rows) > 5, "batches": [batch_summary(b) for b in rows[:5]]}


def locked_batch(db, user, key, state=None):
    # 重试使用新的执行编号，使旧插件的迟到回报无法写入当前轮次。
    match = TkCaptureBatch.id == key
    if state:
        match = or_(TkCaptureBatch.run_id == key, match & TkCaptureBatch.run_id.is_(None))
    batch = db.scalar(batch_owner(user).where(match).with_for_update())
    if not batch:
        raise HTTPException(404, "未找到批次，请确认插件与 ERP 绑定同一账号")
    if state and capture_state(batch) != state:
        raise HTTPException(409, "批次状态已变化，请刷新采集记录")
    return batch


class CaptureRetry(BaseModel):
    mode: Literal["failed", "pending"]
    url: str | None = Field(None, max_length=256)


@router.post("/tk-collection/batches/{key}/retry")
def retry_capture(key: str, body: CaptureRetry, db: DB, user: Operator):
    batch = locked_batch(db, user, key)
    state = capture_state(batch)
    if state in ("waiting", "running"):
        raise HTTPException(409, "该批次正在采集")
    indices = [i for i, item in enumerate(batch.items) if item["status"] == body.mode
               and (body.url is None or item["url"] == body.url)]
    if not indices:
        raise HTTPException(409, "没有符合条件的链接，请刷新采集记录")
    previous = {**current_run(batch), "state": state, "reason": batch.reason,
                "updated_at": batch.updated_at.replace(tzinfo=timezone.utc).isoformat()}
    run_id = secrets.token_hex(16)
    run = {"id": run_id, "mode": body.mode, "indices": indices, "offset": 0,
           "created_at": datetime.now(timezone.utc).isoformat()}
    batch.runs = (batch.runs or [])[:-1] + [previous, run]
    batch.run_id = run_id
    batch.state, batch.reason = "waiting", ""
    db.commit()
    return {"id": run_id}


@router.post("/tk-collection/batches/{key}/start")
def start_capture(key: str, db: DB, user: Plugin):
    batch = locked_batch(db, user, key, "waiting")
    batch.state = "running"
    urls = [batch.items[i]["url"] for i in current_run(batch)["indices"]]
    db.commit()
    return {"urls": urls}


class CaptureReport(BaseModel):
    index: int = Field(ge=0)
    status: Literal["saved", "skipped", "failed", "stopped"]
    error: str = Field("", max_length=300)
    product_id: PID | None = None


@router.post("/tk-collection/batches/{key}/report")
def report_capture(key: str, body: CaptureReport, db: DB, user: Plugin):
    batch = locked_batch(db, user, key, "running")
    run = current_run(batch)
    if body.index != run["offset"] or body.index >= len(run["indices"]):
        raise HTTPException(409, "该链接已处理")
    if body.status == "stopped":
        batch.state, batch.reason = "stopped", body.error
    else:
        index = run["indices"][body.index]
        items = batch.items.copy()
        item = items[index]
        items[index] = {"url": item["url"], **body.model_dump(exclude={"index"}),
                        "history": prior_results(item), "at": datetime.now(timezone.utc).isoformat(), "run_id": key}
        batch.items = items
        if batch.runs:
            batch.runs = batch.runs[:-1] + [{**run, "offset": body.index + 1}]
        if body.index + 1 == len(run["indices"]):
            batch.state = "stopped" if any(i["status"] == "pending" for i in items) else "done"
    db.commit()
    return {"ok": True}


@router.post("/tk-collection/batches/{key}/cancel")
def cancel_unclaimed(key: str, db: DB, user: Operator):
    batch = locked_batch(db, user, key, "waiting")
    batch.state, batch.reason = "stopped", "插件未启动"
    db.commit()
    return {"ok": True}


def random_requires_chart(db, user, query, settings=None):
    from .main import visible_tiktok_catalog
    from .tiktok_export import category_base_requirements, catalog_listing_options

    if not query.category_catalog_id:
        if query.category or query.category_id:
            raise HTTPException(400, "请选择类目库")
        return False
    catalog = visible_tiktok_catalog(db, user, query.category_catalog_id)
    if not catalog:
        raise HTTPException(404, "类目库不存在或无权使用")
    shopee = query.platform == "shopee"
    types = {"shopee_basic"} if shopee else {"tiktok_local", "tiktok_cross_border"}
    if catalog.template_type not in types:
        raise HTTPException(400, "类目库与导出平台不匹配")
    options = catalog_listing_options(catalog)
    if settings is not None and shopee:
        channels = {item["field"] for item in options["shipping_channels"]}
        if not set(settings.shipping_channels) <= channels:
            raise HTTPException(400, "物流渠道已失效，请重新选择")
    if shopee:
        if query.category_id and not any(c["id"] == query.category_id for c in options["categories"]):
            raise HTTPException(400, "Shopee 类目不存在，请重新选择")
        return False
    if not query.category:
        return False
    try:
        if settings is not None:
            from .tiktok_export import validate_attributes, resolve_shipping_insurance
            validate_attributes(query.category, settings.attributes, options)
            resolve_shipping_insurance(settings.shipping_insurance, options.get("shipping_insurance_options", []))
        return category_base_requirements(query.category, options).get("size_chart") == "Mandatory"
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def random_candidates(db, user, query):
    """每条可用链接独立参与抽样，重名仅在生成表格时处理。"""
    from .main import get_company_template, export_title, export_product_fields
    from .shopee_export import variant_sizes, validate_variants
    from .ai_image_storage import is_pending_url

    template = get_company_template(db, user, query.template_id)
    snapshot = template_snapshot(template)
    shopee = query.platform == "shopee"
    requires_chart = random_requires_chart(db, user, query)
    sizes = variant_sizes(template) if shopee else []
    dimensions = [template.package_weight]
    if not shopee:
        dimensions.extend([template.package_length, template.package_width, template.package_height])
    valid_logistics = all(value and value > 0 for value in dimensions)
    # 采集导出仅使用采集时保存的描述和尺码图。
    fallback = SimpleNamespace(product_description=None, size_chart_url=None)
    excluded = dict(template_mismatch=0, unprepared=0, invalid_title=0, invalid_product=0,
                    missing_chart=0, invalid_logistics=0)
    candidates = []
    stmt = scoped(user).where(TkItem.template_id == template.id).order_by(TkItem.id)
    last_id = 0
    while items := db.scalars(stmt.where(TkItem.id > last_id).limit(400)).all():
        last_id = items[-1].id
        eligible = []
        for item, row in zip(items, views(db, items)):
            try:
                product = prepared_product(item, row)
            except HTTPException:
                excluded["unprepared"] += 1
                continue
            if item.prepared["template"] != snapshot:
                excluded["template_mismatch"] += 1
                continue
            if not valid_logistics:
                excluded["invalid_logistics"] += 1
                continue
            draft = SimpleNamespace(id=item.id, **product)
            try:
                export_title(draft, shopee=shopee)
            except HTTPException:
                excluded["invalid_title"] += 1
                continue
            if requires_chart and not (draft.size_chart_url or "").strip():
                excluded["missing_chart"] += 1
                continue
            try:
                _, gallery, skus, chart = export_product_fields(
                    draft, fallback, shopee=shopee, requires_chart=requires_chart)
                if shopee:
                    validate_variants(item.id, [{"sku": sku} for sku in skus.values()], sizes)
            except (HTTPException, ValueError):
                excluded["invalid_product"] += 1
                continue
            urls = set(gallery).union(skus) - source_links(row)
            if chart:
                urls.add(chart)
            eligible.append((item.id, item.version, urls))

        urls = {url for *_, links in eligible for url in links if not is_pending_url(url)}
        mapped = export_image_mappings(db, user.company_id, list(urls))
        for item_id, version, links in eligible:
            if not links.issubset(mapped):
                excluded["unprepared"] += 1
                continue
            candidates.append((item_id, version))
    return candidates, excluded


@router.post("/tk-collection/random-export/summary")
def random_summary(body: RandomExportSummary, db: DB, user: Operator):
    candidates, excluded = random_candidates(db, user, body)
    return dict(total=len(candidates) + sum(excluded.values()), available=len(candidates),
                max_count=100, excluded=excluded)


def random_payload(db, user, body, platform, model):
    data = body.model_dump(exclude={"count", "template_id"})
    query = RandomExportSummary(template_id=body.template_id, platform=platform,
                                category_catalog_id=body.category_catalog_id,
                                category=data.get("category"), category_id=data.get("category_id"))
    candidates, _ = random_candidates(db, user, query)
    if len(candidates) < body.count:
        raise HTTPException(409, f"当前仅有 {len(candidates)} 条可用商品，请调整抽取数量")
    ids, versions = zip(*random.sample(candidates, body.count))
    return model(draft_ids=ids, collection_versions=versions, **data)


class StrategyInput(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    name: str = Field(min_length=1, max_length=100)
    settings: TiktokRandomExport | ShopeeRandomExport


def personal_strategies(user):
    return select(TkRandomStrategy).where(
        TkRandomStrategy.company_id == user.company_id, TkRandomStrategy.owner_id == user.id)


def personal_strategy(db, user, strategy_id):
    row = db.scalar(personal_strategies(user).where(TkRandomStrategy.id == strategy_id))
    if not row:
        raise HTTPException(404, "策略不存在，请刷新列表")
    return row


def strategy_result(row):
    return dict(id=row.id, name=row.name, settings=row.settings)


strategy_path = "/tk-collection/random-export/strategies"


@router.get(strategy_path)
def list_random_strategies(db: DB, user: Operator):
    rows = db.scalars(personal_strategies(user).order_by(TkRandomStrategy.id.desc()))
    return [strategy_result(row) for row in rows]


@router.post(strategy_path)
def create_random_strategy(body: StrategyInput, db: DB, user: Operator):
    row = TkRandomStrategy(company_id=user.company_id, owner_id=user.id)
    return save_random_strategy(db, user, row, body)


@router.put(strategy_path + "/{strategy_id}")
def update_random_strategy(strategy_id: PositiveInt, body: StrategyInput, db: DB, user: Operator):
    return save_random_strategy(db, user, personal_strategy(db, user, strategy_id), body)


def save_random_strategy(db, user, row, body):
    from .main import get_company_template

    settings = body.settings
    get_company_template(db, user, settings.template_id)
    platform = "tiktok" if isinstance(settings, TiktokRandomExport) else "shopee"
    data = settings.model_dump()
    random_requires_chart(db, user, RandomExportSummary(platform=platform, **data), settings)
    row.name, row.settings = body.name, data
    db.add(row)
    db.commit()
    return strategy_result(row)


@router.delete(strategy_path + "/{strategy_id}")
def delete_random_strategy(strategy_id: PositiveInt, db: DB, user: Operator):
    db.delete(personal_strategy(db, user, strategy_id))
    db.commit()
    return {"ok": True}


@router.post(strategy_path + "/{strategy_id}/generate")
def generate_random_strategy(strategy_id: PositiveInt, db: DB, user: Operator):
    from .main import generate_tiktok_export, generate_shopee_export

    row = personal_strategy(db, user, strategy_id)
    if "category" in row.settings:
        body = TiktokRandomExport.model_validate(row.settings)
        payload = random_payload(db, user, body, "tiktok", TiktokCollectionExportInput)
        return generate_tiktok_export(payload, user, db, random_selection=True)
    body = ShopeeRandomExport.model_validate(row.settings)
    payload = random_payload(db, user, body, "shopee", ShopeeCollectionExportInput)
    return generate_shopee_export(payload, user, db, random_selection=True)
