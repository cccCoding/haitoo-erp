"""Order settlements scoped to a matrix environment and its current operator."""
import hashlib
from collections import defaultdict
from datetime import date, timedelta, timezone
from decimal import Decimal, localcontext

from sqlalchemy import String, and_, func, or_, select

from ..finance_import import SheetChoice
from ..models import HubAgent, User
from ..supply_common import digest
from . import permissions, service as s
from .models import (
    MatrixAccess, MatrixDevice, MatrixEnvironment, MatrixItem, MatrixLocalSettlementLine, MatrixRun,
    MatrixSettlementLine, MatrixSettlementOrder, MatrixSettlementSync, MatrixShop,
)
from .schemas import ORDERS_TASK, REPORTS_TASK, RunInput, SETTLEMENT_TASK, SettlementPreviewInput
from .settlement_import import parse_report

DAY = timedelta(days=1)
EXPORT_WINDOW_DAYS = 90
REPORT_ZONE = timezone(timedelta(hours=8))


def environment(db, actor, identity, *, require_profile=True):
    row = db.scalar(s.environment_query(db, actor).where(MatrixEnvironment.id == identity))
    if not row:
        s.fail("环境不可访问", 404)
    site = s.environment_site(row)
    if site not in (None, "MY"):
        s.fail("订单和结算报表仅支持马来西亚环境", 422)
    if require_profile and (site is None or row.shop_type not in s.SHOP_TYPES):
        s.fail("请先设置站点和店铺类型", 422)
    return row


def scope(model, company, owner, env):
    return (model.company_id == company, model.owner_id == owner, model.environment_id == env.id,
            model.shop_type == env.shop_type)


def sync_state(db, company, owner, env):
    return db.scalar(select(MatrixSettlementSync).where(*scope(MatrixSettlementSync, company, owner, env)))


def run_items(actor, env, *prefixes, include_collection_reports=False):
    sources = [MatrixRun.idempotency_key.startswith(prefix) for prefix in (prefixes or ("settlement-sync-",))]
    if include_collection_reports:
        sources.append(and_(MatrixItem.result["collect_reports"].as_boolean().is_(True),
                            or_(MatrixItem.collection_status == "committed", MatrixItem.status == "running")))
        steps = MatrixRun.frozen["config"]["collection_steps"].cast(String)
        sources.append(or_(steps.contains('"orders"'), steps.contains('"settlements"')))
    return select(MatrixItem).join(MatrixRun, MatrixRun.id == MatrixItem.run_id).where(
        MatrixItem.company_id == actor.company_id, MatrixRun.company_id == actor.company_id, MatrixItem.environment_id == env.id,
        MatrixItem.shop_type == env.shop_type, MatrixRun.owner_id == actor.id,
        or_(*sources),
    )


def has_capability(db, actor, env, task=SETTLEMENT_TASK):
    key = s.profile_key({"site": s.environment_site(env), "shop_type": env.shop_type})
    if not key:
        return False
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
    return any(s.device_supports(device, task, key, env.container_code) for device in db.scalars(query))


def latest_settled_on(db, company, owner, env):
    model = line_model(env)
    return db.scalar(select(func.max(model.settled_on)).join(
        MatrixSettlementOrder, MatrixSettlementOrder.id == model.order_id
    ).where(*scope(MatrixSettlementOrder, company, owner, env)))


def report_today():
    return s.utcnow().replace(tzinfo=timezone.utc).astimezone(REPORT_ZONE).date()


def bounds(today, selection, latest=None):
    if selection == "incremental" and latest:
        begin = min(latest, today) - 6 * DAY
    else:
        days = EXPORT_WINDOW_DAYS if selection == "incremental" else selection
        begin = today - (days - 1) * DAY
    result = []
    while begin <= today:
        end = min(begin + (EXPORT_WINDOW_DAYS - 1) * DAY, today)
        result.append({"start": begin.isoformat(), "end": end.isoformat()})
        begin = end + DAY
    return result


def line_model(env):
    return MatrixLocalSettlementLine if env.shop_type == "local" else MatrixSettlementLine


def save_report(db, company, owner, env, parsed):
    incoming, sources, metadata = parsed
    counts = {"created": 0, "updated": 0, "unchanged": 0, **metadata}
    order_numbers = sorted({number for number, _, _ in incoming})
    orders = {}
    for offset in range(0, len(order_numbers), 400):
        query = select(MatrixSettlementOrder).where(
            *scope(MatrixSettlementOrder, company, owner, env),
            MatrixSettlementOrder.order_number.in_(order_numbers[offset:offset + 400]),
        )
        orders.update((order.order_number, order) for order in db.scalars(query))
    for number in order_numbers:
        if number not in orders:
            order = MatrixSettlementOrder(company_id=company, owner_id=owner, environment_id=env.id,
                                          shop_type=env.shop_type, order_number=number)
            db.add(order)
            orders[number] = order
    db.flush()

    order_ids = [order.id for order in orders.values()]
    model = line_model(env)
    local = env.shop_type == "local"
    existing = {}
    for offset in range(0, len(order_ids), 400):
        query = select(model).where(model.order_id.in_(order_ids[offset:offset + 400]))
        for line in db.scalars(query):
            dimensions = (line.settled_on, line.currency) if local else (line.statement_number, line.sku_number)
            existing[(line.order_id, *dimensions)] = line
    for key, values in incoming.items():
        number, *dimensions = key
        order_id = orders[number].id
        line = existing.get((order_id, *dimensions))
        details = sources[key]
        if line is None:
            if local:
                line = MatrixLocalSettlementLine(order_id=order_id)
            else:
                statement, sku = dimensions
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
    from ..finance_sync import enqueue
    enqueue(db, company, env.id, order_numbers, settlements=True)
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
    local = order.shop_type == "local"
    statements = defaultdict(list)
    for line in lines:
        statements[(line.settled_on, None if local else line.statement_number)].append(line)
    return {
        "id": order.id, "order_number": order.order_number, "latest_settled_on": max((line.settled_on for line in lines), default=None),
        "totals": money_totals(lines),
        "statements": [
            {"statement_number": number, "settled_on": day, "totals": money_totals(group),
             "skus": [] if local else [{"sku_number": line.sku_number, "currency": line.currency, "revenue": format(line.revenue, "f"),
                       "settlement": format(line.settlement, "f")} for line in group]}
            for (day, number), group in sorted(statements.items(), reverse=True)
        ],
    }


def lines_by_order(db, orders, env):
    lines = defaultdict(list)
    if orders:
        model = line_model(env)
        sort = model.currency if env.shop_type == "local" else model.sku_number
        for line in db.scalars(select(model).where(model.order_id.in_([o.id for o in orders])).order_by(sort, model.id)):
            lines[line.order_id].append(line)
    return lines


def settlement_status(db, actor, env):
    state = sync_state(db, actor.company_id, actor.id, env)
    latest = run_items(actor, env)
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
            "latest_settled_on": latest_settled_on(db, actor.company_id, actor.id, env),
            "sync_supported": has_capability(db, actor, env), "sync": sync}


def list_orders(db, actor, identity, page, size):
    env = environment(db, actor, identity, require_profile=False)
    model = line_model(env)
    query = select(MatrixSettlementOrder).where(*scope(MatrixSettlementOrder, actor.company_id, actor.id, env),
        select(model.id).where(model.order_id == MatrixSettlementOrder.id).exists())
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    latest_day = select(func.max(model.settled_on)).where(model.order_id == MatrixSettlementOrder.id)
    orders = db.scalars(query.order_by(latest_day.scalar_subquery().desc(), MatrixSettlementOrder.id.desc())
                        .offset((page - 1) * size).limit(size)).all()
    lines = lines_by_order(db, orders, env)
    return {"orders": [order_view(order, lines[order.id]) for order in orders], "total": total, **settlement_status(db, actor, env)}


def start_sync(db, actor, identity, key, *, settlement_range=None, prefix="settlement-sync-", preview_type=SettlementPreviewInput):
    if not key or not 8 <= len(key) <= 128:
        s.fail("缺少有效 Idempotency-Key", 422)
    s.guard(db, actor.company_id)
    s.enabled(db, actor.company_id)
    env = environment(db, actor, identity)
    run_key = prefix + digest(key)
    previous = db.scalar(select(MatrixRun).where(MatrixRun.company_id == actor.company_id, MatrixRun.owner_id == actor.id,
                                                 MatrixRun.idempotency_key == run_key))
    if previous:
        targets = previous.frozen["environments"]
        if len(targets) != 1 or (targets[0]["id"], targets[0].get("shop_type", "cross_border")) != (identity, env.shop_type):
            s.fail("幂等键已用于其他店铺")
        if settlement_range is not None and previous.frozen["config"].get("settlement_range", "incremental") != settlement_range:
            s.fail("幂等键已用于其他结算范围")
        return {"run_id": previous.id}
    active = db.scalar(run_items(actor, env, prefix).where(MatrixItem.status.in_(["queued", "running"]))
                       .order_by(MatrixItem.id.desc()).limit(1))
    if active:
        if settlement_range is not None and db.get(MatrixRun, active.run_id).frozen["config"].get("settlement_range", "incremental") != settlement_range:
            s.fail("当前店铺正在同步其他结算范围，请等待完成")
        return {"run_id": active.run_id}
    preview = s.manual_preview(db, actor, preview_type(environment_ids=[identity], settlement_range=settlement_range), commit=False)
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
    explicit = run.frozen["config"].get("collection_steps")
    during_collection = "shop.collect" in tasks and item.result.get("collect_reports") is True
    if explicit:
        s.require_collection_step(item, run, "orders" if task == ORDERS_TASK else "settlements")
    if item.result.get("retransmit_only") or (not explicit and tasks not in ([task], [REPORTS_TASK]) and not during_collection):
        s.fail("运行未包含对应的报表同步任务", 403)
    env = environment(db, owner, item.environment_id)
    if env.revision != s.frozen_target(run, item)["revision"] or env.shop_type != item.shop_type:
        s.fail("执行环境已变化，请重新同步")
    if env.shop_type == "local":
        shop = db.get(MatrixShop, item.shop_id) if item.shop_id else None
        if (not shop or shop.id != env.shop_id or shop.company_id != agent.company_id
                or shop.environment_id != env.id or shop.shop_type != "local" or not shop.verified_seller_id):
            s.fail("请先确认本土店的平台身份", 403)
    if during_collection and item.collection_status != "committed":
        s.fail("请先保存店铺采集数据")
    if (tasks == [REPORTS_TASK] or during_collection) and task == SETTLEMENT_TASK and not item.result.get("order_sync"):
        s.fail("请先完成订单报表导入")
    return item, run, env


def prepare(db, agent, identity, credentials):
    item, run, env = agent_scope(db, agent, identity, credentials)
    sync = item.result.get("settlement_sync")
    if not sync:
        selection = run.frozen["config"].get("settlement_range", "incremental")
        latest = latest_settled_on(db, agent.company_id, run.owner_id, env) if selection == "incremental" else None
        sync = {"windows": bounds(report_today(), selection, latest), "batches": [], "complete": False}
        item.result = {**item.result, "settlement_sync": sync}
    db.commit()
    return {"windows": sync["windows"], "next_batch": len(sync["batches"])}


def checked_report(data, sheet_name=None, window=None, *, shop_type):
    try:
        return parse_report(data, sheet_name, window, shop_type=shop_type)
    except SheetChoice as exc:
        if window:
            s.fail("导出文件包含多个订单明细工作表", 422)
        s.fail({"message": str(exc), "sheets": exc.sheets}, 409)
    except ValueError as exc:
        s.fail(str(exc), 422)


def commit_batch(db, agent, identity, credentials, index, data):
    item, run, env = agent_scope(db, agent, identity, credentials)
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
    shop_type = env.shop_type
    # 解包和解析不占用矩阵公司锁，保存前重新核对领取凭证及批次。
    db.rollback()
    parsed = checked_report(data, window=(left, right), shop_type=shop_type)
    item, run, env = agent_scope(db, agent, identity, credentials)
    sync = item.result["settlement_sync"]
    if index < len(sync["batches"]):
        previous = sync["batches"][index]
        if previous["digest"] != checksum:
            s.fail("已保存的导出批次与重传文件不一致")
        return previous["counts"]
    counts = save_report(db, agent.company_id, run.owner_id, env, parsed)
    complete = index + 1 == len(sync["windows"])
    state = sync_state(db, agent.company_id, run.owner_id, env)
    if state is None:
        state = MatrixSettlementSync(company_id=agent.company_id, owner_id=run.owner_id, environment_id=item.environment_id,
                                     shop_type=env.shop_type, covered_from=left, covered_through=right)
        db.add(state)
    else:
        state.covered_from = min(state.covered_from, left)
        state.covered_through = max(state.covered_through, right)
    if complete:
        state.synced_at = s.utcnow()
    item.result = {**item.result, "settlement_sync": {
        **sync, "batches": [*sync["batches"], {"digest": checksum, "counts": counts}], "complete": complete,
        **({"synced_at": s.instant(state.synced_at).isoformat()} if complete else {}),
    }}
    s.event(db, item, "settlements.batch_saved", {"batch": index + 1, "total": len(sync["windows"]), **counts})
    db.commit()
    return counts


def import_file(db, actor, identity, data, sheet_name):
    shop_type = environment(db, actor, identity).shop_type
    parsed = checked_report(data, sheet_name=sheet_name, shop_type=shop_type)
    if not parsed[0]:
        s.fail("没有可导入的订单数据", 422)
    s.guard(db, actor.company_id)
    s.enabled(db, actor.company_id)
    env = environment(db, actor, identity)
    if env.shop_type != shop_type:
        s.fail("店铺类型已变化，请重新导入")
    counts = save_report(db, actor.company_id, actor.id, env, parsed)
    s.audit(db, actor, "settlements.import", identity, counts)
    db.commit()
    return counts
