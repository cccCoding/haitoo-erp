"""按当前连接器可访问的环境汇总秒杀快照，不触发平台采集。"""
from collections import Counter
from datetime import timedelta

from sqlalchemy import String, and_, case, func, or_, select

from . import flash_sales as flash, service as s
from .models import (MatrixEnvironment as Env, MatrixFlashActivity as Activity,
                     MatrixFlashRenewal as Renewal, MatrixFlashSnapshot as Snapshot,
                     MatrixItem as Item, MatrixRun as Run, MatrixShop, MatrixDevice, MatrixFire)


def visible_environments(db, actor):
    # closed 是已有的封店标记，inactive 表示手动关闭。未设置状态的店铺仍可见。
    return s.environment_query(db, actor).where(or_(
        Env.activity_status.is_(None), Env.activity_status.not_in(("inactive", "closed"))))


def visible_items(db, actor):
    ids = visible_environments(db, actor).with_only_columns(Env.id).order_by(None)
    return select(Item.id).where(Item.company_id == actor.company_id, Item.environment_id.in_(ids))


def coverage(row, observed):
    if not observed:
        return "missing"
    if row and row.ongoing:
        if row.ongoing == row.soon and row.undated and not (row.first_start and row.first_start <= row.last_end):
            return "unknown"
        if row.ongoing == row.soon and (not row.scheduled or (row.first_start and row.first_start > row.last_end)):
            return "risk"
        return "covered"
    if row and row.scheduled:
        return "covered"
    return "unknown" if row and row.unknown else "gap"


def query(db, actor, p):
    now = s.utcnow()
    state = flash.display_state(now)
    active = state == "ongoing"
    scheduled = state == "scheduled"

    def expiring(hours):
        return and_(active, Activity.ends_at <= now + timedelta(hours=hours))

    soon = expiring(p.hours)
    recent_expired = and_(state == "expired", Activity.ends_at.between(now - timedelta(hours=72), now))
    company = actor.company_id
    agent = db.info.get("matrix_local_agent_id")
    device = db.scalar(select(MatrixDevice).where(MatrixDevice.agent_id == agent)) if agent else None
    scope = visible_environments(db, actor).add_columns(MatrixShop.name, Snapshot.observed_at).outerjoin(
        MatrixShop, and_(MatrixShop.id == Env.shop_id, MatrixShop.company_id == company)).outerjoin(
        Snapshot, and_(Snapshot.environment_id == Env.id, Snapshot.company_id == company, Snapshot.shop_type == Env.shop_type))
    envs = db.execute(scope).all()
    selected = None if p.environment_ids is None else set(p.environment_ids)
    ids = [env.id for env, _, _ in envs if selected is None or env.id in selected]
    busy = set(db.scalars(select(Item.environment_id).where(Item.company_id == company,
        Item.environment_id.in_(ids), Item.status.in_(["running", "queued"]))))
    base = select(Activity).join(Env, Env.id == Activity.environment_id).where(
        Activity.company_id == company, Activity.environment_id.in_(ids), Activity.shop_type == Env.shop_type,
        Activity.present.is_(True))

    def count(condition):
        return func.count(case((condition, 1)))

    # 每个来源活动最多一条续期记录，只有已发布后继才算续期成功。
    published = and_(Renewal.activity_id == Activity.id, Renewal.company_id == company, Renewal.stage == "published")
    totals = base.outerjoin(Renewal, published).with_only_columns(Activity.environment_id, count(active).label("ongoing"),
        count(expiring(24)).label("due_24h"), count(recent_expired).label("expired_72h"),
        count(and_(recent_expired, Renewal.id.is_(None))).label("unrenewed_72h"),
        count(scheduled).label("scheduled"), count(soon).label("soon"), count(state == "unknown").label("unknown"),
        count(and_(scheduled, Activity.starts_at.is_(None))).label("undated"),
        func.min(case((scheduled, Activity.starts_at))).label("first_start"),
        func.max(case((active, Activity.ends_at))).label("last_end"),
        func.min(case((active, Activity.ends_at))).label("next_end")).group_by(Activity.environment_id)
    stats = {r.environment_id: r for r in db.execute(totals)}
    shops, options, matches = [], [], []
    term = p.search.strip()
    for env, name, observed in envs:
        site = s.environment_site(env)
        key = s.PROFILE_KEYS.get((site, env.shop_type))
        option = dict(id=env.id, name=name or env.name, environment=env.name, code=env.container_code,
                      site=site, group=env.group_name, shop_type=env.shop_type)
        options.append(option)
        if selected is not None and env.id not in selected:
            continue
        if term and any(term.casefold() in str(option[k]).casefold() for k in ("name", "environment", "code")):
            matches.append(env.id)
        row = stats.get(env.id)
        shops.append(dict(**option, observed=s.instant(observed), coverage=coverage(row, observed),
            ongoing=row.ongoing if row else 0, scheduled=row.scheduled if row else 0, soon=row.soon if row else 0,
            due_24h=row.due_24h if row else 0, expired_72h=row.expired_72h if row else 0,
            unrenewed_72h=row.unrenewed_72h if row else 0,
            next_end=s.instant(row.next_end) if row else None, busy=env.id in busy,
            supported=bool(key and (not device or s.device_supports(device, flash.COLLECT_TASK, key, env.container_code)))))

    own = and_(Run.owner_id == actor.id, Run.company_id == company, Run.agent_id == agent if agent else True)
    attention = or_(Renewal.stage == "unknown", and_(Item.status == "awaiting_attention",
                    Renewal.stage.not_in(["published", "cancelled", "skipped"])))
    result = case((attention, "attention"), (Renewal.id.is_(None), "none"),
                  (Renewal.stage.in_(flash.TERMINAL), Renewal.stage), else_="running")
    listing = base.outerjoin(Renewal, Renewal.activity_id == Activity.id).outerjoin(
        Item, Item.id == Renewal.item_id).outerjoin(Run, Run.id == Item.run_id)
    response = dict(as_of=s.instant(now), options=options, shops=shops,
                    attention=db.scalar(listing.where(attention).with_only_columns(func.count())),
                    items=[], total=0)
    if p.shops_only:
        return response
    # 顶部统计保留店铺范围的总数，表格和跨页选择再叠加覆盖状态。
    filtered_ids = [row["id"] for row in shops if not p.coverage or
                    (row["ongoing"] > 0 if p.coverage == "active" else row["coverage"] == p.coverage)]
    if p.coverage:
        listing = listing.where(Activity.environment_id.in_(filtered_ids))
    candidates = flash.renewal_candidate_query(db, actor).with_only_columns(Activity.id).correlate(None)
    eligible = and_(state != "unknown", Activity.environment_id.not_in(busy), Activity.id.in_(candidates))
    if p.activity_ids is not None:
        listing = listing.where(Activity.id.in_(p.activity_ids))
    if p.status == "expired_unrenewed":
        listing = listing.where(recent_expired, or_(Renewal.id.is_(None), Renewal.stage != "published"))
    elif p.status == "expired" and not (p.start or p.end):
        listing = listing.where(recent_expired)
    elif p.status:
        listing = listing.where(soon if p.status == "soon" else state == p.status)
    if p.renewal:
        listing = listing.where(eligible if p.renewal == "eligible" else result == p.renewal)
    if term:
        listing = listing.where(or_(Activity.environment_id.in_(matches), Activity.name.contains(term, autoescape=True),
                                    Activity.external_id.contains(term, autoescape=True)))
    if p.start and p.end and p.start > p.end:
        s.fail("结束时间范围无效", 422)
    if p.start:
        listing = listing.where(Activity.ends_at >= flash.utc(p.start))
    if p.end:
        listing = listing.where(Activity.ends_at <= flash.utc(p.end))
    response["total"] = db.scalar(listing.with_only_columns(func.count()))
    if p.selection and response["total"] > 1000:
        s.fail("单次最多选择 1000 个活动，请按店铺或结束时间分批选择", 422)
    if p.order == "default":
        priority = case((active, 0), (scheduled, 1), (state == "expired", 2), (state == "terminated", 3), else_=4)
        ordering = (priority, case((state.in_(flash.ACTIVE_FOR_RENEWAL), Activity.ends_at)), Activity.ends_at.desc())
    else:
        ordering = (Activity.ends_at if p.order == "asc" else Activity.ends_at.desc(),)
    if p.grouped and not p.selection:
        # 先按匹配活动的最早到期时间排店铺，再取本页各店的活动，不让活动分页拆散店铺。
        shop = Activity.environment_id
        earliest = func.min(case((active, Activity.ends_at)))
        grouped = listing.with_only_columns(shop).group_by(shop)
        shop_order = (earliest.is_(None), earliest, func.min(Activity.ends_at))
        if p.status in ("expired", "expired_unrenewed") and p.order == "desc":
            shop_order = (func.max(Activity.ends_at).desc(),)
        matched = list(db.scalars(grouped.order_by(*shop_order, shop)))
        # 空店没有活动行。仅在未限制活动条件时补齐，并且搜索必须匹配店铺本身。
        if p.include_empty and not (p.status or p.renewal or p.start or p.end or p.activity_ids is not None):
            existing = set(matched)
            names = set(matches)
            matched.extend(i for i in filtered_ids if i not in existing and (not term or i in names))
        response["matched_shops"] = matched
        response["shop_total"] = len(matched)
        page_ids = matched[(p.page - 1) * p.page_size:p.page * p.page_size]
        groups = {identity: dict(shop=identity, ids=[], eligible_ids=[]) for identity in page_ids}
        response["groups"] = list(groups.values())
        # 只传回组内选择所需的 ID，完整行按每家店的展开数量加载。
        keys = listing.with_only_columns(shop, Activity.id, eligible).where(shop.in_(page_ids))
        visible = []
        for identity, activity_id, allowed in db.execute(keys.order_by(shop, *ordering, Activity.id)):
            group = groups[identity]
            group["ids"].append(activity_id)
            if allowed:
                group["eligible_ids"].append(activity_id)
            if len(group["ids"]) <= p.group_limits.get(identity, 20):
                visible.append(activity_id)
        listing = listing.where(Activity.id.in_(visible))
    listing = listing.order_by(*ordering)
    if not p.selection and not p.grouped:
        listing = listing.offset((p.page - 1) * p.page_size).limit(p.page_size)
    for a, status, stage, allowed, renewal, run_id, item_id in db.execute(listing.order_by(Activity.id).add_columns(
            state, result, eligible, Renewal, case((own, Run.id)), case((own, Item.id)))):
        response["items"].append(dict(id=a.id, shop=a.environment_id, name=a.name, external=a.external_id,
            status=status, start=s.instant(a.starts_at), end=s.instant(a.ends_at), renewal=stage,
            eligible=bool(allowed), run_id=run_id, item_id=item_id, stage=renewal.stage if renewal else None,
            successor=renewal.new_activity_id if renewal else None, error=renewal.error if renewal and run_id else None))
    return response


def history(db, actor, operation, page, run_id=None, environment_ids=None):
    tasks = Run.frozen["config"]["tasks"].cast(String)
    renew = tasks.contains(f'"{flash.TASK}"')
    collect = tasks.contains(f'"{flash.COLLECT_TASK}"')
    # 同一运行如包含两种任务，只列一次，按续期活动统计。
    match = {"all": or_(renew, collect), "sync": and_(collect, ~renew), "renew": renew}[operation]
    agent = db.info.get("matrix_local_agent_id")
    visible = visible_items(db, actor)
    if environment_ids is not None:
        visible = visible.where(Item.environment_id.in_(environment_ids))
    runs = select(Run.id, Run.created_at, Run.status, renew.label("renew")).where(Run.owner_id == actor.id,
        Run.company_id == actor.company_id, Run.agent_id == agent if agent else True,
        match,
        Run.id.in_(select(Item.run_id).where(Item.id.in_(visible))))
    if run_id is not None:
        runs = runs.where(Run.id == run_id)
    rows = db.execute(runs.order_by(Run.created_at.desc(), Run.id.desc()).offset((page - 1) * 20).limit(20)).all()
    ids = [r.id for r in rows]
    scheduled = set(db.scalars(select(MatrixFire.run_id).where(MatrixFire.run_id.in_(ids))))
    # 仅加载台账需要的结果，避免历史采集、刊登内容进入进度轮询。
    fields = [Item.id, Item.run_id, Item.environment_id, Item.status]
    renewal_ids = {r.id for r in rows if r.renew}
    if renewal_ids:
        fields.append(Item.result["flash_sale"].label("summary"))
    items = [dict(id=i.id, run=i.run_id, environment_id=i.environment_id, status=i.status,
                  result={"flash_sale": i.summary or {}} if i.run_id in renewal_ids else {})
             for i in db.execute(select(*fields).where(Item.id.in_(visible), Item.run_id.in_(ids)))]
    if renewal_ids:
        flash.add_run_results(db, {"tasks": [flash.TASK], "items": [i for i in items if i["run"] in renewal_ids]}, actor.company_id)
    records = []
    for run in rows:
        group = [i for i in items if i["run"] == run.id]
        counts = Counter(i["status"] for i in group) if not run.renew else Counter(
            r["status"] for i in group for r in i["flash_sale_results"])
        records.append(dict(id=run.id, created=s.instant(run.created_at), scheduled=run.id in scheduled,
            operation="renew" if run.renew else "sync", status=run.status, shops=len(group),
            done=sum(i["status"] not in ("queued", "running") for i in group),
            counts=counts, total=sum(counts.values())))
    return dict(items=records, total=db.scalar(runs.with_only_columns(func.count())))
