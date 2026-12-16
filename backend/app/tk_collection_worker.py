"""按商品领取任务，逐图保存进度，最后在同一事务内写入素材和草稿。"""
import asyncio
from datetime import datetime, timedelta
import logging

from fastapi import HTTPException
from sqlalchemy import func, select, update

from .database import SessionLocal
from .image_download import ImageDownloadError, download_image
from .image_files import create_material, register_bytes
from .models import ImageFile, MaterialAsset, TkItem, TkPicture, User
from .tk_collection import ensure, get_item, images, validate_move

logger = logging.getLogger(__name__)
LEASE = timedelta(minutes=5)


def claim(db):
    now = datetime.utcnow()
    item = db.scalar(select(TkItem).where(TkItem.move_due <= now, TkItem.draft_id.is_(None))
                     .order_by(TkItem.move_due, TkItem.id).limit(1).with_for_update(skip_locked=True))
    if not item:
        return None
    # 每次领取（包括超时接管）更新版本，旧进程无法覆盖新进度。
    item.version += 1
    item.move_due = now + LEASE
    job = item.id, item.version, item.move_by
    db.commit()
    return job


def guard(job):
    item_id, version, uid = job
    return update(TkItem).where(TkItem.id == item_id, TkItem.version == version,
                                TkItem.move_by == uid, TkItem.draft_id.is_(None))


def context(db, job, lock=False):
    from .main import get_company_template

    item_id, version, uid = job
    user = db.get(User, uid)
    if not user:
        raise HTTPException(403, "操作账号已失效")
    ensure(db, user, lock)
    item = get_item(db, user, item_id, lock)
    if item.version != version or item.move_by != uid or item.draft_id:
        raise HTTPException(409, "移入任务已变更")
    owner = db.get(User, item.owner_id)
    if not owner or owner.company_id != user.company_id:
        raise HTTPException(400, "采集人不属于当前公司")
    template = get_company_template(db, user, item.template_id)
    rows = images(db, user.company_id, [item.id])
    validate_move(item, sum(p.kind == "gallery" for p, _ in rows), sum(p.kind == "sku" for p, _ in rows))
    return item, owner, template, rows


def transfer(db, job):
    item, _, _, rows = context(db, job)
    company_id = item.company_id
    sources = {}
    for pic, image in rows:
        if not image:
            sources.setdefault(pic.source_url, []).append(pic.id)
    db.commit()
    for url, ids in sources.items():
        try:
            content = asyncio.run(download_image(url))
        except ImageDownloadError as exc:
            raise HTTPException(400, str(exc)) from exc
        image = register_bytes(db, company_id, content, release_before_storage=True)
        if db.execute(guard(job).values(move_due=datetime.utcnow() + LEASE)).rowcount != 1:
            raise HTTPException(409, "移入任务已变更")
        db.execute(update(TkPicture).where(TkPicture.item_id == job[0], TkPicture.id.in_(ids))
                   .values(file_id=image.id, source_url=None))
        db.commit()


def convert_one(db, job):
    from .main import build_product_library_draft

    item, owner, template, rows = context(db, job, lock=True)
    # 先写入外层事务，确保 SQLite 保存点和草稿创建一起回滚。
    if db.execute(guard(job).values(move_by=None, move_due=None)).rowcount != 1:
        raise HTTPException(409, "移入任务已变更")
    groups = {"gallery": {}, "sku": {}}
    for pic, image in rows:
        if not image or not image.sha256:
            raise HTTPException(400, "图片未完成转存")
        group = groups[pic.kind]
        if image.id in group:
            pic.position = None
        else:
            group[image.id] = (pic, image)
    gallery = groups["gallery"].values()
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
                request_key=f"tk:{item.id}:{pic.id}", force_create=True, source_type="tk_collection",
                name=f"TK {item.product_id} {pic.label}"[:180], commit=False)
            asset = db.get(MaterialAsset, result["asset_id"])
        asset.usage_status = "used"
        assets.append(asset)
    draft = build_product_library_draft(owner, template, assets, item.title, template.product_description)
    draft.image_urls = [image.url for _, image in gallery]
    draft.carousel_items = [dict(image_url=image.url, source_type="tk_collection",
                                 sku=f"tk-{pic.id}", task_id=None) for pic, image in gallery]
    db.add(draft)
    db.flush()
    item.draft_id = draft.id
    draft_id = draft.id
    db.commit()
    return draft_id


def process_next(session_factory=SessionLocal):
    with session_factory() as db:
        job = claim(db)
        if not job:
            return False
        try:
            transfer(db, job)
            convert_one(db, job)
        except Exception as exc:
            db.rollback()
            if isinstance(exc, HTTPException):
                error = str(exc.detail)
            else:
                logger.exception("TK 商品移入失败 item=%s", job[0])
                error = "移入失败，请稍后重试"
            db.execute(guard(job).values(move_by=None, move_due=None, move_error=error[:500]))
            db.commit()
        return True
