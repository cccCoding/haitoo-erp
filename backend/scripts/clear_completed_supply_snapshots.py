"""分批清理货盘候选快照，或为实时取数发布清理旧数据。"""

import argparse
import hashlib
import json

from sqlalchemy import delete, exists, func, or_, select, update

from app.database import SessionLocal, engine
from app.models import MatrixPreview, MatrixRun, SupplyJob, SupplyJobMaterial
from app.supply_cutover import assert_supply_cutover_ready


TERMINAL_STATES = ("completed", "failed", "cancelled")
OBSOLETE_JOB_PATHS = ("$.candidates", "$.title_profile", "$.catalog_options", "$.seed", "$.template_version",
                      "$.expected_rows", "$.internal_usage")
OBSOLETE_MATRIX_KEYS = {"candidates", "category_blob", "title_snapshot", "catalog_options", "template",
                        "template_version", "catalog_type", "catalog_site", "expected_rows"}


def _cutover_cleanup_rows(db, rows, *, apply):
    changed = 0
    for job in rows:
        previous = job.checkpoint or {}
        checkpoint = {key: value for key, value in previous.items() if key != "quota_version"}
        if "links" in checkpoint:
            checkpoint["links"] = [{key: value for key, value in link.items() if key != "combination_hash"}
                                   for link in checkpoint["links"]]
        if job.snapshot_dirty or checkpoint != previous:
            changed += 1
            if apply:
                db.execute(update(SupplyJob).where(SupplyJob.id == job.id, SupplyJob.state.in_(TERMINAL_STATES))
                           .values(snapshot=func.json_remove(SupplyJob.snapshot, *OBSOLETE_JOB_PATHS),
                                   checkpoint=checkpoint))
    return changed


def _clean_matrix_rows(db, rows, *, apply):
    changed = 0
    for run in rows:
        previous = run.frozen.get("strategies", {})
        strategies = {profile: {key: value for key, value in strategy.items() if key not in OBSOLETE_MATRIX_KEYS}
                      for profile, strategy in previous.items()}
        if strategies != previous:
            changed += 1
            if apply:
                db.execute(update(MatrixRun).where(MatrixRun.id == run.id)
                           .values(frozen={**run.frozen, "strategies": strategies}))
    return changed


def _invalidate_old_previews(db, rows, *, apply):
    identities = [row.id for row in rows if any(OBSOLETE_MATRIX_KEYS.intersection(strategy)
                 for strategy in row.payload.get("strategies", {}).values())]
    if identities and apply:
        db.execute(delete(MatrixPreview).where(MatrixPreview.id.in_(identities)))
    return len(identities)


def _batches(session_factory, query, batch_size, *, apply, action):
    cursor = total = 0
    while True:
        with session_factory.begin() as db:
            rows = db.execute(query.where(query.selected_columns.id > cursor)
                              .order_by(query.selected_columns.id).limit(batch_size)).all()
            if not rows:
                return total
            cursor = rows[-1].id
            total += action(db, rows, apply=apply)


def _usage_digest(db):
    jobs, materials = SupplyJob.__table__, SupplyJobMaterial.__table__
    link_usage = select(jobs.c.company_id, jobs.c.user_id, materials.c.sku, materials.c.job_id,
                        materials.c.link_index).join_from(materials, jobs, materials.c.job_id == jobs.c.id).where(
        jobs.c.state == "completed", materials.c.successful.is_(True), materials.c.link_index >= 0,
        jobs.c.company_id == materials.c.company_id).distinct().subquery()
    keys = (link_usage.c.company_id, link_usage.c.user_id, link_usage.c.sku)
    grouped = select(*keys, func.count()).group_by(*keys).order_by(*keys)
    checksum = hashlib.sha256()
    with db.execute(grouped.execution_options(yield_per=1000)) as records:
        for row in records:
            checksum.update(json.dumps(tuple(row), ensure_ascii=False).encode() + b"\n")
    return db.scalar(select(func.count()).select_from(materials).where(materials.c.successful.is_(True))), checksum.digest()


def cutover(session_factory, *, apply=False, batch_size=20):
    jobs, materials = SupplyJob.__table__, SupplyJobMaterial.__table__
    terminal = jobs.c.state.in_(TERMINAL_STATES)
    candidate = (materials.c.successful.is_(False), materials.c.link_index == -1,
                 materials.c.job_id.in_(select(jobs.c.id).where(terminal)))
    with session_factory() as db:
        assert_supply_cutover_ready(db.connection())
        missing_sku = db.scalar(select(materials.c.job_id).where(materials.c.successful.is_(True),
            or_(materials.c.sku.is_(None), func.trim(materials.c.sku) == "")).limit(1))
        if missing_sku is not None:
            raise RuntimeError(f"货盘任务 #{missing_sku} 的成功素材缺少 SKU，请先修复历史回填")
        candidate_count = db.scalar(select(func.count()).select_from(materials).where(*candidate))
        before = _usage_digest(db) if apply else None

    print(f"待清理的旧候选关联：{candidate_count}", flush=True)

    def delete_candidates(db, rows, *, apply):
        return db.execute(delete(materials).where(materials.c.id.in_([row.id for row in rows]),
                                                 *candidate)).rowcount

    counts = {
        "jobs": _batches(session_factory, select(jobs.c.id, jobs.c.checkpoint,
            or_(*(func.json_extract(jobs.c.snapshot, path).is_not(None) for path in OBSOLETE_JOB_PATHS))
            .label("snapshot_dirty")).where(terminal),
                         batch_size, apply=apply, action=_cutover_cleanup_rows),
        "matrix_runs": _batches(session_factory, select(MatrixRun.id, MatrixRun.frozen).where(
            MatrixRun.status.in_(("succeeded", "partial_success", "failed", "cancelled")),
            func.json_extract(MatrixRun.frozen, '$.strategies').is_not(None)),
            batch_size, apply=apply, action=_clean_matrix_rows),
        "matrix_previews": _batches(session_factory, select(MatrixPreview.id, MatrixPreview.payload).where(
            func.json_extract(MatrixPreview.payload, '$.strategies').is_not(None)),
            batch_size, apply=apply, action=_invalidate_old_previews),
        "candidate_links": _batches(session_factory, select(materials.c.id).where(*candidate),
                                   1000, apply=True, action=delete_candidates) if apply else candidate_count,
    }
    if apply:
        with session_factory() as db:
            if _usage_digest(db) != before:
                raise RuntimeError("成功素材行数或 SKU 额度统计发生变化，请保持停写并核对")
    print(f"{'已清理' if apply else '待清理'}：货盘 {counts['jobs']}，矩阵运行 {counts['matrix_runs']}，"
          f"旧预览 {counts['matrix_previews']}，候选关联 {counts['candidate_links']}", flush=True)
    return counts


def cleanup(session_factory, *, apply=False, batch_size=20, max_jobs=None):
    jobs = SupplyJob.__table__
    materials = SupplyJobMaterial.__table__
    pending = (
        jobs.c.state == "completed",
        func.json_contains_path(jobs.c.snapshot, "one", "$.candidates") == 1,
    )

    with session_factory() as db:
        last_id = db.scalar(select(func.max(jobs.c.id))) or 0
        scope = (*pending, jobs.c.id <= last_id)
        total = db.scalar(select(func.count()).select_from(jobs).where(*scope))
        print(f"待清理的已完成货盘任务：{total}", flush=True)
        if not total:
            return 0

        missing_sku = db.scalar(select(jobs.c.id).where(*scope, exists().where(
            materials.c.job_id == jobs.c.id,
            materials.c.successful.is_(True),
            or_(materials.c.sku.is_(None), materials.c.sku == ""),
        )).limit(1))

    if missing_sku is not None:
        raise RuntimeError(f"货盘任务 #{missing_sku} 的成功素材缺少 SKU，请先修复历史回填")
    if not apply:
        return 0

    cursor = cleaned = 0
    while max_jobs is None or cleaned < max_jobs:
        limit = batch_size if max_jobs is None else min(batch_size, max_jobs - cleaned)
        with session_factory.begin() as db:
            ids = db.scalars(select(jobs.c.id).where(*scope, jobs.c.id > cursor)
                             .order_by(jobs.c.id).limit(limit)).all()
            if not ids:
                break
            result = db.execute(update(jobs).where(jobs.c.id.in_(ids), *pending).values(
                snapshot=func.json_merge_patch(jobs.c.snapshot, '{"candidates": null}'),
            ))
        cleaned += result.rowcount
        cursor = ids[-1]
        print(f"已提交至任务 #{cursor}，本次累计清理 {cleaned} 条", flush=True)

    print(f"本次清理完成：{cleaned} 条", flush=True)
    return cleaned


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("必须为正整数")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cutover", action="store_true", help="停写且旧任务结束后，清理实时取数发布前的旧数据")
    parser.add_argument("--apply", action="store_true", help="提交清理，默认只预览")
    parser.add_argument("--batch-size", type=positive_int, default=20, help="每个事务最多处理的任务数，默认 20")
    parser.add_argument("--max-jobs", type=positive_int, help="限制本次清理的任务数")
    args = parser.parse_args()
    if engine.dialect.name not in {"mysql", "mariadb"}:
        parser.error("请使用配置了 MySQL 连接的部署环境运行脚本")
    if args.cutover and args.max_jobs is not None:
        parser.error("--cutover 清理所有旧数据，不能与 --max-jobs 同时使用")

    try:
        if args.cutover:
            cutover(SessionLocal, apply=args.apply, batch_size=args.batch_size)
        else:
            cleanup(SessionLocal, apply=args.apply, batch_size=args.batch_size, max_jobs=args.max_jobs)
    except RuntimeError as exc:
        parser.exit(1, f"清理停止：{exc}\n")


if __name__ == "__main__":
    main()
