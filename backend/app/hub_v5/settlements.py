"""Order settlements scoped to a matrix environment and its current operator."""
import hashlib
from collections import defaultdict
from datetime import date, timedelta, timezone
from decimal import Decimal, localcontext

from sqlalchemy import and_, func, or_, select

from ..finance_import import SheetChoice
from ..models import HubAgent, User
from ..supply_common import digest
from . import permissions, service as s
from .models import (
    MatrixAccess, MatrixDevice, MatrixEnvironment, MatrixItem, MatrixRun,
    MatrixSettlementLine, MatrixSettlementOrder, MatrixSettlementSync,
)
from .schemas import REPORTS_TASK, RunInput, SETTLEMENT_TASK, SettlementPreviewInput
from .settlement_import import parse_report

DAY = timedelta(days=1)
EXPORT_WINDOW_DAYS = 90
REPORT_ZONE = timezone(timedelta(hours=8))


def environment(db, actor, identity):
    row = db.scalar(s.environment_query(db, actor).where(MatrixEnvironment.id == identity))
    if not row:
        s.fail("环境不可访问", 404)
    if s.environment_site(row) != "MY" or row.shop_type != "cross_border":
        s.fail("结算单目前仅支持马来西亚跨境店", 422)
    return row


def scope(model, company, owner, environment_id):
    return (model.company_id == company, model.owner_id == owner, model.environment_id == environment_id)


def sync_state(db, company, owner, environment_id):
    return db.scalar(select(MatrixSettlementSync).where(*scope(MatrixSettlementSync, company, owner, environment_id)))


def run_items(actor, identity, *prefixes, include_collection_reports=False):
    sources = [MatrixRun.idempotency_key.startswith(prefix) for prefix in (prefixes or ("settlement-sync-",))]
    if include_collection_reports:
        sources.append(and_(MatrixItem.result["collect_reports"].as_boolean().is_(True),
                            or_(MatrixItem.collection_status == "committed", MatrixItem.status == "running")))
    return select(MatrixItem).join(MatrixRun, MatrixRun.id == MatrixItem.run_id).where(
        MatrixItem.company_id == actor.company_id, MatrixRun.company_id == actor.company_id, MatrixItem.environment_id == identity,
        MatrixItem.shop_type == "cross_border", MatrixRun.owner_id == actor.id,
        or_(*sources),
    )


def has_capability(db, actor, env, task=SETTLEMENT_TASK):
    query = select(MatrixDevice).join(HubAgent, HubAgent.id == MatrixDevice.agent_id).join(
        MatrixAccess, MatrixAccess.agent_id == HubAgent.id,
    ).where(
        MatrixAccess.environment_id == env.id, MatrixAccess.available.is_(True),
        HubAgent.company_id == actor.company_id, HubAgent.user_id == actor.id, HubAgent.is_active.is_(True),
        MatrixDevice.hub_identity == env.hub_identity,
    )
    local_id = db.info.get("matrix_local_agent_id")
    if local_id:
        query = query.where(MatrixDevice.agent_id == local_id)
    return any(s.device_supports(device, task, "MY", env.container_code) for device in db.scalars(query))


def bounds(today, state):
    if state:
        covered = min(state.covered_through, today)
        begin = max(state.covered_from, covered - 6 * DAY) if state.synced_at else min(covered + DAY, today)
    else:
        begin = today - (EXPORT_WINDOW_DAYS - 1) * DAY
    result = []
    while begin <= today:
        end = min(begin + (EXPORT_WINDOW_DAYS - 1) * DAY, today)
        result.append({"start": begin.isoformat(), "end": end.isoformat()})
        begin = end + DAY
    return result


def save_report(db, company, owner, environment_id, parsed):
    incoming, sources, metadata = parsed
    counts = {"created": 0, "updated": 0, "unchanged": 0, **metadata}
    order_numbers = sorted({number for number, _, _ in incoming})
    orders = {}
    for offset in range(0, len(order_numbers), 400):
        query = select(MatrixSettlementOrder).where(
            *scope(MatrixSettlementOrder, company, owner, environment_id),
            MatrixSettlementOrder.order_number.in_(order_numbers[offset:offset + 400]),
        )
        orders.update((order.order_number, order) for order in db.scalars(query))
    for number in order_numbers:
        if number not in orders:
            order = MatrixSettlementOrder(company_id=company, owner_id=owner, environment_id=environment_id,
                                          order_number=number)
            db.add(order)
            orders[number] = order
    db.flush()

    order_ids = [order.id for order in orders.values()]
    existing = {}
    for offset in range(0, len(order_ids), 400):
        query = select(MatrixSettlementLine).where(MatrixSettlementLine.order_id.in_(order_ids[offset:offset + 400]))
        existing.update(((line.order_id, line.statement_number, line.sku_number), line) for line in db.scalars(query))
    for key, values in incoming.items():
        number, statement, sku = key
        order_id = orders[number].id
        line = existing.get((order_id, statement, sku))
        details = sources[key]
        if line is None:
            line = MatrixSettlementLine(order_id=order_id, statement_number=statement, sku_number=sku)
            db.add(line)
            counts["created"] += 1
        elif (line.settled_on, line.currency, line.revenue, line.settlement, line.source_details) == (*values, details):
            counts["unchanged"] += 1
            continue
        else:
            counts["updated"] += 1
        line.settled_on, line.currency, line.revenue, line.settlement = values
        line.source_details = details
    return counts


def money_totals(lines):
    amounts = defaultdict(lambda: [Decimal(0), Decimal(0)])
    with localcontext() as context:
        context.prec = 64
        for line in lines:
            amounts[line.currency][0] += line.revenue
            amounts[line.currency][1] += line.settlement
    return [{"currency": currency, "revenue": format(revenue, "f"), "settlement": format(settlement, "f")}
            for currency, (revenue, settlement) in sorted(amounts.items())]


def order_view(order, lines):
    statements = defaultdict(list)
    for line in lines:
        statements[(line.settled_on, line.statement_number)].append(line)
    return {
        "id": order.id, "order_number": order.order_number, "latest_settled_on": max((line.settled_on for line in lines), default=None),
        "totals": money_totals(lines),
        "statements": [
            {"statement_number": number, "settled_on": day, "totals": money_totals(group),
             "skus": [{"sku_number": line.sku_number, "currency": line.currency, "revenue": format(line.revenue, "f"),
                       "settlement": format(line.settlement, "f")} for line in group]}
            for (day, number), group in sorted(statements.items(), reverse=True)
        ],
    }


def lines_by_order(db, orders):
    lines = defaultdict(list)
    if orders:
        for line in db.scalars(select(MatrixSettlementLine).where(MatrixSettlementLine.order_id.in_([o.id for o in orders]))
                              .order_by(MatrixSettlementLine.sku_number, MatrixSettlementLine.id)):
            lines[line.order_id].append(line)
    return lines


def settlement_status(db, actor, env):
    identity = env.id
    state = sync_state(db, actor.company_id, actor.id, identity)
    latest = run_items(actor, identity)
    item = db.scalar(latest.where(MatrixItem.status.in_(["queued", "running"])).order_by(MatrixItem.id.desc()).limit(1))
    if not item:
        item = db.scalar(latest.order_by(MatrixItem.id.desc()).limit(1))
    sync = None
    if item:
        receipt = item.result.get("settlement_sync", {})
        status = s.export_result(item, [SETTLEMENT_TASK], item.status)
        sync = {"id": item.run_id, "status": status, "stage": item.stage,
                "error": (item.error or "").removeprefix("RuntimeError: ") if status != "succeeded" else None,
                "saved_batches": len(receipt.get("batches", [])), "total_batches": len(receipt.get("windows", []))}
    return {"synced_at": s.instant(state.synced_at) if state else None, "covered_through": state.covered_through if state else None,
            "sync_supported": has_capability(db, actor, env), "sync": sync}


def list_orders(db, actor, identity, page, size):
    env = environment(db, actor, identity)
    query = select(MatrixSettlementOrder).where(*scope(MatrixSettlementOrder, actor.company_id, actor.id, identity),
        select(MatrixSettlementLine.id).where(MatrixSettlementLine.order_id == MatrixSettlementOrder.id).exists())
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    latest_day = select(func.max(MatrixSettlementLine.settled_on)).where(MatrixSettlementLine.order_id == MatrixSettlementOrder.id)
    orders = db.scalars(query.order_by(latest_day.scalar_subquery().desc(), MatrixSettlementOrder.id.desc())
                        .offset((page - 1) * size).limit(size)).all()
    lines = lines_by_order(db, orders)
    return {"orders": [order_view(order, lines[order.id]) for order in orders], "total": total, **settlement_status(db, actor, env)}


def start_sync(db, actor, identity, key, *, prefix="settlement-sync-", preview_type=SettlementPreviewInput):
    if not key or not 8 <= len(key) <= 128:
        s.fail("缺少有效 Idempotency-Key", 422)
    s.guard(db, actor.company_id)
    s.enabled(db, actor.company_id)
    environment(db, actor, identity)
    run_key = prefix + digest(key)
    previous = db.scalar(select(MatrixRun).where(MatrixRun.company_id == actor.company_id, MatrixRun.owner_id == actor.id,
                                                 MatrixRun.idempotency_key == run_key))
    if previous:
        if [target["id"] for target in previous.frozen["environments"]] != [identity]:
            s.fail("幂等键已用于其他店铺")
        return {"run_id": previous.id}
    active = db.scalar(run_items(actor, identity, prefix).where(MatrixItem.status.in_(["queued", "running"]))
                       .order_by(MatrixItem.id.desc()).limit(1))
    if active:
        return {"run_id": active.run_id}
    preview = s.manual_preview(db, actor, preview_type(environment_ids=[identity]), commit=False)
    if preview["errors"]:
        s.fail("、".join(preview["errors"]), 422)
    db.flush()
    batch = preview["batches"][0]
    run = s.create_run(db, actor, None, RunInput(preview_token=batch["preview_token"], expected_revision=batch["revision"]),
                       run_key, commit=False)
    db.commit()
    return {"run_id": run["id"]}


def agent_scope(db, agent, identity, credentials, task=SETTLEMENT_TASK):
    item, _, run = s.checked_attempt(db, agent, identity, credentials)
    s.enabled(db, agent.company_id)
    owner = db.get(User, run.owner_id)
    permissions.require_tasks(db, owner, run.frozen["config"]["tasks"])
    tasks = run.frozen["config"]["tasks"]
    during_collection = "shop.collect" in tasks and item.result.get("collect_reports") is True
    if item.result.get("retransmit_only") or (tasks not in ([task], [REPORTS_TASK]) and not during_collection):
        s.fail("运行未包含对应的报表同步任务", 403)
    env = environment(db, owner, item.environment_id)
    if env.revision != s.frozen_target(run, item)["revision"]:
        s.fail("执行环境已变化，请重新同步")
    if during_collection and item.collection_status != "committed":
        s.fail("请先保存店铺采集数据")
    if (tasks == [REPORTS_TASK] or during_collection) and task == SETTLEMENT_TASK and not item.result.get("order_sync"):
        s.fail("请先完成订单报表导入")
    return item, run


def prepare(db, agent, identity, credentials):
    item, run = agent_scope(db, agent, identity, credentials)
    sync = item.result.get("settlement_sync")
    if not sync:
        state = sync_state(db, agent.company_id, run.owner_id, item.environment_id)
        now = s.utcnow().replace(tzinfo=timezone.utc).astimezone(REPORT_ZONE).date()
        sync = {"windows": bounds(now, state), "batches": [], "complete": False}
        item.result = {**item.result, "settlement_sync": sync}
    db.commit()
    return {"windows": sync["windows"], "next_batch": len(sync["batches"])}


def checked_report(data, sheet_name=None, window=None):
    try:
        return parse_report(data, sheet_name, window)
    except SheetChoice as exc:
        if window:
            s.fail("导出文件包含多个订单明细工作表", 422)
        s.fail({"message": str(exc), "sheets": exc.sheets}, 409)
    except ValueError as exc:
        s.fail(str(exc), 422)


def commit_batch(db, agent, identity, credentials, index, data):
    item, run = agent_scope(db, agent, identity, credentials)
    sync = item.result.get("settlement_sync")
    if not sync or not 0 <= index < len(sync["windows"]):
        s.fail("未找到本次结算导出区间", 422)
    checksum = hashlib.sha256(data).hexdigest()
    if index < len(sync["batches"]):
        previous = sync["batches"][index]
        if previous["digest"] != checksum:
            s.fail("已保存的导出批次与重传文件不一致")
        return previous["counts"]
    if index != len(sync["batches"]):
        s.fail("请按顺序提交结算导出文件")
    window = sync["windows"][index]
    left, right = (date.fromisoformat(window[key]) for key in ("start", "end"))
    # 解包和解析不占用矩阵公司锁，保存前重新核对领取凭证及批次。
    db.rollback()
    parsed = checked_report(data, window=(left, right))
    item, run = agent_scope(db, agent, identity, credentials)
    sync = item.result["settlement_sync"]
    if index < len(sync["batches"]):
        previous = sync["batches"][index]
        if previous["digest"] != checksum:
            s.fail("已保存的导出批次与重传文件不一致")
        return previous["counts"]
    counts = save_report(db, agent.company_id, run.owner_id, item.environment_id, parsed)
    complete = index + 1 == len(sync["windows"])
    state = sync_state(db, agent.company_id, run.owner_id, item.environment_id)
    if state is None:
        state = MatrixSettlementSync(company_id=agent.company_id, owner_id=run.owner_id, environment_id=item.environment_id,
                                     covered_from=left, covered_through=right)
        db.add(state)
    else:
        state.covered_through = max(state.covered_through, right)
    if complete:
        state.synced_at = s.utcnow()
    item.result = {**item.result, "settlement_sync": {
        **sync, "batches": [*sync["batches"], {"digest": checksum, "counts": counts}], "complete": complete,
    }}
    s.event(db, item, "settlements.batch_saved", {"batch": index + 1, "total": len(sync["windows"]), **counts})
    db.commit()
    return counts


def import_file(db, actor, identity, data, sheet_name):
    environment(db, actor, identity)
    parsed = checked_report(data, sheet_name=sheet_name)
    if not parsed[0]:
        s.fail("没有可导入的订单数据", 422)
    s.guard(db, actor.company_id)
    s.enabled(db, actor.company_id)
    environment(db, actor, identity)
    counts = save_report(db, actor.company_id, actor.id, identity, parsed)
    s.audit(db, actor, "settlements.import", identity, counts)
    db.commit()
    return counts
