"""货盘实时取数发布前，核对旧任务和矩阵平台回执。"""

from sqlalchemy import JSON, Integer, String, column, inspect, or_, select, table


def assert_supply_cutover_ready(connection):
    jobs = table("supply_jobs", column("id", Integer), column("state", String))
    runs = table("matrix_runs", column("id", Integer), column("status", String))
    items = table("matrix_items", column("id", Integer), column("company_id", Integer),
                  column("status", String), column("submission", String), column("result", JSON))
    if connection.scalar(select(jobs.c.id).where(jobs.c.state.in_(("queued", "running", "retry_wait"))).limit(1)) is not None:
        raise RuntimeError("仍有未结束的货盘任务，请先处理再更新")

    matrix_active = ("queued", "running", "awaiting_attention")
    if (connection.scalar(select(runs.c.id).where(runs.c.status.in_(matrix_active)).limit(1)) is not None
            or connection.scalar(select(items.c.id).where(or_(items.c.status.in_(matrix_active),
                items.c.submission.in_(("request_sent", "unknown")))).limit(1)) is not None):
        raise RuntimeError("仍有未结束或平台结果未知的矩阵任务，请先处理再更新")

    if not inspect(connection).has_table("matrix_allocations"):
        return
    allocations = table("matrix_allocations", column("id", Integer), column("company_id", Integer),
                        column("item_id", Integer), column("state", String), column("payload", JSON))
    confirmed = select(allocations.c.id, allocations.c.item_id, allocations.c.payload, items.c.submission,
                       items.c.result).outerjoin(items, (items.c.id == allocations.c.item_id)
                        & (items.c.company_id == allocations.c.company_id)).where(allocations.c.state == "confirmed")
    with connection.execute(confirmed.execution_options(yield_per=200)) as records:
        for row in records:
            receipt = (row.result or {}).get("listing") or {}
            index = (row.payload or {}).get("index")
            if index is not None and index in receipt.get("accepted", []):
                continue
            accepted_count, imported_count = receipt.get("accepted_count"), receipt.get("imported_count")
            if (row.submission == "confirmed" and not (receipt.get("accepted") or receipt.get("rejected"))
                    and type(accepted_count) is int and type(imported_count) is int
                    and 0 < accepted_count <= imported_count <= 50
                    and type(index) is int and 0 <= index < imported_count):
                continue
            raise RuntimeError(f"矩阵任务 #{row.item_id} 的已确认组合 #{row.id} 缺少对应回执，请先核对")
