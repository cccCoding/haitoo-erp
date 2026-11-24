"""Read the TikTok order detail sheet for both matrix import paths."""
import re
from collections import defaultdict
from datetime import timedelta
from decimal import localcontext

from ..finance_import import (
    CROSS_BORDER_BILL_HEADERS, MAX_ROWS, decimal_value, find_headers, identifier,
    normalize_header, open_finance_workbook, ordered_time,
)

HEADERS = (*CROSS_BORDER_BILL_HEADERS, "结算日期")
ALIASES = {
    "交易类型": ("交易类型", "Transaction type", "Type"),
    "订单ID/调整单ID": ("订单ID/调整单ID", "订单ID", "订单编号", "订单号", "Order/adjustment ID", "Order ID"),
    "货币": ("货币", "币种", "Currency"),
    "结算总金额": ("结算总金额", "结算金额", "Total settlement amount"),
    "总收入": ("总收入", "总成交额", "Total revenue"),
    "结算单ID": ("结算单ID", "Statement ID"),
    "SKUID": ("SKUID",),
    "结算日期": ("结算日期", "结算时间", "Statement date", "Settlement date"),
}


def report_day(value, row, column, epoch):
    try:
        return (ordered_time(value, row, epoch) + timedelta(hours=8)).date()
    except ValueError:
        raise ValueError(f"第 {row} 行「{column}」无效，请使用 YYYY-MM-DD 日期或 Excel 日期") from None


def validate_export_range(workbook, window):
    for sheet in workbook:
        if normalize_header(sheet.title) not in {"报告", "reports", "report"}:
            continue
        for number, row in enumerate(sheet.iter_rows(max_row=20, max_col=8, values_only=True), 1):
            for index, cell in enumerate(row[:-1]):
                if normalize_header(cell) not in {"时间范围", "日期范围", "daterange"}:
                    continue
                value = next((str(cell) for cell in row[index + 1:] if cell is not None and str(cell).strip()), "")
                dates = re.fullmatch(r"\s*(\d{4}[-/]\d{2}[-/]\d{2})(?:\s*[-~至]\s*(\d{4}[-/]\d{2}[-/]\d{2}))?\s*", value)
                if dates:
                    start, end = dates.groups()
                    interval = tuple(report_day(d, number, "时间范围", workbook.epoch) for d in (start, end or start))
                    if interval == window:
                        return
                raise ValueError("XLSX 报表范围与本次结算导出范围不一致")
    raise ValueError("XLSX 缺少本次结算导出的报表日期范围")


def parse_report(data, sheet_name=None, window=None):
    workbook = open_finance_workbook(data)
    try:
        if window:
            validate_export_range(workbook, window)
        sheet, columns, header = find_headers(workbook, HEADERS, sheet_name, aliases=ALIASES)
        lines, sources = {}, defaultdict(list)
        source_rows = ignored = 0
        with localcontext() as context:
            context.prec = 64
            for number, row in enumerate(sheet.iter_rows(min_row=header + 1, values_only=True), header + 1):
                if not any(value is not None and str(value).strip() for value in row):
                    continue
                source_rows += 1
                if source_rows > MAX_ROWS:
                    raise ValueError("单次最多导入 50,000 条数据")
                values = {name: row[index] if index < len(row) else None for name, index in columns.items()}
                if str(values["交易类型"] or "").strip().casefold() not in {"订单", "order"}:
                    ignored += 1
                    continue
                order = identifier(values["订单ID/调整单ID"], number, "订单 ID")
                statement = identifier(values["结算单ID"], number, "结算单 ID")
                sku = identifier(values["SKUID"], number, "SKU ID")
                settled = report_day(values["结算日期"], number, "结算日期", workbook.epoch)
                if window and not window[0] <= settled <= window[1]:
                    raise ValueError(f"第 {number} 行「结算日期」超出本次导出范围")
                currency = str(values["货币"] or "").strip().upper()
                currency = "CNY" if currency == "RMB" else currency
                if not re.fullmatch("[A-Z]{3}", currency):
                    raise ValueError(f"第 {number} 行「货币」须为 MYR 等三位货币代码")
                revenue = decimal_value(values["总收入"], f"第 {number} 行「总收入」")
                settlement = decimal_value(values["结算总金额"], f"第 {number} 行「结算总金额」")
                key = order, statement, sku
                previous = lines.get(key)
                if previous and previous[:2] != (settled, currency):
                    raise ValueError(f"第 {number} 行同一订单、结算单和 SKU 的结算日期或货币不一致")
                lines[key] = (settled, currency, (previous[2] if previous else 0) + revenue,
                              (previous[3] if previous else 0) + settlement)
                sources[key].append({"revenue": format(revenue, "f"), "settlement": format(settlement, "f")})
            for _, _, revenue, settlement in lines.values():
                decimal_value(revenue, "同组总收入合计")
                decimal_value(settlement, "同组结算总金额合计")
        return lines, sources, {"sheet": sheet.title, "source_rows": source_rows, "ignored": ignored}
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("无法读取 XLSX 工作表，请检查文件内容") from exc
    finally:
        workbook.close()
