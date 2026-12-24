"""Import selected fields from TikTok's all-orders CSV."""
import csv
import hashlib
import io
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from heapq import nlargest

from sqlalchemy import func, literal_column, or_, select
from ..models import User

from . import service as s, settlements, shop_templates
from .models import MatrixEvent, MatrixItem, MatrixRun, MatrixSettlementOrder
from .schemas import ORDERS_TASK, REPORTS_TASK, OrdersPreviewInput, ReportsPreviewInput

HEADERS = ("Order ID", "Created Time", "Seller SKU", "Quantity", "Order Status")
SKU_ID_HEADER = "SKU ID"
MAX_ORDER_BYTES = 64 * 1024 * 1024
RUN_PREFIX = "orders-sync-"
REPORTS_PREFIX = "orders-and-settlements-sync-"
TREND_DAYS = 30
MAX_TREND_RANGE_DAYS = 365
INEFFECTIVE_ORDER_STATUSES = {
    "取消", "已取消", "订单已取消", "canceled", "cancelled", "order canceled", "order cancelled",
    "未付款", "待付款", "未支付", "待支付", "unpaid", "awaiting payment", "pending payment", "payment pending", "to pay",
}


def parse_orders(data):
    try:
        stream = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="")
        reader = csv.DictReader(stream, strict=True)
        headers = reader.fieldnames or []
        reader.fieldnames = [column.strip() for column in headers]
        if any(reader.fieldnames.count(column) != 1 for column in HEADERS):
            raise ValueError("订单 CSV 的订单 ID、创建时间、卖家 SKU、数量和状态列必须各出现一次")
        sku_id_columns = reader.fieldnames.count(SKU_ID_HEADER)
        if sku_id_columns > 1:
            raise ValueError("订单 CSV 的 SKU ID 列重复")
        fields = (*HEADERS, SKU_ID_HEADER) if sku_id_columns else HEADERS
        orders = {}
        for index, row in enumerate(reader, 2):
            if None in row or any(row[column] is None for column in fields) or index > 1_000_001:
                raise ValueError(f"订单 CSV 第 {index} 行结构无效或商品行数超限")
            number, created, sku, quantity, status = (row[column].strip() for column in HEADERS)
            sku_id = row.get(SKU_ID_HEADER, "").strip()
            if not (number.isascii() and number.isdigit() and len(number) <= 120 and 0 < len(status) <= 120 and len(sku) <= 255):
                raise ValueError(f"订单 CSV 第 {index} 行的订单 ID、状态或卖家 SKU 无效")
            if len(sku_id) > 120:
                raise ValueError(f"订单 CSV 第 {index} 行的 SKU ID 无效")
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
            key = sku, sku_id
            items[key] = items.get(key, 0) + count
            if len(orders) > 200_000 or items[key] > 2_147_483_647:
                raise ValueError("订单数量或单 SKU 的数量超过支持范围")
        return orders
    except (UnicodeError, csv.Error):
        raise ValueError("无法读取订单 CSV，请使用 TikTok 的 CSV 导出") from None


def order_item_values(items, previous):
    previous_by_seller = defaultdict(list)
    for line in previous or []:
        previous_by_seller[line["seller_sku"]].append(line)
    identified_sellers = {seller_sku for seller_sku, sku_id in items if sku_id}
    values = []
    for (seller_sku, sku_id), quantity in sorted(items.items()):
        old = previous_by_seller[seller_sku]
        # 旧报表只提供商家 SKU 合计，数量吻合时保留已识别的规格明细。
        if not sku_id and seller_sku not in identified_sellers and sum(line["quantity"] for line in old) == quantity:
            values.extend(old)
        else:
            line = {"seller_sku": seller_sku, "quantity": quantity}
            if sku_id:
                line["sku_id"] = sku_id
            values.append(line)
    return values


def save_orders(db, company, owner, env, orders):
    counts = {"created": 0, "updated": 0, "unchanged": 0}
    numbers = sorted(orders)
    changed = []
    scope = settlements.scope(MatrixSettlementOrder, company, owner, env)
    for offset in range(0, len(numbers), 400):
        batch = numbers[offset:offset + 400]
        stored = {row.order_number: row for row in db.scalars(select(MatrixSettlementOrder).where(
            *scope, MatrixSettlementOrder.order_number.in_(batch)))}
        for number in batch:
            created_at, status, items = orders[number]
            row = stored.get(number)
            values = created_at, status, order_item_values(items, row.order_items if row else None)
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
            changed.append(number)
        db.flush()
    from ..finance_sync import enqueue
    enqueue(db, company, env.id, changed)
    return counts


def product_order_counts(db, actor, env, products):
    product_ids_by_sku = defaultdict(set)
    complete_products = set()
    for product in products:
        product_id = product["external_id"]
        sku_ids = [sku.get("external_id") for sku in product.get("skus", [])]
        if sku_ids and product.get("sku_count") == len(sku_ids) and all(sku_ids):
            complete_products.add(product_id)
        for sku_id in filter(None, sku_ids):
            product_ids_by_sku[sku_id].add(product_id)
    if not product_ids_by_sku:
        return {}

    stored = MatrixSettlementOrder
    query = select(stored.order_items).where(*settlements.scope(stored, actor.company_id, actor.id, env),
                                            stored.order_created_at.is_not(None)).execution_options(yield_per=500)
    counts = Counter()
    has_orders = False
    complete_orders = True
    for items in db.scalars(query):
        has_orders = True
        matched = set()
        if not items:
            complete_orders = False
        for item in items or []:
            sku_id = item.get("sku_id")
            if not sku_id:
                complete_orders = False
            matched.update(product_ids_by_sku.get(sku_id, ()))
        counts.update(matched)
    if has_orders and complete_orders:
        return {product_id: counts[product_id] for product_id in complete_products | counts.keys()}
    return dict(counts)


def start_sync(db, actor, identity, key):
    return settlements.start_sync(db, actor, identity, key, prefix=RUN_PREFIX, preview_type=OrdersPreviewInput)


def start_report_sync(db, actor, identity, key, *, settlement_range=90):
    return settlements.start_sync(db, actor, identity, key, prefix=REPORTS_PREFIX, preview_type=ReportsPreviewInput,
                                  settlement_range=settlement_range)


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


def commit_report(db, agent, identity, credentials, data, *, orders_total=None, observed_at=None):
    item, run, _ = settlements.agent_scope(db, agent, identity, credentials, ORDERS_TASK)
    explicit = bool(run.frozen["config"].get("collection_steps"))
    if explicit and (orders_total is None or observed_at is None or observed_at > datetime.now(timezone.utc) + timedelta(minutes=5)):
        s.fail("订单采集缺少有效的全部订单总数或采集时间", 422)
    checksum = hashlib.sha256(data).hexdigest()
    receipt = item.result.get("order_sync")
    if receipt:
        if receipt["digest"] != checksum:
            s.fail("已导入的订单报表与重传文件不一致")
        return receipt["counts"]
    db.rollback()
    orders = checked_orders(data)
    if explicit and orders_total != 0 and not orders:
        s.fail("全部订单导出为空，请重新采集", 422)
    item, run, env = settlements.agent_scope(db, agent, identity, credentials, ORDERS_TASK)
    receipt = item.result.get("order_sync")
    if receipt:
        if receipt["digest"] != checksum:
            s.fail("已导入的订单报表与重传文件不一致")
        return receipt["counts"]
    if explicit:
        previous = latest_order_report(db, db.get(User, run.owner_id), env)
        if previous and observed_at < datetime.fromisoformat(previous.get("snapshot_at") or previous["synced_at"]):
            s.fail("旧订单报表不能覆盖更新结果，请重新采集", 422)
    counts = save_orders(db, agent.company_id, run.owner_id, env, orders)
    export_started_at = db.scalar(select(MatrixEvent.created_at).where(
        MatrixEvent.attempt_id == item.attempt_id, MatrixEvent.kind == "progress",
        MatrixEvent.payload["stage"].as_string() == "exporting_orders",
    ).order_by(MatrixEvent.seq.desc()).limit(1))
    synced_at = s.utcnow()
    receipt = {"digest": checksum, "counts": counts, "synced_at": s.instant(synced_at).isoformat(),
               "snapshot_at": observed_at.isoformat() if explicit else s.instant(export_started_at or synced_at).isoformat()}
    if explicit:
        receipt["orders_total"] = orders_total
    item.result = {**item.result, "order_sync": receipt}
    s.event(db, item, "orders.saved", counts)
    db.commit()
    return counts


def order_statuses(db, actor, identity):
    env = settlements.environment(db, actor, identity, require_profile=False)
    status = MatrixSettlementOrder.order_status
    scope = settlements.scope(MatrixSettlementOrder, actor.company_id, actor.id, env)
    return db.scalars(select(status).where(*scope, status.is_not(None), status != "").distinct().order_by(status)).all()


def latest_order_report(db, actor, env):
    receipt = MatrixItem.result["order_sync"]
    saved_at = receipt["synced_at"].as_string()
    return db.scalar(settlements.run_items(actor, env, RUN_PREFIX, REPORTS_PREFIX, include_collection_reports=True)
                     .with_only_columns(receipt).where(saved_at.is_not(None))
                     .order_by(saved_at.desc(), MatrixItem.id.desc()).limit(1))


def latest_order_totals(db, actor, environment_ids):
    if not environment_ids:
        return {}
    from .models import MatrixEnvironment, MatrixRun
    receipt = MatrixItem.result["order_sync"]
    observed = receipt["snapshot_at"].as_string()
    total = receipt["orders_total"].as_integer()
    ranked = select(MatrixItem.environment_id, total.label("total"), observed.label("observed_at"),
        func.row_number().over(partition_by=MatrixItem.environment_id, order_by=(observed.desc(), MatrixItem.id.desc())).label("position")
    ).join(MatrixRun, MatrixRun.id == MatrixItem.run_id).join(MatrixEnvironment, MatrixEnvironment.id == MatrixItem.environment_id).where(
        MatrixItem.company_id == actor.company_id, MatrixRun.company_id == actor.company_id, MatrixRun.owner_id == actor.id,
        MatrixItem.environment_id.in_(environment_ids), MatrixItem.shop_type == MatrixEnvironment.shop_type, total.is_not(None),
        func.coalesce(MatrixEnvironment.override_site, MatrixEnvironment.observed_site) == "MY").subquery()
    return {row.environment_id: {"total": row.total, "observed_at": row.observed_at}
            for row in db.execute(select(ranked).where(ranked.c.position == 1))}


def is_effective_order(status):
    normalized = re.sub(r"[\s_-]+", " ", (status or "").strip().casefold())
    return bool(normalized) and normalized not in INEFFECTIVE_ORDER_STATUSES


def trend_summary(db, actor, env, templates, selection, overview, scope, selection_window, *, include_summary, has_full_report):
    fixed = shop_templates.fixed_templates(db, actor, env) if templates else {}
    auto = shop_templates.TemplateMatcher(template for template in templates.values() if template.auto_match)
    valid_orders = Counter()
    total_sales = defaultdict(Counter)
    valid_sales = defaultdict(Counter)
    missing_sales = set()
    history_orders = history_valid_orders = 0
    history_sales, history_valid_sales = Counter(), Counter()
    first = last = None
    summary_days = {day["date"] for day in selection}
    if include_summary:
        summary_days.update(day["date"] for day in overview)
    order = MatrixSettlementOrder
    window = order.order_created_at.is_not(None) if include_summary else selection_window
    rows = select(order.order_created_at, order.order_status, order.order_items).where(*scope, window)
    for created, status, items in db.execute(rows.execution_options(yield_per=500)):
        day = created.date().isoformat()
        tracked = day in summary_days
        effective = is_effective_order(status)
        if include_summary:
            first, last = min(first or day, day), max(last or day, day)
            history_orders += 1
            history_valid_orders += effective
        if tracked:
            valid_orders[day] += effective
        if not items:
            missing_sales.add(day)
            continue
        for item in items:
            sku = item["seller_sku"]
            template_id = shop_templates.effective_template_id(sku, fixed, auto) if sku else None
            quantity = item["quantity"]
            if include_summary:
                history_sales[template_id] += quantity
            if tracked:
                total_sales[day][template_id] += quantity
            if effective:
                if include_summary:
                    history_valid_sales[template_id] += quantity
                if tracked:
                    valid_sales[day][template_id] += quantity

    def sales_summary(units, effective_units, missing_days, known):
        breakdown = [
            {"id": template_id, "name": templates[template_id].name if template_id is not None else "未归类",
             "effective": effective_units[template_id], "total": count}
            for template_id, count in units.items()
        ]
        breakdown.sort(key=lambda row: (-row["total"], row["name"].casefold(), row["id"] or 0))
        return {"missing_days": missing_days, "effective": sum(effective_units.values()) if known else None,
                "total": sum(units.values()) if known else None, "templates": breakdown}

    def summarize_days(key, days):
        known = [day for day in days if day["count"] is not None]
        units, effective_units = Counter(), Counter()
        for day in known:
            units.update(total_sales.get(day["date"], {}))
            effective_units.update(valid_sales.get(day["date"], {}))
        order_gaps = len(days) - len(known)
        sales_gaps = order_gaps + sum(day["date"] in missing_sales for day in known)
        sales_known = bool(units) or any(day["count"] == 0 for day in known)
        return {
            "key": key, "start": days[0]["date"], "end": days[-1]["date"],
            "orders": {"missing_days": order_gaps,
                       "effective": sum(valid_orders[day["date"]] for day in known) if known else None,
                       "total": sum(day["count"] for day in known) if known else None},
            "sales": sales_summary(units, effective_units, sales_gaps, sales_known),
        }

    result = {"selected_summary": summarize_days("selected", selection)}
    if not include_summary:
        return result

    summaries = [summarize_days(key, days) for key, days in (
        ("today", overview[-1:]), ("yesterday", overview[-2:-1]), ("week", overview[-7:]), ("month", overview),
    )]
    history_known = bool(history_orders) or has_full_report
    summaries.append({
        "key": "history", "start": first, "end": last,
        "orders": {"missing_days": 0, "effective": history_valid_orders if history_known else None,
                   "total": history_orders if history_known else None},
        "sales": sales_summary(history_sales, history_valid_sales, len(missing_sales),
                               bool(history_sales) or (has_full_report and not history_orders)),
    })
    result["summary"] = summaries
    return result


def validate_trend_range(start, end):
    if start is None or end is None:
        s.fail("请选择开始和结束日期", 422)
    if start > end:
        s.fail("开始日期不能晚于结束日期", 422)
    if (end - start).days >= MAX_TREND_RANGE_DAYS:
        s.fail(f"查询范围最多 {MAX_TREND_RANGE_DAYS} 天，含开始和结束当天", 422)


def report_date(receipt):
    snapshot = receipt.get("snapshot_at") or receipt["synced_at"]
    return datetime.fromisoformat(snapshot).astimezone(settlements.REPORT_ZONE).date().isoformat()


def analysis_shops(db, actor, ids=None):
    from .models import MatrixEnvironment as Env, MatrixShop
    query = s.environment_query(db, actor, {"site": "MY"}).outerjoin(
        MatrixShop, (MatrixShop.id == Env.shop_id) & (MatrixShop.company_id == actor.company_id)
    ).with_only_columns(Env.id, Env.name, Env.container_code, MatrixShop.name, Env.shop_id)
    if ids is not None:
        query = query.where(Env.id.in_(ids))
    shops = {identity: {"id": identity, "name": shop or name, "environment": name, "code": code,
                       "covered_through": None, "daily": {}, "shop_id": shop_id}
             for identity, name, code, shop, shop_id in db.execute(query)}
    if shops:
        # 与单店相同，按当前店铺类型取最后一次全量回执，避免逐店查询。
        receipt = MatrixItem.result["order_sync"]
        saved = receipt["synced_at"].as_string()
        ranked = (settlements.run_items(actor, Env, RUN_PREFIX, REPORTS_PREFIX, include_collection_reports=True)
                  .join(Env, Env.id == MatrixItem.environment_id)
                  .where(Env.id.in_(shops.keys()), saved.is_not(None))
                  .with_only_columns(Env.id, receipt.label("receipt"), func.row_number().over(
                      partition_by=Env.id, order_by=(saved.desc(), MatrixItem.id.desc())).label("position"))
                  .subquery())
        for identity, report in db.execute(select(ranked.c.id, ranked.c.receipt).where(ranked.c.position == 1)):
            shops[identity]["covered_through"] = report_date(report)

    return shops


def order_analysis(db, actor, start, end):
    from .models import MatrixEnvironment as Env
    validate_trend_range(start, end)
    shops = analysis_shops(db, actor)
    if shops:
        for shop in shops.values():
            shop.pop("shop_id")
        matchers = shop_templates.analysis_matchers(db, actor, shops.keys())
        breakdown = defaultdict(dict)
        order = MatrixSettlementOrder
        rows = select(order.environment_id, order.order_created_at, order.order_status, order.order_items).join(
            Env, Env.id == order.environment_id
        ).where(order.company_id == actor.company_id, order.owner_id == actor.id, Env.id.in_(shops.keys()),
                order.shop_type == Env.shop_type,
                order.order_created_at.between(datetime.combine(start, time.min), datetime.combine(end, time.max)))
        for identity, created, status, items in db.execute(rows.execution_options(yield_per=500)):
            day = shops[identity]["daily"].setdefault(created.date().isoformat(), {
                "orders": 0, "effective": 0, "sales": None, "valid_sales": None, "missing_items": 0})
            valid = is_effective_order(status)
            day["orders"] += 1
            day["effective"] += valid
            if items:
                fixed, auto, names = matchers[identity]
                quantity = 0
                for item in items:
                    sku = item.get("seller_sku")
                    target = shop_templates.effective_template_id(sku, fixed, auto) if sku else None
                    name = names.get(target)
                    row = breakdown[identity].setdefault(name, {"name": name, "effective": 0, "total": 0})
                    row["total"] += item["quantity"]
                    row["effective"] += item["quantity"] * valid
                    quantity += item["quantity"]
                day["sales"] = (day["sales"] or 0) + quantity
                day["valid_sales"] = (day["valid_sales"] or 0) + quantity * valid
            else:
                day["missing_items"] += 1
        for identity, shop in shops.items():
            shop["templates"] = list(breakdown[identity].values())
    return {"dates": [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)],
            "shops": list(shops.values())}


def order_trend(db, actor, identity, *, start=None, end=None, include_summary=True):
    env = settlements.environment(db, actor, identity, require_profile=False)
    today = s.instant(s.utcnow()).astimezone(settlements.REPORT_ZONE).date()
    overview_start = today - timedelta(days=TREND_DAYS - 1)
    custom_range = start is not None or end is not None
    if custom_range:
        validate_trend_range(start, end)
    else:
        start, end = overview_start, today

    templates = shop_templates.order_templates(db, actor, env) if custom_range else {}
    created = MatrixSettlementOrder.order_created_at
    order_day = func.date(created)

    def within_days(first, last):
        return created.between(datetime.combine(first, time.min), datetime.combine(last, time.max))

    scope = settlements.scope(MatrixSettlementOrder, actor.company_id, actor.id, env)
    selection_window = within_days(start, end)
    query_window = within_days(overview_start, today)
    if start < overview_start or end > today:
        query_window = or_(query_window, selection_window)
    counts = {str(day): count for day, count in db.execute(
        select(order_day, func.count()).where(
            *scope,
            query_window,
        ).group_by(order_day)
    )}
    receipt = latest_order_report(db, actor, env)
    # 全量报表覆盖同步时点之前的全部订单，历史回执使用当时记录的同步时间。
    covered_through = report_date(receipt) if receipt else None

    def daily_range(first, last):
        days = ((first + timedelta(days=offset)).isoformat() for offset in range((last - first).days + 1))
        return [{"date": day, "count": counts.get(day, 0 if covered_through and day <= covered_through else None)}
                for day in days]

    selection = daily_range(start, end)
    result = {"daily": selection}
    if custom_range:
        overview = daily_range(overview_start, today)
        result["overview"] = overview
        result.update(trend_summary(db, actor, env, templates, selection, overview, scope, selection_window,
                                    include_summary=include_summary, has_full_report=covered_through is not None))
    return result


def matches_seller_sku_prefix(db, prefix):
    items = MatrixSettlementOrder.order_items
    if db.bind.dialect.name == "sqlite":
        skus = func.json_each(items).table_valued("value")
        sku = func.json_extract(skus.c.value, "$.seller_sku")
        return select(1).select_from(skus).where(func.instr(sku, prefix) == 1).exists()
    # MySQL 将关联 JSON_TABLE 的 EXISTS 用作过滤条件时可能漏掉匹配行。
    pattern = prefix.replace("/", "//").replace("%", "/%").replace("_", "/_") + "%"
    return func.json_search(items, "one", pattern, literal_column("'/'"), "$[*].seller_sku").is_not(None)


def template_order_page(db, actor, env, templates, query, settle_day, product_template, prefix, page, size):
    target = None if product_template == "unclassified" else product_template
    if target is not None and target not in templates:
        return [], 0
    fixed = shop_templates.fixed_templates(db, actor, env) if templates else {}
    auto = shop_templates.TemplateMatcher(template for template in templates.values() if template.auto_match)
    total = 0

    def matched_orders():
        nonlocal total
        # 流式读取候选订单，避免在 MySQL 的排序缓冲中放入订单 SKU JSON。
        candidates = query.with_only_columns(MatrixSettlementOrder.id, MatrixSettlementOrder.order_items,
                                             MatrixSettlementOrder.order_created_at, settle_day).where(
            MatrixSettlementOrder.order_items.is_not(None))
        for identity, items, created_at, settled_on in db.execute(candidates.execution_options(yield_per=500)):
            if any(sku.startswith(prefix) and shop_templates.effective_template_id(sku, fixed, auto) == target
                   for sku in shop_templates.sku_values(items)):
                total += 1
                yield created_at or datetime.min, settled_on or date.min, identity

    # 按订单列表的排序取当前页，保留命中订单的全部商品及结算信息。
    ranked = nlargest(page * size, matched_orders())
    ids = [row[2] for row in ranked[(page - 1) * size:]]
    if not ids:
        return [], total
    orders = {row.id: row for row in db.scalars(select(MatrixSettlementOrder).where(MatrixSettlementOrder.id.in_(ids)))}
    return [orders[identity] for identity in ids if identity in orders], total


def list_orders(db, actor, identity, start, end, page, size, *, order_number=None, seller_sku_prefix=None,
                order_statuses=None, settlement_status=None, product_template=None):
    env = settlements.environment(db, actor, identity, require_profile=False)
    if start and end and start > end:
        s.fail("开始日期不能晚于结束日期", 422)
    templates = shop_templates.order_templates(db, actor, env)
    query = select(MatrixSettlementOrder).where(*settlements.scope(MatrixSettlementOrder, actor.company_id, actor.id, env))
    number = (order_number or "").strip()
    if number:
        query = query.where(MatrixSettlementOrder.order_number == number)
    prefix = (seller_sku_prefix or "").strip()
    if prefix:
        query = query.where(matches_seller_sku_prefix(db, prefix))
    if order_statuses:
        query = query.where(MatrixSettlementOrder.order_status.in_(order_statuses))
    if start:
        query = query.where(MatrixSettlementOrder.order_created_at >= datetime.combine(start, time.min))
    if end:
        query = query.where(MatrixSettlementOrder.order_created_at <= datetime.combine(end, time.max))
    model = settlements.line_model(env)
    if settlement_status is not None:
        has_settlement = select(model.id).where(model.order_id == MatrixSettlementOrder.id).exists()
        query = query.where(has_settlement if settlement_status == "settled" else ~has_settlement)
    settle_day = select(func.max(model.settled_on)).where(model.order_id == MatrixSettlementOrder.id).scalar_subquery()
    if product_template is not None:
        orders, total = template_order_page(db, actor, env, templates, query, settle_day, product_template, prefix, page, size)
    else:
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        orders = db.scalars(query.order_by(MatrixSettlementOrder.order_created_at.desc(), settle_day.desc(),
                                          MatrixSettlementOrder.id.desc()).offset((page - 1) * size).limit(size)).all()
    lines = settlements.lines_by_order(db, orders, env)
    classifications = shop_templates.order_classifications(db, actor, env, orders, templates)
    rows = []
    for order in orders:
        items = order.order_items
        rows.append({**settlements.order_view(order, lines[order.id]),
                     "created_at": order.order_created_at.replace(tzinfo=settlements.REPORT_ZONE) if order.order_created_at else None,
                     "order_status": order.order_status,
                     "items": [{**item, "template": template} if (template := classifications.get(item["seller_sku"]))
                               else item for item in items] if items is not None else None})
    runs = settlements.run_items(actor, env, RUN_PREFIX).order_by(MatrixItem.id.desc())
    item = db.scalar(runs.where(MatrixItem.status.in_(["queued", "running"])).limit(1)) or db.scalar(runs.limit(1))
    latest_saved = latest_order_report(db, actor, env)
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
        config = db.get(MatrixRun, report_item.run_id).frozen["config"]
        selected = [step for step in config.get("collection_steps", []) if step in {"orders", "settlements"}]
        if selected and all(s.collection_step_done(report_item, step) for step in selected):
            status = "succeeded"
        elif selected and status in {"partial_success", "failed"}:
            status = "partial_success" if orders_saved or receipt.get("batches") else "failed"
        from_collection = report_item.result.get("collect_reports") is True
        skip_reason = (report_item.result.get("report_skip_reason") if from_collection and status == "succeeded"
                       and not (orders_saved and receipt.get("complete")) else None)
        if from_collection and status == "partial_success" and not orders_saved:
            status = "failed"
        report_sync = {"id": report_item.run_id, "status": status, "stage": report_item.stage,
                       "error": (report_item.error or "").removeprefix("RuntimeError: ") if status != "succeeded" else None,
                       "orders_saved": orders_saved,
                       **({"selected_steps": selected} if selected else {}),
                       "skip_reason": skip_reason,
                       "collection_pending": from_collection and report_item.collection_status != "committed",
                       "saved_batches": len(receipt.get("batches", [])), "total_batches": len(receipt.get("windows", []))}
    return {"orders": rows, "total": total, "site": s.environment_site(env), "shop_type": env.shop_type,
            "environment_revision": env.revision,
            "sync": sync, "settlement": settlements.settlement_status(db, actor, env),
            "synced_at": latest_saved["synced_at"] if latest_saved else None,
            "sync_supported": settlements.has_capability(db, actor, env, ORDERS_TASK),
            "report_sync": report_sync, "report_sync_supported": settlements.has_capability(db, actor, env, REPORTS_TASK)}
