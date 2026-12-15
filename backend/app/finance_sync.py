"""矩阵结算到财务的单向、可重放同步。只读取结算行。"""
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, localcontext

from sqlalchemy import select, exists

from .hub_v5.models import (MatrixEnvironment, MatrixShop, MatrixSettlementOrder as Source,
                            MatrixSettlementLine, MatrixLocalSettlementLine)
from .models import (Company, FinanceOrder, FinanceBill, FinanceLink,
                     FinanceSyncJob, FinanceDispute)
from .finance_match import route_orders, record

logger = logging.getLogger(__name__)
PAGE = 400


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


def enqueue(db, company, environment_id, numbers):
    if numbers:
        shop = db.scalar(select(FinanceLink.shop_id).where(
            FinanceLink.company_id == company, FinanceLink.environment_id == environment_id))
        if shop:
            db.add(FinanceSyncJob(company_id=company, shop_id=shop, numbers=sorted(numbers)))


def snapshot(bills):
    return sorted([[b.settlement_id, b.sku_id, b.currency, str(b.settlement), str(b.revenue),
                    b.source_details, b.matrix_shop_id] for b in bills])


def merge_lines(lines, local, owner):
    # 相同维度重复采集只取一份，冲突时优先使用所选账号。
    groups = defaultdict(list)
    for (a, b), choices in sorted(lines.items()):
        row = choices.get(owner) or choices[min(choices)]
        groups[("", "", row.currency) if local else (a, b, row.currency)].append(row)
    return [[a, b, currency, str(sum(r.settlement for r in rows)), str(sum(r.revenue for r in rows)),
             [{**detail, "currency": currency, "sku_id": b, "settled_on": r.settled_on.isoformat()}
              for r in rows for detail in (r.source_details or [])]]
            for (a, b, currency), rows in groups.items()]


def apply_lines(db, order, bills, incoming, link):
    existing = {(b.settlement_id, b.sku_id): b for b in bills}
    for statement, sku, currency, amount, revenue, details in incoming:
        legacy = existing.pop((statement, ""), None) if sku else None
        if legacy:
            db.delete(legacy)
        bill = existing.get((statement, sku))
        if not bill:
            bill = FinanceBill(order_id=order.id, settlement_id=statement, sku_id=sku)
            db.add(bill)
        bill.matrix_shop_id = link.matrix_shop_id
        bill.currency, bill.settlement, bill.revenue = currency, Decimal(amount), Decimal(revenue)
        bill.source_details = details


def sync_page(db, link, numbers, model):
    local = model is MatrixLocalSettlementLine
    data = defaultdict(lambda: defaultdict(dict))
    for number, owner, line in db.execute(select(Source.order_number, Source.owner_id, model)
            .join(model, model.order_id == Source.id).where(*source_scope(link), Source.order_number.in_(numbers))):
        key = (line.settled_on, line.currency) if local else (line.statement_number, line.sku_number)
        data[number][key][owner] = line
    orders = {o.order_number: o for o in db.scalars(select(FinanceOrder).where(
        FinanceOrder.company_id == link.company_id, FinanceOrder.shop_id == link.shop_id,
        FinanceOrder.order_number.in_(numbers)))}
    bills = defaultdict(list)
    for b in db.scalars(select(FinanceBill).where(FinanceBill.order_id.in_([o.id for o in orders.values()]))):
        bills[b.order_id].append(b)
    disputes = {d.order_number: d for d in db.scalars(select(FinanceDispute).where(
        FinanceDispute.shop_id == link.shop_id, FinanceDispute.order_number.in_(numbers)))}
    for n in data:
        if n not in orders:
            orders[n] = FinanceOrder(company_id=link.company_id, shop_id=link.shop_id, order_number=n)
            db.add(orders[n])
    db.flush()
    conflicts = 0
    for number, lines in data.items():
        order = orders[number]
        old = bills[order.id]
        current = {(b.settlement_id, b.sku_id): b for b in old}
        differing = [group for group in lines.values() if len({
            (r.currency, r.settlement, r.revenue, r.settled_on) for r in group.values()}) > 1]
        owners = sorted({k for group in differing for k in group})
        choices = {str(k): merge_lines(lines, local, k) for k in (owners or [0])}
        incoming = next(iter(choices.values()))
        conflict = bool(owners) or (local and len(incoming) > 1)
        for a, b, currency, amount, revenue, _ in incoming:
            prior = current.get((a, b))
            if b and (a, "") in current:
                # 旧版跨境汇总只能在完整金额一致时自动升级为 SKU 明细。
                before = [r for r in old if r.settlement_id == a]
                after = [r for r in incoming if r[0] == a]
                if ({r.currency for r in before} != {currency} or {r[2] for r in after} != {currency}
                        or sum(r.settlement for r in before) != sum(Decimal(r[3]) for r in after)
                        or sum(r.revenue for r in before) != sum(Decimal(r[4]) for r in after)
                        or not {r.sku_id for r in before if r.sku_id}.issubset({r[1] for r in after})):
                    conflict = True
            if prior and prior.matrix_shop_id != link.matrix_shop_id and (
                    prior.currency, prior.settlement, prior.revenue) != (currency, Decimal(amount), Decimal(revenue)):
                conflict = True
        dispute = disputes.get(number)
        if conflict:
            options = dict(current=snapshot(old), choices=choices)
            if not dispute:
                dispute = FinanceDispute(company_id=link.company_id, shop_id=link.shop_id,
                                          order_number=number, options=options)
                db.add(dispute)
            elif dispute.options != options:
                dispute.options, dispute.decision = options, None
            if not dispute.decision:
                conflicts += 1
            continue
        if dispute:
            db.delete(dispute)
        apply_lines(db, order, old, incoming, link)
    db.flush()
    result = route_orders(db, link.company_id, list(data))
    record(db, link.company_id, 0, link.shop_id, "matrix", dict(
        summary=f"检查 {len(data)} 单，账单冲突 {conflicts} 单，补配 ERP {sum(sum(v.values()) for v in result['shops'].values())} 单"))


def source_scope(link):
    return (Source.company_id == link.company_id, Source.environment_id == link.environment_id,
            Source.shop_type == link.identity["type"])


def process(db, job):
    link = db.get(FinanceLink, job.shop_id)
    if not link or link.company_id != job.company_id:
        db.delete(job)
        return
    if not valid(db, link):
        link.error = "店铺身份或类型已变化，已暂停同步"
        db.delete(job)
        return
    model = MatrixLocalSettlementLine if link.identity["type"] == "local" else MatrixSettlementLine
    if job.numbers is None:
        numbers = list(db.scalars(select(Source.order_number).where(*source_scope(link),
            Source.order_number > job.cursor, exists().where(model.order_id == Source.id))
            .distinct().order_by(Source.order_number).limit(PAGE)))
    else:
        numbers = job.numbers[:PAGE]
    if numbers:
        with localcontext() as ctx:
            ctx.prec = 64
            sync_page(db, link, numbers, model)
    if len(numbers) == PAGE and (job.numbers is None or len(job.numbers) > PAGE):
        if job.numbers is None:
            job.cursor = numbers[-1]
        else:
            job.numbers = job.numbers[PAGE:]
        job.attempts = 0
    else:
        link.synced_at = datetime.utcnow()
        db.delete(job)
    link.error = ""


def run_jobs(factory):
    with factory() as db:
        jobs = db.execute(select(FinanceSyncJob.id, FinanceSyncJob.company_id).where(
            FinanceSyncJob.due <= datetime.utcnow()).order_by(FinanceSyncJob.id).limit(4)).all()
    for key, company in jobs:
        with factory() as db:
            try:
                db.scalar(select(Company.id).where(Company.id == company).with_for_update())
                job = db.get(FinanceSyncJob, key)
                if job and job.company_id == company and job.due <= datetime.utcnow():
                    process(db, job)
                    db.commit()
            except Exception:
                db.rollback()
                logger.exception("财务结算同步失败 job=%s", key)
                db.scalar(select(Company.id).where(Company.id == company).with_for_update())
                job = db.get(FinanceSyncJob, key)
                if job and job.company_id == company:
                    job.attempts += 1
                    job.due = datetime.utcnow() + timedelta(seconds=5 * 2 ** min(job.attempts, 9))
                    link = db.get(FinanceLink, job.shop_id)
                    if link:
                        link.error = "同步失败，等待自动重试"
                    db.commit()
