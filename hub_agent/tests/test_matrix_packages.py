"""签名、包完整性、路径约束和插件接口的独立回归。"""
import base64
import hashlib
import io
import json
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch,AsyncMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
from package_security import canonical,verify_manifest,unpack_verified
from plugin_manager import load_plugin
from updater import atomic,UpdateManager
from matrix_runtime import digest
from plugins.tiktok import identity_payload,number,allowed


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.key=Ed25519PrivateKey.generate()
        self.keys={'test':base64.b64encode(self.key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)).decode()}

    def package(self,files=None):
        files=files or {'plugin.py':b"CAPABILITIES={'shop.collect':['MY']}\nasync def collect(*a): pass\n"}
        archive=self.root/'package.zip'
        with zipfile.ZipFile(archive,'w') as z:
            for name,body in files.items():z.writestr(name,body)
        content=archive.read_bytes()
        m={'kind':'plugin','version':'5.0.1','platform':'macos','arch':'arm64','sha256':hashlib.sha256(content).hexdigest(),'size':len(content),
            'key_id':'test','protocol_min':5,'protocol_max':5,'entrypoint':next(iter(files)),
            'files':{n:hashlib.sha256(b).hexdigest() for n,b in files.items()}}
        m['signature']=base64.b64encode(self.key.sign(canonical(m))).decode();return archive,m

    def test_order_export_retains_platform_sku_id_and_omits_unneeded_fields(self):
        import csv
        from plugins.orders import HEADERS, SKU_ID_HEADER, retain_order_fields
        source, target = self.root / 'original.csv', self.root / 'orders.csv'
        source.write_text(
            '\ufeffOrder ID,Order Status,SKU ID,Seller SKU,Quantity,Created Time,Buyer Address,Phone\n'
            '587326759309116688\t,待发货,1730066930325883700\t,SKU-M,1,22/11/2026 19:52:56\t,private,private\n',
            encoding='utf-8',
        )
        retain_order_fields(source, target)
        with target.open(encoding='utf-8', newline='') as csv_file:
            reader = csv.reader(csv_file)
            self.assertEqual(tuple(next(reader)), (*HEADERS, SKU_ID_HEADER))
            self.assertEqual(next(reader), ['587326759309116688', '22/11/2026 19:52:56', 'SKU-M', '1', '待发货', '1730066930325883700'])

    def test_valid_signed_plugin_and_modified_install_rejected(self):
        archive,m=self.package();verify_manifest(m,self.keys,'macos','arm64')
        directory=self.root/'plugins'/m['sha256'];unpack_verified(archive,m,directory)
        atomic(self.root/'current-plugin.json',{'manifest':m})
        self.assertEqual(load_plugin(self.root,self.keys,'macos','arm64').CAPABILITIES,{'shop.collect':['MY']})
        (directory/'plugin.py').write_text('CAPABILITIES={}\n')
        with self.assertRaises(ValueError):load_plugin(self.root,self.keys,'macos','arm64')

    def test_bad_signature_unknown_key_target_and_protocol(self):
        _,m=self.package()
        for changed in ({**m,'version':'9.0.0'},{**m,'key_id':'foreign'},{**m,'protocol_min':6}):
            with self.assertRaises(ValueError):verify_manifest(changed,self.keys,'macos','arm64')
        with self.assertRaises(ValueError):verify_manifest(m,self.keys,'windows','x64')

    def test_zip_traversal_and_unlisted_member(self):
        archive,m=self.package({'../escape.py':b'bad'})
        with self.assertRaises(ValueError):unpack_verified(archive,m,self.root/'outside')
        self.assertFalse((self.root.parent/'escape.py').exists())
        archive,m=self.package();m['files']={}
        with self.assertRaises(ValueError):unpack_verified(archive,m,self.root/'missing')

    def test_symlink_and_duplicate_zip_paths_rejected(self):
        archive,m=self.package()
        with zipfile.ZipFile(archive,'w') as z:
            info=zipfile.ZipInfo('plugin.py');info.external_attr=(stat.S_IFLNK|0o777)<<16;z.writestr(info,b'/etc/passwd')
        content=archive.read_bytes();m['size']=len(content);m['sha256']=hashlib.sha256(content).hexdigest()
        with self.assertRaises(ValueError):unpack_verified(archive,m,self.root/'link')

    def test_identity_is_not_guessed_from_product_seller(self):
        self.assertIsNone(identity_payload({'data':{'products':[{'seller_id':'other'}]}},'MY'))
        self.assertIsNone(identity_payload({'data':{'shop_info':{'shop_id':'1','shop_name':'店','region':'ID'}}},'MY'))
        self.assertEqual(identity_payload({'code':0,'data':{'shop_info':{'shop_id':'1','shop_name':'店','region':'MY'}}},'MY')['external_id'],'1')
        self.assertFalse(allowed('https://seller-id.tokopedia.com/product/manage','ID'))
        self.assertFalse(allowed('https://seller-id.tokopedia.com.evil.test/product/manage','ID'))
        self.assertEqual(number('1,038'),1038)
        for value in ('—','1.2k','unknown'):
            with self.assertRaises(RuntimeError):number(value)

    def test_cross_border_entry_rejects_local_other_region_and_lookalike_domains(self):
        from plugins.tiktok import profile
        self.assertEqual(profile('MY')['url'],'https://seller.tiktokshopglobalselling.com/product/manage?shop_region=MY')
        self.assertTrue(allowed(profile('MY')['url'],'MY'))
        self.assertTrue(allowed('https://seller.tiktokshopglobalselling.com/api/shop/info','MY'))
        for url in ('https://seller-my.tiktok.com/product/manage',
                    'https://seller.tiktokshopglobalselling.com/product/manage?shop_region=ID',
                    'https://seller.tiktokshopglobalselling.com/product/manage?shop_region=MY&shop_region=ID',
                    'https://seller.tiktokshopglobalselling.com.evil.test/product/manage',
                    'https://user:password@seller.tiktokshopglobalselling.com/product/manage',
                    'http://seller.tiktokshopglobalselling.com/product/manage'):
            self.assertFalse(allowed(url,'MY'),url)
        self.assertTrue(allowed(profile('MY','local')['url'],'MY','local'))
        self.assertFalse(allowed(profile('MY')['url'],'MY','local'))
        with self.assertRaisesRegex(RuntimeError,'不支持'):profile('ID','local')

    def test_agent_and_backend_content_digest_contract(self):
        from importlib.util import spec_from_file_location,module_from_spec
        value={'header':{'中文':'值','zero':0,'none':None},'products':[]}
        expected=hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        self.assertEqual(digest(value),expected)

    def test_local_identity_requires_the_current_my_seller(self):
        from plugins.tiktok import local_seller_id
        seller={'seller_id':'123','region':'MY'}
        entry={'operation_mode':'self_service','global_seller':{'base_region':'MY','seller_map':[seller]}}
        payload={'code':0,'data':{'sellers_data':{'entry':entry}}}
        url='https://seller-my.tiktok.com/api/v1/seller/workbench/get_all_sellers'
        self.assertEqual(local_seller_id(payload,url+'?seller_id=123'),'123')
        for query in ('', '?seller_id=321', '?seller_id=123&seller_id=321'):
            self.assertIsNone(local_seller_id(payload,url+query))
        seller['region']='ID'
        self.assertIsNone(local_seller_id(payload,url+'?seller_id=123'))


class UpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_untrusted_key_store_cannot_download_or_execute(self):
        with tempfile.TemporaryDirectory() as root:
            client=AsyncMock();manager=UpdateManager(root,client)
            with patch('updater.keys',return_value={}):self.assertFalse(await manager.check())
            client.request.assert_not_called();self.assertEqual(manager.state['status'],'no_trusted_keys')

class MatrixRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_install_identity_survives_config_loss_and_explicit_rebind(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        from uuid import uuid4
        with tempfile.TemporaryDirectory() as temp:
            def load(config):
                return MatrixRuntime(SimpleNamespace(config=config,state={}),temp,lambda c:None,AsyncMock()).install_uuid
            identity = load({})
            self.assertEqual(load({}),identity)
            rebound = str(uuid4())
            self.assertEqual(load({'install_uuid':rebound}),rebound)
            self.assertEqual(load({}),rebound)

    async def test_builtin_collection_needs_no_local_permission_switch(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        with tempfile.TemporaryDirectory() as temp:
            host=SimpleNamespace(config={},state={},client=None,current_claim=None)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            self.assertEqual(runtime.capabilities(),{'shop.collect':['MY'],'listing.catalog':['MY'],'promotion.flash_sale.renew':['MY'],'promotion.flash_sale.collect':['MY'],'attention.check':['MY']})
            for sites in ([],['MY'],['OTHER']):
                host.config['matrix_collection_validation_sites']=sites
                self.assertEqual(runtime.capabilities(),{'shop.collect':['MY'],'listing.catalog':['MY'],'promotion.flash_sale.renew':['MY'],'promotion.flash_sale.collect':['MY'],'attention.check':['MY']})

    async def test_builtin_flash_sales_work_for_source_and_packaged_remote_clients(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        from plugins import flash_sales
        with tempfile.TemporaryDirectory() as temp:
            host=SimpleNamespace(config={},state={},client=SimpleNamespace(base_url='https://api.haitorok.com'),current_claim=None)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            for frozen in (False,True):
                for debug in ('0','1'):
                    with self.subTest(frozen=frozen,debug=debug),patch.dict('os.environ',{'HAITOO_LOCAL_DEBUG':debug}),patch('sys.frozen',frozen,create=True):
                        for task in (flash_sales.TASK,flash_sales.COLLECT_TASK):
                            self.assertEqual(runtime.capabilities()[task],['MY'])
                            self.assertIs(runtime.adapter(task,'MY'),flash_sales)
                            with self.assertRaisesRegex(RuntimeError,'仅支持'):runtime.adapter(task,'ID')
            # 旧插件仅声明续期时，同步仍由内置实现提供。
            plugin=SimpleNamespace(CAPABILITIES={flash_sales.TASK:['MY']})
            runtime.plugin=plugin
            self.assertIs(runtime.adapter(flash_sales.TASK,'MY'),plugin)
            self.assertIs(runtime.adapter(flash_sales.COLLECT_TASK,'MY'),flash_sales)
            self.assertEqual(runtime.capabilities()[flash_sales.COLLECT_TASK],['MY'])

    async def test_production_heartbeat_reports_builtin_flash_sales_without_plugin(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        from plugins import flash_sales
        with tempfile.TemporaryDirectory() as temp:
            client=SimpleNamespace(base_url='https://api.haitorok.com',post=AsyncMock(return_value={'enabled':True,'paused':False,'hub_identity':'team'}))
            host=SimpleNamespace(config={'matrix_hub_identity':'team'},state={'hub_connected':True},client=client,current_claim=None)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            with patch.dict('os.environ',{'HAITOO_LOCAL_DEBUG':'0'}),patch('sys.frozen',True,create=True),patch('matrix_runtime.load_plugin',return_value=None),patch('matrix_runtime.keys',return_value={}):
                await runtime.heartbeat(process_commands=False)
            payload=client.post.await_args.kwargs['json']
            self.assertEqual(payload['capabilities'][flash_sales.TASK],['MY'])
            self.assertEqual(payload['capabilities'][flash_sales.COLLECT_TASK],['MY'])
            self.assertTrue(runtime.enabled)

    async def test_partial_plugin_preserves_builtin_collection_and_routes_by_site(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        from plugins import tiktok
        with tempfile.TemporaryDirectory() as temp:
            host=SimpleNamespace(config={},state={},client=None,current_claim=None)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            runtime.plugin=SimpleNamespace(CAPABILITIES={'shop.collect':['MY'],'listing.catalog':['MY']})
            self.assertEqual(runtime.capabilities(),{'shop.collect':['MY'],'listing.catalog':['MY'],'promotion.flash_sale.renew':['MY'],'promotion.flash_sale.collect':['MY'],'attention.check':['MY']})
            self.assertIs(runtime.adapter('shop.collect','MY'),tiktok)
            with self.assertRaisesRegex(RuntimeError,'仅支持'):runtime.adapter('shop.collect','ID')
            self.assertIs(runtime.adapter('listing.catalog','MY'),runtime.plugin)
            with self.assertRaisesRegex(RuntimeError,'仅支持'):runtime.adapter('listing.catalog','ID')
            self.assertEqual(tiktok.CAPABILITIES,{'shop.collect':['MY'],'listing.catalog':['MY']})
            runtime.plugin=SimpleNamespace(CAPABILITIES={'listing.catalog':[]})
            self.assertEqual(runtime.capabilities(),{'shop.collect':['MY'],'listing.catalog':['MY'],'promotion.flash_sale.renew':['MY'],'promotion.flash_sale.collect':['MY'],'attention.check':['MY']})
            self.assertIs(runtime.adapter('listing.catalog','MY'),tiktok)

    async def test_local_capabilities_are_negotiated_and_include_renewal(self):
        from types import SimpleNamespace
        from connector import ERPRequestError
        from matrix_runtime import COLLECTION_REPORTS_CAPABILITY, MatrixRuntime, REPORTS_TASK
        from plugins import flash_sales, settlements
        with tempfile.TemporaryDirectory() as temp, patch.dict('os.environ',{'HAITOO_MATRIX_MY_LOCAL_PILOT_ENV':''}):
            supported={'enabled':True,'paused':False,'hub_identity':'team','typed_shop_profiles':True,
                       'settlement_exports':True,'combined_order_exports':True,'collection_reports':True}
            legacy={key:value for key,value in supported.items() if key not in {'typed_shop_profiles','settlement_exports','combined_order_exports','collection_reports'}}
            local_support={**supported, 'local_report_exports':True, 'order_exports':True}
            client=SimpleNamespace(post=AsyncMock(side_effect=[supported,local_support,local_support,ERPRequestError(422,'旧协议'),legacy]))
            host=SimpleNamespace(config={'matrix_hub_identity':'team'},state={'hub_connected':True},client=client)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            with patch('matrix_runtime.load_plugin',return_value=None):
                await runtime.heartbeat(process_commands=False)
                self.assertEqual(client.post.await_args.kwargs['json']['capabilities']['listing.catalog'],['MY'])
                self.assertNotIn(settlements.TASK,client.post.await_args.kwargs['json']['capabilities'])
                await runtime.heartbeat(process_commands=False)
                capabilities=client.post.await_args.kwargs['json']['capabilities']
                self.assertEqual(capabilities['listing.catalog'],['MY','MY:local'])
                self.assertEqual(capabilities[flash_sales.COLLECT_TASK],['MY','MY:local'])
                self.assertEqual(capabilities[flash_sales.TASK],['MY','MY:local'])
                environment={'site':'MY','shop_type':'local','container_code':'env-local'}
                self.assertTrue(runtime.local_execution(environment,[flash_sales.TASK]))
                runtime.local_pilot_environment='limited-env'
                with self.assertRaisesRegex(RuntimeError,'指定的验收环境'):
                    runtime.local_execution(environment,[flash_sales.TASK])
                runtime.local_pilot_environment=''
                self.assertEqual(capabilities[settlements.TASK],['MY'])
                self.assertEqual(capabilities[REPORTS_TASK],['MY'])
                self.assertEqual(capabilities[COLLECTION_REPORTS_CAPABILITY],['MY'])
                await runtime.heartbeat(process_commands=False)
                capabilities=client.post.await_args.kwargs['json']['capabilities']
                for task in (settlements.TASK, 'shop.orders.collect', REPORTS_TASK, COLLECTION_REPORTS_CAPABILITY):
                    self.assertEqual(capabilities[task],['MY','MY:local'])
                await runtime.heartbeat(process_commands=False)
                self.assertEqual(client.post.await_args.kwargs['json']['capabilities']['listing.catalog'],['MY'])
                self.assertEqual(client.post.await_args.kwargs['json']['capabilities'][flash_sales.TASK],['MY'])
                self.assertNotIn(settlements.TASK,client.post.await_args.kwargs['json']['capabilities'])
                self.assertNotIn(REPORTS_TASK,client.post.await_args.kwargs['json']['capabilities'])
                self.assertNotIn(COLLECTION_REPORTS_CAPABILITY,client.post.await_args.kwargs['json']['capabilities'])

    async def test_report_sync_runs_in_order_and_preserves_collected_products_on_failure(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from matrix_runtime import MatrixRuntime, REPORTS_TASK

        for local, collect, failure, skip_reason in (
                (False, False, None, None), (False, False, 'orders', None), (False, True, None, None),
                (False, True, 'orders', None), (False, True, 'settlements', None),
                (True, False, None, None), (True, True, None, None),
                (False, True, None, '全部订单总数为 0'), (True, True, None, '全部订单总数为 0')):
            with self.subTest(local=local, collect=collect, failure=failure, skip_reason=skip_reason), tempfile.TemporaryDirectory() as temp:
                steps = []

                async def save_products(*args):
                    steps.append('products')
                    return skip_reason

                async def sync_orders(*args, **kwargs):
                    self.assertEqual(kwargs.get('shop_type'), 'local' if local else None)
                    if local and not collect:
                        await kwargs['bind_seller']('1001')
                    steps.append('orders')
                    if failure == 'orders':
                        raise RuntimeError('订单导出失败')

                async def sync_settlements(*args, **kwargs):
                    self.assertEqual(kwargs.get('shop_type'), 'local' if local else None)
                    if local and not collect:
                        await kwargs['bind_seller']('1001')
                    steps.append('settlements')
                    if failure == 'settlements':
                        raise RuntimeError('结算报表导出失败')

                client = SimpleNamespace(post=AsyncMock(return_value={'identity':{}}))
                runtime = MatrixRuntime(SimpleNamespace(config={}, state={}, client=client), temp, lambda c:None, AsyncMock())
                runtime.local_report_exports = runtime.combined_order_exports = True
                runtime.claim = {'item':{'id':7,'result':{'collect_reports':True} if collect else {}},
                                 'tasks':['shop.collect'] if collect else [REPORTS_TASK],'claim_token':'a'*32,'fencing':1,
                                 'environment':{'site':'MY','container_code':'env-7','name':'测试店铺',
                                                'shop_type':'local' if local else 'cross_border'}}
                runtime.progress = runtime.check_stop = AsyncMock()
                runtime.upload_collection = AsyncMock(side_effect=save_products)
                page = SimpleNamespace(close=AsyncMock())
                browser = SimpleNamespace(contexts=[SimpleNamespace(new_page=AsyncMock(return_value=page))],
                                          new_browser_cdp_session=AsyncMock(return_value=SimpleNamespace(send=AsyncMock())),
                                          is_connected=lambda:True)
                manager = MagicMock()
                manager.__aenter__ = AsyncMock(return_value=SimpleNamespace(
                    chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser))))
                hub = SimpleNamespace(environments=AsyncMock(return_value=[{'container_code':'env-7'}]),start=AsyncMock(return_value=9222))
                with patch('matrix_runtime.HubstudioClient',return_value=hub), \
                     patch('matrix_runtime.async_playwright',return_value=manager), \
                     patch('matrix_runtime.tiktok.open_environment',new_callable=AsyncMock), \
                     patch('matrix_runtime.tiktok.confirm_local_seller',new_callable=AsyncMock,return_value='1001'), \
                     patch('matrix_runtime.tiktok.collect',new_callable=AsyncMock,return_value={}), \
                     patch.object(runtime,'sync_orders_report',side_effect=sync_orders), \
                     patch.object(runtime,'sync_settlement_reports',side_effect=sync_settlements):
                    await runtime.execute()
                expected_steps = ['products'] if collect else []
                if skip_reason:
                    browser.new_browser_cdp_session.assert_not_awaited()
                    runtime.progress.assert_any_await('collection_reports_skipped', f'{skip_reason}，已跳过订单和结算单采集')
                else:
                    expected_steps.extend(['orders'] if failure == 'orders' else ['orders','settlements'])
                self.assertEqual(steps, expected_steps)
                expected_status = 'succeeded' if not failure else 'partial_success' if collect else 'failed'
                self.assertEqual(client.post.await_args.kwargs['json']['status'], expected_status)
                if local:
                    bindings = [call.kwargs['json']['seller_id'] for call in client.post.await_args_list
                                if call.args[0].endswith('/environment-target')]
                    self.assertEqual(bindings, ['1001'])
                page.close.assert_awaited_once()

    async def test_settlement_upload_retries_original_file_without_exporting_again(self):
        import httpx
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        uploads = []

        async def post(path, **options):
            if path.endswith('/prepare'):
                return {'windows': [{'start':'2026-11-24', 'end':'2026-11-24'}], 'next_batch':0}
            self.assertEqual(options['timeout'], 180)
            uploads.append(options['files']['file'][1].read())
            if len(uploads) == 1:
                raise httpx.ReadTimeout('response lost')
            return {}

        async def download(page, window, destination, *_):
            destination.write_bytes(b'original')

        with tempfile.TemporaryDirectory() as directory:
            host = SimpleNamespace(config={}, state={}, client=SimpleNamespace(post=post))
            runtime = MatrixRuntime(host, directory, lambda _: None, AsyncMock())
            runtime.claim = {'item': {'id': 7}, 'claim_token': 'a' * 32, 'fencing': 3}
            runtime.progress = AsyncMock()
            with patch('matrix_runtime.settlements.open_statements'), patch('asyncio.sleep'), \
                 patch('matrix_runtime.settlements.download_report', side_effect=download) as export:
                await runtime.sync_settlement_reports(object(), 'MY', object())
            export.assert_awaited_once()
            self.assertEqual(uploads, [b'original', b'original'])

    async def test_settlement_export_only_resubmits_confirmed_failures(self):
        from plugins import settlements
        window = {'start':'2026-11-24', 'end':'2026-11-24'}
        with patch.object(settlements, 'submit_export', return_value=set()) as submit, \
             patch.object(settlements, 'wait_report', side_effect=[
                 settlements.GenerationFailed('failed'), RuntimeError('timeout')]), patch('asyncio.sleep'):
            with self.assertRaisesRegex(RuntimeError, 'timeout'):
                await settlements.download_report(None, window, None, AsyncMock(), AsyncMock())
            self.assertEqual(submit.await_count, 2)

    async def test_settlement_download_retries_same_report(self):
        import asyncio
        from unittest.mock import MagicMock
        from plugins import settlements
        page, button = MagicMock(), AsyncMock()
        button.click.side_effect = [settlements.BrowserTimeout('slow'), None]
        download = AsyncMock()
        event = MagicMock()
        event.value = asyncio.get_running_loop().create_future()
        event.value.set_result(download)
        page.expect_download.return_value.__aenter__.return_value = event
        window = {'start':'2026-11-24', 'end':'2026-11-24'}
        with tempfile.TemporaryDirectory() as directory, patch('asyncio.sleep'), \
             patch.object(settlements, 'submit_export', return_value=set()) as submit, \
             patch.object(settlements, 'wait_report', return_value=button) as wait:
            destination = Path(directory) / 'income.xlsx'
            download.save_as.side_effect = lambda path: path.write_bytes(b'report')
            await settlements.download_report(page, window, destination, AsyncMock(), AsyncMock())
            self.assertEqual(destination.read_bytes(), b'report')
            submit.assert_awaited_once()
            wait.assert_awaited_once()
            self.assertEqual(button.click.await_count, 2)

    async def test_settlement_wait_rejects_ambiguous_download_and_respects_stop(self):
        from plugins import settlements
        with patch.object(settlements, 'read_history', return_value={'old','a','b'}):
            with self.assertRaisesRegex(RuntimeError, '多份报表'):
                await settlements.wait_report(None, {'old'}, AsyncMock(), AsyncMock())
        import asyncio
        with self.assertRaises(asyncio.CancelledError):
            await settlements.wait_report(None, set(), AsyncMock(side_effect=asyncio.CancelledError), AsyncMock())

    async def test_settlement_reports_upload_pending_batches_in_order_and_remove_temporary_files(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        windows = [{'start': '2026-08-24', 'end': '2026-11-21'},
                   {'start': '2026-11-22', 'end': '2026-11-24'}]
        for next_batch in (0, 1):
            uploads, local_paths = [], []

            async def post(path, **payload):
                if path.endswith('/prepare'):
                    return {'windows': windows, 'next_batch': next_batch}
                uploads.append((path, payload['data'], payload['files']['file'][1].read()))
                return {}

            async def download(page, window, destination, *_):
                local_paths.append(destination.parent)
                destination.write_text(window['start'])

            with self.subTest(next_batch=next_batch), tempfile.TemporaryDirectory() as directory:
                host = SimpleNamespace(config={}, state={}, client=SimpleNamespace(post=AsyncMock(side_effect=post)))
                runtime = MatrixRuntime(host, directory, lambda _: None, AsyncMock())
                runtime.claim = {'item': {'id': 7}, 'claim_token': 'a' * 32, 'fencing': 3}
                runtime.progress = AsyncMock()
                with patch('matrix_runtime.settlements.open_statements', new_callable=AsyncMock) as opening, \
                     patch('matrix_runtime.settlements.download_report', side_effect=download):
                    await runtime.sync_settlement_reports(object(), 'MY', object())
                self.assertEqual(opening.await_count, 2 - next_batch)
                self.assertEqual(uploads, [
                    (f'/hub-v5/agent/items/7/settlements/batches/{index}', runtime.credentials(), window['start'].encode())
                    for index, window in enumerate(windows[next_batch:], next_batch)
                ])
                self.assertTrue(all(not path.exists() for path in local_paths))

    async def test_heartbeat_reports_builtin_capabilities_without_enabling_backend_disabled_company(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        with tempfile.TemporaryDirectory() as temp:
            client=SimpleNamespace(post=AsyncMock(return_value={'enabled':False,'paused':False}),request=AsyncMock(return_value=[]))
            host=SimpleNamespace(config={'matrix_hub_identity':'team'},state={'hub_connected':True},client=client)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            with patch('matrix_runtime.load_plugin',return_value=None),patch('matrix_runtime.keys',return_value={}):
                await runtime.heartbeat()
            self.assertEqual(client.post.await_args.kwargs['json']['capabilities'],{'shop.collect':['MY'],'listing.catalog':['MY'],'promotion.flash_sale.renew':['MY'],'promotion.flash_sale.collect':['MY'],'attention.check':['MY']})
            self.assertFalse(runtime.enabled)

    async def test_retransmission_never_opens_a_browser(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        with tempfile.TemporaryDirectory() as temp:
            client=SimpleNamespace(post=AsyncMock(side_effect=lambda path,**kw:{'stop_requested':False} if path.endswith('/renew') else {'id':7}),request=AsyncMock(return_value={}))
            host=SimpleNamespace(config={'matrix_hub_identity':'team'},state={},client=client,synced_monotonic=None,current_claim=None)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            runtime.claim={'item':{'id':1,'result':{'retransmit_only':True},'submission':'not_started'},'claim_token':'a'*32,'fencing':1,'tasks':['shop.collect']}
            atomic(runtime.journal(),{'collection':{'header':{},'products':[]}})
            with patch('matrix_runtime.async_playwright') as browser:await runtime.execute()
            browser.assert_not_called()
            paths=[call.args[0] for call in client.post.await_args_list]
            self.assertTrue(any(path.endswith('/commit') for path in paths))
            self.assertTrue(paths[-1].endswith('/report'))

    async def test_collection_retries_transient_part_error_and_skips_saved_parts(self):
        from types import SimpleNamespace
        import httpx
        from matrix_runtime import MatrixRuntime
        with tempfile.TemporaryDirectory() as temp:
            post = AsyncMock(side_effect=[{'id': 7, 'received_parts': [0]}, {}])
            request = AsyncMock(side_effect=[httpx.ReadTimeout('lost reply'), {}])
            runtime = MatrixRuntime(SimpleNamespace(config={}, state={}, client=SimpleNamespace(post=post, request=request)),
                                    temp, lambda _: None, AsyncMock())
            runtime.claim = {'item': {'id': 1}, 'claim_token': 'a' * 32, 'fencing': 1}
            runtime.progress = AsyncMock()
            runtime.check_stop = AsyncMock()
            package = {'header': {}, 'products': [{'external_id': str(index)} for index in range(101)]}
            with patch('matrix_runtime.asyncio.sleep', new_callable=AsyncMock):
                await runtime.upload_collection(package, 100)
            self.assertEqual(post.await_args_list[0].kwargs['json']['part_count'], 2)
            self.assertEqual(post.await_args_list[0].kwargs['json']['part_size'], 100)
            self.assertEqual(request.await_count, 2)
            self.assertTrue(all(call.args[1].endswith('/parts/1') for call in request.await_args_list))
            self.assertTrue(all(call.kwargs['json']['products'] == package['products'][100:] for call in request.await_args_list))

    async def test_selected_collection_continues_after_orders_fail_and_saves_fixed_product_package(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        with tempfile.TemporaryDirectory() as temp:
            identity = {'site': 'MY', 'environment_id': 7, 'name': '测试环境'}
            post = AsyncMock(return_value={'identity': identity})
            runtime = MatrixRuntime(SimpleNamespace(config={}, state={}, client=SimpleNamespace(post=post)),
                                    temp, lambda _: None, AsyncMock())
            runtime.claim = {'item': {'id': 1, 'result': {}}, 'claim_token': 'a' * 32, 'fencing': 1, 'environment': {'site': 'MY'}}
            runtime.check_stop = AsyncMock()
            runtime.sync_collection_orders = AsyncMock(side_effect=RuntimeError('订单导出失败'))
            runtime.sync_settlement_reports = AsyncMock()
            runtime.upload_collection = AsyncMock()
            package = {'header': {'identity': identity}, 'products': []}
            with patch('matrix_runtime.tiktok.open_environment', new_callable=AsyncMock), \
                 patch('matrix_runtime.tiktok.collect', new_callable=AsyncMock, return_value=package):
                failures = await runtime.execute_collection_steps(['orders', 'products', 'settlements'], {}, object(), object())
            self.assertEqual(len(failures), 1)
            self.assertIn('订单导出失败', failures[0])
            runtime.upload_collection.assert_awaited_once_with(package, 100)
            runtime.sync_settlement_reports.assert_awaited_once()
            fixed = json.loads(runtime.journal().read_text(encoding='utf-8'))
            self.assertEqual(fixed['collection_part_size'], 100)
            self.assertEqual(fixed['collection'], package)

    async def test_split_products_use_separate_journal_and_receipts(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        with tempfile.TemporaryDirectory() as temp:
            client = SimpleNamespace(post=AsyncMock(return_value={'identity': {'site':'MY','environment_id':7}}))
            runtime = MatrixRuntime(SimpleNamespace(config={},state={},client=client), temp, lambda _: None, AsyncMock())
            runtime.claim = {'item':{'id':1,'result':{}}, 'claim_token':'a'*32, 'fencing':1, 'environment':{'site':'MY'}}
            runtime.upload_collection = AsyncMock(side_effect=[None, RuntimeError('上传失败'), None])
            journal = {}
            with patch('matrix_runtime.tiktok.open_environment',new_callable=AsyncMock), patch(
                    'matrix_runtime.tiktok.collect',new_callable=AsyncMock,side_effect=[{'list':1},{'analysis':2}]) as collect:
                errors = await runtime.execute_collection_steps(['product_list','analysis'],journal,object(),object())
                self.assertEqual(len(errors),1)
                self.assertEqual(journal['product_list_collection'],{'list':1})
                self.assertEqual(journal['analysis_collection'],{'analysis':2})
                runtime.claim['item']['result']['product_list_saved_at']='saved'
                self.assertFalse(await runtime.execute_collection_steps(['product_list','analysis'],journal))
                self.assertEqual(collect.await_count,2)
                runtime.upload_collection.assert_awaited_with({'analysis':2},100)

    async def test_retransmission_of_verified_zero_completes_without_reports(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime

        with tempfile.TemporaryDirectory() as temp:
            client = SimpleNamespace(post=AsyncMock(), request=AsyncMock())
            runtime = MatrixRuntime(SimpleNamespace(config={}, state={}, client=client), temp, lambda _: None, AsyncMock())
            runtime.claim = {'item': {'id': 1, 'result': {'retransmit_only': True, 'collect_reports': True}},
                             'claim_token': 'a'*32, 'fencing': 1, 'tasks': ['shop.collect']}
            package = {'header': {}, 'products': []}
            atomic(runtime.journal(), {'collection': package})
            runtime.upload_collection = AsyncMock(return_value='全部订单总数为 0')
            with patch('matrix_runtime.async_playwright') as browser:
                await runtime.execute()
            browser.assert_not_called()
            runtime.upload_collection.assert_awaited_once_with(package)
            self.assertEqual(client.post.await_args.kwargs['json']['status'], 'succeeded')

    async def test_claim_conflict_does_not_require_reauthorization(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        from connector import ERPRequestError
        with tempfile.TemporaryDirectory() as temp:
            host=SimpleNamespace(config={},state={},client=None,current_claim=None)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            runtime.run_next=AsyncMock(side_effect=ERPRequestError(409,'环境被占用'))
            self.assertFalse(await runtime.try_next())
            self.assertNotIn('login_required',host.state)

    async def test_directory_sync_uses_only_whitelisted_fields(self):
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        with tempfile.TemporaryDirectory() as temp:
            client=SimpleNamespace(post=AsyncMock(return_value={'id':1,'enabled':True,'paused':False}),request=AsyncMock(return_value={}))
            host=SimpleNamespace(config={'matrix_hub_identity':'team'},state={'hub_connected':True},client=client,current_claim=None)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            with patch('matrix_runtime.load_plugin',return_value=None),patch('matrix_runtime.keys',return_value={}):
                await runtime.sync([{'container_code':'1','name':'店','account_names':['name@example.test'],'accountPassword':'do-not-upload','metadata_fields':{'group':'A','proxyPassword':'do-not-upload'}}])
            self.assertNotIn('do-not-upload',str(client.request.await_args_list))
            client.request.assert_awaited_once()

class EnvironmentExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_environment_batch_starts_each_environment_and_isolates_failures(self):
        import time
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from matrix_runtime import MatrixRuntime

        for failed in (None, 3, 4):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as temp:
                claims = {n: {'item': {'id': n, 'run_id': 88, 'result': {}, 'submission': 'not_started'},
                    'claim_token': 'a' * 32, 'fencing': 1, 'tasks': ['shop.collect'],
                    'environment': {'id': n, 'site': 'MY', 'name': f'女装{n}', 'container_code': f'env-{n}'}}
                    for n in (3, 4)}
                pending = [3, 4]
                reports, order = {}, []

                async def request(method, path):
                    return {'items': [{'id': n, 'result': {}} for n in pending]}

                async def post(path, **kwargs):
                    n = int(path.split('/items/')[1].split('/')[0])
                    if path.endswith('/claim'):
                        self.assertIsNone(runtime.claim)
                        pending.remove(n)
                        order.append(('claim', n))
                        return claims[n]
                    if path.endswith('/environment-target'):
                        return {'identity': {'environment_id': n, 'site': 'MY'}}
                    if path.endswith('/report'):
                        reports[n] = kwargs['json']
                        order.append(('report', n))
                    return {}

                async def start(code):
                    n = int(code.split('-')[1])
                    order.append(('start', n))
                    if n == failed:
                        raise RuntimeError('HubStudio /api/v1/browser/start code=1001 测试启动拒绝')
                    return 9200 + n

                client = SimpleNamespace(post=AsyncMock(side_effect=post), request=AsyncMock(side_effect=request))
                host = SimpleNamespace(config={}, state={}, client=client, synced_monotonic=time.monotonic())
                runtime = MatrixRuntime(host, temp, lambda c: None, AsyncMock())
                runtime.enabled = True
                runtime.run_attention = AsyncMock(return_value=False)
                runtime.progress = AsyncMock()
                runtime.check_stop = AsyncMock()
                runtime.upload_collection = AsyncMock()
                pages = [SimpleNamespace(close=AsyncMock()) for _ in range(2)]
                browser = SimpleNamespace(contexts=[SimpleNamespace(new_page=AsyncMock(side_effect=pages))], close=AsyncMock())
                manager = MagicMock()
                manager.__aenter__ = AsyncMock(return_value=SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser))))
                manager.__aexit__ = AsyncMock(return_value=False)
                hub = SimpleNamespace(environments=AsyncMock(return_value=[{'container_code': f'env-{n}'} for n in (3, 4)]), start=AsyncMock(side_effect=start))
                with patch('matrix_runtime.HubstudioClient', return_value=hub), patch('matrix_runtime.async_playwright', return_value=manager), \
                        patch('matrix_runtime.tiktok.open_environment', new_callable=AsyncMock), \
                        patch('matrix_runtime.tiktok.collect', new_callable=AsyncMock, return_value={'header': {}, 'products': []}):
                    self.assertTrue(await runtime.run_next())
                    self.assertTrue(await runtime.run_next())
                    self.assertFalse(await runtime.run_next())
                self.assertEqual(order, [('claim', 3), ('start', 3), ('report', 3), ('claim', 4), ('start', 4), ('report', 4)])
                for n in (3, 4):
                    self.assertEqual(reports[n]['status'], 'failed' if n == failed else 'succeeded')
                if failed:
                    self.assertIn('code=1001', reports[failed]['message'])
                self.assertEqual(runtime.upload_collection.await_count, 2 if failed is None else 1)
                self.assertIsNone(runtime.claim)
                self.assertIsNone(host.state['matrix_active_item'])
                browser.close.assert_not_awaited()
                for page in pages[:2 if failed is None else 1]:
                    page.close.assert_awaited_once()

    async def test_builtin_listing_uses_cross_border_page_and_submission_callback(self):
        await self.check_builtin_listing(['listing.catalog'])

    async def test_listing_then_collection_opens_product_page_after_import(self):
        await self.check_builtin_listing(['listing.catalog','shop.collect'])

    async def test_pending_listing_finishes_before_renewal_opens_activity_page(self):
        from plugins import flash_sales

        await self.check_builtin_listing(['listing.catalog', flash_sales.TASK, 'shop.collect'])

    async def test_partial_listing_is_success_and_continues_collection(self):
        await self.check_builtin_listing(['listing.catalog','shop.collect'],partial=True)

    async def test_listing_retry_replaces_the_local_receipt(self):
        await self.check_builtin_listing(['listing.catalog', 'shop.collect'], retry=True)

    async def test_listing_all_rejected_is_reported_as_finished_failure(self):
        await self.check_builtin_listing(['listing.catalog'], rejected=True)

    async def test_listing_intent_response_loss_aborts_import(self):
        await self.check_builtin_listing(['listing.catalog'], intent_lost=True)

    async def check_builtin_listing(self,tasks,partial=False,retry=False,*,rejected=False,intent_lost=False):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from matrix_runtime import MatrixRuntime
        from plugins import tiktok
        identity={'site':'MY','environment_id':7,'name':'测试环境'}
        content=b'fixed workbook'
        async def post(path,**kwargs):
            if path.endswith('/environment-target'):return {'identity':identity}
            if path.endswith('/listing-preparations'):
                return {'status':'ready','filename':'test.xlsx','size':len(content),
                    'sha256':hashlib.sha256(content).hexdigest(),'expected_count':10}
            if path.endswith('/submission'):
                if intent_lost:
                    raise TimeoutError('ERP 已保存提交意图，响应未送达')
                if retry:
                    journal = json.loads(runtime.journal().read_text(encoding='utf-8'))
                    self.assertNotIn('listing_receipt', journal)
                    self.assertEqual(journal['listing_attempt_id'], 42)
                    self.assertIn('collection', journal)
            if path.endswith('/listing-result'):return {'status':'rejected' if rejected else 'confirmed','partial':partial or rejected}
            if path.endswith('/flash-sales/scan'):return {'renewals':[]}
            if path.endswith('/flash-sales/complete'):return {'complete':True}
            return {}
        async def download(path,credentials,destination,size):destination.write_bytes(content)
        client=SimpleNamespace(post=AsyncMock(side_effect=post),matrix_download=AsyncMock(side_effect=download))
        page=SimpleNamespace(url='about:blank',close=AsyncMock())

        async def prepare_flash(page, _session, _task, _builtin):
            from plugins import flash_sales

            self.assertTrue(any(call.args[0].endswith('/listing-result') for call in client.post.await_args_list))
            open_page.assert_not_awaited()
            page.url = flash_sales.URL
            return SimpleNamespace(scan=AsyncMock(return_value=[])), None

        async def upload(port,destination,**kwargs):
            open_page.assert_not_awaited()
            self.assertIs(kwargs['page'],page)
            self.assertEqual(kwargs['upload_url'],tiktok.profile('MY')['upload_url'])
            self.assertEqual(kwargs['expected_count'],10)
            self.assertEqual(kwargs['login_session'].container_code,'env-7')
            self.assertEqual(destination.read_bytes(),content)
            page.url=kwargs['upload_url']
            await kwargs['on_upload_ready']()
            await kwargs['before_import']()
            self.assertTrue(any(c.args[0].endswith('/submission') for c in client.post.await_args_list))
            if rejected:
                return {'accepted_count':0,'imported_count':10,'receipt':'平台拒绝全部商品'}
            return {'accepted_count':6,'imported_count':10,'receipt':'成功导入6款商品'} if partial else {'accepted':list(range(10)),'rejected':[],'receipt':'成功导入10款商品'}
        with tempfile.TemporaryDirectory() as temp:
            host=SimpleNamespace(config={},state={},client=client,current_claim=None)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock(side_effect=upload))
            runtime.claim={'item':{'id':1,'result':{},'submission':'not_started'},'attempt_id':42,'claim_token':'a'*32,'fencing':1,
                'tasks':tasks,'environment':{'id':7,'site':'MY','name':'测试环境','container_code':'env-7'}}
            if retry:
                atomic(runtime.journal(), {'file_sha256': hashlib.sha256(content).hexdigest(),
                    'listing_attempt_id': 41,
                    'listing_receipt': {'accepted': [], 'rejected': list(range(10)), 'receipt': '上一轮全部拒绝'},
                    'collection': {'products': []}})
            runtime.progress=AsyncMock();runtime.check_stop=AsyncMock();runtime.upload_collection=AsyncMock()
            browser=SimpleNamespace(contexts=[SimpleNamespace(new_page=AsyncMock(return_value=page))])
            manager=MagicMock();manager.__aenter__=AsyncMock(return_value=SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser))));manager.__aexit__=AsyncMock(return_value=False)
            hub=SimpleNamespace(environments=AsyncMock(return_value=[{'container_code':'env-7'}]),start=AsyncMock(return_value=9222),bound_account=AsyncMock())
            with (patch('matrix_runtime.HubstudioClient',return_value=hub), patch('matrix_runtime.async_playwright',return_value=manager),
                  patch('matrix_runtime.tiktok.open_environment',new_callable=AsyncMock) as open_page,
                  patch('matrix_runtime.tiktok.collect',new_callable=AsyncMock,return_value={'header':{'identity':identity},'products':[]}) as collect,
                  patch.object(runtime,'prepare_flash_page',side_effect=prepare_flash) as open_flash):
                await runtime.execute()
            self.assertEqual(open_flash.await_count, int('promotion.flash_sale.renew' in tasks))
            if 'shop.collect' in tasks:
                open_page.assert_awaited_once();collect.assert_awaited_once();runtime.upload_collection.assert_awaited_once()
            else:
                open_page.assert_not_awaited();collect.assert_not_awaited()
            hub.bound_account.assert_not_awaited()
            runtime.upload.assert_awaited_once()
            report = client.post.await_args_list[-1].kwargs['json']
            if intent_lost:
                self.assertFalse(any(call.args[0].endswith('/listing-result') for call in client.post.await_args_list))
                self.assertNotIn('listing_receipt', json.loads(runtime.journal().read_text(encoding='utf-8')))
                self.assertEqual(report['status'], 'failed')
                return
            if rejected:
                self.assertEqual(report['status'], 'failed')
                self.assertEqual(json.loads(runtime.journal().read_text(encoding='utf-8'))['listing_receipt']['accepted_count'], 0)
                return
            page.close.assert_awaited_once()
            self.assertEqual(report['status'], 'partial_success' if partial else 'succeeded')
            if partial:
                self.assertIn('成功 6 款、失败 4 款', report['message'])
            if retry:
                journal = json.loads(runtime.journal().read_text(encoding='utf-8'))
                self.assertEqual(journal['listing_receipt']['accepted'], list(range(10)))

    async def test_collection_does_not_call_platform_identity_methods(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from matrix_runtime import MatrixRuntime
        identity={'site':'MY','environment_id':7,'name':'测试环境'}
        async def post(path,**kwargs):
            return {'identity':identity} if path.endswith('/environment-target') else {}
        client=SimpleNamespace(post=AsyncMock(side_effect=post))
        with tempfile.TemporaryDirectory() as temp:
            host=SimpleNamespace(config={},state={},client=client,current_claim=None)
            runtime=MatrixRuntime(host,temp,lambda c:None,AsyncMock())
            runtime.claim={'item':{'id':1,'result':{},'submission':'not_started'},'claim_token':'a'*32,'fencing':1,'tasks':['shop.collect'],
                'environment':{'id':7,'site':'MY','name':'测试环境','container_code':'env-7'}}
            runtime.progress=AsyncMock();runtime.check_stop=AsyncMock();runtime.upload_collection=AsyncMock()
            package={'header':{'identity':identity},'products':[]}
            adapter=SimpleNamespace(identify=AsyncMock(side_effect=AssertionError('不应识别平台店铺')),verify_identity=AsyncMock(side_effect=AssertionError('不应复核平台店铺')),collect=AsyncMock(return_value=package))
            runtime.adapter=MagicMock(return_value=adapter)
            page=SimpleNamespace(close=AsyncMock())
            browser=SimpleNamespace(contexts=[SimpleNamespace(new_page=AsyncMock(return_value=page))],close=AsyncMock())
            manager=MagicMock();manager.__aenter__=AsyncMock(return_value=SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser))));manager.__aexit__=AsyncMock(return_value=False)
            hub=SimpleNamespace(environments=AsyncMock(return_value=[{'container_code':'env-7'}]),start=AsyncMock(return_value=9222))
            with patch('matrix_runtime.HubstudioClient',return_value=hub),patch('matrix_runtime.async_playwright',return_value=manager),patch('matrix_runtime.tiktok.open_environment',new_callable=AsyncMock) as open_page:
                await runtime.execute()
            open_page.assert_awaited_once()
            adapter.identify.assert_not_called();adapter.verify_identity.assert_not_called()
            runtime.upload_collection.assert_awaited_once_with(package, 100)
            self.assertEqual(client.post.await_args_list[-1].kwargs['json']['status'],'succeeded')
            self.assertFalse(any(c.args[0].endswith('/identity') for c in client.post.await_args_list))

    async def test_flash_tasks_open_activity_page_first_for_both_shop_types(self):
        from plugins import flash_sales

        for shop_type in ('cross_border', 'local'):
            for task, manual in ((flash_sales.COLLECT_TASK, False), (flash_sales.TASK, False), (flash_sales.TASK, True)):
                with self.subTest(shop_type=shop_type, task=task, manual=manual):
                    config = {'manual_flash_selection': True, 'selected_flash_ids': [7],
                              'flash_sale_targets': [{'external_id': '700', 'name': '测试活动'}]} if manual else {}
                    events, report = await self.run_flash_task([task], shop_type=shop_type, config=config)
                    binding = ['seller:700', 'bind:700'] if shop_type == 'local' else ['bind:environment']
                    lookup = 'lookup:700' if manual else 'scan:all' if task == flash_sales.COLLECT_TASK else 'scan:ongoing'
                    refresh = ['scan:all', 'refresh'] if task == flash_sales.TASK else []
                    self.assertEqual(events, ['activity', *binding, lookup, 'scan', 'complete', *refresh])
                    self.assertEqual(report['status'], 'succeeded')

    async def test_flash_then_collection_skips_confirmed_listing_and_keeps_completed_renewal(self):
        from plugins import flash_sales

        for tasks in ([flash_sales.TASK, 'shop.collect'], ['listing.catalog', flash_sales.TASK, 'shop.collect']):
            with self.subTest(tasks=tasks):
                events, report = await self.run_flash_task(tasks, submission='confirmed', product_failure=True)
                self.assertEqual(events, ['activity', 'bind:environment', 'scan:ongoing', 'scan', 'complete', 'scan:all', 'refresh', 'products'])
                self.assertEqual(report['status'], 'partial_success')

    async def test_flash_local_binding_rejects_a_different_store_before_scan(self):
        from plugins import flash_sales

        events, report = await self.run_flash_task([flash_sales.COLLECT_TASK], shop_type='local', reject_binding=True)
        self.assertEqual(events, ['activity', 'seller:700', 'bind:700'])
        self.assertEqual(report['status'], 'failed')
        self.assertIn('与历史绑定不一致', report['message'])

    async def test_signed_flash_plugin_receives_the_logged_in_page_and_original_arguments(self):
        from plugins import flash_sales

        async def plugin(page, site, config, rpc, check_stop, progress):
            self.assertEqual(page.url, flash_sales.URL)
            self.assertEqual(site, 'MY')
            self.assertEqual(config, {'threshold_hours': 12})
            await check_stop()
            return await rpc('complete', {})

        events, report = await self.run_flash_task([flash_sales.TASK], config={'threshold_hours': 12}, plugin=plugin)
        self.assertEqual(events, ['plugin:activity', 'bind:environment', 'complete', 'activity', 'scan:all', 'refresh'])
        self.assertEqual(report['status'], 'succeeded')

    async def run_flash_task(self, tasks, *, shop_type='cross_border', config=None, submission='not_started',
                             reject_binding=False, product_failure=False, plugin=None):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from matrix_runtime import MatrixRuntime
        from plugins import flash_sales

        events = []
        async def post(path, *, json):
            suffix = path.rsplit('/', 1)[-1]
            if suffix == 'environment-target':
                events.append('bind:' + json.get('seller_id', 'environment'))
                if reject_binding:
                    raise RuntimeError('本土店与历史绑定不一致')
                return {'identity': {'environment_id': 7}}
            if suffix in {'scan', 'complete', 'refresh'}:
                events.append(suffix)
                return {'renewals': []} if suffix == 'scan' else {'complete': True}
            self.assertEqual(suffix, 'report')
            return {}

        async def open_activity(ui):
            self.assertEqual(ui.shop_type, shop_type)
            self.assertEqual(ui.login_session.container_code, 'env-7')
            events.append('activity')
            ui.page.url = ui.url
            ui.api_params = {'seller_id': '700'}

        async def open_plugin_activity(ui):
            self.assertEqual(ui.login_session.container_code, 'env-7')
            events.append('plugin:activity')
            ui.page.url = ui.url

        async def confirm_seller(page, _stop, *, params):
            self.assertEqual(page.url, flash_sales.LOCAL_URL)
            events.append('seller:' + params['seller_id'])
            return params['seller_id']

        async def scan(ui, scope='all'):
            if ui.api_params is None:
                await ui.init_api()
            self.assertIsNotNone(ui.api_params)
            self.assertEqual(ui.sync_only, flash_sales.COLLECT_TASK in tasks or 'complete' in events)
            events.append('scan:' + scope)
            return []

        async def lookup(ui, external_id, name):
            self.assertIsNotNone(ui.api_params)
            events.append('lookup:' + external_id)
            return {'external_id': external_id, 'name': name}

        async def open_products(*args, **kwargs):
            events.append('products')
            self.assertTrue(product_failure, '秒杀任务访问了商品管理页')
            raise RuntimeError('商品管理页不可用')

        with tempfile.TemporaryDirectory() as temp:
            client = SimpleNamespace(post=AsyncMock(side_effect=post))
            runtime = MatrixRuntime(SimpleNamespace(config={}, state={}, client=client), temp, lambda _: None, AsyncMock())
            runtime.claim = {'item': {'id': 7, 'result': {}, 'submission': submission}, 'claim_token': 'a'*32, 'fencing': 1,
                             'tasks': tasks, 'config': config or {},
                             'environment': {'id': 7, 'site': 'MY', 'shop_type': shop_type, 'name': '测试环境', 'container_code': 'env-7'}}
            runtime.progress = AsyncMock()
            runtime.check_stop = AsyncMock()
            if plugin:
                runtime.plugin = SimpleNamespace(CAPABILITIES={flash_sales.TASK: ['MY']}, renew_flash_sales=plugin)
            page = SimpleNamespace(url='about:blank', close=AsyncMock())
            browser = SimpleNamespace(contexts=[SimpleNamespace(new_page=AsyncMock(return_value=page))])
            manager = MagicMock()
            manager.__aenter__ = AsyncMock(return_value=SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser))))
            hub = SimpleNamespace(environments=AsyncMock(return_value=[{'container_code': 'env-7'}]), start=AsyncMock(return_value=9222))
            with (patch('matrix_runtime.HubstudioClient', return_value=hub), patch('matrix_runtime.async_playwright', return_value=manager),
                  patch.object(flash_sales.MerchantFlashPage, 'init_api', autospec=True, side_effect=open_activity),
                  patch.object(flash_sales.MerchantFlashPage, 'open', autospec=True, side_effect=open_plugin_activity),
                  patch.object(flash_sales.MerchantFlashPage, 'scan', autospec=True, side_effect=scan),
                  patch.object(flash_sales.MerchantFlashPage, 'lookup', autospec=True, side_effect=lookup),
                  patch('matrix_runtime.tiktok.confirm_local_seller', side_effect=confirm_seller),
                  patch('matrix_runtime.tiktok.open_environment', side_effect=open_products)):
                await runtime.execute()
            runtime.upload.assert_not_awaited()
            return events, client.post.await_args.kwargs['json']

    async def test_browser_errors_report_actual_sanitized_cause(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from playwright.async_api import Error as BrowserError
        from matrix_runtime import MatrixRuntime
        async def post(path,**kwargs):
            return {'identity':{'site':'MY','environment_id':7,'name':'测试'}} if path.endswith('/environment-target') else {}
        client=SimpleNamespace(post=AsyncMock(side_effect=post))
        with tempfile.TemporaryDirectory() as temp:
            runtime=MatrixRuntime(SimpleNamespace(config={},state={},client=client,current_claim=None),temp,lambda c:None,AsyncMock())
            runtime.claim={'item':{'id':38,'result':{},'submission':'not_started'},'claim_token':'a'*32,'fencing':1,
                'tasks':['promotion.flash_sale.renew'],'environment':{'id':7,'site':'MY','name':'测试','container_code':'env-7'}}
            runtime.progress=AsyncMock();runtime.check_stop=AsyncMock()
            error=BrowserError('Page.evaluate: TypeError: sdk.indexOf is not a function at https://example.com/sdk.js?msToken=do-not-log Authorization: Bearer hidden-token')
            runtime.adapter=MagicMock(return_value=SimpleNamespace(renew_flash_sales=AsyncMock(side_effect=error)))
            page=SimpleNamespace(close=AsyncMock())
            browser=SimpleNamespace(contexts=[SimpleNamespace(new_page=AsyncMock(return_value=page))],close=AsyncMock())
            manager=MagicMock();manager.__aenter__=AsyncMock(return_value=SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser))));manager.__aexit__=AsyncMock(return_value=False)
            hub=SimpleNamespace(environments=AsyncMock(return_value=[{'container_code':'env-7'}]),start=AsyncMock(return_value=9222))
            with patch('matrix_runtime.HubstudioClient',return_value=hub),patch('matrix_runtime.async_playwright',return_value=manager),patch('matrix_runtime.flash_sales.MerchantFlashPage.open',new_callable=AsyncMock) as open_page,self.assertLogs('matrix_runtime',level='WARNING') as logs:
                await runtime.execute()
            open_page.assert_awaited_once()
            report=client.post.await_args.kwargs['json']
            self.assertEqual(report['status'],'failed');self.assertIn('sdk.indexOf is not a function',report['message'])
            for text in [report['message'],*logs.output]:
                self.assertNotIn('do-not-log',text);self.assertNotIn('hidden-token',text);self.assertNotIn('msToken=',text)
            browser.close.assert_not_awaited();page.close.assert_not_awaited()


class IdentityGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_navigation_response_cannot_authorize_new_document(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from browser_identity import IdentityGuard
        page=MagicMock();page.url='https://seller.tiktokshopglobalselling.com/product/manage';guard=IdentityGuard(page,'MY')
        request=object();guard.request(request)
        response=SimpleNamespace(request=request,url='https://seller.tiktokshopglobalselling.com/api/shop/info',headers={},json=AsyncMock(return_value={'data':{'shop_info':{'shop_id':'1','shop_name':'店','region':'MY'}}}))
        guard.navigated(page.main_frame)
        await guard.response(response)
        with self.assertRaises(RuntimeError):guard.verify({'site':'MY','external_id':'1'})
        guard.request(request);await guard.response(response);guard.verify({'site':'MY','external_id':'1'})
        guard.identities.add(('MY','other'))
        with self.assertRaises(RuntimeError):guard.verify({'site':'MY','external_id':'1'})
        guard.close();self.assertEqual(page.remove_listener.call_count,3)

class UpdateLifecycleTests(unittest.TestCase):
    setUp=PackageTests.setUp
    package=PackageTests.package
    def agent_transaction(self):
        archive,m=self.package({'agent.py':b'print("verified")\n'})
        m['kind']='agent';m['signature']=base64.b64encode(self.key.sign(canonical(m))).decode()
        unpack_verified(archive,m,self.root/'versions'/m['sha256'])
        transaction=self.root/'pending-agent.json'
        atomic(transaction,{'manifest':m,'parent_pid':123456,'previous_command':['/safe/old-agent','tray']})
        (self.root/'config.json').write_text('{"preserved":true}')
        return transaction,m

    def test_successful_health_switch_preserves_previous_slot(self):
        from updater import apply_update
        from unittest.mock import MagicMock
        transaction,m=self.agent_transaction();child=MagicMock();child.pid=999999;child.poll.return_value=None
        def spawn(*args,**kwargs):
            Path(kwargs['env']['HAITOO_UPDATE_HEALTH']).write_text(json.dumps({'ready':True,'version':m['version']}))
            return child
        with patch('updater.keys',return_value=self.keys),patch('updater.target',return_value=('macos','arm64')),patch('updater.os.kill',side_effect=ProcessLookupError()),patch('updater.subprocess.Popen',side_effect=spawn):apply_update(transaction)
        self.assertEqual(json.loads((self.root/'current-agent.json').read_text())['manifest']['sha256'],m['sha256'])
        self.assertEqual(json.loads((self.root/'previous-agent.json').read_text())['command'],['/safe/old-agent','tray'])
        self.assertEqual((self.root/'config.json').read_text(),'{"preserved":true}')

    def test_failed_health_restarts_previous_and_quarantines_package(self):
        from updater import apply_update
        from unittest.mock import MagicMock
        transaction,m=self.agent_transaction();child=MagicMock();child.pid=999999;child.poll.return_value=1
        with patch('updater.keys',return_value=self.keys),patch('updater.target',return_value=('macos','arm64')),patch('updater.os.kill',side_effect=ProcessLookupError()),patch('updater.subprocess.Popen',return_value=child) as spawn:apply_update(transaction)
        self.assertFalse((self.root/'current-agent.json').exists())
        self.assertEqual(spawn.call_args_list[-1].args[0],['/safe/old-agent','tray'])
        self.assertIn(m['sha256'],json.loads((self.root/'blocked-releases.json').read_text()))
        self.assertEqual((self.root/'config.json').read_text(),'{"preserved":true}')

class ReleaseArchiveTests(unittest.TestCase):
    def test_internal_links_are_materialized_and_external_links_rejected(self):
        from package_release import package_directory
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'Bundle';source.mkdir()
            (source/'agent.py').write_text('print("agent")')
            (source/'alias.py').symlink_to('agent.py')
            archive=package_directory(source,root/'release.zip')
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(z.read('Bundle/agent.py'),z.read('Bundle/alias.py'))
                self.assertFalse(any(stat.S_ISLNK(i.external_attr>>16) for i in z.infolist()))
            (root/'outside').write_text('private')
            (source/'external').symlink_to(root/'outside')
            with self.assertRaises(ValueError):package_directory(source,root/'unsafe.zip')


class AutomaticUpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        PackageTests.setUp(self)
        # 升级场景明确从旧版开始，不依赖当前源码发布版本。
        installed = patch('updater.VERSION', '5.3.0')
        installed.start(); self.addCleanup(installed.stop)

    package = PackageTests.package

    def release(self):
        archive, manifest = self.package({'agent.py': b'print("new")'})
        manifest.update(kind='agent', version='5.4.0', min_launcher_version='5.2.0')
        manifest['signature'] = base64.b64encode(self.key.sign(canonical(manifest))).decode()
        return archive, {'id': 12, 'manifest': manifest}

    def client(self, archive, row):
        from types import SimpleNamespace
        async def download(identity, destination, size, **kwargs): destination.write_bytes(archive.read_bytes())
        return SimpleNamespace(request=AsyncMock(side_effect=lambda method, path, **kw: {'allowed': True} if path.endswith('update-activation') else [row] if path.endswith('connector-releases') else []),
                               connector_download_release=AsyncMock(side_effect=download), matrix_download_release=AsyncMock())

    async def test_work_arriving_after_download_prevents_restart(self):
        archive, row = self.release()
        client = self.client(archive,row)
        manager = UpdateManager(self.root,client)
        with patch('updater.keys',return_value=self.keys), patch('updater.target',return_value=('macos','arm64')), patch('updater.subprocess.Popen') as spawn:
            await manager.check(can_activate=False)
            client.request.side_effect = [[row], {'allowed':False}]
            self.assertFalse(await manager.activate())
            self.assertTrue(manager.prepared)
            self.assertEqual(manager.state['status'],'waiting_idle')
            spawn.assert_not_called()

    async def test_busy_download_prepares_without_restart_and_idle_activates(self):
        archive, row = self.release(); client = self.client(archive, row); manager = UpdateManager(self.root, client)
        with patch('updater.keys', return_value=self.keys), patch('updater.target', return_value=('macos', 'arm64')), patch('updater.subprocess.Popen') as spawn:
            self.assertFalse(await manager.check(can_activate=False))
            client.connector_download_release.assert_awaited_once(); spawn.assert_not_called()
            self.assertEqual(manager.state['status'], 'waiting_idle')
            self.assertFalse((self.root / 'pending-agent.json').exists())
            self.assertTrue(await manager.activate()); spawn.assert_called_once()
            self.assertEqual(json.loads((self.root / 'pending-agent.json').read_text())['manifest'], row['manifest'])

    async def test_network_failure_retries_without_quarantining_version(self):
        archive, row = self.release(); client = self.client(archive, row)
        client.connector_download_release.side_effect = TimeoutError('offline')
        manager = UpdateManager(self.root, client)
        with patch('updater.keys', return_value=self.keys), patch('updater.target', return_value=('macos', 'arm64')):
            self.assertFalse(await manager.check(can_activate=False))
            self.assertEqual(manager.state['status'], 'retry')
            self.assertFalse((self.root / 'blocked-releases.json').exists())
            self.assertGreater(manager.next_check, 0)
            manager.request_check(); await manager.check(can_activate=False)
            self.assertEqual(client.connector_download_release.await_count, 2)

    async def test_corrupt_package_is_quarantined(self):
        archive, row = self.release(); client = self.client(archive, row)
        archive.write_bytes(b'broken')
        manager = UpdateManager(self.root, client)
        with patch('updater.keys', return_value=self.keys), patch('updater.target', return_value=('macos', 'arm64')):
            await manager.check(can_activate=False)
        self.assertEqual(manager.state['status'], 'manual_required')
        self.assertIn(row['manifest']['sha256'], json.loads((self.root / 'blocked-releases.json').read_text()))

    async def test_busy_device_keeps_staged_release_until_idle(self):
        from connector import ERPRequestError
        archive, row = self.release()
        client = self.client(archive, row)
        manager = UpdateManager(self.root, client)
        with patch('updater.keys', return_value=self.keys), patch('updater.target', return_value=('macos','arm64')), patch('updater.subprocess.Popen') as spawn:
            await manager.check(can_activate=False)
            client.request.side_effect = [ERPRequestError(409, '设备仍有任务'), [row], {'allowed':True}]
            self.assertFalse(await manager.activate())
            self.assertTrue(client.request.await_args.kwargs['params']['checking_staged'])
            self.assertTrue((self.root / 'staged-agent.json').exists())
            self.assertEqual(manager.state['status'], 'waiting_idle')
            spawn.assert_not_called()
            manager.next_activation = 0
            self.assertTrue(await manager.activate())
            client.connector_download_release.assert_awaited_once()

    async def test_withdrawn_staged_release_does_not_activate(self):
        archive, row = self.release(); client = self.client(archive, row); manager = UpdateManager(self.root, client)
        with patch('updater.keys', return_value=self.keys), patch('updater.target', return_value=('macos', 'arm64')), patch('updater.subprocess.Popen') as spawn:
            await manager.check(can_activate=False)
            client.request.side_effect = None; client.request.return_value = []
            self.assertFalse(await manager.activate()); spawn.assert_not_called()
        self.assertIsNone(manager.prepared)
        self.assertFalse((self.root / 'staged-agent.json').exists())

    async def test_old_launcher_requires_installer_and_disk_failure_is_retryable(self):
        archive, row = self.release(); client = self.client(archive, row); manager = UpdateManager(self.root, client)
        with patch('updater.keys', return_value=self.keys), patch('updater.target', return_value=('macos', 'arm64')), patch.dict('os.environ', {'HAITOO_LAUNCHER_VERSION': '5.1.0'}):
            await manager.check(can_activate=False)
            self.assertEqual(manager.state['error_code'], 'LAUNCHER_TOO_OLD')
            client.connector_download_release.assert_not_awaited()
        from types import SimpleNamespace
        manager.request_check()
        with patch('updater.keys', return_value=self.keys), patch('updater.target', return_value=('macos', 'arm64')), patch('updater.shutil.disk_usage', return_value=SimpleNamespace(free=0)):
            await manager.check(can_activate=False)
            self.assertEqual(manager.state['status'], 'insufficient_space')
            self.assertFalse((self.root / 'blocked-releases.json').exists())


class NativeArchiveTests(unittest.TestCase):
    setUp = PackageTests.setUp

    def test_signed_macos_internal_symlinks_preserve_bundle_structure(self):
        from package_release import package_directory
        from package_security import verify_directory
        source = self.root / 'Agent.app'; (source / 'Contents/Frameworks/Versions/A').mkdir(parents=True)
        (source / 'Contents/Frameworks/Versions/A/binary').write_bytes(b'mach-o')
        (source / 'Contents/Frameworks/Versions/Current').symlink_to('A')
        archive = package_directory(source, self.root / 'update.zip', preserve_links=True)
        with zipfile.ZipFile(archive) as z:
            files = {i.filename: hashlib.sha256(z.read(i)).hexdigest() for i in z.infolist()}
            links = {i.filename: z.read(i).decode() for i in z.infolist() if stat.S_ISLNK(i.external_attr >> 16)}
        manifest = {'kind':'agent', 'version':'5.3.0', 'platform':'macos', 'arch':'arm64', 'key_id':'test',
                    'entrypoint':'Agent.app/Contents/Frameworks/Versions/A/binary', 'files':files, 'symlinks':links,
                    'sha256':hashlib.sha256(archive.read_bytes()).hexdigest(), 'size':archive.stat().st_size, 'protocol_min':5, 'protocol_max':5}
        manifest['signature'] = base64.b64encode(self.key.sign(canonical(manifest))).decode()
        verify_manifest(manifest, self.keys, 'macos', 'arm64')
        directory = unpack_verified(archive, manifest, self.root / 'slot')
        link = directory / 'Agent.app/Contents/Frameworks/Versions/Current'
        self.assertTrue(link.is_symlink()); self.assertEqual((link / 'binary').read_bytes(), b'mach-o')
        verify_directory(directory, manifest)
        link.unlink(); link.symlink_to('/etc')
        with self.assertRaises(ValueError): verify_directory(directory, manifest)


class InterruptedUpdateTests(UpdateLifecycleTests):
    def test_damaged_staged_files_recover_previous_after_interruption(self):
        from updater import apply_update
        transaction, manifest = self.agent_transaction()
        data = json.loads(transaction.read_text()); data['created_at'] = 0; atomic(transaction, data)
        (self.root / 'versions' / manifest['sha256'] / manifest['entrypoint']).write_text('damaged')
        with patch('updater.keys', return_value=self.keys), patch('updater.target', return_value=('macos', 'arm64')), patch('updater.subprocess.Popen') as spawn:
            apply_update(transaction)
        self.assertFalse(transaction.exists())
        spawn.assert_called_once(); self.assertEqual(spawn.call_args.args[0], ['/safe/old-agent', 'tray'])
        self.assertEqual(json.loads((self.root / 'update-result.json').read_text())['status'], 'manual_required')


class StagedStartupTests(unittest.TestCase):
    def test_new_version_does_not_reactivate_its_own_staged_transaction(self):
        from updater import VERSION
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            atomic(root/'staged-agent.json',{'id':12,'manifest':{'version':VERSION,'sha256':'a'*64}})
            manager=UpdateManager(root,AsyncMock())
            self.assertIsNone(manager.prepared)
            # 原辅助进程仍需要原暂存事务，子进程只忽略，不抢先删除。
            self.assertTrue((root/'staged-agent.json').exists())


class RealChildUpdateTests(unittest.TestCase):
    setUp = PackageTests.setUp
    package = PackageTests.package

    def test_real_child_reports_version_before_pointer_commit(self):
        import subprocess
        from updater import apply_update
        source = b'''import json,os,time
from pathlib import Path
Path(os.environ['HAITOO_UPDATE_HEALTH']).write_text(json.dumps({'ready':True,'version':'5.0.1'}))
time.sleep(30)
'''
        archive, manifest = self.package({'agent.py': source})
        manifest['kind'] = 'agent'; manifest['signature'] = base64.b64encode(self.key.sign(canonical(manifest))).decode()
        unpack_verified(archive, manifest, self.root / 'versions' / manifest['sha256'])
        transaction = self.root / 'pending-agent.json'
        atomic(transaction, {'manifest':manifest, 'parent_pid':123456789, 'created_at':0, 'previous_command':['/safe/old-agent','tray']})
        children = []; original = subprocess.Popen
        def spawn(*args, **kwargs):
            child = original(*args, **kwargs); children.append(child); return child
        try:
            with patch('updater.keys', return_value=self.keys), patch('updater.target', return_value=('macos','arm64')), patch('updater.subprocess.Popen', side_effect=spawn):
                apply_update(transaction)
            self.assertEqual(len(children),1)
            self.assertEqual(json.loads((self.root/'current-agent.json').read_text())['manifest'],manifest)
            self.assertEqual(json.loads((self.root/'update-result.json').read_text())['status'],'installed')
            self.assertFalse(transaction.exists())
        finally:
            for child in children:
                if child.poll() is None:child.terminate()
                child.wait(timeout=5)


class MacReleaseSigningTests(unittest.TestCase):
    setUp = PackageTests.setUp

    def test_formal_manifest_signs_macos_bundle_with_linked_version_and_trust_files(self):
        from package_release import package_directory
        from sign_release import main
        source=self.root/'Agent.app';resources=source/'Contents/Resources';frameworks=source/'Contents/Frameworks'
        resources.mkdir(parents=True);frameworks.mkdir()
        (resources/'agent-version.json').write_text('{"version":"5.3.0"}')
        (resources/'trusted_keys.json').write_text(json.dumps(self.keys))
        for name in ('agent-version.json','trusted_keys.json'):
            (frameworks/name).symlink_to('../Resources/'+name)
        (source/'agent.py').write_text('print("agent")')
        archive=package_directory(source,self.root/'update.zip',preserve_links=True)
        installer=self.root/'HaitooHubAgent-macos-arm64-5.3.0.dmg';installer.write_bytes(b'test installer')
        private=self.root/'private.pem'
        private.write_bytes(self.key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        output=self.root/'manifest.json'
        args=['sign_release.py','--package',str(archive),'--installer',str(installer),'--key',str(private),'--key-id','test',
              '--version','5.3.0','--platform','macos','--arch','arm64','--kind','agent','--entrypoint','Agent.app/agent.py','--output',str(output)]
        with patch.object(sys,'argv',args):main()
        manifest=json.loads(output.read_text())
        verify_manifest(manifest,self.keys,'macos','arm64')
        self.assertEqual(manifest['installer']['sha256'],hashlib.sha256(installer.read_bytes()).hexdigest())
        self.assertEqual(len(manifest['symlinks']),2)
