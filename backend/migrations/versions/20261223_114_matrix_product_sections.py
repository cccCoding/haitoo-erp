"""拆分商品采集步骤，清除历史商品浏览字段和汇总。"""
import hashlib
import json

from alembic import op
import sqlalchemy as sa

revision = "20261223_114"
down_revision = "20261221_113"
branch_labels = depends_on = None


def id_pages(db, table, *conditions):
    last = 0
    while True:
        # MySQL filesort 携带大 JSON 会耗尽排序缓冲区。只对主键排序，
        # 再按本页主键取数据，游标始终来自有序的主键页。
        ids = db.scalars(sa.select(table.c.id).where(table.c.id > last, *conditions)
                         .order_by(table.c.id).limit(50)).all()
        if not ids:
            return
        yield ids
        last = ids[-1]


def batches(db, table):
    for ids in id_pages(db, table):
        yield from db.execute(sa.select(table).where(table.c.id.in_(ids))).mappings()


def clean_part(db, parts, part_id):
    # 每次只查询一条，函数返回后释放本片的商品对象和序列化文本。
    products = db.execute(sa.select(parts.c.payload).where(parts.c.id == part_id)).scalar_one()
    if not any("views" in p or "views_reason" in p for p in products):
        return
    for product in products:
        product.pop("views", None)
        product.pop("views_reason", None)
    raw = json.dumps(products, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    db.execute(parts.update().where(parts.c.id == part_id).values(
        payload=products, digest=hashlib.sha256(raw.encode()).hexdigest()))


def upgrade():
    db = op.get_bind()
    parts = sa.table("matrix_parts", sa.column("id", sa.Integer), sa.column("kind", sa.String),
                     sa.column("payload", sa.JSON), sa.column("digest", sa.String))
    for ids in id_pages(db, parts, parts.c.kind == "collection"):
        for part_id in ids:
            clean_part(db, parts, part_id)

    # 保留原始上传包的幂等标识，分片摘要对应清理后的实际内容。
    collections = sa.table("matrix_collections", sa.column("id", sa.Integer),
                           sa.column("header", sa.JSON), sa.column("quality", sa.JSON))
    obsolete = {"views", "views_covered", "with_views", "zero_views", "view_counts_version"}
    for row in batches(db, collections):
        header, quality = row["header"], row["quality"]
        summary = quality.get("summary") or {}
        reasons = header.get("reasons", {})
        traffic = reasons.get("traffic", "")
        if obsolete.intersection(summary) or "浏览次数" in traffic:
            for key in obsolete:
                summary.pop(key, None)
            if "浏览次数" in traffic:
                reasons["traffic"] = "；".join(text for text in traffic.split("；") if "浏览次数" not in text)
            db.execute(collections.update().where(collections.c.id == row["id"]).values(
                header=header, quality=quality))

    operations = sa.table("matrix_operations", sa.column("id", sa.Integer), sa.column("config", sa.JSON))
    for row in batches(db, operations):
        config = row["config"]
        steps = config.get("collection_steps") or []
        if "products" in steps:
            index = steps.index("products")
            steps[index:index + 1] = ["product_list", "analysis"]
            db.execute(operations.update().where(operations.c.id == row["id"]).values(config=config))


def downgrade():
    # 旧版本无法表达单独采集，不能悄悄扩大用户选择的范围。
    db = op.get_bind()
    operations = sa.table("matrix_operations", sa.column("id", sa.Integer), sa.column("config", sa.JSON))
    for row in batches(db, operations):
        config = row["config"]
        steps = config.get("collection_steps") or []
        if ("product_list" in steps) != ("analysis" in steps):
            raise RuntimeError("存在仅采集商品列表或分析的方案，旧版本无法表示该范围")
        if "product_list" in steps:
            steps.remove("analysis")
            steps[steps.index("product_list")] = "products"
            db.execute(operations.update().where(operations.c.id == row["id"]).values(config=config))
    # 已清除的浏览数据只能通过迁移前备份恢复。
