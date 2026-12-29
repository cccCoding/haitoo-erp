"""矩阵HTTP闭环：真实数据库状态、固定快照、幂等及提交边界。"""
import copy
import csv
import io
import hashlib
import json
import unittest
from datetime import date,datetime,timedelta,timezone
from uuid import UUID, uuid4
from unittest.mock import patch
from sqlalchemy import select
from tests.test_supply_catalog import SupplyFixture
from app.models import HubAgent,HubRuntimeLock,HubUploadTask,MaterialAsset,MaterialStyle,ProductTemplate,SupplyJob,SupplyJobMaterial,SupplyStrategy,Role,User,TiktokCategoryCatalog
from app.tiktok_export import TEMPLATE_PATH,parse_listing_options
from app.hub_v5.models import *
from app.hub_v5.api import router
from app.hub_v5.releases import router as release_router
from app.hub_v5 import service as s
from app.supply_common import digest


class MatrixTests(SupplyFixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.configure_supply_titles()
        self.app.include_router(router);self.app.include_router(release_router)
        from app.hub_v5.management import router as management_router
        self.app.include_router(management_router)
        self.agent_tokens={1:'a'*48,2:'b'*48,3:'c'*48}
        with self.sessions() as db:
            catalog=db.get(TiktokCategoryCatalog,1)
            db.add(TiktokCategoryCatalog(id=3,company_id=1,name='本土类目',source_filename=catalog.source_filename,
                template_type='tiktok_local',template_blob=catalog.template_blob,parsed_options=copy.deepcopy(catalog.parsed_options)))
            catalog.template_type='tiktok_cross_border'
            catalog.template_blob=(TEMPLATE_PATH.parent/'tiktok_seller_cross_border_zh.xlsx').read_bytes()
            catalog.parsed_options=parse_listing_options(catalog.template_blob,'tiktok_cross_border')
            db.add(MatrixCompany(company_id=1,enabled=True,listing_enabled=True))
            for uid in (2,3):db.add(MatrixMemberPermission(user_id=uid,company_id=1,enabled=True,collect_enabled=True,listing_enabled=True,view_scope='own'))
            for identity,uid,company in ((1,1,1),(2,1,1),(3,5,2)):
                db.add(HubAgent(id=identity,company_id=company,user_id=uid,name=f'电脑{identity}',platform='macos',is_active=True,
                    token_hash=hashlib.sha256(self.agent_tokens[identity].encode()).hexdigest(),last_seen_at=datetime.utcnow()))
            db.commit()
        for identity in (1,2,3):self.beat(identity)
        self.env=self.sync(1,[{'container_code':'env-1','name':'测试环境','group_name':'分组A','site':'MY'}])[0]

    def ar(self,method,path,agent=1,json=None,**kwargs):
        return self.client.request(method,'/hub-v5'+path,json=json,headers={'X-Hub-Agent-Token':self.agent_tokens[agent],'X-Hub-Protocol':'5'},**kwargs)

    def beat(self,agent=1,identity='team-1'):
        result=self.ar('POST','/agent/heartbeat',agent,json={'install_uuid':str(__import__('uuid').UUID(int=agent)),'version':'5.0.0','hub_identity':identity,'hub_connected':True,
            'capabilities':{'shop.collect':['MY','ID'],'listing.catalog':['MY','ID']}})
        self.assertEqual(result.status_code,200,result.text)

    def sync(self,agent,entries,version=None,configure_type=True):
        version=version or int(datetime.now().timestamp())
        start=self.ar('POST','/agent/environment-syncs',agent,json={'snapshot_key':str(uuid4()),'hub_identity':'team-1','version':version,'expected_count':len(entries),'part_count':1})
        self.assertEqual(start.status_code,200,start.text);identity=start.json()['id']
        r=self.ar('PUT',f'/agent/environment-syncs/{identity}/parts/0',agent,json={'entries':entries});self.assertEqual(r.status_code,200,r.text)
        r=self.ar('POST',f'/agent/environment-syncs/{identity}/commit',agent,json={});self.assertEqual(r.status_code,200,r.text)
        with self.sessions() as db:
            envs = list(db.scalars(select(MatrixEnvironment).join(MatrixAccess, MatrixAccess.environment_id==MatrixEnvironment.id)
                .where(MatrixAccess.agent_id==agent, MatrixAccess.available.is_(True))))
            if configure_type:
                # 原有矩阵用例以已经设置为跨境店的环境为基准。
                for env in envs:
                    if env.shop_type is None: env.shop_type = 'cross_border'
            ids = [env.id for env in envs]
            db.commit()
            return ids

    def test_release_filter_and_activation_reservation(self):
        from app.hub_v5.connector_releases import router as connector_router
        from types import SimpleNamespace
        self.app.include_router(connector_router)
        path = '/agent/connector-releases?platform=macos&arch=arm64'
        plan = self.plan()
        preview = self.request('POST',f"/hub-v5/plans/{plan['id']}/preview",json={}).json()
        self.assertTrue(self.ar('POST','/agent/update-activation',json={}).json()['allowed'])
        result = self.client.post(f"/hub-v5/plans/{plan['id']}/runs", json={
            'preview_token':preview['preview_token'],'expected_revision':plan['revision']},
            headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':str(uuid4())})
        self.assertEqual(result.status_code,409,result.text)
        with self.sessions() as db:
            device = db.get(MatrixDevice,1)
            device.update_state = {**device.update_state,'activation_until':(datetime.utcnow()-timedelta(seconds=1)).isoformat()}
            db.commit()
        with patch('app.hub_v5.connector_releases.applicable',return_value=[SimpleNamespace(id=77,manifest={})]):
            self.assertTrue(self.ar('GET',path).json())
            self.make_run(plan)
            self.assertEqual(self.ar('GET',path).json(),[])
            self.assertEqual(self.ar('GET',path+'&checking_staged=true').status_code,409)
            self.assertTrue(self.ar('GET',path,2).json())

    def test_activation_excludes_queue_and_running(self):
        run, _ = self.make_run()
        item = run['items'][0]['id']
        def reserve():
            return self.ar('POST','/agent/update-activation',json={}).json()['allowed']
        self.assertFalse(reserve())
        self.assertEqual(self.ar('GET','/agent/releases?platform=macos&arch=arm64').json(), [])
        response = self.ar('POST',f'/agent/items/{item}/claim',json={})
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(reserve())
        with self.sessions() as db:
            db.get(MatrixItem,item).status = 'failed'
            db.commit()
        self.assertTrue(reserve())
        self.beat()
        self.assertFalse(reserve())
        with self.sessions() as db:
            self.assertTrue(s.updating(db.get(MatrixDevice,1)))
        result = self.ar('POST','/agent/heartbeat',json={'install_uuid':str(UUID(int=1)),
            'version':'5.6.5','hub_connected':True,'capabilities':{'shop.collect':['MY']}})
        self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            self.assertFalse(s.updating(db.get(MatrixDevice,1)))

    def transfer_setup(self):
        from app.hub_v5.management import platform_router
        from app.security import create_access_token
        from tests.test_supply_catalog import TEST_PASSWORD_HASH
        self.app.include_router(platform_router)
        self.sync(2,[{'container_code':'env-1','name':'测试环境','group_name':'分组A','site':'MY'}])
        run,_ = self.make_run()
        with self.sessions() as db:
            admin = User(id=80,company_id=None,email='super@example.com',name='平台管理员',
                         role=Role.SUPER_ADMIN,password_hash=TEST_PASSWORD_HASH)
            db.add(admin)
            db.get(HubAgent,1).last_seen_at = datetime.utcnow()-timedelta(hours=2)
            db.get(MatrixDevice,2).version = '5.6.5'
            db.commit()
            self.tokens[80] = create_access_token(admin)
        return run, '/admin/matrix/companies/1/agents/1/transfer'

    def test_offline_diagnostics_transfer_and_replace(self):
        run, path = self.transfer_setup()
        item = run['items'][0]['id']
        for suffix in ('',f"/{run['id']}"):
            response = self.request('GET','/admin/matrix/companies/1/runs'+suffix,uid=80)
            self.assertEqual(response.status_code,200,response.text)
            queue = response.json()['items'][0]['queue']
            self.assertIn('离线',queue['reason'])
            self.assertTrue(queue['last_seen_at'])
        body = {'target_id':2,'replace':True}
        self.assertEqual(self.request('POST',path,json=body).status_code,403)
        self.assertEqual(self.request('POST',path,uid=80,json={'target_id':3}).status_code,404)
        preview = self.request('POST',path,uid=80,json=body)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.json()['item_ids'],[item])
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixItem,item).agent_id,1)
        body['confirmation'] = preview.json()['confirmation']
        result = self.request('POST',path,uid=80,json=body)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.request('POST',path,uid=80,json=body).status_code,409)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixPlan,run['plan_id']).agent_id,2)
            self.assertEqual(db.get(MatrixRun,run['id']).agent_id,2)
            self.assertFalse(db.get(HubAgent,1).is_active)
            self.assertEqual(db.query(MatrixAudit).filter_by(action='device.replace').one().actor_id,80)
        response = self.ar('POST',f'/agent/items/{item}/claim',2,json={})
        self.assertEqual(response.status_code,200,response.text)

    def test_queue_reason_shows_lock_then_pause_and_retry_time(self):
        from app.hub_v5.queue_status import queue_status
        run,_ = self.make_run()
        item = run['items'][0]['id']
        with self.sessions() as db:
            row = db.get(MatrixItem,item)
            db.add(HubRuntimeLock(company_id=1,container_code='env-1',matrix_item_id=391))
            event = s.event(db,row,"collection.retry",{})
            db.commit()
            info = queue_status(db,1,[run['id']])[item]
            self.assertIn('#391',info['reason'])
            self.assertEqual(info['since'],s.instant(event.created_at))
            db.get(MatrixDevice,1).local_paused = True
            db.commit()
            self.assertIn('本机已暂停',queue_status(db,1,[run['id']])[item]['reason'])

    def test_transfer_preserves_completed_results_and_rejects_unsafe_retry(self):
        run, path = self.transfer_setup()
        item = run['items'][0]['id']
        with self.sessions() as db:
            saved = MatrixItem(company_id=1,agent_id=1,environment_id=999,run_id=run['id'],
                               status='succeeded',stage='succeeded',result={'saved':True})
            db.add(saved)
            db.get(MatrixItem,item).result={'retransmit_only':True}
            db.commit()
            saved_id = saved.id
        payload = {'target_id':2}
        self.assertEqual(self.request('POST',path,uid=80,json=payload).status_code,409)
        with self.sessions() as db:
            db.get(MatrixItem,item).result={'attention_executor':run['executor']}
            db.commit()
        preview = self.request('POST',path,uid=80,json=payload).json()
        self.assertEqual(preview['item_ids'],[item])
        result = self.request('POST',path,uid=80,json={**payload,'confirmation':preview['confirmation']})
        self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            saved = db.get(MatrixItem,saved_id)
            self.assertEqual((saved.status,saved.agent_id,saved.result),('succeeded',1,{'saved':True}))
            self.assertEqual(db.get(MatrixItem,item).result['attention_executor']['agent_version'],'5.6.5')

    def test_transfer_revalidates_and_preserves_old_device(self):
        run, path = self.transfer_setup()
        body = {'target_id':2}
        body['confirmation'] = self.request('POST',path,uid=80,json=body).json()['confirmation']
        with self.sessions() as db:
            db.get(MatrixDevice,2).version='5.6.6'
            db.commit()
        self.assertEqual(self.request('POST',path,uid=80,json=body).status_code,409)
        body['confirmation'] = self.request('POST',path,uid=80,json={'target_id':2}).json()['confirmation']
        with self.sessions() as db:
            db.get(MatrixDevice,2).hub_identity='other'
            db.commit()
        self.assertEqual(self.request('POST',path,uid=80,json=body).status_code,409)
        with self.sessions() as db:
            db.get(MatrixDevice,2).hub_identity='team-1'
            db.commit()
        self.assertEqual(self.request('POST',path,uid=80,json=body).status_code,200)
        with self.sessions() as db:
            self.assertTrue(db.get(HubAgent,1).is_active)
            self.assertEqual(db.get(MatrixPlan,run['plan_id']).agent_id,1)
            self.assertEqual(db.get(MatrixRun,run['id']).agent_id,2)

    def strategy_input(self, **extra):
        return super().strategy_input(**{'attributes':{'product_property/100157':'棉','product_property/100198':'花朵'},**extra})

    def operation(self, listing=False, uid=1, **kwargs):
        payload={'name':'采集操作','tasks':['listing.catalog','shop.collect'] if listing else ['shop.collect']}
        if listing: payload['strategies']={'MY':self.create_strategy(uid=uid)}
        result=self.request('POST','/hub-v5/operations',uid=uid,json={**payload,**kwargs})
        self.assertEqual(result.status_code,200,result.text)
        return result.json()

    def plan(self,listing=False,agent=1,**kwargs):
        operation=self.operation(listing,**{k:kwargs.pop(k) for k in ('tasks','strategies') if k in kwargs})
        payload={'name':'采集方案','agent_id':agent,'operation_id':operation['id'],'environment_ids':[self.env]}
        result=self.request('POST','/hub-v5/plans',json={**payload,**kwargs});self.assertEqual(result.status_code,200,result.text);return result.json()

    def make_run(self,plan=None,ids=None,key=None):
        plan=plan or self.plan(environment_ids=ids or [self.env])
        pv=self.request('POST',f"/hub-v5/plans/{plan['id']}/preview",json={})
        self.assertEqual(pv.status_code,200,pv.text);self.assertEqual(pv.json()['errors'],[])
        data={'preview_token':pv.json()['preview_token'],'expected_revision':plan['revision']}
        result=self.client.post(f"/hub-v5/plans/{plan['id']}/runs",json=data,headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':key or str(uuid4())})
        self.assertEqual(result.status_code,200,result.text);return result.json(),data

    def claim(self,run,agent=1):
        item=run['items'][0]['id'];r=self.ar('POST',f'/agent/items/{item}/claim',agent,json={});self.assertEqual(r.status_code,200,r.text)
        return item,{'claim_token':r.json()['claim_token'],'fencing':r.json()['fencing']}

    def bind(self,item,creds,external='shop-1',agent=1):
        r=self.ar('POST',f'/agent/items/{item}/identity',agent,json={**creds,'identity':{'site':'MY','external_id':external,'name':'测试店铺'}})
        self.assertEqual(r.status_code,200,r.text);return r.json()['shop_id']

    def package(self,count=1,empty_verified=False,total_verified=True):
        now=datetime.now(timezone(timedelta(hours=8)));end=now.replace(hour=0,minute=0,second=0,microsecond=0)
        return {'header':{'identity':{'site':'MY','external_id':'shop-1','name':'测试店铺'},'observed_at':now.isoformat(),
            'window_start':(end-timedelta(days=7)).isoformat(),'window_end':end.isoformat(),'timezone':'Asia/Kuala_Lumpur',
            'expected_count':count,'complete':True,'empty_verified':empty_verified,'total_verified':total_verified,
            'sections':{'identity':'completed','products':'completed','traffic':'completed'},'metrics':{},'reasons':{}},
            'products':[{'external_id':str(i),'name':'商品','impressions':10,'clicks':1,'active':True} for i in range(count)]}

    def upload(self,item,creds,package):
        r=self.ar('POST',f'/agent/items/{item}/collections',json={**creds,'content_hash':digest(package),'part_count':1,'header':package['header']})
        self.assertEqual(r.status_code,200,r.text);cid=r.json()['id']
        r=self.ar('PUT',f'/agent/items/{item}/collections/{cid}/parts/0',json={**creds,'products':package['products']});self.assertEqual(r.status_code,200,r.text)
        return cid,self.ar('POST',f'/agent/items/{item}/collections/{cid}/commit',json=creds)

    def direct_manual_preview(self, **kwargs):
        response=self.request('POST','/hub-v5/manual/preview',json={'tasks':['shop.collect'],'environment_ids':[self.env],**kwargs})
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def direct_manual_run(self, pv, key='direct-manual-test'):
        return self.client.post('/hub-v5/manual/runs',json={'previews':[{'preview_token':p['preview_token'],'expected_revision':p['revision']} for p in pv['batches']]},headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':key})

    def settlement_report(self, rows, window=None, second_sheet=False, *, shop_type='cross_border'):
        from openpyxl import Workbook
        headers = ['结算日期', '结算单 ID', '货币', '交易类型', '订单ID/调整单ID', 'SKU ID', '结算总金额', '总成交额']
        if shop_type == 'local':
            headers = ['订单ID/调整单ID', '交易类型', '订单创建时间', '订单结算时间', '货币', '结算总金额', '总成交额']
        workbook = Workbook()
        detail = workbook.active
        detail.title = '订单详情'
        detail.append(headers)
        for row in rows:
            detail.append(row)
        if second_sheet:
            workbook.create_sheet('另一张订单表').append(headers)
        if window:
            workbook.create_sheet('报告').append([None, '时间范围', None, '-'.join(day.replace('-', '/') for day in window)])
        data = io.BytesIO()
        workbook.save(data)
        workbook.close()
        return {'file': ('settlements.xlsx', data.getvalue(), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}

    def test_orders_open_before_collection_and_require_site_and_type_to_write(self):
        from app.hub_v5.schemas import REPORTS_TASK

        with self.sessions() as db:
            env = db.get(MatrixEnvironment, self.env)
            env.observed_site = env.shop_type = None
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, REPORTS_TASK: ['MY']}
            db.commit()

        path = f'/hub-v5/environments/{self.env}'
        sync_headers = {'Authorization': f'Bearer {self.tokens[1]}', 'Idempotency-Key': 'reports-before-collection'}
        orders = self.request('GET', path + '/orders').json()
        self.assertEqual((orders['orders'], orders['total'], orders['site'], orders['shop_type']), ([], 0, None, None))
        self.assertFalse(orders['report_sync_supported'])
        self.assertEqual(self.request('GET', path + '/settlements').json()['total'], 0)
        order_file = {'file': ('orders.csv', b'Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
                               b'123,24/11/2026 09:30:00,A-M,1,Completed\n')}
        self.assertEqual(self.request('POST', path + '/orders/import', files=order_file).status_code, 422)

        response = self.request('PATCH', '/hub-v5/environments/overrides', json={
            'environments': [{'id': self.env, 'expected_revision': orders['environment_revision']}],
            'shop_type': 'cross_border',
        })
        self.assertEqual(response.status_code, 200, response.text)
        orders = self.request('GET', path + '/orders').json()
        self.assertEqual(orders['total'], 0)
        self.assertFalse(orders['report_sync_supported'])
        self.assertEqual(self.request('POST', path + '/orders/import', files=order_file).status_code, 422)
        self.assertEqual(self.client.post(path + '/orders/sync-all', json={}, headers=sync_headers).status_code, 422)
        response = self.request('PATCH', '/hub-v5/environments/overrides', json={
            'environments': [{'id': self.env, 'expected_revision': orders['environment_revision']}], 'site': 'MY',
        })
        self.assertEqual(response.status_code, 200, response.text)
        ready = self.request('GET', path + '/orders').json()
        self.assertEqual((ready['total'], ready['site'], ready['shop_type']), (0, 'MY', 'cross_border'))
        self.assertTrue(ready['report_sync_supported'])
        self.assertEqual(self.request('POST', path + '/orders/import', files=order_file).json()['created'], 1)
        xlsx = self.settlement_report([['2026/11/24', 'statement', 'MYR', '订单', '123', 'sku', '10', '12']])
        self.assertEqual(self.request('POST', path + '/settlements/import', files=xlsx).json()['created'], 1)

        run = self.client.post(path + '/orders/sync-all', json={}, headers=sync_headers)
        self.assertEqual(run.status_code, 200, run.text)
        view = self.request('GET', f"/hub-v5/runs/{run.json()['run_id']}").json()
        self.assertEqual(view['items'][0]['site'], 'MY')
        item, credentials = self.claim(view)
        self.assertEqual(self.ar('POST', f'/agent/items/{item}/orders/report', data=credentials, files=order_file).json()['unchanged'], 1)
        with self.sessions() as db:
            env = db.get(MatrixEnvironment, self.env)
            self.assertIsNone(env.observed_site)
            self.assertIsNone(env.shop_id)

    def test_local_reports_bind_seller_group_by_day_and_isolate_shop_types(self):
        from app.hub_v5.schemas import REPORTS_TASK

        def shop_type(value):
            rows = self.request('GET', '/hub-v5/environments').json()['items']
            revision = next(row['revision'] for row in rows if row['id'] == self.env)
            response = self.request('PATCH', '/hub-v5/environments/overrides', json={
                'environments': [{'id': self.env, 'expected_revision': revision}], 'shop_type': value,
            })
            self.assertEqual(response.status_code, 200, response.text)

        path = f'/hub-v5/environments/{self.env}'
        order = '586833254278268411'
        order_file = {'file': ('orders.csv', (
            'Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
            f'{order},28/10/2026 19:52:56,A-M,2,Completed\n'
        ).encode())}
        self.assertEqual(self.request('POST', path + '/orders/import', files=order_file).status_code, 200)
        shop_type('local')
        self.assertEqual(self.request('GET', path + '/orders').json()['total'], 0)
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, REPORTS_TASK: ['MY', 'MY:local']}
            db.commit()
        response = self.client.post(path + '/orders/sync-all', json={}, headers={
            'Authorization': f'Bearer {self.tokens[1]}', 'Idempotency-Key': 'local-reports-first-sync',
        })
        self.assertEqual(response.status_code, 200, response.text)
        item, credentials = self.claim(self.request('GET', f"/hub-v5/runs/{response.json()['run_id']}").json())
        agent = f'/agent/items/{item}'
        self.assertEqual(self.ar('POST', agent + '/orders/report', data=credentials, files=order_file).status_code, 403)
        self.assertEqual(self.ar('POST', agent + '/environment-target', json={**credentials, 'seller_id': '1001'}).status_code, 200)
        self.assertEqual(self.ar('POST', agent + '/settlements/prepare', json=credentials).status_code, 409)
        self.assertEqual(self.ar('POST', agent + '/orders/report', data=credentials, files=order_file).json()['created'], 1)
        today = date(2026, 11, 24)
        window = ('2026-08-27', '2026-11-24')
        with patch('app.hub_v5.settlements.report_today', return_value=today):
            plan = self.ar('POST', agent + '/settlements/prepare', json=credentials)
        self.assertEqual(plan.json(), {'windows': [{'start': window[0], 'end': window[1]}], 'next_batch': 0})
        rows = [
            [order, '订单', '2026/10/28', '2026/11/23', 'MYR', '10.20', '12'],
            [order, '订单', '2026/10/28', '2026/11/23', 'MYR', '0.80', '1'],
            [order, '订单', '2026/10/28', '2026/11/24', 'MYR', '-2.40', '-3'],
            ['adjustment', '平台赔付', '2026/10/28', '2026/11/24', 'MYR', '9.50', '0'],
        ]
        report = self.settlement_report(rows, window=window, shop_type='local')
        batch = self.ar('POST', agent + '/settlements/batches/0', data=credentials, files=report)
        self.assertEqual(batch.status_code, 200, batch.text)
        self.assertEqual((batch.json()['created'], batch.json()['ignored'], batch.json()['adjustment_totals']), (2, 1, {'MYR': '9.50'}))
        self.assertEqual(self.ar('POST', agent + '/settlements/batches/0', data=credentials, files=report).json(), batch.json())
        self.assertEqual(self.ar('POST', agent + '/report', json={**credentials, 'status': 'succeeded'}).status_code, 200)
        recent = self.request('POST', path + '/settlements/import', files=report)
        self.assertEqual((recent.json()['created'], recent.json()['unchanged']), (0, 2))
        data = self.request('GET', path + '/orders').json()
        self.assertEqual(data['report_sync']['status'], 'succeeded')
        self.assertEqual(data['settlement']['covered_through'], window[1])
        self.assertEqual(data['total'], 1)
        row = data['orders'][0]
        self.assertEqual(row['totals'], [{'currency': 'MYR', 'revenue': '10.000000', 'settlement': '8.600000'}])
        self.assertEqual([(line['settled_on'], line['statement_number'], line['skus']) for line in row['statements']],
                         [('2026-11-24', None, []), ('2026-11-23', None, [])])
        self.assertEqual(self.request('GET', path + '/settlements').json()['total'], 1)
        shop_type('cross_border')
        data = self.request('GET', path + '/orders').json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['orders'][0]['totals'], [])
        self.assertIsNone(data['settlement']['covered_through'])
        self.assertIsNone(data['report_sync'])
        self.assertEqual(self.request('POST', path + '/settlements/import', files=report).status_code, 422)

    def test_local_store_collection_claim_includes_report_follow_up(self):
        from app.hub_v5.schemas import COLLECTION_REPORTS_CAPABILITY

        with self.sessions() as db:
            db.get(MatrixEnvironment, self.env).shop_type = 'local'
            device = db.get(MatrixDevice, 1)
            device.capabilities = {'shop.collect': ['MY:local'], COLLECTION_REPORTS_CAPABILITY: ['MY:local']}
            db.commit()
        run, _ = self.make_run()
        item, credentials = self.claim(run)
        with self.sessions() as db:
            self.assertTrue(db.get(MatrixItem, item).result['collect_reports'])
        agent = f'/agent/items/{item}'
        bound = self.ar('POST', agent + '/environment-target', json={**credentials, 'seller_id': '1001'})
        self.assertEqual(bound.status_code, 200, bound.text)
        response = self.ar('POST', agent + '/settlements/prepare', json=credentials)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('请先保存店铺采集数据', response.text)

    def test_settlement_import_scopes_and_groups_orders(self):
        path = f'/hub-v5/environments/{self.env}/settlements'
        order, sku = '586833254278268411', '1736330631986513208'
        rows = [
            ['2025/12/09', 's1', 'MYR', '订单', order, sku, '10.20', '12'],
            ['2025/12/09', 's1', 'MYR', '订单', order, sku, '10.20', '12'],
            ['2026/01/30', 's2', 'MYR', '订单', order, sku, '-2.40', '-3'],
            ['2026/01/30', 's2', 'MYR', '调整', 'adjustment', None, '1', '0'],
        ]
        files = self.settlement_report(rows, second_sheet=True)
        choice = self.request('POST', path + '/import', files=files)
        self.assertEqual(choice.status_code, 409, choice.text)
        self.assertEqual(choice.json()['detail']['sheets'], ['订单详情', '另一张订单表'])
        imported = self.request('POST', path + '/import', files=files, data={'sheet_name': '订单详情'})
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual((imported.json()['created'], imported.json()['ignored']), (2, 1))
        again = self.request('POST', path + '/import', files=files, data={'sheet_name': '订单详情'})
        self.assertEqual(again.json()['unchanged'], 2)
        data = self.request('GET', path).json()
        self.assertIsNone(data['covered_through'])
        self.assertEqual(data['total'], 1)
        item = data['orders'][0]
        self.assertEqual((item['order_number'], item['latest_settled_on']), (order, '2026-01-30'))
        self.assertEqual(item['totals'][0]['settlement'], '18.000000')
        self.assertEqual([line['statement_number'] for line in item['statements']], ['s2', 's1'])
        self.assertEqual(item['statements'][1]['skus'][0]['sku_number'], sku)
        self.assertEqual(self.request('GET', path, uid=2).status_code, 404)
        self.sync(2, [{'container_code': 'env-1', 'name': '测试环境', 'site': 'MY'}])
        with self.sessions() as db:
            db.get(HubAgent, 2).user_id = 2
            db.commit()
        self.assertEqual(self.request('GET', path, uid=2).json()['total'], 0)

    def test_settlement_sync_windows_and_partial_progress(self):
        from app.hub_v5.schemas import SETTLEMENT_TASK
        today = date(2026, 11, 24)
        windows = [
            {'start': '2026-08-24', 'end': '2026-11-21'},
            {'start': '2026-11-22', 'end': '2026-11-24'},
        ]
        path = f'/hub-v5/environments/{self.env}/settlements'

        def start(key):
            return self.client.post(path + '/sync', json={'settlement_range':'incremental'}, headers={
                'Authorization': f'Bearer {self.tokens[1]}', 'Idempotency-Key': key,
            })

        self.assertFalse(self.request('GET', path).json()['sync_supported'])
        self.assertEqual(start('old-device').status_code, 422)
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, SETTLEMENT_TASK: ['MY']}
            db.add(MatrixSettlementSync(company_id=1, owner_id=1, environment_id=self.env,
                                        covered_from=date(2026, 8, 23), covered_through=date(2026, 11, 20)))
            db.commit()
        seed = self.settlement_report([['2026/08/30','seed','MYR','订单','old-order','sku','0','0']])
        self.assertEqual(self.request('POST', path + '/import', files=seed).status_code, 200)
        run = start('first-sync')
        self.assertEqual(run.status_code, 200, run.text)
        run_id = run.json()['run_id']
        self.assertEqual(start('duplicate-click').json()['run_id'], run_id)
        item, creds = self.claim(self.request('GET', f'/hub-v5/runs/{run_id}').json())
        agent_path = f'/agent/items/{item}/settlements'
        with patch('app.hub_v5.settlements.report_today', return_value=today):
            plan = self.ar('POST', agent_path + '/prepare', json=creds)
        self.assertEqual(plan.json(), {'windows': windows, 'next_batch': 0})
        self.assertEqual(self.ar('POST', f'/agent/items/{item}/report', json={**creds, 'status': 'succeeded'}).status_code, 409)
        first_file = self.settlement_report([['2026/11/21', 's1', 'MYR', '订单', 'old-order', 'sku', '2.50', '5']],
                                            window=('2026-08-24', '2026-11-21'))
        first = self.ar('POST', agent_path + '/batches/0', data=creds, files=first_file)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(self.ar('POST', agent_path + '/batches/0', data=creds, files=first_file).json(), first.json())
        rejected = self.ar('POST', agent_path + '/batches/1', data=creds, files=first_file)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        partial = self.request('GET', path).json()
        self.assertEqual(partial['covered_through'], '2026-11-21')
        self.assertIsNone(partial['synced_at'])
        self.assertEqual(partial['total'], 1)
        self.assertEqual(partial['latest_settled_on'], '2026-11-21')
        self.assertEqual(self.ar('POST', agent_path + '/prepare', json=creds).json(),
                         {'windows': windows, 'next_batch': 1})
        self.ar('POST', f'/agent/items/{item}/report', json={**creds, 'status': 'failed', 'message': '报表范围不符'})
        failed = self.request('GET', path).json()
        self.assertEqual(failed['sync']['status'], 'partial_success')
        self.assertEqual(failed['sync']['saved_batches'], 1)
        self.assertEqual(failed['sync']['error'], '报表范围不符')
        self.assertEqual(failed['total'], 1)
        retry = start('retry-sync')
        self.assertEqual(retry.status_code, 200, retry.text)
        item, creds = self.claim(self.request('GET', f"/hub-v5/runs/{retry.json()['run_id']}").json())
        agent_path = f'/agent/items/{item}/settlements'
        retry_window = {'start': '2026-11-15', 'end': '2026-11-24'}
        with patch('app.hub_v5.settlements.report_today', return_value=today):
            self.assertEqual(self.ar('POST', agent_path + '/prepare', json=creds).json()['windows'], [retry_window])
        retry_file = self.settlement_report([
            ['2026/11/24', 's2', 'MYR', '订单', 'old-order', 'sku', '-0.50', '0'],
        ], window=('2026-11-15', '2026-11-24'))
        saved = self.ar('POST', agent_path + '/batches/0', data=creds, files=retry_file)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual((saved.json()['created'], saved.json()['unchanged']), (1, 0))
        done = self.ar('POST', f'/agent/items/{item}/report', json={**creds, 'status': 'failed', 'message':'回执连接中断'})
        self.assertEqual(done.status_code, 200, done.text)
        result = self.request('GET', path).json()
        self.assertEqual(result['sync']['status'], 'succeeded')
        self.assertIsNone(result['sync']['error'])
        self.assertIsNotNone(result['synced_at'])
        self.assertEqual(result['covered_through'], '2026-11-24')
        self.assertEqual(result['orders'][0]['totals'][0]['settlement'], '2.000000')
        self.assertEqual(result['latest_settled_on'], '2026-11-24')

    def test_settlement_range_saved_and_frozen(self):
        operation = self.operation(collection_steps=['settlements'])
        self.assertEqual(operation['settlement_range'], 90)
        with self.sessions() as db:
            old = db.get(MatrixOperation, operation['id'])
            old.config = {key: value for key, value in old.config.items() if key != 'settlement_range'}
            db.commit()
        changed = self.request('PATCH', f"/hub-v5/operations/{operation['id']}", json={
            'name': '历史方案', 'tasks': ['shop.collect'], 'collection_steps': ['settlements'],
            'expected_revision': operation['revision']})
        self.assertEqual(changed.json()['settlement_range'], 'incremental')
        run = self.start_selected_collection(['settlements'], settlement_range=360)
        item, creds = self.claim(run)
        path = f'/agent/items/{item}/settlements/prepare'
        with patch('app.hub_v5.settlements.report_today', return_value=date(2026, 11, 24)):
            plan = self.ar('POST', path, json=creds).json()
        self.assertEqual(len(plan['windows']), 4)
        self.assertEqual(plan['windows'][-1]['end'], '2026-11-24')
        self.assertEqual(self.ar('POST', path, json=creds).json(), plan)

    def test_settlement_range_options(self):
        from app.hub_v5.settlements import bounds
        from app.hub_v5.schemas import SettlementSyncInput
        today = date(2026, 11, 24)
        self.assertEqual(SettlementSyncInput().settlement_range, 90)
        with self.assertRaises(ValueError):
            SettlementSyncInput(settlement_range=120)
        self.assertEqual(bounds(today, 'incremental'), bounds(today, 90))
        self.assertEqual(bounds(today, 'incremental', today), bounds(today, 7))
        for days in (30, 60, 90, 180, 360):
            windows = bounds(today, days, today)
            self.assertEqual(len(windows), (days + 89) // 90)
            cursor = today - timedelta(days=days - 1)
            for window in windows:
                self.assertEqual(window['start'], cursor.isoformat())
                end = date.fromisoformat(window['end'])
                self.assertTrue(0 <= (end - cursor).days < 90)
                cursor = end + timedelta(days=1)
            self.assertEqual(cursor, today + timedelta(days=1))

    def test_opportunities_match_skus_deduplicate_and_filter_shops(self):
        run, _ = self.make_run()
        item, creds = self.claim(run)
        shop = self.bind(item, creds)
        package = self.analysis_package()
        for i, product in enumerate(package['products']):
            for j, sku in enumerate(product['skus']):
                sku['external_id'] = str(10000 + 10*i + j)
        self.assertEqual(self.upload(item, creds, package)[1].status_code, 200)
        other = self.sync(2, [{'container_code':'second', 'name':'第二店','site':'MY'}])[0]
        with self.sessions() as db:
            db.get(MatrixEnvironment, other).shop_id = shop
            db.commit()
        for identity in (self.env, other):
            base = f'/hub-v5/environments/{identity}'
            self.add_shop_product_template(base, name='S0')
            data = ('Order ID,Created Time,Seller SKU,Quantity,Order Status,SKU ID\n'
                    '99,18/11/2026 12:00:00,S0-S,1,已完成,10000\n'
                    '100,25/11/2026 12:00:00,S0-S,2,已完成,10000\n'
                    '100,25/11/2026 12:00:00,S0-M,1,已完成,10001\n'
                    '101,26/11/2026 12:00:00,S0-M,4,已取消,10001\n'
                    '102,26/11/2026 12:00:00,S0-M,4,未付款,10001\n')
            self.assertEqual(self.request('POST', base+'/orders/import',files={'file':('data.csv',data.encode())}).status_code,200)
        path = '/hub-v5/orders/opportunities'
        params = dict(start='2026-11-25',end='2026-12-01')
        def get(ids):
            return self.request('POST',path,params=params,json=ids)
        self.assertEqual(get([]).status_code,422)
        self.assertEqual(get([self.env,999999]).status_code,404)
        one = get([self.env]).json()['products'][0]
        self.assertEqual((one['orders'],one['sales'],one['previous'],one['first']),(1,3,1,'2026-11-18'))
        result = get([self.env,other]).json()
        self.assertEqual(len(result['products']),1)
        row = result['products'][0]
        self.assertEqual((row['orders'],row['sales'],row['listed'],len(row['skus']),len(row['history'])),(2,6,2,4,2))
        template = next(t for t in result['templates'] if t['name']=='S0')
        self.assertEqual((template['orders'],template['sales'],template['active_sold']),(2,6,2))
        local = self.client.post(path, params=params, json=[self.env,other], headers={
            'Authorization':f'Bearer {self.tokens[1]}','X-Matrix-Install-UUID':str(UUID(int=1))})
        self.assertEqual(local.status_code,404)

    def test_opportunities_completed_days_and_partial_imports(self):
        base = f'/hub-v5/environments/{self.env}'
        data = 'Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
        for number, (day, code) in enumerate([(11,'A'),(12,'B'),(11,'E'),(12,'F')]*5 + [(11,'F')] + [(12,'A')]*4 + [(13,'C')]*8
                                             + [(12,'D'),(13,'D'),(13,'D')], 1):
            data += f'{number},{day}/11/2026 12:00:00,{code},1,已完成\n'
        self.assertEqual(self.request('POST', base+'/orders/import',files={'file':('data.csv',data.encode())}).status_code,200)
        def get(start):
            result = self.request('POST','/hub-v5/orders/opportunities',json=[self.env],
                                  params=dict(start=start,end='2026-11-13')).json()
            return {row['name']:row for row in result['products']}
        with patch.object(s,'utcnow',return_value=datetime(2026,11,13,3)):
            rows = get('2026-11-12')
            self.assertIn('潜力款',rows['D']['tags'])
            self.assertNotIn('潜力款',rows['C']['tags'])
            self.assertFalse(rows['A']['listings'])
            self.assertNotIn('订单下滑',rows['B']['tags'])
            shops = {self.env:dict(id=self.env,name='店',code='demo',shop_id=None,covered_through='2026-11-13',daily={})}
            with patch('app.hub_v5.orders.analysis_shops',return_value=shops):
                rows = get('2026-11-13')
            self.assertEqual((rows['C']['orders'],rows['C']['recent']),(8,0))
            self.assertNotIn('快速起量',rows['C']['tags'])
            self.assertEqual(rows['B']['orders'],0)
            self.assertNotIn('订单下滑',rows['B']['tags'])
            self.assertIn('订单下滑',rows['E']['tags'])
            self.assertIn('快速起量',rows['F']['tags'])
            self.assertEqual((rows['A']['baseline'],rows['A']['recent']),(5,4))

    def test_matrix_order_analysis(self):
        other = self.sync(2, [{'container_code':'second','name':'第二店','site':'MY'}])[0]
        data = ('Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
                '100,25/11/2026 00:00:00,A,7,已完成\n'
                '101,25/11/2026 10:00:00,B,3,已取消\n').encode()
        for identity in (self.env, other):
            response = self.request('POST', f'/hub-v5/environments/{identity}/orders/import', files={'file':('orders.csv', data)})
            self.assertEqual(response.status_code, 200, response.text)
        self.add_shop_product_template(f'/hub-v5/environments/{self.env}', name='A')
        path = '/hub-v5/orders/analysis'
        params = {'start':'2026-11-25', 'end':'2026-11-26'}
        result = self.request('GET', path, params=params).json()
        self.assertEqual(result['dates'], list(params.values()))
        self.assertEqual({row['id'] for row in result['shops']}, {self.env, other})
        for row in result['shops']:
            self.assertIsNone(row['covered_through'])
            if row['id'] == self.env:
                self.assertCountEqual(row['templates'], [
                    {'name':'A', 'effective':7, 'total':7}, {'name':None, 'effective':0, 'total':3}])
            else:
                self.assertEqual(row['templates'], [{'name':None, 'effective':7, 'total':10}])
            self.assertEqual(row['daily'], {'2026-11-25': {'orders':2, 'effective':1, 'sales':10,
                                                         'valid_sales':7, 'missing_items':0}})
        local = self.client.get(path, params=params, headers={'Authorization':f'Bearer {self.tokens[1]}',
                                                            'X-Matrix-Install-UUID':str(UUID(int=1))})
        self.assertEqual([row['id'] for row in local.json()['shops']], [self.env])
        self.assertEqual(self.request('GET', path, params={**params, 'end':'2026-11-24'}).status_code, 422)

    def test_order_trend_distinguishes_zero_from_unknown(self):
        path = f'/hub-v5/environments/{self.env}/orders'
        header = 'Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
        imported = (header + '100,25/11/2026 00:00:00,A,7,已完成\n').encode()
        self.assertEqual(self.request('POST', path + '/import', files={'file': ('orders.csv', imported)}).status_code, 200)

        def daily_counts(now=datetime(2026, 12, 5, 18)):
            with patch.object(s, 'utcnow', return_value=now):
                response = self.request('GET', path + '/trend', params={'order_number': 'not-a-filter-for-the-chart'})
            self.assertEqual(response.status_code, 200, response.text)
            daily = response.json()['daily']
            self.assertEqual(len(daily), 30)
            today = (now + timedelta(hours=8)).date()
            self.assertEqual((daily[0]['date'], daily[-1]['date']), ((today - timedelta(days=29)).isoformat(), today.isoformat()))
            return {row['date']: row['count'] for row in daily}

        before_sync = daily_counts()
        self.assertEqual(before_sync['2026-11-25'], 1)
        self.assertIsNone(before_sync['2026-11-26'])
        self.assertIsNone(before_sync['2026-12-03'])

        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, 'shop.orders.collect': ['MY']}
            db.commit()
        run = self.client.post(path + '/sync', json={}, headers={
            'Authorization': f'Bearer {self.tokens[1]}', 'Idempotency-Key': 'orders-trend-coverage',
        })
        self.assertEqual(run.status_code, 200, run.text)
        item, creds = self.claim(self.request('GET', f"/hub-v5/runs/{run.json()['run_id']}").json())
        with self.sessions() as db:
            event = s.event(db, db.get(MatrixItem, item), "progress", {"stage": "exporting_orders"})
            event.created_at = datetime(2026, 12, 5, 15, 59)
            db.commit()
        report = (header + '101,01/12/2026 06:00:00,A,1,已完成\n'
                  '102,04/12/2026 12:00:00,A,2,已取消\n'
                  '102,04/12/2026 12:00:00,B,3,已取消\n').encode()
        saved = self.ar('POST', f'/agent/items/{item}/orders/report', data=creds, files={'file': ('orders.csv', report)})
        self.assertEqual(saved.status_code, 200, saved.text)
        daily = daily_counts()
        analysis = self.request("GET", "/hub-v5/orders/analysis", params={"start":"2026-12-04", "end":"2026-12-06"}).json()
        self.assertEqual(analysis["shops"][0]["covered_through"], "2026-12-05")
        self.assertEqual(daily['2026-11-30'], 0)
        self.assertEqual([daily[f'2026-12-{day:02d}'] for day in range(1, 7)], [1, 0, 0, 1, 0, None])
        with patch.object(s, 'utcnow', return_value=datetime(2026, 12, 5, 18)):
            custom = self.request('GET', path + '/trend', params={'start':'2026-12-04', 'end':'2026-12-06'}).json()
        self.assertEqual(custom['daily'], [{'date':'2026-12-04', 'count':1}, {'date':'2026-12-05', 'count':0},
                                          {'date':'2026-12-06', 'count':None}])
        self.assertEqual(len(custom['overview']), 30)
        self.assertEqual(custom['overview'][-1], {'date':'2026-12-06', 'count':None})
        self.assertEqual(custom['selected_summary']['orders']['missing_days'], 1)
        with self.sessions() as db:
            stored = db.get(MatrixItem, item)
            receipt = dict(stored.result['order_sync'])
            self.assertEqual(receipt.pop('snapshot_at'), '2026-12-05T15:59:00+00:00')
            receipt.update(synced_at='2026-12-06T08:43:48+00:00', covered_from='2026-12-02', covered_through='2026-12-05')
            stored.result = {**stored.result, 'order_sync': receipt}
            db.commit()
        legacy = daily_counts(datetime(2026, 12, 6, 16))
        self.assertEqual(legacy['2026-11-30'], 0)
        self.assertEqual(legacy['2026-12-06'], 0)
        self.assertIsNone(legacy['2026-12-07'])
        self.assertEqual(self.request('GET', path + '/trend', uid=2).status_code, 404)

    def test_order_trend_custom_range_includes_dates_outside_recent_overview(self):
        path = f'/hub-v5/environments/{self.env}/orders'
        data = ('Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
                '301,01/10/2026 00:00:00,A,7,已完成\n'
                '302,01/10/2026 23:59:59,B,3,已完成\n'
                '303,02/10/2026 00:00:00,B,1,已完成\n'
                '304,10/12/2026 00:00:00,A,1,已完成\n').encode()
        self.assertEqual(self.request('POST', path + '/import', files={'file':('orders.csv', data)}).status_code, 200)
        with patch.object(s, 'utcnow', return_value=datetime(2026, 12, 9, 18)):
            scoped = self.request('GET', path + '/trend', params={'start':'2026-10-01', 'end':'2026-10-01'})
            default = self.request('GET', path + '/trend').json()
            year = self.request('GET', path + '/trend', params={'start':'2025-12-11', 'end':'2026-12-10'})
            for params in ({'start':'2026-10-01'}, {'end':'2026-10-01'},
                           {'start':'2026-10-02', 'end':'2026-10-01'}, {'start':'2025-12-10', 'end':'2026-12-10'}):
                self.assertEqual(self.request('GET', path + '/trend', params=params).status_code, 422, params)
        self.assertEqual(scoped.status_code, 200, scoped.text)
        self.assertEqual(scoped.json()['daily'], [{'date':'2026-10-01', 'count':2}])
        self.assertEqual(scoped.json()['overview'], default['daily'])
        self.assertEqual(default['daily'][-1], {'date':'2026-12-10', 'count':1})
        self.assertEqual(year.status_code, 200, year.text)
        self.assertEqual(len(year.json()['daily']), 365)

    def test_order_trend_summarizes_effective_orders_and_sales_by_current_template(self):
        path = f'/hub-v5/environments/{self.env}/orders'
        template = self.add_shop_product_template(path.removesuffix('/orders'), name='M05L')
        data = ('Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
                '801,10/12/2026 02:00:00,M05L-A,3,待发货\n'
                '801,10/12/2026 02:00:00,OTHER,2,待发货\n'
                '802,10/12/2026 03:00:00,M05L-B,4,已取消\n'
                '803,10/12/2026 04:00:00,M05L-C,5,AWAITING_PAYMENT\n'
                '804,01/12/2026 08:00:00,,6,Completed\n'
                '805,14/08/2026 08:00:00,M05L-A,8,Completed\n').encode()
        self.assertEqual(self.request('POST', path + '/import', files={'file':('orders.csv', data)}).status_code, 200)
        order = self.request('GET', path, params={'order_number':'801'}).json()['orders'][0]
        changed = self.request('PATCH', path + '/sku-templates', json={'template_id':'unclassified', 'skus':[
            {'order_id':order['id'], 'seller_sku':'M05L-A'}]})
        self.assertEqual(changed.status_code, 200, changed.text)
        with patch.object(s, 'utcnow', return_value=datetime(2026, 12, 9, 18)):
            response = self.request('GET', path + '/trend', params={'start':'2026-10-01', 'end':'2026-10-01'})
            range_only = self.request('GET', path + '/trend', params={
                'start':'2026-12-01', 'end':'2026-12-10', 'include_summary':False,
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(range_only.status_code, 200, range_only.text)
        analysis = self.request('GET', '/hub-v5/orders/analysis', params={'start':'2026-12-01', 'end':'2026-12-10'}).json()
        self.assertCountEqual(analysis['shops'][0]['templates'], [
            {'name':None, 'effective':11, 'total':11}, {'name':'M05L', 'effective':0, 'total':9}])
        range_result = range_only.json()
        self.assertNotIn('summary', range_result)
        self.assertEqual(range_result['selected_summary'], {
            'key':'selected', 'start':'2026-12-01', 'end':'2026-12-10',
            'orders':{'effective':2, 'total':4, 'missing_days':8},
            'sales':{'effective':11, 'total':20, 'missing_days':8, 'templates':[
                {'id':None, 'name':'未归类', 'effective':11, 'total':11},
                {'id':template, 'name':'M05L', 'effective':0, 'total':9},
            ]},
        })
        result = response.json()
        self.assertEqual(result['daily'], [{'date':'2026-10-01', 'count':None}])
        self.assertEqual(result['selected_summary']['sales'], {'effective':None, 'total':None, 'missing_days':1, 'templates':[]})
        today, yesterday, week, month, history = result['summary']
        self.assertEqual(today['orders'], {'effective':1, 'total':3, 'missing_days':0})
        self.assertEqual(today['sales'], {'effective':5, 'total':14, 'missing_days':0, 'templates':[
            {'id':template, 'name':'M05L', 'effective':0, 'total':9}, {'id':None, 'name':'未归类', 'effective':5, 'total':5}]})
        self.assertEqual(yesterday['sales'], {'effective':None, 'total':None, 'missing_days':1, 'templates':[]})
        self.assertEqual(week['orders'], {'effective':1, 'total':3, 'missing_days':6})
        self.assertEqual(month['orders'], {'effective':2, 'total':4, 'missing_days':28})
        self.assertEqual(month['sales']['templates'][0], {'id':None, 'name':'未归类', 'effective':11, 'total':11})
        self.assertEqual((history['key'], history['start'], history['end']), ('history', '2026-08-14', '2026-12-10'))
        self.assertEqual(history['orders'], {'effective':3, 'total':5, 'missing_days':0})
        self.assertEqual(history['sales'], {'effective':19, 'total':28, 'missing_days':0, 'templates':[
            {'id':None, 'name':'未归类', 'effective':19, 'total':19}, {'id':template, 'name':'M05L', 'effective':0, 'total':9}]})

    def test_order_trend_fills_zero_for_an_empty_full_report(self):
        path = f'/hub-v5/environments/{self.env}/orders'
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, 'shop.orders.collect': ['MY']}
            db.commit()
        run = self.client.post(path + '/sync', json={}, headers={
            'Authorization': f'Bearer {self.tokens[1]}', 'Idempotency-Key': 'empty-orders-trend',
        })
        self.assertEqual(run.status_code, 200, run.text)
        item, creds = self.claim(self.request('GET', f"/hub-v5/runs/{run.json()['run_id']}").json())
        data = b'Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
        saved = self.ar('POST', f'/agent/items/{item}/orders/report', data=creds, files={'file': ('orders.csv', data)})
        self.assertEqual(saved.status_code, 200, saved.text)
        with self.sessions() as db:
            synced_at = datetime.fromisoformat(db.get(MatrixItem, item).result['order_sync']['synced_at']).replace(tzinfo=None)
        with patch.object(s, 'utcnow', return_value=synced_at):
            response = self.request('GET', path + '/trend')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([row['count'] for row in response.json()['daily']], [0] * 30)

    def test_order_export_joins_settlements_and_keeps_unsettled_orders(self):
        from app.hub_v5.schemas import ORDERS_TASK
        scope = f'/hub-v5/environments/{self.env}'
        linked, pending = '586833254278268411', '587326759309116688'
        report = self.settlement_report([['2026/11/05', 's1', 'MYR', '订单', linked, 'sku1', '21.91', '39.99']])
        self.assertEqual(self.request('POST', scope + '/settlements/import', files=report).status_code, 200)
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, ORDERS_TASK: ['MY']}
            db.commit()
        run = self.client.post(scope + '/orders/sync', json={}, headers={
            'Authorization': f'Bearer {self.tokens[1]}', 'Idempotency-Key': 'orders-linked-test',
        })
        self.assertEqual(run.status_code, 200, run.text)
        item, creds = self.claim(self.request('GET', f"/hub-v5/runs/{run.json()['run_id']}").json())
        data = ('Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
                f'{linked}\t,28/10/2026 19:52:56\t,A-M,2,已完成\n'
                f'{linked},28/10/2026 19:52:56,B-L,1,已完成\n'
                f'{pending},22/11/2026 01:00:00,X-M,1,待发货\n').encode()
        agent_path = f'/agent/items/{item}/orders/report'
        response = self.ar('POST', agent_path, data=creds, files={'file': ('orders.csv', data)})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {'created':1, 'updated':1, 'unchanged':0})
        self.assertEqual(self.ar('POST', agent_path, data=creds, files={'file': ('orders.csv', data)}).json(), response.json())
        self.assertEqual(self.ar('POST', f'/agent/items/{item}/report', json={**creds, 'status':'succeeded'}).status_code, 200)
        result = self.request('GET', scope + '/orders').json()
        self.assertEqual(result['total'], 2)
        first, second = result['orders']
        self.assertEqual((first['order_number'], first['totals'], first['order_status']), (pending, [], '待发货'))
        self.assertEqual(second['created_at'], '2026-10-28T19:52:56+08:00')
        self.assertEqual(second['items'], [{'seller_sku':'A-M','quantity':2}, {'seller_sku':'B-L','quantity':1}])
        self.assertEqual(second['totals'][0]['settlement'], '21.910000')
        self.assertEqual(second['statements'][0]['statement_number'], 's1')
        self.assertEqual(self.request('GET', scope + '/orders', params={'start':'2026-10-28','end':'2026-10-28'}).json()['total'], 1)
        filtered = self.request('GET', scope + '/orders', params={
            'order_number':f' {linked} ', 'start':'2026-10-28', 'end':'2026-11-22', 'page_size':1,
        }).json()
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(filtered['orders'][0]['order_number'], linked)
        for filters in ({'order_number':linked[:-1]}, {'order_number':linked,'start':'2026-11-22'}):
            self.assertEqual(self.request('GET', scope + '/orders', params=filters).json()['total'], 0)
        options = self.request('GET', scope + '/orders/statuses')
        self.assertEqual(options.status_code, 200, options.text)
        self.assertCountEqual(options.json()['statuses'], ['待发货', '已完成'])
        orders_url = scope + '/orders'
        statuses = {'order_statuses':['待发货', '已完成']}
        second_page = self.request('GET', orders_url, params={**statuses, 'page_size':1, 'page':2}).json()
        self.assertEqual(second_page['total'], 2)
        self.assertEqual([row['order_number'] for row in second_page['orders']], [linked])
        pending_only = self.request('GET', orders_url, params={'order_statuses':['待发货', '已取消']}).json()
        self.assertEqual([row['order_number'] for row in pending_only['orders']], [pending])
        self.assertEqual(self.request('GET', orders_url, params={
            **statuses, 'order_number':linked, 'start':'2026-11-22',
        }).json()['total'], 0)
        self.assertEqual(self.request('GET', orders_url, params={'order_statuses':'完成'}).json()['total'], 0)
        self.assertEqual(self.request('GET', scope + '/settlements').json()['total'], 1)

    def import_template_orders(self, path, *items):
        rows = ["Order ID,Created Time,Seller SKU,Quantity,Order Status,SKU ID"]
        rows.extend(f"{number},01/10/2026 09:30:00,{sku},1,Completed,{index}"
                    for index, (number, sku) in enumerate(items, 1))
        response = self.request('POST', path + '/orders/import', files={'file':('orders.csv', '\n'.join(rows).encode())})
        self.assertEqual(response.status_code, 200, response.text)

    def add_shop_product_template(self, path, **payload):
        response = self.request('POST', path + '/shop-settings/templates', json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertTrue(response.json()['auto_match'])
        return response.json()['id']

    def shop_template_automation(self, path, template_id, enabled):
        url = f'{path}/shop-settings/templates/{template_id}/automation'
        preview = self.request('POST', url + '/preview', json={'enabled':enabled})
        self.assertEqual(preview.status_code, 200, preview.text)
        confirm = self.request('POST', url + '/confirm', json={'enabled':enabled, 'version':preview.json()['version']})
        self.assertEqual(confirm.status_code, 200, confirm.text)
        return preview.json()

    def test_shop_product_templates_snapshot_and_order_scope(self):
        path = f'/hub-v5/environments/{self.env}'
        settings = path + '/shop-settings'
        with self.sessions.begin() as db:
            db.get(ProductTemplate, 1).name = 'M05L'
            db.add(ProductTemplate(id=10, company_id=1, name='M05L-PRIVATE', supply_public=False))
            db.add(ProductTemplate(id=11, company_id=2, name='M05L-FOREIGN', supply_public=True))
        initial = self.request('GET', settings).json()
        self.assertEqual(initial['status'], 'ready')
        supplied = initial['templates'][0]['id']
        self.assertEqual(initial['templates'], [{'id':supplied, 'name':'M05L', 'auto_match':True}])
        self.assertEqual(self.request('GET', settings + '/supply-templates', params={'q':'m05l'}).json(),
                         {'templates':[{'id':1, 'name':'M05L'}]})
        for unavailable in (10, 11):
            self.assertEqual(self.request('POST', settings + '/templates', json={'supply_template_id':unavailable}).status_code, 404)
        self.import_template_orders(path, ('101', 'M05L-RED'), ('101', 'Y1-BLUE'), ('102', 'Y1-BLUE'), ('103', 'm05l-LOWER'))
        manual = self.add_shop_product_template(path, name=' Y1 ')
        duplicate = self.request('POST', settings + '/templates', json={'name':'Y1'})
        self.assertEqual(duplicate.status_code, 409)

        for update in ('rename', 'unpublish', 'delete'):
            with self.sessions.begin() as db:
                source = db.get(ProductTemplate, 1)
                if update == 'rename':
                    source.name = '货盘新名称'
                elif update == 'unpublish':
                    source.supply_public = False
                else:
                    db.delete(source)
            orders = {row['order_number']: row for row in self.request('GET', path + '/orders').json()['orders']}
            self.assertEqual(orders['101']['items'][0]['template'], {'id':supplied, 'name':'M05L', 'source':'automatic'})
            self.assertEqual([row['name'] for row in self.request('GET', settings).json()['templates']], ['M05L', 'Y1'])
        self.assertIsNone(orders['103']['items'][0].get('template'))

        url = path + '/orders/sku-templates'
        selection = [{'order_id':orders['101']['id'], 'seller_sku':'Y1-BLUE'},
                     {'order_id':orders['102']['id'], 'seller_sku':'Y1-BLUE'}]
        invalid = self.request('PATCH', url, json={'template_id':supplied, 'skus':[
            *selection, {'order_id':orders['101']['id'], 'seller_sku':'not-in-order'}]})
        self.assertEqual(invalid.status_code, 409)
        self.assertEqual(self.request('PATCH', url, json={'template_id':supplied, 'skus':selection}).json(), {'changed':1})
        self.import_template_orders(path, ('104', 'Y1-BLUE'))
        orders = self.request('GET', path + '/orders').json()['orders']
        self.assertEqual([item['template']['id'] for order in orders for item in order['items']
                          if item['seller_sku'] == 'Y1-BLUE'], [supplied]*3)
        self.assertEqual(self.request('PATCH', url, json={'template_id':None, 'skus':selection}).json(), {'changed':1})
        orders = self.request('GET', path + '/orders').json()['orders']
        self.assertEqual([item['template'] for order in orders for item in order['items'] if item['seller_sku'] == 'Y1-BLUE'],
                         [{'id':manual, 'name':'Y1', 'source':'automatic'}]*3)

        self.assertEqual(self.request('GET', settings, uid=2).status_code, 404)
        with self.sessions.begin() as db:
            db.add(MatrixCompany(company_id=2, enabled=True))
            db.add(HubAgent(id=9, company_id=1, user_id=2, name='其他成员设备', platform='macos', token_hash='9'*64, is_active=True))
            db.add(MatrixAccess(agent_id=9, environment_id=self.env, available=True))
        self.assertEqual(self.request('GET', settings, uid=5).status_code, 404)
        self.assertEqual(self.request('GET', settings, uid=2).json()['templates'], [])
        self.assertEqual(self.request('PATCH', url, uid=2, json={'template_id':supplied, 'skus':selection}).status_code, 404)
        with self.sessions.begin() as db:
            db.get(MatrixEnvironment, self.env).shop_type = 'local'
        self.assertEqual(self.request('GET', settings).json()['templates'], [])
        self.assertEqual(self.request('PATCH', url, json={'template_id':None, 'skus':selection}).status_code, 409)

    def test_public_shop_templates_import_on_orders_and_preserve_existing_switches(self):
        path = f'/hub-v5/environments/{self.env}'
        existing = self.add_shop_product_template(path, name='M05L')
        self.shop_template_automation(path, existing, False)
        self.import_template_orders(path, ('101', 'M05L-RED'), ('102', 'Y1-BLUE'), ('103', 'NEW-S'))
        with self.sessions.begin() as db:
            db.get(ProductTemplate, 1).name = 'M05L'
            db.add(ProductTemplate(id=10, company_id=1, name='Y1', supply_public=True))
        analysis = self.request('GET', '/hub-v5/orders/analysis', params={'start':'2026-10-01', 'end':'2026-10-01'}).json()
        self.assertEqual({row['name']: row['total'] for row in analysis['shops'][0]['templates']}, {None:2, 'Y1':1})
        with self.sessions() as db:
            self.assertIsNone(db.scalar(select(MatrixShopProductTemplate).where(MatrixShopProductTemplate.name == 'Y1')))
        orders = self.request('GET', path + '/orders').json()['orders']
        assignments = {row['order_number']: row['items'][0].get('template') for row in orders}
        self.assertIsNone(assignments['101'])
        self.assertEqual(assignments['102']['name'], 'Y1')
        self.assertIsNone(assignments['103'])

        with self.sessions.begin() as db:
            db.get(ProductTemplate, 1).name = 'M05L-RED'
            db.add(ProductTemplate(id=11, company_id=1, name='NEW', supply_public=True))
        report = self.request('GET', path + '/orders/trend', params={'start':'2026-10-01', 'end':'2026-10-01'})
        self.assertEqual(report.status_code, 200, report.text)
        self.assertEqual({row['name']: row['total'] for row in report.json()['selected_summary']['sales']['templates']},
                         {'未归类':1, 'Y1':1, 'NEW':1})
        templates = self.request('GET', path + '/shop-settings').json()['templates']
        self.assertEqual(templates[0], {'id':existing, 'name':'M05L', 'auto_match':False})
        self.assertEqual([(row['name'], row['auto_match']) for row in templates],
                         [('M05L', False), ('Y1', True), ('NEW', True)])
        self.assertEqual(self.request('GET', path + '/shop-settings').json()['templates'], templates)

    def test_shop_product_template_automation_previews_longest_name_and_keeps_fixed(self):
        path = f'/hub-v5/environments/{self.env}'
        shorter = self.add_shop_product_template(path, name='M05L')
        longer = self.add_shop_product_template(path, name='M05L-PRO')
        self.shop_template_automation(path, longer, False)
        self.import_template_orders(path, ('201', 'M05L-S'), ('201', 'M05L-PRO-M'), ('202', 'M05L-PRO-S'), ('203', 'M05L-PRO-FIX'))
        orders = {row['order_number']:row for row in self.request('GET', path + '/orders').json()['orders']}
        select_fixed = [{'order_id':orders['203']['id'], 'seller_sku':'M05L-PRO-FIX'}]
        response = self.request('PATCH', path + '/orders/sku-templates', json={'template_id':shorter, 'skus':select_fixed})
        self.assertEqual(response.status_code, 200, response.text)

        preview = self.shop_template_automation(path, longer, True)
        self.assertEqual(preview['counts'], {'changed':2, 'retained':1})
        self.assertEqual({row['seller_sku']:row['reason'] for row in preview['rows']},
                         {'M05L-PRO-FIX':'fixed', 'M05L-PRO-M':None, 'M05L-PRO-S':None})
        preview = self.shop_template_automation(path, shorter, False)
        self.assertEqual(preview['counts'], {'removed':1, 'retained':3})
        self.assertEqual({row['seller_sku']:row['reason'] for row in preview['rows']},
                         {'M05L-PRO-FIX':'fixed', 'M05L-PRO-M':'longer_name', 'M05L-PRO-S':'longer_name', 'M05L-S':None})
        preview = self.shop_template_automation(path, shorter, True)
        self.assertEqual(preview['counts'], {'added':1, 'retained':3})

    def test_smart_match_confirms_only_currently_unclassified_skus(self):
        path = f'/hub-v5/environments/{self.env}'
        shorter = self.add_shop_product_template(path, name='M0')
        longer = self.add_shop_product_template(path, name='M05L')
        self.add_shop_product_template(path, name='M05L-AUTO')
        self.shop_template_automation(path, shorter, False)
        self.shop_template_automation(path, longer, False)
        self.import_template_orders(path, ('301', 'M05L-RED'), ('302', 'M05L-RED'), ('302', 'M05L-AUTO-XL'),
                                    ('302', ''), ('303', 'M05L-FIXED'), ('304', 'm05l-M'))
        orders = {row['order_number']:row for row in self.request('GET', path + '/orders').json()['orders']}
        response = self.request('PATCH', path + '/orders/sku-templates', json={'template_id':shorter, 'skus':[
            {'order_id':orders['303']['id'], 'seller_sku':'M05L-FIXED'}]})
        self.assertEqual(response.status_code, 200, response.text)
        smart = path + '/shop-settings/smart-match'
        preview = self.request('POST', smart + '/preview').json()
        self.assertEqual(preview['counts'], {'added':1, 'unmatched':1})
        self.assertEqual(preview['rows'][0]['after']['id'], longer)
        self.assertNotIn('template', orders['301']['items'][0])
        self.import_template_orders(path, ('305', 'M05L-YELLOW'))
        self.assertEqual(self.request('POST', smart + '/confirm', json={'version':preview['version']}).status_code, 409)
        updated = self.request('POST', smart + '/preview').json()
        saved = self.request('POST', smart + '/confirm', json={'version':updated['version']})
        self.assertEqual(saved.json(), {'saved':2})
        self.assertEqual(self.request('POST', smart + '/preview').json()['counts'], {'added':0, 'unmatched':1})
        self.shop_template_automation(path, shorter, True)
        orders = {row['order_number']:row for row in self.request('GET', path + '/orders').json()['orders']}
        self.assertEqual(orders['305']['items'][0]['template'], {'id':longer, 'name':'M05L', 'source':'fixed'})

    def test_manually_unclassified_skus_stay_unclassified_until_reassigned(self):
        path = f'/hub-v5/environments/{self.env}'
        orders_url = path + '/orders'
        self.import_template_orders(path, ('371', 'M05L-RED'), ('372', 'M05L-BLUE'), ('373', 'M05L-GREEN'))
        rows = {row['order_number']:row for row in self.request('GET', orders_url).json()['orders']}
        red = {'order_id':rows['371']['id'], 'seller_sku':'M05L-RED'}
        blue = {'order_id':rows['372']['id'], 'seller_sku':'M05L-BLUE'}

        def assign(template, *skus):
            response = self.request('PATCH', orders_url + '/sku-templates', json={'template_id':template, 'skus':skus})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['changed']

        self.assertEqual(assign('unclassified', red), 1)
        matching = self.add_shop_product_template(path, name='M05L')
        other = self.add_shop_product_template(path, name='Y1')
        self.assertEqual(assign(other, blue), 1)
        self.assertEqual(assign('unclassified', red, blue), 1)
        self.assertEqual(assign('unclassified', red, blue), 0)
        self.import_template_orders(path, ('374', 'M05L-RED'))

        def unclassified_orders():
            filtered = self.request('GET', orders_url, params={'product_template':'unclassified'}).json()
            self.assertTrue(all(not item.get('template') for row in filtered['orders'] for item in row['items']))
            return {row['order_number'] for row in filtered['orders']}

        self.assertEqual(unclassified_orders(), {'371','372','374'})
        preview = self.shop_template_automation(path, matching, False)
        self.assertEqual({row['seller_sku']:row['reason'] for row in preview['rows']},
                         {'M05L-BLUE':'unclassified', 'M05L-GREEN':None, 'M05L-RED':'unclassified'})
        smart = self.request('POST', path + '/shop-settings/smart-match/preview').json()
        self.assertEqual(smart['counts'], {'added':1, 'unmatched':0})
        self.assertEqual([row['seller_sku'] for row in smart['rows']], ['M05L-GREEN'])
        self.shop_template_automation(path, matching, True)
        self.assertEqual(assign(other, red), 1)
        self.assertEqual(unclassified_orders(), {'372'})

    def test_order_product_template_filter_matches_effective_skus_before_pagination(self):
        path = f'/hub-v5/environments/{self.env}'
        shorter = self.add_shop_product_template(path, name='M05L')
        longer = self.add_shop_product_template(path, name='M05L-PRO')
        other = self.add_shop_product_template(path, name='Y1')
        self.import_template_orders(path, ('401', 'M05L-S'), ('402', 'M05L-PRO-X'), ('402', 'Y1-M'),
                                    ('403', 'M05L-PRO-Y'), ('404', ''), ('405', 'OTHER'), ('406', 'm05l-lower'),
                                    ('407', 'M05L-XL'))
        with self.sessions.begin() as db:
            order = db.scalar(select(MatrixSettlementOrder).where(MatrixSettlementOrder.order_number == '401'))
            db.add(MatrixSettlementLine(order_id=order.id, statement_number='stat1', sku_number='11', settled_on=date(2026, 10, 3),
                                        currency='MYR', revenue=4, settlement=4, source_details=[]))
        order = self.request('GET', path + '/orders', params={'order_number':'403'}).json()['orders'][0]
        assigned = self.request('PATCH', path + '/orders/sku-templates', json={'template_id':shorter, 'skus':[
            {'order_id':order['id'], 'seller_sku':'M05L-PRO-Y'}]})
        self.assertEqual(assigned.status_code, 200, assigned.text)

        def search(template, **filters):
            response = self.request('GET', path + '/orders', params={'product_template':template, **filters})
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            return data['total'], [row['order_number'] for row in data['orders']]

        self.assertEqual(search(shorter, page_size=2), (3, ['401', '407']))
        self.assertEqual(search(shorter, page_size=2, page=2), (3, ['403']))
        self.assertEqual(search(longer), (1, ['402']))
        self.assertEqual(search(longer, seller_sku_prefix='Y1'), (0, []))
        self.assertEqual(search(other, seller_sku_prefix='M05L-PRO'), (0, []))
        self.assertEqual(search(other, seller_sku_prefix='Y1'), (1, ['402']))
        self.assertEqual(search(shorter, settlement_status='settled'), (1, ['401']))
        self.assertEqual(search(shorter, start='2026-10-02'), (0, []))
        self.assertEqual(search('unclassified'), (2, ['406', '405']))
        self.assertEqual(search(99_999), (0, []))
        self.shop_template_automation(path, shorter, False)
        self.assertEqual(search(shorter), (1, ['403']))
        self.assertEqual(search('unclassified'), (4, ['401', '407', '406', '405']))

    def test_order_settlement_status_and_seller_sku_prefix_filters(self):
        path = f'/hub-v5/environments/{self.env}'
        data = ('Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
                '10001,22/11/2026 01:00:00,OTHER,1,已发货\n'
                '10001,22/11/2026 01:00:00,AB%_红-M,1,已发货\n'
                '10002,23/11/2026 01:00:00,AB12-L,1,已取消\n'
                '10003,24/11/2026 01:00:00,XAB%_红-L,1,已发货\n')
        reports = {
            'cross_border': [['2026/11/25', 's1', 'MYR', '订单', number, 'sku', amount, amount]
                             for number, amount in [('10001', '35.99'), ('10002', '0')]],
            'local': [[number, '订单', '2026/11/22', '2026/11/25', 'MYR', amount, amount]
                      for number, amount in [('10001', '35.99'), ('10002', '0')]],
        }

        def search(**filters):
            response = self.request('GET', path + '/orders', params=filters)
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            return result['total'], [row['order_number'] for row in result['orders']]

        for shop_type, rows in reports.items():
            with self.subTest(shop_type=shop_type):
                with self.sessions() as db:
                    db.get(MatrixEnvironment, self.env).shop_type = shop_type
                    db.commit()
                response = self.request('POST', path + '/orders/import', files={'file': ('orders.csv', data.encode())})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(search(settlement_status='no_record')[0], 3)
                response = self.request('POST', path + '/settlements/import', files=self.settlement_report(rows, shop_type=shop_type))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(search(), (3, ['10003', '10002', '10001']))
                self.assertEqual(search(settlement_status='settled', page_size=1), (2, ['10002']))
                self.assertEqual(search(settlement_status='settled', page_size=1, page=2), (2, ['10001']))
                self.assertEqual(search(settlement_status='no_record'), (1, ['10003']))
                self.assertEqual(search(seller_sku_prefix=' AB%_红 '), (1, ['10001']))
                self.assertEqual(search(seller_sku_prefix='ab12'), (0, []))
                self.assertEqual(search(seller_sku_prefix='红-M'), (0, []))
                self.assertEqual(search(seller_sku_prefix='AB', settlement_status='settled', order_statuses=['已发货'],
                                        start='2026-11-22', end='2026-11-22'), (1, ['10001']))
        self.assertEqual(self.request('GET', path + '/orders', params={'settlement_status': 'invalid'}).status_code, 422)

    def test_combined_report_sync_requires_orders_and_preserves_partial_results(self):
        from app.hub_v5.schemas import REPORTS_TASK
        path = f'/hub-v5/environments/{self.env}/orders'
        number = '586833254278268411'
        data = (f'Buyer Name,Order Status,Quantity,Seller SKU,Created Time,Order ID\n'
                f'Ignored,已完成,2,A-M,28/10/2026 19:52:56,{number}\n').encode()
        files = {'file': ('orders.csv', data)}
        self.assertEqual(self.request('POST', path + '/import', files=files).json(), {'created':1,'updated':0,'unchanged':0})
        self.assertEqual(self.request('POST', path + '/import', files=files).json()['unchanged'], 1)
        self.assertEqual(self.request('GET', path, params={'page_size':501}).status_code, 422)
        self.assertFalse(self.request('GET', path, params={'page_size':500}).json()['report_sync_supported'])
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, REPORTS_TASK: ['MY']}
            db.commit()

        def enqueue(key):
            response = self.client.post(path + '/sync-all', json={}, headers={
                'Authorization': f'Bearer {self.tokens[1]}', 'Idempotency-Key': key,
            })
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['run_id']

        first = enqueue('combined-report-01')
        self.assertEqual(enqueue('combined-report-02'), first)
        item, creds = self.claim(self.request('GET', f'/hub-v5/runs/{first}').json())
        agent_path = f'/agent/items/{item}'
        self.assertEqual(self.ar('POST', agent_path + '/settlements/prepare', json=creds).status_code, 409)
        self.assertEqual(self.ar('POST', agent_path + '/report', json={**creds, 'status':'succeeded'}).status_code, 409)
        self.assertEqual(self.ar('POST', agent_path + '/orders/report', data=creds, files=files).status_code, 200)
        self.assertEqual(self.ar('POST', agent_path + '/report', json={**creds, 'status':'failed', 'message':'导出失败'}).status_code, 200)
        result = self.request('GET', path).json()
        self.assertTrue(result['report_sync_supported'])
        self.assertTrue(result['report_sync']['orders_saved'])
        self.assertEqual(result['report_sync']['status'], 'partial_success')
        self.assertEqual(result['report_sync']['error'], '导出失败')
        self.assertIsNotNone(result['synced_at'])

        second = enqueue('combined-report-03')
        item, creds = self.claim(self.request('GET', f'/hub-v5/runs/{second}').json())
        agent_path = f'/agent/items/{item}'
        self.assertEqual(self.ar('POST', agent_path + '/orders/report', data=creds, files=files).status_code, 200)
        window = {'start':'2026-08-27', 'end':'2026-11-24'}
        with patch('app.hub_v5.settlements.report_today', return_value=date(2026, 11, 24)):
            self.assertEqual(self.ar('POST', agent_path + '/settlements/prepare', json=creds).json()['windows'], [window])
        self.assertEqual(self.ar('POST', agent_path + '/report', json={**creds, 'status':'succeeded'}).status_code, 409)
        xlsx = self.settlement_report([['2026/11/05','s1','MYR','订单',number,'sku1','21.91','39.99']],
                                      window=(window['start'], window['end']))
        batch = self.ar('POST', agent_path + '/settlements/batches/0', data=creds, files=xlsx)
        self.assertEqual(batch.status_code, 200, batch.text)
        self.assertEqual(self.ar('POST', agent_path + '/report', json={**creds, 'status':'failed', 'message':'连接中断'}).status_code, 200)
        result = self.request('GET', path, params={'page_size':500}).json()
        self.assertEqual(result['report_sync']['status'], 'succeeded')
        self.assertEqual(result['report_sync']['saved_batches'], 1)
        self.assertEqual(result['report_sync']['total_batches'], 1)
        self.assertIsNone(result['report_sync']['error'])
        self.assertEqual(result['orders'][0]['totals'][0]['settlement'], '21.910000')

    def test_direct_manual_does_not_require_operation_or_device(self):
        pv=self.direct_manual_preview()
        self.assertEqual(pv['errors'],[])
        self.assertEqual(pv['batches'][0]['agent_id'],1)
        run=self.direct_manual_run(pv)
        self.assertEqual(run.status_code,200,run.text)
        self.assertIsNone(run.json()['items'][0]['plan_id'])
        self.assertEqual(self.request('GET','/hub-v5/operations').json(),[])
        self.assertEqual(self.request('GET','/hub-v5/plans').json(),[])
        self.assertEqual(self.direct_manual_run(pv).json()['items'][0]['id'],run.json()['items'][0]['id'])
        another=self.direct_manual_preview()
        self.assertEqual(self.direct_manual_run(another).status_code,409)
        self.assertEqual(self.request('GET','/hub-v5/runs').json()['total'],1)

    def test_platform_user_view_matches_erp_data_and_run_boundaries(self):
        from app.hub_v5.management import platform_router
        from app.security import create_access_token
        self.app.include_router(platform_router)
        with self.sessions() as db:
            admin = User(id=8, name='平台管理员', email='matrix-view@example.com', role=Role.SUPER_ADMIN,
                         password_hash=db.get(User,1).password_hash)
            db.add(admin)
            db.commit()
            self.tokens[8] = create_access_token(admin)
        run, _ = self.make_run()
        item, creds = self.claim(run)
        shop = self.bind(item, creds)
        _, uploaded = self.upload(item, creds, self.package())
        self.assertEqual(uploaded.status_code,200,uploaded.text)
        self.operation(uid=2, name='另一个用户的方案')
        sessions = {}
        for uid in (1,2):
            response=self.request('POST',f'/admin/matrix/companies/1/users/{uid}/view',uid=8)
            self.assertEqual(response.status_code,200,response.text)
            sessions[uid]={'Authorization':f"Bearer {response.json()['token']}"}
            for path in ('/environments','/agents','/plans','/operations','/runs','/shops/metrics'):
                direct=self.request('GET','/hub-v5'+path,uid=uid)
                preview=self.client.get('/hub-v5'+path,headers=sessions[uid])
                self.assertEqual(preview.status_code,direct.status_code,path)
                self.assertEqual(preview.json(),direct.json(),path)
        for path in (f"/runs/{run['id']}",f"/runs/{run['id']}/events",f'/shops/{shop}/snapshots'):
            preview=self.client.get('/hub-v5'+path,headers=sessions[1])
            self.assertEqual(preview.status_code,200,(path,preview.text))
            self.assertEqual(preview.json(),self.request('GET','/hub-v5'+path).json())
            self.assertEqual(self.client.get('/hub-v5'+path,headers=sessions[2]).status_code,404,path)

    def test_direct_manual_all_filtered_distributes_all_environments(self):
        second=self.sync(2,[{'container_code':'second-device','name':'第二电脑环境','site':'MY'}],version=1999999999)[0]
        pv=self.direct_manual_preview(all_filtered=True,environment_ids=[])
        self.assertEqual(pv['environment_count'],2)
        self.assertEqual({b['agent_id'] for b in pv['batches']},{1,2})
        self.assertEqual({e['id'] for b in pv['batches'] for e in b['environments']},{self.env,second})
        result=self.direct_manual_run(pv)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(len(result.json()['items']),2)
        self.assertEqual({i['environment_id'] for r in result.json()['items'] for i in r['items']},{self.env,second})

    def test_direct_manual_batch_rolls_back_if_one_preview_changes(self):
        second=self.sync(2,[{'container_code':'second-device','name':'第二电脑环境','site':'MY'}],version=1999999999)[0]
        pv=self.direct_manual_preview(environment_ids=[self.env,second])
        with self.sessions() as db:
            db.get(MatrixEnvironment,second).revision+=1;db.commit()
        result=self.direct_manual_run(pv)
        self.assertEqual(result.status_code,409,result.text)
        self.assertEqual(self.request('GET','/hub-v5/runs').json()['total'],0)

    def test_direct_manual_prefers_ready_owned_device(self):
        self.sync(2,[{'container_code':'env-1','name':'测试环境','site':'MY'}],version=1999999999)
        with self.sessions() as db:
            db.get(MatrixDevice,1).paused=True;db.commit()
        pv=self.direct_manual_preview()
        self.assertEqual(pv['errors'],[])
        self.assertEqual(pv['batches'][0]['agent_id'],2)
        with self.sessions() as db:
            db.get(HubAgent,2).user_id=2;db.commit()
        blocked=self.direct_manual_preview()
        self.assertEqual(blocked['batches'][0]['agent_id'],1)
        self.assertTrue(any('暂停' in e for e in blocked['errors']))

    def management_package(self,count=2):
        data=self.package(count=count,empty_verified=count==0)
        data['header'].update(collection_kind='product_management',product_scope='on_sale',on_sale_count=count,window_start=None,window_end=None)
        data['header']['sections']['traffic']='unsupported'
        data['header']['reasons']['traffic']='商品管理页未声明流量日期范围'
        for i,product in enumerate(data['products']):
            product.update(impressions=None,clicks=None,sku_count=2,
                skus=[{'name':f'Color {i} - {size}','seller_sku':f'S{i}-{size}','stock':999,'price':'109.00','sale_price':'39.99','currency':'MYR'} for size in ('S','M')])
        return data

    def analysis_package(self):
        from zoneinfo import ZoneInfo
        data=self.management_package()
        end=datetime.now(ZoneInfo('Asia/Kuala_Lumpur')).replace(hour=0,minute=0,second=0,microsecond=0)+timedelta(days=1)
        data['header'].update(collection_kind='product_analysis',window_start=(end-timedelta(days=30)).isoformat(),window_end=end.isoformat())
        data['header']['sections']['traffic']='completed'
        for p in data['products']:p.update(impressions=100,clicks=5,sales_count=1)
        return data

    def test_collection_reports_are_skipped_only_when_all_orders_total_is_zero(self):
        from app.hub_v5.schemas import COLLECTION_REPORTS_CAPABILITY
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, COLLECTION_REPORTS_CAPABILITY: ['MY']}
            db.commit()

        for has_products, orders_total, verified in (
                (False, 0, True), (False, 2, True), (False, None, True), (False, 0, False),
                (True, 0, True), (True, 2, True), (True, None, True)):
            with self.subTest(has_products=has_products, orders_total=orders_total, verified=verified):
                expected_reason = '全部订单总数为 0' if orders_total == 0 and verified else None
                run, _ = self.make_run(key=f'collection-reports-{has_products}-{orders_total}-{verified}')
                item, creds = self.claim(run)
                agent = f'/agent/items/{item}'
                bound = self.ar('POST', agent + '/environment-target', json=creds)
                self.assertEqual(bound.status_code, 200, bound.text)
                data = self.analysis_package() if has_products else self.management_package(0)
                data['header']['identity'] = bound.json()['identity']
                if not verified:
                    data['header']['empty_verified'] = False
                if orders_total is not None:
                    data['header']['sections']['metrics'] = 'completed'
                    data['header']['metrics']['orders_total'] = orders_total
                cid, snapshot = self.upload(item, creds, data)
                if not verified:
                    self.assertEqual(snapshot.status_code, 422, snapshot.text)
                else:
                    self.assertEqual(snapshot.status_code, 200, snapshot.text)
                    self.assertEqual(snapshot.json()['report_skip_reason'], expected_reason)
                    if expected_reason:
                        replayed = self.ar('POST', agent + f'/collections/{cid}/commit', json=creds)
                        self.assertEqual(replayed.json()['report_skip_reason'], expected_reason)
                result = self.ar('POST', agent + '/report', json={**creds, 'status': 'succeeded'})
                if expected_reason:
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertEqual(result.json()['status'], 'succeeded')
                    orders = self.request('GET', f'/hub-v5/environments/{self.env}/orders').json()
                    self.assertEqual(orders['report_sync']['skip_reason'], expected_reason)
                    self.assertFalse(orders['report_sync']['orders_saved'])
                    self.assertIsNone(orders['settlement']['covered_through'])
                else:
                    self.assertEqual(result.status_code, 409, result.text)
                    self.assertIn('订单报表尚未保存', result.text)
                    stopped = self.ar('POST', agent + '/report', json={**creds, 'status': 'failed'})
                    self.assertEqual(stopped.status_code, 200, stopped.text)

    def test_collection_section_times_round_trip(self):
        run,_=self.make_run()
        item,creds=self.claim(run)
        self.bind(item,creds)
        data=self.analysis_package()
        header=data["header"]
        header["metrics"].update(orders_total=0, gmv="0")
        observed=datetime.fromisoformat(header["observed_at"])
        times={key:(observed-timedelta(seconds=offset)).isoformat()
               for key,offset in (("products",30),("analysis",20),("orders",10))}
        header["section_observed_at"]=times
        _,result=self.upload(item,creds,data)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["section_observed_at"],times)

    def test_analysis_snapshot_merges_thirty_day_traffic_and_management_skus(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        data=self.analysis_package()
        _,result=self.upload(item,creds,data)
        self.assertEqual(result.status_code,200,result.text)
        snap=result.json()
        self.assertEqual(snap['section_observed_at'],dict.fromkeys(['products','analysis','orders']))
        self.assertEqual(snap['collection_kind'],'product_analysis')
        self.assertEqual(snap['impressions'],200);self.assertEqual(snap['clicks'],10)
        self.assertEqual(snap['ctr'],.05);self.assertEqual(snap['sell_through_rate'],1)
        self.assertEqual(snap['sku_count'],4)
        self.assertEqual(snap['window_start'],data['header']['window_start'])
        self.assertEqual(self.request('GET',f'/hub-v5/shops/{shop}/snapshots').json()['products'][0]['sales_count'],1)

    def test_analysis_snapshot_preserves_verified_unavailable_metrics_and_coverage(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        data=self.analysis_package()
        data['products'][0].update(impressions=None,clicks=None,sales_count=None,traffic_reason='商品分析接口按商品ID查询无记录')
        _,result=self.upload(item,creds,data)
        self.assertEqual(result.status_code,200,result.text)
        snap=result.json()
        self.assertEqual(snap['impressions'],100);self.assertEqual(snap['clicks'],5)
        self.assertEqual(snap['ctr'],.05);self.assertEqual(snap['sell_through_rate'],1)
        self.assertEqual(snap['traffic_covered'],1);self.assertEqual(snap['traffic_unknown'],1)
        self.assertEqual(snap['known_impressions'],100);self.assertEqual(snap['known_clicks'],5)
        products=self.request('GET',f'/hub-v5/shops/{shop}/snapshots').json()['products']
        unavailable=next(p for p in products if p['external_id']==data['products'][0]['external_id'])
        self.assertIsNone(unavailable['impressions']);self.assertIn('无记录',unavailable['traffic_reason'])

    def test_analysis_snapshot_accepts_unmatched_products_and_preserves_known_zero(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        data=self.analysis_package()
        reason='商品分析分页未匹配到该商品'
        data['products'][0].update(impressions=None,clicks=None,sales_count=None,gmv=None,traffic_reason=reason)
        data['products'][1].update(impressions=0,clicks=0,sales_count=0,gmv='0.00')
        _,result=self.upload(item,creds,data)
        self.assertEqual(result.status_code,200,result.text)
        snap=result.json()
        self.assertEqual(snap['on_sale_count'],2)
        self.assertEqual(snap['traffic_covered'],1);self.assertEqual(snap['traffic_unknown'],1)
        self.assertEqual(snap['sales_covered'],1);self.assertEqual(snap['sell_through_rate'],0)
        self.assertEqual(snap['impressions'],0);self.assertEqual(snap['clicks'],0)
        self.assertEqual(snap['gmv'],'0.00');self.assertEqual(snap['gmv_covered'],1)
        self.assertEqual(snap['gmv_scope'],'on_sale')
        products={p['external_id']:p for p in self.request('GET',f'/hub-v5/shops/{shop}/snapshots').json()['products']}
        unavailable=products[data['products'][0]['external_id']]
        self.assertEqual(unavailable['traffic_reason'],reason)
        self.assertTrue(all(unavailable[field] is None for field in ('impressions','clicks','sales_count','gmv')))
        self.assertEqual(products[data['products'][1]['external_id']]['sales_count'],0)

    def test_existing_partial_analysis_snapshot_recalculates_summary_and_cards(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        data=self.analysis_package()
        data['products'][0].update(impressions=None,clicks=None,sales_count=None,traffic_reason='商品分析接口按商品ID查询无记录')
        _,result=self.upload(item,creds,data)
        self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            row=db.get(MatrixCollection,result.json()['id'])
            summary={k:v for k,v in row.quality['summary'].items() if k not in {'analysis_summary_version','sales_covered','known_sell_through_rate'}}
            row.quality={**row.quality,'summary':summary};db.commit()
        snapshot=self.request('GET',f'/hub-v5/shops/{shop}/snapshots').json()['snapshot']
        self.assertEqual(snapshot['impressions'],100);self.assertEqual(snapshot['clicks'],5)
        self.assertEqual(snapshot['ctr'],.05);self.assertEqual(snapshot['sell_through_rate'],1)
        bucket=self.request('GET','/hub-v5/shops/metrics').json()['windows'][0]
        self.assertEqual(bucket['impressions'],100);self.assertEqual(bucket['clicks'],5)
        self.assertEqual(bucket['ctr'],.05);self.assertEqual(bucket['traffic_unknown'],1)

    def test_analysis_card_totals_stay_unknown_when_all_products_have_no_record(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        data=self.analysis_package()
        for product in data['products']:
            product.update(impressions=None,clicks=None,sales_count=None,traffic_reason='商品分析接口按商品ID查询无记录')
        _,result=self.upload(item,creds,data)
        self.assertEqual(result.status_code,200,result.text)
        bucket=self.request('GET','/hub-v5/shops/metrics').json()['windows'][0]
        self.assertIsNone(bucket['impressions']);self.assertIsNone(bucket['clicks']);self.assertIsNone(bucket['ctr'])
        self.assertEqual(bucket['traffic_unknown'],2)

    def test_analysis_gmv_uses_decimal_totals_and_preserves_product_amounts(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        data=self.analysis_package()
        data['products'][0]['gmv']='12.34';data['products'][1]['gmv']='0.66'
        _,result=self.upload(item,creds,data)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['gmv'],'13.00');self.assertEqual(result.json()['gmv_covered'],2)
        detail=self.request('GET',f'/hub-v5/shops/{shop}/snapshots').json()
        self.assertEqual(detail['products'][0]['gmv'],'12.34')

    def test_analysis_shop_gmv_keeps_all_products_total_separate_from_on_sale_subtotal(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        data=self.analysis_package();data['products'][0]['gmv']='12.34';data['products'][1]['gmv']='0.66'
        data['header']['metrics']['gmv']='15.25'
        _,result=self.upload(item,creds,data)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['gmv'],'15.25');self.assertEqual(result.json()['gmv_scope'],'all_products')
        self.assertEqual(result.json()['quality']['summary']['gmv'],'13.00')

    def test_analysis_gmv_preserves_zero_and_legacy_unknown_amounts(self):
        from app.hub_v5.collections import summarize
        self.assertEqual(summarize([{'gmv':'0.00'}])['gmv'],'0.00')
        partial=summarize([{'gmv':'12.34'},{}])
        self.assertEqual(partial['gmv'],'12.34');self.assertEqual(partial['gmv_covered'],1)
        self.assertIsNone(summarize([{}])['gmv'])

    def test_existing_analysis_snapshot_derives_gmv_from_saved_product_amounts(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        data=self.analysis_package();data['products'][0]['gmv']='1.10';data['products'][1]['gmv']='2.20'
        _,result=self.upload(item,creds,data)
        self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            row=db.get(MatrixCollection,result.json()['id'])
            summary={**row.quality['summary'],'analysis_summary_version':1}
            summary.pop('gmv',None);summary.pop('gmv_covered',None)
            row.quality={**row.quality,'summary':summary};db.commit()
        snapshot=self.request('GET',f'/hub-v5/shops/{shop}/snapshots').json()['snapshot']
        self.assertEqual(snapshot['gmv'],'3.30');self.assertEqual(snapshot['gmv_covered'],2)

    def test_analysis_snapshot_rejects_wrong_window_missing_traffic_or_skus(self):
        for mutation in ('window','clicks','skus','sales','reason','unmatched_gmv'):
            with self.subTest(mutation=mutation):
                run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
                data=self.analysis_package()
                if mutation=='window':data['header']['window_start']=(datetime.fromisoformat(data['header']['window_end'])-timedelta(days=7)).isoformat()
                elif mutation=='clicks':data['products'][0]['clicks']=None
                elif mutation=='sales':data['products'][0]['sales_count']=None
                elif mutation=='reason':data['products'][0]['traffic_reason']='商品分析接口按商品ID查询无记录'
                elif mutation=='unmatched_gmv':data['products'][0].update(impressions=None,clicks=None,sales_count=None,gmv='0.00',traffic_reason='商品分析分页未匹配到该商品')
                else:data['products'][0]['skus']=[]
                _,result=self.upload(item,creds,data)
                self.assertEqual(result.status_code,422,result.text)
                self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed'})

    def test_management_snapshot_saves_all_skus_without_traffic_window(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        data=self.management_package()
        _,committed=self.upload(item,creds,data)
        self.assertEqual(committed.status_code,200,committed.text)
        snapshot=committed.json()
        self.assertEqual(snapshot['active'],2)
        self.assertNotIn('views',snapshot)
        self.assertEqual(snapshot['sku_count'],4)
        self.assertIsNone(snapshot['impressions']);self.assertIsNone(snapshot['window_start'])
        self.assertIsNone(snapshot['with_impressions'])
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'}).status_code,200)
        detail=self.request('GET',f'/hub-v5/shops/{shop}/snapshots').json()
        self.assertEqual(detail['products'][0]['skus'],[
            {key:value for key,value in sku.items() if key!='name'} for sku in data['products'][0]['skus']])
        metrics=self.request('GET','/hub-v5/shops/metrics').json()
        self.assertEqual(metrics['active'],2);self.assertEqual(metrics['sku_count'],4)
        self.assertEqual(metrics['windows'],[]);self.assertIsNone(metrics['zero_impressions'])

    def test_partial_analysis_and_export_exclude_unknown_exposure(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        data=self.analysis_package()
        data['products'][0].update(impressions=0, clicks=0)
        data['products'].append(dict(data['products'][1],external_id='missing',impressions=None,clicks=None,
                                     sales_count=None,traffic_reason='商品分析分页未匹配到该商品'))
        data['header'].update(on_sale_count=3,expected_count=3)
        _,committed=self.upload(item,creds,data)
        snapshot=committed.json()
        self.assertEqual((snapshot['with_impressions'],snapshot['zero_impressions'],snapshot['traffic_covered']),(1,1,2))
        self.assertEqual(snapshot['zero_exposure_ratio'],.5)
        metrics=self.request('GET','/hub-v5/shops/metrics').json()
        self.assertEqual(metrics['zero_exposure_ratio'],.5)
        environment=next(r for r in self.request('GET','/hub-v5/environments').json()['items'] if r['id']==self.env)
        self.assertEqual(environment['snapshot']['zero_exposure_ratio'],.5)
        response=self.request('GET','/hub-v5/exports')
        table=list(csv.reader(io.StringIO(response.text.lstrip('\ufeff'))))
        self.assertEqual(table[0],['环境名 / 编号','分组','站点','店铺类型','在售商品','有曝光','零曝光','分析覆盖数','零曝光占比','动销率','曝光','点击','CTR','GMV','7日访客','违规分','采集时间'])
        self.assertEqual(len(table[1]),len(table[0]))
        self.assertEqual(table[1][0],f"{environment['name']}\n{environment['container_code']}")
        self.assertEqual(table[1][3:9],['跨境店','3','1','1','2','50.00%'])
        from urllib.parse import unquote
        from zoneinfo import ZoneInfo
        filename=f"店铺数据-{datetime.now(ZoneInfo('Asia/Hong_Kong')):%Y-%m-%d}.csv"
        self.assertIn(filename,unquote(response.headers['content-disposition']))
        # 筛选结果中尚未采集的环境也应保留，与列表一致。
        self.sync(1,[{'container_code':'env-1','name':'测试环境','group_name':'分组A','site':'MY'},
                     {'container_code':'env-2','name':'未采集环境','site':'MY'}],version=int(datetime.now().timestamp())+1)
        response=self.request('GET','/hub-v5/exports?q=未采集环境')
        table=list(csv.reader(io.StringIO(response.text.lstrip('\ufeff'))))
        self.assertEqual(len(table),2)
        self.assertEqual(table[1][4:14],['—']*10)
        self.assertEqual(table[1][-1],'未采集')

    def test_management_snapshot_rejects_incomplete_skus_and_fake_traffic(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        for mutation in ('count','duplicate','traffic','scope'):
            with self.subTest(mutation=mutation):
                data=self.management_package()
                if mutation=='count':data['products'][0]['sku_count']=3
                elif mutation=='duplicate':data['products'][0]['skus'][1]=copy.deepcopy(data['products'][0]['skus'][0])
                elif mutation=='traffic':data['products'][0]['impressions']=10
                else:data['header']['on_sale_count']=3
                _,committed=self.upload(item,creds,data)
                self.assertEqual(committed.status_code,422,committed.text)
        with self.sessions() as db:self.assertIsNone(db.get(MatrixShop,shop).snapshot_id)

    def test_empty_management_snapshot_keeps_traffic_unknown(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        _,committed=self.upload(item,creds,self.management_package(0))
        self.assertEqual(committed.status_code,200,committed.text)
        self.assertEqual(committed.json()['active'],0)
        self.assertEqual(committed.json()['sku_count'],0)
        self.assertIsNone(committed.json()['impressions'])
        self.assertIsNone(committed.json()['zero_impressions'])

    def test_collection_without_platform_identity_is_archived_by_environment(self):
        run,_=self.make_run();item,creds=self.claim(run)
        response=self.ar('POST',f'/agent/items/{item}/environment-target',json=creds)
        self.assertEqual(response.status_code,200,response.text)
        identity=response.json()['identity']
        self.assertEqual(identity['environment_id'],self.env)
        self.assertNotIn('external_id',identity)
        package=self.package();package['header']['identity']=identity
        _,committed=self.upload(item,creds,package)
        self.assertEqual(committed.status_code,200,committed.text)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'}).status_code,200)
        with self.sessions() as db:
            shop=db.get(MatrixShop,response.json()['shop_id'])
            self.assertEqual(shop.environment_id,self.env)
            self.assertIsNone(shop.external_id)
            self.assertIsNotNone(shop.snapshot_id)
        second,_=self.make_run();second_item,second_creds=self.claim(second)
        bound=self.ar('POST',f'/agent/items/{second_item}/environment-target',json=second_creds)
        self.assertEqual(bound.json()['shop_id'],response.json()['shop_id'])

    def test_environment_snapshot_cannot_target_another_environment(self):
        run,_=self.make_run();item,creds=self.claim(run)
        response=self.ar('POST',f'/agent/items/{item}/environment-target',json=creds)
        package=self.package();package['header']['identity']={**response.json()['identity'],'environment_id':self.env+999}
        rejected=self.ar('POST',f'/agent/items/{item}/collections',json={**creds,'content_hash':digest(package),'part_count':1,'header':package['header']})
        self.assertEqual(rejected.status_code,409,rejected.text)
        self.assertIn('执行环境不一致',rejected.json()['detail'])
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/environment-target',agent=2,json=creds).status_code,404)

    def test_environment_target_rechecks_matrix_permission(self):
        run=self.member_run();item,creds=self.claim(run,agent=8)
        with self.sessions() as db:
            db.get(MatrixMemberPermission,2).enabled=False;db.commit()
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/environment-target',agent=8,json=creds).status_code,403)

    def test_listing_can_prepare_using_environment_target(self):
        from app.title_models import TitleTemplateProfile

        run,_=self.make_run(self.plan(listing=True));item,creds=self.claim(run)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/environment-target',json=creds).status_code,200)
        with self.sessions() as db:
            db.scalar(select(TitleTemplateProfile)).fallback_title = 'Gaun Wanita Bercorak Bunga dengan Lengan Panjang'
            db.commit()
        response=self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        self.assertEqual(response.status_code,200,response.text)
        with self.sessions() as db:
            self.assertIsNotNone(db.get(MatrixItem,item).shop_id)
            job = db.get(SupplyJob, db.get(MatrixItem, item).supply_job_id)
            self.assertNotIn('title_snapshot', db.get(MatrixRun, run['id']).frozen['strategies']['MY'])
            self.assertNotIn('title_profile', job.snapshot)
            identity = job.id
        self.prepare_supply(identity)
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.snapshot['title_engine'], 'v2')
            self.assertEqual(job.snapshot['title_profile']['fallback_title'],
                             'Gaun Wanita Bercorak Bunga dengan Lengan Panjang')

    def test_listing_preview_requires_title_library_profile(self):
        from app.title_models import TitleTemplateProfile

        plan = self.plan(listing=True)
        with self.sessions() as db:
            db.delete(db.scalar(select(TitleTemplateProfile)))
            db.commit()
        response = self.request('POST', f"/hub-v5/plans/{plan['id']}/preview", json={})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn('完善马来西亚站点该模板的词库配置', response.json()['detail'])

    def test_worker_checks_shop_type_again_when_strategy_changes_after_preview(self):
        import asyncio
        from app.supply_worker import claim_job, run_job

        run, _ = self.make_run(self.plan(listing=True))
        item, credentials = self.claim(run)
        self.bind(item, credentials)
        response = self.ar('POST', f'/agent/items/{item}/listing-preparations', json=credentials)
        self.assertEqual(response.status_code, 200, response.text)
        identity = response.json()["job_id"]
        with self.sessions.begin() as db:
            strategy = db.get(SupplyStrategy, db.get(SupplyJob, identity).strategy_id)
            strategy.parameters = {**strategy.parameters, "category_catalog_id": 3}
        asyncio.run(run_job(*claim_job(self.sessions), session_factory=self.sessions))
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.state, "failed")
            self.assertIn("马来西亚跨境", job.error)

    def test_only_my_strategy_is_accepted_in_matrix_operations(self):
        strategy=self.create_strategy(uid=1)
        config={'tasks':['listing.catalog'],'strategies':{'ID':strategy}}
        self.assertEqual(self.request('POST','/hub-v5/operations',json={'name':'印尼策略',**config}).status_code,422)
        operation=self.operation()
        self.assertEqual(self.request('PATCH',f"/hub-v5/operations/{operation['id']}",json={'name':'错误站点','expected_revision':1,**config}).status_code,422)
        self.assertEqual(self.request('POST','/hub-v5/manual/preview',json={'environment_ids':[self.env],**config}).status_code,422)
        with self.sessions() as db:
            with self.assertRaisesRegex(Exception,'马来西亚货盘策略'):
                s.validate_operation(db,db.get(User,1),config)

    def test_mixed_shop_types_freeze_their_own_strategies_and_require_device_support(self):
        directory = [{'container_code':'env-1','name':'跨境环境','site':'MY'},
                     {'container_code':'env-local','name':'本土环境','site':'MY'}]
        self.sync(1, directory, version=1999999998, configure_type=False)
        pending = self.request('GET','/hub-v5/environments',params={'shop_type':'unknown'}).json()['items']
        self.assertEqual([e['container_code'] for e in pending], ['env-local'])
        local = pending[0]
        target = {'environments':[{'id':local['id'],'expected_revision':local['revision']}], 'shop_type':'local'}
        missing_type = self.direct_manual_preview(environment_ids=[local['id']])
        self.assertTrue(any('请先设置店铺类型' in msg for msg in missing_type['errors']))
        changed = self.request('PATCH','/hub-v5/environments/overrides',json=target)
        self.assertEqual(changed.status_code, 200, changed.text)
        self.sync(1, directory, version=1999999999, configure_type=False)
        self.assertEqual([e['id'] for e in self.request('GET','/hub-v5/environments',params={'shop_type':'local'}).json()['items']], [local['id']])
        self.assertEqual(self.request('PATCH','/hub-v5/environments/overrides',json=target).status_code, 409)

        cross_strategy = self.create_strategy(uid=1, name='跨境上品')
        local_strategy = self.create_strategy(uid=1, name='本土上品', category_catalog_id=3)
        tasks = ['listing.catalog']
        mixed = {'MY':cross_strategy, 'MY:local':local_strategy}
        unsupported = self.direct_manual_preview(environment_ids=[self.env, local['id']], tasks=tasks, strategies=mixed)
        self.assertTrue(any('本土环境' in msg and '连接器' in msg for msg in unsupported['errors']))
        with self.sessions() as db:
            device=db.get(MatrixDevice,1)
            device.capabilities={**device.capabilities,'listing.catalog':['MY','MY:local']}
            device.update_state={'my_local_pilot_environment':'other-env'}
            db.commit()
        blocked=self.request('GET','/hub-v5/environments',params={'shop_type':'local','executable':'blocked'}).json()
        self.assertEqual(blocked['total'],1)
        with self.sessions() as db:
            db.get(MatrixDevice,1).update_state={'my_local_pilot_environment':'env-local'}
            db.commit()
        rejected = self.request('POST','/hub-v5/operations',json={'name':'类型不匹配','tasks':tasks,'strategies':{'MY:local':cross_strategy}})
        self.assertEqual(rejected.status_code,422,rejected.text)
        ready=self.request('GET','/hub-v5/environments',params={'shop_type':'local','executable':'ready'}).json()
        self.assertEqual(ready['total'],1)
        missing=self.direct_manual_preview(environment_ids=[self.env,local['id']], tasks=tasks, strategies={'MY':cross_strategy})
        self.assertTrue(any('本土环境' in msg and '缺少' in msg for msg in missing['errors']))
        plan=self.plan(tasks=tasks,strategies=mixed,environment_ids=[self.env,local['id']])
        run,_=self.make_run(plan)
        by_type={item['shop_type']:item for item in run['items']}
        item, credentials=self.claim({'items':[by_type['local']]})
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/environment-target',json=credentials).status_code,409)
        binding=self.ar('POST',f'/agent/items/{item}/environment-target',json={**credentials,'seller_id':'1001'})
        self.assertEqual(binding.status_code,200,binding.text)
        self.assertEqual(binding.json()['identity']['shop_type'],'local')
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/environment-target',json={**credentials,'seller_id':'1002'}).status_code,409)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/listing-preparations',json=credentials).status_code,200)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixRun,run['id']).frozen['strategies']['MY:local']['strategy_id'],local_strategy)
            self.assertEqual(db.get(SupplyJob,db.get(MatrixItem,item).supply_job_id).snapshot['matrix_profile'],'MY:local')

    def test_type_change_preserves_original_shop_and_blocks_stale_or_running_items(self):
        original,_=self.make_run()
        item,credentials=self.claim(original)
        cross=self.ar('POST',f'/agent/items/{item}/environment-target',json=credentials).json()['shop_id']
        row=self.request('GET','/hub-v5/environments').json()['items'][0]
        payload={'environments':[{'id':self.env,'expected_revision':row['revision']}],'shop_type':'local'}
        self.assertEqual(self.request('PATCH','/hub-v5/environments/overrides',json=payload).status_code,409)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**credentials,'status':'failed'}).status_code,200)
        queued,_=self.make_run()
        self.assertEqual(self.request('PATCH','/hub-v5/environments/overrides',json=payload).status_code,200)
        self.assertEqual(self.ar('POST',f"/agent/items/{queued['items'][0]['id']}/claim",json={}).status_code,409)
        self.assertIsNone(self.request('GET','/hub-v5/environments').json()['items'][0]['shop'])
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{original['id']}").json()['items'][0]['shop_type'],'cross_border')
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixShop,cross).shop_type,'cross_border')

    def test_flash_snapshots_for_the_same_environment_and_activity_id_are_isolated(self):
        task='promotion.flash_sale.collect'
        with self.sessions() as db:
            device=db.get(MatrixDevice,1)
            device.capabilities={**device.capabilities,task:['MY','MY:local']}
            db.commit()

        def scan(shop_type, activity_name):
            preview=self.direct_manual_preview(tasks=[task])
            self.assertEqual(preview['errors'],[])
            result=self.direct_manual_run(preview, key=str(uuid4()))
            self.assertEqual(result.status_code,200,result.text)
            item,credentials=self.claim(result.json()['items'][0])
            if shop_type=='local':
                binding=self.ar('POST',f'/agent/items/{item}/environment-target',json={**credentials,'seller_id':'123'})
                self.assertEqual(binding.status_code,200,binding.text)
            observed={'external_id':'12345','name':activity_name,'activity_type':'商家秒杀活动','status':'terminated',
                'ends_at':datetime.now(timezone.utc).isoformat(),'product_count':1}
            for suffix,data in [('flash-sales/scan',{'complete':True,'activities':[observed]}),
                ('flash-sales/complete',{}), ('report',{'status':'succeeded'})]:
                response=self.ar('POST',f'/agent/items/{item}/{suffix}',json={**credentials,**data})
                self.assertEqual(response.status_code,200,response.text)

        scan('cross_border','跨境活动')
        row=self.request('GET','/hub-v5/environments').json()['items'][0]
        edit=self.request('PATCH','/hub-v5/environments/overrides',json={
            'environments':[{'id':self.env,'expected_revision':row['revision']}],'shop_type':'local'})
        self.assertEqual(edit.status_code,200,edit.text)
        scan('local','本土活动')
        with self.sessions() as db:
            activities=db.execute(select(MatrixFlashActivity.shop_type, MatrixFlashActivity.name)).all()
            self.assertCountEqual(activities,[('cross_border','跨境活动'),('local','本土活动')])
            self.assertCountEqual(db.scalars(select(MatrixFlashSnapshot.shop_type)).all(), ['local','cross_border'])

    def test_listing_rejects_local_catalogs_and_other_market_strategies(self):
        for parameters in ({'category_catalog_id':3},{'title_site':'ID'}):
            with self.subTest(parameters=parameters):
                strategy=self.create_strategy(uid=1,**parameters)
                config={'tasks':['listing.catalog'],'strategies':{'MY':strategy}}
                operation=self.request('POST','/hub-v5/operations',json={'name':'不支持的策略',**config})
                preview=self.request('POST','/hub-v5/manual/preview',json={'environment_ids':[self.env],**config})
                for response in (operation,preview):
                    self.assertEqual(response.status_code,422,response.text)
                    self.assertIn('马来西亚跨境',response.text)
                with self.sessions() as db:
                    with self.assertRaisesRegex(Exception,'马来西亚跨境'):
                        s.preview_strategy(db,db.get(User,1),strategy)

    def test_listing_rejects_other_catalog_sites_after_site_is_changed(self):
        strategy = self.create_strategy(uid=1)
        with self.sessions() as db:
            db.get(TiktokCategoryCatalog, 1).site = 'ID'
            db.commit()
        config = {'tasks': ['listing.catalog'], 'strategies': {'MY': strategy}}
        for path, payload in (
            ('/hub-v5/operations', {'name': '印尼类目策略', **config}),
            ('/hub-v5/manual/preview', {'environment_ids': [self.env], **config}),
        ):
            response = self.request('POST', path, json=payload)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertIn('马来西亚跨境', response.text)
        with self.sessions() as db:
            with self.assertRaisesRegex(Exception, '马来西亚跨境'):
                s.preview_strategy(db, db.get(User, 1), strategy)

    def test_direct_manual_checks_tasks_and_saves_listing_reference(self):
        self.assertEqual(self.request('POST','/hub-v5/manual/preview',json={'tasks':[],'environment_ids':[self.env]}).status_code,422)
        missing=self.request('POST','/hub-v5/manual/preview',json={'tasks':['listing.catalog'],'environment_ids':[self.env]})
        self.assertEqual(missing.status_code,200,missing.text)
        self.assertIn('缺少马来西亚跨境店货盘策略',missing.json()['errors'][0])
        strategy=self.create_strategy(uid=1)
        pv=self.direct_manual_preview(tasks=['listing.catalog','shop.collect'],strategies={'MY':strategy})
        self.assertEqual(pv['errors'],[])
        result=self.direct_manual_run(pv)
        self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            run=db.get(MatrixRun,result.json()['items'][0]['id'])
            self.assertEqual(run.frozen['config']['tasks'],['listing.catalog','shop.collect'])
            self.assertEqual(run.frozen['strategies']['MY']['strategy_id'],strategy)
            reference = run.frozen['strategies']['MY']
            self.assertEqual(set(reference), {'strategy_id', 'name', 'parameters'})
            self.assertEqual(set(reference['parameters']), {'template_id', 'category_catalog_id', 'link_count'})
        self.assertEqual(self.request('POST','/hub-v5/manual/preview',uid=2,json={'tasks':['shop.collect'],'environment_ids':[self.env]}).status_code,422)

    def test_personal_titles_preview_is_confirmed_and_forwarded_to_the_supply_job(self):
        from app.title_models import TitleTemplateProfile

        path = "/supply/templates/1/my-titles"
        site = {"site": "MY"}
        rows = [{"row": index, "title": f"Gaun Wanita Motif Bunga dengan Lengan Panjang {index}"}
                for index in range(1, 11)]
        self.assertEqual(self.request("POST", path, params=site, json={"rows": rows}).json()["added"], 10)
        strategy = self.create_strategy(uid=1, title_mode="my_titles")
        with self.sessions.begin() as db:
            db.delete(db.scalar(select(TitleTemplateProfile)))
        preview_args = {"tasks": ["listing.catalog"], "strategies": {"MY": strategy}}
        preview = self.direct_manual_preview(**preview_args)
        self.assertEqual(len(preview["batches"][0]["strategies"]["MY"]["selected_titles"]), 10)
        item = self.request("GET", path, params=site).json()["items"][0]
        changed = self.request("PATCH", f"{path}/{item['id']}", params=site, json={"title": item["title"] + " Moden"})
        self.assertEqual(changed.status_code, 200, changed.text)
        rejected = self.direct_manual_run(preview)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertIn("重新预览", rejected.json()["detail"])

        preview = self.direct_manual_preview(**preview_args)
        chosen = preview["batches"][0]["strategies"]["MY"]["selected_titles"]
        created = self.direct_manual_run(preview)
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(self.request("DELETE", f"{path}/{item['id']}", params=site).status_code, 200)
        item_id, credentials = self.claim(created.json()["items"][0])
        self.bind(item_id, credentials)
        preparation = self.ar("POST", f"/agent/items/{item_id}/listing-preparations", json=credentials)
        self.assertEqual(preparation.status_code, 200, preparation.text)
        job_id = preparation.json()["job_id"]
        self.prepare_supply(job_id)
        with self.sessions() as db:
            job = db.get(SupplyJob, job_id)
            self.assertEqual([link["title"] for link in job.checkpoint["links"]], chosen)
            self.assertEqual({link["title_source"] for link in job.checkpoint["links"]}, {"my_titles"})

    def test_mixed_titles_confirm_and_worker_use_frozen_origins(self):
        site = {"site": "MY"}
        path = "/supply/templates/1/template-titles"
        settings = {"template_ids": [1], "site": "MY", "enabled": True}
        rows = [{"row": i, "title": f"Gaun Wanita Motif Bunga dengan Lengan Panjang {i}"} for i in range(1, 12)]
        self.request("POST", path, params=site, json={"rows": rows[:10]})
        self.request("POST", "/supply/templates/1/my-titles", params=site, json={"rows": rows[:3]})
        self.request("PUT", "/supply/title-sync-settings", json=settings)
        args = {"tasks": ["listing.catalog"], "strategies": {"MY": self.create_strategy(uid=1, title_mode="my_titles")}}
        preview = self.direct_manual_preview(**args)
        self.request("PUT", "/supply/title-sync-settings", json={**settings, "enabled": False})
        self.assertEqual(self.direct_manual_run(preview).status_code, 409)
        self.request("PUT", "/supply/title-sync-settings", json=settings)
        preview = self.direct_manual_preview(**args)
        item = self.request("GET", path, params=site).json()["items"][0]
        url = f"{path}/{item['id']}"
        self.request("PATCH", url, params=site, json={"title": item["title"] + " Baru"})
        self.assertEqual(self.direct_manual_run(preview).status_code, 409)
        preview = self.direct_manual_preview(**args)
        data = preview["batches"][0]["strategies"]["MY"]
        self.assertEqual(data["available_count"], 10)
        self.assertEqual(data["title_origins"].count("personal"), 3)
        self.request("POST", path, params=site, json={"rows": rows[10:]})
        created = self.direct_manual_run(preview)
        self.assertEqual(created.status_code, 200, created.text)
        self.request("DELETE", url, params=site)
        item_id, credentials = self.claim(created.json()["items"][0])
        self.bind(item_id, credentials)
        job_id = self.ar("POST", f"/agent/items/{item_id}/listing-preparations", json=credentials).json()["job_id"]
        self.prepare_supply(job_id)
        with self.sessions() as db:
            links = db.get(SupplyJob, job_id).checkpoint["links"]
            self.assertEqual([link["title"] for link in links], data["selected_titles"])
            self.assertEqual([link["title_origin"] for link in links], data["title_origins"])

    def test_scheduled_listing_uses_latest_shared_titles(self):
        from app.hub_v5.worker import schedule_plan

        now = datetime.now(timezone.utc)
        strategy = self.create_strategy(uid=1, title_mode="my_titles")
        plan = self.plan(listing=True, strategies={"MY": strategy}, scheduled=True,
                         time=now.astimezone(timezone(timedelta(hours=8))).strftime("%H:%M"))
        self.request("PUT", "/supply/title-sync-settings", json={"template_ids": [1], "site": "MY", "enabled": True})
        rows = [{"row": i, "title": f"Gaun Wanita Motif Bunga dengan Lengan Panjang {i}"} for i in range(1, 11)]
        self.request("POST", "/supply/templates/1/template-titles", params={"site": "MY"}, json={"rows": rows})
        with self.sessions() as db:
            db.get(MatrixPlan, plan["id"]).updated_at = now.replace(tzinfo=None) - timedelta(minutes=1)
            db.get(HubAgent, 1).last_seen_at = now.replace(tzinfo=None)
            db.commit()
            schedule_plan(db, plan["id"], now)
            event = db.scalar(select(MatrixFire).where(MatrixFire.plan_id == plan["id"]))
            self.assertEqual(event.status, "created", event.reason)
            selection = db.get(MatrixRun, event.run_id).frozen["strategies"]["MY"]["title_selection"]
            self.assertEqual({t["title_origin"] for t in selection["titles"]}, {"template"})
            self.assertEqual({t["title"] for t in selection["titles"]}, {r["title"] for r in rows})

    def test_scheduled_personal_title_shortage_is_recorded(self):
        from app.hub_v5.worker import schedule_plan

        now = datetime.now(timezone.utc)
        strategy = self.create_strategy(uid=1, title_mode="my_titles")
        plan = self.plan(listing=True, strategies={"MY": strategy}, scheduled=True,
                         time=now.astimezone(timezone(timedelta(hours=8))).strftime("%H:%M"))
        with self.sessions() as db:
            db.get(MatrixPlan, plan["id"]).updated_at = now.replace(tzinfo=None) - timedelta(minutes=1)
            db.get(HubAgent, 1).last_seen_at = now.replace(tzinfo=None)
            db.commit()
            schedule_plan(db, plan["id"], now)
            event = db.scalar(select(MatrixFire).where(MatrixFire.plan_id == plan["id"]))
            self.assertEqual(event.status, "failed")
            self.assertIn("还需补充 10 条", event.reason)
            self.assertIsNone(event.run_id)

    def test_all_filtered_manual_execution_rejects_partial_device_scope(self):
        self.sync(2,[{'container_code':'only-device-2','name':'另一电脑环境','site':'MY'}],version=1999999999)
        operation=self.operation()
        result=self.request('POST',f"/hub-v5/operations/{operation['id']}/preview",json={'agent_id':1,'all_filtered':True})
        self.assertEqual(result.status_code,422,result.text)
        self.assertIn('不全部属于执行设备',result.json()['detail'])
        scoped=self.request('POST',f"/hub-v5/operations/{operation['id']}/preview",json={'agent_id':1,'all_filtered':True,'filters':{'agent_id':1}})
        self.assertEqual(scoped.status_code,200,scoped.text)
        self.assertEqual([e['id'] for e in scoped.json()['environments']],[self.env])

    def test_operation_edit_does_not_repeat_same_schedule_fire(self):
        from app.hub_v5.worker import schedule_plan
        now=datetime.now(timezone.utc).replace(second=10,microsecond=0)
        plan=self.plan(scheduled=True,time=now.astimezone(timezone(timedelta(hours=8))).strftime('%H:%M'))
        with self.sessions() as db:
            db.get(MatrixPlan,plan['id']).updated_at=now.replace(tzinfo=None)-timedelta(minutes=1);db.commit()
        with self.sessions() as db: schedule_plan(db,plan['id'],now)
        self.assertEqual(self.request('PATCH',f"/hub-v5/operations/{plan['operation_id']}",json={'name':'更新方案','tasks':['shop.collect'],'expected_revision':1}).status_code,200)
        with self.sessions() as db: schedule_plan(db,plan['id'],now+timedelta(seconds=5))
        with self.sessions() as db:
            self.assertEqual(len(db.scalars(select(MatrixFire)).all()),1)
            self.assertEqual(len(db.scalars(select(MatrixRun)).all()),1)

    def test_plan_target_cannot_be_overridden_and_manual_run_has_no_plan(self):
        envs=self.sync(1,[{'container_code':'env-1','name':'测试环境','site':'MY'}, {'container_code':'env-2','name':'第二环境','site':'MY'}],version=1999999999)
        other=next(e for e in envs if e!=self.env)
        plan=self.plan()
        rejected=self.request('POST',f"/hub-v5/plans/{plan['id']}/preview",json={'environment_ids':[other]})
        self.assertEqual(rejected.status_code,422)
        fixed=self.request('POST',f"/hub-v5/plans/{plan['id']}/preview",json={}).json()
        self.assertEqual([e['id'] for e in fixed['environments']],[self.env])
        operation_id=plan['operation_id']
        pv=self.request('POST',f'/hub-v5/operations/{operation_id}/preview',json={'agent_id':1,'environment_ids':[other]}).json()
        body={'preview_token':pv['preview_token'],'expected_revision':pv['revision']}
        headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':'manual-test-key'}
        response=self.client.post(f'/hub-v5/operations/{operation_id}/runs',json=body,headers=headers)
        self.assertEqual(response.status_code,200,response.text)
        run=response.json()
        self.assertIsNone(run['plan_id'])
        self.assertEqual([i['environment_id'] for i in run['items']],[other])
        self.assertEqual(run['operation_name'],'采集操作')
        self.assertEqual(self.client.post(f'/hub-v5/operations/{operation_id}/runs',json=body,headers=headers).json()['id'],run['id'])
        self.assertEqual(len(self.request('GET','/hub-v5/plans').json()),1)

    def test_operation_update_invalidates_previews_but_preserves_runs(self):
        plan=self.plan();run,_=self.make_run(plan)
        pv=self.request('POST',f"/hub-v5/plans/{plan['id']}/preview",json={}).json()
        operation_id=plan['operation_id']
        changed=self.request('PATCH',f'/hub-v5/operations/{operation_id}',json={'name':'新采集操作','tasks':['shop.collect'],'expected_revision':1})
        self.assertEqual(changed.status_code,200,changed.text)
        response=self.client.post(f"/hub-v5/plans/{plan['id']}/runs",json={'preview_token':pv['preview_token'],'expected_revision':pv['revision']},headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':'stale-operation'})
        self.assertEqual(response.status_code,409)
        current=self.request('GET','/hub-v5/plans').json()[0]
        self.assertEqual(current['revision'],2)
        self.assertEqual(current['operation_name'],'新采集操作')
        old=self.request('GET',f"/hub-v5/runs/{run['id']}").json()
        self.assertEqual(old['operation_name'],'采集操作')
        self.assertEqual(self.request('DELETE',f'/hub-v5/operations/{operation_id}?expected_revision=2').status_code,409)
        self.assertEqual(self.request('PATCH',f'/hub-v5/operations/{operation_id}',json={'name':'过期','tasks':['shop.collect'],'expected_revision':1}).status_code,409)
        self.assertEqual(self.request('PATCH',f'/hub-v5/operations/{operation_id}',uid=2,json={'name':'越权','tasks':['shop.collect'],'expected_revision':2}).status_code,404)

    def test_manual_preview_checks_operation_revision_and_ownership(self):
        operation=self.operation()
        path=f"/hub-v5/operations/{operation['id']}"
        pv=self.request('POST',path+'/preview',json={'agent_id':1,'environment_ids':[self.env]}).json()
        self.assertEqual(self.request('POST',path+'/preview',uid=2,json={'agent_id':1,'environment_ids':[self.env]}).status_code,404)
        other=self.operation()
        body={'preview_token':pv['preview_token'],'expected_revision':pv['revision']}
        headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':'wrong-operation'}
        self.assertEqual(self.client.post(f"/hub-v5/operations/{other['id']}/runs",json=body,headers=headers).status_code,409)
        self.request('PATCH',path,json={'name':'更新','tasks':['shop.collect'],'expected_revision':1})
        self.assertEqual(self.client.post(path+'/runs',json=body,headers=headers).status_code,409)

    def test_pausing_plan_does_not_stop_existing_run(self):
        plan=self.plan(scheduled=True);run,_=self.make_run(plan)
        response=self.request('PATCH',f"/hub-v5/plans/{plan['id']}",json={'name':plan['name'],'agent_id':1,'operation_id':plan['operation_id'],'environment_ids':[self.env],'scheduled':False,'expected_revision':plan['revision']})
        self.assertEqual(response.status_code,200,response.text)
        current=self.request('GET','/hub-v5/plans').json()[0]
        self.assertIsNone(current['next_fire_at'])
        self.assertFalse(self.request('GET',f"/hub-v5/runs/{run['id']}").json()['stop_requested'])
        self.assertEqual(self.request('DELETE',f"/hub-v5/plans/{plan['id']}?expected_revision={current['revision']}").status_code,200)
        self.assertEqual(self.request('DELETE',f"/hub-v5/operations/{plan['operation_id']}?expected_revision=1").status_code,200)
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{run['id']}").status_code,200)

    def test_run_reads_do_not_fetch_full_frozen_payloads(self):
        from sqlalchemy import event
        older,_=self.make_run()
        newer,_=self.make_run()
        with self.sessions() as db:
            for identity,status in ((older['id'],'succeeded'),(newer['id'],'queued')):
                row=db.get(MatrixRun,identity)
                row.status=status
                row.frozen={**row.frozen,'strategies':{'MY':{'catalog':'x'*1000000}}}
            db.get(MatrixEnvironment, self.env).name = '已修改的环境名'
            db.commit()
        statements=[]
        matrix_run_columns=[]
        def capture(conn,cursor,statement,parameters,context,executemany):
            statements.append(statement)
            if 'matrix_runs' in statement and cursor.description:
                matrix_run_columns.extend(column[0].removeprefix('matrix_runs_') for column in cursor.description)
        event.listen(self.engine,'after_cursor_execute',capture)
        try:
            first=self.request('GET','/hub-v5/runs?page_size=1')
            second=self.request('GET','/hub-v5/runs?page=2&page_size=1')
            empty=self.request('GET','/hub-v5/runs?page=3&page_size=1')
            queue=self.ar('GET','/agent/queue')
            detail=self.request('GET',f"/hub-v5/runs/{newer['id']}")
            log_start = len(statements)
            logs=self.request('GET',f"/hub-v5/runs/{newer['id']}/events")
        finally:
            event.remove(self.engine,'after_cursor_execute',capture)
        for response in (first,second,empty):
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['total'],2)
            self.assertEqual(response.json()['summary'],{'succeeded':1,'queued':1})
            self.assertEqual(response.json()['active']['id'],newer['id'])
        self.assertEqual([r['id'] for r in first.json()['items']],[newer['id']])
        self.assertEqual([r['id'] for r in second.json()['items']],[older['id']])
        self.assertEqual(empty.json()['items'],[])
        sorted_runs=[sql for sql in statements if 'matrix_runs' in sql and 'ORDER BY' in sql]
        self.assertTrue(sorted_runs)
        self.assertTrue(all('matrix_runs.frozen' not in sql for sql in sorted_runs if 'matrix_items' not in sql))
        self.assertTrue(matrix_run_columns)
        self.assertNotIn('frozen', matrix_run_columns)
        self.assertEqual(queue.status_code,200,queue.text)
        self.assertIn(newer['id'],[item['run_id'] for item in queue.json()['items']])
        self.assertEqual(detail.status_code,200,detail.text)
        self.assertEqual(first.json()['active'],detail.json())
        self.assertEqual(detail.json()['items'][0]['environment_name'], newer['items'][0]['environment_name'])
        self.assertEqual(logs.status_code,200,logs.text)
        log_sql = statements[log_start:]
        self.assertTrue(any('matrix_runs' in sql for sql in log_sql))
        self.assertTrue(all('matrix_runs.frozen' not in sql for sql in log_sql))
        self.assertTrue(all('matrix_attempts.token_hash' not in sql for sql in log_sql))
        self.assertEqual(self.request('GET','/hub-v5/runs',uid=2).json()['total'],0)
        self.assertEqual(self.request('GET','/hub-v5/runs',uid=5).json()['total'],0)

    def test_environment_history_filters_items_before_shop_identification(self):
        envs=self.sync(1,[{'container_code':'env-1','name':'测试环境','group_name':'分组A','site':'MY'},
            {'container_code':'env-2','name':'第二环境','group_name':'分组A','site':'MY'}],version=1999999999)
        other=next(e for e in envs if e!=self.env)
        run,_=self.make_run(ids=envs)
        unrelated,_=self.make_run(ids=[other])
        response=self.request('GET',f'/hub-v5/runs?environment_id={self.env}')
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['total'],1)
        record=response.json()['items'][0]
        self.assertEqual(record['id'],run['id'])
        self.assertEqual([i['environment_id'] for i in record['items']],[self.env])
        self.assertIsNone(record['items'][0]['shop'])
        self.assertEqual(record['plan_name'],'采集方案')
        self.assertEqual(record['trigger'],'manual')
        self.assertEqual(self.request('GET','/hub-v5/runs').json()['total'],2)
        with self.sessions() as db:
            db.add(MatrixFire(plan_id=run['plan_id'],revision=1,fire_at=datetime.utcnow(),status='created',run_id=run['id']))
            db.get(MatrixPlan,run['plan_id']).name='已改名方案';db.commit()
        historical=self.request('GET',f"/hub-v5/runs/{run['id']}").json()
        self.assertEqual(historical['trigger'],'scheduled')
        self.assertEqual(historical['plan_name'],'采集方案')
        self.assertEqual(self.request('GET',f'/hub-v5/runs?environment_id={self.env}',uid=5).status_code,404)
        self.assertEqual(self.request('GET',f'/hub-v5/runs?environment_id={other}').json()['total'],2)
        # 环境权限与运行归属分别校验；共享目录不会公开他人运行。
        self.sync(2,[{'container_code':'env-1','name':'测试环境','site':'MY'}],version=1999999999)
        with self.sessions() as db:
            db.get(HubAgent,2).user_id=2;db.commit()
        self.assertEqual(self.request('GET',f'/hub-v5/runs?environment_id={self.env}',uid=2).json()['total'],0)

    def test_history_exposes_actual_attempt_time_and_stop_stage_without_batch_end(self):
        envs=self.sync(1,[{'container_code':'env-1','name':'测试环境','site':'MY'},
                         {'container_code':'env-2','name':'第二环境','site':'MY'}],version=1999999999)
        run,_=self.make_run(ids=envs);item,creds=self.claim(run)
        response=self.ar('POST',f'/agent/items/{item}/events',json={**creds,'source_id':'last-progress','stage':'collecting_products','message':'正在读取商品'})
        self.assertEqual(response.status_code,200,response.text)
        response=self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'cancelled','message':'用户停止本次执行'})
        self.assertEqual(response.status_code,200,response.text)
        detail=self.request('GET',f"/hub-v5/runs/{run['id']}").json()
        first,queued=detail['items']
        self.assertIsNone(detail['completed_at'])
        self.assertEqual(first['execution']['stop_stage'],'collecting_products')
        self.assertIsNotNone(first['execution']['started_at'])
        self.assertIsNotNone(first['execution']['ended_at'])
        self.assertEqual(first['error'],'用户停止本次执行')
        self.assertEqual(queued['execution'],{'started_at':None,'ended_at':None,'stop_stage':None})
        # 老记录未保存结束前的阶段时，使用该次尝试最后一条阶段日志。
        with self.sessions() as db:
            event=db.scalar(select(MatrixEvent).where(MatrixEvent.run_id==run['id'],MatrixEvent.kind=='item.result'))
            self.assertEqual(event.payload['stage'],'collecting_products')
            event.payload={k:v for k,v in event.payload.items() if k!='stage'}
            db.commit()
        history=self.request('GET','/hub-v5/runs',params={'environment_id':first['environment_id']}).json()['items'][0]
        self.assertEqual(history['items'][0]['execution']['stop_stage'],'collecting_products')
        self.assertIsNotNone(history['items'][0]['execution']['ended_at'])

    def test_shop_history_includes_other_environments_with_same_stable_shop(self):
        envs=self.sync(1,[{'container_code':'env-1','name':'测试环境','group_name':'分组A','site':'MY'},
            {'container_code':'env-2','name':'第二环境','group_name':'分组A','site':'MY'}],version=1999999999)
        other=next(e for e in envs if e!=self.env)
        first,_=self.make_run();second,_=self.make_run(ids=[other])
        with self.sessions() as db:
            shop=MatrixShop(company_id=1,site='MY',external_id='same-shop',name='同一店铺');db.add(shop);db.flush()
            db.get(MatrixEnvironment,self.env).shop_id=shop.id
            db.get(MatrixItem,second['items'][0]['id']).shop_id=shop.id
            db.commit()
        data=self.request('GET',f'/hub-v5/runs?environment_id={self.env}').json()
        self.assertEqual(data['total'],2)
        self.assertEqual(data['items'][0]['items'][0]['shop']['external_id'],'same-shop')
        self.assertEqual(data['items'][1]['items'][0]['environment_id'],self.env)

    def test_item_logs_keep_retries_isolated_and_allow_paging_past_500(self):
        envs=self.sync(1,[{'container_code':'env-1','name':'测试环境','group_name':'分组A','site':'MY'},
            {'container_code':'env-2','name':'第二环境','group_name':'分组A','site':'MY'}],version=1999999999)
        run,_=self.make_run(ids=envs);item=run['items'][0]['id'];other=run['items'][1]['id']
        with self.sessions() as db:
            attempts=[]
            for target,number in ((item,1),(other,1),(item,2)):
                a=MatrixAttempt(item_id=target,number=number,agent_id=1,token_hash='hash',fencing=number,lease_until=datetime.utcnow()+timedelta(minutes=1),status='failed')
                db.add(a);db.flush();attempts.append(a.id)
            for seq in range(1,504):
                # 旧日志没有 payload.item_id，仍能通过历史 attempt 关联。
                db.add(MatrixEvent(run_id=run['id'],attempt_id=attempts[0] if seq<300 else attempts[2],source_id=str(seq),seq=seq,kind='progress',payload={'stage':'collecting','message':str(seq)}))
            db.add(MatrixEvent(run_id=run['id'],attempt_id=attempts[1],source_id='other',seq=504,kind='progress',payload={'message':'其他店铺'}))
            db.add(MatrixEvent(run_id=run['id'],attempt_id=None,source_id='early',seq=505,kind='precheck.failed',payload={'item_id':item,'message':'尚未领取'}))
            db.commit()
        path=f"/hub-v5/runs/{run['id']}/events?item_id={item}"
        first=self.request('GET',path).json();self.assertEqual(len(first),500)
        self.assertEqual(first[0]['attempt_number'],1);self.assertEqual(first[-1]['attempt_number'],2)
        rest=self.request('GET',path+'&after_seq='+str(first[-1]['seq'])).json()
        self.assertEqual([e['seq'] for e in rest],[501,502,503,505])
        self.assertTrue(all(e['item_id']==item for e in first+rest))
        self.assertIsNone(rest[-1]['attempt_number'])
        detail=self.request('GET',f"/hub-v5/runs/{run['id']}?item_id={item}").json()
        self.assertEqual(len(detail['items']),1)
        self.assertEqual([a['number'] for a in detail['items'][0]['attempts']],[1,2])
        self.assertEqual(self.request('GET',path,uid=5).status_code,404)
        self.assertEqual(self.request('GET',path,uid=2).status_code,404)
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{run['id']}/events?item_id=999999").status_code,404)
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{run['id']}?item_id=999999").status_code,404)

    def test_progress_idempotency_keeps_server_item_attribution(self):
        from sqlalchemy import event

        run,_=self.make_run();item,creds=self.claim(run)
        payload={**creds,'source_id':'same-event','stage':'collecting','message':'开始采集'}
        run_columns = []

        def capture(_conn, cursor, statement, _params, _context, _executemany):
            if "FROM matrix_runs" in statement and cursor.description:
                run_columns.append({column[0].removeprefix("matrix_runs_") for column in cursor.description})

        event.listen(self.engine, "after_cursor_execute", capture)
        try:
            for _ in range(2):
                result=self.ar('POST',f'/agent/items/{item}/events',json=payload)
                self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.ar('POST',f'/agent/items/{item}/events',json={**payload,'message':'变更内容'}).status_code,409)
        finally:
            event.remove(self.engine, "after_cursor_execute", capture)
        self.assertEqual(run_columns, [{"id", "owner_id", "stop_requested"}] * 3)
        events=self.request('GET',f"/hub-v5/runs/{run['id']}/events?item_id={item}").json()
        progress=[e for e in events if e['kind']=='progress']
        self.assertEqual(len(progress),1);self.assertEqual(progress[0]['item_id'],item)

    def test_collect_commit_and_run_success(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        denied=self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'})
        self.assertEqual(denied.status_code,409)
        _,result=self.upload(item,creds,self.package());self.assertEqual(result.status_code,200,result.text)
        message='全部必需步骤及数据确认完成'
        with self.sessions() as db:
            db.get(MatrixItem,item).error='上次执行中断';db.commit()
        result=self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded','message':message})
        self.assertEqual(result.status_code,200,result.text)
        view=self.request('GET',f"/hub-v5/runs/{run['id']}").json();self.assertEqual(view['status'],'succeeded')
        self.assertIsNone(result.json()['error'])
        self.assertIsNone(view['items'][0]['error'])
        events=self.request('GET',f"/hub-v5/runs/{run['id']}/events?item_id={item}").json()
        self.assertEqual([e['payload']['message'] for e in events if e['kind']=='item.result'],[message])
        self.assertEqual(self.request('GET','/hub-v5/shops/metrics').json()['windows'][0]['ctr'],.1)
        with self.sessions() as db:self.assertIsNone(db.scalar(select(HubRuntimeLock)).matrix_item_id)

    def start_selected_collection(self, steps, **options):
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.update_state = {**device.update_state, 'collection_steps': True, 'split_products': True, 'ad_overview': True}
            device.capabilities = {**device.capabilities, 'shop.orders.collect': ['MY'], 'shop.settlements.collect': ['MY']}
            db.commit()
        preview = self.direct_manual_preview(collection_steps=steps, **options)
        self.assertEqual(preview['errors'], [])
        queued = self.direct_manual_run(preview, str(uuid4()))
        self.assertEqual(queued.status_code, 200, queued.text)
        return queued.json()['items'][0]

    def check_batch_sync(self, step, **options):
        ids = self.sync(1, [dict(name=f'店铺{i}', container_code=f'sync-{i}', site='MY') for i in range(3)], version=int(datetime.now().timestamp())+1)
        selected = [ids[0], ids[2]]
        run = self.start_selected_collection([step], environment_ids=selected, all_filtered=False, **options)
        with self.sessions() as db:
            config = db.get(MatrixRun, run['id']).frozen['config']
            self.assertEqual(config['collection_steps'], [step])
            self.assertEqual(config.get('ad_range'), options.get('ad_range'))
            targets = db.scalars(select(MatrixItem.environment_id).where(MatrixItem.run_id == run['id']))
            self.assertCountEqual(list(targets), selected)

    def test_ad_batch_sync(self):
        self.check_batch_sync('ads', ad_range=90)

    def test_order_batch_sync(self):
        self.check_batch_sync('orders')

    def test_ad_analysis_currency_scope_gaps_weighted_ratios(self):
        ids = self.sync(2, [dict(name=f'店铺{i}',container_code=f'ads-{i}',site='MY',group_name='广告组')
                            for i in range(3)])
        with self.sessions() as db:
            for i, identity in enumerate(ids):
                env=db.get(MatrixEnvironment,identity)
                shop=MatrixShop(environment_id=identity,company_id=1,site='MY',name=env.name,shop_type='cross_border')
                db.add(shop)
                db.flush()
                env.shop_id=shop.id
                def insert(day, cost, revenue, orders, owner=1):
                    db.add(MatrixAdDaily(company_id=1, owner_id=owner, matrix_shop_id=shop.id,
                        environment_id=identity, seller_id=str(i+1), stat_date=date(2026,12,day),
                        timezone='Asia/Kuala_Lumpur', currency='MYR' if i==2 else 'USD',
                        cost=cost, gross_revenue=revenue, sku_orders=orders, item_id=1, updated_at=datetime.utcnow()))
                insert(25, [10,30,900][i], [50,30,900][i], [1,4,90][i])
                insert(25, 200, 100, 10, owner=2)
                if not i:
                    insert(23, 2, 6, 1)
                    insert(27, 0, 0, 0)
            db.commit()
        url='/hub-v5/ads/analysis'
        args=dict(start='2026-12-25',end='2026-12-27',compare=ids)
        response=self.request('POST',url,json=args)
        self.assertEqual(response.status_code,200,response.text)
        result=response.json()
        self.assertEqual((len(result['rows']),result['summary']['active']),(3,2))
        self.assertEqual([result['summary'][k] for k in ('cost','cpo','roi')],[40,8,2])
        self.assertEqual(result['previous']['cost'],2)
        self.assertEqual(result['rows'][0]['share'],0.75)
        self.assertIsNone(result['rows'][-1]['cost'])
        self.assertEqual([p['cost'] for p in result['points']],[40,None,0])
        self.assertEqual(set(result['points'][0]['lines']),set(map(str,ids[:2])))
        for grain in ['week','month']:
            view=self.request('POST',url,json={**args,'grain':grain,'group':'广告组','ids':[ids[0]]}).json()
            self.assertEqual(len(view['points']),1)
            self.assertEqual(view['points'][0]['roi'],5)
        self.assertEqual(self.request('POST',url,json={**args,'currency':'MYR'}).json()['summary']['cost'],900)
        self.assertEqual(self.request('POST',url,json=args,uid=2).json()['rows'],[])
        self.assertEqual(self.request('POST',url,json={**args,'compare':list(range(1,12))}).status_code,422)
        self.assertEqual(self.request('POST',url+'/export',json=args).status_code,404)


    def test_ad_period_independent_of_settlement_and_old_device(self):
        self.assertEqual(self.operation(collection_steps=['ads'])['ad_range'], 30)
        options = dict(collection_steps=['orders','settlements','product_list','analysis','ads'],
                       ad_range=365, settlement_range=60)
        config = self.operation(**options)
        self.assertEqual((config['ad_range'], config['settlement_range']), (365,60))
        self.assertTrue(self.direct_manual_preview(collection_steps=['ads'])['errors'])
        run = self.start_selected_collection(options['collection_steps'],
                                             ad_range=365, settlement_range=60)
        with self.sessions() as db:
            frozen = db.get(MatrixRun,run['id']).frozen['config']
            self.assertEqual((frozen['ad_range'], frozen['settlement_range']), (365,60))

    def test_ad_overview_daily_finance_and_manual_priority(self):
        from app.models import FinanceAdCost, FinanceLink, FinanceShop, FinanceSyncJob
        from app import finance_match, finance_sync
        today = date.today()
        for days in (30, 7):
            run = self.start_selected_collection(['ads'], **({'ad_range': days} if days == 7 else {}))
            item, creds = self.claim(run)
            endpoint = f'/agent/items/{item}'
            bound = self.ar('POST', endpoint+'/environment-target', json=creds)
            shop = bound.json()['shop_id']
            rows = [dict(stat_date=(today-timedelta(days=i)).isoformat(), cost=str(days), sku_orders=1,
                         gross_revenue='30', roi='1', cost_per_order='30') for i in reversed(range(days+1))]
            body = dict(**creds, rows=rows, seller_id='123', currency='USD', timezone='Asia/Kuala_Lumpur',
                        balance='27.20' if days == 30 else '0.00')
            self.assertEqual(self.ar('POST', endpoint+'/ads', json={**body,'rows':rows[:-1]}).status_code, 422)
            if days == 7:
                self.assertEqual(self.ar('POST', endpoint+'/ads', json={**body,'seller_id':'987'}).status_code, 409)
            for _ in range(2):
                result = self.ar('POST', endpoint+'/ads', json=body)
                self.assertEqual(result.status_code, 200, result.text)
            status = self.ar('POST', endpoint+'/report', json={**creds,'status':'succeeded'})
            self.assertEqual(status.json()['status'], 'succeeded', status.text)
            historical = (today-timedelta(days=14)).isoformat()
            result = self.request('POST', '/hub-v5/ads/analysis', json={
                'start': historical, 'end': historical, 'ids': [self.env]})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(float(result.json()['rows'][0]['balance']), float(body['balance']))
            with self.sessions() as db:
                if days == 30:
                    self.assertIsNone(db.scalar(select(FinanceAdCost)))
                    key = finance_match.identity(db.get(MatrixEnvironment,self.env), db.get(MatrixShop,shop))
                    db.add(FinanceShop(id=87, company_id=1, name='广告店铺'))
                    db.add(FinanceLink(company_id=1, shop_id=87, matrix_shop_id=shop, environment_id=self.env,
                                       identity=key, created_by=1, sync_ads=True))
                    db.add(FinanceAdCost(company_id=1, shop_id=87, cost_date=today, currency='USD', amount=42))
                    job = FinanceSyncJob(company_id=1, shop_id=87, numbers=None)
                    db.add(job)
                    db.flush()
                    finance_sync.process(db, job)
                    db.commit()
                costs = {r.cost_date:r for r in db.scalars(select(FinanceAdCost))}
                self.assertEqual(len(costs),31)
                self.assertEqual(costs[today].amount,42)
                self.assertEqual(costs[today-timedelta(days=1)].amount,days)
                self.assertEqual(costs[today-timedelta(days=8)].amount,30)
        view = self.request('GET',f'/hub-v5/environments/{self.env}/ads?days=90')
        self.assertEqual(len(view.json()['items']),31)

    def standalone_analysis(self):
        data=self.analysis_package()
        header=data['header']
        header.pop('product_scope'); header.pop('on_sale_count')
        header.update(collection_kind='analysis_only',metrics={'gmv':'4.00'})
        header['sections']['products']='unsupported'
        data['products']=[dict(external_id=pid,impressions=imp,clicks=0,sales_count=1,gmv='2.00')
                          for pid,imp in [('0',0),('other',20)]]
        return data

    def test_independent_analysis_before_list_and_refresh(self):
        for step in ('analysis','product_list','analysis','product_list'):
            run=self.start_selected_collection([step])
            item,creds=self.claim(run)
            shop=self.bind(item,creds)
            data=self.standalone_analysis() if step=='analysis' else self.management_package()
            _,response=self.upload(item,creds,data)
            self.assertEqual(response.status_code,200,response.text)
            snap=response.json()
            self.assertEqual(snap['gmv'],'4.00')
            if snap['active'] is None:
                self.assertIsNone(snap['zero_exposure_ratio'])
            else:
                self.assertEqual((snap['active'],snap['traffic_covered'],snap['zero_exposure_ratio']),(2,1,1))
                detail=self.request('GET',f'/hub-v5/shops/{shop}/snapshots').json()
                rows={p['external_id']:p for p in detail['products']}
                self.assertEqual(rows['0']['impressions'],0)
                self.assertIsNone(rows['1']['impressions'])
                self.assertEqual(len(rows['0']['skus']),2)
                self.assertTrue(all(snap['section_observed_at'][k] for k in ('products','analysis')))
            self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'}).json()['status'],'succeeded')

    def test_list_survives_analysis_failure_and_retry(self):
        run=self.start_selected_collection(['product_list','analysis'])
        item,creds=self.claim(run)
        self.bind(item,creds)
        _,ok=self.upload(item,creds,self.management_package())
        self.assertEqual(ok.status_code,200,ok.text)
        data=self.standalone_analysis()
        data['products'][0].pop('clicks')
        _,bad=self.upload(item,creds,data)
        self.assertEqual(bad.status_code,422)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed'}).json()['status'],'partial_success')
        retry=f"/hub-v5/runs/{run['id']}/collection-retry"
        self.assertEqual(self.request('POST',retry,json={'item_id':item,'step':'analysis'}).status_code,200)
        item,creds=self.claim(run)
        _,ok=self.upload(item,creds,self.standalone_analysis())
        self.assertEqual(ok.json()['traffic_covered'],1)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'}).json()['status'],'succeeded')

    def test_selected_orders_publish_total_without_product_snapshot_and_retry_whole_run(self):
        old = self.direct_manual_preview(collection_steps=['orders'])
        self.assertTrue(any('更新连接器' in message for message in old['errors']))
        run = self.start_selected_collection(['orders'])
        item, creds = self.claim(run)
        path = f'/agent/items/{item}'
        retry = f"/hub-v5/runs/{run['id']}/collection-retry"
        self.assertEqual(self.ar('POST', path + '/settlements/prepare', json=creds).status_code, 403)
        failed = self.ar('POST', path + '/report', json={**creds, 'status': 'failed'})
        self.assertEqual(failed.json()['status'], 'failed')
        self.assertEqual(self.request('POST', retry, uid=2, json={}).status_code, 404)
        self.assertEqual(self.request('POST', retry, json={}).json(), {'queued': 1})
        self.assertEqual(self.request('POST', retry, json={}).status_code, 409)
        item, creds = self.claim(run)
        self.assertEqual(self.ar('POST', path + '/environment-target', json=creds).status_code, 200)
        file = {'file': ('orders.csv', b'Order ID,Created Time,Seller SKU,Quantity,Order Status\n')}
        metadata = {**creds, 'orders_total': 0, 'observed_at': datetime.now(timezone.utc).isoformat()}
        for _ in range(2):
            saved = self.ar('POST', path + '/orders/report', data=metadata, files=file)
            self.assertEqual(saved.status_code, 200, saved.text)
        finalized = self.ar('POST', path + '/report', json={**creds, 'status': 'failed', 'message': '回包丢失'})
        self.assertEqual(finalized.json()['status'], 'succeeded')
        run_path = f"/hub-v5/runs/{run['id']}"
        detail = self.request('GET', run_path, params={'item_id': item, 'include_flash_results': True}).json()
        self.assertEqual(detail['collection_steps'], ['orders'])
        self.assertEqual(detail['items'][0]['status'], 'succeeded')
        self.assertEqual(detail['items'][0]['collection_status'], 'not_requested')
        self.assertEqual(detail['items'][0]['result']['order_sync']['orders_total'], 0)
        history = self.request('GET', '/hub-v5/runs', params={'environment_id': self.env}).json()['items']
        saved_run = next(row for row in history if row['id'] == run['id'])
        self.assertEqual(saved_run['collection_steps'], ['orders'])
        self.assertEqual(saved_run['items'][0]['result']['order_sync'], detail['items'][0]['result']['order_sync'])
        environment = next(row for row in self.request('GET', '/hub-v5/environments').json()['items'] if row['id'] == self.env)
        self.assertEqual(environment['order_summary']['total'], 0)
        self.assertIsNone(environment['snapshot'])
        report = self.request('GET', f'/hub-v5/environments/{self.env}/orders').json()['report_sync']
        self.assertEqual(report['selected_steps'], ['orders'])
        self.assertEqual(report['status'], 'succeeded')

    def test_selected_settlement_completes_and_product_retry_resumes_existing_parts(self):
        run = self.start_selected_collection(['products', 'settlements'])
        item, creds = self.claim(run)
        path = f'/agent/items/{item}'
        shop = self.ar('POST', path + '/environment-target', json=creds).json()
        package = self.package(count=101)
        package['header']['identity'] = shop['identity']
        draft = {'content_hash': digest(package), 'part_count': 2, 'part_size': 100, 'header': package['header']}
        started = self.ar('POST', path + '/collections', json={**creds, **draft})
        self.assertEqual(started.status_code, 200, started.text)
        collection = f"{path}/collections/{started.json()['id']}"
        first = self.ar('PUT', collection + '/parts/0', json={**creds, 'products': package['products'][:100]})
        self.assertEqual(first.status_code, 200, first.text)
        self.ar('POST', path + '/collection-step', json={**creds, 'step': 'products', 'status': 'failed', 'message': '上传中断'})
        plan = self.ar('POST', path + '/settlements/prepare', json=creds)
        self.assertEqual(plan.status_code, 200, plan.text)
        window = plan.json()['windows'][0]
        xlsx = self.settlement_report([[window['end'].replace('-', '/'), 's1', 'MYR', '订单', '10000001', 'sku1', '1', '2']],
                                      window=(window['start'], window['end']))
        saved = self.ar('POST', path + '/settlements/batches/0', data=creds, files=xlsx)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(self.ar('POST', path + '/report', json={**creds, 'status': 'failed'}).json()['status'], 'partial_success')
        retry = f"/hub-v5/runs/{run['id']}/collection-retry"
        self.assertEqual(self.request('POST', retry, json={'item_id': item, 'step': 'products'}).json(), {'queued': 1})
        item, creds = self.claim(run)
        self.assertEqual(self.ar('POST', path + '/settlements/prepare', json=creds).status_code, 403)
        resumed = self.ar('POST', path + '/collections', json={**creds, **draft})
        self.assertEqual(resumed.json()['received_parts'], [0])
        self.assertEqual(resumed.json()['id'], started.json()['id'])
        self.assertEqual(self.ar('PUT', collection + '/parts/1', json={**creds, 'products': package['products'][100:]}).status_code, 200)
        self.assertEqual(self.ar('POST', collection + '/commit', json=creds).status_code, 200)
        outcome = self.ar('POST', path + '/report', json={**creds, 'status': 'succeeded'}).json()
        self.assertEqual(outcome['status'], 'succeeded')
        self.assertTrue(outcome['result']['settlement_sync']['complete'])

    def test_product_page_split_scope_and_capability(self):
        path = f'/hub-v5/environments/{self.env}/products/sync'
        headers = {'Authorization':f'Bearer {self.tokens[1]}', 'X-Matrix-Install-UUID':str(UUID(int=1)),
                   'Idempotency-Key':str(uuid4())}
        for supported in (False, True):
            beat = self.ar('POST','/agent/heartbeat',json={
                'install_uuid':str(UUID(int=1)), 'version':'5.7.0', 'hub_identity':'team-1', 'hub_connected':True,
                'capabilities':{'shop.collect':['MY']},
                'update_state':{'products_only':True,'collection_steps':True,'split_products':supported}})
            self.assertEqual(beat.status_code,200,beat.text)
            result = self.client.post(path,json={'scope':'both'},headers=headers)
            self.assertEqual(result.status_code,200 if supported else 422,result.text)
        run=self.request('GET',f"/hub-v5/runs/{result.json()['id']}").json()
        self.assertEqual(run['collection_steps'],['product_list','analysis'])
        item,creds=self.claim(run)
        for package in (self.management_package(), self.standalone_analysis()):
            target=self.ar('POST',f'/agent/items/{item}/environment-target',json=creds)
            package['header']['identity']=target.json()['identity']
            _,response=self.upload(item,creds,package)
            self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['zero_exposure_ratio'],1)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'}).json()['status'],'succeeded')

    def test_product_page_sync_from_empty_shop_and_retry_after_disconnect(self):
        path = f'/hub-v5/environments/{self.env}/products'
        self.assertEqual(self.request('GET', path).json(), {'snapshot':None, 'products':[], 'total':0})
        headers = {'Authorization':f'Bearer {self.tokens[1]}', 'X-Matrix-Install-UUID':str(UUID(int=1))}

        def start(key):
            return self.client.post(path + '/sync', json={}, headers={**headers, 'Idempotency-Key':key})

        old_agent = start('product-sync-test')
        self.assertEqual(old_agent.status_code, 422, old_agent.text)
        self.assertIn('更新本机连接器', old_agent.json()['detail'])
        beat = self.ar('POST', '/agent/heartbeat', json={
            'install_uuid':str(UUID(int=1)), 'version':'5.6.2', 'hub_identity':'team-1', 'hub_connected':True,
            'capabilities':{'shop.collect':['MY'], 'shop.collect.reports':['MY']}, 'update_state':{'products_only':True},
        })
        self.assertEqual(beat.status_code, 200, beat.text)
        for committed in (False, True):
            queued = start(str(uuid4()))
            self.assertEqual(queued.status_code, 200, queued.text)
            self.assertEqual(queued.json()['status'], 'queued')
            self.assertEqual(start('another-click').json(), queued.json())
            run_id = queued.json()['id']
            self.assertEqual(self.client.get(path + '/sync', headers=headers).json(), queued.json())
            self.assertEqual(self.request('GET', path + '/sync', uid=2).status_code, 404)
            run = self.request('GET', f'/hub-v5/runs/{run_id}').json()
            item = run['items'][0]['id']
            claim = self.ar('POST', f'/agent/items/{item}/claim', json={})
            self.assertEqual(claim.status_code, 200, claim.text)
            data = claim.json()
            self.assertTrue(data['config']['products_only'])
            self.assertNotIn('collect_reports', data['item']['result'])
            if committed:
                creds = {key:data[key] for key in ('claim_token','fencing')}
                target = self.ar('POST', f'/agent/items/{item}/environment-target', json=creds)
                self.assertEqual(target.status_code, 200, target.text)
                package = self.analysis_package()
                package['header']['identity'] = target.json()['identity']
                package['products'][0]['gmv'] = '3.50'
                snapshot_id, result = self.upload(item, creds, package)
                self.assertEqual(result.status_code, 200, result.text)
                products = self.request('GET', path).json()
                self.assertEqual(products['snapshot']['id'], snapshot_id)
                self.assertEqual(next(product['gmv'] for product in products['products'] if product['external_id'] == '0'), '3.50')
            with self.sessions() as db:
                db.get(MatrixAttempt, data['attempt_id']).lease_until = s.utcnow() - timedelta(seconds=1)
                db.commit()
                s.sweep(db)
                self.assertIsNone(db.scalar(select(HubRuntimeLock)).matrix_item_id)
            finished = self.client.get(path + '/sync', headers=headers).json()
            self.assertEqual(finished['status'], 'succeeded' if committed else 'failed')
            self.assertEqual(finished['snapshot_committed'], committed)

    def test_store_collection_saves_order_and_settlement_reports_after_products(self):
        from app.hub_v5.schemas import COLLECTION_REPORTS_CAPABILITY

        heartbeat = self.ar('POST', '/agent/heartbeat', json={
            'install_uuid':str(__import__('uuid').UUID(int=1)), 'version':'5.5.6',
            'hub_identity':'team-1', 'hub_connected':True,
            'capabilities':{'shop.collect':['MY'], COLLECTION_REPORTS_CAPABILITY:['MY']},
        })
        self.assertEqual(heartbeat.status_code, 200, heartbeat.text)
        self.assertTrue(heartbeat.json()['collection_reports'])
        path = f'/hub-v5/environments/{self.env}/orders'
        order_number = '586833254278268411'
        order_file = {'file': ('orders.csv', (
            'Order ID,Created Time,Seller SKU,Quantity,Order Status\n'
            f'{order_number},28/10/2026 19:52:56,A-M,2,已完成\n'
        ).encode())}
        for failure in ('reported', 'lease_expired', None):
            with self.subTest(failure=failure):
                run, _ = self.make_run()
                item, creds = self.claim(run)
                agent_path = f'/agent/items/{item}'
                self.assertTrue(self.request('GET', path).json()['report_sync']['collection_pending'])
                self.assertEqual(self.ar('POST', agent_path + '/orders/report', data=creds, files=order_file).status_code, 409)
                self.bind(item, creds)
                _, collected = self.upload(item, creds, self.package())
                self.assertEqual(collected.status_code, 200, collected.text)
                self.assertEqual(self.ar('POST', agent_path + '/settlements/prepare', json=creds).status_code, 409)
                saved = self.ar('POST', agent_path + '/orders/report', data=creds, files=order_file)
                self.assertEqual(saved.status_code, 200, saved.text)
                done = {**creds, 'status':'succeeded'}
                self.assertEqual(self.ar('POST', agent_path + '/report', json=done).status_code, 409)
                today = date(2026, 11, 24)
                with patch('app.hub_v5.settlements.report_today', return_value=today):
                    plan = self.ar('POST', agent_path + '/settlements/prepare', json=creds)
                self.assertEqual(plan.json(), {'windows':[{'start':'2026-08-27','end':'2026-11-24'}],'next_batch':0})
                if failure == 'reported':
                    result = self.ar('POST', agent_path + '/report', json={**creds, 'status':'failed', 'message':'结算报表导出失败'})
                    self.assertEqual(result.status_code, 200, result.text)
                elif failure == 'lease_expired':
                    with self.sessions() as db:
                        db.get(MatrixAttempt, db.get(MatrixItem, item).attempt_id).lease_until = s.utcnow()-timedelta(seconds=1)
                        db.commit()
                        s.sweep(db)
                else:
                    xlsx = self.settlement_report([['2026/11/24','s1','MYR','订单',order_number,'sku1','21.91','39.99']],
                                                  window=('2026-08-27','2026-11-24'))
                    batch = self.ar('POST', agent_path + '/settlements/batches/0', data=creds, files=xlsx)
                    self.assertEqual(batch.status_code, 200, batch.text)
                    result = self.ar('POST', agent_path + '/report', json=done)
                    self.assertEqual(result.status_code, 200, result.text)
                expected = 'partial_success' if failure else 'succeeded'
                current = self.request('GET', f"/hub-v5/runs/{run['id']}").json()['items'][0]
                self.assertEqual((current['status'], current['collection_status']), (expected, 'committed'))
                orders = self.request('GET', path).json()
                self.assertEqual(orders['report_sync']['status'], expected)
                self.assertTrue(orders['report_sync']['orders_saved'])
                self.assertIsNotNone(orders['synced_at'])
                self.assertEqual(orders['orders'][0]['order_number'], order_number)
                with self.sessions() as db:
                    self.assertIsNone(db.scalar(select(HubRuntimeLock)).matrix_item_id)
        self.assertEqual(orders['orders'][0]['totals'][0]['settlement'], '21.910000')

    def test_connector_registers_before_team_configuration_and_uses_erp_identity(self):
        with self.sessions() as db:
            db.delete(db.get(MatrixDevice,2));db.commit()
        payload={'install_uuid':str(__import__('uuid').UUID(int=2)),'version':'5.1.0','hub_connected':True}
        response=self.ar('POST','/agent/heartbeat',2,json=payload)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['hub_identity'],'')
        denied=self.request('PUT','/hub-v5/agents/2/connection',uid=5,json={'hub_identity':'foreign'})
        self.assertEqual(denied.status_code,404)
        configured=self.request('PUT','/hub-v5/agents/2/connection',json={'hub_identity':'team-1'})
        self.assertEqual(configured.status_code,200,configured.text)
        response=self.ar('POST','/agent/heartbeat',2,json=payload)
        self.assertEqual(response.json()['hub_identity'],'team-1')
        ids=self.sync(2,[{'container_code':'erp-configured','name':'ERP环境','site':'MY'}])
        self.assertEqual(len(ids),1)
        self.assertEqual(self.request('GET','/hub-v5/environments?q=ERP环境').json()['total'],1)

    def test_team_changes_invalidate_access_and_are_blocked_for_active_runs(self):
        run,_=self.make_run()
        blocked=self.request('PUT','/hub-v5/agents/1/connection',json={'hub_identity':'new-team'})
        self.assertEqual(blocked.status_code,409,blocked.text)
        with self.sessions() as db:
            db.get(MatrixRun,run['id']).status='cancelled';db.commit()
        changed=self.request('PUT','/hub-v5/agents/1/connection',json={'hub_identity':'new-team'})
        self.assertEqual(changed.status_code,200,changed.text)
        self.assertIsNone(changed.json()['sync_at'])
        self.assertEqual(self.request('GET','/hub-v5/environments').json()['total'],0)

    def local_request(self, method, path, agent=1, uid=1, **kwargs):
        return self.client.request(method, '/hub-v5'+path, headers={
            'Authorization':f'Bearer {self.tokens[uid]}',
            'X-Matrix-Install-UUID':str(__import__('uuid').UUID(int=agent))}, **kwargs)

    def test_local_device_limits_lists_metrics_exports_and_commands(self):
        other=self.sync(2,[{'container_code':'other-pc','name':'另一台电脑','group_name':'其他分组','site':'MY'}])[0]
        own,_=self.make_run()
        foreign,_=self.make_run(plan=self.plan(agent=2,environment_ids=[other]))
        response=self.local_request('GET','/local-device')
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['id'],1)
        self.assertEqual([d['id'] for d in self.local_request('GET','/agents').json()],[1])
        envs=self.local_request('GET','/environments').json()
        self.assertEqual([e['id'] for e in envs['items']],[self.env])
        self.assertEqual(envs['groups'],['分组A'])
        self.assertEqual(self.local_request('GET','/shops/metrics').json()['total'],1)
        records=list(csv.reader(io.StringIO(self.local_request('GET','/exports').text.lstrip('\ufeff'))))
        self.assertEqual(len(records),2)
        self.assertNotIn('另一台电脑',str(records))
        self.assertEqual([r['id'] for r in self.local_request('GET','/runs').json()['items']],[own['id']])
        self.assertEqual(self.local_request('GET',f"/runs/{foreign['id']}").status_code,404)
        self.assertTrue(all(p['agent_id']==1 for p in self.local_request('GET','/plans').json()))
        self.assertEqual(self.local_request('GET','/environments?agent_id=2').json()['total'],0)
        self.assertEqual(self.local_request('POST','/agents/2/commands',json={'kind':'refresh'}).status_code,404)
        self.assertEqual(self.local_request('POST','/agents/1/commands',json={'kind':'refresh'}).status_code,200)

    def test_local_device_rejects_other_accounts_unknown_and_revoked_installations(self):
        for agent,uid in ((1,2),(3,1),(999,1)):
            response=self.local_request('GET','/local-device',agent=agent,uid=uid)
            self.assertEqual(response.status_code,403,response.text)
        with self.sessions() as db:
            db.get(HubAgent,1).is_active=False;db.commit()
        self.assertEqual(self.local_request('GET','/environments').status_code,403)
        self.assertEqual(self.request('GET','/hub-v5/local-device').status_code,422)

    def test_local_device_without_environments_never_falls_back_to_another_computer(self):
        listed=self.local_request('GET','/environments',agent=2).json()
        self.assertEqual((listed['total'],listed['items'],listed['groups']),(0,[],[]))
        self.assertEqual(self.local_request('GET','/shops/metrics',agent=2).json()['total'],0)
        self.assertEqual(self.request('GET','/hub-v5/environments').json()['total'],1)

    def test_local_device_executes_shared_environment_on_this_computer_only(self):
        self.sync(2,[{'container_code':'env-1','name':'共享环境','site':'MY'}])
        payload={'tasks':['shop.collect'],'environment_ids':[self.env]}
        scoped=self.local_request('POST','/manual/preview',agent=2,json=payload)
        self.assertEqual(scoped.status_code,200,scoped.text)
        self.assertEqual([b['agent_id'] for b in scoped.json()['batches']],[2])
        other=self.request('POST','/hub-v5/manual/preview',json=payload).json()['batches'][0]
        self.assertEqual(other['agent_id'],1)
        response=self.client.post('/hub-v5/manual/runs',headers={'Authorization':f'Bearer {self.tokens[1]}',
            'X-Matrix-Install-UUID':str(__import__('uuid').UUID(int=2)),'Idempotency-Key':'local-device-replay'},
            json={'previews':[{'preview_token':other['preview_token'],'expected_revision':other['revision']}]})
        self.assertEqual(response.status_code,404,response.text)

    def test_reauthorization_preserves_installation_only_after_previous_grant_is_revoked(self):
        self.agent_tokens[4]='d'*48
        with self.sessions() as db:
            db.add(HubAgent(id=4,company_id=1,user_id=1,name='重新授权',platform='macos',is_active=True,
                token_hash=hashlib.sha256(self.agent_tokens[4].encode()).hexdigest(),last_seen_at=datetime.utcnow()))
            db.commit()
        payload={'install_uuid':str(__import__('uuid').UUID(int=1)),'version':'5.1.0','hub_connected':True}
        self.assertEqual(self.ar('POST','/agent/heartbeat',4,json=payload).status_code,409)
        with self.sessions() as db:
            db.get(HubAgent,1).is_active=False;db.commit()
        response=self.ar('POST','/agent/heartbeat',4,json=payload)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['hub_identity'],'')
        with self.sessions() as db:
            self.assertFalse(db.scalar(select(MatrixAccess).where(MatrixAccess.agent_id==1)).available)

    def test_scope_and_directed_claim(self):
        run,_=self.make_run()
        self.assertEqual(self.ar('POST',f"/agent/items/{run['items'][0]['id']}/claim",2,json={}).status_code,404)
        self.assertIn(self.ar('POST',f"/agent/items/{run['items'][0]['id']}/claim",3,json={}).status_code,(403,404))
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{run['id']}",uid=2).status_code,404)
        self.assertEqual(self.request('GET','/hub-v5/environments',uid=5).json()['total'],0)
        self.assertEqual(self.request('GET','/hub-v5/environments',uid=4).status_code,403)

    def test_outdated_connector_capability_error_explains_upgrade(self):
        plan=self.plan()
        with self.sessions() as db:
            db.get(MatrixDevice,1).capabilities={};db.commit()
        result=self.request('POST',f"/hub-v5/plans/{plan['id']}/preview",json={})
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(any('马来西亚站店铺采集' in message and '更新或重启连接器' in message for message in result.json()['errors']))

    def test_only_my_cross_border_preview_even_when_device_advertises_id(self):
        plan=self.plan()
        ids=self.sync(1,[{'container_code':'id-env','name':'印尼店','site':'ID'}],version=1999999999)
        result=self.request('POST',f"/hub-v5/operations/{plan['operation_id']}/preview",json={'agent_id':1,'environment_ids':ids})
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(any('仅支持马来西亚（MY）跨境店' in message for message in result.json()['errors']))
        self.assertEqual(self.request('GET','/hub-v5/environments?executable=ready').json()['total'],0)

    def test_executability_filter_checks_capability_pause_and_busy(self):
        self.assertEqual(self.request('GET','/hub-v5/environments?executable=ready').json()['total'],1)
        with self.sessions() as db:
            device=db.get(MatrixDevice,1);device.capabilities={};db.commit()
        self.assertEqual(self.request('GET','/hub-v5/environments?executable=ready').json()['total'],0)
        self.assertEqual(self.request('GET','/hub-v5/environments?executable=blocked').json()['total'],1)
        self.beat()
        with self.sessions() as db:
            db.get(MatrixDevice,1).local_paused=True;db.commit()
        self.assertEqual(self.request('GET','/hub-v5/environments?executable=ready').json()['total'],0)
        self.beat()
        run,_=self.make_run();self.claim(run)
        self.assertEqual(self.request('GET','/hub-v5/environments?executable=ready').json()['total'],0)

    def test_shop_details_support_search_and_page_size_without_product_export(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        package=self.analysis_package()
        self.assertEqual(self.upload(item,creds,package)[1].status_code,200)
        first=self.request('GET',f'/hub-v5/shops/{shop}/snapshots?page_size=1').json()
        second=self.request('GET',f'/hub-v5/shops/{shop}/snapshots?page_size=1&page=2').json()
        self.assertEqual(first['total'],2)
        self.assertEqual(len(first['products']),1)
        self.assertNotEqual(first['products'][0]['external_id'],second['products'][0]['external_id'])
        found=self.request('GET',f'/hub-v5/shops/{shop}/snapshots',params={'q':first['products'][0]['external_id']}).json()
        self.assertEqual(found['products'],first['products'])
        self.assertEqual(self.request('GET',f'/hub-v5/shops/{shop}/export').status_code,404)

    def test_shop_history_counts_distinct_orders_by_platform_sku_in_current_environment(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        package=self.analysis_package()
        sku_a,sku_b,sku_c,sku_d=('1730066930325883700','1730066930325883701','1730066930325883702','1730066930325883703')
        for product,sku_ids in zip(package['products'],((sku_a,sku_b),(sku_c,sku_d))):
            for sku,sku_id in zip(product['skus'],sku_ids):
                sku['external_id']=sku_id
        self.assertEqual(self.upload(item,creds,package)[1].status_code,200)
        other_env=self.sync(2,[{'container_code':'other-env','name':'另一环境','site':'MY'}])[0]
        with self.sessions() as db:
            db.get(MatrixEnvironment,other_env).shop_id=shop
            db.commit()
        snapshot=f'/hub-v5/shops/{shop}/snapshots'
        def products(env=self.env, **params):
            response=self.request('GET',snapshot,params={'environment_id':env,**params})
            self.assertEqual(response.status_code,200,response.text)
            return [p['historical_order_count'] for p in response.json()['products']]
        def import_orders(env, text, *, with_ids=True):
            header='Order ID,Created Time,Seller SKU,Quantity,Order Status'+(',SKU ID' if with_ids else '')
            response=self.request('POST',f'/hub-v5/environments/{env}/orders/import',
                files={'file':('orders.csv',(header+'\n'+text).encode())})
            self.assertEqual(response.status_code,200,response.text)
            return response.json()
        self.assertEqual(products(),[None,None])
        full=f'100,22/11/2026 19:52:56,SHARED,1,已完成,{sku_a}\n100,22/11/2026 19:52:56,SHARED,2,已完成,{sku_b}\n101,23/11/2026 19:52:56,SHARED,3,待发货,{sku_b}\n'
        self.assertEqual(import_orders(self.env,full)['created'],2)
        self.assertEqual(import_orders(self.env,full)['unchanged'],2)
        import_orders(other_env,f'100,22/11/2026 19:52:56,SHARED,1,已完成,{sku_c}\n')
        self.assertEqual(products(),[2,0])
        self.assertEqual(products(other_env),[0,1])
        self.assertEqual(products(sort_by='historical_order_count',sort_order='asc',page_size=1),[0])
        self.assertEqual(import_orders(self.env,'100,22/11/2026 19:52:56,SHARED,3,已完成\n',with_ids=False)['unchanged'],1)
        import_orders(self.env,'102,24/11/2026 19:52:56,SHARED,1,已完成\n',with_ids=False)
        self.assertEqual(products(),[2,None])

    def test_shop_details_sort_all_products_before_paging_with_unknowns_last(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        package=self.analysis_package()
        self.assertEqual(self.upload(item,creds,package)[1].status_code,200)
        path=f'/hub-v5/shops/{shop}/snapshots'
        snapshot_id=self.request('GET',path).json()['snapshot']['id']
        with self.sessions() as db:
            part=db.scalar(select(MatrixPart).where(MatrixPart.kind=='collection',MatrixPart.parent_id==snapshot_id))
            products=[]
            for index,value in enumerate((9,100,0,None,100)):
                product=copy.deepcopy(package['products'][0])
                product.update(external_id=f'product-{index}',name='可搜索商品',
                    **{key:value for key in ('sales_count','clicks')},
                    gmv=str(value) if value is not None else None,
                    impressions=(3,100,100,None,1000)[index])
                product['clicks']=(1,33,0,None,33)[index]
                products.append(product)
            products.append({**products[0], 'external_id':'other-product', 'name':'另一款商品', 'sales_count':500})
            products.append({**products[0], 'external_id':'inactive-product', 'active':False, 'sales_count':1000})
            part.payload=products;db.commit()
        expected={
            'sales_count':([1,4,0,2,3], [2,0,1,4,3]),
            'gmv':([1,4,0,2,3], [2,0,1,4,3]),
            'impressions':([4,1,2,0,3], [0,1,2,4,3]),
            'clicks':([1,4,0,2,3], [2,0,1,4,3]),
            'ctr':([0,1,4,2,3], [2,4,1,0,3]),
        }
        for key,orders in expected.items():
            for direction,indices in zip(('desc','asc'),orders):
                with self.subTest(sort_by=key,sort_order=direction):
                    ids=[]
                    for page in (1,2,3):
                        response=self.request('GET',path,params={
                            'sort_by':key,'sort_order':direction,'page_size':2,'page':page,'q':'可搜索',
                        })
                        self.assertEqual(response.status_code,200,response.text)
                        self.assertEqual(response.json()['total'],5)
                        ids.extend(p['external_id'] for p in response.json()['products'])
                    self.assertEqual(ids,[f'product-{i}' for i in indices])
        default=self.request('GET',path).json()['products']
        self.assertEqual([p['external_id'] for p in default],['other-product','product-1','product-4','product-0','product-2','product-3'])
        self.assertEqual(self.request('GET',path,params={'sort_by':'name'}).status_code,422)
        self.assertEqual(self.request('GET',path,params={'sort_order':'unknown'}).status_code,422)

    def test_unknown_timezone_is_validation_error(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        package=self.package();package['header']['timezone']='Invalid/Zone'
        response=self.ar('POST',f'/agent/items/{item}/collections',json={**creds,'content_hash':digest(package),'part_count':1,'header':package['header']})
        self.assertEqual(response.status_code,422,response.text)

    def test_run_idempotency_and_preview_revision(self):
        plan=self.plan();run,data=self.make_run(plan,key='same-run-key')
        response=self.client.post(f"/hub-v5/plans/{plan['id']}/runs",json=data,headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':'same-run-key'})
        self.assertEqual(response.json()['id'],run['id'])
        response=self.client.post(f"/hub-v5/plans/{plan['id']}/runs",json={**data,'expected_revision':99},headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':'same-run-key'})
        self.assertEqual(response.status_code,409)
        changed=self.request('PATCH',f"/hub-v5/plans/{plan['id']}",json={'name':'改名','agent_id':1,'operation_id':plan['operation_id'],'environment_ids':[self.env],'expected_revision':1})
        self.assertEqual(changed.status_code,200,changed.text)
        response=self.client.post(f"/hub-v5/plans/{plan['id']}/runs",json=data,headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':'new-run-key'})
        self.assertEqual(response.status_code,409)

    def test_missing_directory_part_preserves_access(self):
        row=self.ar('POST','/agent/environment-syncs',json={'snapshot_key':str(uuid4()),'hub_identity':'team-1','version':1999999999,'expected_count':0,'part_count':1}).json()
        self.assertEqual(self.ar('POST',f"/agent/environment-syncs/{row['id']}/commit",json={}).status_code,409)
        self.assertEqual(self.request('GET','/hub-v5/environments').json()['total'],1)

    def test_renew_uses_run_metadata_and_refreshes_linked_upload_lease(self):
        from sqlalchemy import event

        run, _ = self.make_run(self.plan(listing=True))
        item_id, credentials = self.claim(run)
        now = s.utcnow()
        initial_expiry = now + timedelta(seconds=30)
        with self.sessions() as db:
            item = db.get(MatrixItem, item_id)
            attempt_id = item.attempt_id
            db.get(MatrixAttempt, attempt_id).lease_until = initial_expiry
            upload = HubUploadTask(company_id=item.company_id, created_by=1, agent_id=1, matrix_item_id=item_id,
                export_filename="renew.xlsx", status="running", lease_expires_at=initial_expiry)
            db.add(upload)
            db.flush()
            upload_id = upload.id
            item.upload_task_id = upload_id
            db.scalar(select(HubRuntimeLock).where(HubRuntimeLock.matrix_item_id == item_id)).task_id = upload_id
            db.commit()

        columns = []
        def capture(_conn, cursor, statement, _params, _context, _executemany):
            if "FROM matrix_runs" in statement and cursor.description:
                columns.append({column[0].removeprefix("matrix_runs_") for column in cursor.description})

        event.listen(self.engine, "after_cursor_execute", capture)
        try:
            for seconds in (0, 15):
                renewed_at = now + timedelta(seconds=seconds)
                with patch.object(s, "utcnow", return_value=renewed_at):
                    response = self.ar("POST", f"/agent/items/{item_id}/renew", json=credentials)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {"stop_requested": False, "lease_seconds": 90})
        finally:
            event.remove(self.engine, "after_cursor_execute", capture)

        self.assertEqual(columns, [{"id", "owner_id", "stop_requested"}] * 2)
        expected_expiry = now + timedelta(seconds=105)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixAttempt, attempt_id).lease_until, expected_expiry)
            self.assertEqual(db.get(HubUploadTask, upload_id).lease_expires_at, expected_expiry)

    def test_old_fence_cannot_report(self):
        run,_=self.make_run();item,creds=self.claim(run)
        with self.sessions() as db:
            attempt=db.get(MatrixAttempt,db.get(MatrixItem,item).attempt_id);attempt.lease_until=datetime.utcnow()-timedelta(seconds=1);db.commit()
        r=self.ar('POST',f'/agent/items/{item}/renew',json=creds);self.assertEqual(r.status_code,409)
        self.ar('GET','/agent/queue')
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{run['id']}").json()['status'],'awaiting_attention')
        with self.sessions() as db:self.assertEqual(db.scalar(select(HubRuntimeLock)).matrix_item_id,item)

    def test_zero_does_not_overwrite_1038(self):
        run,_=self.make_run();item,creds=self.claim(run);shop=self.bind(item,creds)
        package=self.package()
        cid,result=self.upload(item,creds,package);self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            old=db.get(MatrixCollection,cid);header=copy.deepcopy(old.header);header['expected_count']=1038;old.header=header;db.commit()
        _,result=self.upload(item,creds,self.package(0,empty_verified=False,total_verified=False))
        self.assertEqual(result.status_code,422)
        with self.sessions() as db:self.assertEqual(db.get(MatrixShop,shop).snapshot_id,cid)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'}).status_code,409)

    def test_verified_empty_shop_can_publish(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        _,result=self.upload(item,creds,self.package(0,empty_verified=True));self.assertEqual(result.status_code,200,result.text)
        self.assertIsNone(result.json()['ctr']);self.assertEqual(result.json()['active'],0)

    def test_orders_are_separate_from_pending_shipments_and_preserve_unknown(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        for orders,total in ((None,None),(0,0),(37,1791)):
            with self.subTest(orders=orders,total=total):
                package=self.package()
                package['header']['metrics']={'orders_to_ship':5}
                if orders is not None:package['header']['metrics']['orders']=orders
                if total is not None:package['header']['metrics']['orders_total']=total
                _,result=self.upload(item,creds,package)
                self.assertEqual(result.status_code,200,result.text)
                self.assertEqual(result.json().get('orders'),orders)
                self.assertEqual(result.json().get('orders_total'),total)
                rows=self.request('GET','/hub-v5/environments').json()['items']
                self.assertEqual(rows[0]['snapshot'].get('orders'),orders)
                self.assertEqual(rows[0]['snapshot'].get('orders_total'),total)
                self.assertEqual(rows[0]['snapshot']['orders_to_ship'],5)

    def test_orders_reject_negative_fractional_and_nonfinite_counts(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        for metric in ('orders','orders_total'):
            for value in (-1,'1.5','NaN','Infinity','unknown'):
                with self.subTest(metric=metric,value=value):
                    package=self.package();package['header']['metrics']={metric:value}
                    response=self.ar('POST',f'/agent/items/{item}/collections',json={**creds,
                        'content_hash':digest(package),'part_count':1,'header':package['header']})
                    self.assertEqual(response.status_code,422,response.text)

    def test_snapshot_digest_and_conflicting_parts(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        p=self.package();row=self.ar('POST',f'/agent/items/{item}/collections',json={**creds,'content_hash':'a'*64,'part_count':1,'header':p['header']}).json()
        path=f"/agent/items/{item}/collections/{row['id']}"
        self.assertEqual(self.ar('PUT',path+'/parts/0',json={**creds,'products':p['products']}).status_code,200)
        self.assertEqual(self.ar('PUT',path+'/parts/0',json={**creds,'products':[]}).status_code,409)
        self.assertEqual(self.ar('POST',path+'/commit',json=creds).status_code,422)

    def test_collection_strips_legacy_sku_specs_after_validating_three_parts(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        package=self.package(count=426)
        product=package['products'][412]
        product['name']=' 商品名称 \u3000'
        product['skus']=[{'external_id':'sku-412','name':' 颜色 - 尺码\t','seller_sku':' SKU-412 ',
            'stock':1,'price':'12.50','currency':'MYR'}]
        response=self.ar('POST',f'/agent/items/{item}/collections',json={**creds,
            'content_hash':digest(package),'part_count':3,'header':package['header']})
        self.assertEqual(response.status_code,200,response.text)
        cid=response.json()['id'];path=f'/agent/items/{item}/collections/{cid}'
        for number in range(3):
            response=self.ar('PUT',f'{path}/parts/{number}',json={**creds,'products':package['products'][number*200:(number+1)*200]})
            self.assertEqual(response.status_code,200,response.text)
        response=self.ar('POST',path+'/commit',json=creds)
        self.assertEqual(response.status_code,200,response.text)
        response=self.ar('PUT',path+'/parts/2',json={**creds,'products':package['products'][400:]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.ar('POST',path+'/commit',json=creds).status_code,200)
        with self.sessions() as db:
            saved=db.scalar(select(MatrixPart).where(MatrixPart.kind=='collection',MatrixPart.parent_id==cid,MatrixPart.number==2)).payload[12]
            expected=copy.deepcopy(product)
            del expected['skus'][0]['name']
            self.assertEqual(saved,expected)
            self.assertEqual(db.get(MatrixCollection,cid).status,'committed')

    def finish_listing_fixture(self, db, item_id, *, key="stub", size=100, days=7):
        from app.supply_worker import prepare_job

        job = db.get(SupplyJob, db.get(MatrixItem, item_id).supply_job_id)
        prepare_job(db, job)
        job.state = "completed"
        job.output_key, job.output_size, job.output_sha256 = key, size, "a" * 64
        job.output_expires_at = s.utcnow() + timedelta(days=days)
        db.commit()
        return job

    def test_listing_preparation_reads_only_needed_columns_after_enqueue(self):
        from sqlalchemy import event

        run, _ = self.make_run(self.plan(listing=True))
        item_id, credentials = self.claim(run)
        self.bind(item_id, credentials)
        path = f"/agent/items/{item_id}/listing-preparations"
        first = self.ar("POST", path, json=credentials)
        self.assertEqual(first.status_code, 200, first.text)
        job_id = first.json()["job_id"]
        progress = {"links_done": 3, "links_total": 10}
        with self.sessions() as db:
            job = db.get(SupplyJob, job_id)
            job.state, job.progress = "running", progress
            db.commit()

        run_columns, job_columns = [], []

        def capture(_conn, cursor, statement, _params, _context, _executemany):
            if cursor.description and "FROM matrix_runs" in statement:
                run_columns.append({column[0].removeprefix("matrix_runs_") for column in cursor.description})
            if cursor.description and "FROM supply_jobs" in statement:
                job_columns.append({column[0].removeprefix("supply_jobs_") for column in cursor.description})

        event.listen(self.engine, "after_cursor_execute", capture)
        try:
            for _ in range(2):
                poll = self.ar("POST", path, json=credentials)
                self.assertEqual(poll.status_code, 200, poll.text)
                self.assertEqual(poll.json(), {"status": "running", "job_id": job_id, "progress": progress})
            self.assertEqual(job_columns, [{"id", "state", "progress", "error"}] * 2)

            with self.sessions() as db:
                job = self.finish_listing_fixture(db, item_id)
                template_name = job.snapshot["template"]["name"]
            job_columns.clear()

            ready = self.ar("POST", path, json=credentials)
            self.assertEqual(ready.status_code, 200, ready.text)
            self.assertEqual(ready.json()["expected_count"], 10)
            self.assertEqual(ready.json()["sha256"], "a" * 64)
            self.assertEqual(self.ar("POST", path, json=credentials).json(), ready.json())
            self.assertEqual(job_columns, [
                {"id", "state", "progress", "error"},
                {"template_id", "output_sha256", "output_size", "output_expires_at", "output_key", "output_deleted_at", "template_name", "link_count"},
            ] * 2)
            self.assertEqual(run_columns, [{"id", "owner_id", "stop_requested"}, {"company_id", "tasks"}] * 4)
        finally:
            event.remove(self.engine, "after_cursor_execute", capture)

        with self.sessions() as db:
            tasks = db.scalars(select(HubUploadTask).where(HubUploadTask.matrix_item_id == item_id)).all()
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0].template_name, template_name)

    def test_matrix_worker_enqueues_waiting_supply_after_active_job_finishes(self):
        from app.hub_v5.worker import cycle

        run, _ = self.make_run(self.plan(listing=True))
        item_id, credentials = self.claim(run)
        self.bind(item_id, credentials)
        with self.sessions() as db:
            active = SupplyJob(company_id=1, user_id=1, template_id=1, category_catalog_id=1,
                idempotency_key="active-supply", request_hash="active", state="running")
            db.add(active)
            db.flush()
            active_id = active.id
            db.commit()

        waiting = self.ar("POST", f"/agent/items/{item_id}/listing-preparations", json=credentials)
        self.assertEqual(waiting.status_code, 200, waiting.text)
        self.assertEqual(waiting.json(), {"status": "waiting_supply"})
        with self.sessions() as db:
            db.get(SupplyJob, active_id).state = "completed"
            db.commit()

        cycle(factory=self.sessions)
        with self.sessions() as db:
            item = db.get(MatrixItem, item_id)
            self.assertEqual(item.stage, "generating_file")
            self.assertEqual(db.get(SupplyJob, item.supply_job_id).state, "queued")

    def test_listing_enqueues_reference_and_keeps_unknown_submission_guard(self):
        plan=self.plan(listing=True);run,_=self.make_run(plan);item,creds=self.claim(run);self.bind(item,creds)
        prep=self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        self.assertEqual(prep.status_code,200,prep.text)
        with self.sessions() as db:
            job=db.get(SupplyJob,prep.json()['job_id'])
            self.assertEqual(job.checkpoint, {})
            self.assertNotIn('candidates', job.snapshot)
            self.assertEqual(db.query(SupplyJobMaterial).count(), 0)
            self.finish_listing_fixture(db, item)
        prep=self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        self.assertEqual(prep.status_code,200,prep.text)
        self.assertEqual(prep.json()['expected_count'],10)
        intent=self.ar('POST',f'/agent/items/{item}/submission',json=creds)
        self.assertEqual(intent.status_code,200,intent.text)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/submission',json=creds).status_code,409)
        result=self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed','message':'回执丢失'})
        self.assertEqual(result.json()['status'],'awaiting_attention')
        self.assertEqual(result.json()['error'],'回执丢失')
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(HubRuntimeLock)).matrix_item_id,item)
        response=self.request('POST',f'/hub-v5/run-items/{item}/resolve',json={'action':'retry'})
        self.assertEqual(response.status_code,409,response.text)

    def test_retry_uses_valid_original_file_when_submission_never_started(self):
        run,_=self.make_run(self.plan(listing=True));item,creds=self.claim(run);self.bind(item,creds)
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        with self.sessions() as db:
            job_id=self.finish_listing_fixture(db, item).id
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed','message':'尚未提交'})
        with self.sessions.begin() as db:
            db.get(SupplyJob,job_id).output_expires_at = s.utcnow() - timedelta(seconds=1)
        path=f'/hub-v5/run-items/{item}/resolve'
        self.assertEqual(self.request('POST',path,json={'action':'retry'}).status_code,410)
        with self.sessions.begin() as db:
            db.get(SupplyJob,job_id).output_expires_at = s.utcnow() + timedelta(days=1)
        detail=self.request('GET',f"/hub-v5/runs/{run['id']}").json()['items'][0]
        self.assertTrue(detail['can_retry_listing'])
        request={'action':'retry','revision':detail['listing_retry_revision']}
        response=self.request('POST',path,json=request)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.request('POST',path,json=request).status_code,409)
        with self.sessions() as db:
            row=db.get(MatrixItem,item)
            self.assertEqual(row.supply_job_id,job_id)
            self.assertEqual(db.get(HubUploadTask,row.upload_task_id).export_sha256,'a'*64)
        with self.sessions.begin() as db:
            db.get(SupplyJob,job_id).output_expires_at=s.utcnow()-timedelta(seconds=1)
        run_path=f"/hub-v5/runs/{run['id']}"
        _,fresh=self.claim(self.request('GET',run_path).json());self.bind(item,fresh)
        base=f'/agent/items/{item}'
        self.assertEqual(self.ar('POST',base+'/listing-preparations',json=fresh).status_code,410)
        self.assertEqual(self.ar('POST',base+'/submission',json=fresh).status_code,409)
        self.ar('POST',base+'/report',json={**fresh,'status':'failed'})
        self.assertFalse(self.request('GET',run_path).json()['items'][0]['can_retry_listing'])
        with self.sessions() as db:
            self.assertEqual(db.query(SupplyJob).count(),1)

    def test_listing_retry_recovers_completed_file_before_upload_record(self):
        run,_=self.make_run(self.plan(listing=True));item,first=self.claim(run);self.bind(item,first)
        base=f'/agent/items/{item}'
        self.ar('POST',base+'/listing-preparations',json=first)
        with self.sessions() as db:
            job_id=self.finish_listing_fixture(db,item).id
            row=db.get(MatrixItem,item)
            self.assertIsNone(row.upload_task_id)
            db.get(MatrixAttempt,row.attempt_id).lease_until=s.utcnow()-timedelta(seconds=1)
            row.result={**row.result,'collection_retry_steps':['products']}
            db.commit()
        self.ar('GET','/agent/queue')
        run_path=f"/hub-v5/runs/{run['id']}"
        detail=self.request('GET',run_path).json()['items'][0]
        self.assertEqual(detail['submission'],'not_started')
        self.assertTrue(detail['can_retry_listing'])
        request={'action':'retry','revision':detail['listing_retry_revision']}
        retry_path=f'/hub-v5/run-items/{item}/resolve'
        response=self.request('POST',retry_path,json=request)
        self.assertEqual(response.status_code,200,response.text)
        self.assertNotIn('collection_retry_steps',response.json()['result'])
        self.assertFalse(self.request('GET',run_path).json()['items'][0]['can_retry_listing'])
        _,second=self.claim(self.request('GET',run_path).json());self.bind(item,second)
        self.assertEqual(self.ar('POST',base+'/submission',json=first).status_code,409)
        ready=self.ar('POST',base+'/listing-preparations',json=second)
        self.assertEqual(ready.status_code,200,ready.text)
        self.assertEqual(ready.json()['sha256'],'a'*64)
        with self.sessions() as db:
            row=db.get(MatrixItem,item)
            self.assertEqual(row.supply_job_id,job_id)
            self.assertEqual(db.query(SupplyJob).count(),1)
            self.assertEqual(db.query(MatrixAttempt).filter_by(item_id=item).count(),2)
        self.ar('POST',base+'/report',json={**second,'status':'failed','message':'解析超时'})
        self.assertEqual(self.request('POST',retry_path,json=request).status_code,409)

    def test_listing_retry_reattaches_running_generation_or_requeues_known_pre_excel_failure(self):
        run,_=self.make_run(self.plan(listing=True,tasks=['listing.catalog']));item,creds=self.claim(run)
        self.bind(item,creds)
        base=f'/agent/items/{item}'
        run_path=f"/hub-v5/runs/{run['id']}"
        retry_path=f'/hub-v5/run-items/{item}/resolve'
        job_id=self.ar('POST',base+'/listing-preparations',json=creds).json()['job_id']
        for requeue in (False,True):
            with self.subTest(requeue=requeue):
                if requeue:
                    from asyncio import run as execute_job
                    from app import supply_worker

                    job,epoch,owner=supply_worker.claim_job(self.sessions)
                    self.assertEqual(job,job_id)
                    with patch('app.supply_worker.build_workbook',side_effect=RuntimeError('临时生成故障')):
                        execute_job(supply_worker.run_job(job,epoch,owner,self.sessions))
                    with self.sessions() as db:
                        self.assertTrue(db.get(SupplyJob,job_id).progress['listing_generation_retryable'])
                self.ar('POST',base+'/report',json={**creds,'status':'failed','message':'货盘中断'})
                detail=self.request('GET',run_path).json()['items'][0]
                self.assertTrue(detail['can_retry_listing'])
                result=self.request('POST',retry_path,json={'action':'retry','revision':detail['listing_retry_revision']})
                self.assertEqual(result.status_code,200,result.text)
                _,creds=self.claim(self.request('GET',run_path).json());self.bind(item,creds)
                prepared=self.ar('POST',base+'/listing-preparations',json=creds)
                self.assertEqual(prepared.status_code,200,prepared.text)
                if requeue:
                    self.assertNotEqual(prepared.json()['job_id'],job_id)
                else:
                    self.assertEqual(prepared.json()['job_id'],job_id)

    def test_permanently_unavailable_listing_file_disables_retry(self):
        from app.supply_files import ExportMissingError
        run,_=self.make_run(self.plan(listing=True));item,creds=self.claim(run);self.bind(item,creds)
        base=f'/agent/items/{item}'
        self.ar('POST',base+'/listing-preparations',json=creds)
        with self.sessions() as db:
            self.finish_listing_fixture(db,item)
        self.ar('POST',base+'/listing-preparations',json=creds)
        with patch('app.hub_v5.listing.read_supply_export',side_effect=ExportMissingError('missing')):
            self.assertEqual(self.ar('POST',base+'/file',json=creds).status_code,410)
        self.ar('POST',base+'/report',json={**creds,'status':'failed'})
        detail=self.request('GET',f"/hub-v5/runs/{run['id']}").json()['items'][0]
        self.assertFalse(detail['can_retry_listing'])
        self.assertIn('原上品表格',detail['error'])
        self.assertEqual(self.request('POST',f'/hub-v5/run-items/{item}/resolve',json={'action':'retry'}).status_code,410)

    def test_listing_receipt_outcomes_close_retry(self):
        for accepted in (0,6,10):
            with self.subTest(accepted=accepted):
                run,_=self.make_run(self.plan(listing=True,tasks=['listing.catalog']));item,creds=self.claim(run)
                self.bind(item,creds)
                base=f'/agent/items/{item}'
                run_path=f"/hub-v5/runs/{run['id']}"
                resolve=f'/hub-v5/run-items/{item}/resolve'
                self.ar('POST',base+'/listing-preparations',json=creds)
                with self.sessions() as db:
                    self.finish_listing_fixture(db,item)
                self.ar('POST',base+'/listing-preparations',json=creds)
                self.assertEqual(self.ar('POST',base+'/submission',json=creds).status_code,200)
                self.assertFalse(self.request('GET',run_path).json()['items'][0]['can_retry_listing'])
                receipt=self.ar('POST',base+'/listing-result',json={**creds,'accepted_count':accepted,
                    'imported_count':10,'receipt':'本批导入结果'})
                self.assertEqual(receipt.status_code,200,receipt.text)
                self.assertEqual(receipt.json()['status'],'confirmed' if accepted else 'rejected')
                # 旧连接器会把全部拒绝的终态当作待处理上报。
                report=self.ar('POST',base+'/report',json={**creds,'status':'succeeded' if accepted else 'awaiting_attention'})
                self.assertEqual(report.status_code,200,report.text)
                self.assertEqual(report.json()['status'],{0:'failed',6:'partial_success',10:'succeeded'}[accepted])
                self.assertFalse(self.request('GET',run_path).json()['items'][0]['can_retry_listing'])
                self.assertEqual(self.request('POST',resolve,json={'action':'retry'}).status_code,409)
                info=self.request('GET',resolve.removesuffix('/resolve')+'/attention').json()
                self.assertNotIn('continue',[action['action'] for action in info['actions']])

    def test_duplicate_file_requires_review_before_retry(self):
        run,_=self.make_run(self.plan(listing=True));item,creds=self.claim(run);self.bind(item,creds)
        base=f'/agent/items/{item}'
        run_path=f"/hub-v5/runs/{run['id']}"
        self.ar('POST',base+'/listing-preparations',json=creds)
        with self.sessions() as db:
            self.finish_listing_fixture(db,item)
        self.ar('POST',base+'/listing-preparations',json=creds)
        report=self.ar('POST',base+'/report',json={**creds,'status':'failed','listing_issue':'duplicate_file'})
        self.assertEqual(report.json()['submission'],'unknown')
        self.assertFalse(self.request('GET',run_path).json()['items'][0]['can_retry_listing'])
        attention=f'/hub-v5/run-items/{item}/attention'
        revision=self.request('GET',attention).json()['revision']
        response=self.request('POST',attention+'/resolve',json={'action':'not-executed','revision':revision})
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(self.request('GET',run_path).json()['items'][0]['can_retry_listing'])

    def test_manual_resolution_does_not_require_evidence(self):
        run,_=self.make_run();item,creds=self.claim(run)
        with self.sessions() as db:
            row=db.get(MatrixItem,item);row.status='failed';row.submission='not_started';db.commit()
        response=self.request('POST',f'/hub-v5/run-items/{item}/resolve',json={'action':'cancel'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['status'],'cancelled')
        with self.sessions() as db:
            event=db.scalars(select(MatrixEvent).where(MatrixEvent.run_id==run['id'],MatrixEvent.kind=='manual.resolve')).one()
            self.assertEqual(event.payload,{'action':'cancel','evidence':'','item_id':item})

    def test_partial_known_acceptance_cannot_replay_entire_file(self):
        run,_=self.make_run();item,creds=self.claim(run)
        with self.sessions() as db:
            row=db.get(MatrixItem,item);row.status='awaiting_attention';row.submission='unknown';row.result={'listing':{'accepted':[0],'rejected':[]}};db.commit()
        response=self.request('POST',f'/hub-v5/run-items/{item}/resolve',json={'action':'retry','evidence':'尝试重试含已确认商品的文件'})
        self.assertEqual(response.status_code,409,response.text)

    def test_count_only_partial_import_is_partial_success_and_cannot_replay(self):
        run,_=self.make_run(self.plan(listing=True,tasks=['listing.catalog']));item,creds=self.claim(run);self.bind(item,creds)
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        with self.sessions() as db:
            self.finish_listing_fixture(db, item)
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        self.ar('POST',f'/agent/items/{item}/submission',json=creds)
        path=f'/agent/items/{item}/listing-result'
        payload={**creds,'accepted_count':6,'imported_count':10,'receipt':'6款商品导入成功'}
        for invalid in ({'accepted_count':11},{'imported_count':9},{'accepted':[0]}):
            response=self.ar('POST',path,json={**payload,**invalid})
            self.assertEqual(response.status_code,422,response.text)
        for _ in range(2):
            response=self.ar('POST',path,json=payload)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['status'],'confirmed')
            self.assertTrue(response.json()['partial'])
        result=self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'})
        self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            row=db.get(MatrixItem,item)
            self.assertEqual(row.status,'partial_success')
            self.assertEqual(row.result['listing']['accepted_count'],6)
            self.assertEqual(row.result['listing']['imported_count'],10)
            self.assertEqual(db.get(HubUploadTask,row.upload_task_id).status,'completed')
        response=self.request('POST',f'/hub-v5/run-items/{item}/resolve',json={'action':'retry'})
        self.assertEqual(response.status_code,409,response.text)

    def test_final_incremental_listing_receipt_can_be_replayed(self):
        run, _ = self.make_run(self.plan(listing=True, tasks=['listing.catalog']))
        item, creds = self.claim(run)
        self.bind(item, creds)
        base = f'/agent/items/{item}'
        self.ar('POST', base + '/listing-preparations', json=creds)
        with self.sessions() as db:
            self.finish_listing_fixture(db, item)
        self.ar('POST', base + '/listing-preparations', json=creds)
        self.assertEqual(self.ar('POST', base + '/submission', json=creds).status_code, 200)
        path = base + '/listing-result'
        first = {**creds, 'accepted': [0], 'rejected': [1], 'receipt': '首批回执'}
        final = {**creds, 'accepted': list(range(2, 10)), 'rejected': [], 'receipt': '剩余商品回执'}
        response = self.ar('POST', path, json=first)
        self.assertEqual(response.json(), {'status': 'unknown', 'partial': True})
        for _ in range(2):
            response = self.ar('POST', path, json=final)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {'status': 'confirmed', 'partial': True})
        response = self.ar('POST', path, json={**final, 'rejected': [0]})
        self.assertEqual(response.status_code, 409, response.text)
        with self.sessions() as db:
            row = db.get(MatrixItem, item)
            self.assertEqual(row.result['listing']['accepted'], [0, *range(2, 10)])
            self.assertEqual(row.result['listing']['rejected'], [1])
            events = db.scalars(select(MatrixEvent).where(MatrixEvent.run_id == run['id'],
                MatrixEvent.kind == 'listing.result')).all()
            self.assertEqual(len(events), 2)

    def test_manual_confirmation_preserves_known_rejections(self):
        run,_=self.make_run(self.plan(listing=True,tasks=['listing.catalog']));item,creds=self.claim(run);self.bind(item,creds)
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        with self.sessions() as db:
            self.finish_listing_fixture(db, item)
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        self.ar('POST',f'/agent/items/{item}/submission',json=creds)
        response=self.ar('POST',f'/agent/items/{item}/listing-result',json={**creds,'accepted':[0],'rejected':[1],'receipt':'部分明确受理，其余未知'})
        self.assertEqual(response.status_code,200,response.text)
        self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed'})
        response=self.request('POST',f'/hub-v5/run-items/{item}/resolve',json={'action':'confirm-submitted'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['status'],'partial_success')
        self.assertEqual(response.json()['result']['listing']['rejected'],[1])
        self.assertEqual(response.json()['result']['listing']['receipt'],'部分明确受理，其余未知')
        self.assertEqual(response.json()['result']['listing']['accepted'], [0])
        self.assertTrue(response.json()['result']['listing']['details_unverified'])

    def test_admin_cannot_borrow_another_owner_strategy(self):
        strategy=self.create_strategy(uid=2)
        r=self.request('POST','/hub-v5/operations',json={'name':'错误策略','tasks':['listing.catalog'],'strategies':{'MY':strategy}})
        self.assertEqual(r.status_code,404)

    def test_csv_formula_and_unknown_are_preserved(self):
        with self.sessions() as db:db.get(MatrixEnvironment,self.env).name='=HYPERLINK("bad")';db.commit()
        response=self.request('GET','/hub-v5/exports')
        self.assertEqual(response.status_code,200,response.text)
        self.assertIn("'=HYPERLINK",response.text)
        self.assertNotIn('None',response.text)

    def test_cancel_queued_history_item_does_not_stop_other_environments(self):
        envs=self.sync(1,[{'container_code':'env-1','name':'测试环境','site':'MY'},
                         {'container_code':'env-2','name':'第二环境','site':'MY'}],version=1999999999)
        run,_=self.make_run(ids=envs)
        active,creds=self.claim(run)
        pending=run['items'][1]['id']
        path=f'/hub-v5/run-items/{pending}/cancel'
        for _ in range(2):
            response=self.request('POST',path,json={})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['status'],'cancelled')
        detail=self.request('GET',f"/hub-v5/runs/{run['id']}").json()
        self.assertFalse(detail['stop_requested'])
        self.assertEqual(detail['status'],'running')
        self.assertEqual([i['status'] for i in detail['items']],['running','cancelled'])
        self.assertFalse(self.ar('POST',f'/agent/items/{active}/renew',json=creds).json()['stop_requested'])
        self.assertEqual(self.ar('POST',f'/agent/items/{pending}/claim',json={}).status_code,409)
        with self.sessions() as db:
            events=db.scalars(select(MatrixEvent).where(MatrixEvent.run_id==run['id'],MatrixEvent.kind=='item.result')).all()
            self.assertEqual(len(events),1)
            self.assertEqual(events[0].payload['item_id'],pending)

    def test_cancel_queued_history_item_is_owner_and_device_scoped(self):
        run,_=self.make_run();item=run['items'][0]['id'];path=f'/hub-v5/run-items/{item}/cancel'
        for uid in (2,5):
            response=self.request('POST',path,uid=uid,json={})
            self.assertEqual(response.status_code,404,response.text)
        response=self.client.post(path,json={},headers={'Authorization':f'Bearer {self.tokens[1]}',
            'X-Matrix-Install-UUID':str(__import__('uuid').UUID(int=2))})
        self.assertEqual(response.status_code,404,response.text)
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{run['id']}").json()['status'],'queued')
        response=self.request('POST',path,json={})
        self.assertEqual(response.status_code,200,response.text)
        detail=self.request('GET',f"/hub-v5/runs/{run['id']}").json()
        self.assertEqual(detail['status'],'cancelled')
        self.assertIsNotNone(detail['completed_at'])

    def test_cancelling_a_queued_retry_does_not_reuse_previous_attempt_duration(self):
        run,_=self.make_run();item,creds=self.claim(run)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed','message':'网络中断'}).status_code,200)
        self.assertEqual(self.request('POST',f'/hub-v5/run-items/{item}/resolve',json={'action':'retry'}).status_code,200)
        response=self.request('POST',f'/hub-v5/run-items/{item}/cancel',json={})
        self.assertEqual(response.status_code,200,response.text)
        execution=self.request('GET',f"/hub-v5/runs/{run['id']}").json()['items'][0]['execution']
        self.assertIsNone(execution['started_at'])
        self.assertIsNone(execution['ended_at'])
        self.assertEqual(execution['stop_stage'],'queued')

    def test_cancel_queued_history_item_rejects_a_claim_race(self):
        run,_=self.make_run();item,creds=self.claim(run)
        response=self.request('POST',f'/hub-v5/run-items/{item}/cancel',json={})
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn('任务状态已变化',response.json()['detail'])
        detail=self.request('GET',f"/hub-v5/runs/{run['id']}").json()
        self.assertEqual(detail['items'][0]['status'],'running')
        self.assertFalse(detail['stop_requested'])
        self.assertFalse(self.ar('POST',f'/agent/items/{item}/renew',json=creds).json()['stop_requested'])

    def test_stop_does_not_fake_active_cancellation(self):
        run,_=self.make_run();item,creds=self.claim(run)
        self.request('POST',f"/hub-v5/runs/{run['id']}/stop",json={})
        self.assertTrue(self.ar('POST',f'/agent/items/{item}/renew',json=creds).json()['stop_requested'])
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{run['id']}").json()['items'][0]['status'],'running')

    def test_real_supply_workbook_reads_live_materials_and_quota(self):
        import asyncio
        from collections import Counter
        from io import BytesIO
        from openpyxl import load_workbook
        from app.supply_worker import claim_job,run_job
        from app.supply_quota import sku_use_counts
        with self.sessions() as db:
            history = SupplyJob(company_id=1, user_id=1, template_id=1, category_catalog_id=1,
                idempotency_key='history', request_hash='x', state='completed')
            db.add(history);db.flush()
            for identity, count in ((1, 3), (2, 2)):
                db.add_all(SupplyJobMaterial(company_id=1, job_id=history.id, material_id=identity,
                    sku=f'SOURCE{identity:03d}', version_hash=f'old-{index}', link_index=index,
                    successful=True) for index in range(count))
            db.commit()
        plan=self.plan(listing=True);run,_=self.make_run(plan);item,creds=self.claim(run);self.bind(item,creds)
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        with self.sessions() as db:
            prepared = db.get(SupplyJob, db.get(MatrixItem, item).supply_job_id)
            self.assertEqual(prepared.checkpoint, {})
            db.get(MaterialAsset, 3).supply_listed = False
            db.commit()
        claimed=claim_job(self.sessions)
        files={}
        def upload(company,job,epoch,filename,content):
            files['content']=content
            return {'key':'test-fixed-file','sha256':hashlib.sha256(content).hexdigest(),'size':len(content)}
        with patch('app.supply_worker.upload_supply_export',side_effect=upload):asyncio.run(run_job(*claimed,session_factory=self.sessions))
        with self.sessions() as db:
            job=db.get(SupplyJob,claimed[0]);self.assertEqual(job.state,'completed',job.error)
            self.assertTrue(all(link['generation_id'] for link in job.checkpoint['links']))
            counts = Counter(m['sku'] for link in job.checkpoint['links'] for m in link['materials'])
            self.assertEqual(counts['SOURCE001'], 0)
            self.assertLessEqual(counts['SOURCE002'], 1)
            self.assertEqual(counts['SOURCE003'], 0)
            self.assertLessEqual(max(sku_use_counts(db, 1, 1, counts).values()), 3)
        book=load_workbook(BytesIO(files['content']),read_only=True)
        self.assertGreater(len(book.sheetnames),0)
        ready=self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        self.assertEqual(ready.json()['status'],'ready',ready.text)
        with patch('app.hub_v5.listing.read_supply_export',return_value=files['content']):
            response=self.ar('POST',f'/agent/items/{item}/file',json=creds)
            self.assertEqual(response.content,files['content'])
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/submission',json=creds).status_code,200)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/listing-result',json={**creds,'accepted':list(range(10)),'rejected':[],'receipt':'平台明确受理全部10组'}).status_code,200)
        cid,response=self.upload(item,creds,self.package());self.assertEqual(response.status_code,200,response.text)
        result=self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'})
        self.assertEqual(result.status_code,200,result.text)

    def test_matrix_allows_duplicate_combinations_in_one_file(self):
        run, _ = self.make_run(self.plan(listing=True))
        item, credentials = self.claim(run)
        self.bind(item, credentials)
        with self.sessions.begin() as db:
            for group in range(4):
                db.add(MaterialStyle(id=group + 1, company_id=1, template_id=1, created_by=1,
                    source_white_image_id=group + 1, name=f"风格{group}"))
            for asset in db.scalars(select(MaterialAsset).where(MaterialAsset.company_id == 1)):
                asset.style_id = (asset.id - 1) // 5 + 1
        response = self.ar("POST", f"/agent/items/{item}/listing-preparations", json=credentials)
        self.assertEqual(response.status_code, 200, response.text)
        identity = response.json()["job_id"]
        self.prepare_supply(identity)
        with self.sessions() as db:
            links = db.get(SupplyJob, identity).checkpoint["links"]
            groups = [frozenset(asset["sku"] for asset in link["materials"]) for link in links]
            self.assertEqual(len(groups), 10)
            self.assertTrue(all(len(group) == 5 for group in groups))
            self.assertLess(len(set(groups)), len(groups))

    def test_listing_reports_worker_quota_failure(self):
        import asyncio
        from app.supply_worker import claim_job, run_job

        run,_=self.make_run(self.plan(listing=True));item,creds=self.claim(run);self.bind(item,creds)
        path=f'/agent/items/{item}/listing-preparations'
        self.assertEqual(self.ar('POST',path,json=creds).status_code,200)
        with patch('app.supply_worker.sku_use_counts', return_value={f'SOURCE{i:03d}': 3 for i in range(1, 21)}):
            asyncio.run(run_job(*claim_job(self.sessions),session_factory=self.sessions))
        response=self.ar('POST',path,json=creds)
        self.assertEqual(response.status_code,422,response.text)
        self.assertIn('SKU 额度不足',response.text)

    def test_schedule_single_fire_and_offline_missed(self):
        from app.hub_v5.worker import schedule_plan
        now=datetime.now(timezone.utc).replace(second=30,microsecond=0)
        plan=self.plan(scheduled=True,time=now.astimezone(timezone(timedelta(hours=8))).strftime('%H:%M'),timezone='UTC')
        with self.sessions() as db:
            db.get(MatrixPlan,plan['id']).updated_at=now.replace(tzinfo=None)-timedelta(minutes=1);db.commit()
        for _ in range(2):
            with self.sessions() as db:schedule_plan(db,plan['id'],now)
        with self.sessions() as db:
            fires=db.scalars(select(MatrixFire).where(MatrixFire.plan_id==plan['id'])).all()
            self.assertEqual(len(fires),1);self.assertEqual(fires[0].status,'created')
            self.assertEqual(len(db.scalars(select(MatrixRun)).all()),1)

    def test_scheduled_shop_selection_is_exact_and_uses_beijing_time(self):
        from app.hub_v5.worker import schedule_plan
        ids=self.sync(1,[{'container_code':'env-1','name':'测试环境','group_name':'分组A','site':'MY'},
            {'container_code':'env-2','name':'同组另一店铺','group_name':'分组A','site':'MY'}],version=9999999999)
        now=datetime.now(timezone.utc).replace(second=30,microsecond=0)
        plan=self.plan(scheduled=True,environment_ids=[self.env],time=now.astimezone(timezone(timedelta(hours=8))).strftime('%H:%M'),timezone='UTC')
        self.assertEqual(plan['timezone'],'Asia/Shanghai')
        with self.sessions() as db:
            db.get(MatrixPlan,plan['id']).updated_at=now.replace(tzinfo=None)-timedelta(minutes=1);db.commit()
        with self.sessions() as db:schedule_plan(db,plan['id'],now)
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(MatrixFire)).status,'created')
            self.assertEqual(list(db.scalars(select(MatrixItem.environment_id))),[self.env])

    def test_scheduled_selection_checks_device_and_allows_shared_shops(self):
        plan=self.plan(scheduled=True,environment_ids=[self.env])
        for targets,agent in (([],1),([999999],1),([self.env],2)):
            result=self.request('POST','/hub-v5/plans',json={'name':'错误计划','agent_id':agent,'operation_id':plan['operation_id'],'scheduled':True,'environment_ids':targets})
            self.assertEqual(result.status_code,422,result.text)
        self.plan(scheduled=True,environment_ids=[self.env],time='18:00')
        duplicate=self.request('POST','/hub-v5/plans',json={'name':'重复','agent_id':1,'operation_id':plan['operation_id'],'environment_ids':[self.env,self.env]})
        self.assertEqual(duplicate.status_code,422)

    def test_plan_shop_options_are_device_scoped(self):
        result=self.request('GET','/hub-v5/plan-environments?agent_id=1')
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual([row['id'] for row in result.json()['items']],[self.env])
        self.assertEqual(self.request('GET','/hub-v5/plan-environments?agent_id=2').json()['items'],[])
        self.assertEqual(self.request('GET','/hub-v5/plan-environments?agent_id=3').status_code,422)
        self.assertEqual(self.request('GET','/hub-v5/plan-environments?agent_id=1',uid=2).status_code,422)

    def test_scheduler_records_offline_and_preflight_failure_evidence(self):
        from fastapi import HTTPException
        from app.hub_v5.worker import schedule_plan
        from app.models import HubAgent
        now = datetime.now(timezone.utc)
        plan = self.plan(scheduled=True,time=now.astimezone(timezone(timedelta(hours=8))).strftime('%H:%M'))
        with self.sessions() as db:
            db.get(MatrixPlan,plan['id']).updated_at=now.replace(tzinfo=None)-timedelta(minutes=1)
            db.get(HubAgent,1).last_seen_at=now.replace(tzinfo=None)-timedelta(minutes=5)
            db.commit()
            schedule_plan(db,plan['id'],now)
            row=db.scalar(select(MatrixFire).where(MatrixFire.plan_id==plan['id']))
            self.assertEqual(row.reason_code,'device_offline')
            self.assertEqual(row.checked_at,now.replace(tzinfo=None))
            self.assertIsNotNone(row.first_checked_at)
            db.delete(row)
            db.get(HubAgent,1).last_seen_at=now.replace(tzinfo=None)
            db.commit()
            with patch('app.hub_v5.service.preview',side_effect=HTTPException(422,'环境不属于执行设备')):
                schedule_plan(db,plan['id'],now)
            row=db.scalar(select(MatrixFire).where(MatrixFire.plan_id==plan['id']))
            self.assertEqual(row.status,'failed')
            self.assertEqual(row.reason,'环境不属于执行设备')
            self.assertIsNone(row.run_id)

    def test_offline_schedule_is_missed_and_not_replayed(self):
        from app.hub_v5.worker import schedule_plan
        now=datetime.now(timezone.utc).replace(second=30,microsecond=0)
        plan=self.plan(scheduled=True,time=now.astimezone(timezone(timedelta(hours=8))).strftime('%H:%M'),timezone='UTC')
        with self.sessions() as db:
            db.get(MatrixPlan,plan['id']).updated_at=now.replace(tzinfo=None)-timedelta(minutes=1)
            db.get(HubAgent,1).last_seen_at=now.replace(tzinfo=None)-timedelta(hours=1);db.commit()
        with self.sessions() as db:schedule_plan(db,plan['id'],now)
        self.beat()
        with self.sessions() as db:schedule_plan(db,plan['id'],now+timedelta(seconds=15))
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(MatrixFire)).status,'missed')
            self.assertEqual(len(db.scalars(select(MatrixRun)).all()),0)

    def test_signed_release_is_company_scoped_and_immutable(self):
        import base64
        from io import BytesIO
        import zipfile
        from types import SimpleNamespace
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        key=Ed25519PrivateKey.generate();content=BytesIO()
        with zipfile.ZipFile(content,'w') as z:z.writestr('plugin.py','CAPABILITIES={}\n')
        body=content.getvalue()
        manifest={'kind':'plugin','version':'5.0.1','platform':'macos','arch':'arm64','sha256':hashlib.sha256(body).hexdigest(),'size':len(body),
            'key_id':'test','protocol_min':5,'protocol_max':5,'entrypoint':'plugin.py','files':{'plugin.py':hashlib.sha256(b'CAPABILITIES={}\n').hexdigest()}}
        manifest['signature']=base64.b64encode(key.sign(json.dumps(manifest,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode())).decode()
        public=base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)).decode()
        storage=__import__('unittest.mock',fromlist=['MagicMock']).MagicMock()
        storage.get_object.side_effect=lambda **kw:{'Body':BytesIO(body)}
        settings=SimpleNamespace(matrix_release_public_keys=json.dumps({'test':public}))
        with patch('app.hub_v5.releases.get_settings',return_value=settings),patch('app.hub_v5.releases.location',return_value=(storage,'private','release-key')):
            response=self.client.post('/hub-v5/releases',headers={'Authorization':f'Bearer {self.tokens[1]}'},data={'manifest_json':json.dumps(manifest),'enabled':'true'},files={'artifact':('plugin.zip',body,'application/zip')})
            self.assertEqual(response.status_code,200,response.text);identity=response.json()['id']
            downloaded=self.ar('GET',f'/agent/releases/{identity}/file');self.assertEqual(downloaded.content,body)
            self.assertEqual(self.ar('GET',f'/agent/releases/{identity}/file',3).status_code,404)
            manifest['version']='5.0.2'
            response=self.client.post('/hub-v5/releases',headers={'Authorization':f'Bearer {self.tokens[1]}'},data={'manifest_json':json.dumps(manifest),'enabled':'true'},files={'artifact':('plugin.zip',body,'application/zip')})
            self.assertEqual(response.status_code,422)

    def test_failed_pre_submission_releases_legacy_running_state(self):
        plan=self.plan(listing=True);run,_=self.make_run(plan);item,creds=self.claim(run);self.bind(item,creds)
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        with self.sessions() as db:
            job=db.get(SupplyJob,db.get(MatrixItem,item).supply_job_id)
            self.finish_listing_fixture(db, item, key='test', size=10, days=1)
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed','message':'尚未导入'}).status_code,200)
        with self.sessions() as db:self.assertEqual(db.get(HubUploadTask,db.get(MatrixItem,item).upload_task_id).status,'failed')

    def test_bulk_preview_uses_lines_and_freezes_executor(self):
        plan=self.plan()
        result=self.request('POST',f"/hub-v5/operations/{plan['operation_id']}/preview",json={'agent_id':1,'all_filtered':True,'filters':{'exact':'env-1\nno-match','agent_id':''}})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual([e['id'] for e in result.json()['environments']],[self.env])
        run,data=self.make_run(plan)
        expected={'agent_version':'5.0.0','plugin_version':'builtin','plugin_digest':'builtin'}
        self.assertEqual(run['executor'],expected)
        with self.sessions() as db:db.get(MatrixDevice,1).version='5.0.1';db.commit()
        detail=self.request('GET',f"/hub-v5/runs/{run['id']}").json()
        self.assertEqual(detail['executor'],expected)
        r=self.ar('POST',f"/agent/items/{run['items'][0]['id']}/claim",json={})
        self.assertEqual(r.status_code,409)
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{run['id']}").json()['status'],'failed')

    def test_run_detail_without_historical_executor(self):
        run,_=self.make_run(self.plan())
        with self.sessions() as db:
            row=db.get(MatrixRun,run['id'])
            row.frozen={k:v for k,v in row.frozen.items() if k!='executor'}
            db.commit()
        detail=self.request('GET',f"/hub-v5/runs/{run['id']}")
        self.assertEqual(detail.status_code,200,detail.text)
        self.assertEqual(detail.json()['executor'],{'agent_version':None,'plugin_version':None,'plugin_digest':None})

    def test_batch_activity_preserves_site_and_validates_values(self):
        target = {'environments':[{'id':self.env,'expected_revision':1}]}
        result = self.request('PATCH','/hub-v5/environments/overrides',json={**target,'activity_status':'closed'})
        self.assertEqual(result.status_code,200,result.text)
        row = self.request('GET','/hub-v5/environments').json()['items'][0]
        self.assertEqual(row['site'],'MY')
        self.assertEqual(row['activity_status'],'closed')
        for value in ('normal','unchecked'):
            result = self.request('PATCH','/hub-v5/environments/overrides',json={**target,
                'environments':[{'id':self.env,'expected_revision':row['revision']}], 'activity_status':value})
            self.assertEqual(result.status_code,200,result.text)
            row = self.request('GET','/hub-v5/environments').json()['items'][0]
            self.assertEqual(row['activity_status'],value)
        result = self.request('PATCH','/hub-v5/environments/overrides',json={**target,
            'environments':[{'id':self.env,'expected_revision':row['revision']}], 'site':'ID'})
        self.assertEqual(result.status_code,200,result.text)
        row = self.request('GET','/hub-v5/environments').json()['items'][0]
        self.assertEqual(row['activity_status'],'unchecked')
        for extra in ({},{'activity_status':'invalid'},{'activity_status':None}):
            result = self.request('PATCH','/hub-v5/environments/overrides',json={**target,**extra})
            self.assertEqual(result.status_code,422,result.text)

    def test_group_options_include_all_accessible_groups_and_ungrouped(self):
        self.sync(1,[{'container_code':'env-1','name':'测试环境','group_name':'分组A','site':'MY'},
            {'container_code':'env-2','name':'第二环境','group_name':'分组B','site':'ID'},
            {'container_code':'env-3','name':'第三环境','group_name':'','site':'MY'}],version=1999999999)
        result = self.request('GET','/hub-v5/environments',params={'group':'分组A','page_size':1}).json()
        self.assertEqual(result['total'],1)
        self.assertEqual(result['groups'],['','分组A','分组B'])
        result = self.request('GET','/hub-v5/environments',params={'ungrouped':True}).json()
        self.assertEqual(result['total'],1)
        self.assertEqual(result['items'][0]['group'],'')
        self.assertEqual(self.request('GET','/hub-v5/environments',uid=2).json()['groups'],[])

    def test_members_and_supply_users_can_override_accessible_shared_environments(self):
        shared=self.sync(2,[{'container_code':'env-1','name':'测试环境','site':'MY'}])[0]
        self.assertEqual(shared,self.env)
        with self.sessions() as db:
            db.add(MatrixCompany(company_id=2,enabled=True,listing_enabled=True));db.commit()
        foreign=self.sync(3,[{'container_code':'foreign-env','name':'其他公司环境','site':'MY'}])[0]
        with self.sessions() as db:
            db.add(MatrixMemberPermission(user_id=4,company_id=1,enabled=True,view_scope='own'))
            db.commit()
        for uid in (2,4):
            with self.subTest(uid=uid):
                with self.sessions() as db:
                    db.get(HubAgent,2).user_id=uid
                    revision=db.get(MatrixEnvironment,shared).revision
                    db.commit()
                # 同环境仍由管理员电脑访问，成员和货盘用户均可修改。
                result=self.request('PATCH',f'/hub-v5/environments/{shared}/overrides',uid=uid,
                    json={'expected_revision':revision,'site':'ID','reason':'核对站点'})
                self.assertEqual(result.status_code,200,result.text)
                revision=result.json()['revision']
                payload={'environments':[{'id':shared,'expected_revision':revision}],'site':'MY','activity_status':'normal'}
                result=self.request('PATCH','/hub-v5/environments/overrides',uid=uid,json=payload)
                self.assertEqual(result.status_code,200,result.text)
                row=self.request('GET','/hub-v5/environments',uid=uid).json()['items'][0]
                self.assertEqual((row['site'],row['activity_status']),('MY','normal'))
                self.assertEqual(self.request('PATCH','/hub-v5/environments/overrides',uid=uid,json=payload).status_code,409)
                # 非本人可见环境仍不可修改，混合批次整批回滚。
                self.assertEqual(self.request('PATCH',f'/hub-v5/environments/{foreign}/overrides',uid=uid,
                    json={'expected_revision':1,'site':'ID','reason':'不可访问'}).status_code,404)
                result=self.request('PATCH','/hub-v5/environments/overrides',uid=uid,json={
                    'environments':[{'id':shared,'expected_revision':row['revision']},{'id':foreign,'expected_revision':1}],
                    'activity_status':'closed'})
                self.assertEqual(result.status_code,404,result.text)
                with self.sessions() as db:
                    self.assertEqual(db.get(MatrixEnvironment,shared).activity_status,'normal')
                    self.assertEqual(db.get(MatrixEnvironment,shared).revision,row['revision'])
                    self.assertEqual(db.scalar(select(MatrixAudit.actor_id).where(MatrixAudit.subject_id==shared,
                        MatrixAudit.action=='environment.activity_status').order_by(MatrixAudit.id.desc()).limit(1)),uid)
        # 同公司但只有别人电脑可见的环境也不可修改。
        with self.sessions() as db:
            db.get(MatrixAccess,db.scalar(select(MatrixAccess.id).where(MatrixAccess.agent_id==2,MatrixAccess.environment_id==shared))).available=False
            revision=db.get(MatrixEnvironment,shared).revision
            db.commit()
        self.assertEqual(self.request('PATCH','/hub-v5/environments/overrides',uid=4,json={
            'environments':[{'id':shared,'expected_revision':revision}],'activity_status':'closed'}).status_code,404)

    def test_batch_override_is_atomic_on_revision_conflict(self):
        second=self.sync(1,[{'container_code':'env-1','name':'测试环境','group_name':'分组A','site':'MY'},
            {'container_code':'env-2','name':'第二环境','group_name':'分组A','site':'MY'}],version=1999999999)[1]
        result=self.request('PATCH','/hub-v5/environments/overrides',json={'environments':[{'id':self.env,'expected_revision':1},{'id':second,'expected_revision':99}],
            'site':'ID','reason':'批量站点核对'})
        self.assertEqual(result.status_code,409)
        with self.sessions() as db:self.assertIsNone(db.get(MatrixEnvironment,self.env).override_site)


    def member_run(self):
        self.agent_tokens[8]='e'*48
        with self.sessions() as db:
            db.add(HubAgent(id=8,company_id=1,user_id=2,name='成员电脑',platform='macos',is_active=True,token_hash=hashlib.sha256(self.agent_tokens[8].encode()).hexdigest(),last_seen_at=datetime.utcnow()))
            db.commit()
        self.beat(8)
        env=self.sync(8,[{'container_code':'member-env','name':'成员环境','group_name':'分组A','site':'MY'}])[0]
        operation=self.operation(uid=2)
        plan=self.request('POST','/hub-v5/plans',uid=2,json={'name':'成员方案','agent_id':8,'operation_id':operation['id'],'environment_ids':[env]}).json()
        preview=self.request('POST',f"/hub-v5/plans/{plan['id']}/preview",uid=2,json={})
        self.assertEqual(preview.status_code,200,preview.text)
        run=self.client.post(f"/hub-v5/plans/{plan['id']}/runs",json={'preview_token':preview.json()['preview_token'],'expected_revision':plan['revision']},headers={'Authorization':f'Bearer {self.tokens[2]}','Idempotency-Key':str(uuid4())})
        self.assertEqual(run.status_code,200,run.text)
        return run.json()

    def test_member_authorization_is_enforced_and_admin_endpoints_are_isolated(self):
        for path in ('/hub-v5/admin/members','/hub-v5/admin/devices','/hub-v5/admin/statistics'):
            self.assertEqual(self.request('GET',path,uid=2).status_code,403)
        self.assertEqual(self.request('GET','/hub-v5/access',uid=2).json()['enabled'],True)
        with self.sessions() as db:db.delete(db.get(MatrixMemberPermission,2));db.commit()
        self.assertFalse(self.request('GET','/hub-v5/access',uid=2).json()['enabled'])
        self.assertEqual(self.request('GET','/hub-v5/environments',uid=2).status_code,403)
        body={'enabled':True,'collect_enabled':True,'listing_enabled':False,'view_scope':'own','expected_revision':0}
        self.assertEqual(self.request('PUT','/hub-v5/admin/members/2',uid=5,json=body).status_code,404)
        saved=self.request('PUT','/hub-v5/admin/members/2',json=body)
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual(self.request('PUT','/hub-v5/admin/members/2',json=body).status_code,409)
        self.assertTrue(saved.json()['collect_enabled'])
        self.assertTrue(saved.json()['listing_enabled'])
        self.operation(listing=True,uid=2)
        self.assertEqual(self.request('PUT','/hub-v5/admin/members/1',json=body).status_code,403)

    def test_unified_grant_ignores_legacy_task_flags_and_supply_defaults_off(self):
        with self.sessions() as db:
            row=db.get(MatrixMemberPermission,2)
            row.collect_enabled=row.listing_enabled=False
            db.commit()
        access=self.request('GET','/hub-v5/access',uid=2).json()
        self.assertTrue(access['enabled'])
        self.assertTrue(access['collect_enabled'])
        self.assertTrue(access['listing_enabled'])
        self.operation(uid=2)
        self.operation(listing=True,uid=2)
        saved=self.request('PUT','/hub-v5/admin/members/2',json={'enabled':True,'view_scope':'own','expected_revision':1})
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertTrue(saved.json()['collect_enabled'])
        self.assertTrue(saved.json()['listing_enabled'])
        self.assertFalse(self.request('GET','/hub-v5/access',uid=4).json()['enabled'])
        self.assertEqual(self.request('PUT','/supply/users/4/matrix',json={'enabled':True,'expected_revision':0}).status_code,200)

    def supply_matrix_run(self, listing=False):
        grant=self.request('PUT','/supply/users/4/matrix',json={'enabled':True,'expected_revision':0})
        self.assertEqual(grant.status_code,200,grant.text)
        self.agent_tokens[8]='e'*48
        with self.sessions() as db:
            db.add(HubAgent(id=8,company_id=1,user_id=4,name='货盘电脑',platform='macos',is_active=True,
                token_hash=hashlib.sha256(self.agent_tokens[8].encode()).hexdigest(),last_seen_at=datetime.utcnow()))
            db.commit()
        self.beat(8)
        env=self.sync(8,[{'container_code':'supply-env','name':'货盘环境','group_name':'货盘','site':'MY'}])[0]
        operation=self.operation(listing=listing,uid=4)
        response=self.request('POST','/hub-v5/plans',uid=4,json={'name':'货盘计划','agent_id':8,'operation_id':operation['id'],'environment_ids':[env]})
        self.assertEqual(response.status_code,200,response.text)
        plan=response.json()
        preview=self.request('POST',f"/hub-v5/plans/{plan['id']}/preview",uid=4,json={})
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.json()['errors'],[])
        run=self.client.post(f"/hub-v5/plans/{plan['id']}/runs",json={'preview_token':preview.json()['preview_token'],'expected_revision':plan['revision']},headers={'Authorization':f'Bearer {self.tokens[4]}','Idempotency-Key':str(uuid4())})
        self.assertEqual(run.status_code,200,run.text)
        return run.json()

    def test_supply_matrix_full_run_and_own_data_isolation(self):
        foreign_run,_=self.make_run()
        run=self.supply_matrix_run(listing=True)
        members=self.request('GET','/hub-v5/admin/members').json()['items']
        self.assertEqual(next(m for m in members if m['id']==4)['role'],'supply_user')
        self.assertEqual(self.request('GET','/hub-v5/environments',uid=4).json()['total'],1)
        self.assertTrue(all(d['user_id']==4 for d in self.request('GET','/hub-v5/agents',uid=4).json()))
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{foreign_run['id']}",uid=4).status_code,404)
        self.assertEqual(self.request('POST','/hub-v5/agents/1/commands',uid=4,json={'kind':'pause'}).status_code,404)
        self.assertEqual(self.request('GET','/hub-v5/admin/members',uid=4).status_code,403)
        self.assertEqual(self.request('PUT','/supply/users/4/matrix',json={'enabled':True,'view_scope':'company','expected_revision':1}).status_code,422)
        with self.sessions() as db:
            db.get(MatrixMemberPermission,4).view_scope='company';db.commit()
        self.assertEqual(self.request('GET','/hub-v5/access',uid=4).json()['view_scope'],'own')
        self.assertEqual(self.request('GET','/hub-v5/environments',uid=4).json()['total'],1)
        item,creds=self.claim(run,8)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/environment-target',8,json=creds).status_code,200)
        response=self.ar('POST',f'/agent/items/{item}/listing-preparations',8,json=creds)
        self.assertEqual(response.status_code,200,response.text)
        with self.sessions() as db:
            job=db.get(SupplyJob,db.get(MatrixItem,item).supply_job_id)
            self.assertEqual((job.user_id,job.agent_id,job.agent_name),(4,1,'原代理'))
            self.assertEqual(job.snapshot['matrix_profile'], 'MY')
        revoke=self.request('PUT','/supply/users/4/matrix',json={'enabled':False,'expected_revision':1})
        self.assertEqual(revoke.status_code,200,revoke.text)
        self.assertEqual(self.request('GET','/hub-v5/environments',uid=4).status_code,403)
        self.assertEqual(self.ar('GET','/agent/queue',8).json()['items'],[])
        with self.sessions() as db:self.assertTrue(db.get(MatrixRun,run['id']).stop_requested)

    def test_supply_matrix_permission_has_single_admin_entry_and_revision(self):
        rows=self.request('GET','/supply/users').json()['items']
        account=next(row for row in rows if row['id']==4)
        self.assertFalse(account['matrix_enabled'])
        self.assertEqual(account['matrix_revision'],0)
        self.assertEqual(self.request('PUT','/hub-v5/admin/members/4',json={'enabled':True,'expected_revision':0}).status_code,404)
        for uid in (2,3,4):
            self.assertEqual(self.request('PUT','/supply/users/4/matrix',uid=uid,json={'enabled':True,'expected_revision':0}).status_code,403)
        self.assertEqual(self.request('PUT','/supply/users/4/matrix',uid=5,json={'enabled':True,'expected_revision':0}).status_code,404)
        enabled=self.request('PUT','/supply/users/4/matrix',json={'enabled':True,'expected_revision':0})
        self.assertEqual(enabled.status_code,200,enabled.text)
        self.assertTrue(enabled.json()['matrix_enabled'])
        self.assertEqual(enabled.json()['matrix_revision'],1)
        self.assertEqual(self.request('PUT','/supply/users/4/matrix',json={'enabled':False,'expected_revision':0}).status_code,409)
        self.assertTrue(self.request('GET','/hub-v5/access',uid=4).json()['enabled'])
        with self.sessions() as db:db.get(User,4).is_active=False;db.commit()
        disabled=self.request('PUT','/supply/users/4/matrix',json={'enabled':False,'expected_revision':1})
        self.assertEqual(disabled.status_code,200,disabled.text)
        self.assertFalse(disabled.json()['matrix_enabled'])

    def test_supply_matrix_expiry_blocks_jwt_agent_and_scheduler(self):
        run=self.supply_matrix_run()
        with self.sessions() as db:
            db.get(User,4).supply_expires_at=datetime.utcnow()-timedelta(seconds=1)
            plan=db.get(MatrixPlan,run['plan_id']);plan.config={**plan.config,'scheduled':True,'time':'09:00','timezone':'Asia/Shanghai'}
            db.commit()
        self.assertEqual(self.request('GET','/hub-v5/access',uid=4).status_code,401)
        self.assertEqual(self.ar('GET','/agent/config',8).status_code,401)
        self.assertEqual(self.request('PUT','/supply/users/4/matrix',json={'enabled':True,'expected_revision':1}).status_code,409)
        from app.hub_v5.worker import schedule_plan
        from app.hub_v5 import permissions
        with self.sessions() as db:
            self.assertFalse(permissions.access(db,db.get(User,4))['enabled'])
            schedule_plan(db,run['plan_id'])
            self.assertIsNone(db.scalar(select(MatrixFire)))
            db.get(User,4).supply_expires_at=datetime.utcnow()+timedelta(days=1)
            db.get(User,4).is_active=False;db.commit()
        self.assertEqual(self.request('GET','/hub-v5/access',uid=4).status_code,401)
        self.assertEqual(self.ar('GET','/agent/config',8).status_code,401)

    def test_supply_matrix_pairing_requires_grant_and_does_not_open_internal_routes(self):
        from app import main
        for path,endpoint,method in (
            ('/hub-agent/pairings',main.create_hub_agent_pairing,'POST'),
            ('/hub-agent/pairings/complete',main.complete_hub_agent_pairing,'POST'),
            ('/hub-agents/register',main.register_hub_agent,'POST'),
            ('/templates',main.list_templates,'GET')):
            self.app.add_api_route(path,endpoint,methods=[method])
        code=self.client.post('/hub-agent/pairings',json={'name':'货盘配对电脑','platform':'macos'}).json()['code']
        self.assertEqual(self.request('POST','/hub-agent/pairings/complete',uid=4,json={'code':code}).status_code,403)
        self.assertEqual(self.request('POST','/hub-agents/register',uid=4,json={'name':'货盘注册电脑','platform':'macos'}).status_code,403)
        self.assertEqual(self.request('PUT','/supply/users/4/matrix',json={'enabled':True,'expected_revision':0}).status_code,200)
        paired=self.request('POST','/hub-agent/pairings/complete',uid=4,json={'code':code})
        self.assertEqual(paired.status_code,200,paired.text)
        registered=self.request('POST','/hub-agents/register',uid=4,json={'name':'货盘注册电脑','platform':'macos'})
        self.assertEqual(registered.status_code,200,registered.text)
        self.assertEqual(registered.json()['agent']['user_id'],4)
        legacy=self.client.get('/hub-agent/templates',headers={'X-Hub-Protocol':'4','X-Hub-Agent-Token':registered.json()['agent_token']})
        self.assertEqual(legacy.status_code,404,legacy.text)
        self.assertEqual(self.request('GET','/templates',uid=4).status_code,403)
        with self.sessions() as db:db.get(HubAgent,1).is_active=False;db.commit()
        self.assertEqual(self.request('POST','/hub-agents/register',uid=4,json={'name':'电脑1','platform':'macos'}).status_code,403)

    def test_all_roles_only_see_own_matrix_data_despite_legacy_company_scope(self):
        own,_=self.make_run()
        member=self.member_run()
        with self.sessions() as db:
            db.get(MatrixMemberPermission,2).view_scope='company'
            db.add(MatrixMemberPermission(user_id=4,company_id=1,enabled=True,view_scope='company'))
            db.commit()
        for uid,visible,hidden in ((1,own,member),(2,member,own),(4,None,own)):
            with self.subTest(uid=uid):
                self.assertEqual(self.request('GET','/hub-v5/access',uid=uid).json()['view_scope'],'own')
                envs=self.request('GET','/hub-v5/environments',uid=uid).json()
                expected=[visible['items'][0]['environment_id']] if visible else []
                self.assertEqual([e['id'] for e in envs['items']],expected)
                self.assertEqual(self.request('GET','/hub-v5/shops/metrics',uid=uid).json()['total'],len(expected))
                runs=self.request('GET','/hub-v5/runs',uid=uid).json()
                self.assertEqual([r['id'] for r in runs['items']],[visible['id']] if visible else [])
                self.assertEqual(runs['total'],int(visible is not None))
                self.assertTrue(all(p['owner_id']==uid for p in self.request('GET','/hub-v5/plans',uid=uid).json()))
                for suffix in ('','/events'):
                    self.assertEqual(self.request('GET',f"/hub-v5/runs/{hidden['id']}{suffix}",uid=uid).status_code,404)
                self.assertEqual(self.request('POST',f"/hub-v5/runs/{hidden['id']}/stop",uid=uid,json={}).status_code,404)
                self.assertEqual(self.request('POST',f"/hub-v5/run-items/{hidden['items'][0]['id']}/resolve",uid=uid,json={'action':'retry'}).status_code,404)
                filtered=self.request('GET','/hub-v5/environments',uid=uid,params={'agent_id':hidden['agent_id']}).json()
                self.assertEqual(filtered['total'],0)
        with self.sessions() as db:
            db.get(HubAgent,8).user_id=4
            db.get(MatrixRun,member['id']).owner_id=4
            db.commit()
        self.assertEqual(self.request('GET','/hub-v5/runs',uid=4).json()['items'][0]['id'],member['id'])
        self.assertEqual(self.request('GET','/hub-v5/environments',uid=4).json()['total'],1)
        self.assertEqual(self.request('GET',f"/hub-v5/runs/{member['id']}").status_code,404)
        self.assertEqual(self.request('GET','/hub-v5/admin/devices?user_id=2').status_code,404)
        self.assertTrue(all(d['user_id']==1 for d in self.request('GET','/hub-v5/admin/devices').json()['items']))

    def test_environment_operations_keep_independent_history_and_owner_device_scope(self):
        run,_=self.make_run();item,creds=self.claim(run);self.bind(item,creds)
        cid,response=self.upload(item,creds,self.package())
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'}).status_code,200)
        with self.sessions() as db:
            completed=db.get(MatrixCollection,cid).committed_at.replace(tzinfo=timezone.utc).isoformat()
        new,_=self.make_run(self.plan(listing=True,tasks=['listing.catalog']))
        listed=self.request('GET','/hub-v5/environments').json()['items'][0]['operations']
        self.assertEqual(listed['collection']['id'],item)
        self.assertEqual(listed['collection']['last_success_at'],completed)
        self.assertEqual(listed['listing']['id'],new['items'][0]['id'])
        self.assertEqual(listed['listing']['status'],'queued')
        self.assertNotIn('last_success_at',listed['listing'])
        with self.sessions() as db:
            latest=db.get(MatrixItem,new['items'][0]['id'])
            latest.submission='confirmed';latest.status='partial_success'
            latest.result={'listing':{'accepted_count':6,'imported_count':10}}
            task=HubUploadTask(company_id=1,created_by=1,export_filename='history.xlsx',completed_at=datetime(2026,11,15,10,30))
            db.add(task);db.flush();latest.upload_task_id=task.id
            db.commit()
        next_run,_=self.make_run()
        with self.sessions() as db:
            latest=db.get(MatrixItem,next_run['items'][0]['id']);latest.status='cancelled'
            db.get(MatrixRun,next_run['id']).status='cancelled';db.commit()
        listed=self.request('GET','/hub-v5/environments').json()['items'][0]['operations']
        self.assertEqual(listed['listing']['last_success_at'],'2026-11-15T10:30:00+00:00')
        self.assertTrue(listed['listing']['partial'])
        self.assertTrue(listed['listing']['last_success_partial'])
        self.assertEqual(listed['collection']['status'],'cancelled')
        self.assertEqual(listed['collection']['last_success_at'],completed)
        with self.sessions() as db:
            actor=db.get(User,1)
            db.info['matrix_local_agent_id']=2
            self.assertEqual(s.operation_views(db,[self.env],actor)[self.env],{})
            db.info.pop('matrix_local_agent_id')
            db.get(MatrixRun,run['id']).owner_id=3
            db.get(MatrixRun,new['id']).owner_id=3
            db.commit()
        listed=self.request('GET','/hub-v5/environments').json()['items'][0]['operations']
        self.assertNotIn('listing',listed)
        self.assertNotIn('last_success_at',listed['collection'])

    def test_environment_current_task_uses_latest_run_across_types_within_scope(self):
        def insert(db, tasks, status, stage=None, owner=1, agent=1, shop_type='cross_border'):
            run = MatrixRun(company_id=1, owner_id=owner, agent_id=agent, plan_revision=1,
                idempotency_key=str(uuid4()), request_hash='a'*64, frozen={'config': {'tasks': tasks}}, status=status)
            db.add(run)
            db.flush()
            item = MatrixItem(company_id=1, run_id=run.id, agent_id=agent, environment_id=self.env,
                shop_type=shop_type, status=status, stage=stage or status)
            db.add(item)
            db.flush()
            return item.id

        with self.sessions() as db:
            insert(db, ['promotion.flash_sale.renew'], 'awaiting_attention')
            insert(db, [s.REPORTS_TASK], 'failed')
            latest_id = insert(db, ['listing.catalog', 'shop.collect'], 'partial_success')
            insert(db, ['shop.collect'], 'queued', owner=3)
            insert(db, ['shop.collect'], 'failed', shop_type='local')
            db.commit()

        row = self.request('GET', '/hub-v5/environments').json()['items'][0]
        self.assertEqual(row['latest_item']['id'], latest_id)
        self.assertEqual(row['current_tasks'], [{'tasks': ['listing.catalog', 'shop.collect'],
            'status': 'partial_success', 'stage': 'partial_success', 'submission': 'not_started'}])

        with self.sessions() as db:
            newest_id = insert(db, [s.ORDERS_TASK], 'succeeded', agent=2)
            db.commit()
            actor, env = db.get(User, 1), db.get(MatrixEnvironment, self.env)
            db.info['matrix_local_agent_id'] = 1
            self.assertEqual(s.env_view(db, env, actor)['current_tasks'], row['current_tasks'])
            db.info['matrix_local_agent_id'] = 2
            self.assertEqual(s.env_view(db, env, actor)['current_tasks'][0]['status'], 'succeeded')

        row = self.request('GET', '/hub-v5/environments').json()['items'][0]
        self.assertEqual(row['latest_item']['id'], newest_id)
        self.assertEqual(row['current_tasks'], [{'tasks': [s.ORDERS_TASK], 'status': 'succeeded',
            'stage': 'succeeded', 'submission': 'not_started'}])

    def test_collected_filter_matches_saved_snapshots_across_list_metrics_and_exports(self):
        own,_=self.make_run();item,creds=self.claim(own);shop=self.bind(item,creds)
        _,result=self.upload(item,creds,self.package())
        self.assertEqual(result.status_code,200,result.text)
        self.sync(1,[{'container_code':'env-1','name':'测试环境','site':'MY'},
                     {'container_code':'env-empty','name':'未采集环境','site':'MY'}],version=1999999999)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'}).status_code,200)
        # 后续运行尚未采集，也不应遮蔽已有快照。
        self.make_run()
        for value,name,count in (('true','测试环境',1),('false','未采集环境',0)):
            with self.subTest(collected=value):
                params={'collected':value}
                listed=self.request('GET','/hub-v5/environments',params=params).json()
                self.assertEqual(listed['total'],1)
                self.assertEqual(listed['items'][0]['name'],name)
                metrics=self.request('GET','/hub-v5/shops/metrics',params=params).json()
                self.assertEqual((metrics['total'],metrics['collected']),(1,count))
                exported=self.request('GET','/hub-v5/exports',params=params)
                self.assertEqual(exported.status_code,200,exported.text)
                records=list(csv.reader(io.StringIO(exported.text.lstrip('\ufeff'))))
                self.assertEqual(len(records),2)
                self.assertIn(name,records[1][0])
        self.assertEqual(self.request('GET','/hub-v5/environments').json()['total'],2)
        with self.sessions() as db:
            db.get(MatrixRun,own['id']).owner_id=3;db.commit()
        self.assertEqual(self.request('GET','/hub-v5/environments',params={'collected':'true'}).json()['total'],0)
        self.assertEqual(self.request('GET','/hub-v5/environments',params={'collected':'false'}).json()['total'],2)

    def test_shared_shop_snapshots_history_and_exports_are_owner_scoped(self):
        own,_=self.make_run();item,creds=self.claim(own);shop=self.bind(item,creds)
        snapshot,result=self.upload(item,creds,self.package())
        self.assertEqual(result.status_code,200,result.text)
        member=self.member_run()
        with self.sessions() as db:
            member_item=db.get(MatrixItem,member['items'][0]['id'])
            member_item.shop_id=shop
            db.get(MatrixEnvironment,member_item.environment_id).shop_id=shop
            original=db.get(MatrixCollection,snapshot)
            other=MatrixCollection(company_id=1,item_id=member_item.id,shop_id=shop,content_hash='f'*64,
                part_count=1,header=copy.deepcopy(original.header),status='committed',committed_at=datetime.utcnow())
            db.add(other);db.flush()
            db.add(MatrixPart(kind='collection',parent_id=other.id,number=0,digest='f'*64,payload=[{'external_id':'private','name':'成员私有商品','active':True,'impressions':99,'clicks':9}]))
            db.get(MatrixShop,shop).snapshot_id=other.id
            other_id=other.id;db.commit()
        for uid,expected,impressions in ((1,snapshot,10),(2,other_id,99)):
            with self.subTest(uid=uid):
                env=self.request('GET','/hub-v5/environments',uid=uid).json()['items'][0]
                self.assertEqual(env['snapshot']['id'],expected)
                self.assertEqual(env['snapshot']['impressions'],impressions)
                detail=self.request('GET',f'/hub-v5/shops/{shop}/snapshots',uid=uid).json()
                self.assertEqual(detail['snapshot']['id'],expected)
                metrics=self.request('GET','/hub-v5/shops/metrics',uid=uid).json()
                self.assertEqual(metrics['windows'][0]['impressions'],impressions)
                history=self.request('GET','/hub-v5/runs',uid=uid,params={'environment_id':env['id']}).json()
                self.assertEqual(history['total'],1)
                exported=self.request('GET','/hub-v5/exports',uid=uid)
                self.assertEqual(exported.status_code,200,exported.text)
                self.assertIn(str(impressions),exported.text)
        # 有环境访问权但未亲自采集时，不回退到其他人的快照。
        with self.sessions() as db:
            db.get(MatrixRun,own['id']).owner_id=3;db.commit()
        self.assertIsNone(self.request('GET',f'/hub-v5/shops/{shop}/snapshots').json()['snapshot'])
        self.assertEqual(self.request('GET','/hub-v5/shops/metrics').json()['collected'],0)
        self.assertEqual(self.request('GET',f'/hub-v5/shops/{shop}/export').status_code,404)

    def test_revocation_stops_active_runs_but_allows_final_reports_without_releasing_unknown_locks(self):
        run=self.member_run();item,creds=self.claim(run,8)
        result=self.request('PUT','/hub-v5/admin/members/2',json={'enabled':False,'expected_revision':1})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.ar('GET','/agent/queue',8).json()['items'],[])
        with self.sessions() as db:lease_before=db.get(MatrixAttempt,db.get(MatrixItem,item).attempt_id).lease_until
        renewed=self.ar('POST',f'/agent/items/{item}/renew',8,json=creds)
        self.assertEqual(renewed.status_code,200,renewed.text);self.assertTrue(renewed.json()['stop_requested'])
        with self.sessions() as db:self.assertEqual(db.get(MatrixAttempt,db.get(MatrixItem,item).attempt_id).lease_until,lease_before)
        denied=self.ar('POST',f'/agent/items/{item}/identity',8,json={**creds,'identity':{'site':'MY','external_id':'must-not-bind','name':'禁止新操作'}})
        self.assertEqual(denied.status_code,403)
        report=self.ar('POST',f'/agent/items/{item}/report',8,json={**creds,'status':'awaiting_attention','message':'权限收回，已停止'})
        self.assertEqual(report.status_code,200,report.text)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixRun,run['id']).status,'awaiting_attention')
            self.assertEqual(db.scalar(select(HubRuntimeLock).where(HubRuntimeLock.matrix_item_id==item)).matrix_item_id,item)

    def test_revoked_unknown_submission_requires_reauthorized_owner_to_resolve(self):
        run=self.member_run();item,creds=self.claim(run,8);shop=self.bind(item,creds,agent=8)
        with self.sessions() as db:
            task=HubUploadTask(company_id=1,created_by=2,agent_id=8,matrix_item_id=item,export_filename='unknown.xlsx',status='awaiting_attention')
            db.add(task);db.flush()
            row=db.get(MatrixItem,item);row.upload_task_id=task.id;row.submission='unknown';row.status='awaiting_attention'
            record=db.get(MatrixRun,run['id']);record.status='awaiting_attention';record.frozen={**record.frozen,'config':{'tasks':['listing.catalog']}}
            db.commit();task_id=task.id
        self.assertEqual(self.request('PUT','/hub-v5/admin/members/2',json={'enabled':False,'expected_revision':1}).status_code,200)
        path=f'/hub-v5/run-items/{item}/resolve'
        self.assertEqual(self.request('POST',path,json={'action':'confirm-not-submitted','evidence':'管理员不能代为查看处理'}).status_code,404)
        self.assertEqual(self.request('POST',path,uid=2,json={'action':'confirm-not-submitted','evidence':'未授权不能处理'}).status_code,403)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixItem,item).submission,'unknown')
            self.assertEqual(db.scalar(select(HubRuntimeLock).where(HubRuntimeLock.company_id==1)).matrix_item_id,item)
        self.assertEqual(self.request('PUT','/hub-v5/admin/members/2',json={'enabled':True,'expected_revision':2}).status_code,200)
        self.assertEqual(self.request('POST',path,uid=2,json={'action':'cancel','evidence':'平台已经核对没有提交'}).status_code,409)
        with self.sessions() as db:
            row=db.get(MatrixItem,item);row.result={'listing':{'accepted':[0]}};db.commit()
        self.assertEqual(self.request('POST',path,uid=2,json={'action':'confirm-not-submitted','evidence':'平台已经核对没有提交'}).status_code,409)
        with self.sessions() as db:db.get(MatrixItem,item).result={};db.commit()
        result=self.request('POST',path,uid=2,json={'action':'confirm-not-submitted','evidence':'平台已经核对没有任何商品提交'})
        self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            self.assertEqual(db.get(HubUploadTask,task_id).status,'cancelled')
            self.assertEqual(db.get(HubUploadTask,task_id).resolved_by,2)
            self.assertEqual(db.get(MatrixItem,item).submission,'not_started')
            self.assertIsNone(db.scalar(select(HubRuntimeLock).where(HubRuntimeLock.company_id==1)).matrix_item_id)

    def test_claim_and_scheduler_recheck_matrix_grant(self):
        run=self.member_run();item=run['items'][0]['id']
        with self.sessions() as db:
            db.get(MatrixMemberPermission,2).enabled=False
            plan=db.get(MatrixPlan,run['plan_id']);plan.config={**plan.config,'scheduled':True,'time':'09:00','timezone':'Asia/Shanghai'};db.commit()
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/claim',8,json={}).status_code,403)
        from app.hub_v5.worker import schedule_plan
        with self.sessions() as db:
            schedule_plan(db,run['plan_id']);self.assertEqual(db.scalar(select(__import__('sqlalchemy').func.count()).select_from(MatrixFire)),0)

    def test_admin_statistics_are_tenant_scoped_deduplicated_and_use_hong_kong_dates(self):
        with self.sessions() as db:
            db.add(MatrixShop(id=50,company_id=1,site='MY',external_id='same-shop',name='同店'))
            db.get(MatrixEnvironment,self.env).shop_id=50
            env=MatrixEnvironment(company_id=1,hub_identity='team-1',container_code='second-env',name='同店另一个环境',shop_id=50,observed_site='MY',shop_type='cross_border');db.add(env);db.flush()
            db.add(MatrixAccess(agent_id=2,environment_id=env.id,available=True))
            for identity,owner,agent,company,status,task,created in (
                (10,1,1,1,'succeeded','shop.collect',datetime(2026,11,5,16,30)),
                (11,2,2,1,'failed','shop.collect',datetime(2026,11,5,17)),
                (12,2,2,1,'partial_success','listing.catalog',datetime(2026,11,5,18)),
                (13,1,1,1,'cancelled','shop.collect',datetime(2026,11,5,19)),
                (14,5,3,2,'succeeded','shop.collect',datetime(2026,11,5,17)),
                (15,1,1,1,'succeeded','shop.collect',datetime(2026,11,5,15,30))):
                db.add(MatrixRun(id=identity,company_id=company,owner_id=owner,agent_id=agent,plan_id=1,plan_revision=1,idempotency_key=str(identity),request_hash='x'*64,frozen={'config':{'tasks':[task]}},status=status,created_at=created))
                if company==1:db.add(MatrixItem(company_id=1,run_id=identity,agent_id=agent,environment_id=self.env,status=status))
            db.commit()
        endpoint='/hub-v5/admin/statistics?start=2026-11-06&end=2026-11-06'
        response=self.request('GET',endpoint);self.assertEqual(response.status_code,200,response.text)
        data=response.json();self.assertEqual(data['summary']['total'],2);self.assertAlmostEqual(data['summary']['success_rate'],1)
        self.assertEqual(data['current']['environments'],2);self.assertEqual(data['current']['shops'],1)
        self.assertEqual(data['current']['authorized_members'],1)
        self.assertEqual(data['daily'][0]['total'],2)
        self.assertEqual(self.request('GET',endpoint+'&user_id=2').status_code,404)
        self.assertEqual(self.request('GET',endpoint+'&task=shop.collect').json()['summary']['total'],2)
        self.assertEqual(self.request('GET',endpoint+'&site=MY').json()['summary']['total'],2)
        self.assertEqual(self.request('GET',endpoint+'&agent_id=3').status_code,404)
        self.assertEqual(self.request('GET','/hub-v5/admin/statistics?start=2025-01-01&end=2026-11-06').status_code,422)


    def test_update_recovery_state_and_retry_are_device_scoped(self):
        payload={'install_uuid':str(__import__('uuid').UUID(int=1)),'version':'5.3.0','hub_connected':True,
            'capabilities':{'shop.collect':['MY'],'listing.catalog':['MY']},
            'update_state':{'manual_required':True,'status':'manual_required','error_code':'LAUNCH_PERMISSION_DENIED',
                'failed_sha256':'a'*64,'release_id':'7','distribution':'internal','target_version':'5.4.0',
                'download_url':'https://attacker.invalid/file','token':'must-not-persist'}}
        response=self.ar('POST','/agent/heartbeat',json=payload);self.assertEqual(response.status_code,200,response.text)
        with self.sessions() as db:
            state=db.get(MatrixDevice,1).update_state
            self.assertIs(state['manual_required'],True);self.assertNotIn('download_url',state);self.assertNotIn('token',state)
        self.assertEqual(self.request('POST','/hub-v5/agents/1/commands',uid=2,json={'kind':'retry_update'}).status_code,404)
        self.assertEqual(self.request('POST','/hub-v5/agents/1/commands',uid=5,json={'kind':'retry_update'}).status_code,404)
        response=self.request('POST','/hub-v5/agents/1/commands',json={'kind':'retry_update'})
        self.assertEqual(response.status_code,200,response.text)
        rows=self.ar('GET','/agent/commands').json()
        self.assertTrue(any(row['kind']=='retry_update' and row['payload']=={'expected_sha256':'a'*64} for row in rows))
        payload['update_state']['error_code']='PACKAGE_VALIDATION_FAILED'
        self.assertEqual(self.ar('POST','/agent/heartbeat',json=payload).status_code,200)
        self.assertEqual(self.request('POST','/hub-v5/agents/1/commands',json={'kind':'retry_update'}).status_code,409)


class MatrixMigrationSQLTests(unittest.TestCase):
    def test_local_report_migration_preserves_existing_cross_border_data(self):
        from alembic import command
        from sqlalchemy import create_engine, text
        from app.schema_version import alembic_config

        with create_engine('sqlite://').begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, '20261124_86')
            connection.execute(text("INSERT INTO matrix_settlement_orders "
                                    "(id, company_id, owner_id, environment_id, order_number) VALUES (1, 1, 1, 1, '123')"))
            connection.execute(text("INSERT INTO matrix_settlement_lines (order_id, statement_number, sku_number, "
                                    "settled_on, currency, revenue, settlement, source_details) "
                                    "VALUES (1, 'statement', 'sku', '2026-11-24', 'MYR', 12, 10, '[]')"))
            connection.execute(text("INSERT INTO matrix_settlement_syncs (company_id, owner_id, environment_id, "
                                    "covered_from, covered_through) VALUES (1, 1, 1, '2026-11-01', '2026-11-24')"))
            command.upgrade(config, 'head')
            self.assertEqual(connection.execute(text('SELECT shop_type FROM matrix_settlement_orders')).scalar(), 'cross_border')
            self.assertEqual(connection.execute(text('SELECT shop_type FROM matrix_settlement_syncs')).scalar(), 'cross_border')
            connection.execute(text("INSERT INTO matrix_settlement_orders "
                                    "(company_id, owner_id, environment_id, shop_type, order_number) VALUES (1, 1, 1, 'local', '123')"))
            command.downgrade(config, '20261124_86')
            self.assertEqual(connection.execute(text('SELECT id FROM matrix_settlement_orders')).scalars().all(), [1])
            self.assertEqual(connection.execute(text('SELECT statement_number FROM matrix_settlement_lines')).scalar(), 'statement')
            self.assertEqual(connection.execute(text('SELECT covered_through FROM matrix_settlement_syncs')).scalar(), '2026-11-24')

    def test_shop_type_migration_backfills_existing_environments_only(self):
        from alembic import command
        from sqlalchemy import create_engine, text
        from app.schema_version import alembic_config

        engine=create_engine('sqlite://')
        with engine.begin() as connection:
            config=alembic_config(connection)
            command.upgrade(config,'20261121_83')
            insert=text("INSERT INTO matrix_environments (id, company_id, hub_identity, container_code, name, "
                "group_name, serial, account_names, revision, observed_at) "
                "VALUES (:id, 1, 'team', :code, '测试环境', '', '', '[]', 1, CURRENT_TIMESTAMP)")
            connection.execute(insert,{'id':1,'code':'old'})
            command.upgrade(config,'head')
            connection.execute(insert,{'id':2,'code':'new'})
            self.assertEqual(connection.execute(text('SELECT shop_type FROM matrix_environments ORDER BY id')).scalars().all(),
                ['cross_border',None])
        engine.dispose()

    def test_upgrade_from_main_preserves_legacy_locks_and_downgrade(self):
        from alembic import command
        from alembic.script import ScriptDirectory
        from sqlalchemy import create_engine, inspect, text
        from app.schema_version import alembic_config

        engine = create_engine('sqlite://')
        try:
            with engine.begin() as connection:
                config = alembic_config(connection)
                self.assertEqual(len(ScriptDirectory.from_config(config).get_heads()), 1)
                command.upgrade(config, '20261105_69')
                connection.execute(text("INSERT INTO hub_runtime_locks "
                    "(id, company_id, container_code, task_id) VALUES (1, 1, 'legacy-env', 42)"))
                command.upgrade(config, 'head')
                self.assertEqual(tuple(connection.execute(text("SELECT container_code, task_id, "
                    "matrix_item_id, fencing FROM hub_runtime_locks WHERE id=1")).one()),
                    ('legacy-env', 42, None, 0))
                tables = inspect(connection).get_table_names()
                self.assertIn('design_groups', tables)
                self.assertNotIn('matrix_allocations', tables)
                self.assertIn('connector_releases', tables)
                self.assertIn('matrix_flash_activities', tables)
                self.assertIn('matrix_flash_renewals', tables)
                self.assertIn('matrix_flash_snapshots', tables)
                self.assertIn('matrix_attention_checks', tables)
                self.assertTrue({'matrix_settlement_orders', 'matrix_settlement_lines', 'matrix_settlement_syncs',
                                 'matrix_local_settlement_lines'} <= set(tables))
                command.downgrade(config, '20261105_69')
                self.assertNotIn('matrix_allocations', inspect(connection).get_table_names())
                self.assertEqual(tuple(connection.execute(text("SELECT container_code, task_id "
                    "FROM hub_runtime_locks WHERE id=1")).one()), ('legacy-env', 42))
        finally:
            engine.dispose()

    def test_operation_migration_archives_debug_plans_without_conversion(self):
        from alembic import command
        from sqlalchemy import create_engine, text, inspect
        from app.schema_version import alembic_config
        engine=create_engine('sqlite://')
        try:
            with engine.begin() as connection:
                config=alembic_config(connection);command.upgrade(config,'20261108_72')
                connection.execute(text("INSERT INTO matrix_plans (id,company_id,owner_id,agent_id,name,revision,config,deleted,updated_at) VALUES (1,1,1,1,'调试方案',1,'{}',false,CURRENT_TIMESTAMP)"))
                command.upgrade(config,'head')
                self.assertEqual(connection.execute(text('SELECT deleted FROM matrix_plans WHERE id=1')).scalar(),1)
                self.assertEqual(connection.execute(text('SELECT COUNT(*) FROM matrix_operations')).scalar(),0)
                self.assertIn('matrix_operations',inspect(connection).get_table_names())
        finally: engine.dispose()

    def test_environment_target_migration_supports_mysql_and_mariadb_sql(self):
        from io import StringIO
        from types import SimpleNamespace
        from alembic import command
        from app.schema_version import alembic_config
        for dialect in ('mysql','mariadb'):
            config=alembic_config();output=StringIO();config.output_buffer=output
            with patch('app.config.get_settings',return_value=SimpleNamespace(database_url=f'{dialect}+pymysql://test@localhost/test')):
                command.upgrade(config,'20261108_73:20261108_74',sql=True)
            sql=output.getvalue()
            self.assertIn('environment_id',sql)
            self.assertIn('uq_matrix_shop_environment',sql)

    def test_operation_migration_supports_mysql_and_mariadb_sql(self):
        from io import StringIO
        from types import SimpleNamespace
        from alembic import command
        from app.schema_version import alembic_config
        for dialect in ('mysql','mariadb'):
            config=alembic_config();output=StringIO();config.output_buffer=output
            with patch('app.config.get_settings',return_value=SimpleNamespace(database_url=f'{dialect}+pymysql://test@localhost/test')):
                command.upgrade(config,'20261108_72:20261108_73',sql=True)
            sql=output.getvalue()
            self.assertIn('CREATE TABLE matrix_operations',sql)
            self.assertIn('ALTER TABLE matrix_runs',sql)

    def test_new_migration_supports_mysql_offline_sql(self):
        from io import StringIO
        from types import SimpleNamespace
        from alembic import command
        from app.schema_version import alembic_config
        for dialect in ('mysql','mariadb'):
            config=alembic_config();output=StringIO();config.output_buffer=output
            with patch('app.config.get_settings',return_value=SimpleNamespace(database_url=f'{dialect}+pymysql://test@localhost/test')):
                command.upgrade(config,'20261105_69:20261106_70',sql=True)
            sql=output.getvalue()
            self.assertIn('matrix_allocations',sql);self.assertIn('uq_matrix_shop_combination',sql)
            self.assertIn('fencing INTEGER',sql);self.assertIn('version BIGINT',sql)
            self.assertNotIn('DROP TABLE',sql)


class MatrixMemberMigrationTests(unittest.TestCase):
    def test_existing_connector_users_are_preserved_and_new_members_remain_ungranted(self):
        from alembic import command
        from sqlalchemy import create_engine, text
        from app.schema_version import alembic_config
        engine=create_engine('sqlite://')
        try:
            with engine.begin() as connection:
                config=alembic_config(connection);command.upgrade(config,'20261106_70')
                connection.execute(text("INSERT INTO companies (id,name,is_active,created_at) "
                                        "VALUES (1,'迁移公司',1,CURRENT_TIMESTAMP)"))
                for uid, role in ((1, Role.COMPANY_ADMIN), (2, Role.MEMBER), (3, Role.MEMBER), (4, Role.DESIGNER)):
                    connection.execute(text("INSERT INTO users (id,company_id,name,email,password_hash,role,"
                                            "token_version,is_active,created_at) "
                                            "VALUES (:uid,1,:name,:email,'unused',:role,0,1,CURRENT_TIMESTAMP)"),
                                       {"uid": uid, "name": f"成员{uid}", "email": f"migration{uid}@test.invalid",
                                        "role": role.name})
                for uid in (2, 4):
                    connection.execute(text("INSERT INTO hub_agents (id,company_id,user_id,name,platform,is_active,"
                                            "token_hash,created_at) "
                                            "VALUES (:uid,1,:uid,:name,'macos',1,:token,CURRENT_TIMESTAMP)"),
                                       {"uid": uid, "name": f"旧电脑{uid}", "token": str(uid) * 64})
                command.upgrade(config,'head')
                rows=connection.execute(text('SELECT user_id,enabled,collect_enabled,listing_enabled,view_scope FROM matrix_member_permissions')).all()
                self.assertEqual([tuple(row) for row in rows],[(2,1,1,1,'own')])
        finally:engine.dispose()

    def test_permission_migration_has_portable_mysql_and_mariadb_sql(self):
        from io import StringIO
        from types import SimpleNamespace
        from alembic import command
        from app.schema_version import alembic_config
        for dialect in ('mysql','mariadb'):
            config=alembic_config();output=StringIO();config.output_buffer=output
            with patch('app.config.get_settings',return_value=SimpleNamespace(database_url=f'{dialect}+pymysql://test@localhost/test')):
                command.upgrade(config,'20261106_70:20261106_71',sql=True)
            self.assertIn('matrix_member_permissions',output.getvalue())
            self.assertIn('INSERT INTO matrix_member_permissions',output.getvalue())
