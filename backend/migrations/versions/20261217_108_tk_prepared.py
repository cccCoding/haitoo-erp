"""采集箱独立商品快照。旧商品保留模板、文件、队列及草稿关联。"""
from alembic import op
import sqlalchemy as sa

revision = "20261217_108"
down_revision = "20261216_107"
branch_labels = depends_on = None


def upgrade():
    op.add_column("tk_collection_items", sa.Column("prepared", sa.JSON()))
    # 从已移入商品的原始 SKU 恢复基础编码，不复制 AI 修改过的标题和展示图。
    db = op.get_bind()
    tables = sa.MetaData()
    items, templates, drafts, pics, files = [
        sa.Table(name, tables, autoload_with=db) for name in
        ("tk_collection_items", "product_templates", "product_drafts", "tk_collection_pictures", "image_files")]
    fields = ("sku_specifications", "package_weight", "package_length", "package_width", "package_height")
    query = sa.select(items.c.id, drafts.c.sku_items, templates.c.product_description,
                      templates.c.size_chart_url, *(templates.c[k] for k in fields)).select_from(
        items.join(templates, sa.and_(templates.c.id == items.c.template_id,
                                      templates.c.company_id == items.c.company_id))
        .join(drafts, sa.and_(drafts.c.id == items.c.draft_id, drafts.c.company_id == items.c.company_id)))
    last = 0
    while rows := db.execute(query.where(items.c.id > last).order_by(items.c.id).limit(200)).mappings().all():
        last = rows[-1]["id"]
        groups = {}
        for item, pic, url in db.execute(sa.select(pics.c.item_id, pics.c.id, files.c.url)
                .select_from(pics.outerjoin(files, files.c.id == pics.c.file_id))
                .where(pics.c.item_id.in_([r["id"] for r in rows]), pics.c.kind == "sku",
                       pics.c.position.is_not(None))):
            groups.setdefault(item, {})[str(pic)] = url
        for row in rows:
            by_url = {i.get("image_url"): i.get("sku") for i in row["sku_items"] or [] if isinstance(i, dict)}
            skus = {k: by_url.get(url) for k, url in groups.get(row["id"], {}).items()}
            if skus and all(skus.values()):
                prepared = dict(description=row["product_description"] or "", size_chart_url=row["size_chart_url"],
                                skus=skus, template={k: row[k] for k in fields})
                db.execute(items.update().where(items.c.id == row["id"]).values(prepared=prepared))


def downgrade():
    op.drop_column("tk_collection_items", "prepared")
