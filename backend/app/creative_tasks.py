"""Company assignments for SKU images created from a creative material folder."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, PositiveInt, StringConstraints
from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session, aliased

from .creative_materials import company_employee, get_folder, require_creative_manager
from .database import get_db
from .models import CreativeImageEvent, CreativeMaterialFolder, CreativeMaterialImage, CreativeTask, ImageFile, PodTask, User
from .supply_common import lock_company, timestamp

router = APIRouter(prefix="/creative-tasks")
CreativeTaskStatus = Literal["unclaimed", "in_progress", "completed"]


class CreativeTaskCreate(BaseModel):
    folder_id: PositiveInt
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    target_count: Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]


def folder_paths(db: Session, folder_ids: set[int]) -> dict[int, str]:
    if not folder_ids:
        return {}
    leaf = CreativeMaterialFolder
    branch = aliased(CreativeMaterialFolder)
    root = aliased(CreativeMaterialFolder)
    rows = db.execute(
        select(leaf.id, root.name, branch.name, leaf.name)
        .join(branch, and_(branch.id == leaf.parent_id, branch.company_id == leaf.company_id))
        .join(root, and_(root.id == branch.parent_id, root.company_id == leaf.company_id))
        .where(leaf.id.in_(folder_ids), leaf.depth == 3)
    )
    return {folder_id: " / ".join(names) for folder_id, *names in rows}


def adoption_counts_query(company_id: int):
    return (
        select(PodTask.creative_task_id, func.count(func.distinct(CreativeImageEvent.sku)).label("adopted_count"))
        .join(CreativeImageEvent, and_(CreativeImageEvent.company_id == PodTask.company_id,
                                      CreativeImageEvent.task_id == PodTask.id, CreativeImageEvent.kind == "adopt"))
        .where(PodTask.company_id == company_id, PodTask.task_type == "sku_image",
               PodTask.creative_task_id.is_not(None))
        .group_by(PodTask.creative_task_id)
    )


def progress_counts(db: Session, company_id: int, task_ids: set[int]) -> dict[int, int]:
    if not task_ids:
        return {}
    rows = db.execute(adoption_counts_query(company_id).where(PodTask.creative_task_id.in_(task_ids)))
    return dict(rows.all())


def task_option(task: CreativeTask, paths: dict[int, str]) -> dict:
    return {"id": task.id, "name": task.name or f"创作任务 #{task.id}",
            "folder_path": paths.get(task.folder_id, task.original_folder_path)}


def task_views(db: Session, user: User, tasks: list[CreativeTask]) -> list[dict]:
    company_id = user.company_id
    paths = folder_paths(db, {task.folder_id for task in tasks if task.folder_id is not None})
    counts = progress_counts(db, company_id, {task.id for task in tasks})
    member_ids = {identity for task in tasks for identity in (task.created_by, task.claimed_by) if identity is not None}
    names = dict(db.execute(select(User.id, User.name).where(
        User.company_id == company_id, User.id.in_(member_ids))).all()) if member_ids else {}
    views = []
    for task in tasks:
        adopted = counts.get(task.id, 0)
        status = "completed" if adopted >= task.target_count else "in_progress" if task.claimed_by is not None else "unclaimed"
        views.append(task_option(task, paths) | {
            "folder_id": task.folder_id,
            "target_count": task.target_count,
            "adopted_count": adopted,
            "status": status,
            "can_continue": status == "in_progress" and task.claimed_by == user.id and task.folder_id in paths,
            "created_by_name": names.get(task.created_by, "历史成员"),
            "claimed_by_name": names.get(task.claimed_by, "历史成员") if task.claimed_by is not None else None,
            "created_at": timestamp(task.created_at),
        })
    return views


def folder_has_open_tasks(db: Session, company_id: int, folder_id: int) -> bool:
    tasks = db.execute(select(CreativeTask.id, CreativeTask.target_count).where(
        CreativeTask.company_id == company_id, CreativeTask.folder_id == folder_id)).all()
    counts = progress_counts(db, company_id, {task.id for task in tasks})
    return any(counts.get(task.id, 0) < task.target_count for task in tasks)


@router.get("")
def list_creative_tasks(page: Annotated[int, Query(ge=1)] = 1,
                        page_size: Annotated[int, Query(ge=1, le=1000)] = 20,
                        claimant_id: Annotated[int | None, Query(ge=1)] = None,
                        status: CreativeTaskStatus | None = None,
                        user: User = Depends(company_employee), db: Session = Depends(get_db)):
    company_filter = CreativeTask.company_id == user.company_id
    query = select(CreativeTask).where(company_filter)
    if claimant_id is not None:
        query = query.where(CreativeTask.claimed_by == claimant_id)
    if status is not None:
        adoption = adoption_counts_query(user.company_id).subquery()
        completed = func.coalesce(adoption.c.adopted_count, 0) >= CreativeTask.target_count
        query = query.outerjoin(adoption, adoption.c.creative_task_id == CreativeTask.id)
        if status == "completed":
            query = query.where(completed)
        else:
            claimed = CreativeTask.claimed_by.is_not(None) if status == "in_progress" else CreativeTask.claimed_by.is_(None)
            query = query.where(~completed, claimed)
    total = db.scalar(query.with_only_columns(func.count(CreativeTask.id)))
    page = min(page, max(1, (total + page_size - 1) // page_size))
    tasks = db.scalars(query.order_by(CreativeTask.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    claimants = db.execute(
        select(CreativeTask.claimed_by, User.name)
        .outerjoin(User, and_(User.id == CreativeTask.claimed_by, User.company_id == CreativeTask.company_id))
        .where(company_filter, CreativeTask.claimed_by.is_not(None))
        .distinct().order_by(User.name, CreativeTask.claimed_by)
    )
    return {"items": task_views(db, user, tasks), "total": total, "page": page,
            "claimants": [{"id": identity, "name": name or f"历史成员 #{identity}"} for identity, name in claimants]}


@router.get("/options")
def creative_task_options(folder_id: Annotated[int | None, Query(ge=1)] = None,
                          user: User = Depends(company_employee), db: Session = Depends(get_db)):
    stmt = select(CreativeTask).where(CreativeTask.company_id == user.company_id).order_by(CreativeTask.id.desc())
    if folder_id is not None:
        stmt = stmt.where(CreativeTask.folder_id == folder_id, CreativeTask.claimed_by == user.id)
    tasks = db.scalars(stmt).all()
    if folder_id is not None:
        counts = progress_counts(db, user.company_id, {task.id for task in tasks})
        tasks = [task for task in tasks if counts.get(task.id, 0) < task.target_count]
    paths = folder_paths(db, {task.folder_id for task in tasks if task.folder_id is not None})
    return {"items": [task_option(task, paths) for task in tasks]}


@router.post("", status_code=201)
def create_creative_task(payload: CreativeTaskCreate, user: User = Depends(company_employee),
                         db: Session = Depends(get_db)):
    company_id = user.company_id
    lock_company(db, company_id)
    require_creative_manager(user)
    folder = get_folder(db, company_id, payload.folder_id, leaf=True)
    task = CreativeTask(company_id=company_id, folder_id=folder.id, name=payload.name, target_count=payload.target_count,
                        original_folder_path=folder_paths(db, {folder.id})[folder.id], created_by=user.id)
    db.add(task)
    db.flush()
    view = task_views(db, user, [task])[0]
    db.commit()
    return view


def company_task(db: Session, company_id: int, task_id: int) -> CreativeTask:
    task = db.scalar(select(CreativeTask).where(CreativeTask.id == task_id, CreativeTask.company_id == company_id))
    if task is None:
        raise HTTPException(404, "创作任务不存在")
    return task


@router.post("/{task_id}/claim")
def claim_creative_task(task_id: int, user: User = Depends(company_employee), db: Session = Depends(get_db)):
    company_id = user.company_id
    lock_company(db, company_id)
    task = company_task(db, company_id, task_id)
    db.execute(update(CreativeTask).where(
        CreativeTask.id == task.id, CreativeTask.company_id == company_id,
        CreativeTask.claimed_by.is_(None)).values(claimed_by=user.id))
    db.refresh(task)
    if task.claimed_by != user.id:
        raise HTTPException(409, "该任务已被其他成员认领，请选择其他任务")
    view = task_views(db, user, [task])[0]
    db.commit()
    return view


def validate_task_association(db: Session, user: User, task_id: int,
                              image_ids: list[int], print_urls: list[str]) -> None:
    task = company_task(db, user.company_id, task_id)
    if task.claimed_by != user.id:
        raise HTTPException(409, "请选择本人已认领的创作任务")
    if progress_counts(db, user.company_id, {task.id}).get(task.id, 0) >= task.target_count:
        raise HTTPException(409, "关联的创作任务已完成，请重新选择")
    source_ids = set(image_ids)
    placements = dict(db.execute(
        select(CreativeMaterialImage.id, ImageFile.url)
        .join(ImageFile, and_(ImageFile.id == CreativeMaterialImage.image_file_id,
                              ImageFile.company_id == CreativeMaterialImage.company_id))
        .where(CreativeMaterialImage.company_id == user.company_id,
               CreativeMaterialImage.folder_id == task.folder_id, CreativeMaterialImage.id.in_(source_ids))
    ).all()) if source_ids and task.folder_id is not None else {}
    if placements.keys() != source_ids or set(placements.values()) != set(print_urls):
        raise HTTPException(409, "请从任务指定的三级目录重新选择本批全部印花素材")


def attach_creative_task_options(db: Session, tasks: list[PodTask], views: list[dict]) -> list[dict]:
    ids = {task.creative_task_id for task in tasks if task.creative_task_id is not None}
    if not ids:
        return views
    assignments = {(task.company_id, task.id): task for task in db.scalars(
        select(CreativeTask).where(CreativeTask.id.in_(ids)))}
    paths = folder_paths(db, {task.folder_id for task in assignments.values() if task.folder_id is not None})
    for task, view in zip(tasks, views):
        assignment = assignments.get((task.company_id, task.creative_task_id))
        if assignment is not None:
            view["creative_task"] = task_option(assignment, paths)
    return views
