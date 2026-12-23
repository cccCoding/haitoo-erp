"""马来西亚店铺页面与采集适配。"""
import asyncio
import json
import re
from playwright.async_api import TimeoutError as BrowserTimeout, expect
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import urlsplit, parse_qs, urlencode

from error_diagnostics import safe_text

# 声明代码实现的能力；公司与成员授权始终由 ERP 后台校验。
# 环境入口、在售总数、商品分页和SKU明细仍须每次核验。
CAPABILITIES={'shop.collect':['MY'],'listing.catalog':['MY']}
PROFILES={('MY','cross_border'):{
    'url':'https://seller.tiktokshopglobalselling.com/product/manage?shop_region=MY',
    'host':'seller.tiktokshopglobalselling.com','api_host':'api16-normal-sg.tiktokshopglobalselling.com','timezone':'Asia/Kuala_Lumpur',
    'upload_url':'https://seller.tiktokshopglobalselling.com/product/batch/publish?step=2&shop_region=MY'},
    ('MY','local'):{
        'url':'https://seller-my.tiktok.com/product/manage?shop_region=MY',
        'host':'seller-my.tiktok.com','api_host':'seller-my.tiktok.com','timezone':'Asia/Kuala_Lumpur',
        'upload_url':'https://seller-my.tiktok.com/product/batch/publish?entry-from=hub&shop_region=MY&step=2'}}


def profile(site,shop_type='cross_border'):
    value=PROFILES.get((site,shop_type))
    if value is None:raise RuntimeError('当前仅支持马来西亚（MY）的跨境店和本土店，所选站点或店铺类型不支持执行')
    return value


def site_timezone(site):
    try:
        return ZoneInfo(profile(site)['timezone'])
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError('连接器缺少站点时区数据，请更新或重新安装新版连接器后重试') from exc


def allowed(url,site,shop_type='cross_border'):
    p=urlsplit(url)
    config=PROFILES.get((site,shop_type))
    regions=parse_qs(p.query,keep_blank_values=True).get('shop_region',[])
    return bool(config and p.scheme=='https' and not p.username and not p.password
                and p.hostname==config['host'] and p.port in (None,443)
                and (not regions or regions==[site]))


def identity_payload(payload,site):
    if not isinstance(payload,dict) or payload.get('code') not in (0,'0',None):return None
    data=payload.get('data',{})
    if not isinstance(data,dict):return None
    # 仅识别明确的当前店铺对象，不遍历商品、订单中的其他seller_id。
    candidates=[data[k] for k in ('shop_info','seller_info','current_shop') if isinstance(data.get(k),dict)]
    for obj in candidates:
        sid=obj.get('shop_id') or obj.get('seller_id')
        name=obj.get('shop_name') or obj.get('seller_name')
        region=obj.get('shop_region') or obj.get('region')
        if sid and isinstance(name,str) and region==site:
            return {'site':site,'external_id':str(sid),'name':name[:255]}
    return None


PRODUCTS_PATH='/api/v1/product/local/products/list'
SKUS_PATH='/api/v1/product/local/product/skus/list'
LOCAL_WORKBENCH_PATH='/api/v1/seller/workbench/get_all_sellers'
# 只保留正常页面使用的业务参数；不复制签名、令牌、Cookie或指纹。
BUSINESS_QUERY={'is_need_target_stock','page_number','page_size','product_sort_fields','product_sort_types',
    'same_product_page_size','sku_number','tab_id','locale','language','oec_seller_id','seller_id','aid','app_name','device_platform'}


def response_shape(value):
    """只记录已知字段的类型及数量，不上传任意响应内容或店铺数据。"""
    if isinstance(value,list):return f'list[{len(value)}]'
    if not isinstance(value,dict):return type(value).__name__
    fields={}
    for key in ('products','product_list','items','list','records','result','page_number','total_product_count','total','count'):
        if key not in value:continue
        item=value[key]
        if key in ('page_number','total_product_count','total','count') and type(item) is int and 0<=item<=100000:
            fields[key]=item
        else:fields[key]=f'list[{len(item)}]' if isinstance(item,list) else type(item).__name__
    return {'field_count':len(value),**fields}


def request_diagnostic(path,params,result):
    """供ERP步骤日志使用，受事件500字符上限约束；不保留URL查询串。"""
    payload=result.get('data')
    code=payload.get('code') if isinstance(payload,dict) else None
    if not (type(code) is int and abs(code)<=10**12 or code=='0'):code=type(code).__name__
    info={'path':path,'http':result.get('status'),'code':code,
          'envelope':type(payload).__name__,'data':response_shape(payload.get('data') if isinstance(payload,dict) else None)}
    for key in ('page_number','page_size','sku_number','tab_id'):
        value=str(params.get(key,''))
        if re.fullmatch(r'[0-9]{1,6}',value):info[key]=value
    return ('TikTok接口诊断 '+json.dumps(info,ensure_ascii=False,separators=(',',':')))[:500]


def product_response(response,site,shop_type='cross_border'):
    parsed=urlsplit(response.url)
    return parsed.scheme=='https' and parsed.hostname==profile(site,shop_type)['api_host'] and parsed.path==PRODUCTS_PATH and response.request.method=='GET'


def local_seller_id(payload, request_url):
    if not isinstance(payload, dict) or payload.get('code') not in (0, '0'):
        return None
    data = payload.get('data')
    sellers = data.get('sellers_data') if isinstance(data, dict) else None
    ids = parse_qs(urlsplit(request_url).query).get('seller_id', [])
    if not isinstance(sellers, dict) or len(ids) != 1 or not ids[0].isascii() or not ids[0].isdigit() or int(ids[0]) == 0:
        return None
    matches = []
    for entry in sellers.values():
        if not isinstance(entry, dict) or entry.get('operation_mode') != 'self_service':
            continue
        seller = entry.get('global_seller')
        records = seller.get('seller_map') if isinstance(seller, dict) and seller.get('base_region') == 'MY' else None
        if isinstance(records, list):
            matches.extend(record for record in records if isinstance(record, dict)
                and record.get('region') == 'MY' and record.get('seller_id') == ids[0])
    return ids[0] if len(matches) == 1 else None


async def confirm_local_seller(page, check_stop, *, params=None):
    state = capture_context(page, 'MY', 'local')
    for _ in range(40):
        await check_stop()
        if not allowed(page.url, 'MY', 'local'):
            break
        if state.get('seller'):
            seller = state['seller']
            if (state.get('expected_seller') and seller != state['expected_seller']) or (params is not None and params.get('seller_id') != seller):
                raise RuntimeError('当前本土店与任务开始时的店铺身份不一致')
            state['expected_seller'] = seller
            return seller
        await asyncio.sleep(.25)
    raise RuntimeError('无法确认当前马来西亚本土店身份，请检查登录和店铺入口')


def capture_context(page,site,shop_type='cross_border'):
    state=getattr(page,'_matrix_product_context',None)
    if state is not None:return state
    state={}
    def remember(response):
        if product_response(response,site,shop_type):
            parsed=urlsplit(response.url)
            state['params']={k:v[-1] for k,v in parse_qs(parsed.query).items() if k in BUSINESS_QUERY}
    state['listener']=remember
    page.on('response',remember)
    if shop_type == 'local':
        generation = 0
        seller_requests = {}

        def remember_request(request):
            nonlocal generation
            if request.is_navigation_request() and request.frame == page.main_frame:
                state.pop('seller', None)
                generation += 1
                seller_requests.clear()
            elif (request.method == 'POST' and allowed(request.url, site, shop_type)
                  and urlsplit(request.url).path == LOCAL_WORKBENCH_PATH):
                seller_requests[request] = generation

        async def remember_seller(response):
            request_generation = seller_requests.pop(response.request, None)
            if request_generation != generation or not response.ok:
                return
            try:
                seller = local_seller_id(await response.json(), response.url)
            except (ValueError, TypeError, AttributeError):
                seller = None
            if request_generation == generation:
                state['seller'] = seller

        state['seller_listeners'] = (remember_request, remember_seller)
        page.on('request', remember_request)
        page.on('response', remember_seller)
    page._matrix_product_context=state
    return state


async def open_environment(page,site,check_stop,progress,login_session=None,*,shop_type='cross_border',analysis_only=False):
    config=profile(site,shop_type)
    capture_context(page,site,shop_type)
    if analysis_only:
        await progress('opening_product_analysis','正在确认商品分析页登录状态')
        await page.goto(f"https://{config['host']}{ANALYSIS_PATH}?shop_region={site}",wait_until='domcontentloaded',timeout=60000)
        if login_session is not None:
            await login_session.wait(page,check_stop,progress)
        if not allowed(page.url,site,shop_type):
            raise RuntimeError('登录后未进入目标站点')
        return
    await progress('opening_shop','正在打开所选环境的商品管理页')
    await page.goto(config['url'],wait_until='domcontentloaded',timeout=60000)
    if login_session is not None:
        await login_session.wait(page,check_stop,progress)
        # 登录可能落到首页，重新打开任务入口以捕获当前环境的商品接口。
        if urlsplit(page.url).path != '/product/manage':
            await page.goto(config['url'],wait_until='domcontentloaded',timeout=60000)
            await login_session.wait(page,check_stop,progress)
        if not allowed(page.url,site,shop_type) or urlsplit(page.url).path != '/product/manage':
            raise RuntimeError('登录后未进入目标站点的商品管理页，请核对环境')
        await page.get_by_role('tab',name=re.compile(r'^(?:在售|Live|On sale)\s*[\d,]+$',re.I)).wait_for(state='visible',timeout=30000)
        if shop_type == 'local': await confirm_local_seller(page, check_stop)
        return
    for tick in range(600):
        await check_stop()
        if 'login' not in page.url.lower():
            if not allowed(page.url,site,shop_type):raise RuntimeError('当前页面不属于目标店铺入口，请核对环境站点')
            return
        if tick==0:
            await page.bring_to_front()
            await progress('waiting_login','请在当前Hub环境完成登录与验证，最多等待10分钟')
        await asyncio.sleep(1)
    raise RuntimeError('等待登录超时，请在目标环境完成登录后重试')


def number(text):
    text=text.strip().replace(',','')
    if not re.fullmatch(r'\d+',text):raise RuntimeError('商品流量不是明确整数，拒绝推测')
    return int(text)


def money(text):
    value=text.strip().replace(',','')
    if not re.fullmatch(r"\d+(?:\.\d{1,4})?",value):raise RuntimeError('SKU价格不是明确数值，拒绝推测')
    return value


def parse_sku(sku):
    sid=sku.get('id')
    if not isinstance(sid,str) or not sid:raise RuntimeError('SKU接口缺少明确的字符串SKU ID')
    prices=[v for v in (sku.get('region_prices') or []) if v.get('region')=='MY' and v.get('currency')=='MYR']
    base=sku.get('base_price',{})
    if base.get('region')=='MY' and base.get('currency')=='MYR':price=base
    elif len(prices)==1:price=prices[0]
    else:raise RuntimeError('SKU接口缺少唯一MYR价格')
    quantities=sku.get('quantities')
    if not isinstance(quantities,list) or not quantities:raise RuntimeError('SKU接口未提供库存明细')
    stock=0
    for quantity in quantities:
        value=quantity.get('available_quantity')
        if not isinstance(value,int) or isinstance(value,bool) or value<0:raise RuntimeError('SKU可用库存不是明确的非负整数')
        stock+=value
    seller=sku.get('seller_sku')
    return {'external_id':sid,'seller_sku':seller.strip() if isinstance(seller,str) and seller.strip() else None,
        'stock':stock,'price':money(str(price.get('sale_price',''))),'sale_price':money(str(price['promotion_price'])) if price.get('promotion_price') not in (None,'') else None,'currency':'MYR'}


ANALYSIS_PATH='/compass/product-analysis'
ANALYSIS_COLUMNS={'gmv':'GMV','impressions':'商品曝光次数','clicks':'商品点击量','sales_count':'归因成交件数'}


async def analysis_columns(page):
    """只补选缺少的指标，保留用户已有的其他列。"""
    headers=page.locator('th, [role="columnheader"]')
    names=await headers.all_text_contents()
    if all(any(re.sub(r'\s+','',name)==label for name in names) for label in ANALYSIS_COLUMNS.values()):return
    edit=page.get_by_role('button',name=re.compile(r'自定义指标|Customize metrics|Edit metrics',re.I))
    if await edit.count()==1:
        await edit.click()
    else:
        export=page.get_by_text(re.compile(r'^(导出数据|Export data)$')).last
        # 平台的编辑指标按钮只有图标，位于导出数据控件之前。
        control=export.locator('xpath=ancestor-or-self::*[self::button or @role="button"][1]')
        if not await control.count():control=export.locator('..')
        await control.locator('xpath=preceding-sibling::*[1]').click()
    title=page.get_by_text('自定义指标',exact=True)
    await title.wait_for(state='visible',timeout=15000)
    dialog=title.locator('xpath=ancestor::*[.//button[normalize-space(.)="确定"] or .//*[@role="button" and normalize-space(.)="确定"]][1]')
    for label in ANALYSIS_COLUMNS.values():
        checkbox=dialog.get_by_role('checkbox',name=label,exact=True)
        if await checkbox.count()!=1:
            checkbox=dialog.get_by_text(label,exact=True).first.locator('xpath=ancestor::label[1]').locator('input[type="checkbox"], [role="checkbox"]')
        if await checkbox.count()!=1:raise RuntimeError(f'无法唯一识别自定义指标：{label}')
        if not await checkbox.is_checked():
            await dialog.get_by_text(label,exact=True).first.click()
            await expect(checkbox).to_be_checked()
    await dialog.get_by_role('button',name='确定',exact=True).click()
    await title.wait_for(state='hidden',timeout=15000)
    for label in ANALYSIS_COLUMNS.values():
        await expect(headers.filter(has_text=re.compile(r'^\s*'+re.escape(label)+r'\s*$'))).to_have_count(1)


ANALYSIS_API_PATH='/api/v3/insights/seller/ttp/product/list'
ANALYSIS_PAGE_SIZE=500
ANALYSIS_NOT_MATCHED='商品分析分页未匹配到该商品'
ANALYSIS_FIELDS={'impressions':'product_impression_pv','clicks':'product_click_pv','sales_count':'items_sold'}

# 商品列表一页含 50 个商品及其完整 SKU，大店响应可达数 MB；30 秒会把慢店误判为失败。
# 单次超时只用于判定“这一次没等到”，失败后由 SellerApi 重试、必要时缩小分页重读。
PRODUCT_LIST_TIMEOUT_MS=90_000
SKU_DETAIL_TIMEOUT_MS=60_000
ANALYSIS_TIMEOUT_MS=60_000
API_ATTEMPTS=2
API_RETRY_DELAY_SECONDS=3
REQUEST_POLL_SECONDS=2
PRODUCT_PAGE_SIZES=(50,25)


def request_timeout_ms(path):
    if path==PRODUCTS_PATH:return PRODUCT_LIST_TIMEOUT_MS
    if path==SKUS_PATH:return SKU_DETAIL_TIMEOUT_MS
    return ANALYSIS_TIMEOUT_MS


# 页内请求保留 Cookie、region 头与浏览器同源信息；中止原因回传为结构化标记，避免把 DOMException 直接抛给用户。
FETCH_SCRIPT=r"""async args=>{
    const url=new URL(args.path,args.origin);
    for(const[k,v]of Object.entries(args.params))url.searchParams.set(k,String(v));
    const control=new AbortController();const timer=setTimeout(()=>control.abort(),args.timeout);
    try{
        const r=await fetch(url.toString(),{method:args.body===null?'GET':'POST',credentials:'include',headers:{'content-type':'application/json','x-tt-oec-region':'MY'},body:args.body===null?undefined:JSON.stringify(args.body),signal:control.signal});
        const text=await r.text();let data=null;try{data=JSON.parse(text)}catch{};
        return {status:r.status,data};
    }catch(error){
        return {status:null,data:null,error:control.signal.aborted?'timeout':'interrupted'};
    }finally{clearTimeout(timer)}
}"""


class CollectionRequestTimeout(RuntimeError):
    """接口在限定时间内未返回或请求被中止；分页读取捕获后降级重读。"""


def interrupted_diagnostic(path,params,timeout,error,attempts):
    """记录中止原因与分页参数；不包含 Cookie、令牌或任何业务数据。"""
    info={'path':path,'http':None,'error':error,'timeout_ms':timeout,'attempts':attempts}
    for key in ('page_number','page_size','sku_number','tab_id'):
        value=str(params.get(key,''))
        if re.fullmatch(r'[0-9]{1,6}',value):info[key]=value
    return ('TikTok接口诊断 '+json.dumps(info,ensure_ascii=False,separators=(',',':')))[:500]


def page_interrupted(exc):
    """把 Playwright 的页面级失败转成可执行的中文提示，保留脱敏后的原始原因。"""
    message=safe_text(exc,300)
    if re.search(r'Execution context was destroyed|because of a navigation|Target page, context or browser has been closed|Target closed|Browser has been closed',message,re.I):
        return RuntimeError('采集过程中页面被刷新、跳转或关闭，接口请求已中断；请保持该环境窗口打开且不要操作页面后重试')
    return RuntimeError(f'TikTok商品接口读取失败：{message}')


class SellerApi:
    """按路径限时读取卖家接口：中止或超时时有限重试，业务错误保持原有诊断。"""
    def __init__(self,page,config,site,shop_type,state,check_stop,wait_verification,confirm_seller,progress):
        self.page=page;self.config=config;self.site=site;self.shop_type=shop_type;self.state=state
        self.check_stop=check_stop;self.wait_verification=wait_verification
        self.confirm_seller=confirm_seller;self.progress=progress

    async def get(self,path,params,body=None):
        timeout=request_timeout_ms(path)
        for attempt in range(1,API_ATTEMPTS+1):
            await self.check_stop();await self.wait_verification()
            if not allowed(self.page.url,self.site,self.shop_type):raise RuntimeError('商品管理页入口发生变化，停止读取')
            if self.shop_type=='local':await self.confirm_seller(params=params)
            pending=asyncio.ensure_future(self.page.evaluate(FETCH_SCRIPT,{'origin':'https://'+self.config['api_host'],
                'path':path,'params':params,'body':body,'timeout':timeout}))
            try:
                # 更长的单次超时不能拖慢停止：等待期间按秒检查停止和租约。
                while not pending.done():
                    await asyncio.wait([pending],timeout=REQUEST_POLL_SECONDS)
                    if not pending.done():await self.check_stop()
            finally:
                if not pending.done():
                    pending.cancel()
                    await asyncio.sleep(0)
            try:
                result=pending.result()
            except Exception as exc:
                raise page_interrupted(exc) from exc
            if not isinstance(result,dict):result={'status':None,'data':None,'error':'interrupted'}
            if result.get('error'):
                diagnostic=interrupted_diagnostic(path,params,timeout,result['error'],attempt)
                self.state['last_request_diagnostic']=diagnostic
                if attempt<API_ATTEMPTS:
                    await asyncio.sleep(API_RETRY_DELAY_SECONDS)
                    continue
                await self.progress('collection_api_diagnostic',diagnostic)
                reason='等待超时' if result['error']=='timeout' else '请求被中断'
                raise CollectionRequestTimeout(f'TikTok商品接口{reason}（{timeout//1000} 秒，已尝试 {attempt} 次），'
                    '请检查该环境的网络、代理和登录状态后重试')
            payload=result.get('data')
            self.state['last_request_diagnostic']=request_diagnostic(path,params,result)
            if result.get('status')==200 and isinstance(payload,dict) and payload.get('code') in (0,'0'):return payload.get('data')
            if attempt==1 and await self.wait_verification():continue
            await self.progress('collection_api_diagnostic',self.state['last_request_diagnostic'])
            code=payload.get('code') if isinstance(payload,dict) else None
            if not (type(code) is int and abs(code)<=10**12 or code=='0'):code='缺失或非标准'
            raise RuntimeError(f'TikTok商品接口读取失败（HTTP {result.get("status")}，code {code}），请检查当前环境的登录或安全验证')


def parse_analysis_item(item):
    if not isinstance(item,dict) or not isinstance(item.get('meta'),dict):raise RuntimeError('商品分析接口商品结构无法识别')
    meta=item['meta']
    pid=meta.get('product_id')
    if not isinstance(pid,str) or not pid:raise RuntimeError('商品分析接口缺少明确商品ID')
    stats_v3=item.get('stats_v3')
    if not isinstance(stats_v3,dict) or not isinstance(stats_v3.get('total'),dict):raise RuntimeError(f'商品 {pid} 的分析指标结构无法识别')
    stats=stats_v3['total']
    values={}
    for key,field in ANALYSIS_FIELDS.items():
        value=stats.get(field)
        if value is None:raise RuntimeError(f'商品 {pid} 的分析指标缺失：{field}')
        values[key]=number(str(value))
    gmv=stats.get('gmv')
    if not isinstance(gmv,dict) or gmv.get('currency_code')!='MYR' or not isinstance(gmv.get('amount'),str):
        raise RuntimeError(f'商品 {pid} 的GMV缺少明确MYR金额')
    values['gmv']=money(gmv['amount'])
    return pid,values


def analysis_page(data):
    if not isinstance(data,dict) or not isinstance(data.get('list_control'),dict):
        raise RuntimeError('商品分析接口结构无法识别')
    control=data['list_control'].get('next_pagination')
    if not isinstance(control,dict):raise RuntimeError('商品分析接口缺少分页信息')
    total=control.get('total')
    if not isinstance(total,int) or isinstance(total,bool) or not 0<=total<=100000:raise RuntimeError('商品分析接口未提供有效总数')
    if not isinstance(control.get('has_more'),bool):raise RuntimeError('商品分析接口缺少分页结束标记')
    items=data.get('items')
    # 平台的零条响应可能省略items字段，须有明确的总数及结束标记。
    if items is None and control.get('total')==0 and control.get('has_more') is False:items=[]
    if not isinstance(items,list):raise RuntimeError('商品分析接口商品列表结构无法识别')
    return items,control


async def collect_analysis(page,site,products,check_stop,progress,wait_verification,request,shop_type='cross_border'):
    config=profile(site,shop_type)
    today=datetime.now(site_timezone(site)).replace(hour=0,minute=0,second=0,microsecond=0)
    start=today-timedelta(days=29);end=today+timedelta(days=1)
    dates={'start':start.strftime('%Y-%m-%d'),'end':end.strftime('%Y-%m-%d')}
    query=urlencode({'shop_region':site,'timeRange':f"{dates['start']}|{dates['end']}",'shortcut':'last30days'})
    await check_stop()
    await progress('opening_product_analysis','正在打开数据分析－商品数据分析，选择最近30天')
    def matches(response):
        parsed=urlsplit(response.url)
        return parsed.scheme=='https' and parsed.hostname==config['api_host'] and parsed.path==ANALYSIS_API_PATH and response.request.method=='POST'
    pending=asyncio.get_running_loop().create_future()
    def remember(response):
        if matches(response) and not pending.done():pending.set_result(response)
    page.on('response',remember)
    try:
        await page.goto(f"https://{config['host']}{ANALYSIS_PATH}?{query}",wait_until='domcontentloaded',timeout=60000)
        await wait_verification()
        response=await asyncio.wait_for(pending,timeout=30)
    except (BrowserTimeout,asyncio.TimeoutError) as exc:
        raise RuntimeError('等待商品分析页正常接口请求超时，请检查登录或安全验证') from exc
    finally:
        page.remove_listener('response',remember)
    if not allowed(page.url,site,shop_type) or urlsplit(page.url).path!=ANALYSIS_PATH:raise RuntimeError('未进入目标店铺的商品数据分析页')
    try:
        await page.wait_for_function(r"""dates=>{
            const text=document.body.innerText+' '+[...document.querySelectorAll('input')].map(e=>e.value).join(' ');
            return dates.every(date=>text.includes(date)||text.includes(date.replaceAll('/','-')));
        }""",arg=[start.strftime('%Y/%m/%d'),today.strftime('%Y/%m/%d')],timeout=30000)
    except BrowserTimeout as exc:raise RuntimeError('商品分析页未显示最近30天的准确起止日期') from exc
    params={k:v[-1] for k,v in parse_qs(urlsplit(response.url).query).items() if k in BUSINESS_QUERY}
    # 接口提供完整指标；页面缺列时仍补选，便于人工核对。
    await page.locator('th, [role="columnheader"]').first.wait_for(state='visible',timeout=30000)
    await analysis_columns(page)
    body={'request':{'time_descriptor':dates,'search':{'channel_type':0},
        'list_control':{'pagination':{'page':0,'size':ANALYSIS_PAGE_SIZE},'rules':[{'field':'gmv','direction':2}]}}}
    collected={};page_number=0;total=None;read_count=0
    while True:
        body['request']['list_control']['pagination']['page']=page_number
        data=await request(ANALYSIS_API_PATH,params,body)
        batch,control=analysis_page(data)
        count=control.get('total')
        if total is None:total=count
        if count!=total:raise RuntimeError('商品分析分页期间总数发生变化，请重新采集')
        for item in batch:
            pid,values=parse_analysis_item(item)
            collected[pid]=values
        read_count+=len(batch)
        await progress('collecting_product_analysis',f'最近30天商品分析接口第 {page_number+1} 页读取完成：{len(batch)} 条，已核对 {len(collected)} 个商品')
        more=control.get('has_more')
        if not more:
            if read_count!=total:raise RuntimeError('商品分析接口分页条数与声明总数不一致')
            break
        next_page=control.get('next_page')
        if not batch or not isinstance(next_page,int) or isinstance(next_page,bool) or next_page!=page_number+1 or next_page>=500:
            raise RuntimeError('商品分析接口分页未前进或超过安全上限')
        page_number=next_page
    # 只有完整的去重分析列表才可代表店铺全部商品GMV。
    shop_gmv=format(sum((Decimal(values['gmv']) for values in collected.values()),Decimal('0')),'f') if len(collected)==total else None
    if products is None:
        return start,end,shop_gmv,[{'external_id':pid,**values} for pid,values in collected.items()]
    unavailable={'impressions':None,'clicks':None,'sales_count':None,'gmv':None,'traffic_reason':ANALYSIS_NOT_MATCHED}
    for product in products:product.update(collected.get(product['external_id'],unavailable))
    return start,end,shop_gmv


ORDER_COUNT_PATTERN=re.compile(r'^(?:找到\s*)?([0-9]+(?:,[0-9]{3})*)\s*个订单$|^(?:Found\s+)?([0-9]+(?:,[0-9]{3})*)\s+orders?$',re.I)


async def collect_order_count(page,site,check_stop,progress,wait_verification,shop_type='cross_border',*,bind_seller=None):
    config=profile(site,shop_type)
    await check_stop()
    await progress('opening_orders','正在打开管理订单－全部，读取订单总数')
    query=urlencode({'shop_region':site,'selected_sort':6,'tab':'all'})
    entry = f"https://{config['host']}/order?{query}"
    await page.goto(entry,wait_until='domcontentloaded',timeout=60000)
    if await wait_verification() and urlsplit(page.url).path != '/order':
        await page.goto(entry,wait_until='domcontentloaded',timeout=60000)
        await wait_verification()
    if shop_type == 'local':
        seller = await confirm_local_seller(page, check_stop)
        if bind_seller:
            await bind_seller(seller)
    if not allowed(page.url,site,shop_type) or urlsplit(page.url).path!='/order' or parse_qs(urlsplit(page.url).query).get('tab')!=['all']:
        raise RuntimeError('未进入管理订单的全部标签页')
    tab=page.get_by_role('tab',name=re.compile(r'^(?:全部|All)(?:\s*[\d,]+)?$',re.I))
    if not await tab.count():tab=page.get_by_text(re.compile(r'^(?:全部|All)$',re.I))
    await tab.wait_for(state='visible',timeout=30000)
    if await tab.count()!=1:raise RuntimeError('无法唯一识别全部订单标签')
    if await tab.get_attribute('aria-selected')!='true':await tab.click()
    if await tab.get_attribute('role')=='tab':await expect(tab).to_have_attribute('aria-selected','true')
    # 同时兼容筛选栏“找到 N 个订单”和列表上方“N 个订单”，两处有值时必须一致。
    labels=page.get_by_text(ORDER_COUNT_PATTERN)
    previous=None
    for _ in range(60):
        await check_stop()
        await wait_verification()
        if not allowed(page.url,site,shop_type) or urlsplit(page.url).path!='/order' or parse_qs(urlsplit(page.url).query).get('tab')!=['all']:
            raise RuntimeError('读取订单数量时离开了管理订单的全部标签页')
        counts=set()
        for label in await labels.all():
            if await label.is_visible():
                match=ORDER_COUNT_PATTERN.fullmatch((await label.inner_text()).strip())
                if match:counts.add(number(match.group(1) or match.group(2)))
        if len(counts)==1:
            count=counts.pop()
            if count==previous:
                await progress('collection_orders',f'管理订单－全部：{count} 个订单')
                return count
            previous=count
        else:previous=None
        await asyncio.sleep(.5)
    raise RuntimeError('全部订单页未显示唯一且稳定的明确订单数量，请核对登录、筛选条件或页面加载状态')


async def read_products(api,base_params,progress,check_stop):
    """逐页读取在售商品及完整SKU；超时后缩小分页重读，而不是让该环境直接失败。"""
    for index,page_size in enumerate(PRODUCT_PAGE_SIZES):
        try:
            return await read_product_pages(api,base_params,page_size,progress,check_stop)
        except CollectionRequestTimeout:
            if index+1==len(PRODUCT_PAGE_SIZES):raise
            smaller=PRODUCT_PAGE_SIZES[index+1]
            await progress('collecting',f'商品列表接口等待超时，改为每页 {smaller} 个商品重新读取（大店或网络较慢时会自动缩小分页）')


async def read_product_pages(api,base_params,page_size,progress,check_stop):
    params=dict(base_params)
    params.update(page_size=str(page_size),sku_number='100',is_need_target_stock='true')
    products=[];seen=set();total=None;page_number=1
    while True:
        params['page_number']=str(page_number)
        data=await api.get(PRODUCTS_PATH,params)
        if not isinstance(data,dict) or not isinstance(data.get('products'),list):
            await progress('collection_api_diagnostic',api.state['last_request_diagnostic'])
            raise RuntimeError('商品列表接口结构无法识别，请查看前一条TikTok接口诊断日志')
        count=data.get('total_product_count')
        if not isinstance(count,int) or isinstance(count,bool) or not 0<=count<=100000:raise RuntimeError('商品接口未返回有效在售总数')
        if total is None:
            total=count;await progress('collection_count',f'平台在售商品总数：{total}')
        if count!=total or data.get('page_number')!=page_number:raise RuntimeError('商品接口分页或在售数量发生变化，请重新采集')
        batch=data['products']
        if not batch and len(products)!=total:raise RuntimeError('在售商品接口返回了不完整分页')
        for product in batch:
            await check_stop()
            pid=product.get('product_id');expected=product.get('total_sku_count')
            if not isinstance(pid,str) or not pid or pid in seen:raise RuntimeError('商品接口包含空ID或重复商品ID')
            if not isinstance(expected,int) or isinstance(expected,bool) or not 1<=expected<=5000:raise RuntimeError(f'商品 {pid} 的SKU数量无效')
            raw=product.get('skus',[])
            if not isinstance(raw,list):raise RuntimeError('商品接口SKU结构无效')
            if len(raw)<expected:
                # 只有超过列表接口返回上限时，才直接读取该商品的SKU明细接口。
                extra={k:v for k,v in params.items() if k not in {'page_number','page_size','sku_number','product_sort_fields','product_sort_types','same_product_page_size'}}
                extra.update(product_id=pid,is_online_version=str(bool(product.get('is_online_version',True))).lower())
                try:
                    raw=await api.get(SKUS_PATH,extra)
                except CollectionRequestTimeout as exc:
                    raise RuntimeError(f'商品 {pid} 的SKU接口读取超时，请稍后重新采集') from exc
            if not isinstance(raw,list) or len(raw)!=expected:raise RuntimeError(f'商品 {pid} 的SKU接口条数与声明数量不一致')
            skus=[parse_sku(v) for v in raw]
            if len({s['external_id'] for s in skus})!=expected:raise RuntimeError(f'商品 {pid} 的SKU ID重复')
            products.append({'external_id':pid,'name':str(product.get('product_name',''))[:500],
                'sku_count':expected,'skus':skus,'impressions':None,'clicks':None,'active':True})
            seen.add(pid)
        await progress('collecting_products',f'第 {page_number} 页读取完成：{len(batch)} 个商品，累计 {len(products)}/{total}；已读取 {sum(p["sku_count"] for p in products)} 条SKU')
        if len(products)==total:break
        if len(products)>total or page_number>=500:raise RuntimeError('商品接口分页超过声明总数或安全上限')
        page_number+=1;await asyncio.sleep(.2)
    return products,total


async def collect(page,site,identity,check_stop,progress,*,shop_type='cross_border',products_only=False,step='products'):
    config=profile(site,shop_type)
    if not allowed(page.url,site,shop_type):raise RuntimeError('当前页面不属于目标店铺入口，拒绝采集')
    state=capture_context(page,site,shop_type)
    async def wait_verification():
        challenge=page.locator('#captcha_container')
        if not await challenge.is_visible():return False
        await page.bring_to_front()
        await progress('waiting_verification','TikTok要求安全验证，请在当前环境手动完成；最多等待10分钟，完成后自动继续')
        for _ in range(600):
            await check_stop()
            if not await challenge.is_visible():
                await progress('collecting','安全验证已完成，继续读取商品接口')
                return True
            await asyncio.sleep(1)
        raise RuntimeError('等待TikTok安全验证超时，请完成验证后重试')
    api=SellerApi(page,config,site,shop_type,state,check_stop,wait_verification,
        lambda params: confirm_local_seller(page,check_stop,params=params),progress)
    request=api.get
    try:
        await wait_verification()
        if step == 'analysis':
            start,end,gmv,records=await collect_analysis(page,site,None,check_stop,progress,wait_verification,request,shop_type)
            stamp=datetime.now(site_timezone(site)).isoformat()
            return {'header':{'identity':identity,'collection_kind':'analysis_only',
                'observed_at':stamp,'section_observed_at':{'analysis':stamp},
                'window_start':start.isoformat(),'window_end':end.isoformat(),'timezone':config['timezone'],
                'expected_count':len(records),'complete':True,'empty_verified':not records,'total_verified':True,
                'metrics':{'gmv':gmv} if gmv is not None else {},
                'sections':{'identity':'completed','products':'unsupported','traffic':'completed','metrics':'completed','health':'unsupported'},
                'reasons':{'traffic':'商品数据分析最近30天（含今天）'}},'products':records}
        tab=page.get_by_role('tab',name=re.compile(r'^(?:在售|Live|On sale)\s*[\d,]+$',re.I))
        await tab.wait_for(state='visible',timeout=30000)
        if await tab.count()!=1:raise RuntimeError('无法唯一识别在售商品标签')
        if await tab.get_attribute('aria-selected')!='true':
            async with page.expect_response(lambda r:product_response(r,site,shop_type),timeout=30000):await tab.click()
        if 'params' not in state:
            # 明确触发一次正常页面读取，不等待一个可能不再发生的历史响应。
            async with page.expect_response(lambda r:product_response(r,site,shop_type),timeout=30000):await page.reload(wait_until='domcontentloaded')
        params=dict(state.get('params',{}))
        if params.get('tab_id')!='2':raise RuntimeError('未取得当前在售列表的接口参数，请重新打开商品管理页')
        await progress('collecting',f'按商品列表接口逐页读取在售商品及完整SKU（每页 {PRODUCT_PAGE_SIZES[0]} 个，单次最长 {PRODUCT_LIST_TIMEOUT_MS//1000} 秒），不逐项展开页面')
        products,total=await read_products(api,params,progress,check_stop)
        observed={'products':datetime.now(site_timezone(site)).isoformat()}
        profile_args={'shop_type':shop_type} if shop_type=='local' else {}
        analysis=None
        if total and step != 'product_list':
            analysis=await collect_analysis(page,site,products,check_stop,progress,wait_verification,request,**profile_args)
            if analysis is not None:
                observed['analysis']=datetime.now(site_timezone(site)).isoformat()
        metrics={}
        metric_reasons=[]
        orders_summary=''
        if not products_only and step == 'products':
            orders_total=await collect_order_count(page,site,check_stop,progress,wait_verification,**profile_args)
            observed['orders']=datetime.now(site_timezone(site)).isoformat()
            metrics['orders_total']=orders_total
            metric_reasons.append('全部订单数取管理订单－全部标签页当前显示数量')
            orders_summary=f'；全部订单 {orders_total} 个'
        header={'identity':identity,'product_scope':'on_sale','on_sale_count':total,
            'observed_at':datetime.now(site_timezone(site)).isoformat(),'section_observed_at':observed,'metrics':metrics,
            'timezone':config['timezone'],'expected_count':total,'complete':True,'empty_verified':total==0,'total_verified':True,
            'sections':{'identity':'completed','products':'completed','traffic':'unsupported',
                        'metrics':'completed' if analysis or (not products_only and step == 'products') else 'unsupported','health':'unsupported'},
            'reasons':{'health':'健康指标后续补充'}}
        if analysis is None:
            reason='本次仅采集商品列表' if step == 'product_list' else '在售商品总数为 0，已跳过商品分析'
            await progress('collection_checked',f'{reason}{orders_summary}')
            header.update(collection_kind='product_management',window_start=None,window_end=None)
        else:
            start,end,shop_gmv=analysis
            covered=sum(p.get('impressions') is not None for p in products)
            await progress('collection_checked',f'商品管理及最近30天商品分析采集完成：{total} 个在售商品、{sum(p["sku_count"] for p in products)} 条SKU；{covered} 个商品有分析数据，{total-covered} 个商品未匹配到分析列表，已标记未知{orders_summary}')
            header.update(collection_kind='product_analysis',window_start=start.isoformat(),window_end=end.isoformat())
            if shop_gmv is not None:
                metrics['gmv']=shop_gmv
            header['sections']['traffic']='completed'
            reason='GMV、曝光、点击及归因成交件数来自商品数据分析－按商品－全部，最近30天（含今天）'
            metric_reasons.append('GMV在分析列表完整去重核对后汇总全部商品金额，完整性不足时展示在售商品已知小计及覆盖数')
        header['reasons']['traffic']=reason
        if metric_reasons:
            header['reasons']['metrics']='；'.join(metric_reasons)
        return {'header':header,'products':products}
    except CollectionRequestTimeout as exc:
        # 对外统一为 RuntimeError，ERP 不显示内部异常类名。
        raise RuntimeError(str(exc)) from None
    finally:
        listener=state.get('listener')
        if listener:page.remove_listener('response',listener)
        if state.get('seller_listeners'):
            on_request,on_response=state['seller_listeners']
            page.remove_listener('request',on_request)
            page.remove_listener('response',on_response)
        if hasattr(page,'_matrix_product_context'):delattr(page,'_matrix_product_context')
