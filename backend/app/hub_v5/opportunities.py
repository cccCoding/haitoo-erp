"""单店与矩阵共用的商品机会统计。每个订单在一个商品或模板内只计一次。"""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from heapq import heappush, heappushpop

from sqlalchemy import select

from . import collections, orders, service as s, settlements, shop_templates
from .models import MatrixEnvironment, MatrixSettlementOrder


def template_name(matcher, sku):
    fixed, auto, names = matcher
    return names.get(shop_templates.effective_template_id(sku, fixed, auto)) if sku else None


def catalog(products, identity):
    # 只用完整且店内无歧义的卖家 SKU 集合推断跨店同款。平台 SKU ID 优先于卖家编码。
    by_id, by_code = defaultdict(set), defaultdict(set)
    for product in products:
        pid = product["external_id"]
        for sku in product.get("skus", []):
            if sku.get("external_id"):
                by_id[sku["external_id"]].add(pid)
            code = (sku.get("seller_sku") or "").strip()
            if code:
                by_code[code].add(pid)
    keys = {}
    for product in products:
        pid = product["external_id"]
        codes = {(sku.get("seller_sku") or "").strip() for sku in product.get("skus", [])}
        if codes and "" not in codes and len(codes) == product.get("sku_count") == len(product["skus"]) and all(
                len(by_code[code]) == 1 for code in codes):
            keys[pid] = ("codes", *sorted(codes))
        else:
            keys[pid] = ("listing", identity, pid)

    def resolve(item):
        sku_id, code = item.get("sku_id"), item.get("seller_sku")
        matches = by_id.get(sku_id) if sku_id else by_code.get(code)
        if matches and len(matches) == 1:
            pid = next(iter(matches))
            return keys[pid], pid
        return ("sku", identity, sku_id or "", code or ""), None
    return keys, resolve


class Stats:
    def __init__(self, name):
        self.name = name
        self.daily = Counter()
        self.baseline = self.recent = 0
        self.previous = self.sales = self.previous_sales = 0
        self.first = self.last = None
        self.shops = Counter()
        self.skus = Counter()
        self.history = []
        self.listed = {}
        self.sold = Counter()
        self.labels = set()

    def record(self, identity, created, number, items, start, previous, product, shift):
        day = created.date()
        self.first = min(self.first or day, day)
        self.last = max(self.last or day, day)
        if start - shift <= day < start + (start - previous) - shift:
            self.recent += 1
        elif previous - shift <= day < start - shift:
            self.baseline += 1
        if day < previous:
            return
        quantity = sum(item["quantity"] for item, _, _ in items)
        if day < start:
            self.previous += 1
            self.previous_sales += quantity
            return
        self.daily[day.isoformat()] += 1
        self.sales += quantity
        self.shops[identity] += 1
        for item, pid, label in items:
            if pid:
                self.sold[identity, pid] += item["quantity"]
            if product:
                self.skus[identity, item.get("seller_sku"), item.get("sku_id")] += item["quantity"]
                self.labels.add(label)
        if product:
            entry = (created, number, identity, quantity)
            if len(self.history) < 10:
                heappush(self.history, entry)
            else:
                heappushpop(self.history, entry)

    def view(self, product, comparable, start, end):
        count = sum(self.daily.values())
        tags = []
        if count and self.first >= start:
            tags.append("首次出单")
            if count >= 3 and len(self.daily) >= 2:
                tags.append("潜力款")
        if comparable and self.baseline and self.recent >= max(5, self.baseline * 2):
            tags.append("快速起量")
        if comparable and self.baseline >= 5 and self.recent * 2 <= self.baseline:
            tags.append("订单下滑")
        if len(self.daily) >= 5 and len(self.daily) * 7 >= (end - start).days + 1:
            tags.append("稳定出单")
        result = dict(name=self.name, recent=self.recent, baseline=self.baseline, daily=self.daily, orders=count, sales=self.sales, previous=self.previous,
                      previous_sales=self.previous_sales, first=self.first, last=self.last, tags=tags,
                      shops=self.shops, listed=len(self.listed))
        if product:
            result.update(listings=[dict(shop=i, id=pid, name=name) for (i, pid), name in self.listed.items()],
                          labels=sorted(filter(None, self.labels)), unclassified=None in self.labels,
                          skus=[dict(shop=i, code=code, id=sku, sales=n)
                                for (i, code, sku), n in self.skus.most_common()],
                          history=[dict(created=t, number=no, shop=i, sales=n)
                                   for t, no, i, n in sorted(self.history, reverse=True)])
        else:
            result.update(sold=len(self.sold), active_sales=sum(self.sold[k] for k in self.listed),
                          active_sold=len(self.listed.keys() & self.sold.keys()),
                          top=max(self.sold.values(), default=0), matched=sum(self.sold.values()))
        return result


def opportunities(db, actor, start, end, environment_ids):
    orders.validate_trend_range(start, end)
    ids = set(environment_ids)
    if not ids:
        s.fail("请选择店铺", 422)
    shops = orders.analysis_shops(db, actor, ids)
    if ids != shops.keys():
        s.fail("店铺不可访问，请刷新后重新选择", 404)
    if start.toordinal() <= (end - start).days + 2:
        s.fail("日期过早，无法计算上期", 422)
    previous = start - timedelta(days=(end - start).days + 1)
    today = s.instant(s.utcnow()).astimezone(settlements.REPORT_ZONE).date()
    shift = timedelta(days=int(end == today))
    matchers = shop_templates.analysis_matchers(db, actor, ids)
    products, templates, resolvers = {}, {}, {}
    listings = defaultdict(dict)
    for identity, shop in shops.items():
        shop_id = shop.pop("shop_id")
        shop.pop("daily")
        snapshot = s.own_snapshot(db, actor, shop_id) if shop_id else None
        shop["catalog"] = bool(snapshot and collections.source_ids(snapshot).get("products"))
        values = collections.snapshot_products(db, snapshot) if snapshot else []
        keys, resolvers[identity] = catalog(values, identity)
        for product in values:
            if not product.get("active", True):
                continue
            pid = product["external_id"]
            name = product["name"] or pid
            listings[keys[pid]][identity, pid] = name
            labels = {template_name(matchers[identity], (sku.get("seller_sku") or "").strip())
                      for sku in product.get("skus", [])}
            for label in labels or {None}:
                if label not in templates:
                    templates[label] = Stats(label)
                templates[label].listed[identity, pid] = name

    order = MatrixSettlementOrder
    rows = select(order.environment_id, order.order_created_at, order.order_number, order.order_status,
                  order.order_items).join(MatrixEnvironment, MatrixEnvironment.id == order.environment_id).where(
        order.company_id == actor.company_id, order.owner_id == actor.id, order.environment_id.in_(ids),
        order.shop_type == MatrixEnvironment.shop_type, order.order_created_at <= datetime.combine(end, time.max))
    missing = unmatched = 0
    for identity, created, number, status, items in db.execute(rows.execution_options(yield_per=500)):
        if not orders.is_effective_order(status):
            continue
        if not items:
            missing += int(created.date() >= previous - shift)
            continue
        grouped, classified = defaultdict(list), defaultdict(list)
        for item in items:
            code = item.get("seller_sku")
            key, pid = resolvers[identity](item)
            label = template_name(matchers[identity], code)
            classified[label].append((item, pid, label))
            if not pid and created.date() >= start:
                unmatched += item["quantity"]
            if pid or code or item.get("sku_id"):
                grouped[key].append((item, pid, label))
        for key, lines in grouped.items():
            item, pid, _ = lines[0]
            if key not in products:
                active = listings.get(key, {})
                products[key] = Stats(next(iter(active.values()), pid or item.get("seller_sku") or item.get("sku_id")))
                products[key].listed = active
            products[key].record(identity, created, number, lines, start, previous, True, shift)
        for label, lines in classified.items():
            if label not in templates:
                templates[label] = Stats(label)
            templates[label].record(identity, created, number, lines, start, previous, False, shift)

    covered = not missing and all((shop["covered_through"] or "") >= end.isoformat() for shop in shops.values())

    def ranked(rows, product):
        values = [row.view(product, covered and end <= today, start, end) for row in rows
                  if row.daily or row.previous or row.baseline or (not product and row.listed)]
        return sorted(values, key=lambda row: (-row["orders"], -row["sales"], row["name"] or ""))

    return dict(shops=list(shops.values()), previous_start=previous, covered=covered, partial=end >= today,
                missing=missing, unmatched=unmatched, products=ranked(products.values(), True),
                templates=ranked(templates.values(), False))
