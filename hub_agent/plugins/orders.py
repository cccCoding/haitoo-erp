"""Export all orders from the authenticated MY seller page."""
import asyncio
import csv
import re
from collections import Counter
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import expect

from . import tiktok

TASK = "shop.orders.collect"
URL = "https://seller.tiktokshopglobalselling.com/order?shop_region=MY&selected_sort=6&tab=all"
LOCAL_URL = "https://seller-my.tiktok.com/order?selected_sort=6&tab=all"
FILE_NAME = re.compile(r"^全部\s*订单[-_].*\.csv$", re.I)
HEADERS = ("Order ID", "Created Time", "Seller SKU", "Quantity", "Order Status")
SKU_ID_HEADER = "SKU ID"


def retain_order_fields(source, destination):
    with source.open(encoding="utf-8-sig", newline="") as raw, destination.open("w", encoding="utf-8", newline="") as change:
        reader = csv.DictReader(raw, strict=True)
        reader.fieldnames = [key.strip() for key in reader.fieldnames or []]
        if any(reader.fieldnames.count(key) != 1 for key in HEADERS):
            raise RuntimeError("TikTok CSV 缺少订单 ID、创建时间、卖家 SKU、数量或状态")
        sku_id_columns = reader.fieldnames.count(SKU_ID_HEADER)
        if sku_id_columns > 1:
            raise RuntimeError("TikTok 订单 CSV 的 SKU ID 列重复")
        fields = (*HEADERS, SKU_ID_HEADER) if sku_id_columns else HEADERS
        writer = csv.DictWriter(change, fieldnames=fields)
        writer.writeheader()
        for row in reader:
            if None in row or any(row[key] is None for key in fields):
                raise RuntimeError("TikTok 订单 CSV 的商品行结构不完整")
            writer.writerow({key: row[key].strip() for key in fields})


async def download_orders(page, site, login, destination, check_stop, progress, *, shop_type="cross_border", bind_seller=None):
    if site != "MY":
        raise RuntimeError("订单导出目前仅支持马来西亚店铺")
    local = shop_type == "local"
    entry = LOCAL_URL if local else URL
    if local:
        tiktok.capture_context(page, site, shop_type)
    await progress("opening_order_export", "正在打开管理订单的全部标签页")
    await page.goto(entry, wait_until="domcontentloaded", timeout=60000)
    await login.wait(page, check_stop, progress)
    if urlsplit(page.url).path != "/order":
        await page.goto(entry, wait_until="domcontentloaded", timeout=60000)
        await login.wait(page, check_stop, progress)
    url = urlsplit(page.url)
    if not tiktok.allowed(page.url, site, shop_type) or url.path != "/order" or parse_qs(url.query).get("tab") != ["all"]:
        raise RuntimeError("未进入当前店铺管理订单的全部标签页")
    if local:
        seller = await tiktok.confirm_local_seller(page, check_stop)
        if bind_seller:
            await bind_seller(seller)
    tab = page.get_by_role("tab", name=re.compile(r"^全部(?:\s*[\d,]+)?$"))
    if not await tab.count():
        tab = page.get_by_text("全部", exact=True)
    await tab.wait_for(timeout=30000)
    if await tab.get_attribute("role") == "tab":
        await expect(tab).to_have_attribute("aria-selected", "true")

    await page.get_by_role("button", name="导出", exact=True).click(timeout=15000)
    drawer = page.locator(".p-drawer-inner:visible").filter(has=page.get_by_text("导出订单", exact=True))
    await drawer.wait_for(timeout=10000)
    all_orders = drawer.get_by_role("radio", name=re.compile("^当前标签页的所有订单"))
    await drawer.get_by_text("当前标签页的所有订单", exact=True).click(timeout=8000)
    await expect(all_orders).to_be_checked(timeout=5000)
    csv_option = drawer.get_by_role("radio", name="CSV", exact=True)
    if not await csv_option.is_checked():
        await drawer.get_by_text("CSV", exact=True).click(timeout=8000)
        await expect(csv_option).to_be_checked(timeout=5000)
    names = drawer.get_by_text(FILE_NAME)
    existing = Counter(await names.all_text_contents())

    await progress("exporting_orders", "正在请求导出全部订单的 CSV 报表")
    await drawer.get_by_role("button", name="导出", exact=True).click(timeout=12000)
    report = None
    for attempt in range(120):
        await check_stop()
        fresh = Counter(await names.all_text_contents()) - existing
        if sum(fresh.values()) > 1 or (fresh and report and report not in fresh):
            raise RuntimeError("同时出现多份订单报表，无法确认本次导出文件")
        if fresh:
            report = next(iter(fresh))
            # 平台按生成时间倒序，文件名的时间只到分钟。
            row = drawer.get_by_text(report, exact=True).first.locator("xpath=..")
            download = row.get_by_role("button", name="下载", exact=True)
            if await download.count() and await download.is_enabled():
                break
        if attempt == 24 and not report:
            raise RuntimeError("TikTok 导出历史中没有出现本次全部订单报表，请稍后重试")
        await asyncio.sleep(2)
    else:
        raise RuntimeError("等待全部订单报表生成超时")
    await progress("downloading_orders", "正在下载全部订单报表")
    async with page.expect_download(timeout=30000) as event:
        await download.click(timeout=5000)
    exported = await event.value
    await asyncio.wait_for(exported.save_as(destination), timeout=90)
