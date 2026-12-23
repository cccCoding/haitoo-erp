"""Product templates and seller SKU classification for a matrix shop's order scope."""

from collections import Counter
from typing import Annotated, Literal

from pydantic import Field, PositiveInt, StringConstraints, model_validator
from sqlalchemy import insert, select

from ..models import ProductTemplate
from ..supply_common import digest
from . import service as s, settlements
from .models import MatrixCompany, MatrixEnvironment, MatrixSettlementOrder, MatrixShopProductTemplate, MatrixShopSkuTemplate
from .schemas import Input


PreviewVersion = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
PAGE_SIZE = 50
BATCH_SIZE = 400


class ProductTemplateInput(Input):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    supply_template_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def one_source(self):
        if (self.name is None) == (self.supply_template_id is None):
            raise ValueError("请选择货盘模板或输入产品模板名称")
        return self


class AutomationInput(Input):
    enabled: bool


class ConfirmPreviewInput(Input):
    version: PreviewVersion


class ConfirmAutomationInput(AutomationInput, ConfirmPreviewInput):
    pass


class SkuSelection(Input):
    order_id: int = Field(gt=0)
    seller_sku: str = Field(min_length=1, max_length=255)


class SetSkuTemplatesInput(Input):
    skus: list[SkuSelection] = Field(min_length=1, max_length=10_000)
    template_id: PositiveInt | Literal["unclassified"] | None


def scoped(model, actor, env):
    return select(model).where(*settlements.scope(model, actor.company_id, actor.id, env))


def scope_values(actor, env):
    return dict(company_id=actor.company_id, owner_id=actor.id, environment_id=env.id, shop_type=env.shop_type)


def write_environment(db, actor, identity):
    s.guard(db, actor.company_id)
    s.enabled(db, actor.company_id)
    return settlements.environment(db, actor, identity)


def read_environment(db, actor, identity):
    s.enabled(db, actor.company_id)
    return settlements.environment(db, actor, identity)


def template_view(template):
    return {"id": template.id, "name": template.name, "auto_match": template.auto_match}


def get_templates(db, actor, env):
    return db.scalars(scoped(MatrixShopProductTemplate, actor, env).order_by(MatrixShopProductTemplate.id)).all()


def get_template(db, actor, env, template_id):
    template = db.scalar(scoped(MatrixShopProductTemplate, actor, env).where(MatrixShopProductTemplate.id == template_id))
    if not template:
        s.fail("本店产品模板不存在", 404)
    return template


def settings(db, actor, identity):
    s.enabled(db, actor.company_id)
    env = db.scalar(s.environment_query(db, actor).where(MatrixEnvironment.id == identity))
    if not env:
        s.fail("环境不可访问", 404)
    site = s.environment_site(env)
    if site not in (None, "MY"):
        return {"status": "unsupported", "templates": []}
    if not site or env.shop_type not in s.SHOP_TYPES:
        return {"status": "needs_profile", "templates": []}
    templates = order_templates(db, actor, env)
    return {"status": "ready", "templates": [template_view(template) for template in templates.values()]}


def public_templates(actor):
    return select(ProductTemplate.id, ProductTemplate.name).where(
        ProductTemplate.company_id == actor.company_id, ProductTemplate.supply_public.is_(True))


def missing_public_templates(db, actor, templates):
    return missing_sources(db.execute(public_templates(actor).order_by(ProductTemplate.id)), templates)


def missing_sources(sources, templates):
    linked_ids = {template.supply_template_id for template in templates}
    linked_names = {template.name for template in templates if template.supply_template_id is not None}
    return [(row.id, name) for row in sources
            if row.id not in linked_ids and (name := row.name.strip()) and name not in linked_names]


def search_supply_templates(db, actor, identity, query):
    read_environment(db, actor, identity)
    candidates = public_templates(actor)
    if query.strip():
        candidates = candidates.where(ProductTemplate.name.icontains(query.strip(), autoescape=True))
    rows = db.execute(candidates.order_by(ProductTemplate.name, ProductTemplate.id).limit(30))
    return {"templates": [{"id": row.id, "name": row.name} for row in rows]}


def create_template(db, actor, identity, payload):
    env = write_environment(db, actor, identity)
    name = payload.name
    if payload.supply_template_id is not None:
        # Capture the current public name while publication and edits are serialized by the row lock.
        selected = db.execute(public_templates(actor).where(ProductTemplate.id == payload.supply_template_id)
                              .with_for_update()).one_or_none()
        if selected is None:
            s.fail("公开货盘模板已不可用，请重新选择", 404)
        name = selected.name.strip()
    if not name:
        s.fail("产品模板名称不能为空", 422)
    if db.scalar(scoped(MatrixShopProductTemplate, actor, env).where(MatrixShopProductTemplate.name == name)):
        s.fail("本店已有同名产品模板", 409)
    template = MatrixShopProductTemplate(**scope_values(actor, env), name=name, auto_match=True,
                                         supply_template_id=payload.supply_template_id)
    db.add(template)
    db.flush()
    result = template_view(template)
    s.audit(db, actor, "shop_templates.create", identity, {**result, "supply_template_id": payload.supply_template_id})
    db.commit()
    return result


class TemplateMatcher:
    def __init__(self, templates):
        self.by_name = {template.name: template.id for template in templates}
        self.lengths = sorted({len(name) for name in self.by_name}, reverse=True)

    def match(self, sku):
        for length in self.lengths:
            if length <= len(sku) and (template_id := self.by_name.get(sku[:length])) is not None:
                return template_id
        return None


def sku_values(items):
    return {item["seller_sku"] for item in items or () if item.get("seller_sku")}


def historical_skus(db, actor, env):
    query = scoped(MatrixSettlementOrder, actor, env).with_only_columns(MatrixSettlementOrder.order_items).where(
        MatrixSettlementOrder.order_created_at.is_not(None), MatrixSettlementOrder.order_items.is_not(None))
    skus = set()
    for items in db.scalars(query.execution_options(yield_per=BATCH_SIZE)):
        skus.update(sku_values(items))
    return skus


def batches(values):
    for index in range(0, len(values), BATCH_SIZE):
        yield values[index:index + BATCH_SIZE]


def fixed_templates(db, actor, env):
    query = scoped(MatrixShopSkuTemplate, actor, env).with_only_columns(
        MatrixShopSkuTemplate.seller_sku, MatrixShopSkuTemplate.template_id)
    return dict(db.execute(query).tuples().all())


def classification_view(templates, template_id, source):
    if template_id is None:
        return None
    return {"id": template_id, "name": templates[template_id].name, "source": source}


def order_templates(db, actor, env):
    if s.environment_site(env) != "MY" or env.shop_type not in s.SHOP_TYPES:
        return {}
    templates = get_templates(db, actor, env)
    config = db.get(MatrixCompany, actor.company_id)
    if config and config.enabled and missing_public_templates(db, actor, templates):
        # 历史订单和店铺设置可能同时请求，拿锁后重新核对货盘与店铺模板。
        env = write_environment(db, actor, env.id)
        templates = get_templates(db, actor, env)
        names = {template.name: template for template in templates}
        added = 0
        for source_id, name in missing_public_templates(db, actor, templates):
            existing = names.get(name)
            if existing is not None:
                if existing.supply_template_id is None:
                    existing.supply_template_id = source_id
                continue
            template = MatrixShopProductTemplate(**scope_values(actor, env), name=name, auto_match=True,
                                                 supply_template_id=source_id)
            db.add(template)
            names[name] = template
            added += 1
        if added:
            s.audit(db, actor, "shop_templates.import_defaults", env.id, {"added": added})
        db.commit()
        templates = get_templates(db, actor, env)
    return {template.id: template for template in templates}


def analysis_matchers(db, actor, environment_ids):
    def current_scope(model):
        return select(model).join(MatrixEnvironment, MatrixEnvironment.id == model.environment_id).where(
            model.company_id == actor.company_id, model.owner_id == actor.id,
            model.environment_id.in_(environment_ids), model.shop_type == MatrixEnvironment.shop_type)

    templates = {identity: {} for identity in environment_ids}
    for template in db.scalars(current_scope(MatrixShopProductTemplate)):
        templates[template.environment_id][template.id] = template
    fixed = {identity: {} for identity in environment_ids}
    sku = MatrixShopSkuTemplate
    for identity, code, target in db.execute(current_scope(sku).with_only_columns(
            sku.environment_id, sku.seller_sku, sku.template_id)):
        fixed[identity][code] = target

    # 模拟单店首次查看时的默认导入，不在跨店查询中写入模板。负编号仅用于本次匹配。
    config = db.get(MatrixCompany, actor.company_id)
    sources = db.execute(public_templates(actor).order_by(ProductTemplate.id)).all() if config and config.enabled else []
    matchers = {}
    for identity, local in templates.items():
        names = {item.name for item in local.values()}
        for source_id, name in missing_sources(sources, local.values()):
            if name not in names:
                local[-source_id] = MatrixShopProductTemplate(id=-source_id, name=name, auto_match=True)
                names.add(name)
        auto = TemplateMatcher(item for item in local.values() if item.auto_match)
        matchers[identity] = (fixed[identity], auto, {key: item.name for key, item in local.items()})
    return matchers


def effective_template_id(sku, fixed, auto):
    return fixed[sku] if sku in fixed else auto.match(sku)


def order_classifications(db, actor, env, orders, templates):
    if not templates:
        return {}
    skus = sorted(set().union(*(sku_values(order.order_items) for order in orders)))
    query = scoped(MatrixShopSkuTemplate, actor, env).with_only_columns(
        MatrixShopSkuTemplate.seller_sku, MatrixShopSkuTemplate.template_id)
    fixed = {}
    for batch in batches(skus):
        fixed.update(db.execute(query.where(MatrixShopSkuTemplate.seller_sku.in_(batch))).tuples().all())
    auto = TemplateMatcher(template for template in templates.values() if template.auto_match)
    return {sku: classification_view(templates, effective_template_id(sku, fixed, auto),
                                     "fixed" if sku in fixed else "automatic") for sku in skus}


def preview_result(actor, env, action, counts, rows, templates, page):
    version = digest([scope_values(actor, env), action, counts, rows])
    return {
        "version": version, "counts": counts, "total": len(rows), "page_size": PAGE_SIZE,
        "rows": [{"seller_sku": sku, "kind": kind, "reason": reason,
                  "before": classification_view(templates, before, "fixed" if reason == "fixed" else "automatic"),
                  "after": classification_view(templates, after, "fixed" if reason == "fixed" or action == "smart" else "automatic")}
                 for sku, kind, reason, before, after in rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]],
    }


def verify_preview(current, version):
    if version != current["version"]:
        s.fail("订单 SKU 或模板归类已变化，请重新预览", 409)


def smart_match(db, actor, identity, page=1, *, version=None):
    env = (read_environment if version is None else write_environment)(db, actor, identity)
    templates = {template.id: template for template in get_templates(db, actor, env)}
    fixed = fixed_templates(db, actor, env)
    auto = TemplateMatcher(template for template in templates.values() if template.auto_match)
    suggestions = TemplateMatcher(templates.values())
    rows = []
    unmatched = 0
    for sku in sorted(historical_skus(db, actor, env)):
        if sku in fixed or auto.match(sku) is not None:
            continue
        template_id = suggestions.match(sku)
        if template_id is None:
            unmatched += 1
        else:
            rows.append((sku, "added", None, None, template_id))
    result = preview_result(actor, env, "smart", {"added": len(rows), "unmatched": unmatched}, rows, templates, page)
    if version is None:
        return result
    verify_preview(result, version)
    scope = scope_values(actor, env)
    for batch in batches(rows):
        db.execute(insert(MatrixShopSkuTemplate), [dict(scope, seller_sku=sku, template_id=template_id)
                   for sku, _, _, _, template_id in batch])
    if rows:
        s.audit(db, actor, "shop_templates.smart_match", identity, {"saved": len(rows)})
    db.commit()
    return {"saved": len(rows)}


def automation(db, actor, identity, template_id, enabled, page=1, *, version=None):
    env = (read_environment if version is None else write_environment)(db, actor, identity)
    templates = {template.id: template for template in get_templates(db, actor, env)}
    template = templates.get(template_id)
    if template is None:
        s.fail("本店产品模板不存在", 404)
    if template.auto_match == enabled:
        s.fail("产品模板的自动匹配状态已变化，请刷新后重试", 409)
    fixed = fixed_templates(db, actor, env)
    current = TemplateMatcher(item for item in templates.values() if item.auto_match)
    prospective = TemplateMatcher(item for item in templates.values() if (enabled if item.id == template_id else item.auto_match))
    rows = []
    for sku in sorted(sku for sku in historical_skus(db, actor, env) if sku.startswith(template.name)):
        if sku in fixed:
            template_id_before = fixed[sku]
            reason = "unclassified" if template_id_before is None else "fixed"
            rows.append((sku, "retained", reason, template_id_before, template_id_before))
            continue
        before, after = current.match(sku), prospective.match(sku)
        if before == after:
            rows.append((sku, "retained", "longer_name", before, after))
        else:
            kind = "added" if before is None else "removed" if after is None else "changed"
            rows.append((sku, kind, None, before, after))
    counts = dict(Counter(row[1] for row in rows))
    result = preview_result(actor, env, [template_id, enabled], counts, rows, templates, page)
    if version is None:
        return result
    verify_preview(result, version)
    template.auto_match = enabled
    s.audit(db, actor, "shop_templates.automation", identity, {"template_id": template_id, "enabled": enabled, **counts})
    db.commit()
    return {"id": template_id, "auto_match": enabled}


def set_sku_templates(db, actor, identity, payload):
    env = write_environment(db, actor, identity)
    requested = payload.template_id
    template_id = None if requested == "unclassified" else requested
    if template_id is not None:
        get_template(db, actor, env, template_id)
    selected = {item.seller_sku: item.order_id for item in payload.skus}
    order_ids = sorted(set(selected.values()))
    order_query = scoped(MatrixSettlementOrder, actor, env).with_only_columns(
        MatrixSettlementOrder.id, MatrixSettlementOrder.order_items)
    order_skus = {}
    for batch in batches(order_ids):
        order_skus.update({order_id: sku_values(items) for order_id, items in db.execute(
            order_query.where(MatrixSettlementOrder.id.in_(batch)))})
    if any(sku not in order_skus.get(order_id, ()) for sku, order_id in selected.items()):
        s.fail("所选订单的卖家 SKU 已变化，请刷新订单后重新选择", 409)

    changed = 0
    scope = scope_values(actor, env)
    query = scoped(MatrixShopSkuTemplate, actor, env)
    for batch in batches(sorted(selected)):
        stored = {row.seller_sku: row for row in db.scalars(query.where(MatrixShopSkuTemplate.seller_sku.in_(batch)))}
        for sku in batch:
            row = stored.get(sku)
            if requested is None:
                if row is None:
                    continue
                db.delete(row)
            elif row is None:
                db.add(MatrixShopSkuTemplate(**scope, seller_sku=sku, template_id=template_id))
            elif row.template_id != template_id:
                row.template_id = template_id
            else:
                continue
            changed += 1
    if changed:
        s.audit(db, actor, "shop_templates.set_skus", identity, {
            "template_id": template_id, "unclassified": requested == "unclassified", "changed": changed,
        })
    db.commit()
    return {"changed": changed}
