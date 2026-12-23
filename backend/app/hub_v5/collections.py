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


def start_product_sync(db, actor, identity, key, scope=None):
    steps = ["product_list", "analysis"] if scope == "both" else [scope] if scope else None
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
        if previous.frozen["config"].get("collection_steps") != steps:
            fail("幂等键已用于其他同步范围")
        target = previous.frozen["environments"][0]
        if (target["id"], target["shop_type"]) != (identity, env.shop_type):
            fail("幂等键已用于其他店铺")
        item = db.scalar(select(MatrixItem).where(MatrixItem.run_id == previous.id))
        return product_sync_view(item)
    active = db.scalar(product_sync_items(db, actor, identity).where(MatrixItem.status.in_(s.ACTIVE)))
    if active:
        if db.get(MatrixRun, active.run_id).frozen["config"].get("collection_steps") != steps:
            fail("已有其他范围的商品同步正在执行，请等待完成后再同步")
        return product_sync_view(active)
    preview = s.manual_preview(db, actor, ManualPreviewInput(tasks=["shop.collect"], environment_ids=[identity], collection_steps=steps),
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


def package_step(run, header):
    if header.get("collection_kind") == "analysis_only":
        return "analysis"
    if header.get("collection_kind") == "product_management" and "product_list" in (run.frozen["config"].get("collection_steps") or []):
        return "product_list"
    return "products"


def source_ids(row):
    if not row:
        return {}
    if "sources" in row.quality:
        return row.quality["sources"]
    # 旧版合并快照的两个分区可分别沿用。
    sources = {"products": row.id}
    if row.header.get("collection_kind") == "product_analysis":
        sources["analysis"] = row.id
    return sources


def snapshot_products(db, row):
    sources = source_ids(row)
    base, analysis = sources.get("products"), sources.get("analysis")
    if not base:
        return []
    products = [p for part in parts(db, "collection", base, db.get(MatrixCollection, base).part_count) for p in part.payload]
    if not analysis or analysis == base:
        return products
    fields = ("impressions", "clicks", "sales_count", "gmv", "traffic_reason")
    by_id = {p["external_id"]: p for part in parts(db, "collection", analysis, db.get(MatrixCollection, analysis).part_count)
             for p in part.payload}
    merged = []
    for product in products:
        metrics = by_id.get(product["external_id"], {"traffic_reason": "商品分析分页未匹配到该商品"})
        merged.append({**product, **{key: metrics.get(key) for key in fields}})
    return merged


def compose_sections(db, row, previous, section):
    sources = {**source_ids(previous), section: row.id}
    times = {}
    for name, identity in sources.items():
        header = db.get(MatrixCollection, identity).header
        times[name] = header.get("section_observed_at", {}).get(name) or header["observed_at"]
    old_time = (previous.quality.get("times") or previous.header.get("section_observed_at", {})).get(section) if previous else None
    if previous and section in source_ids(previous) and datetime.fromisoformat(times[section]) < datetime.fromisoformat(old_time or previous.header["observed_at"]):
        fail("旧采集包不能覆盖更新快照", 422)
    row.quality = {**row.quality, "sources": sources, "times": times}
    return snapshot_products(db, row)


def create(db, agent, item_id, payload):
    item, attempt, run = checked_attempt(db, agent, item_id, payload)
    if "shop.collect" not in run.frozen["config"]["tasks"]: fail("任务不含采集")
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
    s.require_collection_step(item, run, package_step(run, header))
    if h.section_observed_at is None:
        # 旧连接器的内容摘要不包含分项时间。
        header.pop("section_observed_at")
    elif any(stamp > h.observed_at for stamp in h.section_observed_at.values()):
        fail("分项采集时间不能晚于快照时间", 422)
    step = package_step(run, header)
    if step != "products" and h.section_observed_at is not None:
        expected = "analysis" if step == "analysis" else "products"
        if set(h.section_observed_at) != {expected}:
            fail("分项时间与采集步骤不一致", 422)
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
    if step == "products" or item.collection_status != "committed":
        item.collection_status = "staged"
    return row


def validate_window(header):
    analysis = header.get("collection_kind") in ("product_analysis", "analysis_only")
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
    row = db.get(MatrixCollection, collection_id)
    if not row or row.company_id != agent.company_id or row.item_id != item.id: fail("采集包不存在", 404)
    step = package_step(run, row.header)
    s.require_collection_step(item, run, step)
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
    standalone = step == "analysis"
    issue = None
    required = ("identity", "products") if management else ("identity", "products", "traffic")
    if standalone:
        if h["sections"].get("products") != "unsupported":
            issue = "独立分析包不能声明已采集商品列表"
        required = ("identity", "traffic")
        if any(set(p) - {"external_id", "impressions", "clicks", "sales_count", "gmv"} or p.get("gmv") is None for p in products):
            issue = "独立分析包只能包含商品ID及完整分析指标"
    if step in ("analysis", "product_list") and set(h["metrics"]) - ({"gmv"} if standalone else set()):
        issue = "独立采集包包含其他分区指标"
    if not h["complete"] or any(h["sections"].get(s) != "completed" for s in required):
        issue = "必需采集分区不完整"
    if len(products) != h["expected_count"] or len({p["external_id"] for p in products}) != len(products): issue = "商品总数或分页完整性不一致"
    if management or analysis:
        if h["on_sale_count"] != len(products) or any(not p.get("active") for p in products): issue = "在售商品数量与完整列表不一致"
        if management and (h["sections"].get("traffic") != "unsupported" or any(
                p.get(key) is not None for p in products for key in ("impressions", "clicks", "sales_count", "gmv", "traffic_reason"))):
            issue = "商品列表不能包含分析指标"
        for p in products:
            skus = p.get("skus", [])
            if p.get("sku_count") != len(skus) or not skus: issue = "SKU 明细与页面数量不一致"
            if len({("id",s["external_id"]) if s.get("external_id") else ("spec",s.get("name"),s.get("seller_sku")) for s in skus}) != len(skus): issue = "商品包含重复 SKU 明细"
    if analysis or standalone:
        for p in products:
            traffic=(p.get('impressions'),p.get('clicks'),p.get('sales_count'))
            if p.get('traffic_reason'):
                if any(value is not None for value in (*traffic,p.get('gmv'))):
                    issue='商品分析缺失原因与指标不一致'
            elif any(value is None for value in traffic):
                issue='商品分析指标缺失且未提供原因'
    elif not management and any(p.get("impressions") is None or p.get("clicks") is None for p in products if p.get("active", True)):
        issue = "在架商品核心流量缺失"
    shop = db.scalar(select(MatrixShop).where(MatrixShop.id == row.shop_id).with_for_update())
    old = s.own_snapshot(db, db.get(User, run.owner_id), shop.id)
    section = "analysis" if standalone else "products"
    prior_id = source_ids(old).get(section)
    previous = db.get(MatrixCollection, prior_id).header["expected_count"] if prior_id else None
    if not products and not (h["empty_verified"] and h["total_verified"]): issue = "空店缺少完整分页及真实0证明"
    if previous and len(products) < previous * .2 and not h["total_verified"]: issue = "商品数量异常下降，需核对完整性"
    if issue:
        row.status, row.quality = "validation_failed", {**row.quality, "reason": issue, "previous_count": previous, "observed_count": len(products)}
        if step == "products" or item.collection_status != "committed":
            item.collection_status = "validation_failed"
        event(db, item, "collection.rejected", row.quality)
        db.commit(); fail(issue, 422)
    if step == "products" and old and datetime.fromisoformat(row.header["observed_at"].replace("Z", "+00:00")) < datetime.fromisoformat(old.header["observed_at"].replace("Z", "+00:00")):
        fail("旧采集包不能覆盖更新快照", 422 if run.frozen["config"].get("collection_steps") else 409)
    # 旧连接器的规格字段参与上传摘要校验，发布快照时去除。
    for segment in collection_parts:
        stripped = [without_sku_specs(product) for product in segment.payload]
        if stripped != segment.payload:
            segment.payload = stripped
    previous_orders_total = None
    previous_orders_at = None
    if h["metrics"].get("orders_total") is None and (run.frozen["config"].get("products_only") or run.frozen["config"].get("collection_steps")):
        previous_snapshot = old
        if previous_snapshot:
            previous_orders_total = previous_snapshot.header["metrics"].get("orders_total", previous_snapshot.quality.get("previous_orders_total"))
            previous_orders_at = order_observed_at(previous_snapshot)
    if step != "products":
        products = compose_sections(db, row, old, section)
    row.status, row.committed_at = "committed", utcnow()
    summary = summarize(products)
    if standalone and "products" not in source_ids(row):
        summary.update(active=None, sku_count=None, impressions=None, clicks=None)
    if management and "analysis" not in source_ids(row):
        summary.update({k: None for k in ("impressions", "clicks", "ctr", "with_impressions", "zero_impressions", "exposure_ratio")})
    row.quality = {**{key: row.quality[key] for key in ("part_size", "sources", "times") if key in row.quality},
        "complete": True, "count": h["expected_count"], "summary": summary,
        "optional_errors": [section for section in ("metrics", "health") if h["sections"].get(section) == "failed"]}
    if previous_orders_total is not None:
        # 商品同步不会重新读取订单总数，沿用上次店铺采集的数量。
        row.quality = {**row.quality, "previous_orders_total": previous_orders_total, "previous_orders_at": previous_orders_at}
    shop.snapshot_id = row.id
    item.collection_status = "committed"
    if run.frozen["config"].get("collection_steps"):
        item.result = {**item.result, step + "_saved_at": s.instant(row.committed_at).isoformat()}
    report_skip_reason = None
    if item.result.get("collect_reports") is True:
        if h["sections"].get("metrics") == "completed" and h["metrics"].get("orders_total") == 0:
            report_skip_reason = "全部订单总数为 0"
        item.result = {**item.result, "report_skip_reason": report_skip_reason}
    event(db, item, "collection.committed", {"snapshot_id": row.id, "count": h["expected_count"]})
    db.commit()
    return {**snapshot_view(db, row), "report_skip_reason": report_skip_reason}


def summarize(products):
    active = [p for p in products if p.get("active", True)]
    imp = sum(p["impressions"] for p in active) if all(p.get("impressions") is not None for p in active) else None
    clicks = sum(p["clicks"] for p in active) if all(p.get("clicks") is not None for p in active) else None
    covered = [p for p in active if p.get("impressions") is not None and p.get("clicks") is not None]
    with_imp = sum(p["impressions"] > 0 for p in covered) if covered else None
    sales_covered = [p for p in active if p.get("sales_count") is not None]
    with_sales = sum(p["sales_count"] > 0 for p in active) if all(p.get("sales_count") is not None for p in active) else None
    gmv_covered = [p for p in active if p.get("gmv") is not None]
    gmv = format(sum((Decimal(p["gmv"]) for p in gmv_covered), Decimal("0")), "f") if gmv_covered else None
    return {"gmv":gmv,"gmv_covered":len(gmv_covered),"analysis_summary_version":2,"sales_covered":len(sales_covered),
        "known_sell_through_rate":sum(p["sales_count"]>0 for p in sales_covered)/len(sales_covered) if sales_covered else None,
        "traffic_covered":len(covered),"traffic_unknown":len(active)-len(covered),
        "known_impressions":sum(p["impressions"] for p in covered),"known_clicks":sum(p["clicks"] for p in covered),
        "sell_through_rate": with_sales / len(active) if active and with_sales is not None else None,
        "active": len(active), "exposure_version": 1,
        "sku_count": sum(p["sku_count"] for p in active) if all(p.get("sku_count") is not None for p in active) else None,
        "with_impressions": with_imp, "zero_impressions": len(covered)-with_imp if with_imp is not None else None,
        "impressions": imp, "clicks": clicks, "ctr": clicks / imp if imp and clicks is not None else None,
        "exposure_ratio": with_imp / len(covered) if covered else None,
        "zero_exposure_ratio": (len(covered) - with_imp) / len(covered) if covered else None}


def order_observed_at(row):
    if row.header["metrics"].get("orders_total") is None and "previous_orders_total" in row.quality:
        return row.quality.get("previous_orders_at")
    return row.header.get("section_observed_at", {}).get("orders")


def snapshot_view(db, row):
    if not row: return None
    summary = row.quality.get("summary")
    sources = source_ids(row)
    analysis = "analysis" in sources
    header = row.header
    if "sources" in row.quality:
        base = db.get(MatrixCollection, sources["products"]).header if "products" in sources else {}
        traffic = db.get(MatrixCollection, sources["analysis"]).header if analysis else {}
        header = {**header, "section_observed_at": row.quality["times"],
                  "collection_kind": "product_analysis" if analysis else "product_management",
                  "on_sale_count": base.get("on_sale_count"),
                  "window_start": traffic.get("window_start"), "window_end": traffic.get("window_end"),
                  "metrics": {k: v for k,v in traffic.get("metrics", {}).items() if k == "gmv"},
                  "sections": {**header["sections"], "products": "completed" if base else "unsupported",
                               "traffic": "completed" if analysis else "unsupported"},
                  "reasons": traffic.get("reasons", header["reasons"])}
    if not summary or not summary.get("exposure_version") or analysis and summary.get("analysis_summary_version") != 2:
        summary = summarize(snapshot_products(db, row))
        if header.get("collection_kind") == "product_management":
            summary.update(impressions=None, clicks=None)
    if analysis:
        summary={**summary,"sell_through_rate":summary.get("known_sell_through_rate")}
        if summary.get("traffic_covered",0)>0:
            impressions,clicks=summary["known_impressions"],summary["known_clicks"]
            summary.update(impressions=impressions,clicks=clicks,ctr=clicks/impressions if impressions else None)
    observed = datetime.fromisoformat(header["observed_at"].replace("Z", "+00:00"))
    metrics = header["metrics"]
    if "previous_orders_total" in row.quality:
        metrics = {"orders_total": row.quality["previous_orders_total"], **metrics}
    from .service import instant
    times = header.get("section_observed_at", {})
    return {"section_observed_at": {"products": times.get("products"), "analysis": times.get("analysis"),
                                    "orders": order_observed_at(row)},
        "id": row.id, "observed_at": header["observed_at"], "committed_at": instant(row.committed_at), "window_start": header["window_start"],
        "window_end": header["window_end"], "timezone": header["timezone"], "site": header["identity"]["site"],
        "shop_type": header['identity'].get('shop_type', 'cross_border'),
        "collection_kind": header.get("collection_kind", "analytics"), "on_sale_count": header.get("on_sale_count"),
        "currency": "MYR" if header["identity"]["site"] == "MY" else "IDR",
        "gmv_scope":"all_products" if header["metrics"].get("gmv") is not None else "on_sale", "quality": row.quality, "sections": header["sections"],
        "reasons": header["reasons"], "stale": datetime.now(timezone.utc)-observed > timedelta(hours=24),
        **summary, **metrics}
