"""协议5本机执行上下文；与旧任务共用Agent主循环的串行槽。"""
import asyncio
import hashlib
import json
import logging
import math
import os
import shutil
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
import httpx
from playwright.async_api import async_playwright
from connector import ERPRequestError
from hubstudio import HubstudioClient
from updater import UpdateManager,VERSION,keys,target,atomic
from plugin_manager import load_plugin
from error_diagnostics import execution_error, safe_text
import ad_overview
from plugins import tiktok, flash_sales, orders, settlements
from seller_login import SellerLogin

logger=logging.getLogger(__name__)
MY_LOCAL_VERIFIED_TASKS = frozenset({'shop.collect', 'listing.catalog', flash_sales.COLLECT_TASK, flash_sales.TASK, 'attention.check'})
REPORTS_TASK = 'shop.reports.collect'
COLLECTION_REPORTS_CAPABILITY = 'shop.collect.reports'
COLLECTION_STEP_LABELS = {'orders': '订单', 'products': '商品', 'product_list': '商品列表', 'analysis': '商品分析', 'settlements': '结算单', 'ads': '广告数据'}
PRODUCTS_PER_PART = 100
FINAL_SUBMISSIONS = {'confirmed', 'rejected'}


class DuplicateUploadError(RuntimeError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


class MatrixRuntime:
    def __init__(self,host,root,save_config,upload,attempt_login=None):
        self.host,self.root,self.save_config,self.upload=host,Path(root),save_config,upload
        self.attempt_login=attempt_login
        self.root.mkdir(parents=True,exist_ok=True)
        # 配置缺失时沿用本机安装标识。显式换绑写入的新配置始终优先。
        identity_path = self.root / 'installation.json'
        saved = None
        if identity_path.exists():
            try:
                saved = str(uuid.UUID(json.loads(identity_path.read_text(encoding='utf-8'))['install_uuid']))
            except (ValueError, TypeError, AttributeError, KeyError):
                logger.warning('本机安装标识备份不可用')
        self.install_uuid = host.config.get('install_uuid') or saved or str(uuid.uuid4())
        host.config['install_uuid'] = self.install_uuid
        save_config(host.config)
        if saved != self.install_uuid:
            atomic(identity_path, {'install_uuid': self.install_uuid})
        host.state['matrix_hub_identity']=host.config.get('matrix_hub_identity')
        self.attention_claim=None
        self.claim=None;self.stop_requested=False;self.lost_lease=False;self.enabled=False;self.updater=None;self.plugin=None
        self._worker = None
        self._lease_lock = asyncio.Lock()
        self._ready = asyncio.Event()
        self._ready.set()
        self._reporting = False
        self._deadline = self._wall_deadline = math.inf
        self.last_sync_version=int(time.time())
        self.local_pilot_environment=os.environ.get('HAITOO_MATRIX_MY_LOCAL_PILOT_ENV', '').strip()
        self.typed_shop_profiles=False
        self.settlement_exports=False
        self.order_exports=False
        self.combined_order_exports=False
        self.collection_reports=False
        self.local_report_exports=False

    @property
    def client(self):return self.host.client

    def credentials(self):return {'claim_token':self.claim['claim_token'],'fencing':self.claim['fencing']}

    def path(self,suffix):return f"/hub-v5/agent/items/{self.claim['item']['id']}/{suffix}"

    def journal(self):return self.root/'journal'/f"{self.claim['item']['id']}.json"

    def adapter(self,task=None,site=None,shop_type='cross_border'):
        if task is not None and site != 'MY':
            raise RuntimeError('当前仅支持马来西亚（MY），请更新方案和连接器')
        if shop_type=='local':
            return flash_sales if task in {flash_sales.TASK, flash_sales.COLLECT_TASK} else tiktok
        # 采集固定使用马来西亚跨境店内置适配。
        if task=='shop.collect':return tiktok
        if self.plugin and (task is None or site in self.plugin.CAPABILITIES.get(task,[])):
            return self.plugin
        if task in {flash_sales.TASK,flash_sales.COLLECT_TASK}:return flash_sales
        if task is None or site in tiktok.CAPABILITIES.get(task,[]):return tiktok
        raise RuntimeError('当前连接器不支持此站点的任务，请更新连接器')

    def capabilities(self):
        capabilities={task:list(sites) for task,sites in tiktok.CAPABILITIES.items()}
        capabilities[flash_sales.TASK]=['MY']
        capabilities[flash_sales.COLLECT_TASK]=['MY']
        for task in self.report_tasks():
            capabilities[task]=['MY']
        if self.plugin:
            for task,sites in self.plugin.CAPABILITIES.items():
                if task in {'shop.collect', settlements.TASK, orders.TASK, REPORTS_TASK, COLLECTION_REPORTS_CAPABILITY}:continue
                capabilities[task]=sorted((set(capabilities.get(task,[])) | set(sites)) & {'MY'})
        capabilities['attention.check']=['MY']
        if self.typed_shop_profiles:
            for task in self.local_tasks():
                capabilities[task].append('MY:local')
        return capabilities

    def report_tasks(self):
        return {task for task, enabled in (
            (settlements.TASK, self.settlement_exports), (orders.TASK, self.order_exports),
            (REPORTS_TASK, self.combined_order_exports), (COLLECTION_REPORTS_CAPABILITY, self.collection_reports),
        ) if enabled}

    def local_tasks(self):
        tasks = set(MY_LOCAL_VERIFIED_TASKS)
        if self.local_report_exports:
            tasks.update(self.report_tasks())
        return tasks

    def local_execution(self, environment, tasks):
        if environment.get('shop_type', 'cross_border') != 'local':
            return False
        if environment['site'] != 'MY' or (self.local_pilot_environment and self.local_pilot_environment != environment['container_code']) or not set(tasks) <= self.local_tasks():
            raise RuntimeError('当前连接器的本土店能力限于指定的验收环境')
        return True

    async def _device_heartbeat(self, payload):
        try:
            return await self.client.post('/hub-v5/agent/heartbeat', json=payload)
        except ERPRequestError as error:
            # 设备身份冲突须停止；心跳之后的其他命令冲突不代表任务失效。
            if self.claim and error.status == 409:
                self.lose_lease(execution_error(error))
            raise

    async def heartbeat(self, process_commands=True):
        if not self.client:return
        self.plugin=load_plugin(self.root,keys(),*target())
        payload={'install_uuid':self.install_uuid,'version':VERSION,
            'hub_connected':bool(self.host.state.get('hub_connected')),'capabilities':self.capabilities(),
            'local_paused':bool(self.host.state.get('paused')),
            **({'my_local_pilot_environment':self.local_pilot_environment} if self.typed_shop_profiles and self.local_pilot_environment else {}),
            'update_state':{**(self.updater.reported_state() if self.updater else {}),'plugin_version':getattr(self.adapter(),'VERSION','builtin'),
                'plugin_digest':getattr(self.adapter(),'DIGEST','builtin'),'manual_flash_selection':True,'manual_flash_recheck':True,
                'products_only':True,'collection_steps':True,'split_products':True,'ad_overview':True}}
        try:
            result=await self._device_heartbeat(payload)
        except ERPRequestError as error:
            if error.status != 422 or not (self.typed_shop_profiles or self.report_tasks() or self.local_report_exports): raise
            self.typed_shop_profiles=False
            self.settlement_exports=False
            self.order_exports=False
            self.combined_order_exports=False
            self.collection_reports=False
            self.local_report_exports=False
            payload.pop('my_local_pilot_environment', None)
            payload['capabilities']=self.capabilities()
            result=await self._device_heartbeat(payload)
        self.typed_shop_profiles=result.get('typed_shop_profiles') is True
        self.settlement_exports=result.get('settlement_exports') is True
        self.order_exports=result.get('order_exports') is True
        self.combined_order_exports=result.get('combined_order_exports') is True
        self.collection_reports=result.get('collection_reports') is True
        self.local_report_exports=result.get('local_report_exports') is True
        identity=result.get('hub_identity', self.host.config.get('matrix_hub_identity'))
        if identity != self.host.config.get('matrix_hub_identity'):
            self.host.config['matrix_hub_identity']=identity
            self.save_config(self.host.config)
            self.host.synced_monotonic=None
            self.host.last_sync_attempt=0
        self.host.state['matrix_hub_identity']=identity
        self.enabled=bool(result['enabled'] and identity)
        self.host.state['matrix_status']='在线；任务权限由 ERP 后台控制' if self.enabled else '请在 ERP 设备管理中配置 Hub 团队身份' if not identity else '公司矩阵尚未启用'
        if self.attention_claim:
            await self.renew_attention()
        if not result['paused']:
            self.host.state['matrix_paused']=False
        self.host.state['matrix_paused']=result.get('paused',self.host.state.get('matrix_paused',False))
        if not process_commands:
            return
        for command in await self.client.request('GET','/hub-v5/agent/commands'):
            if command['kind']=='refresh':await self.host.sync()
            elif command['kind']=='open_platform':
                payload=command['payload']
                allowed={flash_sales.URL, tiktok.profile('MY')['url']}
                if not self.local_pilot_environment or payload.get('container_code')==self.local_pilot_environment:
                    allowed.update({flash_sales.LOCAL_URL, tiktok.profile('MY','local')['url']})
                if payload.get('hub_identity')==self.host.config.get('matrix_hub_identity') and payload.get('url') in allowed:
                    hub=HubstudioClient(self.host.config.get('hubstudio_url','http://127.0.0.1:6873'))
                    if sum(e['container_code']==payload['container_code'] for e in await hub.environments())==1:
                        port=await hub.start(payload['container_code'])
                        async with async_playwright() as playwright:
                            browser=await playwright.chromium.connect_over_cdp(f'http://127.0.0.1:{port}')
                            page=await browser.contexts[0].new_page()
                            await page.goto(payload['url'],wait_until='domcontentloaded',timeout=60000)
                            # 此页供用户处理业务，保留在原环境；只断开 CDP，不关闭浏览器。
            elif command['kind']=='retry_update':
                if not self.updater:self.updater=UpdateManager(self.root,self.client)
                self.updater.retry_failed_update(command.get('payload',{}).get('expected_sha256'))
            elif command['kind']=='stop' and self.claim and command['payload'].get('run_id')==self.claim['item']['run_id']:self.stop_requested=True
            await self.client.post(f"/hub-v5/agent/commands/{command['id']}/ack",json={})

    async def sync(self,items):
        await self.heartbeat(process_commands=False)
        if not self.enabled:return False
        self.last_sync_version=max(self.last_sync_version+1,int(time.time()))
        entries=[]
        for e in items:
            meta=e.get('metadata_fields',{})
            site=meta.get('site') if meta.get('site') in {'MY','ID'} else None
            entries.append({'container_code':e['container_code'],'name':e['name'],'group_name':str(meta.get('group') or ''),
                'serial':str(meta.get('serial_number') or ''),'account_names':e.get('account_names',[]),'site':site})
        count=max(1,math.ceil(len(entries)/200))
        row=await self.client.post('/hub-v5/agent/environment-syncs',json={'snapshot_key':str(uuid.uuid4()),'hub_identity':self.host.config['matrix_hub_identity'],
            'version':self.last_sync_version,'expected_count':len(entries),'part_count':count})
        for n in range(count):await self.client.request('PUT',f"/hub-v5/agent/environment-syncs/{row['id']}/parts/{n}",json={'entries':entries[n*200:(n+1)*200]})
        await self.client.post(f"/hub-v5/agent/environment-syncs/{row['id']}/commit",json={})
        return True

    def _set_deadline(self, started, seconds):
        # 从发出请求时算起，避免响应延迟或电脑休眠让本地租约虚增。
        self._deadline = started[0] + seconds
        self._wall_deadline = started[1] + seconds

    def _remaining(self):
        return min(self._deadline - time.monotonic(), self._wall_deadline - time.time())

    def lose_lease(self, reason):
        if self.lost_lease:
            return
        self.lost_lease = True
        self._ready.set()
        logger.warning('矩阵任务 %s 停止：%s', self.host.state.get('matrix_active_item'), reason)
        if self._worker and self._worker is not asyncio.current_task():
            self._worker.cancel()

    @staticmethod
    def _temporary(error):
        return isinstance(error, (httpx.TransportError, asyncio.TimeoutError)) or (
            isinstance(error, ERPRequestError) and error.status in {408, 429, 500, 502, 503, 504})

    async def _renew_loop(self):
        delay = 15
        try:
            while not self._reporting and not self.lost_lease:
                await asyncio.sleep(min(delay, max(0, self._remaining())))
                async with self._lease_lock:
                    if self._reporting or self.lost_lease:
                        return
                    remaining = self._remaining()
                    if remaining <= 0:
                        self.lose_lease('租约到期')
                        return
                    started = time.monotonic(), time.time()
                    try:
                        result = await asyncio.wait_for(
                            self.client.post(self.path('renew'), json=self.credentials()), min(8, remaining))
                    except Exception as error:
                        if not self._temporary(error):
                            raise
                        self._ready.clear()
                        delay = 5
                        logger.warning('任务续约失败，5 秒后重试：%s', execution_error(error))
                        continue
                    if self._remaining() <= 0:
                        self.lose_lease('续约响应到达时已超过本地期限')
                        return
                    if result['stop_requested']:
                        self.stop_requested = True
                        self._ready.set()
                        self._worker.cancel()
                        return
                    self._set_deadline(started, result['lease_seconds'])
                    if not self._ready.is_set():
                        logger.info('任务续约已恢复')
                    self._ready.set()
                    delay = 15
        except Exception as error:
            self.lose_lease(execution_error(error))

    async def check_stop(self):
        await self._ready.wait()
        if self.lost_lease or self._remaining() <= 0:
            self.lose_lease('租约到期')
            raise RuntimeError('租约已失效，禁止继续操作')
        if self.stop_requested or self.host.state.get('stop'):
            raise asyncio.CancelledError()

    async def _report(self, payload):
        # 与在途续约串行。响应丢失时只重发原结果，绝不改报失败。
        async with self._lease_lock:
            self._reporting = True
        for attempt in range(3):
            remaining = self._remaining()
            if self.lost_lease or remaining <= 0:
                self.lose_lease('上报前租约已失效')
                return
            try:
                await asyncio.wait_for(self.client.post(self.path('report'), json=payload), min(10, remaining))
                return
            except Exception as error:
                if not self._temporary(error) or attempt == 2:
                    raise
                logger.warning('矩阵结果上报失败，将重试原结果：%s', execution_error(error))
                await asyncio.sleep(min(5, max(0, self._remaining())))

    async def progress(self,stage,message):
        self.host.state['status']=message
        await self.upload_request('POST', self.path('events'),json={**self.credentials(),'source_id':str(uuid.uuid4()),'stage':stage,'message':message})

    async def upload_request(self, method, path, **kwargs):
        async def send():
            if method == 'POST':
                return await self.client.post(path, **kwargs)
            return await self.client.request(method, path, **kwargs)
        return await self.retry_upload(send)

    async def retry_upload(self, send):
        for attempt in range(3):
            await self.check_stop()
            try:
                return await send()
            except (httpx.TransportError, ERPRequestError) as error:
                if attempt == 2 or isinstance(error, ERPRequestError) and error.status not in {408, 429, 502, 503, 504}:
                    raise
                await asyncio.sleep(2 ** attempt)

    async def upload_collection(self,package,part_size=None):
        size = part_size or 200
        header=package['header'];products=package['products'];count=max(1,math.ceil(len(products)/size))
        await self.progress('uploading',f'开始同步采集包：{len(products)} 个商品，共 {count} 个分片')
        payload = {**self.credentials(), 'content_hash': digest(package), 'part_count': count, 'header': header}
        if part_size:
            payload['part_size'] = part_size
        row = await self.upload_request('POST', self.path('collections'), json=payload)
        received = set(row.get('received_parts', ()))
        for n in range(count):
            if n in received or row.get('status') == 'committed':
                continue
            await self.upload_request('PUT',self.path(f"collections/{row['id']}/parts/{n}"),
                json={**self.credentials(),'products':products[n*size:(n+1)*size]})
            if (n + 1) % 10 == 0 or n + 1 == count:
                await self.progress('uploading',f'采集包分片 {n+1}/{count} 已上传')
        await self.progress('validating_collection','分片上传完成，正在校验商品分页、SKU数量、流量窗口和执行环境' if header.get('collection_kind') in {'product_management','product_analysis'} else '分片上传完成，正在校验完整性、执行环境和数据窗口')
        snapshot = await self.upload_request('POST', self.path(f"collections/{row['id']}/commit"),json=self.credentials())
        return snapshot.get('report_skip_reason')

    async def sync_settlement_reports(self, page, site, login, *, bind_seller=None, **profile_args):
        if bind_seller:
            await settlements.open_statements(page, site, login, self.check_stop, self.progress,
                                              bind_seller=bind_seller, **profile_args)
        plan = await self.upload_request('POST', self.path('settlements/prepare'), json=self.credentials())
        with tempfile.TemporaryDirectory(prefix='haitoo-settlements-') as directory:
            destination = Path(directory) / 'settlements.xlsx'
            start = plan['next_batch']
            for index, window in enumerate(plan['windows'][start:], start):
                if not bind_seller or index != start:
                    await settlements.open_statements(page, site, login, self.check_stop, self.progress, **profile_args)
                await settlements.download_report(page, window, destination, self.check_stop, self.progress)
                await self.progress('saving_settlement_export', f"正在导入结算报表 {index+1}/{len(plan['windows'])}")
                # 每次重试重新打开同一文件，避免上传已读至末尾的流。
                async def upload_batch():
                    with destination.open('rb') as stream:
                        return await self.client.post(
                            self.path(f'settlements/batches/{index}'),
                            data=self.credentials(), timeout=180,
                            files={'file': (destination.name, stream, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},
                        )

                await self.retry_upload(upload_batch)
                destination.unlink()

    async def sync_orders_report(self, page, site, login, **profile_args):
        with tempfile.TemporaryDirectory(prefix='haitoo-orders-') as directory:
            source = Path(directory) / 'original.csv'
            retained = Path(directory) / 'orders.csv'
            await orders.download_orders(page, site, login, source, self.check_stop, self.progress, **profile_args)
            await asyncio.to_thread(orders.retain_order_fields, source, retained)
            await self.progress('saving_orders', '正在保存订单、SKU 和状态')
            with retained.open('rb') as stream:
                await self.client.post(self.path('orders/report'), data=self.credentials(),
                                       files={'file': (retained.name, stream, 'text/csv')})

    async def sync_order_and_settlement_reports(self, page, site, login, result, **profile_args):
        if not result.get('order_sync'):
            await self.check_stop()
            await self.sync_orders_report(page, site, login, **profile_args)
        if not result.get('settlement_sync', {}).get('complete'):
            await self.check_stop()
            await self.sync_settlement_reports(page, site, login, **profile_args)

    def fixed_order_directory(self):
        return self.journal().with_suffix('.orders')

    async def sync_collection_orders(self, page, site, login, bind_seller, **profile_args):
        fixed = self.fixed_order_directory()
        if not fixed.is_dir():
            if profile_args:
                tiktok.capture_context(page, site, 'local')
            total = await tiktok.collect_order_count(page, site, self.check_stop, self.progress,
                lambda: login.wait(page, self.check_stop, self.progress), bind_seller=bind_seller, **profile_args)
            observed_at = datetime.now(timezone.utc).isoformat()
            fixed.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=fixed.parent, prefix='orders-') as directory:
                staged = Path(directory)
                retained = staged / 'orders.csv'
                if total == 0:
                    retained.write_text(','.join(orders.HEADERS) + '\n', encoding='utf-8')
                else:
                    source = staged / 'original.csv'
                    await orders.download_orders(page, site, login, source, self.check_stop, self.progress, bind_seller=bind_seller, **profile_args)
                    await asyncio.to_thread(orders.retain_order_fields, source, retained)
                    source.unlink()
                atomic(staged / 'metadata.json', {'orders_total': total, 'observed_at': observed_at})
                staged.replace(fixed)
        metadata = json.loads((fixed / 'metadata.json').read_text(encoding='utf-8'))
        await self.progress('saving_orders', '正在保存订单、SKU 和状态')

        async def submit():
            with (fixed / 'orders.csv').open('rb') as stream:
                return await self.client.post(self.path('orders/report'), data={**self.credentials(), **metadata},
                    files={'file': ('orders.csv', stream, 'text/csv')})

        try:
            await self.retry_upload(submit)
        except ERPRequestError as error:
            if error.status == 422:
                shutil.rmtree(fixed)
            raise
        shutil.rmtree(fixed)

    async def execute_collection_steps(self, selected, journal, page=None, login=None, **profile_args):
        item = self.claim['item']
        site = self.claim['environment']['site']
        local = profile_args.get('shop_type') == 'local'
        done = {'ads': item['result'].get('ads_saved_at'), 'orders': item['result'].get('order_sync'), 'products': item.get('collection_status') == 'committed',
                'settlements': item['result'].get('settlement_sync', {}).get('complete')}

        for section in ('product_list', 'analysis'):
            done[section] = item['result'].get(section + '_saved_at')

        async def bind_seller(seller_id=None):
            payload = {**self.credentials(), **({'seller_id': seller_id} if seller_id else {})}
            target = await self.client.post(self.path('environment-target'), json=payload)
            return target['identity']

        failures = []
        for step, label in COLLECTION_STEP_LABELS.items():
            if step not in selected or done[step]:
                continue
            await self.upload_request('POST', self.path('collection-step'), json={**self.credentials(), 'step': step, 'status': 'running'})
            try:
                if step in ('products', 'product_list', 'analysis'):
                    cache = 'collection' if step == 'products' else step + '_collection'
                    entry = {'analysis_only': True} if step == 'analysis' else {}
                    if cache not in journal:
                        await tiktok.open_environment(page, site, self.check_stop, self.progress, login_session=login, **entry, **profile_args)
                        seller = await tiktok.confirm_local_seller(page, self.check_stop) if local else None
                        identity = await bind_seller(seller)
                        package = await tiktok.collect(page, site, identity, self.check_stop, self.progress, products_only=True, step=step, **profile_args)
                        journal.update(identity=identity)
                        journal[cache] = package
                        journal[cache + '_part_size'] = PRODUCTS_PER_PART
                        atomic(self.journal(), journal)
                    try:
                        await self.upload_collection(journal[cache], journal.get(cache + '_part_size'))
                    except ERPRequestError as error:
                        if error.status == 422:
                            journal.pop(cache, None)
                            journal.pop(cache + '_part_size', None)
                            atomic(self.journal(), journal)
                        raise
                elif step == 'ads':
                    package = await ad_overview.collect(page, site, self.claim['config']['ad_range'],
                                                        self.check_stop, self.progress, login, **profile_args)
                    await bind_seller(package['seller_id'] if local else None)
                    await self.upload_request('POST', self.path('ads'), json={**self.credentials(), **package})
                elif step == 'orders':
                    if not local and not self.fixed_order_directory().is_dir():
                        await bind_seller()
                    await self.sync_collection_orders(page, site, login, bind_seller if local else None, **profile_args)
                else:
                    if not local:
                        await bind_seller()
                    await self.sync_settlement_reports(page, site, login, bind_seller=bind_seller if local else None, **profile_args)
            except Exception as error:
                if self.lost_lease:
                    raise
                message = execution_error(error, 440)
                failures.append(f'{label}：{message}')
                await self.upload_request('POST', self.path('collection-step'), json={**self.credentials(),
                    'step': step, 'status': 'failed', 'message': message})
        return failures

    async def run_next(self):
        if not self.enabled or self.host.state.get('matrix_paused'):return False
        if await self.run_attention():return True
        result=await self.client.request('GET','/hub-v5/agent/queue')
        fresh=self.host.synced_monotonic is not None and time.monotonic()-self.host.synced_monotonic<300
        items=[i for i in result['items'] if fresh or i['result'].get('retransmit_only')]
        if not items:return False
        item=items[0]
        started = time.monotonic(), time.time()
        self.claim=await self.client.post(f"/hub-v5/agent/items/{item['id']}/claim",json={})
        self.stop_requested = self.lost_lease = self._reporting = False
        self._ready.set()
        self._set_deadline(started, self.claim.get('lease_seconds', 90))
        self.host.state['matrix_active_item']=item['id']
        try:
            await self.check_stop()
            self._worker = asyncio.create_task(self.execute())
            renewal = asyncio.create_task(self._renew_loop())
            try:
                await self._worker
            except asyncio.CancelledError:
                if not (self.lost_lease or self.stop_requested):
                    raise
            finally:
                renewal.cancel()
                await asyncio.gather(renewal, return_exceptions=True)
        finally:
            self._worker = self.claim = None
            self.host.state['matrix_active_item'] = None
        return True

    async def try_next(self):
        try:
            result=await self.run_next()
            self.host.state.pop('queue_error',None)
            return result
        except Exception as exc:
            if getattr(exc,'status',None)==401:self.host.state['login_required']=True
            detail=execution_error(exc)
            self.host.state['queue_error']=detail
            self.host.state['status']='矩阵领取暂不可用：'+detail
            logger.warning('矩阵领取暂不可用：%s',detail)
            return False

    async def refresh_after_renewal(self, ui, rpc):
        try:
            await self.progress('flash_scan', '续期已完成，正在同步全店秒杀活动')
            ui.sync_only = True
            activities = await ui.scan()
            await rpc('refresh', {'complete':True, 'scope':'all', 'activities':activities})
        except Exception as exc:
            await self.check_stop()
            logger.warning('续期后同步活动失败：%s', execution_error(exc))
            try:
                await self.progress('flash_scan', '续期结果已保存，全店活动同步未确认，请稍后手动同步活动')
            except Exception as error:
                logger.warning('同步提示上报失败：%s', execution_error(error))

    async def prepare_flash_page(self, page, login_session, flash_task, builtin, *, shop_type='cross_border'):
        ui = flash_sales.MerchantFlashPage(page, self.check_stop, self.progress, shop_type=shop_type,
                                          sync_only=flash_task == flash_sales.COLLECT_TASK, login_session=login_session)
        await self.progress('flash_scan', '正在打开秒杀活动管理页')
        if builtin:
            await ui.init_api()
        else:
            await ui.open()
        await self.check_stop()
        seller_id = None
        if shop_type == 'local':
            seller_id = await tiktok.confirm_local_seller(page, self.check_stop, params=ui.api_params)
        return ui, seller_id

    async def execute(self):
        claim=self.claim;item=claim['item'];tasks=claim['tasks'];submitted=False
        listing_confirmed = 'listing.catalog' in tasks and item['submission'] == 'confirmed'
        listing_finalized = item.get('submission') in FINAL_SUBMISSIONS
        listing_pending = 'listing.catalog' in tasks and not listing_finalized
        listing_issue = None
        flash_completed = False
        collection_committed = item.get('collection_status') == 'committed'
        products_only = claim.get('config', {}).get('products_only') is True
        selected_steps = item['result'].get('collection_retry_steps') or claim.get('config', {}).get('collection_steps')
        collection_only = selected_steps and (tasks == ['shop.collect'] or item['result'].get('collection_retry_steps'))
        collect_reports = not products_only and 'shop.collect' in tasks and item['result'].get('collect_reports') is True
        report_skip_reason = item['result'].get('report_skip_reason') if collection_committed else None
        settlement_only = tasks == [settlements.TASK]
        orders_only = tasks == [orders.TASK]
        both_reports = tasks == [REPORTS_TASK]
        report_only = settlement_only or orders_only or both_reports
        journal_path = self.journal()
        try:
            journal = json.loads(journal_path.read_text(encoding="utf-8")) if journal_path.exists() else {}
            if item['result'].get('retransmit_only'):
                if not journal.get('collection'):raise RuntimeError('本机没有固定采集包，不能重传；请在原设备核对')
                part_size = journal.get('collection_part_size')
                report_skip_reason = await self.upload_collection(journal['collection'], part_size) if part_size else await self.upload_collection(journal['collection'])
                collection_committed = True
                status='succeeded' if 'listing.catalog' not in tasks or item['submission']=='confirmed' else 'partial_success'
                if collect_reports and not report_skip_reason and not (item['result'].get('order_sync') and item['result'].get('settlement_sync', {}).get('complete')):
                    status = 'partial_success'
                message = f'{report_skip_reason}，已跳过订单和结算单采集' if report_skip_reason else '仅重传原采集包完成'
                await self._report({**self.credentials(),'status':status,'message':message})
                return
            environment=claim['environment']
            is_local=self.local_execution(environment, ['shop.collect'] if collection_only else tasks)
            profile_args={'shop_type':'local'} if is_local else {}
            cached = {step for step, saved in (
                ('product_list', item['result'].get('product_list_saved_at') or journal.get('product_list_collection')),
                ('ads', item['result'].get('ads_saved_at')),
                ('analysis', item['result'].get('analysis_saved_at') or journal.get('analysis_collection')),
                ('products', collection_committed or journal.get('collection')),
                ('orders', item['result'].get('order_sync') or self.fixed_order_directory().is_dir()),
                ('settlements', item['result'].get('settlement_sync', {}).get('complete')),
            ) if saved}
            if collection_only and item.get('shop_id') and set(selected_steps) <= cached:
                failures = await self.execute_collection_steps(selected_steps, journal, **profile_args)
                await self._report({**self.credentials(), 'status': 'failed' if failures else 'succeeded',
                    'message': '；'.join(failures)[:500] if failures else '所选采集步骤已保存'})
                return
            await self.progress('checking_environment','正在检查目标 HubStudio 环境的访问权限')
            hub=HubstudioClient(self.host.config.get('hubstudio_url','http://127.0.0.1:6873'))
            envs=await hub.environments()
            if sum(e['container_code']==claim['environment']['container_code'] for e in envs)!=1:raise RuntimeError('目标环境不再可访问')
            await self.progress('starting_environment','环境访问检查通过，正在启动浏览器环境')
            port=await hub.start(claim['environment']['container_code'])
            await self.progress('connecting_browser','环境已启动，正在连接浏览器')
            async with async_playwright() as playwright:
                browser=await playwright.chromium.connect_over_cdp(f'http://127.0.0.1:{port}')
                if not browser.contexts:raise RuntimeError('HubStudio 浏览器没有可用上下文，请检查目标环境是否已关闭或断开')
                download_session = None
                collection_report_phase = False
                page=await browser.contexts[0].new_page();keep=False
                try:
                    site=claim['environment']['site']
                    attempt_login=self.attempt_login
                    if is_local and attempt_login:
                        async def local_login(page, account):
                            return (tiktok.allowed(page.url, site, 'local') and tiktok.allowed(account.login_url, site, 'local')
                                    and await self.attempt_login(page, account))
                        attempt_login=local_login
                    login_session=SellerLogin(hub,environment['container_code'],attempt_login)
                    failures = []
                    partial_listing = None
                    if collection_only:
                        download_session = await browser.new_browser_cdp_session() if set(selected_steps) & {'orders', 'settlements'} else None
                        collection_report_phase = True
                        failures = await self.execute_collection_steps(selected_steps, journal, page, login_session, **profile_args)
                        await self._report({**self.credentials(), 'status': 'failed' if failures else 'succeeded',
                            'message': '；'.join(failures)[:500] if failures else '所选采集步骤已保存'})
                        return
                    if report_only:
                        download_session = await browser.new_browser_cdp_session()
                        report_args = dict(profile_args)
                        if is_local:
                            seller_bound = False

                            async def bind_seller(seller_id):
                                nonlocal seller_bound
                                if not seller_bound:
                                    await self.client.post(self.path('environment-target'), json={**self.credentials(), 'seller_id': seller_id})
                                    seller_bound = True

                            report_args['bind_seller'] = bind_seller
                        if both_reports:
                            await self.sync_order_and_settlement_reports(page, site, login_session, item['result'], **report_args)
                        elif orders_only:
                            await self.sync_orders_report(page, site, login_session, **report_args)
                        else:
                            await self.check_stop()
                            await self.sync_settlement_reports(page, site, login_session, **report_args)
                        await self._report({
                            **self.credentials(), 'status': 'succeeded', 'message': '报表同步完成',
                        })
                        return
                    flash_task = next((task for task in (flash_sales.TASK, flash_sales.COLLECT_TASK) if task in tasks), None)
                    flash_config = claim.get('config', {})
                    flash_ui = None
                    if flash_task:
                        flash_adapter = self.adapter(flash_task, site, **profile_args)
                        if flash_config.get('manual_flash_selection'):
                            flash_adapter = flash_sales
                        executor_name = 'renew_flash_sales' if flash_task == flash_sales.TASK else 'collect_flash_sales'
                        execute_flash = getattr(flash_adapter, executor_name)
                        builtin_flash = execute_flash is getattr(flash_sales, executor_name)
                    adapter=self.adapter('listing.catalog',site,**profile_args) if listing_pending else None
                    collector=self.adapter('shop.collect',site,**profile_args) if 'shop.collect' in tasks else None
                    credentials=self.credentials()
                    identity = None
                    if selected_steps and not listing_pending:
                        pass  # Each step opens and verifies its own entry page.
                    elif flash_task and not listing_pending:
                        flash_ui, seller_id = await self.prepare_flash_page(page, login_session, flash_task, builtin_flash, **profile_args)
                        if is_local:
                            credentials['seller_id'] = seller_id
                    else:
                        # 内置跨境上品在上传页检查登录，其余入口沿用原有检查。
                        if is_local or adapter is None or hasattr(adapter,'upload'):
                            await tiktok.open_environment(page,site,self.check_stop,self.progress,login_session=login_session,**profile_args)
                        if is_local:credentials['seller_id']=await tiktok.confirm_local_seller(page,self.check_stop)
                    if not selected_steps or listing_pending:
                        target=await self.client.post(self.path('environment-target'),json=credentials)
                        identity=target['identity']
                        await self.progress('environment_ready',f"目标环境已就绪：{claim['environment']['name']}，按环境归档执行结果")
                    if listing_pending:
                        await self.progress('waiting_supply','正在准备本次上品货盘文件')
                        preparation_status=None
                        while True:
                            await self.check_stop()
                            file=await self.client.post(self.path('listing-preparations'),json=self.credentials())
                            if file['status']!=preparation_status:
                                preparation_status=file['status']
                                await self.progress('waiting_supply',f"货盘准备状态：{ {'waiting_supply':'等待货盘','generating_file':'生成文件','ready':'文件就绪'}.get(file['status'],file['status']) }")
                            if file['status']=='ready':break
                            await asyncio.sleep(5)
                        destination=self.root/'files'/file['filename'];destination.parent.mkdir(parents=True,exist_ok=True)
                        await self.progress('downloading_file','货盘文件已生成，正在下载固定文件')
                        await self.client.matrix_download(self.path('file'),self.credentials(),destination,file['size'])
                        if hashlib.sha256(destination.read_bytes()).hexdigest() != file['sha256']:
                            listing_issue = 'file_unavailable'
                            raise RuntimeError('固定文件摘要不一致')
                        await self.progress('file_verified',f"文件校验通过，预期 {file['expected_count']} 个商品组")
                        async def upload_ready():
                            await self.check_stop()
                            url=urlsplit(page.url)
                            if not tiktok.allowed(page.url,site,**profile_args) or url.path!='/product/batch/publish' or parse_qs(url.query).get('shop_region')!=[site]:
                                raise RuntimeError('未进入目标店铺的批量上传页，停止上传')
                            if is_local:await tiktok.confirm_local_seller(page,self.check_stop)
                        async def before_import():
                            nonlocal submitted
                            await self.check_stop()
                            if not tiktok.allowed(page.url,site,**profile_args):
                                raise RuntimeError('当前页面不属于目标站点入口，尚未导入')
                            if adapter is tiktok:await upload_ready()
                            journal.pop('listing_receipt', None)
                            journal.update(submission='intent_recorded', file_sha256=file['sha256'],
                                           listing_attempt_id=claim.get('attempt_id'))
                            atomic(journal_path, journal)
                            await self.progress('submission_pending','目标环境已就绪，正在保存提交意图，准备向平台导入商品')
                            await self.client.post(self.path('submission'),json=self.credentials());submitted=True
                        # 只给插件受控页面和提交回调，不分发服务器令牌。
                        if hasattr(adapter,'upload'):
                            result=await adapter.upload(page,site,str(destination),file['expected_count'],before_import,self.check_stop,self.progress)
                        elif adapter is tiktok:
                            result=await self.upload(port,destination,before_import=before_import,on_upload_ready=upload_ready,
                                on_progress=self.progress,expected_count=file['expected_count'],site=site,page=page,
                                upload_url=tiktok.profile(site,**profile_args)['upload_url'],check_stop=self.check_stop,login_session=login_session)
                        else:
                            account=await hub.bound_account(claim['environment']['container_code'])
                            result=await self.upload(port,destination,before_import=before_import,account=account,on_progress=self.progress,
                                expected_count=file['expected_count'],site=site,page=page)
                        count_receipt=(result and type(result.get('accepted_count')) is int
                            and 0 <= result['accepted_count'] <= file['expected_count']
                            and result.get('imported_count') == file['expected_count']
                            and not result.get('accepted') and not result.get('rejected'))
                        if not result or not count_receipt and set(result.get('accepted',[]))|set(result.get('rejected',[]))!=set(range(file['expected_count'])):raise RuntimeError('平台回执无法核对全部商品，提交结果未知')
                        journal.update(listing_receipt=result, file_sha256=file['sha256'])
                        atomic(journal_path, journal)
                        response=await self.client.post(self.path('listing-result'),json={**self.credentials(),**result})
                        listing_confirmed=response['status']=='confirmed'
                        listing_finalized = response['status'] in FINAL_SUBMISSIONS
                        if not listing_finalized:
                            raise RuntimeError('平台回执仍有未知商品，请核对本次导入结果')
                        if response['status'] == 'rejected':
                            raise RuntimeError('平台拒绝本次导入的全部商品')
                        if response.get('partial'):
                            accepted = result['accepted_count'] if count_receipt else len(result.get('accepted', []))
                            rejected = file['expected_count'] - accepted
                            partial_listing = f'上品部分成功，成功 {accepted} 款、失败 {rejected} 款'
                    if selected_steps:
                        if set(selected_steps) & {'orders', 'settlements'}:
                            download_session = await browser.new_browser_cdp_session()
                        failures = await self.execute_collection_steps(selected_steps, journal, page, login_session, **profile_args)
                    if flash_task:
                        if flash_ui is None:
                            flash_ui, seller_id = await self.prepare_flash_page(page, login_session, flash_task, builtin_flash, **profile_args)
                            if selected_steps and not listing_pending:
                                data = {**self.credentials(), **({'seller_id': seller_id} if is_local else {})}
                                await self.client.post(self.path('environment-target'), json=data)

                        async def flash_rpc(suffix,body):
                            await self.check_stop()
                            return await self.client.post(self.path('flash-sales/'+suffix),json={**self.credentials(),**body})

                        # 即使签名插件尚未实现新界面协议，宿主也在恢复前只读检查所有未完成活动。
                        recovery_records = [record for record in claim.get('attention_renewals', [])
                                            if record['stage'] not in flash_sales.TERMINAL]
                        if recovery_records:
                            check_ui = flash_sales.ReadOnlyFlashPage(page, self.check_stop, self.progress, login_session=login_session, **profile_args)
                            check_ui.api_params = flash_ui.api_params
                            for record in recovery_records:
                                checked = await flash_sales.inspect_renewal(check_ui, record)
                                if checked['outcome'] not in {'not-executed', 'terminated'}:
                                    raise RuntimeError('恢复前检查发现结果已变化，请重新处理问题：'+checked['message'])
                                if checked['outcome'] == 'terminated' and not record.get('terminated'):
                                    raise RuntimeError('旧活动状态已变化，请重新检查后继续剩余步骤')
                        flash_args = {'ui_factory': lambda _page, _stop: flash_ui} if builtin_flash else {}
                        result = await execute_flash(page, site, flash_config, flash_rpc, self.check_stop, self.progress, **flash_args)
                        if not result or not result.get('complete'):
                            message = '秒杀续期存在待核对活动，请查看活动明细' if flash_task == flash_sales.TASK else '秒杀活动同步缺少完成回执'
                            raise RuntimeError(message)
                        flash_completed = True
                        if flash_task == flash_sales.TASK:
                            await self.refresh_after_renewal(flash_ui, flash_rpc)
                    if not selected_steps and 'shop.collect' in tasks and item.get('collection_status') != 'committed':
                        if listing_pending or flash_task:
                            await tiktok.open_environment(page,site,self.check_stop,self.progress,login_session=login_session,**profile_args)
                        collection_args = {**profile_args, 'products_only': True} if products_only else profile_args
                        package=await collector.collect(page,site,identity,self.check_stop,self.progress,**collection_args)
                        journal={**journal,'identity':identity,'collection':package,'collection_part_size':PRODUCTS_PER_PART};atomic(journal_path,journal)
                        await self.progress('uploading','采集完成，正在校验并提交固定数据包')
                        report_skip_reason = await self.upload_collection(package, PRODUCTS_PER_PART)
                        collection_committed = True
                    if collect_reports:
                        await self.check_stop()
                        if report_skip_reason:
                            await self.progress('collection_reports_skipped', f'{report_skip_reason}，已跳过订单和结算单采集')
                        else:
                            collection_report_phase = True
                            download_session = await browser.new_browser_cdp_session()
                            await self.sync_order_and_settlement_reports(page, site, login_session, item['result'], **profile_args)
                    status = 'failed' if failures else 'succeeded'
                    if partial_listing:
                        status = 'partial_success'
                        failures.insert(0, partial_listing)
                    await self._report({**self.credentials(),
                        'status':status,
                        'message':'；'.join(failures)[:500] if failures else '全部必需步骤及数据确认完成'})
                except BaseException:
                    keep = not (report_only or collection_report_phase)
                    raise
                finally:
                    try:
                        if not keep:await page.close()
                    finally:
                        if download_session and browser.is_connected():
                            try:
                                await download_session.send('Browser.setDownloadBehavior', {'behavior': 'default'})
                            except Exception:
                                logger.warning('无法恢复报表任务结束后的浏览器下载处理方式')
                    # async_playwright 上下文退出时断开CDP，不调用浏览器关闭接口。
        except BaseException as exc:
            if isinstance(exc,(KeyboardInterrupt,SystemExit)):raise
            if not self.lost_lease and not self._reporting:
                if isinstance(exc, DuplicateUploadError) and listing_pending and not submitted:
                    listing_issue = 'duplicate_file'
                if (submitted and not listing_finalized) or listing_issue == 'duplicate_file':
                    status = 'awaiting_attention'
                elif listing_confirmed or collection_committed or flash_completed:
                    status = 'partial_success'
                else:
                    status = 'cancelled' if isinstance(exc, asyncio.CancelledError) else 'failed'
                message='已停止，请查看阶段和平台结果' if isinstance(exc,asyncio.CancelledError) else execution_error(exc)
                report = {**self.credentials(), 'status':status, 'message':message}
                if listing_issue:
                    report['listing_issue'] = listing_issue
                try:await self._report(report)
                except Exception as report_exc:
                    logger.error('矩阵结果报告未送达 item=%s；原始结果=%s；报告错误=%s',item['id'],message,execution_error(report_exc))
            logger.warning('矩阵环境项结束 item=%s detail=%s',item['id'],execution_error(exc,1500))

    async def check_updates(self):
        if self.claim or self.attention_claim or self.host.current_claim:return False
        if not self.updater:self.updater=UpdateManager(self.root,self.client)
        self.updater.client=self.client
        return await self.updater.check()

    async def renew_attention(self):
        check = self.attention_claim
        if check:
            await self.client.post(f"/hub-v5/agent/attention-checks/{check['id']}/renew",
                                   json={'claim_token': check['claim_token'], 'fencing': check['fencing']})

    async def run_attention(self):
        queue = await self.client.request('GET', '/hub-v5/agent/attention-checks')
        if not queue['items']:return False
        claim = await self.client.post(f"/hub-v5/agent/attention-checks/{queue['items'][0]['id']}/claim", json={})
        self.attention_claim = claim
        self.host.state['matrix_active_item'] = claim['item']['id']
        report = {'outcome': 'unknown', 'message': '尚未确认平台结果'}
        last_renew = time.monotonic()
        async def check_stop():
            nonlocal last_renew
            if self.host.state.get('stop'):raise asyncio.CancelledError()
            if time.monotonic()-last_renew >= 15:
                await self.renew_attention()
                last_renew = time.monotonic()
        try:
            async with asyncio.timeout(240):
                item = claim['item']
                journal_path = self.root/'journal'/f"{item['id']}.json"
                journal = json.loads(journal_path.read_text(encoding='utf-8')) if journal_path.exists() else {}
                if claim['renewal']:
                    is_local = self.local_execution(claim['environment'], ['attention.check'])
                    profile_args = {'shop_type':'local'} if is_local else {}
                    hub = HubstudioClient(self.host.config.get('hubstudio_url', 'http://127.0.0.1:6873'))
                    environments = await hub.environments()
                    if sum(e['container_code'] == claim['environment']['container_code'] for e in environments) != 1:
                        raise RuntimeError('原环境不再可访问，请同步目录后重试')
                    port = await hub.start(claim['environment']['container_code'])
                    async with async_playwright() as playwright:
                        browser = await playwright.chromium.connect_over_cdp(f'http://127.0.0.1:{port}')
                        page = await browser.contexts[0].new_page()
                        try:
                            if is_local and claim.get('verified_seller_id'):
                                tiktok.capture_context(page, 'MY', 'local')['expected_seller'] = claim['verified_seller_id']
                            ui = flash_sales.ReadOnlyFlashPage(page, check_stop, **profile_args)
                            report = await flash_sales.inspect_renewal(ui, claim['renewal'])
                        finally:
                            await page.close()
                else:
                    if item['submission'] in FINAL_SUBMISSIONS:
                        report = {'outcome': 'checked', 'message': '已保存原上品回执，继续执行将跳过上品'}
                    elif item['submission'] in {'request_sent', 'unknown'}:
                        report = {'outcome': 'unknown', 'message': '缺少能确认本次导入的完整回执，请查看原环境平台结果后人工确认'}
                    else:
                        report = {'outcome': 'not-executed', 'message': '未记录未知提交，可继续执行尚未完成的步骤'}
                    if journal.get('listing_receipt') and item['submission'] in {'request_sent','unknown'}:
                        report['listing_receipt'] = journal['listing_receipt']
                        report['file_sha256'] = journal.get('file_sha256')
                        if journal.get('listing_attempt_id'):
                            report['listing_attempt_id'] = journal['listing_attempt_id']
                    report['local_collection'] = bool(journal.get('collection'))
                    if report['local_collection']:
                        report['message'] += '；原设备已有固定采集包'
        except Exception as exc:
            message = execution_error(exc)
            report = {'outcome': 'waiting_login' if any(word in message for word in ('登录', '安全验证', 'login')) else 'unknown', 'message': message}
        finally:
            try:
                await self.client.post(f"/hub-v5/agent/attention-checks/{claim['id']}/report", json={
                    'claim_token': claim['claim_token'], 'fencing': claim['fencing'], **report})
            except Exception as exc:
                logger.error('人工核验结果未送达 check=%s item=%s；原始结果=%s；报告错误=%s',claim['id'],item['id'],safe_text(report.get('message','')),execution_error(exc))
                raise
            finally:
                self.attention_claim = None
                self.host.state['matrix_active_item'] = None
        return True
