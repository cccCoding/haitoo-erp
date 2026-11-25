"""分批移除已完成货盘任务的候选素材快照。"""

import argparse

from sqlalchemy import exists, func, or_, select, update

from app.database import SessionLocal, engine
from app.models import SupplyJob, SupplyJobMaterial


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
    parser.add_argument("--apply", action="store_true", help="提交清理，默认只预览")
    parser.add_argument("--batch-size", type=positive_int, default=20, help="每个事务最多处理的任务数，默认 20")
    parser.add_argument("--max-jobs", type=positive_int, help="限制本次清理的任务数")
    args = parser.parse_args()
    if engine.dialect.name not in {"mysql", "mariadb"}:
        parser.error("请使用配置了 MySQL 连接的部署环境运行脚本")

    try:
        cleanup(SessionLocal, apply=args.apply, batch_size=args.batch_size, max_jobs=args.max_jobs)
    except RuntimeError as exc:
        parser.exit(1, f"清理停止：{exc}\n")


if __name__ == "__main__":
    main()
