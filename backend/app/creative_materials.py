"""Company folders and image placements in creative resources."""

from collections import Counter
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, PositiveInt, StringConstraints, Field, model_validator
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from .database import get_db
from .image_download import MAX_IMAGE_BYTES
from .image_files import finish_upload
from .models import Company, CreativeMaterialFolder, CreativeMaterialImage, ImageFile, Role, User
from .print_fit import REFERENCE_LIBRARIES
from .security import require_roles
from .supply_common import lock_company, timestamp

router = APIRouter(prefix="/creative-materials")
FolderName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
ImageName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
ImageDigest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
CREATIVE_EMPLOYEE_ROLES = (Role.MEMBER, Role.TEAM_LEADER, Role.DESIGNER, Role.DESIGN_LEADER)
MaterialRoles = require_roles(Role.COMPANY_ADMIN, *CREATIVE_EMPLOYEE_ROLES)
MAX_IMAGE_PAGE_SIZE = 1000
CreativeLibrary = Literal["materials", "models", "backgrounds", "poses"]


def print_fit_reference_snapshot(db, company_id, second_stage):
    selections = [(library, label, identity) for field, library, label in REFERENCE_LIBRARIES
                  if (identity := getattr(second_stage, field)) is not None]
    rows = db.execute(
        select(CreativeMaterialImage.id, CreativeMaterialImage.name, CreativeMaterialImage.image_file_id,
               ImageFile.url, CreativeMaterialFolder.library)
        .select_from(CreativeMaterialImage)
        .join(CreativeMaterialFolder, and_(CreativeMaterialFolder.id == CreativeMaterialImage.folder_id,
                                          CreativeMaterialFolder.company_id == company_id,
                                          CreativeMaterialFolder.depth == 2))
        .join(ImageFile, and_(ImageFile.id == CreativeMaterialImage.image_file_id, ImageFile.company_id == company_id))
        .where(CreativeMaterialImage.company_id == company_id,
               CreativeMaterialImage.id.in_([identity for _, _, identity in selections]))
    )
    images = {(row.library, row.id): row for row in rows}
    references = []
    style_references = {}
    for library, label, identity in selections:
        row = images.get((library, identity))
        if not row or not row.url:
            raise HTTPException(400, f"所选{label}参考图已不可用，请重新选择")
        references.append({"library": library, "id": identity, "name": row.name, "url": row.url})
        style_references[library] = (row.image_file_id, row.name)
    return {"prompt": second_stage.prompt, "references": references}, style_references


def library_depth(library: CreativeLibrary) -> int:
    return 3 if library == "materials" else 2


class FolderCreate(BaseModel):
    name: FolderName
    parent_id: PositiveInt | None = None


class FolderUpdate(BaseModel):
    name: FolderName | None = None
    parent_id: PositiveInt | None = None

    @model_validator(mode="after")
    def validate_updates(self) -> Self:
        if not self.model_fields_set or ("name" in self.model_fields_set and self.name is None):
            raise ValueError("请提供目录名称或目标上级目录")
        return self


class ImageUpload(BaseModel):
    name: ImageName
    upload_token: str | None = None
    file_token: str | None = None


class ImageImport(ImageUpload):
    folder_id: PositiveInt


class MultiImageImport(ImageUpload):
    folder_ids: list[PositiveInt] = Field(min_length=1)


class ImageDuplicateCheck(BaseModel):
    folder_id: PositiveInt
    sha256s: list[ImageDigest] = Field(min_length=1, max_length=200)


class ImageSelection(BaseModel):
    image_ids: list[PositiveInt] = Field(min_length=1, max_length=MAX_IMAGE_PAGE_SIZE)


class ImageMove(ImageSelection):
    folder_id: PositiveInt


class ImageCopy(ImageMove):
    source_folder_id: PositiveInt


def company_employee(user: User = Depends(MaterialRoles), db: Session = Depends(get_db)) -> User:
    company = db.get(Company, user.company_id) if user.company_id is not None else None
    if company is None or not company.is_active:
        raise HTTPException(403, "公司已停用或不存在")
    return user


def company_admin(user: User = Depends(company_employee)) -> User:
    if user.role != Role.COMPANY_ADMIN:
        raise HTTPException(403, "仅公司管理员可执行此操作")
    return user


def require_creative_manager(user: User) -> None:
    if not user.is_active or not (user.role == Role.COMPANY_ADMIN or (
            user.role in CREATIVE_EMPLOYEE_ROLES and user.creative_admin)):
        raise HTTPException(403, "当前账号没有创作管理权限")


class CreativeManagementGrant(BaseModel):
    enabled: bool


@router.post("/grants/{member_id}")
def grant_creative_management(member_id: int, payload: CreativeManagementGrant,
                              user: User = Depends(company_admin), db: Session = Depends(get_db)):
    company_id = user.company_id
    lock_company(db, company_id)
    member = db.scalar(select(User).where(User.id == member_id, User.company_id == company_id).with_for_update())
    if member is None:
        raise HTTPException(404, "成员不存在")
    if member.role not in CREATIVE_EMPLOYEE_ROLES:
        raise HTTPException(400, "只能向本公司的运营或美工员工分配创作管理权限")
    member.creative_admin = payload.enabled
    db.commit()
    return {"id": member_id, "creative_admin": payload.enabled}


def get_folder(db: Session, company_id: int, folder_id: int, *,
               library: CreativeLibrary = "materials", leaf: bool = False) -> CreativeMaterialFolder:
    folder = db.scalar(select(CreativeMaterialFolder).where(
        CreativeMaterialFolder.company_id == company_id, CreativeMaterialFolder.library == library,
        CreativeMaterialFolder.id == folder_id))
    if folder is None:
        raise HTTPException(404, "目录不存在")
    if leaf and folder.depth != library_depth(library):
        raise HTTPException(422, "请选择三级目录" if library == "materials" else "请选择二级目录")
    return folder


def check_folder_name(db: Session, folder: CreativeMaterialFolder):
    siblings = select(CreativeMaterialFolder.id, CreativeMaterialFolder.name).where(
        CreativeMaterialFolder.company_id == folder.company_id,
        CreativeMaterialFolder.library == folder.library,
        CreativeMaterialFolder.parent_id == folder.parent_id)
    if any(identity != folder.id and name.casefold() == folder.name.casefold()
           for identity, name in db.execute(siblings)):
        raise HTTPException(409, "该位置已有同名目录")


def folder_data(folder: CreativeMaterialFolder) -> dict:
    return {"id": folder.id, "parent_id": folder.parent_id, "depth": folder.depth, "name": folder.name}


@router.get("/folders")
def list_folders(user: User = Depends(company_employee), db: Session = Depends(get_db),
                 library: CreativeLibrary = "materials"):
    rows = db.execute(
        select(CreativeMaterialFolder, func.count(ImageFile.id))
        .outerjoin(CreativeMaterialImage, and_(CreativeMaterialImage.folder_id == CreativeMaterialFolder.id,
                                               CreativeMaterialImage.company_id == CreativeMaterialFolder.company_id))
        .outerjoin(ImageFile, and_(ImageFile.id == CreativeMaterialImage.image_file_id,
                                   ImageFile.company_id == CreativeMaterialImage.company_id))
        .where(CreativeMaterialFolder.company_id == user.company_id, CreativeMaterialFolder.library == library)
        .group_by(CreativeMaterialFolder)
        .order_by(CreativeMaterialFolder.id)
    ).all()
    counts = {folder.id: count for folder, count in rows}
    total_images = sum(counts.values())
    for folder, _ in sorted(rows, key=lambda row: row[0].depth, reverse=True):
        if folder.parent_id in counts:
            counts[folder.parent_id] += counts[folder.id]
    return {"items": [folder_data(folder) | {"image_count": counts[folder.id]} for folder, _ in rows],
            "total_images": total_images}


@router.post("/folders", status_code=201)
def create_folder(payload: FolderCreate, user: User = Depends(company_employee), db: Session = Depends(get_db),
                  library: CreativeLibrary = "materials"):
    company_id = user.company_id
    lock_company(db, company_id)
    require_creative_manager(user)
    parent = get_folder(db, company_id, payload.parent_id, library=library) if payload.parent_id is not None else None
    depth = parent.depth + 1 if parent else 1
    if depth > library_depth(library):
        raise HTTPException(422, "目录最多支持三级" if library == "materials" else "目录最多支持二级")
    folder = CreativeMaterialFolder(company_id=company_id, library=library, parent_id=payload.parent_id,
                                    depth=depth, name=payload.name)
    check_folder_name(db, folder)
    db.add(folder)
    db.flush()
    result = folder_data(folder)
    db.commit()
    return result


@router.patch("/folders/{folder_id}")
def update_folder(folder_id: int, payload: FolderUpdate, user: User = Depends(company_employee),
                  db: Session = Depends(get_db), library: CreativeLibrary = "materials"):
    company_id = user.company_id
    lock_company(db, company_id)
    require_creative_manager(user)
    folder = get_folder(db, company_id, folder_id, library=library)
    if "parent_id" in payload.model_fields_set:
        parent = get_folder(db, company_id, payload.parent_id, library=library) if payload.parent_id is not None else None
        if (parent.depth + 1 if parent else 1) != folder.depth:
            raise HTTPException(422, "移动后必须保持目录原有层级")
        folder.parent_id = payload.parent_id
    if payload.name is not None:
        folder.name = payload.name
    check_folder_name(db, folder)
    result = folder_data(folder)
    db.commit()
    return result


@router.delete("/folders/{folder_id}")
def delete_folder(folder_id: int, user: User = Depends(company_employee), db: Session = Depends(get_db),
                  library: CreativeLibrary = "materials"):
    from .creative_tasks import folder_has_open_tasks

    company_id = user.company_id
    lock_company(db, company_id)
    require_creative_manager(user)
    folder = get_folder(db, company_id, folder_id, library=library)
    has_children = db.scalar(select(CreativeMaterialFolder.id).where(
        CreativeMaterialFolder.company_id == company_id, CreativeMaterialFolder.parent_id == folder_id).limit(1))
    has_images = db.scalar(select(CreativeMaterialImage.id).where(
        CreativeMaterialImage.company_id == company_id, CreativeMaterialImage.folder_id == folder_id).limit(1))
    if has_children or has_images:
        raise HTTPException(409, "只能删除空目录，请先整理子目录或图片")
    if library == "materials" and folder_has_open_tasks(db, company_id, folder_id):
        raise HTTPException(409, "该目录仍有关联的未完成创作任务，达标后可删除")
    db.delete(folder)
    db.commit()
    return {"deleted": True}


@router.get("/images")
def list_images(folder_id: PositiveInt, page: int = Query(1, ge=1, le=100_000),
                page_size: int = Query(48, ge=1, le=MAX_IMAGE_PAGE_SIZE),
                creator_id: Annotated[int | None, Query(ge=1)] = None,
                user: User = Depends(company_employee), db: Session = Depends(get_db),
                library: CreativeLibrary = "materials"):
    get_folder(db, user.company_id, folder_id, library=library, leaf=True)
    gallery = (select(CreativeMaterialImage, ImageFile.url, User.name)
               .select_from(CreativeMaterialImage)
               .join(ImageFile, and_(ImageFile.id == CreativeMaterialImage.image_file_id,
                                     ImageFile.company_id == CreativeMaterialImage.company_id))
               .outerjoin(User, and_(User.id == CreativeMaterialImage.created_by,
                                    User.company_id == CreativeMaterialImage.company_id))
               .where(CreativeMaterialImage.company_id == user.company_id, CreativeMaterialImage.folder_id == folder_id))
    creators = db.execute(gallery.with_only_columns(CreativeMaterialImage.created_by, User.name)
                          .distinct().order_by(User.name, CreativeMaterialImage.created_by)).all()
    creator_names = Counter(name for _, name in creators)
    if creator_id is not None:
        gallery = gallery.where(CreativeMaterialImage.created_by == creator_id)
    total = db.scalar(gallery.with_only_columns(func.count(CreativeMaterialImage.id)))
    query = gallery.order_by(CreativeMaterialImage.id.desc()).offset((page - 1) * page_size).limit(page_size)
    return {"total": total, "creators": [
        {"id": identity, "name": f"{name or '历史成员'} #{identity}" if not name or creator_names[name] > 1 else name}
        for identity, name in creators
    ], "items": [
        {"id": image.id, "name": image.name, "image_url": url, "created_by": image.created_by,
         "created_by_name": creator_name, "created_at": timestamp(image.created_at), "can_manage": can_manage_image(user, image)}
        for image, url, creator_name in db.execute(query)
    ]}


@router.post("/images/check-duplicates")
def check_image_duplicates(payload: ImageDuplicateCheck, user: User = Depends(company_employee),
                           db: Session = Depends(get_db), library: CreativeLibrary = "materials"):
    company_id = user.company_id
    get_folder(db, company_id, payload.folder_id, library=library, leaf=True)
    matches = db.scalars(select(ImageFile.sha256).join(
        CreativeMaterialImage, ImageFile.id == CreativeMaterialImage.image_file_id,
    ).where(ImageFile.company_id == company_id, CreativeMaterialImage.company_id == company_id,
            CreativeMaterialImage.folder_id == payload.folder_id, ImageFile.sha256.in_(set(payload.sha256s))))
    return {"duplicate_sha256s": list(matches)}


@router.post("/images")
def import_image(payload: ImageImport, user: User = Depends(company_employee), db: Session = Depends(get_db),
                 library: CreativeLibrary = "materials"):
    company_id, user_id = user.company_id, user.id
    get_folder(db, company_id, payload.folder_id, library=library, leaf=True)
    # 上传登记可能访问 R2 并提交事务。目录校验与归档在之后重新获取公司锁。
    image_file_id = finish_creative_upload(db, user, payload)
    lock_company(db, company_id)
    get_folder(db, company_id, payload.folder_id, library=library, leaf=True)
    result = place_imported_image(db, company_id, payload.folder_id, image_file_id, payload.name, user_id)
    db.commit()
    return result


def finish_creative_upload(db: Session, user: User, payload: ImageUpload) -> int:
    image_file = finish_upload(db, user, upload_token=payload.upload_token, file_token=payload.file_token, category="creative")
    if image_file.size_bytes <= 0 or image_file.size_bytes > MAX_IMAGE_BYTES or image_file.mime_type not in {
        "image/jpeg", "image/png", "image/webp",
    }:
        raise HTTPException(422, "仅支持 JPG、PNG、WebP，且单张不能超过 3MB")
    return image_file.id


def place_imported_image(db: Session, company_id: int, folder_id: int, image_file_id: int, name: str, user_id: int):
    existing = db.scalar(select(CreativeMaterialImage.id).where(
        CreativeMaterialImage.company_id == company_id, CreativeMaterialImage.folder_id == folder_id,
        CreativeMaterialImage.image_file_id == image_file_id))
    if existing is not None:
        return {"id": existing, "outcome": "duplicate"}
    image = CreativeMaterialImage(company_id=company_id, folder_id=folder_id,
                                  image_file_id=image_file_id, name=name, created_by=user_id)
    db.add(image)
    db.flush()
    return {"id": image.id, "outcome": "created"}


def available_import_folders(db: Session, company_id: int, folder_ids: list[int], library: CreativeLibrary) -> set[int]:
    return set(db.scalars(select(CreativeMaterialFolder.id).where(
        CreativeMaterialFolder.company_id == company_id, CreativeMaterialFolder.library == library,
        CreativeMaterialFolder.depth == library_depth(library),
        CreativeMaterialFolder.id.in_(folder_ids))))


@router.post("/images/import-to-folders")
def import_to_folders(payload: MultiImageImport, user: User = Depends(company_employee), db: Session = Depends(get_db),
                      library: CreativeLibrary = "materials"):
    company_id, user_id = user.company_id, user.id
    folder_ids = list(dict.fromkeys(payload.folder_ids))
    unavailable = {"outcome": "error", "error": "目标目录已不可用"}
    if not available_import_folders(db, company_id, folder_ids, library):
        return {"results": dict.fromkeys(folder_ids, unavailable)}
    image_file_id = finish_creative_upload(db, user, payload)
    lock_company(db, company_id)
    available = available_import_folders(db, company_id, folder_ids, library)
    results = {}
    for folder_id in folder_ids:
        results[folder_id] = (place_imported_image(db, company_id, folder_id, image_file_id, payload.name, user_id)
                              if folder_id in available else unavailable)
    db.commit()
    return {"results": results}


def can_manage_image(user: User, image: CreativeMaterialImage) -> bool:
    return user.role == Role.COMPANY_ADMIN or image.created_by == user.id


def selected_images(db: Session, user: User, image_ids: list[int], library: CreativeLibrary) -> list[CreativeMaterialImage]:
    ids = list(dict.fromkeys(image_ids))
    query = select(CreativeMaterialImage).join(CreativeMaterialFolder, and_(
        CreativeMaterialFolder.id == CreativeMaterialImage.folder_id,
        CreativeMaterialFolder.company_id == CreativeMaterialImage.company_id,
    )).where(CreativeMaterialImage.company_id == user.company_id, CreativeMaterialImage.id.in_(ids),
             CreativeMaterialFolder.library == library, CreativeMaterialFolder.depth == library_depth(library))
    images = {image.id: image for image in db.scalars(query)}
    if len(images) != len(ids):
        raise HTTPException(404, "部分图片已不存在")
    if any(not can_manage_image(user, image) for image in images.values()):
        raise HTTPException(403, "只能整理自己导入的图片")
    return [images[identity] for identity in ids]


def image_move_statuses(db: Session, company_id: int, folder_id: int, images: list[CreativeMaterialImage]):
    file_ids = {image.image_file_id for image in images if image.folder_id != folder_id}
    seen = set(db.scalars(select(CreativeMaterialImage.image_file_id).where(
        CreativeMaterialImage.company_id == company_id, CreativeMaterialImage.folder_id == folder_id,
        CreativeMaterialImage.image_file_id.in_(file_ids)))) if file_ids else set()
    statuses = {}
    for image in images:
        if image.folder_id == folder_id:
            statuses[image.id] = "already-there"
        elif image.image_file_id in seen:
            statuses[image.id] = "duplicate"
        else:
            statuses[image.id] = "movable"
            seen.add(image.image_file_id)
    return statuses


@router.post("/images/check-move")
def check_image_move(payload: ImageMove, user: User = Depends(company_employee), db: Session = Depends(get_db),
                     library: CreativeLibrary = "materials"):
    images = selected_images(db, user, payload.image_ids, library)
    get_folder(db, user.company_id, payload.folder_id, library=library, leaf=True)
    return {"statuses": image_move_statuses(db, user.company_id, payload.folder_id, images)}


@router.patch("/images")
def move_images(payload: ImageMove, user: User = Depends(company_employee), db: Session = Depends(get_db),
                library: CreativeLibrary = "materials"):
    lock_company(db, user.company_id)
    images = selected_images(db, user, payload.image_ids, library)
    get_folder(db, user.company_id, payload.folder_id, library=library, leaf=True)
    statuses = image_move_statuses(db, user.company_id, payload.folder_id, images)
    if "duplicate" in statuses.values():
        raise HTTPException(409, "移动的图片存在重复内容，请调整选择或目标目录")
    moving = [image for image in images if statuses[image.id] == "movable"]
    for image in moving:
        image.folder_id = payload.folder_id
    db.commit()
    return {"count": len(moving)}


@router.post("/images/copy")
def copy_images(payload: ImageCopy, user: User = Depends(company_employee), db: Session = Depends(get_db),
                library: CreativeLibrary = "materials"):
    if payload.source_folder_id == payload.folder_id:
        raise HTTPException(422, "请选择其他目录")
    company_id = user.company_id
    lock_company(db, company_id)
    images = selected_images(db, user, payload.image_ids, library)
    get_folder(db, company_id, payload.source_folder_id, library=library, leaf=True)
    if any(image.folder_id != payload.source_folder_id for image in images):
        raise HTTPException(409, "部分图片已移出原目录，请重新选择图片")
    get_folder(db, company_id, payload.folder_id, library=library, leaf=True)
    statuses = image_move_statuses(db, company_id, payload.folder_id, images)
    copies = [CreativeMaterialImage(company_id=company_id, folder_id=payload.folder_id,
                                     image_file_id=image.image_file_id, name=image.name, created_by=user.id)
              for image in images if statuses[image.id] == "movable"]
    db.add_all(copies)
    db.commit()
    return {"created": len(copies), "duplicate": len(images) - len(copies)}


@router.post("/images/batch-delete")
def delete_images(payload: ImageSelection, user: User = Depends(company_employee), db: Session = Depends(get_db),
                  library: CreativeLibrary = "materials"):
    lock_company(db, user.company_id)
    images = selected_images(db, user, payload.image_ids, library)
    for image in images:
        db.delete(image)
    db.commit()
    return {"count": len(images)}
