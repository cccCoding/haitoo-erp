"""采集包暂存和原子发布；真实0、未知和旧数据分别处理。"""
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
from sqlalchemy import select
from .models import MatrixCollection, MatrixEnvironment, MatrixPart, MatrixShop, MatrixItem, MatrixRun
from . import service as s
from .schemas import ManualPreviewInput, RunInput
from ..models import User
from .service import checked_attempt, fail, utcnow, event, frozen_target
from ..supply_common import digest

# orders 与快照窗口一致，表示最近7个完整自然日的订单数；缺失时保持未知。
METRICS = {"gmv", "visitors7d", "orders", "orders_total", "orders_to_ship", "violations_score", "shop_status"}
PRODUCT_SYNC_PREFIX = "product-sync-"


def product_environment(db, actor, identity):
    environment = db.scalar(s.environment_query(db, actor).where(MatrixEnvironment.id == identity))
    if not environment:
        fail("环境不可访问", 404)
    return environment


def product_sync_items(db, actor, identity):
    ids = s.environment_items(db, [identity], actor).where(MatrixRun.idempotency_key.startswith(PRODUCT_SYNC_PREFIX))
    return select(MatrixItem).where(MatrixItem.id.in_(ids)).order_by(MatrixItem.id.desc()).limit(1)


def product_sync_view(item):
    return {"id": item.run_id, "status": item.status, "stage": item.stage,
            "error": (item.error or "").removeprefix("RuntimeError: ") or None,
            "snapshot_committed": item.collection_status == "committed"}


def product_sync_status(db, actor, identity):
    product_environment(db, actor, identity)
    query = product_sync_items(db, actor, identity)
    item = db.scalar(query.where(MatrixItem.status.in_(s.ACTIVE))) or db.scalar(query)
    return product_sync_view(item) if item else None


def start_product_sync(db, actor, identity, key):
    if not key or not 8 <= len(key) <= 128:
        fail("缺少有效 Idempotency-Key", 422)
    s.guard(db, actor.company_id)
    s.enabled(db, actor.company_id)
    env = product_environment(db, actor, identity)
    run_key = PRODUCT_SYNC_PREFIX + digest(key)
    previous = db.scalar(select(MatrixRun).where(MatrixRun.company_id == actor.company_id,
        MatrixRun.owner_id == actor.id, MatrixRun.idempotency_key == run_key))
    if previous:
        s.require_local_agent(db, previous.agent_id)
        target = previous.frozen["environments"][0]
        if (target["id"], target["shop_type"]) != (identity, env.shop_type):
            fail("幂等键已用于其他店铺")
        item = db.scalar(select(MatrixItem).where(MatrixItem.run_id == previous.id))
        return product_sync_view(item)
    active = db.scalar(product_sync_items(db, actor, identity).where(MatrixItem.status.in_(s.ACTIVE)))
    if active:
        return product_sync_view(active)
    preview = s.manual_preview(db, actor, ManualPreviewInput(tasks=["shop.collect"], environment_ids=[identity]),
                               products_only=True, commit=False)
    if preview["errors"]:
        fail("；".join(preview["errors"]), 422)
    db.flush()
    batch = preview["batches"][0]
    run = s.create_run(db, actor, None, RunInput(preview_token=batch["preview_token"], expected_revision=batch["revision"]),
                       run_key, commit=False)
    result = product_sync_view(db.get(MatrixItem, run["items"][0]["id"]))
    db.commit()
    return result


def part(db, kind, parent_id, number, count, values):
    if not 0 <= number < count: fail("分片编号越界", 422)
    checksum = digest(values)
    old = db.scalar(select(MatrixPart).where(MatrixPart.kind == kind, MatrixPart.parent_id == parent_id, MatrixPart.number == number))
    if old:
        if old.digest != checksum: fail("分片重传内容不一致")
    else:
        db.add(MatrixPart(kind=kind, parent_id=parent_id, number=number, digest=checksum, payload=values))
    return checksum


def parts(db, kind, parent_id, count):
    rows = db.scalars(select(MatrixPart).where(MatrixPart.kind == kind, MatrixPart.parent_id == parent_id).order_by(MatrixPart.number)).all()
    if [r.number for r in rows] != list(range(count)): fail("采集包缺少分片")
    return rows


def without_sku_specs(product):
    skus = product.get("skus", [])
    if not any("name" in sku for sku in skus):
        return product
    return {**product, "skus": [{key: value for key, value in sku.items() if key != "name"} for sku in skus]}


def create(db, agent, item_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    if "shop.collect" not in run.frozen["config"]["tasks"]: fail("任务不含采集")
    s.require_collection_step(item, run, "products")
    shop = db.get(MatrixShop, item.shop_id) if item.shop_id else None
    h = payload.header
    shop_type = frozen_target(run, item).get('shop_type', 'cross_border')
    if not shop or shop.shop_type != shop_type or (getattr(h.identity, 'shop_type', None) or 'cross_border') != shop_type:
        fail('采集包店铺类型与执行环境不一致')
    if hasattr(h.identity, "environment_id"):
        if not shop or shop.site != h.identity.site or shop.environment_id != item.environment_id or h.identity.environment_id != item.environment_id:
            fail("采集包与执行环境不一致")
    elif not shop or shop.environment_id is not None or (shop.site, shop.external_id) != (h.identity.site, h.identity.external_id):
        fail("快照店铺身份未确认")
    header = h.model_dump(mode="json")
    if h.section_observed_at is None:
        # 旧连接器的内容摘要不包含分项时间。
        header.pop("section_observed_at")
    elif any(stamp > h.observed_at for stamp in h.section_observed_at.values()):
        fail("分项采集时间不能晚于快照时间", 422)
    if header['identity'].get('shop_type') is None:
        header['identity'].pop('shop_type', None)
    if set(header["metrics"]) - METRICS: fail("快照包含未允许指标", 422)
    for key, val in header["metrics"].items():
        if val is None or key == "shop_status": continue
        try:
            number = Decimal(str(val))
            if not number.is_finite() or number < 0: raise ValueError()
            if key in {"orders", "orders_total"} and number != number.to_integral_value(): raise ValueError()
        except (ValueError, InvalidOperation): fail("指标值无效", 422)
    if header["metrics"].get("shop_status") not in {None, "normal", "abnormal", "unknown"}: fail("店铺状态无效", 422)
    old = db.scalar(select(MatrixCollection).where(MatrixCollection.item_id == item.id, MatrixCollection.content_hash == payload.content_hash))
    if old:
        if (old.header != header or old.part_count != payload.part_count
                or old.quality.get("part_size") != payload.part_size):
            fail("采集包幂等内容不一致")
        return old
    if payload.part_size and payload.part_count != max(1, math.ceil(h.expected_count / payload.part_size)):
        fail("分片数量与商品数量不一致", 422)
    row = MatrixCollection(company_id=agent.company_id, item_id=item.id, shop_id=shop.id,
        content_hash=payload.content_hash, part_count=payload.part_count, header=header,
        quality={"part_size": payload.part_size} if payload.part_size else {})
    db.add(row); db.flush()
    item.collection_status = "staged"
    return row


def validate_window(header):
    analysis = header.get("collection_kind") == "product_analysis"
    try:
        tz = ZoneInfo(header["timezone"])
        observed = datetime.fromisoformat(header["observed_at"].replace("Z", "+00:00"))
        start = datetime.fromisoformat(header["window_start"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(header["window_end"].replace("Z", "+00:00"))
        if any(d.tzinfo is None for d in (observed,start,end)): raise ValueError()
        expected_end = observed.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        if analysis: expected_end += timedelta(days=1)
        expected_start = expected_end - timedelta(days=30 if analysis else 7)
        if start != expected_start or end != expected_end or observed > datetime.now(timezone.utc)+timedelta(minutes=5): raise ValueError()
    except (ValueError, KeyError):
        fail("统计窗口必须是采集时所在店铺时区的最近30天（含今天）" if analysis else "统计窗口必须是采集时所在店铺时区的最近7个完整自然日", 422)


def commit(db, agent, item_id, collection_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    s.require_collection_step(item, run, "products")
    row = db.get(MatrixCollection, collection_id)
    if not row or row.company_id != agent.company_id or row.item_id != item.id: fail("采集包不存在", 404)
    if row.status == "committed":
        return {**snapshot_view(db, row), "report_skip_reason": item.result.get("report_skip_reason")}
    collection_parts = parts(db, "collection", row.id, row.part_count)
    products = [product for segment in collection_parts for product in segment.payload]
    if digest({"header": row.header, "products": products}) != row.content_hash: fail("采集包摘要不一致", 422)
    h = row.header
    management = h.get("collection_kind") == "product_management"
    analysis = h.get("collection_kind") == "product_analysis"
    if management:
        if h["window_start"] is not None or h["window_end"] is not None: fail("商品管理页不能声明流量时间窗口", 422)
        observed = datetime.fromisoformat(h["observed_at"].replace("Z", "+00:00"))
        if observed > datetime.now(timezone.utc) + timedelta(minutes=5): fail("采集时间不能晚于当前时间", 422)
    else:
        validate_window(h)
    issue = None
    required = ("identity", "products") if management else ("identity", "products", "traffic")
    if not h["complete"] or any(h["sections"].get(s) != "completed" for s in required):
        issue = "必需采集分区不完整"
    if len(products) != h["expected_count"] or len({p["external_id"] for p in products}) != len(products): issue = "商品总数或分页完整性不一致"
    if management or analysis:
        if h["on_sale_count"] != len(products) or any(not p.get("active") for p in products): issue = "在售商品数量与完整列表不一致"
        if management and (h["sections"].get("traffic") != "unsupported" or any(p.get("impressions") is not None or p.get("clicks") is not None for p in products)): issue = "商品管理页浏览次数不能冒充曝光或点击"
        for p in products:
            skus = p.get("skus", [])
            if "views" not in p or p["views"] is None and p.get("views_reason") != "商品管理页未提供浏览次数（--）": issue = "商品浏览次数缺失"
            if p.get("sku_count") != len(skus) or not skus: issue = "SKU 明细与页面数量不一致"
            if len({("id",s["external_id"]) if s.get("external_id") else ("spec",s.get("name"),s.get("seller_sku")) for s in skus}) != len(skus): issue = "商品包含重复 SKU 明细"
    if analysis:
        for p in products:
            traffic=(p.get('impressions'),p.get('clicks'),p.get('sales_count'))
            if p.get('traffic_reason'):
                if any(value is not None for value in (*traffic,p.get('gmv'))):
                    issue='商品分析缺失原因与指标不一致'
            elif any(value is None for value in traffic):
                issue='商品分析指标缺失且未提供原因'
    elif not management and any(p.get("impressions") is None or p.get("clicks") is None for p in products if p.get("active", True)):
        issue = "在架商品核心流量缺失"
    shop = db.get(MatrixShop, row.shop_id)
    old = db.get(MatrixCollection, shop.snapshot_id) if shop.snapshot_id else None
    previous = old.header["expected_count"] if old else None
    if not products and not (h["empty_verified"] and h["total_verified"]): issue = "空店缺少完整分页及真实0证明"
    if previous and len(products) < previous * .2 and not h["total_verified"]: issue = "商品数量异常下降，需核对完整性"
    if issue:
        row.status, row.quality = "validation_failed", {**row.quality, "reason": issue, "previous_count": previous, "observed_count": len(products)}
        item.collection_status = "validation_failed"
        event(db, item, "collection.rejected", row.quality)
        db.commit(); fail(issue, 422)
    if old and datetime.fromisoformat(row.header["observed_at"].replace("Z", "+00:00")) < datetime.fromisoformat(old.header["observed_at"].replace("Z", "+00:00")):
        fail("旧采集包不能覆盖更新快照", 422 if run.frozen["config"].get("collection_steps") else 409)
    # 旧连接器的规格字段参与上传摘要校验，发布快照时去除。
    for segment in collection_parts:
        stripped = [without_sku_specs(product) for product in segment.payload]
        if stripped != segment.payload:
            segment.payload = stripped
    previous_orders_total = None
    previous_orders_at = None
    if h["metrics"].get("orders_total") is None and (run.frozen["config"].get("products_only") or run.frozen["config"].get("collection_steps")):
        previous_snapshot = s.own_snapshot(db, db.get(User, run.owner_id), shop.id)
        if previous_snapshot:
            previous_orders_total = previous_snapshot.header["metrics"].get("orders_total", previous_snapshot.quality.get("previous_orders_total"))
            previous_orders_at = order_observed_at(previous_snapshot)
    row.status, row.committed_at = "committed", utcnow()
    summary = summarize(products)
    if management:
        summary.update({k: None for k in ("impressions", "clicks", "ctr", "with_impressions", "zero_impressions", "exposure_ratio")})
    row.quality = {**{key: row.quality[key] for key in ("part_size",) if key in row.quality},
        "complete": True, "count": len(products), "summary": summary,
        "optional_errors": [section for section in ("metrics", "health") if h["sections"].get(section) == "failed"]}
    if previous_orders_total is not None:
        # 商品同步不会重新读取订单总数，沿用上次店铺采集的数量。
        row.quality = {**row.quality, "previous_orders_total": previous_orders_total, "previous_orders_at": previous_orders_at}
    shop.snapshot_id = row.id
    item.collection_status = "committed"
    if run.frozen["config"].get("collection_steps"):
        item.result = {**item.result, "products_saved_at": s.instant(row.committed_at).isoformat()}
    report_skip_reason = None
    if item.result.get("collect_reports") is True:
        if h["sections"].get("metrics") == "completed" and h["metrics"].get("orders_total") == 0:
            report_skip_reason = "全部订单总数为 0"
        item.result = {**item.result, "report_skip_reason": report_skip_reason}
    event(db, item, "collection.committed", {"snapshot_id": row.id, "count": len(products)})
    db.commit()
    return {**snapshot_view(db, row), "report_skip_reason": report_skip_reason}


def summarize(products):
    active = [p for p in products if p.get("active", True)]
    imp = sum(p["impressions"] for p in active) if all(p.get("impressions") is not None for p in active) else None
    clicks = sum(p["clicks"] for p in active) if all(p.get("clicks") is not None for p in active) else None
    with_imp = sum(p["impressions"] > 0 for p in active) if imp is not None else None
    covered = [p for p in active if p.get("impressions") is not None and p.get("clicks") is not None]
    # 商品管理页明确返回“--”的商品按无浏览统计。
    views_complete = all(p.get("views") is not None or p.get("views_reason") == "商品管理页未提供浏览次数（--）" for p in active)
    with_views = sum((p.get("views") or 0) > 0 for p in active) if views_complete else None
    sales_covered = [p for p in active if p.get("sales_count") is not None]
    with_sales = sum(p["sales_count"] > 0 for p in active) if all(p.get("sales_count") is not None for p in active) else None
    gmv_covered = [p for p in active if p.get("gmv") is not None]
    gmv = format(sum((Decimal(p["gmv"]) for p in gmv_covered), Decimal("0")), "f") if gmv_covered else None
    return {"gmv":gmv,"gmv_covered":len(gmv_covered),"analysis_summary_version":2,"sales_covered":len(sales_covered),
        "known_sell_through_rate":sum(p["sales_count"]>0 for p in sales_covered)/len(sales_covered) if sales_covered else None,
        "traffic_covered":len(covered),"traffic_unknown":len(active)-len(covered),
        "known_impressions":sum(p["impressions"] for p in covered),"known_clicks":sum(p["clicks"] for p in covered),
        "view_counts_version": 2, "with_views": with_views, "zero_views": len(active) - with_views if with_views is not None else None,
        "sell_through_rate": with_sales / len(active) if active and with_sales is not None else None,
        "active": len(active), "views_covered": sum(p.get("views") is not None for p in active), "views": sum(p["views"] for p in active) if all(p.get("views") is not None for p in active) else None,
        "sku_count": sum(p["sku_count"] for p in active) if all(p.get("sku_count") is not None for p in active) else None,
        "with_impressions": with_imp, "zero_impressions": len(active)-with_imp if with_imp is not None else None,
        "impressions": imp, "clicks": clicks, "ctr": clicks / imp if imp and clicks is not None else None,
        "exposure_ratio": with_imp / len(active) if active and with_imp is not None else None}


def order_observed_at(row):
    if row.header["metrics"].get("orders_total") is None and "previous_orders_total" in row.quality:
        return row.quality.get("previous_orders_at")
    return row.header.get("section_observed_at", {}).get("orders")


def snapshot_view(db, row):
    if not row: return None
    summary = row.quality.get("summary")
    analysis = row.header.get("collection_kind") == "product_analysis"
    if summary is None or summary.get("view_counts_version") != 2 or analysis and summary.get("analysis_summary_version") != 2:
        calculated = summarize([p for r in db.scalars(select(MatrixPart).where(MatrixPart.kind == "collection", MatrixPart.parent_id == row.id)) for p in r.payload])
        summary = {**calculated, **(summary or {})}
        summary.update({key: calculated[key] for key in ("view_counts_version", "with_views", "zero_views")})
        if analysis:
            summary.update({key:calculated[key] for key in ("gmv","gmv_covered","analysis_summary_version","sales_covered","known_sell_through_rate","traffic_covered","traffic_unknown","known_impressions","known_clicks")})
    if analysis:
        summary={**summary,"sell_through_rate":summary.get("known_sell_through_rate")}
        if summary.get("traffic_covered",0)>0:
            impressions,clicks=summary["known_impressions"],summary["known_clicks"]
            summary.update(impressions=impressions,clicks=clicks,ctr=clicks/impressions if impressions else None)
    observed = datetime.fromisoformat(row.header["observed_at"].replace("Z", "+00:00"))
    metrics = row.header["metrics"]
    if "previous_orders_total" in row.quality:
        metrics = {"orders_total": row.quality["previous_orders_total"], **metrics}
    from .service import instant
    times = row.header.get("section_observed_at", {})
    return {"section_observed_at": {"products": times.get("products"), "analysis": times.get("analysis"),
                                    "orders": order_observed_at(row)},
        "id": row.id, "observed_at": row.header["observed_at"], "committed_at": instant(row.committed_at), "window_start": row.header["window_start"],
        "window_end": row.header["window_end"], "timezone": row.header["timezone"], "site": row.header["identity"]["site"],
        "shop_type": row.header['identity'].get('shop_type', 'cross_border'),
        "collection_kind": row.header.get("collection_kind", "analytics"), "on_sale_count": row.header.get("on_sale_count"),
        "currency": "MYR" if row.header["identity"]["site"] == "MY" else "IDR",
        "gmv_scope":"all_products" if row.header["metrics"].get("gmv") is not None else "on_sale", "quality": row.quality, "sections": row.header["sections"],
        "reasons": row.header["reasons"], "stale": datetime.now(timezone.utc)-observed > timedelta(hours=24),
        **summary, **metrics}
