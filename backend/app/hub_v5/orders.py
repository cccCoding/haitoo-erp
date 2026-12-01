"""Import the five order fields retained from TikTok's all-orders CSV."""
import csv
import hashlib
import io
from datetime import datetime, time

from sqlalchemy import func, select

from . import service as s, settlements
from .models import MatrixItem, MatrixSettlementOrder
from .schemas import ORDERS_TASK, REPORTS_TASK, OrdersPreviewInput, ReportsPreviewInput

HEADERS = ("Order ID", "Created Time", "Seller SKU", "Quantity", "Order Status")
MAX_ORDER_BYTES = 64 * 1024 * 1024
RUN_PREFIX = "orders-sync-"
REPORTS_PREFIX = "orders-and-settlements-sync-"


def parse_orders(data):
    try:
        stream = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="")
        reader = csv.DictReader(stream, strict=True)
        headers = reader.fieldnames or []
        reader.fieldnames = [column.strip() for column in headers]
        if any(reader.fieldnames.count(column) != 1 for column in HEADERS):
            raise ValueError("订单 CSV 的订单 ID、创建时间、卖家 SKU、数量和状态列必须各出现一次")
        orders = {}
        for index, row in enumerate(reader, 2):
            if None in row or any(row[column] is None for column in HEADERS) or index > 1_000_001:
                raise ValueError(f"订单 CSV 第 {index} 行结构无效或商品行数超限")
            number, created, sku, quantity, status = (row[column].strip() for column in HEADERS)
            if not (number.isascii() and number.isdigit() and len(number) <= 120 and 0 < len(status) <= 120 and len(sku) <= 255):
                raise ValueError(f"订单 CSV 第 {index} 行的订单 ID、状态或卖家 SKU 无效")
            try:
                if not quantity.isascii() or not quantity.isdigit() or len(quantity) > 10 or not 0 < int(quantity) <= 2_147_483_647:
                    raise ValueError
                count = int(quantity)
                created_at = datetime.strptime(created, "%d/%m/%Y %H:%M:%S")
            except ValueError:
                raise ValueError(f"订单 CSV 第 {index} 行的创建时间或数量无效") from None
            date_value, stored_status, items = orders.setdefault(number, (created_at, status, {}))
            if (date_value, stored_status) != (created_at, status):
                raise ValueError(f"订单 CSV 第 {index} 行的创建时间或状态与同订单的其他行不一致")
            items[sku] = items.get(sku, 0) + count
            if len(orders) > 200_000 or items[sku] > 2_147_483_647:
                raise ValueError("订单数量或单 SKU 的数量超过支持范围")
        return orders
    except (UnicodeError, csv.Error):
        raise ValueError("无法读取订单 CSV，请使用 TikTok 的 CSV 导出") from None


def save_orders(db, company, owner, env, orders):
    counts = {"created": 0, "updated": 0, "unchanged": 0}
    numbers = sorted(orders)
    scope = settlements.scope(MatrixSettlementOrder, company, owner, env)
    for offset in range(0, len(numbers), 400):
        batch = numbers[offset:offset + 400]
        stored = {row.order_number: row for row in db.scalars(select(MatrixSettlementOrder).where(
            *scope, MatrixSettlementOrder.order_number.in_(batch)))}
        for number in batch:
            created_at, status, items = orders[number]
            values = (created_at, status, [{"seller_sku": sku, "quantity": qty} for sku, qty in sorted(items.items())])
            row = stored.get(number)
            if row is None:
                row = MatrixSettlementOrder(company_id=company, owner_id=owner, environment_id=env.id,
                                            shop_type=env.shop_type, order_number=number)
                db.add(row)
                counts["created"] += 1
            elif (row.order_created_at, row.order_status, row.order_items) == values:
                counts["unchanged"] += 1
                continue
            else:
                counts["updated"] += 1
            row.order_created_at, row.order_status, row.order_items = values
        db.flush()
    return counts


def start_sync(db, actor, identity, key):
    return settlements.start_sync(db, actor, identity, key, prefix=RUN_PREFIX, preview_type=OrdersPreviewInput)


def start_report_sync(db, actor, identity, key):
    return settlements.start_sync(db, actor, identity, key, prefix=REPORTS_PREFIX, preview_type=ReportsPreviewInput)


def checked_orders(data):
    try:
        return parse_orders(data)
    except ValueError as exc:
        s.fail(str(exc), 422)


def import_file(db, actor, identity, data):
    shop_type = settlements.environment(db, actor, identity).shop_type
    orders = checked_orders(data)
    if not orders:
        s.fail("没有可导入的订单数据", 422)
    s.guard(db, actor.company_id)
    s.enabled(db, actor.company_id)
    env = settlements.environment(db, actor, identity)
    if env.shop_type != shop_type:
        s.fail("店铺类型已变化，请重新导入")
    counts = save_orders(db, actor.company_id, actor.id, env, orders)
    s.audit(db, actor, "orders.import", identity, counts)
    db.commit()
    return counts


def commit_report(db, agent, identity, credentials, data):
    item, _, _ = settlements.agent_scope(db, agent, identity, credentials, ORDERS_TASK)
    checksum = hashlib.sha256(data).hexdigest()
    receipt = item.result.get("order_sync")
    if receipt:
        if receipt["digest"] != checksum:
            s.fail("已导入的订单报表与重传文件不一致")
        return receipt["counts"]
    db.rollback()
    orders = checked_orders(data)
    item, run, env = settlements.agent_scope(db, agent, identity, credentials, ORDERS_TASK)
    receipt = item.result.get("order_sync")
    if receipt:
        if receipt["digest"] != checksum:
            s.fail("已导入的订单报表与重传文件不一致")
        return receipt["counts"]
    counts = save_orders(db, agent.company_id, run.owner_id, env, orders)
    item.result = {**item.result, "order_sync": {"digest": checksum, "counts": counts, "synced_at": s.instant(s.utcnow()).isoformat()}}
    s.event(db, item, "orders.saved", counts)
    db.commit()
    return counts


def order_statuses(db, actor, identity):
    env = settlements.environment(db, actor, identity, require_profile=False)
    status = MatrixSettlementOrder.order_status
    scope = settlements.scope(MatrixSettlementOrder, actor.company_id, actor.id, env)
    return db.scalars(select(status).where(*scope, status.is_not(None), status != "").distinct().order_by(status)).all()


def list_orders(db, actor, identity, start, end, page, size, *, order_number=None, order_statuses=None):
    env = settlements.environment(db, actor, identity, require_profile=False)
    if start and end and start > end:
        s.fail("开始日期不能晚于结束日期", 422)
    query = select(MatrixSettlementOrder).where(*settlements.scope(MatrixSettlementOrder, actor.company_id, actor.id, env))
    number = (order_number or "").strip()
    if number:
        query = query.where(MatrixSettlementOrder.order_number == number)
    if order_statuses:
        query = query.where(MatrixSettlementOrder.order_status.in_(order_statuses))
    if start:
        query = query.where(MatrixSettlementOrder.order_created_at >= datetime.combine(start, time.min))
    if end:
        query = query.where(MatrixSettlementOrder.order_created_at <= datetime.combine(end, time.max))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    model = settlements.line_model(env)
    settle_day = select(func.max(model.settled_on)).where(model.order_id == MatrixSettlementOrder.id)
    orders = db.scalars(query.order_by(MatrixSettlementOrder.order_created_at.desc(), settle_day.scalar_subquery().desc(),
                                      MatrixSettlementOrder.id.desc()).offset((page - 1) * size).limit(size)).all()
    lines = settlements.lines_by_order(db, orders, env)
    rows = []
    for order in orders:
        rows.append({**settlements.order_view(order, lines[order.id]),
                     "created_at": order.order_created_at.replace(tzinfo=settlements.REPORT_ZONE) if order.order_created_at else None,
                     "order_status": order.order_status, "items": order.order_items})
    runs = settlements.run_items(actor, env, RUN_PREFIX).order_by(MatrixItem.id.desc())
    item = db.scalar(runs.where(MatrixItem.status.in_(["queued", "running"])).limit(1)) or db.scalar(runs.limit(1))
    saved_at = MatrixItem.result["order_sync"]["synced_at"].as_string()
    latest_saved = db.scalar(settlements.run_items(actor, env, RUN_PREFIX, REPORTS_PREFIX, include_collection_reports=True)
                             .where(saved_at.is_not(None)).order_by(saved_at.desc(), MatrixItem.id.desc()).limit(1))
    sync = None
    if item:
        status = s.export_result(item, [ORDERS_TASK], item.status)
        sync = {"id": item.run_id, "status": status, "stage": item.stage, "error": item.error if status != "succeeded" else None}
    report_runs = settlements.run_items(actor, env, REPORTS_PREFIX, include_collection_reports=True).order_by(MatrixItem.id.desc())
    report_item = db.scalar(report_runs.where(MatrixItem.status.in_(["queued", "running"])).limit(1))
    if not report_item:
        report_item = db.scalar(report_runs.limit(1))
    report_sync = None
    if report_item:
        receipt = report_item.result.get("settlement_sync", {})
        status = s.export_result(report_item, [REPORTS_TASK], report_item.status)
        orders_saved = bool(report_item.result.get("order_sync"))
        from_collection = report_item.result.get("collect_reports") is True
        if from_collection and status == "partial_success" and not orders_saved:
            status = "failed"
        report_sync = {"id": report_item.run_id, "status": status, "stage": report_item.stage,
                       "error": (report_item.error or "").removeprefix("RuntimeError: ") if status != "succeeded" else None,
                       "orders_saved": orders_saved,
                       "collection_pending": from_collection and report_item.collection_status != "committed",
                       "saved_batches": len(receipt.get("batches", [])), "total_batches": len(receipt.get("windows", []))}
    return {"orders": rows, "total": total, "site": s.environment_site(env), "shop_type": env.shop_type,
            "environment_revision": env.revision,
            "sync": sync, "settlement": settlements.settlement_status(db, actor, env),
            "synced_at": latest_saved.result["order_sync"]["synced_at"] if latest_saved else None,
            "sync_supported": settlements.has_capability(db, actor, env, ORDERS_TASK),
            "report_sync": report_sync, "report_sync_supported": settlements.has_capability(db, actor, env, REPORTS_TASK)}
