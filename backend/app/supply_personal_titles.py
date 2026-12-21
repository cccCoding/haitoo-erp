"""公开货盘的个人标题校验、Excel 导入导出和任务分配。"""
import io
import random
import unicodedata
import zipfile
from typing import Literal
from xml.etree.ElementTree import ParseError

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import func, select

from .models import ProductTemplate, SupplyPersonalTitle, SupplyTemplateTitle, SupplyTitleSyncSetting
from .supply_common import digest, normalize_title, timestamp
from .supply_title_rules import MAXIMUM, MINIMUM
from .title_import import MAX_BYTES, MAX_ROWS

TitleSite = Literal["MY", "ID"]
TitleMode = Literal["word_library", "my_titles"]
WORD_LIBRARY = "word_library"
MY_TITLES = "my_titles"
PERSONAL_LIMIT = 2000
TEMPLATE_LIMIT = 5000
HEADER = "商品标题"
WORKBOOK_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def public_template(db, user, template_id):
    template = db.get(ProductTemplate, template_id)
    if not template or template.company_id != user.company_id or not template.supply_public:
        raise HTTPException(404, "公开货盘模板不存在或已取消公开")
    return template


def title_scope(user, template_id, site):
    return dict(company_id=user.company_id, user_id=user.id, template_id=template_id, site=site)


def validate_title(value):
    title = value.strip()
    if not MINIMUM <= len(title) <= MAXIMUM:
        raise ValueError(f"标题正文须为 {MINIMUM}–{MAXIMUM} 个字符")
    if any(unicodedata.category(char).startswith("C") or char in "\u2028\u2029" for char in title):
        raise ValueError("标题须为单行文本")
    return title, digest(normalize_title(title))


def title_payload(record):
    return {"id": record.id, "title": record.title, "site": record.site, "created_at": timestamp(record.created_at),
            "updated_at": timestamp(record.updated_at), "version": digest(record.title)}


def title_capacity(db, scope, model=SupplyPersonalTitle):
    limit = TEMPLATE_LIMIT if model == SupplyTemplateTitle else PERSONAL_LIMIT
    used = db.scalar(select(func.count(model.id)).filter_by(**scope))
    return {"limit": limit, "used": used, "remaining": max(0, limit - used)}


def require_capacity(db, scope, added, model=SupplyPersonalTitle):
    """调用方持有公司锁。只限制去重后的新增量，允许存量超限用户继续管理旧数据。"""
    if not added:
        return
    capacity = title_capacity(db, scope, model)
    remaining = capacity["remaining"]
    if added > remaining:
        label = "模板标题库" if model == SupplyTemplateTitle else "个人标题库"
        raise HTTPException(422, f"该模板当前站点的{label}上限为 {capacity['limit']} 条，"
                                 f"已有 {capacity['used']} 条，还可添加 {remaining} 条。"
                                 f"本次去重后新增 {added} 条，超出可用额度 {added - remaining} 条，未写入任何标题。")


def classify_rows(db, scope, rows, model=SupplyPersonalTitle):
    # 批量校验只查询本次涉及的摘要，单条录入也不需要加载整库。
    results, additions, candidates = [], [], {}
    for row, value, issue in rows:
        result = {"row": row, "title": (value or "")[:MAXIMUM], "status": "invalid", "reason": issue}
        results.append(result)
        if issue:
            continue
        try:
            title, key = validate_title(value)
        except ValueError as exc:
            result["reason"] = str(exc)
            continue
        result.update(title=title, status="duplicate", reason="标题重复")
        candidates.setdefault(key, result)
    keys = list(candidates)
    for first in range(0, len(keys), 500):
        batch = keys[first:first + 500]
        seen = set(db.scalars(select(model.title_digest).filter_by(**scope).where(model.title_digest.in_(batch))))
        for key in batch:
            if key not in seen:
                result = candidates[key]
                result.update(status="valid", reason=None)
                additions.append(model(**scope, title=result["title"], title_digest=key))
    return results, additions


def title_workbook(titles=(), sheet_name="个人标题"):
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(sheet_name)
    sheet.column_dimensions["A"].width = 60
    sheet.append([HEADER])
    for title in titles:
        cell = WriteOnlyCell(sheet, value=title)
        cell.data_type = "s"
        sheet.append([cell])
    content = io.BytesIO()
    workbook.save(content)
    return content.getvalue()


def parse_excel(content, filename):
    if not filename.lower().endswith(".xlsx"):
        raise HTTPException(400, "请选择 XLSX 文件")
    if not content or len(content) > MAX_BYTES:
        raise HTTPException(400, "文件为空或超过 20MB")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > 60 * 1024 * 1024:
                raise ValueError("文件解压后过大")
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=False, keep_links=False)
        try:
            sheet = workbook.worksheets[0]
            # 按实际单元格读取，避免表格软件写入的范围丢失数据或制造大量空行。
            sheet.reset_dimensions()
            first = next(sheet.iter_rows(max_row=1, max_col=16384), ())
            columns = [index for index, cell in enumerate(first, 1) if cell.value == HEADER]
            if len(columns) != 1:
                raise ValueError("首行须有且只有一个「商品标题」列")
            column = columns[0]
            rows = []
            for number, (cell,) in enumerate(sheet.iter_rows(min_row=2, min_col=column, max_col=column), 2):
                if number > MAX_ROWS + 1:
                    raise ValueError(f"单次最多读取 {MAX_ROWS} 行数据")
                value = cell.value
                if value is None or (cell.data_type in ("s", "inlineStr") and not value.strip()):
                    continue
                if cell.data_type == "f":
                    rows.append((number, "", "请将公式结果粘贴为文本"))
                elif cell.data_type not in ("s", "inlineStr") or not isinstance(value, str):
                    rows.append((number, str(value), "标题单元格须为文本"))
                else:
                    rows.append((number, value, None))
            if not rows:
                raise ValueError("文件没有标题数据")
            return rows
        finally:
            workbook.close()
    except (ValueError, TypeError, AttributeError, IndexError, KeyError, OSError, ParseError, InvalidFileException,
            zipfile.BadZipFile) as exc:
        raise HTTPException(400, f"导入文件无效：{exc}") from exc


def shared_scope(user, template_id, site):
    return dict(company_id=user.company_id, template_id=template_id, site=site)


def already_owned(user):
    personal, shared = SupplyPersonalTitle, SupplyTemplateTitle
    return select(personal.id).where(
        personal.company_id == shared.company_id, personal.user_id == user.id,
        personal.template_id == shared.template_id, personal.site == shared.site,
        personal.title_digest == shared.title_digest,
    ).correlate(shared).exists()


def availability(db, user, template_ids, sites=("MY", "ID")):
    """按模板和站点聚合，个人列表分页 total 仍只计本人。"""
    result = {key: {site: dict(personal_count=0, template_count=0, overlap=0, sync_enabled=False,
                              personal_limit=PERSONAL_LIMIT, template_limit=TEMPLATE_LIMIT)
                    for site in sites} for key in template_ids}
    if not result:
        return result
    for model, field in ((SupplyPersonalTitle, "personal_count"), (SupplyTemplateTitle, "template_count"),
                         (SupplyTemplateTitle, "overlap"), (SupplyTitleSyncSetting, "sync_enabled")):
        query = select(model.template_id, model.site, func.count()).where(
            model.company_id == user.company_id, model.template_id.in_(template_ids), model.site.in_(sites))
        if model != SupplyTemplateTitle:
            query = query.where(model.user_id == user.id)
        if field == "overlap":
            query = query.where(already_owned(user))
        if field == "sync_enabled":
            query = query.where(model.enabled.is_(True))
        for key, site, count in db.execute(query.group_by(model.template_id, model.site)):
            result[key][site][field] = True if field == "sync_enabled" else count
    for by_site in result.values():
        for stats in by_site.values():
            extra = stats["template_count"] - stats["overlap"] if stats["sync_enabled"] else 0
            stats["available_count"] = stats["personal_count"] + extra
    return result


def is_synced(db, user, template_id, site):
    return bool(db.scalar(select(SupplyTitleSyncSetting.enabled).filter_by(**title_scope(user, template_id, site))))


def title_ids(db, user, template_id, site, sync):
    # PyMySQL 使用服务端游标，按批取 ID。消费并关闭游标后才能在同一连接查询正文。
    sources = [("personal", SupplyPersonalTitle, title_scope(user, template_id, site))]
    if sync:
        sources.append(("template", SupplyTemplateTitle, shared_scope(user, template_id, site)))
    for origin, model, scope in sources:
        query = select(model.id).filter_by(**scope)
        if origin == "template":
            query = query.where(~already_owned(user))
        with db.scalars(query.execution_options(yield_per=500)) as ids:
            for identity in ids:
                yield origin, identity


def read_selected(db, user, template_id, site, keys):
    result = {}
    for origin, model, scope in (
        ("personal", SupplyPersonalTitle, title_scope(user, template_id, site)),
        ("template", SupplyTemplateTitle, shared_scope(user, template_id, site)),
    ):
        ids = [identity for source, identity in keys if source == origin]
        if ids:
            query = select(model.id, model.title).filter_by(**scope).where(model.id.in_(ids))
            result.update({(origin, identity): title for identity, title in db.execute(query)})
    return result


def choose_titles(db, user, parameters):
    """同一公司协调锁内完成无放回蓄水池抽样，快照顺序对应链接。"""
    if parameters.get("title_mode") != MY_TITLES:
        return {"mode": WORD_LIBRARY}
    template_id = parameters["template_id"]
    site = parameters.get("title_site", "MY")
    required = parameters["link_count"]
    public_template(db, user, template_id)
    sync = is_synced(db, user, template_id, site)
    picked = []
    count = 0
    for count, key in enumerate(title_ids(db, user, template_id, site, sync), 1):
        if count <= required:
            picked.append(key)
        else:
            slot = random.randrange(count)
            if slot < required:
                picked[slot] = key
    if count < required:
        label = "去重后可用标题" if sync else "个人标题"
        raise HTTPException(422, f"需要 {required} 条{label}，当前有 {count} 条，"
                                 f"还需补充 {required - count} 条，或切换为词库生成")
    random.shuffle(picked)
    texts = read_selected(db, user, template_id, site, picked)
    return {"mode": MY_TITLES, "template_id": template_id, "site": site, "link_count": required,
            "sync_enabled": sync, "available_count": count,
            "titles": [{"id": key[1], "title_origin": key[0], "title": texts[key]} for key in picked]}


def selection_still_current(db, user, selection):
    template_id, site = selection["template_id"], selection["site"]
    if selection.get("sync_enabled", False) != is_synced(db, user, template_id, site):
        return False
    titles = selection["titles"]
    keys = [(row.get("title_origin", "personal"), row["id"]) for row in titles]
    current = read_selected(db, user, template_id, site, keys)
    return all(current.get(key) == row["title"] for key, row in zip(keys, titles, strict=True))
