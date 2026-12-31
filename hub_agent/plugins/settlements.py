"""Download the statement report from the seller's existing browser session."""
import asyncio
import re
from datetime import date
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import Error as BrowserError, TimeoutError as BrowserTimeout, expect

from . import tiktok

TASK = "shop.settlements.collect"
URL = "https://seller.tiktokshopglobalselling.com/finance/bills?shop_region=MY&subTab=bills&tab=statements"
LOCAL_URL = "https://seller-my.tiktok.com/finance/transactions?shop_region=MY&tab=settled_tab"
FILE_NAME = re.compile(r"^income_[^\s]+\.xlsx$", re.I)
MAX_BYTES = 20 * 1024 * 1024


async def open_statements(page, site, login, check_stop, progress, *, shop_type="cross_border", bind_seller=None):
    if site != "MY":
        raise RuntimeError("结算单同步仅支持马来西亚店铺")
    local = shop_type == "local"
    entry = LOCAL_URL if local else URL
    path = urlsplit(entry).path
    if local:
        tiktok.capture_context(page, site, shop_type)
    await progress("opening_statements", "正在打开商家中心结算单")
    for attempt in range(3):
        await check_stop()
        try:
            await page.goto(entry, wait_until="domcontentloaded", timeout=120000)
            await login.wait(page, check_stop, progress)
            if urlsplit(page.url).path == path:
                tab = page.get_by_role("tab", name="已结算" if local else "按结算单查看", exact=True)
                await expect(tab).to_have_attribute("aria-selected", "true", timeout=90000)
                break
        except (BrowserError, AssertionError):
            if attempt == 2:
                raise
        if attempt < 2:
            await progress("opening_statements", f"重新打开结算单页面（第 {attempt+1} 次重试）")
            await asyncio.sleep(3)
    else:
        raise RuntimeError("登录后未进入目标店铺的结算单页面")
    current = urlsplit(page.url)
    if (not tiktok.allowed(page.url, site, shop_type) or current.path != path
            or local and parse_qs(current.query).get("tab") != ["settled_tab"]):
        raise RuntimeError("登录后未进入目标店铺的结算单页面")
    if local:
        seller = await tiktok.confirm_local_seller(page, check_stop)
        if bind_seller:
            await bind_seller(seller)


def calendar_month(labels):
    for year_text, month_text in (labels, labels[::-1]):
        year = re.fullmatch(r"(\d{4})\s*年?", year_text.strip())
        month = re.fullmatch(r"(0?[1-9]|1[0-2])\s*月?", month_text.strip())
        if year and month:
            return int(year[1]) * 12 + int(month[1]) - 1
    raise RuntimeError("无法识别结算报表日历的年月格式，请检查日期选择器")


async def choose_day(page, target, check_stop):
    panels = page.locator(".p-panel-date:visible")
    await expect(panels).to_have_count(2, timeout=15000)
    left_header = panels.first.locator(".p-picker-header")
    labels = left_header.locator(".p-picker-header-label")
    await expect(labels).to_have_count(2, timeout=15000)
    shown = calendar_month(await labels.all_text_contents())
    desired = target.year * 12 + target.month - 1
    steps = desired - shown
    if steps < 0:
        arrows = left_header.locator(".p-picker-header-icon").filter(has=page.locator("svg.arco-icon-left"))
    else:
        arrows = panels.last.locator(".p-picker-header-icon").filter(has=page.locator("svg.arco-icon-right"))
        steps = max(0, steps - 1)
    for _ in range(abs(steps)):
        await check_stop()
        await arrows.click(timeout=15000)
    header = page.locator(".p-picker-header-label")
    panel = panels.filter(has=header.filter(has_text=re.compile(rf"^\s*{target.year}\s*年?\s*$")))
    panel = panel.filter(has=header.filter(has_text=re.compile(rf"^\s*0?{target.month}\s*月?\s*$")))
    day = panel.locator(".p-picker-cell-in-view .p-picker-date-value").filter(
        has_text=re.compile(rf"^\s*0?{target.day}\s*$"))
    await day.click(timeout=15000)


class GenerationFailed(RuntimeError):
    """只有平台明确标为失败时才允许重新提交导出。"""


async def read_history(page, check_stop, *, refresh=False):
    history = page.get_by_role("button", name="导出历史记录", exact=True)
    title = page.get_by_text("已导出报告", exact=True)
    names = page.get_by_text(FILE_NAME)
    for attempt in range(3):
        await check_stop()
        try:
            if (refresh or attempt) and await title.is_visible():
                await history.click(timeout=15000)
                await title.wait_for(state="hidden", timeout=15000)
            if not await title.is_visible():
                await history.click(timeout=60000)
            await title.wait_for(timeout=60000)
            await names.first.or_(page.get_by_text("暂无已导出报告", exact=True)).first.wait_for(timeout=60000)
            return set(await names.all_text_contents())
        except BrowserTimeout:
            if attempt == 2:
                raise


async def submit_export(page, begin, end, check_stop, progress):
    existing = await read_history(page, check_stop, refresh=True)
    await page.get_by_role("button", name="导出历史记录", exact=True).click(timeout=15000)
    await page.get_by_text("已导出报告", exact=True).wait_for(state="hidden", timeout=15000)
    await progress("exporting_settlements", f"正在导出结算报表 {begin} 至 {end}")
    await page.get_by_role("button", name="导出", exact=True).click(timeout=15000)
    await page.get_by_text("开始时间", exact=True).click(timeout=15000)
    await choose_day(page, begin, check_stop)
    await choose_day(page, end, check_stop)
    await page.get_by_role("button", name="确认", exact=True).click(timeout=15000)
    caption = page.get_by_text("请选择导出的时间范围", exact=True)
    dialog = caption.locator("xpath=../..")
    selected_range = f"{begin:%d/%m/%Y}" if begin == end else f"{begin:%d/%m/%Y} - {end:%d/%m/%Y}"
    await dialog.get_by_text(selected_range, exact=True).wait_for(timeout=15000)
    await check_stop()
    await dialog.get_by_role("button", name="导出", exact=True).click(timeout=15000)
    await caption.wait_for(state="hidden", timeout=60000)
    return existing


async def wait_report(page, existing, check_stop, progress):
    clock = asyncio.get_running_loop().time
    start = clock()
    refresh_at = start + 30
    report_name = None
    await progress("waiting_settlement_export", "正在等待 TikTok 生成结算报表")
    try:
        async with asyncio.timeout_at(start + 180) as deadline:
            while True:
                await check_stop()
                refresh = clock() >= refresh_at
                if refresh:
                    await progress("waiting_settlement_export", f"等待 TikTok 生成结算报表，已等待 {int(clock()-start)} 秒")
                    refresh_at = clock() + 30
                fresh = await read_history(page, check_stop, refresh=refresh) - existing
                if len(fresh) > 1 or (fresh and report_name and report_name not in fresh):
                    raise RuntimeError("同时生成了多份报表，无法确认本次结算导出的文件")
                if fresh:
                    if not report_name:
                        report_name = next(iter(fresh))
                        deadline.reschedule(start + 600)
                    row = page.get_by_text(report_name, exact=True).locator("xpath=../..")
                    if await row.get_by_text(re.compile("失败")).count():
                        raise GenerationFailed("TikTok 结算报表生成失败")
                    button = row.get_by_role("button", name="下载", exact=True)
                    if await button.count() and await button.is_enabled(timeout=5000):
                        return button
                await asyncio.sleep(5)
    except asyncio.TimeoutError as error:
        reason = "等待 TikTok 结算报表生成超时" if report_name else "TikTok 导出历史中没有出现本次报表"
        raise RuntimeError(f"{reason}，请稍后重试") from error


async def download_report(page, window, destination, check_stop, progress):
    begin, end = (date.fromisoformat(window[key]) for key in ("start", "end"))
    if not 0 <= (end - begin).days < 90:
        raise RuntimeError("结算导出区间必须为 1–90 天")
    for attempt in range(3):
        existing = await submit_export(page, begin, end, check_stop, progress)
        try:
            button = await wait_report(page, existing, check_stop, progress)
            break
        except GenerationFailed:
            if attempt == 2:
                raise
            await progress("exporting_settlements", f"平台生成失败，重新导出（第 {attempt+1} 次重试）")
            await asyncio.sleep(5)

    for attempt in range(3):
        await check_stop()
        message = "正在下载本次结算报表" if not attempt else f"重新下载原结算报表（第 {attempt} 次重试）"
        await progress("downloading_settlement_export", message)
        download = None
        try:
            async with page.expect_download(timeout=120000) as download_event:
                await button.click(timeout=15000)
            download = await download_event.value
            await asyncio.wait_for(download.save_as(destination), timeout=180)
            if destination.stat().st_size > MAX_BYTES:
                raise RuntimeError("结算报表超过 20MB")
            if not destination.stat().st_size:
                raise OSError("结算报表为空")
            return
        except (BrowserError, asyncio.TimeoutError, OSError):
            if download:
                await download.cancel()
            if attempt == 2:
                raise
            await asyncio.sleep(3)
