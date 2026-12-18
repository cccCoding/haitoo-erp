"""ERP 归属和订单写入。所有写入由调用方在公司锁内执行。"""
from collections import defaultdict
from datetime import datetime

from sqlalchemy import case, exists, func, select, tuple_

from .hub_v5.models import MatrixEnvironment, MatrixShop, MatrixSettlementOrder as Source
from .models import FinanceLink, FinanceBill, FinanceErpItem, FinanceMatch, FinanceOrder, FinanceImport


def identity(env, shop):
    if not env or not shop or env.company_id != shop.company_id or env.shop_id != shop.id:
        return None
    if (env.override_site or env.observed_site) != "MY" or shop.site != "MY" or env.shop_type != shop.shop_type:
        return None
    if shop.environment_id not in (None, env.id):
        return None
    return dict(site=shop.site, type=shop.shop_type, seller=shop.verified_seller_id,
                external=shop.external_id, hub=env.hub_identity, code=env.container_code)


def valid(db, link):
    env = db.get(MatrixEnvironment, link.environment_id)
    shop = db.get(MatrixShop, link.matrix_shop_id)
    return identity(env, shop) == link.identity and env.company_id == link.company_id


def linked_shops(db, company):
    links = {}
    for link, env, shop in db.execute(select(FinanceLink, MatrixEnvironment, MatrixShop)
            .select_from(FinanceLink)
            .outerjoin(MatrixEnvironment, MatrixEnvironment.id == FinanceLink.environment_id)
            .outerjoin(MatrixShop, MatrixShop.id == FinanceLink.matrix_shop_id)
            .where(FinanceLink.company_id == company)):
        links[link.environment_id] = None
        if env and env.company_id == company and identity(env, shop) == link.identity:
            links[env.id] = (env.shop_type, link.shop_id)
    return links


def pending_status(db, company, q):
    """先按订单聚合多个采集账号的命中结果，再统计原因和分页。"""
    links = linked_shops(db, company)
    valid_keys = [(env, link[0]) for env, link in links.items() if link]
    priority = case(
        (tuple_(Source.environment_id, Source.shop_type).in_(valid_keys), 3),
        (Source.environment_id.in_(list(links)), 2),
        (Source.id.is_not(None), 1), else_=0)
    reason = case({3: 'ready', 2: 'invalid', 1: 'unlinked'}, value=func.max(priority), else_='missing')
    return (select(FinanceMatch.id, FinanceMatch.order_number, reason.label('reason'))
        .outerjoin(Source, (Source.company_id == FinanceMatch.company_id) &
                   (Source.order_number == FinanceMatch.order_number) & Source.order_created_at.is_not(None))
        .where(FinanceMatch.company_id == company, FinanceMatch.state == 'pending',
               FinanceMatch.order_number.contains(q, autoescape=True))
        .group_by(FinanceMatch.id, FinanceMatch.order_number)).subquery()


def conflict_for_shop(db, company, shop_id):
    """跨店冲突尚未归属，按与 evidence 一致的账单、指定导入和有效矩阵关联筛选。"""
    order_hit = exists().where(
        FinanceOrder.company_id == company, FinanceOrder.shop_id == shop_id,
        FinanceOrder.order_number == FinanceMatch.order_number,
        FinanceOrder.paid_at.is_not(None) | exists().where(FinanceBill.order_id == FinanceOrder.id))
    keys = [(env, link[0]) for env, link in linked_shops(db, company).items() if link and link[1] == shop_id]
    if not keys:
        return order_hit
    return order_hit | exists().where(
        Source.company_id == company, Source.order_number == FinanceMatch.order_number,
        Source.order_created_at.is_not(None), tuple_(Source.environment_id, Source.shop_type).in_(keys))


def matrix_evidence(db, company, numbers):
    """同环境的多个采集账号只算一家店。结算占位行没有订单创建时间。"""
    result = defaultdict(lambda: dict(matrix=set(), names=set()))
    links = linked_shops(db, company)
    query = select(Source.order_number, Source.environment_id, Source.shop_type,
                   MatrixEnvironment.name, MatrixShop.name).select_from(Source).outerjoin(
        MatrixEnvironment, (MatrixEnvironment.id == Source.environment_id) &
        (MatrixEnvironment.company_id == company)).outerjoin(
        MatrixShop, (MatrixShop.id == MatrixEnvironment.shop_id) & (MatrixShop.company_id == company)
    ).where(Source.company_id == company, Source.order_number.in_(numbers),
            Source.order_created_at.is_not(None)).distinct()
    for number, env_id, kind, env_name, name in db.execute(query):
        item = result[number]
        item['names'].add(name or env_name or f'环境 #{env_id}')
        link = links.get(env_id)
        if link and kind == link[0]:
            item['matrix'].add(link[1])
    return result


def evidence(db, company, numbers, tracked, matrix=None):
    if matrix is None:
        matrix = matrix_evidence(db, company, numbers)
    orders = defaultdict(dict)
    details = {n: dict(matrix=sorted(matrix[n]['matrix']), bill=[], specified=[]) for n in numbers}
    for order, billed in db.execute(select(FinanceOrder, exists().where(
            FinanceBill.order_id == FinanceOrder.id)).where(
            FinanceOrder.company_id == company, FinanceOrder.order_number.in_(numbers))):
        n = order.order_number
        if n not in details:
            continue
        orders[n][order.shop_id] = order
        if billed:
            details[n]['bill'].append(order.shop_id)
        row = tracked.get(n)
        # 自动归属产生的 ERP 明细不能成为它自己的匹配依据。
        if order.paid_at and not (row and row.shop_id == order.shop_id and not row.manual):
            details[n]['specified'].append(order.shop_id)
    return orders, details


def candidates(detail):
    return set(detail['matrix'] + detail['bill'] + detail['specified'])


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


def recheck_link(db, company, shop):
    affected = list(db.scalars(select(FinanceMatch.order_number).where(
        FinanceMatch.company_id == company, FinanceMatch.manual.is_(False),
        (FinanceMatch.shop_id == shop) | (FinanceMatch.state == 'conflict'))))
    return route_orders(db, company, affected)


def confirm_specified(db, company, shop, numbers):
    for batch in chunks(numbers):
        for row in matches(db, company, batch).values():
            if row.shop_id in (None, shop):
                row.match_source, row.matched_at = 'specified', datetime.utcnow()
                row.shop_id, row.manual, row.payload, row.state = shop, True, None, "matched"


def route_orders(db, company, numbers, incoming=None, forced=None):
    """统一校验矩阵订单、财务账单与指定导入，迟到的证据也会触发复核。"""
    groups = defaultdict(lambda: dict(created=0, updated=0, unchanged=0))
    result = dict(total=len(numbers), matched=0, pending=0, conflict=0, shops=groups, sources=defaultdict(int))
    for batch in chunks(numbers):
        tracked = matches(db, company, batch)
        if incoming is None:
            batch = list(tracked)
        if not batch:
            continue
        orders, details = evidence(db, company, batch, tracked)
        # 解绑时可能整批撤销归属，一次加载这批需要保留的商品明细。
        rollback_ids = []
        for number in batch:
            row = tracked.get(number)
            if row and row.shop_id and not row.manual and candidates(details[number]) != {row.shop_id}:
                old = orders[number].get(row.shop_id)
                if old and old.paid_at:
                    rollback_ids.append(old.id)
        rollback_lines = defaultdict(list)
        if rollback_ids:
            for line in db.scalars(select(FinanceErpItem).where(FinanceErpItem.order_id.in_(rollback_ids))):
                rollback_lines[line.order_id].append(line)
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
            detail = details[number]
            options = candidates(detail)
            previous = orders[number].get(row.shop_id)
            target = forced or (row.shop_id if row.manual else None)
            if target is None and len(options) == 1:
                target = next(iter(options))
            if previous and previous.paid_at and not row.manual and row.shop_id != target:
                lines = rollback_lines[previous.id]
                if row.payload is None:
                    row.payload = dict(time=previous.paid_at.isoformat(), items={
                        i.platform_sku: (i.base_sku, i.quantity) for i in lines})
                for line in lines:
                    db.delete(line)
                previous.paid_at = None
            if row.manual and options - {target} and row.match_detail != detail:
                record(db, company, 0, target, 'match', dict(summary=f'订单 {number} 出现其他店铺依据，保留人工归属'))
            row.match_detail = detail
            if target is None:
                row.shop_id = row.match_source = row.matched_at = None
                row.state = "conflict" if options else "pending"
                result[row.state] += 1
                continue
            if forced or (not row.manual and target in detail['specified']):
                row.manual = True
                row.match_source = 'manual' if forced else 'specified'
            if row.shop_id != target or not row.match_source or forced:
                row.matched_at = datetime.utcnow()
                if not row.manual:
                    row.match_source = 'bill' if target in detail['bill'] else 'matrix'
                elif not row.match_source:
                    row.match_source = 'manual'
            row.state, row.shop_id = "matched", target
            result["matched"] += 1
            result['sources'][row.match_source] += 1
            if row.payload is None:
                continue
            order = orders[number].get(target)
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
