"""Download the statement report from the seller's existing browser session."""
import asyncio
import re
from datetime import date
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import expect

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
    await page.goto(entry, wait_until="domcontentloaded", timeout=60000)
    await login.wait(page, check_stop, progress)
    if urlsplit(page.url).path != path:
        await page.goto(entry, wait_until="domcontentloaded", timeout=60000)
        await login.wait(page, check_stop, progress)
    current = urlsplit(page.url)
    if (not tiktok.allowed(page.url, site, shop_type) or current.path != path
            or local and parse_qs(current.query).get("tab") != ["settled_tab"]):
        raise RuntimeError("登录后未进入目标店铺的结算单页面")
    tab = page.get_by_role("tab", name="已结算" if local else "按结算单查看", exact=True)
    await expect(tab).to_have_attribute("aria-selected", "true", timeout=30000)
    if local:
        seller = await tiktok.confirm_local_seller(page, check_stop)
        if bind_seller:
            await bind_seller(seller)


async def choose_day(page, target, check_stop):
    panels = page.locator(".p-panel-date:visible")
    await expect(panels).to_have_count(2, timeout=10000)
    left_header = panels.first.locator(".p-picker-header")
    labels = left_header.locator(".p-picker-header-label")
    await expect(labels).to_have_count(2, timeout=5000)
    year_text, month_text = await labels.all_text_contents()
    year = re.fullmatch(r"(\d{4})年", year_text.strip())
    month = re.fullmatch(r"(\d{1,2})月", month_text.strip())
    if not year or not month:
        raise RuntimeError("无法识别结算报表日历，请确认商家中心使用简体中文")
    shown = int(year[1]) * 12 + int(month[1]) - 1
    desired = target.year * 12 + target.month - 1
    steps = desired - shown
    if steps < 0:
        arrows = left_header.locator(".p-picker-header-icon").filter(has=page.locator("svg.arco-icon-left"))
    else:
        arrows = panels.last.locator(".p-picker-header-icon").filter(has=page.locator("svg.arco-icon-right"))
        steps = max(0, steps - 1)
    for _ in range(abs(steps)):
        await check_stop()
        await arrows.click(timeout=5000)
    panel = panels.filter(has=page.locator(".p-picker-header-label").get_by_text(f"{target.year}年", exact=True))
    panel = panel.filter(has=page.locator(".p-picker-header-label").get_by_text(f"{target.month:02d}月", exact=True)
                         .or_(page.locator(".p-picker-header-label").get_by_text(f"{target.month}月", exact=True)))
    day = panel.locator(".p-picker-cell-in-view .p-picker-date-value").get_by_text(f"{target.day:02d}", exact=True)
    await day.click(timeout=5000)


async def download_report(page, window, destination, check_stop, progress):
    begin, end = (date.fromisoformat(window[key]) for key in ("start", "end"))
    if not 0 <= (end - begin).days < 90:
        raise RuntimeError("结算导出区间必须为 1–90 天")
    await check_stop()
    history = page.get_by_role("button", name="导出历史记录", exact=True)
    history_title = page.get_by_text("已导出报告", exact=True)
    names = page.get_by_text(FILE_NAME)
    if not await history_title.is_visible():
        await history.click(timeout=20000)
    await history_title.wait_for(timeout=10000)
    await names.first.or_(page.get_by_text("暂无已导出报告", exact=True)).first.wait_for(timeout=15000)
    existing = set(await names.all_text_contents())
    await history.click(timeout=10000)
    await history_title.wait_for(state="hidden", timeout=10000)

    await progress("exporting_settlements", f"正在导出结算报表 {begin} 至 {end}")
    await page.get_by_role("button", name="导出", exact=True).click(timeout=15000)
    await page.get_by_text("开始时间", exact=True).click(timeout=5000)
    await choose_day(page, begin, check_stop)
    await choose_day(page, end, check_stop)
    await page.get_by_role("button", name="确认", exact=True).click(timeout=5000)
    caption = page.get_by_text("请选择导出的时间范围", exact=True)
    dialog = caption.locator("xpath=../..")
    selected_range = f"{begin:%d/%m/%Y}" if begin == end else f"{begin:%d/%m/%Y} - {end:%d/%m/%Y}"
    await dialog.get_by_text(selected_range, exact=True).wait_for(timeout=5000)
    await check_stop()
    await dialog.get_by_role("button", name="导出", exact=True).click(timeout=5000)
    await caption.wait_for(state="hidden", timeout=20000)
    if not await history_title.is_visible():
        await history.click(timeout=10000)
    await history_title.wait_for(timeout=15000)

    await progress("waiting_settlement_export", "正在等待 TikTok 生成结算报表")
    report_name = None
    for attempt in range(90):
        await check_stop()
        fresh = set(await names.all_text_contents()) - existing
        if len(fresh) > 1 or (fresh and report_name and report_name not in fresh):
            raise RuntimeError("同时生成了多份报表，无法确认本次结算导出的文件")
        if fresh:
            report_name = next(iter(fresh))
            row = page.get_by_text(report_name, exact=True).locator("xpath=../..")
            if await row.get_by_text(re.compile("失败")).count():
                raise RuntimeError("TikTok 结算报表生成失败")
            button = row.get_by_role("button", name="下载", exact=True)
            if await button.is_enabled():
                break
        if not report_name and attempt == 20:
            raise RuntimeError("TikTok 导出历史中没有出现本次报表，请稍后重试")
        if attempt % 10 == 9:
            await history.click(timeout=5000)
            await history_title.wait_for(state="hidden", timeout=5000)
            await history.click(timeout=5000)
            await history_title.wait_for(timeout=5000)
        await asyncio.sleep(2)
    else:
        raise RuntimeError("等待 TikTok 结算报表生成超时，请稍后重试")

    await progress("downloading_settlement_export", "正在下载本次结算报表")
    async with page.expect_download(timeout=30000) as download_event:
        await button.click(timeout=5000)
    download = await download_event.value
    await asyncio.wait_for(download.save_as(destination), timeout=45)
    if not 0 < destination.stat().st_size <= MAX_BYTES:
        raise RuntimeError("结算报表为空或超过 20MB")
