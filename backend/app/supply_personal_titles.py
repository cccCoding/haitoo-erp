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
from sqlalchemy import select

from .models import ProductTemplate, SupplyPersonalTitle
from .supply_common import digest, normalize_title, timestamp
from .supply_title_rules import MAXIMUM, MINIMUM
from .title_import import MAX_BYTES, MAX_ROWS

TitleSite = Literal["MY", "ID"]
TitleMode = Literal["word_library", "my_titles"]
WORD_LIBRARY = "word_library"
MY_TITLES = "my_titles"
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
            "updated_at": timestamp(record.updated_at)}


def classify_rows(db, scope, rows):
    seen = set(db.scalars(select(SupplyPersonalTitle.title_digest).filter_by(**scope)))
    results, additions = [], []
    for row, value, issue in rows:
        result = {"row": row, "title": (value or "")[:MAXIMUM], "status": "invalid", "reason": issue}
        if not issue:
            try:
                title, digest = validate_title(value)
            except ValueError as exc:
                result["reason"] = str(exc)
            else:
                result.update(title=title, status="duplicate" if digest in seen else "valid",
                              reason="标题重复" if digest in seen else None)
                if digest not in seen:
                    seen.add(digest)
                    additions.append(SupplyPersonalTitle(**scope, title=title, title_digest=digest))
        results.append(result)
    return results, additions


def title_workbook(titles=()):
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("个人标题")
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


def choose_titles(db, user, parameters):
    """调用方持有公司协调锁，快照中的顺序对应链接顺序。"""
    if parameters.get("title_mode") != MY_TITLES:
        return {"mode": WORD_LIBRARY}
    template_id = parameters["template_id"]
    site = parameters.get("title_site", "MY")
    required = parameters["link_count"]
    public_template(db, user, template_id)
    candidates = db.execute(select(SupplyPersonalTitle.id, SupplyPersonalTitle.title)
                            .filter_by(**title_scope(user, template_id, site))).all()
    if len(candidates) < required:
        raise HTTPException(422, f"需要 {required} 条个人标题，当前有 {len(candidates)} 条，"
                                 f"还需补充 {required - len(candidates)} 条，或切换为词库生成")
    return {"mode": MY_TITLES, "template_id": template_id, "site": site, "link_count": required,
            "titles": [{"id": row.id, "title": row.title} for row in random.sample(candidates, required)]}


def selection_still_current(db, user, selection):
    titles = selection["titles"]
    current = dict(db.execute(select(SupplyPersonalTitle.id, SupplyPersonalTitle.title)
                              .filter_by(**title_scope(user, selection["template_id"], selection["site"]))
                              .where(SupplyPersonalTitle.id.in_(row["id"] for row in titles))).all())
    return all(current.get(row["id"]) == row["title"] for row in titles)
