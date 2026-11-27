"""在旧表结构上清理已核对的协议 4 草稿上品任务。"""

import argparse
import sys
from datetime import datetime, timezone

from sqlalchemy import MetaData, Table, delete, inspect, select, update

from .database import engine
from .storage import StorageError, delete_hub_export


class CleanupError(ValueError):
    """清理前置条件不满足。"""


def cleanup(connection, task_ids, *, apply=False, expected_attempts=None, expected_locks=None, expected_files=0):
    metadata = MetaData()
    tasks = Table("hub_upload_tasks", metadata, autoload_with=connection)
    query = select(tasks.c.id, tasks.c.company_id, tasks.c.source_kind, tasks.c.matrix_item_id,
                   tasks.c.supply_job_id, tasks.c.lease_expires_at)
    query = query.where(tasks.c.id.in_(task_ids)) if task_ids else query.where(tasks.c.source_kind == "draft")
    if apply:
        if not task_ids:
            raise CleanupError("正式清理必须指定任务 ID")
        companies = Table("companies", metadata, autoload_with=connection)
        company_ids = select(tasks.c.company_id).where(tasks.c.id.in_(task_ids))
        connection.execute(select(companies.c.id).where(companies.c.id.in_(company_ids))
                           .order_by(companies.c.id).with_for_update()).all()
        query = query.with_for_update()
    targets = connection.execute(query.order_by(tasks.c.company_id, tasks.c.id)).all()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for row in targets:
        if row.source_kind != "draft" or row.matrix_item_id is not None or row.supply_job_id is not None:
            raise CleanupError(f"任务 #{row.id} 不是独立的旧草稿上品任务")
        if apply and row.lease_expires_at is not None and row.lease_expires_at > now:
            raise CleanupError(f"任务 #{row.id} 的租约仍有效，请先停止旧连接器并等待租约到期")

    selected = task_ids or [row.id for row in targets]
    by_id = {row.id: row.company_id for row in targets}
    items = Table("matrix_items", metadata, autoload_with=connection)
    if connection.scalar(select(items.c.id).where(items.c.upload_task_id.in_(selected)).limit(1)) is not None:
        raise CleanupError("指定任务仍被矩阵执行项引用")

    attempts = Table("hub_upload_attempts", metadata, autoload_with=connection)
    attempt_rows = connection.execute(select(attempts.c.id, attempts.c.task_id)
                                      .where(attempts.c.task_id.in_(selected))).all()
    if any(row.task_id not in by_id for row in attempt_rows):
        raise CleanupError("发现缺少所属任务的执行尝试")
    if connection.scalar(select(tasks.c.id).where(
        tasks.c.attempt_id.in_([row.id for row in attempt_rows]), tasks.c.id.not_in(by_id),
    ).limit(1)) is not None:
        raise CleanupError("旧执行尝试仍被其他上品任务引用")
    runtime_locks = Table("hub_runtime_locks", metadata, autoload_with=connection)
    lock_query = select(runtime_locks.c.id, runtime_locks.c.company_id, runtime_locks.c.task_id,
                        runtime_locks.c.matrix_item_id).where(runtime_locks.c.task_id.in_(selected))
    locks = connection.execute(lock_query.with_for_update() if apply else lock_query).all()
    old_lock_rows = []
    if inspect(connection).has_table("hub_environment_locks"):
        old_locks = Table("hub_environment_locks", metadata, autoload_with=connection)
        old_lock_rows = connection.execute(select(old_locks.c.company_id, old_locks.c.task_id)
                                          .where(old_locks.c.task_id.in_(selected))).all()
    if any(by_id.get(row.task_id) != row.company_id for row in [*locks, *old_lock_rows]):
        raise CleanupError("锁引用与旧任务的公司不匹配")

    lock_keys = [(row.id, row.company_id, row.task_id) for row in locks]
    if apply and targets:
        if len(targets) != len(task_ids):
            raise CleanupError("只找到部分指定任务，请重新预览后核对 ID")
        if expected_attempts is not None and len(attempt_rows) != expected_attempts:
            raise CleanupError("执行尝试数量与核对结果不符")
        if expected_locks is not None and sorted(lock_keys) != sorted(expected_locks):
            raise CleanupError("共享锁引用与核对结果不符")

    files = []
    if targets:
        files = connection.execute(select(tasks.c.id, tasks.c.company_id, tasks.c.export_url).where(
            tasks.c.id.in_(by_id), tasks.c.export_deleted_at.is_(None),
            tasks.c.export_url.is_not(None), tasks.c.export_url != "",
        )).all()
        for row in files:
            if connection.scalar(select(tasks.c.id).where(
                tasks.c.export_url == row.export_url, tasks.c.id != row.id,
            ).limit(1)) is not None:
                raise CleanupError(f"任务 #{row.id} 的 XLSX 链接还有其他引用")

    if apply and targets:
        if len(files) != expected_files:
            raise CleanupError("待删 R2 文件数量与核对结果不符")
        for row in files:
            delete_hub_export(row.export_url, row.company_id)
        for lock_id, company_id, task_id in lock_keys:
            connection.execute(update(runtime_locks).where(
                runtime_locks.c.id == lock_id, runtime_locks.c.company_id == company_id,
                runtime_locks.c.task_id == task_id,
            ).values(task_id=None))
        if old_lock_rows:
            connection.execute(delete(old_locks).where(old_locks.c.task_id.in_(by_id)))
        connection.execute(delete(attempts).where(attempts.c.task_id.in_(by_id)))
        connection.execute(delete(tasks).where(tasks.c.id.in_(by_id)))

    return {
        "tasks": list(by_id.items()), "attempts": len(attempt_rows), "locks": sorted(lock_keys),
        "old_locks": len(old_lock_rows), "files": len(files),
    }


def parse_lock(value):
    try:
        lock_id, company_id, task_id = map(int, value.split(":"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("使用 锁ID:公司ID:任务ID") from exc
    return lock_id, company_id, task_id


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-ids", type=int, nargs="+")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expect-attempts", type=int)
    parser.add_argument("--expect-locks", type=parse_lock, nargs="*")
    parser.add_argument("--expect-r2-files", type=int, default=0)
    args = parser.parse_args(argv)
    selected = args.task_ids or []
    if len(set(selected)) != len(selected) or any(task_id < 1 for task_id in selected):
        parser.error("任务 ID 必须为互不重复的正整数")
    if args.apply and (not selected or args.expect_attempts is None or args.expect_locks is None):
        parser.error("--apply 需要明确提供 --task-ids、--expect-attempts 和 --expect-locks")

    try:
        with engine.begin() as connection:
            report = cleanup(connection, selected, apply=args.apply, expected_attempts=args.expect_attempts,
                             expected_locks=args.expect_locks, expected_files=args.expect_r2_files)
    except (CleanupError, StorageError) as exc:
        print(f"清理停止：{exc}", file=sys.stderr)
        return 1
    print("已清理" if args.apply else "预览")
    print("任务（任务 ID，公司 ID）：", report["tasks"])
    print("执行尝试：", report["attempts"])
    print("共享运行锁（锁 ID，公司 ID，任务 ID）：", report["locks"])
    print("旧环境锁：", report["old_locks"])
    print("R2 文件：", report["files"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
