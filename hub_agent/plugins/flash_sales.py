"""马来西亚商家秒杀同步与续期内置执行器。"""
import asyncio
import re
import copy
import time
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, parse_qs
from playwright.async_api import Error as BrowserError, TimeoutError as BrowserTimeout
from . import tiktok
from .tiktok import site_timezone, BUSINESS_QUERY
from error_diagnostics import execution_error, safe_text
import logging

logger = logging.getLogger(__name__)

TASK = 'promotion.flash_sale.renew'
COLLECT_TASK = 'promotion.flash_sale.collect'
URL = 'https://seller.tiktokshopglobalselling.com/promotion/marketing-tools/management?tab=1&shop_region=MY'
LOCAL_URL = 'https://seller-my.tiktok.com/promotion/marketing-tools/management?tab=1&shop_region=MY'
TYPE = '商家秒杀活动'
STATES = {'未开始':'scheduled','进行中':'ongoing','已结束':'expired','已终止':'terminated'}
TERMINAL = {'published','failed','skipped','cancelled'}
LIST_PATH = '/api/v1/promotion/list'
LIST_READY_TIMEOUT = 30
DETAIL_PATH = '/api/v1/promotion/flash_sale/get'
PRODUCTS_PATH = '/api/v1/promotion/list_products_by_cursor'
TERMINATE_PATH = '/api/v1/promotion/destroy'
CREATE_PATH = '/api/v1/promotion/flash_sale/create'
API_HOST = 'api16-normal-sg.tiktokshopglobalselling.com'
API_STATUSES = {'all':1,'ongoing':2,'scheduled':3,'terminated':4,'expired':5}
# 列表为 SellerPromotionStatus，详情为 PromotionStatus，不能混用编号。
DETAIL_STATUSES = {1:'scheduled',2:'ongoing',3:'expired',4:'terminated',5:'scheduled'}
NUMBERED_SUFFIX = re.compile(r'\[HT-[0-9]+\]$')


def parse_api_activity(value):
    if not isinstance(value,dict):raise PageBlocked('活动接口包含无效记录')
    kind=value.get('promotion_type')
    if not isinstance(kind,int) or isinstance(kind,bool):raise PageBlocked('活动接口缺少活动类型')
    if kind!=5:return None
    if not isinstance(value.get('promotion_type_detail'),int):raise PageBlocked('秒杀活动接口缺少活动子类型')
    if value['promotion_type_detail']!=9:return None
    identity=value.get('id');name=value.get('name');status=value.get('status')
    if not isinstance(identity,str) or not re.fullmatch(r'\d{1,120}',identity) or not isinstance(name,str) or not name.strip():
        raise PageBlocked('活动接口缺少唯一ID或名称')
    if not isinstance(status,int) or isinstance(status,bool) or status not in (2,3,4,5):raise PageBlocked('活动接口状态无法识别')
    def instant(key):
        raw=value.get(key)
        if not isinstance(raw,str) or not re.fullmatch(r'\d{13}',raw):raise PageBlocked('活动接口时间格式无法识别')
        try:return datetime.fromtimestamp(int(raw)/1000,timezone.utc).isoformat()
        except (ValueError,OverflowError,OSError) as exc:raise PageBlocked('活动接口时间无效') from exc
    return {'external_id':identity,'name':name,'activity_type':TYPE,
        'status':{v:k for k,v in API_STATUSES.items()}[status],
        'starts_at':instant('start_time'),'ends_at':instant('end_time'),'product_count':None}


class PageBlocked(RuntimeError):
    """店铺级问题，禁止继续本环境。"""


class PlatformReadError(PageBlocked):
    def __init__(self, method, path, code, message):
        super().__init__(f'活动接口读取失败 {method} {path}（code={code}）：{message}')
        self.code = str(code)


class PlatformRejected(RuntimeError):
    """平台已明确拒绝请求，区别于响应丢失或超时。"""


def activity_response_payload(status, data, method, path, *, mutation=False):
    if not isinstance(data,dict) or status!=200:
        message=safe_text(data.get('message') or data.get('msg') or '',250) if isinstance(data,dict) else '响应不是有效 JSON 对象'
        raise PageBlocked(f'平台 {method} {path} 响应无法确认（HTTP {status}）；{message}；请核对登录与操作结果')
    code=data.get('code')
    if isinstance(code,bool) or not isinstance(code,(str,int)) or not re.fullmatch(r'-?\d+',str(code)):
        raise PageBlocked('平台响应缺少明确业务结果码，不能确认操作结果')
    if code not in (0,'0'):
        message=safe_text(data.get('message') or data.get('msg') or '',250)
        if mutation:raise PlatformRejected(f'平台明确拒绝请求 {method} {path}（code={data.get("code")}）：{message}')
        raise PlatformReadError(method, path, code, message)
    payload=data.get('data',{})
    if not isinstance(payload,dict):raise PageBlocked('平台接口数据结构无法确认')
    return payload


def activity_list_page(data):
    count=data.get('total_count')
    batch=data.get('promotions',[] if count==0 else None)
    if not isinstance(count,int) or isinstance(count,bool) or not 0<=count<=25000 or not isinstance(batch,list):
        raise PageBlocked('活动接口总数或分页结构无法识别')
    return count,batch


def numeric_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'\d{1,120}',value):raise PageBlocked('缺少有效平台ID')
    return value


def clone_products(products,dimension):
    """只复制平台活动价格和限购字段，不把实时库存、图片等带入创建请求。"""
    result=[];ids=set();sku_ids=set()
    def limits(source,target):
        for key in ('purchase_limit','total_purchase_limit','user_purchase_limit'):
            if source.get(key) is not None:target[key]=copy.deepcopy(source[key])
    def price(value):
        try:
            if not isinstance(value,str) or not Decimal(value).is_finite() or Decimal(value)<=0:raise ValueError()
        except (InvalidOperation,ValueError,TypeError):raise PageBlocked('原活动秒杀价格无效，保留原活动')
        return format(Decimal(value).normalize(),'f')
    for product in products:
        pid=numeric_id(product.get('product_id'))
        if pid in ids:raise PageBlocked('原活动商品重复')
        ids.add(pid)
        item={'product_id':pid}
        if dimension in (0,4):item['flash_sale_price']=price(product.get('fixed_price_value'))
        elif dimension==1:
            skus=product.get('skus')
            if not isinstance(skus,list):raise PageBlocked('原活动缺少完整SKU')
            selected=[]
            for sku in skus:
                if not isinstance(sku.get('in_promotion'),bool):raise PageBlocked('原活动SKU参与范围不明确')
                if not sku['in_promotion']:continue
                sid=numeric_id(sku.get('sku_id'))
                if sid in sku_ids or sku.get('product_id')!=pid:raise PageBlocked('原活动SKU重复或归属不一致')
                sku_ids.add(sid)
                value=price(sku.get('fixed_price_value'))
                entry={'product_id':pid,'sku_id':sid,'fixed_price_value':value,'flash_sale_price':value}
                limits(sku,entry);selected.append(entry)
            if not selected:raise PageBlocked('原活动商品没有可核对的参与SKU')
            item['skus']=sorted(selected,key=lambda s:s['sku_id'])
        else:raise PageBlocked('原活动价格维度尚未支持，保留原活动')
        limits(product,item);result.append(item)
    if not result:raise PageBlocked('原活动没有可复制的商品')
    return sorted(result,key=lambda p:p['product_id'])


def prepare_payload(detail,products,renewal_id,*,renewal_number=None):
    if detail.get('type_detail')!=9 or detail.get('effective_time_type',1)!=1 or detail.get('display_channels',[1])!=[1]:
        raise PageBlocked('仅支持固定时间的普通商家秒杀活动')
    dimension=detail.get('promotion_limit_dimension')
    if not isinstance(dimension,int) or isinstance(dimension,bool) or dimension not in (0,1,4):raise PageBlocked('原活动价格维度无法识别')
    marker=f'[HT-{renewal_number}]' if renewal_number is not None else f'[HT-R{renewal_id}]'
    name=detail.get('promotion_name')
    if not isinstance(name,str) or not name:raise PageBlocked('缺少原活动名称')
    name=re.sub(r'\[HT-R?[0-9]+\]','',name)
    body={'promotion_name':name[:50-len(marker)]+marker,'type_detail':9,'promotion_limit_dimension':dimension,
        'effective_time_type':1,'display_channels':[1],'pre_launch_day':detail.get('pre_launch_day',0),
        'flash_sale_products':clone_products(products,dimension)}
    agreement=detail.get('seller_agreement')
    if agreement:
        if not isinstance(agreement.get('content'),str) or agreement.get('status',0) not in (0,1):raise PageBlocked('原活动卖家条款需要人工核对')
        body['seller_agreement']={'content':agreement['content']}
    return body


def parse_detail_activity(external,detail,products):
    for payload in (detail,products):
        if not isinstance(payload,dict) or payload.get('code') not in (0,'0') or not isinstance(payload.get('data'),dict):
            raise PageBlocked('活动详情或商品数量读取失败，保留原活动')
    value=detail['data'].get('flash_sale',{});count=products['data'].get('total_count')
    if not isinstance(value,dict) or value.get('promotion_id')!=external or value.get('type_detail')!=9:
        raise PageBlocked('活动详情ID或类型不匹配，保留原活动')
    if not isinstance(count,int) or isinstance(count,bool) or not 0<=count<=5000:
        raise PageBlocked('无法核对原活动商品数量，保留原活动')
    period=value.get('period',{})
    if not isinstance(period,dict):raise PageBlocked('活动详情时间格式无法识别')
    for key in ('start_time','end_time'):
        if not isinstance(period.get(key),str) or not re.fullmatch(r'\d{10}',period[key]):
            raise PageBlocked('活动详情时间格式无法识别')
    status=value.get('promotion_status')
    if type(status) is not int or status not in DETAIL_STATUSES:raise PageBlocked(f'活动详情状态无法识别：{status}')
    result=parse_api_activity({'id':external,'name':value.get('promotion_name'),'status':API_STATUSES[DETAIL_STATUSES[status]],
        'promotion_type':5,'promotion_type_detail':9,'start_time':period['start_time']+'000','end_time':period['end_time']+'000'})
    result['product_count']=count
    return result


def times(text):
    values = re.findall(r'\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{1,2}(?::\d{1,2})?', text)
    result=[]
    for value in values:
        normalized=value.replace('/','-')
        result.append(datetime.strptime(normalized,'%Y-%m-%d %H:%M:%S' if normalized.count(':')==2 else '%Y-%m-%d %H:%M').replace(tzinfo=site_timezone('MY')))
    return result


def new_window(now=None):
    start=(now or datetime.now(site_timezone('MY'))).replace(microsecond=0)+timedelta(minutes=2)
    return start,start+timedelta(hours=72)


def activity_id(url):
    values=parse_qs(urlsplit(url).query)
    ids=[values[key][0] for key in ('activity_id','promotion_id') if values.get(key)]
    if len(set(ids))!=1:raise PageBlocked('页面缺少唯一活动ID，不能操作')
    return ids[0]


def normalize_headers(values):
    result=[]
    for value in values:
        text=re.sub(r'\s+','',value)
        for name in ('开始时间','结束时间'):
            if re.fullmatch(re.escape(name)+r'(?:[（(]GMT\+8[）)])?',text):text=name
        result.append(text)
    return result


def parse_activity_cells(headers,cells):
    if len(headers)!=len(cells):raise PageBlocked('活动行结构不完整，未保存残缺扫描')
    value=dict(zip(headers,[v.strip() for v in cells]))
    if value['类型']!=TYPE:return None
    try:start,end=times(value['开始时间']),times(value['结束时间'])
    except ValueError as exc:raise PageBlocked('平台活动时间包含无效日期或时分，未保存残缺扫描') from exc
    if len(start)!=1 or len(end)!=1:raise PageBlocked(f"商家秒杀活动起止时间无法核对：开始 {value['开始时间'][:50]}，结束 {value['结束时间'][:50]}")
    count=value.get('商品数量','')
    return {'name':value['活动名称'],'activity_type':TYPE,'status':STATES.get(value['状态'],'unknown'),
        'starts_at':start[0].isoformat(),'ends_at':end[0].isoformat(),'product_count':int(count) if count.isdigit() else None}


class MerchantFlashPage:
    """以正常页面取得接口上下文；活动读写与核验使用明确的接口契约。"""
    def __init__(self,page,check_stop,progress=None,*,shop_type='cross_border',sync_only=False,login_session=None):
        self.page,self.check_stop=page,check_stop
        self.progress=progress
        self.shop_type=shop_type
        self.sync_only=sync_only
        self.login_session=login_session
        self.api_host=tiktok.profile('MY', shop_type)['api_host'] if shop_type=='local' else API_HOST
        self.url=LOCAL_URL if shop_type=='local' else URL
        self.api_params=None
        self.names={}
        self.last_write_sent=False

    async def init_api(self):
        if self.api_params is not None:return
        ready = asyncio.Event()
        generation = 0
        requests = {}
        params = None
        last_error = None

        def requesting(request):
            nonlocal generation, params, last_error
            if request.is_navigation_request() and request.frame == self.page.main_frame:
                generation += 1
                requests.clear()
                params = None
                last_error = None
                ready.clear()
            elif request.method == 'POST':
                parsed = urlsplit(request.url)
                if (parsed.scheme, parsed.hostname, parsed.path) == ('https', self.api_host, LIST_PATH):
                    requests[request] = generation

        async def capture(response):
            nonlocal params, last_error
            request_generation = requests.pop(response.request, None)
            if request_generation != generation or ready.is_set():
                return
            try:
                payload=await response.json()
            except (ValueError, TypeError, BrowserError):
                payload=None
            if request_generation != generation or ready.is_set():
                return
            try:
                activity_list_page(activity_response_payload(response.status,payload,'POST',LIST_PATH))
            except PageBlocked as exc:
                last_error=str(exc)
                return
            params={k:v[-1] for k,v in parse_qs(urlsplit(response.url).query).items() if k in BUSINESS_QUERY}
            ready.set()

        # 只保留正常页面的业务参数，令牌、签名、Cookie留在浏览器内。
        self.page.on('request', requesting)
        self.page.on('response', capture)
        try:
            await self.open()
            await asyncio.wait_for(ready.wait(),LIST_READY_TIMEOUT)
            self.check_location()
            if params is None:
                raise PageBlocked('活动管理页已重新导航，请重新提交任务')
            self.api_params = params
        except asyncio.TimeoutError as exc:
            message=f'页面活动列表接口未就绪，{last_error}' if last_error else f'{LIST_READY_TIMEOUT} 秒内未收到活动列表接口响应'
            raise PageBlocked(message) from exc
        finally:
            self.page.remove_listener('request', requesting)
            self.page.remove_listener('response', capture)

    async def api_request(self,body,path=LIST_PATH,method='POST',mutation=False,*,termination_status='ongoing',source_external_id=None):
        try:
            return await self.api_request_once(body,path,method,mutation,
                termination_status=termination_status,source_external_id=source_external_id)
        except PageBlocked as exc:
            # 只读请求被验证打断时允许重读一次；写请求继续交给既有回执核对流程。
            if mutation:
                raise
            if not await self.wait_verification():
                if path != PRODUCTS_PATH or not isinstance(exc, PlatformReadError) or exc.code != '98001001':
                    raise
                await asyncio.sleep(1)
                await self.check_stop()
            return await self.api_request_once(body,path,method,mutation=False)

    async def api_request_once(self,body,path=LIST_PATH,method='POST',mutation=False,*,termination_status='ongoing',source_external_id=None):
        allowed={(LIST_PATH,'POST'),(DETAIL_PATH,'GET'),(PRODUCTS_PATH,'POST'),(TERMINATE_PATH,'POST'),(CREATE_PATH,'POST')}
        if (path,method) not in allowed or mutation != (path in {TERMINATE_PATH,CREATE_PATH}):raise ValueError('接口操作不在白名单')
        if self.sync_only and path!=LIST_PATH:raise PageBlocked('秒杀活动同步只允许读取活动列表')
        if mutation:self.last_write_sent=False
        await self.init_api()
        await self.check_session()
        if mutation:
            # 在会话检查（含人工验证）之后，按原活动 ID 重新读取详情。
            terminating=path==TERMINATE_PATH
            latest=await self.detail(body['promotion_id'] if terminating else source_external_id)
            code=latest.get('promotion_status')
            status=DETAIL_STATUSES.get(code) if type(code) is int else None
            if not status:
                raise PageBlocked('平台未返回明确的原活动状态，尚未发送续期写请求')
            if terminating and status!=termination_status:
                raise PageBlocked('原活动状态已变化，尚未发送终止请求')
            if not terminating and status not in {'expired','terminated'}:
                raise PageBlocked('原活动尚未确认结束或终止，尚未发送创建请求')
        params=dict(self.api_params)
        if self.shop_type=='local':
            await tiktok.confirm_local_seller(self.page, self.check_stop, params=params)
            self.check_location()
        if method=='GET':params.update(body)
        if mutation:
            await self.check_stop()
            self.check_location()
            if path==CREATE_PATH and int(body['period']['start_time'])<=datetime.now(timezone.utc).timestamp():
                raise PageBlocked('创建窗口已过期，尚未发送创建请求，请重新核对后续期')
            self.last_write_sent=True
        result=await self.page.evaluate('''async args=>{
            const url=new URL(args.path,args.origin);
            for(const [k,v] of Object.entries(args.params))url.searchParams.set(k,v);
            const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),30000);
            try{const r=await fetch(url.toString(),{method:args.method,credentials:'include',cache:'no-store',headers:{'content-type':'application/json','x-tt-oec-region':'MY'},body:args.method==='GET'?undefined:JSON.stringify(args.body),signal:controller.signal});
                const text=await r.text();let data=null;try{data=JSON.parse(text)}catch{};return {status:r.status,data};
            }finally{clearTimeout(timer)}
        }''',{'path':path,'origin':'https://'+self.api_host,'params':params,'body':body,'method':method})
        return activity_response_payload(result.get('status'),result.get('data'),method,path,mutation=mutation)

    async def detail(self,external):
        external=numeric_id(external)
        data=await self.api_request({'promotion_id':external},DETAIL_PATH,'GET')
        value=data.get('flash_sale')
        if not isinstance(value,dict) or value.get('promotion_id')!=external or value.get('type_detail')!=9:
            raise PageBlocked('详情返回的活动ID或类型不一致')
        return value

    async def products(self,external):
        result=[];seen=set();total=None
        for _ in range(100):
            data=await self.api_request({'promotion_id':numeric_id(external),'cursor':len(result),'limit':50},PRODUCTS_PATH)
            count=data.get('total_count');batch=data.get('item_products',[])
            if not isinstance(count,int) or isinstance(count,bool) or not 0<=count<=5000 or not isinstance(batch,list):raise PageBlocked('活动商品分页结构无效')
            if total is None:total=count
            if count!=total or not batch and len(result)!=total:raise PageBlocked('活动商品分页不完整或总数变化')
            for product in batch:
                pid=numeric_id(product.get('product_id'))
                if pid in seen:raise PageBlocked('活动商品分页重复')
                seen.add(pid);result.append(product)
            if len(result)>total:raise PageBlocked('活动商品条数超过声明总数')
            if len(result)==total:return result
        raise PageBlocked('活动商品分页超过上限')

    async def prepare(self,activity,renewal_id,*,renewal_number=None):
        detail=await self.detail(activity['external_id'])
        products=await self.products(activity['external_id'])
        activity.update(parse_detail_activity(activity['external_id'],{'code':0,'data':{'flash_sale':detail}},
            {'code':0,'data':{'total_count':len(products)}}))
        return prepare_payload(detail,products,renewal_id,renewal_number=renewal_number)

    async def scan(self,status='all',name=None):
        if status not in API_STATUSES:raise ValueError('未知活动查询范围')
        result=[];seen=set();total=None;read=0
        for index in range(500):
            body={'index':index,'size':50,'status':API_STATUSES[status],'promotion_type':1}
            if name is not None:body['name']=name
            count,batch=activity_list_page(await self.api_request(body))
            if total is None:total=count
            if count!=total:raise PageBlocked('查询期间活动总数变化，请重试；未保存残缺扫描')
            if not batch and read!=total:raise PageBlocked('活动接口分页不完整')
            for value in batch:
                if not isinstance(value,dict) or not isinstance(value.get('id'),str) or not value['id'] or value['id'] in seen:
                    raise PageBlocked('活动接口ID缺失或重复，不能确认完整分页')
                seen.add(value['id'])
                activity=parse_api_activity(value)
                if activity:
                    if status!='all' and activity['status']!=status:raise PageBlocked('活动接口状态与查询条件不符，请重试')
                    self.names[activity['external_id']]=activity['name'];result.append(activity)
            read+=len(batch)
            if read>total:raise PageBlocked('活动接口条数超过声明总数')
            if read==total:return result
        raise PageBlocked('活动接口分页超过上限，未保存残缺扫描')

    async def lookup(self,external,name=None):
        name=name or self.names.get(external)
        if name:
            values=await self.scan(name=name)
        else:
            values=await self.scan('ongoing')+await self.scan('scheduled')
        matches=[value for value in values if value['external_id']==external]
        if len(matches)!=1:raise PageBlocked('接口未找到唯一目标商家秒杀活动，禁止继续操作')
        return matches[0]

    def check_location(self):
        parsed=urlsplit(self.page.url)
        if self.shop_type=='local':
            if not tiktok.allowed(self.page.url, 'MY', 'local') or parsed.path!=urlsplit(LOCAL_URL).path:
                raise PageBlocked('页面已离开目标本土店秒杀活动管理页')
            return
        if parsed.scheme!='https' or parsed.hostname!='seller.tiktokshopglobalselling.com':raise PageBlocked('页面已离开目标跨境店入口')
        regions=parse_qs(parsed.query).get('shop_region',[])
        if regions and regions!=['MY']:raise PageBlocked('页面站点不属于马来西亚')
        if 'login' in parsed.path.lower():raise PageBlocked('登录已失效，请完成登录后重试')
        if parsed.path!=urlsplit(self.url).path:raise PageBlocked('页面已离开目标跨境店秒杀活动管理页')

    async def verification_visible(self):
        if await self.page.locator('#captcha_container:visible, #captcha-verify-container:visible, .captcha_verify_container:visible').count():return True
        prompts=self.page.get_by_text(re.compile('请完成下列验证后继续|请完成安全验证|拖动滑块|拖动完成上方拼图|complete the following verification|drag the slider|verify you are human',re.I))
        for prompt in await prompts.all():
            if await prompt.is_visible():return True
        return False

    async def wait_verification(self):
        await self.check_stop();self.check_location()
        if not await self.verification_visible():return False
        deadline=time.monotonic()+600
        await self.page.bring_to_front()
        if self.progress:await self.progress('waiting_verification','TikTok 要求安全验证，请在当前 HubStudio 环境手动完成；最多等待 10 分钟，完成后重新核对秒杀活动再继续')
        while True:
            await self.check_stop();self.check_location()
            if time.monotonic()>=deadline:raise PageBlocked('等待 TikTok 秒杀安全验证超时（10 分钟），请完成验证并核对活动结果')
            if not await self.verification_visible():
                if self.progress:await self.progress('flash_scan','安全验证弹窗已消失，正在重新核对秒杀活动状态')
                return True
            await asyncio.sleep(1)

    async def check_session(self):
        waited=await self.wait_verification()
        login=self.page.get_by_text(re.compile('请先登录'))
        for prompt in await login.all():
            if await prompt.is_visible():raise PageBlocked('需要人工登录')
        return waited

    async def open(self):
        try:
            await self.check_stop()
            if self.shop_type=='local': tiktok.capture_context(self.page, 'MY', 'local')
            await self.page.goto(self.url,wait_until='domcontentloaded',timeout=60000)
            if self.login_session is not None:
                waited=await self.login_session.wait(self.page,self.check_stop,self.progress)
                if (waited or not tiktok.allowed(self.page.url,'MY',self.shop_type)
                        or urlsplit(self.page.url).path!=urlsplit(self.url).path):
                    # 登录处理可能落到首页，重新触发活动页自己的列表请求。
                    await self.page.goto(self.url,wait_until='domcontentloaded',timeout=60000)
                    await self.login_session.wait(self.page,self.check_stop,self.progress)
            await self.check_session()
        except BrowserTimeout as exc:
            raise PageBlocked('打开秒杀活动管理页超时，请检查所选环境的网络与登录状态；尚未操作活动') from exc

    async def terminate(self,external,*,expected_status='ongoing'):
        await self.api_request({'promotion_id':numeric_id(external)},TERMINATE_PATH,mutation=True,termination_status=expected_status)
        latest=await self.detail(external)
        if latest.get('promotion_status')!=4:raise PageBlocked('终止请求返回后，平台尚未确认旧活动已终止')

    async def publish(self,preparation,start,end,*,source_external_id):
        if end-start!=timedelta(hours=72) or start<=datetime.now(timezone.utc):raise PageBlocked('新活动必须从未来时间开始并持续72小时')
        body={**copy.deepcopy(preparation),'period':{'start_time':str(int(start.timestamp())),'end_time':str(int(end.timestamp()))}}
        data=await self.api_request(body,CREATE_PATH,mutation=True,source_external_id=source_external_id)
        external=numeric_id(data.get('promotion_id'))
        # 即使平台返回部分商品失败，也先保存已返回的新ID，随后逐项核对，绝不再发一次创建。
        return external

    async def verify(self,external,start,end,preparation=None):
        detail=await self.detail(external)
        status=detail.get('promotion_status')
        if type(status) is not int or DETAIL_STATUSES.get(status) not in {'ongoing','scheduled'}:
            raise PageBlocked(f'新活动尚未确认发布成功（详情状态：{status}）')
        period=detail.get('period',{})
        if period.get('start_time')!=str(int(start.timestamp())) or period.get('end_time')!=str(int(end.timestamp())):
            raise PageBlocked('新活动时间与本次发布参数不一致')
        if preparation is not None:
            if detail.get('promotion_name')!=preparation['promotion_name'] or detail.get('promotion_limit_dimension')!=preparation['promotion_limit_dimension']:
                raise PageBlocked('新活动名称或价格维度与准备数据不一致')
            products=await self.products(external)
            if clone_products(products,preparation['promotion_limit_dimension'])!=preparation['flash_sale_products']:
                raise PageBlocked('新活动商品、SKU、价格或限购与原活动不一致')
        return f'接口已核对新活动 {external}、72小时时间及全部商品价格'



async def find_successors(ui, preparation, source_external_id, start, end):
    name = preparation['promotion_name']
    numbered = NUMBERED_SUFFIX.search(name)
    if numbered and (start is None or end is None):
        return []
    matches = [a for a in await ui.scan(name=name) if a['name'] == name and a['external_id'] != source_external_id]
    if numbered:
        return [a for a in matches if a.get('starts_at') and a.get('ends_at')
                and datetime.fromisoformat(a['starts_at']) == start and datetime.fromisoformat(a['ends_at']) == end]
    return matches


async def renew_flash_sales(page,site,config,rpc,check_stop,progress,ui_factory=MerchantFlashPage):
    """rpc由宿主绑定租约；插件不会取得ERP令牌。所有未知副作用先交人工核对。"""
    if site!='MY':raise RuntimeError('秒杀续期仅支持马来西亚（MY）站')
    ui=ui_factory(page,check_stop)
    if isinstance(ui,MerchantFlashPage):ui.progress=progress
    selected=config.get('selected_flash_ids') is not None
    manual_selection=selected and config.get('manual_flash_selection')
    review_selected=manual_selection and config.get('manual_flash_recheck')
    scope='selected' if selected else 'ongoing'
    await progress('flash_scan','正在查询所选商家秒杀活动' if selected else '正在通过接口读取进行中的商家秒杀活动')
    lookup_errors = {}
    if selected:
        if 'flash_sale_targets' not in config:raise RuntimeError('服务器未提供已选择活动，请先更新服务器后重新创建运行')
        activities = []
        for target in config['flash_sale_targets']:
            await check_stop()
            try:
                activities.append(await ui.lookup(target['external_id'], target['name']))
            except Exception as exc:
                if not review_selected:
                    raise
                lookup_errors[target['external_id']] = execution_error(exc, 440)
    else:activities=await ui.scan('ongoing')
    scan=await rpc('scan',{'complete':True,'scope':scope,'activities':activities,
        **({'lookup_errors':lookup_errors} if lookup_errors else {})})
    records=list(scan['renewals'])
    if review_selected:
        for previous in scan.get('reviews', []):
            await check_stop()
            try:
                result = await inspect_renewal(ui, previous)
                if previous.get('recovery_requires_match') and result['outcome'] != 'completed':
                    result = {'outcome':'unknown', 'message':'上一轮平台操作结果仍不明确，未找到可确认的新活动'}
            except Exception as exc:
                result = {'outcome':'unknown', 'message':execution_error(exc, 440)}
            reviewed = await rpc(f"{previous['id']}/review", result)
            if reviewed.get('renewal'):
                records.append(reviewed['renewal'])
    for record in records:
        await check_stop()
        if record['stage'] in TERMINAL:continue
        rid=record['id'];stage=record['stage'];new_id=record.get('new_activity_id')
        preparation=record.get('preparation');terminated=record.get('terminated',False)
        ui.last_write_sent=False
        async def checkpoint(next_stage,**values):
            nonlocal stage
            await check_stop()
            await rpc(f'{rid}/step',{'stage':next_stage,**values})
            stage=next_stage
        try:
            if stage in {'publish_intent','created'}:
                if not record.get('starts_at') or not record.get('ends_at'):raise PageBlocked('上次创建缺少已保存的时间，禁止重复发布')
                start=datetime.fromisoformat(record['starts_at'].replace('Z','+00:00'))
                end=datetime.fromisoformat(record['ends_at'].replace('Z','+00:00'))
                if not new_id and preparation:
                    matches=await find_successors(ui,preparation,record['external_id'],start,end)
                    if len(matches)!=1:raise PageBlocked('上次创建结果尚未唯一确认，禁止重发创建请求')
                    new_id=matches[0]['external_id']
                if not new_id:raise PageBlocked('上次创建缺少新活动ID，禁止重复发布')
                evidence=await ui.verify(new_id,start,end,preparation)
                await checkpoint('published',new_activity_id=new_id,starts_at=start.isoformat(),ends_at=end.isoformat(),evidence=evidence)
                continue
            if stage in {'terminate_intent','copy_intent','draft_confirmed','unknown'}:
                raise PageBlocked('上次平台操作结果待核对，禁止重复终止或创建；请在活动明细核对后恢复')
            activity=await ui.lookup(record['external_id'],record['name'])
            if terminated and activity['status'] not in {'terminated', 'expired'}:raise PageBlocked('台账记录旧活动已终止，但平台状态不一致')
            if not preparation:
                number=record.get('renewal_number')
                preparation=await ui.prepare(activity,rid,renewal_number=number) if number is not None else await ui.prepare(activity,rid)
            if not terminated:
                checked=await rpc(f'{rid}/recheck',{'activity':activity})
                if not checked['eligible']:
                    await checkpoint('skipped',evidence='活动状态已变化，尚未提交终止或创建')
                    continue
            if stage!='prepared':
                await checkpoint('prepared',preparation=preparation,evidence='原活动全部商品、SKU、价格及限购已准备并保存')
            name = preparation['promotion_name']
            if name == activity['name'] or any(candidate['name'] == name for candidate in await ui.scan(name=name)):
                raise RuntimeError(f'店铺已有同名秒杀活动「{name}」，尚未发送本次终止或创建请求')
            status=activity['status']
            if not terminated and (status=='ongoing' or manual_selection and status=='scheduled'):
                ui.last_write_sent=False
                await checkpoint('terminate_intent')
                if status=='scheduled':
                    await ui.terminate(record['external_id'],expected_status=status)
                else:
                    await ui.terminate(record['external_id'])
                await checkpoint('terminated',evidence='终止接口成功，且详情接口确认旧活动状态为已终止')
                terminated=True
            if not terminated and status!='expired' and not (manual_selection and status=='terminated'):
                raise PageBlocked('原活动状态未确认结束或终止，禁止创建替代活动')
            start,end=new_window()
            ui.last_write_sent=False
            await checkpoint('publish_intent',starts_at=start.isoformat(),ends_at=end.isoformat(),evidence='已保存创建准备数据与72小时窗口，尚未取得平台新ID')
            new_id=await ui.publish(preparation,start,end,source_external_id=record['external_id'])
            await checkpoint('created',new_activity_id=new_id,evidence='创建接口已返回新活动ID，正在核对商品与时间')
            evidence=await ui.verify(new_id,start,end,preparation)
            await checkpoint('published',new_activity_id=new_id,starts_at=start.isoformat(),ends_at=end.isoformat(),evidence=evidence)
        except BaseException as exc:
            if isinstance(exc,(KeyboardInterrupt,SystemExit)):raise
            detail=execution_error(exc,440)
            recorded = True
            try:
                if stage in {'terminate_intent','publish_intent'}:
                    if isinstance(exc,PlatformRejected) or not ui.last_write_sent:
                        await rpc(f'{rid}/step',{'stage':'failed','request_outcome':'rejected' if isinstance(exc,PlatformRejected) else 'not_sent','error':detail})
                    else:
                        await rpc(f'{rid}/step',{'stage':'unknown',**({'new_activity_id':new_id} if new_id else {}),'error':'请求已发出，结果待核对；'+detail})
                elif stage=='created':
                    await rpc(f'{rid}/step',{'stage':'unknown','new_activity_id':new_id,'error':'新活动ID已返回，但核对未通过；'+detail})
                elif stage in {'pending','prepared','terminated'} and not isinstance(exc,asyncio.CancelledError):
                    await rpc(f'{rid}/step',{'stage':'failed','error':detail})
                elif stage in {'unknown','draft_confirmed','copy_intent'}:
                    await rpc(f'{rid}/step',{'stage':stage,'error':detail})
            except Exception as report_exc:
                recorded = False
                logger.error('活动 %s 异常状态未送达；原始错误=%s；报告错误=%s',record['external_id'],detail,execution_error(report_exc))
            await progress('flash_attention',f"活动 {record['external_id']} 未完成：{detail}")
            if review_selected:
                if not recorded or isinstance(exc, asyncio.CancelledError):
                    raise
                continue
            if isinstance(exc,(PageBlocked,asyncio.CancelledError)) or stage in {'created','terminate_intent','publish_intent'} and not isinstance(exc,PlatformRejected):raise
    return await rpc('complete',{})


async def collect_flash_sales(page,site,config,rpc,check_stop,progress,*,shop_type='cross_border',ui_factory=None):
    """独立只读同步，不调用续期执行器及任何平台写操作。"""
    if site!='MY':raise RuntimeError('秒杀活动同步仅支持马来西亚（MY）站')
    await progress('flash_scan','正在只读同步全部状态的商家秒杀活动')
    ui=ui_factory(page,check_stop) if ui_factory is not None else MerchantFlashPage(page,check_stop,progress,shop_type=shop_type,sync_only=True)
    activities=await ui.scan()
    await check_stop()
    await rpc('scan',{'complete':True,'activities':activities})
    return await rpc('complete',{})


class ReadOnlyFlashPage(MerchantFlashPage):
    """检查适配器从接口层拒绝所有平台写操作。"""
    async def api_request(self, body, path=LIST_PATH, method='POST', mutation=False, **_write_context):
        if mutation or path not in {LIST_PATH, DETAIL_PATH, PRODUCTS_PATH}:
            raise PageBlocked('处理检查只允许读取平台数据')
        return await super().api_request(body, path, method, mutation=False)


async def inspect_renewal(ui, record):
    """查到唯一后继才确认完成；未查到不能推翻未知的写操作。"""
    preparation = record.get('preparation')
    new_id = record.get('new_activity_id')
    if record.get('recovery_requires_match') and not preparation:
        return {'outcome': 'unknown', 'message': '历史未知操作缺少可关联的创建配置，无法安全恢复；请查看平台后确认完成或稍后处理'}
    observed = None
    if not new_id and preparation:
        start = datetime.fromisoformat(record['starts_at']) if record.get('starts_at') else None
        end = datetime.fromisoformat(record['ends_at']) if record.get('ends_at') else None
        matches = await find_successors(ui, preparation, record['external_id'], start, end)
        if len(matches) > 1:
            return {'outcome': 'unknown', 'message': '找到多个可能的新活动，请查看平台后人工确认'}
        if matches: observed, new_id = matches[0], matches[0]['external_id']
    if new_id:
        if not preparation:
            return {'outcome': 'unknown', 'message': '已有新活动记录，但缺少原商品配置，无法自动确认全部内容'}
        observed = observed or await ui.lookup(new_id, preparation['promotion_name'])
        start_raw = record.get('starts_at') or observed.get('starts_at')
        end_raw = record.get('ends_at') or observed.get('ends_at')
        if not start_raw or not end_raw:
            return {'outcome': 'unknown', 'message': '新活动时间尚未取得，请重新检查或人工确认'}
        start, end = datetime.fromisoformat(start_raw.replace('Z', '+00:00')), datetime.fromisoformat(end_raw.replace('Z', '+00:00'))
        if end-start != timedelta(hours=72):
            return {'outcome': 'unknown', 'message': '新活动时长不符合本次续期，请查看平台后人工确认'}
        message = await ui.verify(new_id, start, end, preparation)
        return {'outcome': 'completed', 'message': message, 'new_activity_id': new_id,
                'starts_at': start.isoformat(), 'ends_at': end.isoformat()}
    if record['stage'] not in {'pending', 'prepared', 'failed', 'skipped', 'terminated'}:
        return {'outcome': 'unknown', 'message': '尚未找到唯一的新活动，原请求结果仍不确定，请查看平台后人工确认'}
    old = await ui.lookup(record['external_id'], record['name'])
    if old['status'] == 'terminated' or old['status'] == 'expired' and record.get('terminated'):
        return {'outcome': 'terminated', 'message': '旧活动已结束，尚未发现本次续期的新活动'}
    if record.get('terminated'):
        return {'outcome': 'unknown', 'message': '平台状态与已保存的终止记录不一致，请查看平台'}
    if old['status'] in {'scheduled', 'ongoing', 'expired'}:
        return {'outcome': 'not-executed', 'message': '当前步骤尚未完成，可继续执行；执行前将再次检查平台'}
    return {'outcome': 'unknown', 'message': '原活动状态已变化，请查看平台后人工确认'}
