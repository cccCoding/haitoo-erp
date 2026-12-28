"""按当前设备可见环境和本人广告日数据统计，缺失记录不参与计算。"""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import Field, PositiveInt, model_validator
from sqlalchemy import select, func

from . import service as s
from .models import MatrixAdDaily as Ad, MatrixEnvironment as Env, MatrixShop, MatrixItem
from .schemas import Input, ShopType


class AnalysisQuery(Input):
    start: date
    end: date
    currency: str = Field(default="USD", pattern="^[A-Z]{3}$")
    group: str | None = Field(default=None, max_length=255)
    shop_type: ShopType | None = None
    ids: list[PositiveInt] | None = Field(default=None, max_length=10000)
    compare: list[PositiveInt] = Field(default_factory=list, max_length=10)
    grain: Literal["day", "week", "month"] = "day"

    @model_validator(mode="after")
    def check_dates(self):
        if not 0 <= (self.end - self.start).days < 366 or self.start.year < 2000:
            raise ValueError("广告日期范围须为 1 至 366 天")
        return self


@dataclass
class Totals:
    cost: Decimal = Decimal(0)
    revenue: Decimal = Decimal(0)
    orders: int = 0
    covered: int = 0

    def add(self, row):
        self.cost += row.cost
        self.revenue += row.gross_revenue
        self.orders += row.sku_orders
        self.covered += 1

    def metrics(self):
        return dict(covered=self.covered, cost=self.cost if self.covered else None,
                    revenue=self.revenue if self.covered else None, orders=self.orders if self.covered else None,
                    roi=self.revenue / self.cost if self.cost else None,
                    cpo=self.cost / self.orders if self.orders else None)


def period(day, grain):
    if grain == "week":
        return day - timedelta(days=day.weekday())
    if grain == "month":
        return day.replace(day=1)
    return day


def analysis(db, actor, query):
    with localcontext() as ctx:
        ctx.prec = 40
        return aggregate(db, actor, query)


def aggregate(db, actor, q):
    # 广告写入时锁定店铺币种。保留没有采集记录的环境以展示覆盖情况。
    visible = s.environment_query(db, actor, {"site": "MY"}).outerjoin(MatrixShop,
        (MatrixShop.id == Env.shop_id) & (MatrixShop.company_id == actor.company_id)
        & (MatrixShop.shop_type == Env.shop_type)).with_only_columns(
            Env.id, Env.name, Env.container_code, Env.group_name, Env.shop_type,
            MatrixShop.id.label("matrix_id")).subquery()
    facts = select(Ad.environment_id, Ad.currency, Ad.stat_date, Ad.cost, Ad.gross_revenue,
                   Ad.sku_orders, Ad.updated_at).join(visible, (visible.c.id == Ad.environment_id)
                   & (visible.c.matrix_id == Ad.matrix_shop_id)).where(
                       Ad.company_id == actor.company_id, Ad.owner_id == actor.id)
    # 按实际采集时间查最近一次回执，余额不受报表起止日期影响。
    meta = facts.with_only_columns(Ad.environment_id, Ad.currency, Ad.updated_at.label("latest"), Ad.item_id,
        func.row_number().over(partition_by=(Ad.environment_id, Ad.currency),
                               order_by=(Ad.updated_at.desc(), Ad.item_id.desc())).label("position")).subquery()
    options, selected, currencies = [], {}, set()
    ids = set(q.ids) if q.ids is not None else None
    for row in db.execute(select(visible, meta.c.currency, meta.c.latest,
            MatrixItem.result["ads_balance"].as_string().label("balance")).outerjoin(
            meta, (visible.c.id == meta.c.environment_id) & (meta.c.position == 1)).outerjoin(
            MatrixItem, (MatrixItem.id == meta.c.item_id) & (MatrixItem.company_id == actor.company_id)
            & (MatrixItem.environment_id == visible.c.id) & (MatrixItem.shop_id == visible.c.matrix_id)
        ).order_by(visible.c.id)):
        shop = dict(id=row.id, name=row.name, code=row.container_code, group=row.group_name,
                    shop_type=row.shop_type, currency=row.currency)
        options.append(shop)
        if row.currency:
            currencies.add(row.currency)
        if (row.currency in (None, q.currency) and (ids is None or row.id in ids)
                and (q.group is None or q.group == row.group_name)
                and (not q.shop_type or row.shop_type == q.shop_type)):
            selected[row.id] = dict(**shop, balance=Decimal(row.balance) if row.balance is not None else None,
                                    updated_at=row.latest.isoformat()+'Z' if row.latest else None)

    length = (q.end - q.start).days + 1
    previous_start = q.start - timedelta(days=length)
    current, previous = Totals(), Totals()
    shops = {key: Totals() for key in selected}
    compared = [key for key in dict.fromkeys(q.compare) if key in selected]
    active, prior_active = set(), set()
    dates = {}
    for offset in range(length):
        day = q.start + timedelta(days=offset)
        dates.setdefault(period(day, q.grain), []).append(day)
    trend = {key: Totals() for key in dates}
    lines = {key: {identity: Totals() for identity in compared} for key in dates}
    if selected:
        for row in db.execute(facts.where(Ad.environment_id.in_(selected.keys()), Ad.currency == q.currency,
                              Ad.stat_date.between(previous_start, q.end)).execution_options(yield_per=1000)):
            key = row.environment_id
            if row.stat_date < q.start:
                previous.add(row)
                if row.cost:
                    prior_active.add(key)
                continue
            if row.cost:
                active.add(key)
            current.add(row)
            shops[key].add(row)
            bucket = period(row.stat_date, q.grain)
            trend[bucket].add(row)
            if key in lines[bucket]:
                lines[bucket][key].add(row)

    rows = [dict(**shop, **shops[key].metrics(),
                 share=shops[key].cost / current.cost if current.cost and shops[key].covered else None)
            for key, shop in selected.items()]
    rows.sort(key=lambda r: (r["cost"] is None, -(r["cost"] or 0)))
    points = [dict(start=days[0], end=days[-1], expected=len(days)*len(rows), **trend[key].metrics(),
                   lines={i: v.metrics() for i, v in lines[key].items()}) for key, days in dates.items()]
    return dict(options=options, currencies=sorted(currencies), rows=rows, points=points, days=length,
                previous_start=previous_start, previous_end=q.start-timedelta(days=1),
                summary=dict(**current.metrics(), active=len(active) if current.covered else None),
                previous=dict(**previous.metrics(), active=len(prior_active) if previous.covered else None))
