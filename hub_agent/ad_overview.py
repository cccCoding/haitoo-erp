"""只读取当前店铺 GMV Max 概览。同时读取已核对主账户的可用余额。"""
import asyncio
import re

from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from plugins import tiktok

PAYMENT = '/oec_ads/pa/api/common/query/payment/query_payment_summary'
BASE = '/oec_ads/shopping/v1/oec/'
OVERVIEW = BASE + 'stat/post_overview_stat'
ACCOUNT = BASE + 'get_onboard_info'
FIELDS = {
    'cost': 'cost',
    'sku_orders': 'onsite_roi2_shopping_sku',
    'cost_per_order': 'cost_per_onsite_roi2_shopping_sku',
    'gross_revenue': 'onsite_roi2_shopping_value',
    'roi': 'onsite_roi2_shopping',
}


def parse_chart(data, start, end):
    chart = data['chart']
    dates = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    series = {series['name']: series['data'] for series in chart['series']}
    if (chart['categories'] != dates or len(series) != len(chart['series'])
            or any(len(series.get(key, [])) != len(dates) for key in FIELDS.values())):
        raise ValueError('广告概览日期或指标不完整，请重试')
    rows = []
    for index, day in enumerate(dates):
        row = {'stat_date': day}
        for name, key in FIELDS.items():
            value = series[key][index]
            if value in ('-', None, '') and name in ('roi', 'cost_per_order'):
                value = None
            elif name == 'sku_orders':
                value = int(str(value))
            row[name] = value
        rows.append(row)
    if sum(Decimal(str(row['cost'])) for row in rows) != Decimal(str(data['statistics']['cost'])):
        raise ValueError('广告日成本与概览合计不一致，请稍后重试')
    return rows


def parse_balance(payload, currency):
    if payload.get('code') not in (0, '0'):
        return None
    total = payload['data']['adv_full_balance']['sum_total_balance']
    amount = str(total['valid_amount'])
    if total['currency']['currency'] == currency and re.fullmatch(r'-?[0-9]{1,18}(?:[.][0-9]{1,6})?', amount):
        return amount
    return None


async def read_balance(responses, account_id, currency):
    while True:
        response = await responses.get()
        if str(response.request.post_data_json.get('adv_id')) == str(account_id):
            return parse_balance(await response.json(), currency)


async def collect(page, site, days, check_stop, progress, login=None, shop_type='cross_border'):
    host = tiktok.profile(site, shop_type)['host']
    payments = asyncio.Queue()

    def capture(response):
        url = urlsplit(response.url)
        if (url.scheme == 'https' and url.netloc == host and url.path == PAYMENT
                and response.ok and response.request.method == 'POST'):
            payments.put_nowait(response)

    page.on('response', capture)
    try:
        return await collect_overview(page, site, days, check_stop, progress, login, shop_type, payments)
    finally:
        page.remove_listener('response', capture)


async def collect_overview(page, site, days, check_stop, progress, login, shop_type, payments):
    config = tiktok.profile(site, shop_type)
    host = config['host']
    await check_stop()
    await progress('collecting_ads', '正在读取店铺广告概览')

    def matches(response, path):
        url = urlsplit(response.url)
        return url.scheme == 'https' and url.netloc == host and url.path == path and response.ok

    async with page.expect_response(lambda r: matches(r, ACCOUNT), timeout=60000) as account, \
            page.expect_response(lambda r: matches(r, OVERVIEW), timeout=60000) as overview:
        await page.goto(f'https://{host}/ads-creation?shop_region={site}', wait_until='domcontentloaded', timeout=60000)
        if login:
            await login.wait(page, check_stop, progress)
            if tiktok.allowed(page.url, site, shop_type) and not urlsplit(page.url).path.startswith('/ads-creation'):
                await page.goto(f'https://{host}/ads-creation?shop_region={site}', wait_until='domcontentloaded', timeout=60000)
    metadata, response = await account.value, await overview.value
    query = parse_qs(urlsplit(response.url).query)
    seller = query.get('oec_seller_id')
    if (not seller or len(seller) != 1 or seller != parse_qs(urlsplit(metadata.url).query).get('oec_seller_id')
            or not tiktok.allowed(page.url, site, shop_type)):
        raise ValueError('无法确认广告概览所属店铺')
    info = (await metadata.json())['data']
    accounts = [a for a in info['adv_info_in_bc'] if [str(a['id'])] == query.get('aadvid')]
    if len(accounts) != 1 or str(accounts[0]['id']) != str(info['primary_adv_id']):
        raise ValueError('广告概览与店铺主广告账户不一致')
    account_info = accounts[0]
    timezone = account_info['timezone']
    ZoneInfo(timezone)
    params = response.request.post_data_json
    end = date.fromisoformat(params['end_time'])
    start = end - timedelta(days=days)
    await check_stop()
    result = await page.evaluate("""async ([url, body]) => {
        const r = await fetch(url, {method:'POST', credentials:'same-origin', redirect:'error',
            headers:{'Content-Type':'application/json'}, body:JSON.stringify(body), signal:AbortSignal.timeout(45000)})
        return r.ok ? r.json() : null
    }""", [response.url, {**params, 'start_time': start.isoformat(), 'end_time': end.isoformat(),
                           'query_list': list(FIELDS.values())}])
    await check_stop()
    if not result or result.get('code') not in (0, '0') or not result.get('data', {}).get('chart'):
        raise ValueError('广告概览不可用，请检查广告权限或稍后重试')
    currency = account_info['currency']['name']
    report = dict(seller_id=seller[0], currency=currency, timezone=timezone,
                  rows=parse_chart(result['data'], start, end))
    try:
        balance = await asyncio.wait_for(read_balance(payments, account_info['id'], currency), 8)
    except Exception:
        # 支付权限或接口异常不应导致已校验的广告日报丢失。
        balance = None
    if balance is not None:
        report['balance'] = balance
    else:
        await progress('collecting_ads', '未获取到主账户可用余额，将仅保存广告概览')
    await check_stop()
    return report
