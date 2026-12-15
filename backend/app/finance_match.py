"""ERP 归属和订单写入。所有写入由调用方在公司锁内执行。"""
from collections import defaultdict
from datetime import datetime

from sqlalchemy import exists, select

from .models import FinanceBill, FinanceErpItem, FinanceMatch, FinanceOrder, FinanceImport


def write_items(db, existing_orders, orders, counts):
    order_ids = [o.id for o in existing_orders.values()]
    items_by_order = defaultdict(dict)
    for offset in range(0, len(order_ids), 400):
        for item in db.scalars(select(FinanceErpItem).where(FinanceErpItem.order_id.in_(order_ids[offset:offset + 400]))):
            items_by_order[item.order_id][item.platform_sku] = item
    for number, imported in orders.items():
        order = existing_orders[number]
        previous = items_by_order[order.id]
        same = order.paid_at == imported['ordered_at'] and {
            sku: (item.base_sku, item.quantity) for sku, item in previous.items()} == imported['items']
        counts['unchanged' if same else 'updated' if order.paid_at else 'created'] += 1
        if same:
            continue
        order.paid_at = imported['ordered_at']
        for sku, item in previous.items():
            if sku not in imported['items']:
                db.delete(item)
        for sku, (base, quantity) in imported['items'].items():
            item = previous.get(sku)
            if item is None:
                item = FinanceErpItem(order_id=order.id, platform_sku=sku)
                db.add(item)
            item.base_sku, item.quantity = base, quantity


def record(db, company, actor, shop, kind, counts, filename=""):
    db.add(FinanceImport(company_id=company, created_by=actor, shop_id=shop or 0, kind=kind,
                         counts=counts, filename=filename[:255]))


def chunks(numbers, size=400):
    for i in range(0, len(numbers), size):
        yield numbers[i:i+size]


def matches(db, company, numbers):
    return {row.order_number: row for row in db.scalars(select(FinanceMatch).where(
        FinanceMatch.company_id == company, FinanceMatch.order_number.in_(numbers)))}


def confirm_specified(db, company, shop, numbers):
    for batch in chunks(numbers):
        for row in matches(db, company, batch).values():
            if row.shop_id in (None, shop):
                row.shop_id, row.manual, row.payload, row.state = shop, True, None, "matched"


def route_orders(db, company, numbers, incoming=None, forced=None):
    """只用有账单的财务订单匹配。结算迟到时也检查之前自动匹配的归属。"""
    groups = defaultdict(lambda: dict(created=0, updated=0, unchanged=0))
    result = dict(total=len(numbers), matched=0, pending=0, conflict=0, shops=groups)
    for batch in chunks(numbers):
        tracked = matches(db, company, batch)
        if incoming is None:
            batch = list(tracked)
        if not batch:
            continue
        candidates = defaultdict(dict)
        specified = defaultdict(set)
        for order, billed in db.execute(select(FinanceOrder, exists().where(
                FinanceBill.order_id == FinanceOrder.id)).where(
                FinanceOrder.company_id == company, FinanceOrder.order_number.in_(batch))):
            if billed or order.paid_at:
                candidates[order.order_number][order.shop_id] = order
            if order.paid_at:
                specified[order.order_number].add(order.shop_id)
        targets = defaultdict(dict)
        values = {}
        for number in batch:
            row = tracked.get(number)
            if row is None:
                row = FinanceMatch(company_id=company, order_number=number)
                db.add(row)
            if incoming is not None:
                data = incoming[number]
                row.payload = dict(time=data["ordered_at"].isoformat(), items=data["items"])
            options = candidates[number]
            target = forced or (row.shop_id if row.manual else None)
            if target is None and len(options) == 1:
                target = next(iter(options))
            if target is None:
                # 迟到的第二家店铺账单使自动归属失效，退回待确认，不能重复计利润。
                if row.shop_id and row.shop_id in options and not row.manual:
                    previous = options[row.shop_id]
                    lines = list(db.scalars(select(FinanceErpItem).where(FinanceErpItem.order_id == previous.id)))
                    if row.payload is None:
                        row.payload = dict(time=previous.paid_at.isoformat(), items={
                            i.platform_sku: (i.base_sku, i.quantity) for i in lines})
                    for line in lines:
                        db.delete(line)
                    previous.paid_at = None
                row.shop_id = None
                row.state = "conflict" if options else "pending"
                result[row.state] += 1
                continue
            if forced or (row.shop_id is None and target in specified[number]):
                row.manual = True
            row.state, row.shop_id = "matched", target
            result["matched"] += 1
            if row.payload is None:
                continue
            order = options.get(target)
            if order is None:
                order = FinanceOrder(company_id=company, shop_id=target, order_number=number)
                db.add(order)
            targets[target][number] = order
            values[number] = dict(ordered_at=datetime.fromisoformat(row.payload["time"]),
                                  items={sku: tuple(v) for sku, v in row.payload["items"].items()})
            row.payload = None
        db.flush()
        for shop, orders in targets.items():
            write_items(db, orders, {n: values[n] for n in orders}, groups[shop])
        db.flush()
    return result
