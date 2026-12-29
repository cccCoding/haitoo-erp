"""店铺广告概览按日覆盖，财务仅接收有效绑定下的一份 Cost。"""
from datetime import date, timedelta, datetime
from decimal import Decimal
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field
from sqlalchemy import select

from ..finance_match import valid
from ..models import FinanceAdCost, FinanceLink, User
from . import permissions, service as s
from .models import MatrixAdDaily, MatrixEnvironment, MatrixShop
from .schemas import AttemptInput, Input

Amount = Annotated[Decimal, Field(ge=0, max_digits=24, decimal_places=6)]


class AdDay(Input):
    stat_date: date
    cost: Amount
    sku_orders: int = Field(strict=True, ge=0, le=2147483647)
    gross_revenue: Amount
    cost_per_order: Amount | None
    roi: Amount | None


class AdReport(AttemptInput):
    seller_id: str = Field(pattern=r"^[1-9][0-9]{0,29}$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    timezone: str = Field(min_length=1, max_length=64)
    balance: Decimal | None = Field(default=None, max_digits=24, decimal_places=6)
    rows: list[AdDay] = Field(min_length=8, max_length=366)


def scope(company, shop, environment):
    return select(MatrixAdDaily).where(MatrixAdDaily.company_id == company,
        MatrixAdDaily.matrix_shop_id == shop, MatrixAdDaily.environment_id == environment)


def sync_costs(db, link, start=None, end=None):
    # 调用方已锁定公司。多成员命中同一日期时只取最近一次有效采集。
    if not link.sync_ads or not valid(db, link):
        return
    source = scope(link.company_id, link.matrix_shop_id, link.environment_id)
    costs = select(FinanceAdCost).where(FinanceAdCost.company_id == link.company_id,
                                        FinanceAdCost.shop_id == link.shop_id)
    if start is not None:
        source = source.where(MatrixAdDaily.stat_date.between(start, end))
        costs = costs.where(FinanceAdCost.cost_date.between(start, end))
    latest = {}
    for row in db.scalars(source.order_by(MatrixAdDaily.updated_at, MatrixAdDaily.item_id)):
        latest[row.stat_date, row.currency] = row
    if not latest:
        return
    existing = {(c.cost_date, c.currency): c for c in db.scalars(costs)}
    for key, row in latest.items():
        target = existing.get(key)
        if target is None:
            db.add(FinanceAdCost(company_id=link.company_id, shop_id=link.shop_id, matrix_shop_id=link.matrix_shop_id,
                                 cost_date=row.stat_date, currency=row.currency, amount=row.cost))
        elif target.matrix_shop_id == link.matrix_shop_id:
            target.amount = row.cost


def save(db, agent, identity, report):
    item, _, run = s.checked_attempt(db, agent, identity, report)
    s.require_collection_step(item, run, "ads")
    permissions.require_tasks(db, db.get(User, agent.user_id), ["shop.collect"])
    if s.collection_step_done(item, "ads"):
        return {"persisted": True}
    env = db.get(MatrixEnvironment, item.environment_id)
    shop = db.get(MatrixShop, item.shop_id) if item.shop_id else None
    target = s.frozen_target(run, item)
    if (run.stop_requested or not shop or shop.company_id != item.company_id or env.shop_id != shop.id
            or env.revision != target["revision"] or shop.environment_id != env.id
            or shop.shop_type != env.shop_type or shop.site != s.environment_site(env)
            or shop.verified_seller_id not in (None, report.seller_id)):
        s.fail("广告所属店铺或任务状态变化，请核对环境")
    try:
        zone = ZoneInfo(report.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        s.fail("广告时区无效", 422)
    start, end = report.rows[0].stat_date, report.rows[-1].stat_date
    days = run.frozen["config"]["ad_range"]
    if (len(report.rows) != days + 1 or any(row.stat_date != start + timedelta(days=i)
            for i, row in enumerate(report.rows)) or end > datetime.now(zone).date()):
        s.fail("广告日期缺失或范围不匹配", 422)
    query = scope(item.company_id, shop.id, env.id)
    reference = db.scalar(query.limit(1))
    if reference and (reference.seller_id != report.seller_id or reference.timezone != report.timezone
                      or reference.currency != report.currency):
        s.fail("广告店铺身份、时区或币种与历史记录不一致，请核对环境")
    current = {r.stat_date: r for r in db.scalars(query.where(MatrixAdDaily.owner_id == run.owner_id,
                  MatrixAdDaily.stat_date.between(start, end), MatrixAdDaily.currency == report.currency))}
    now = s.utcnow()
    for day in report.rows:
        row = current.get(day.stat_date)
        if row is None:
            row = MatrixAdDaily(company_id=item.company_id, owner_id=run.owner_id, matrix_shop_id=shop.id,
                environment_id=env.id, seller_id=report.seller_id, currency=report.currency, timezone=report.timezone)
            db.add(row)
        for name, value in day.model_dump().items():
            setattr(row, name, value)
        row.item_id, row.updated_at = item.id, now
    db.flush()
    link = db.scalar(select(FinanceLink).where(FinanceLink.company_id == item.company_id,
        FinanceLink.matrix_shop_id == shop.id, FinanceLink.environment_id == env.id))
    if link:
        sync_costs(db, link, start, end)
    # 余额是本次采集的账户快照，不按报表天数复制，也不写入财务成本。
    item.result = {**item.result, "ads_saved_at": now.isoformat(), "ads_count": len(report.rows),
                   "ads_balance": str(report.balance) if report.balance is not None else None}
    s.event(db, item, "collection.ads", {"message": f"广告概览已保存 {start} 至 {end}，共 {len(report.rows)} 天"})
    db.commit()
    return {"persisted": True}


def daily(db, actor, environment, days):
    env = db.scalar(s.environment_query(db, actor).where(MatrixEnvironment.id == environment))
    if not env:
        s.fail("环境不可访问", 404)
    query = scope(actor.company_id, env.shop_id, env.id).where(MatrixAdDaily.owner_id == actor.id)
    latest = db.scalar(query.order_by(MatrixAdDaily.stat_date.desc()).limit(1))
    if not latest:
        return {"items": []}
    end = datetime.now(ZoneInfo(latest.timezone)).date()
    rows = db.scalars(query.where(MatrixAdDaily.stat_date.between(end - timedelta(days=days), end))
                      .order_by(MatrixAdDaily.stat_date.desc()))
    return {"currency": latest.currency, "timezone": latest.timezone,
            "items": [AdDay.model_validate(row, from_attributes=True).model_dump(mode="json") for row in rows]}
