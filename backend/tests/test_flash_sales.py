"""秒杀续期的真实HTTP、数据库阶段与调度回归。"""
import unittest
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
from unittest.mock import patch
from sqlalchemy import select
from test_tk_matrix import MatrixTests
from app.models import HubRuntimeLock
from app.hub_v5.models import MatrixDevice, MatrixFlashActivity, MatrixFlashRenewal, MatrixFlashSnapshot, MatrixItem, MatrixRun, MatrixPlan, MatrixFire
from app.hub_v5 import service as s

TASK='promotion.flash_sale.renew'


class FlashSaleTests(MatrixTests):
    def flash_run(self,selected=None):
        with self.sessions() as db:
            device=db.get(MatrixDevice,1)
            device.capabilities={**device.capabilities,TASK:['MY']};db.commit()
        pv=self.request('POST','/hub-v5/manual/preview',json={'environment_ids':[self.env],'tasks':[TASK]})
        self.assertEqual(pv.status_code,200,pv.text);self.assertFalse(pv.json()['errors'])
        created=self.client.post('/hub-v5/manual/runs',json={'previews':[{'preview_token':b['preview_token'],'expected_revision':b['revision']} for b in pv.json()['batches']]},headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':str(uuid4())})
        self.assertEqual(created.status_code,200,created.text)
        run=created.json()['items'][0];item,creds=self.claim(run)
        return run,item,creds

    def observation(self,external='old',hours=1,status='ongoing'):
        return {'external_id':external,'name':'测试秒杀','activity_type':'商家秒杀活动','status':status,
            'ends_at':(datetime.now(timezone.utc)+timedelta(hours=hours)).isoformat(),'product_count':2}

    def scan_flash(self,item,creds,activities):
        result=self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':True,'activities':activities})
        self.assertEqual(result.status_code,200,result.text);return result.json()['renewals']

    def step_flash(self,item,creds,rid,stage,**values):
        return self.ar('POST',f'/agent/items/{item}/flash-sales/{rid}/step',json={**creds,'stage':stage,**values})

    def finish_flash(self,item,creds):
        r=self.ar('POST',f'/agent/items/{item}/flash-sales/complete',json=creds)
        self.assertEqual(r.status_code,200,r.text)
        return self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'})

    def allow_manual_selection(self):
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.update_state = {**device.update_state, 'manual_flash_selection': True, 'manual_flash_recheck': True}
            db.commit()

    def dashboard(self, **filters):
        response = self.request('POST', '/hub-v5/flash-sales/dashboard', json=filters)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_dashboard(self):
        self.assertEqual(self.dashboard()['shops'][0]['coverage'], 'missing')
        missing = self.dashboard(grouped=True, include_empty=True, coverage='missing', search='env-1')
        self.assertEqual(missing['matched_shops'], [self.env])
        self.assertEqual(missing['total'], 0)
        run, _ = self.readonly_sync()
        item, creds = self.claim(run)
        self.scan_flash(item, creds, [self.observation('soon'), self.observation('old', -100, 'expired')])
        self.finish_flash(item, creds)
        data = self.dashboard(page_size=1)
        self.assertEqual(data['total'], 2)
        self.assertEqual(data['shops'][0]['coverage'], 'risk')
        self.assertEqual(data['items'][0]['external'], 'soon')
        self.assertEqual(len(self.dashboard(selection=True, page_size=1)['items']), 2)
        self.assertEqual(self.dashboard(status='soon', renewal='eligible')['total'], 1)
        self.assertEqual(self.dashboard(status='expired')['total'], 0)
        self.assertEqual(self.dashboard(search='env-1')['total'], 2)
        self.assertEqual(self.dashboard(environment_ids=[])['shops'], [])
        other = self.request('POST', '/hub-v5/flash-sales/dashboard', uid=5, json={'environment_ids':[self.env]})
        self.assertEqual(other.json()['items'], [])
        self.assertEqual(self.request('GET', '/hub-v5/flash-sales/history?sync=true').json()['items'][0]['done'], 1)
        with patch('app.hub_v5.flash_dashboard.s.utcnow', return_value=datetime.utcnow()+timedelta(hours=2)):
            self.assertEqual(self.dashboard()['shops'][0]['coverage'], 'gap')
            self.assertEqual(self.dashboard(stale_hours=1)['shops'][0]['coverage'], 'gap')
        with patch('app.hub_v5.flash_dashboard.s.utcnow', return_value=datetime.now(timezone.utc).replace(tzinfo=None)+timedelta(hours=49)):
            self.assertEqual(self.dashboard()['shops'][0]['coverage'], 'gap')

    def test_dashboard_scheduled_coverage(self):
        run, _ = self.readonly_sync()
        item, creds = self.claim(run)
        self.scan_flash(item, creds, [self.observation('next', 80, 'scheduled')])
        self.finish_flash(item, creds)
        shop = self.dashboard()['shops'][0]
        self.assertEqual((shop['coverage'], shop['scheduled'], shop['ongoing']), ('covered', 1, 0))
        self.assertEqual(self.dashboard(coverage='active')['total'], 0)

    def test_dashboard_expiry_windows(self):
        run, _ = self.readonly_sync()
        item, creds = self.claim(run)
        self.scan_flash(item, creds, [self.observation(str(h), h) for h in (12, 24, 48, 72, 80)] + [
            self.observation('older', -73, 'expired'), self.observation('past', -71, 'expired'),
            self.observation('latest', -1, 'expired'), self.observation('terminated', -2, 'terminated')])
        self.finish_flash(item, creds)
        for hours, expected in [(6, 0), (24, 2), (72, 4)]:
            data = self.dashboard(grouped=True, status='soon', hours=hours)
            shop = data['shops'][0]
            self.assertEqual((shop['due_24h'], shop['expired_72h']), (2, 2))
            self.assertEqual((shop['soon'], data['total']), (expected, expected))

        expired = self.dashboard(grouped=True, status='expired', order='desc')
        self.assertEqual(expired['total'], expired['shops'][0]['expired_72h'])
        self.assertEqual([a['external'] for a in expired['items']], ['latest', 'past'])
        self.assertEqual(expired['shops'][0]['unrenewed_72h'], 2)
        self.assertEqual(self.dashboard(status='expired_unrenewed')['total'], 2)
        with self.sessions() as db:
            for activity, stage in zip(expired['items'], ('published', 'failed')):
                db.add(MatrixFlashRenewal(company_id=1, activity_id=activity['id'], item_id=item, stage=stage))
            db.commit()
        pending = self.dashboard(grouped=True, status='expired_unrenewed')
        self.assertEqual([a['external'] for a in pending['items']], ['past'])
        self.assertEqual(pending['total'], pending['shops'][0]['unrenewed_72h'])
        with self.sessions() as db:
            db.scalar(select(MatrixFlashRenewal).where(MatrixFlashRenewal.stage == 'failed')).stage = 'published'
            db.commit()
        empty = self.dashboard(grouped=True, status='expired_unrenewed', include_empty=True)
        self.assertEqual((empty['total'], empty['matched_shops']), (0, []))
        for filters in (dict(status='ongoing'), dict(shops_only=True), dict(renewal='published')):
            shop = self.dashboard(**filters)['shops'][0]
            self.assertEqual((shop['unrenewed_72h'], shop['expired_72h']), (0, 2))

    def test_dashboard_operation_history(self):
        sync, _ = self.readonly_sync()
        item, creds = self.claim(sync)
        self.scan_flash(item, creds, [self.observation()])
        self.finish_flash(item, creds)
        renew, item, creds = self.flash_run()
        self.scan_flash(item, creds, [self.observation()])
        url = '/hub-v5/flash-sales/history?operation='
        history = self.request('GET', url+'all').json()
        self.assertEqual(history['total'], 2)
        self.assertEqual([(r['id'], r['operation']) for r in history['items']],
                         [(renew['id'], 'renew'), (sync['id'], 'sync')])
        self.assertEqual(history['items'][0]['total'], 1)
        self.assertEqual(history['items'][1]['counts'], {'succeeded': 1})
        for operation, run in [('sync', sync), ('renew', renew)]:
            filtered = self.request('GET', url+operation).json()
            self.assertEqual(filtered['total'], 1)
            self.assertEqual(filtered['items'][0]['id'], run['id'])
        self.assertEqual(self.request('GET', url+'all&page=2').json(), {'total': 2, 'items': []})
        self.assertEqual(self.request('GET', url+'all', uid=5).json()['items'], [])

    def test_dashboard_renewal(self):
        run, item, creds = self.flash_run()
        self.scan_flash(item, creds, [self.observation()])
        row = self.dashboard(renewal='running')['items'][0]
        self.assertFalse(row['eligible'])
        self.assertEqual(row['run_id'], run['id'])
        history = self.request('GET', '/hub-v5/flash-sales/history').json()
        self.assertEqual(history['items'][0]['total'], 1)

    def set_activity(self, identity, status):
        env = next(row for row in self.request('GET','/hub-v5/environments').json()['items'] if row['id']==identity)
        response = self.request('PATCH', '/hub-v5/environments/overrides', json={
            'environments':[{'id':identity, 'expected_revision':env['revision']}], 'activity_status':status})
        self.assertEqual(response.status_code, 200, response.text)

    def test_dashboard_activity_status(self):
        run, _ = self.readonly_sync()
        item, creds = self.claim(run)
        self.scan_flash(item, creds, [self.observation()])
        self.finish_flash(item, creds)
        activity = self.dashboard()['items'][0]['id']
        for status in ('inactive', 'closed', 'normal', 'unchecked'):
            self.set_activity(self.env, status)
            visible = status in ('normal', 'unchecked')
            self.assertEqual(self.request('GET','/hub-v5/environments').json()['items'][0]['activity_status'], status)
            result = self.dashboard(grouped=True, environment_ids=[self.env])
            for key in ('groups','shops','options','items'):
                self.assertEqual(len(result[key]), int(visible), key)
            self.assertEqual(self.dashboard(selection=True, activity_ids=[activity])['total'], int(visible))
            self.assertEqual(self.request('GET','/hub-v5/flash-sales/history?sync=true').json()['total'], int(visible))
            self.assertEqual(self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales').json()['total'], 1)

    def test_dashboard_grouped_paging_and_selection(self):
        run, _ = self.readonly_sync()
        item, creds = self.claim(run)
        self.scan_flash(item, creds, [self.observation(f'row-{i}', i) for i in range(24, 0, -1)] + [
            self.observation('next', 48, 'scheduled'), self.observation('past', -1, 'expired'),
            self.observation('ended', -2, 'terminated')])
        self.finish_flash(item, creds)
        params = dict(grouped=True, status='ongoing', page_size=50)
        for size in (50, 100, 200):
            result = self.dashboard(grouped=True, page_size=size, group_limits={str(i):40 for i in range(1, size+1)})
            self.assertEqual(result['shop_total'], 1)
        self.assertEqual(self.request('POST', '/hub-v5/flash-sales/dashboard',
                                      json={'grouped':True, 'page_size':201}).status_code, 422)
        first = self.dashboard(**params)
        self.assertEqual((first['total'], first['shop_total'], len(first['items'])), (24, 1, 20))
        self.assertEqual(first['items'][0]['external'], 'row-1')
        group = first['groups'][0]
        self.assertEqual(len(group['eligible_ids']), 24)
        self.assertEqual(group['ids'], group['eligible_ids'])
        self.assertEqual(self.dashboard(**params, page=2)['items'], [])
        expanded = self.dashboard(grouped=True, group_limits={str(self.env):40})
        self.assertEqual([r['status'] for r in expanded['items'][-3:]], ['scheduled','expired','terminated'])
        filtered = self.dashboard(grouped=True, status='soon', hours=6, renewal='eligible')
        self.assertEqual(filtered['groups'][0]['ids'], group['ids'][:6])
        selection = self.dashboard(**params, selection=True, activity_ids=group['ids'])
        self.assertEqual([r['id'] for r in selection['items']], group['ids'])

    def test_dashboard_cross_shop_selection(self):
        from app.hub_v5.flash_sales import COLLECT_TASK
        ids = self.sync(1, [{'container_code':f'env-{i}', 'name':f'店铺{i}', 'site':'MY'}
                            for i in range(1, 4)], version=int(datetime.now().timestamp())+10)
        self.allow_manual_selection()
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, TASK:['MY'], COLLECT_TASK:['MY']}
            db.commit()
        headers = {'Authorization':f'Bearer {self.tokens[1]}', 'X-Matrix-Install-UUID':str(UUID(int=1))}

        def submit(path, payload):
            preview = self.client.post('/hub-v5/'+path, json=payload, headers=headers).json()
            self.assertFalse(preview['errors'], preview)
            body = {'previews':[{'preview_token':b['preview_token'], 'expected_revision':b['revision']}
                                for b in preview['batches']]}
            result = self.client.post('/hub-v5/manual/runs', json=body, headers={**headers,'Idempotency-Key':str(uuid4())})
            self.assertEqual(result.status_code, 200, result.text)
            return result.json()['items'][0]

        sync = submit('manual/preview', {'environment_ids':ids, 'tasks':[COLLECT_TASK]})
        self.assertEqual(len(sync['items']), 3)
        for i, entry in enumerate(sync['items']):
            item, creds = self.claim({'items':[entry]})
            self.scan_flash(item, creds, [self.observation('same', i+1)] if i<2 else [])
            self.finish_flash(item, creds)
        result = self.client.post('/hub-v5/flash-sales/dashboard', json={'selection':True}, headers=headers).json()
        self.assertEqual([s['coverage'] for s in result['shops']].count('gap'), 1)
        self.assertEqual(result['total'], 2)
        self.assertTrue(all(a['eligible'] for a in result['items']))
        first, second = result['items']
        self.assertNotEqual(first['shop'], second['shop'])
        grouped = self.dashboard(grouped=True, page_size=1)
        self.assertEqual(grouped['shop_total'], 2)
        merged = dict(grouped=True, include_empty=True)
        all_shops = self.dashboard(**merged)
        self.assertEqual(all_shops['shop_total'], 3)
        empty = all_shops['matched_shops'][-1]
        self.assertEqual(self.dashboard(**merged, page_size=2, page=2)['groups'],
                         [dict(shop=empty, ids=[], eligible_ids=[])])
        self.assertEqual(self.dashboard(**merged, status='ongoing')['shop_total'], 2)
        self.assertEqual(self.dashboard(**merged, coverage='active')['shop_total'], 2)
        self.assertEqual(self.dashboard(**merged, coverage='gap')['matched_shops'], [empty])
        self.assertEqual(self.dashboard(**merged, coverage='gap', renewal='eligible')['shop_total'], 0)
        self.assertEqual(self.dashboard(**merged, search='same')['shop_total'], 2)
        self.assertEqual(self.dashboard(**merged, search='不存在')['shop_total'], 0)
        self.assertEqual(self.dashboard(**merged, coverage='gap', selection=True)['items'], [])
        self.assertEqual(grouped['items'], [first])
        self.assertEqual(self.dashboard(grouped=True, page_size=1, page=2)['items'], [second])
        self.assertEqual(self.dashboard(grouped=True, search='不存在')['groups'], [])
        self.assertEqual(self.dashboard(environment_ids=[second['shop']])['items'], [second])
        self.assertEqual(self.dashboard(page=2, page_size=1)['items'], [second])
        self.assertEqual(self.dashboard(order='desc')['items'][0], second)
        foreign = self.client.post('/hub-v5/flash-sales/dashboard', json={}, headers={
            **headers, 'X-Matrix-Install-UUID':str(UUID(int=2))}).json()
        self.assertEqual(foreign['shops'], [])
        run = submit('flash-sales/preview', {'activity_ids':[first['id'], second['id']]})
        self.assertEqual({i['environment_id'] for i in run['items']}, {first['shop'], second['shop']})
        self.assertEqual(self.dashboard(renewal='eligible')['total'], 0)
        for entry in run['items']:
            item, creds = self.claim({'items':[entry]})
            records = self.scan_flash(item, creds, [self.observation('same')])
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]['environment_id'], entry['environment_id'])
            self.step_flash(item, creds, records[0]['id'], 'skipped', error='测试跳过')
            self.finish_flash(item, creds)
        history = self.request('GET', '/hub-v5/flash-sales/history').json()['items'][0]
        self.assertEqual(history['counts']['skipped'], 2)
        url = '/hub-v5/flash-sales/history?operation=all'
        scoped = self.request('GET', url+f"&environment_ids={first['shop']}").json()
        self.assertEqual([(r['shops'], r['total']) for r in scoped['items']], [(1, 1), (1, 1)])
        scoped = self.request('GET', url+f"&environment_ids={empty}").json()
        self.assertEqual(scoped['total'], 1)
        self.assertEqual(scoped['items'][0]['operation'], 'sync')
        both = self.request('GET', url+f"&environment_ids={first['shop']}&environment_ids={second['shop']}").json()
        self.assertEqual([r['shops'] for r in both['items']], [2, 2])
        self.set_activity(first['shop'], 'inactive')
        self.assertEqual(self.request('GET', url+f"&environment_ids={first['shop']}").json()['total'], 0)
        history = self.request('GET', '/hub-v5/flash-sales/history').json()['items'][0]
        self.assertEqual((history['shops'], history['counts']['skipped']), (1, 1))
        url = f"/hub-v5/runs/{run['id']}"
        detail = self.request('GET', url+'?flash_management=true&include_flash_results=true').json()
        self.assertEqual([i['environment_id'] for i in detail['items']], [second['shop']])
        events = self.request('GET', url+'/events?flash_management=true').json()
        self.assertEqual({e['item_id'] for e in events}, {detail['items'][0]['id']})
        self.assertEqual(len(self.request('GET', url).json()['items']), 2)
        self.set_activity(second['shop'], 'closed')
        self.assertEqual(self.request('GET', '/hub-v5/flash-sales/history').json()['total'], 0)

    def test_threshold_type_and_full_scan(self):
        run,item,creds=self.flash_run()
        now=datetime.now(timezone.utc)
        with patch('app.hub_v5.flash_sales.s.utcnow',return_value=now.replace(tzinfo=None)):
            activities=[{**self.observation('boundary'), 'ends_at':(now+timedelta(hours=24)).isoformat()},
                self.observation('far',25),self.observation('expired',-1,'expired'),self.observation('terminated',-1,'terminated'),self.observation('future',1,'scheduled')]
            records=self.scan_flash(item,creds,activities)
        self.assertEqual([r['external_id'] for r in records],['boundary'])
        invalid=self.observation('platform');invalid['activity_type']='平台秒杀活动'
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':True,'activities':[invalid]}).status_code,422)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':False,'activities':[]}).status_code,422)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':True,'activities':[activities[0],activities[0]]}).status_code,422)

    def test_old_connector_threshold_and_schedule_validation(self):
        pv=self.request('POST','/hub-v5/manual/preview',json={'environment_ids':[self.env],'tasks':[TASK]})
        self.assertEqual(pv.status_code,200,pv.text);self.assertTrue(pv.json()['errors'])
        for threshold in (5,37):
            r=self.request('POST','/hub-v5/operations',json={'name':'秒杀','tasks':[TASK],'flash_sale':{'threshold_hours':threshold}})
            self.assertEqual(r.status_code,422)
        op=self.operation()
        invalid=self.request('POST','/hub-v5/plans',json={'name':'非法间隔','operation_id':op['id'],'agent_id':1,'environment_ids':[self.env],'schedule_mode':'interval'})
        self.assertEqual(invalid.status_code,422)

    def test_refresh_after_renewal_only_updates_snapshot(self):
        _,item,creds=self.flash_run()
        base=f'/agent/items/{item}/flash-sales'
        payload={**creds,'complete':True,'activities':[self.observation('other')]}
        self.scan_flash(item,creds,[self.observation('gone',100)])
        self.assertEqual(self.ar('POST',base+'/refresh',json=payload).status_code,409)
        summary=self.ar('POST',base+'/complete',json=creds).json()
        self.assertTrue(summary['complete'])
        self.assertEqual(self.ar('POST',base+'/refresh',json={**payload,'scope':'ongoing'}).status_code,422)
        response=self.ar('POST',base+'/refresh',json=payload)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual([a['external'] for a in self.dashboard()['items']],['other'])
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixItem,item).result['flash_sale'],summary)
            self.assertIsNone(db.scalar(select(MatrixFlashRenewal)))
            self.assertEqual(db.scalar(select(MatrixFlashSnapshot)).activity_count,1)

    def test_publish_intents_and_confirmed_window(self):
        run,item,creds=self.flash_run()
        record=self.scan_flash(item,creds,[self.observation()])[0];rid=record['id']
        self.assertEqual(self.step_flash(item,creds,rid,'published').status_code,409)
        for stage in ('terminate_intent','terminated','copy_intent'):
            response=self.step_flash(item,creds,rid,stage);self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.step_flash(item,creds,rid,'draft_confirmed',new_activity_id='new').status_code,200)
        start=datetime.now(timezone.utc)+timedelta(minutes=5);end=start+timedelta(hours=72)
        self.assertEqual(self.step_flash(item,creds,rid,'publish_intent',starts_at=start.isoformat(),ends_at=(end+timedelta(seconds=1)).isoformat()).status_code,422)
        valid={'new_activity_id':'new','starts_at':start.isoformat(),'ends_at':end.isoformat()}
        self.assertEqual(self.step_flash(item,creds,rid,'publish_intent',**valid).status_code,200)
        self.assertEqual(self.step_flash(item,creds,rid,'published',**valid).status_code,422)
        response=self.step_flash(item,creds,rid,'published',evidence='平台ID及起止时间已核对',**valid)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.step_flash(item,creds,rid,'published',evidence='平台ID及起止时间已核对',**valid).status_code,200)
        base=f'/agent/items/{item}/flash-sales'
        self.assertEqual(self.ar('POST',base+'/complete',json=creds).status_code,200)
        stale=self.ar('POST',base+'/refresh',json={**creds,'complete':True,'activities':[]})
        self.assertEqual(stale.status_code,409)
        result=self.finish_flash(item,creds);self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['status'],'succeeded')
        path=f"/hub-v5/runs/{run['id']}"
        self.assertNotIn('flash_sale_results',self.request('GET',path).json()['items'][0])
        with self.sessions() as db:
            self.assertEqual(len(list(db.scalars(select(MatrixFlashRenewal)))),1)
            # 旧版连接器没有保存创建名称，可按相同店铺类型和后继 ID 查询同步记录。
            for shop_type, name in [('local','另一店铺类型的活动'),('cross_border','同步得到的新活动')]:
                db.add(MatrixFlashActivity(company_id=1,environment_id=self.env,source_item_id=item,
                    external_id='new',shop_type=shop_type,name=name,status='scheduled',
                    ends_at=end.replace(tzinfo=None),observed_at=datetime.utcnow()))
            db.commit()
        detail=self.request('GET',f'{path}?include_flash_results=true&item_id={item}')
        self.assertEqual(detail.status_code,200,detail.text)
        outcome=detail.json()['items'][0]['flash_sale_results'][0]
        self.assertEqual((outcome['name'],outcome['status'],outcome['new_activity_name'],outcome['new_activity_id']),
                         ('测试秒杀','succeeded','同步得到的新活动','new'))
        activities=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales').json()
        original=next(row for row in activities['items'] if row['external_id']=='old')
        self.assertEqual(original['renewal']['new_activity_name'],'同步得到的新活动')

    def test_expired_activity_can_renew_after_scan_completion_and_explicit_selection(self):
        run,item,creds=self.flash_run()
        self.assertEqual(self.scan_flash(item,creds,[self.observation('expired',-1,'expired'),self.observation('ancient',-80,'expired')]),[])
        expired_path=f'/hub-v5/environments/{self.env}/flash-sales?status=expired'
        pending=self.request('GET',expired_path).json()
        self.assertEqual(pending['total'],1)
        self.assertFalse(pending['items'][0]['can_renew'])
        self.assertEqual(self.finish_flash(item,creds).json()['status'],'succeeded')
        expired=self.request('GET',expired_path).json()
        self.assertEqual(expired['total'],1);aid=expired['items'][0]['id']
        self.assertTrue(expired['items'][0]['can_renew'])
        self.allow_manual_selection()
        selected=self.request('POST','/hub-v5/flash-sales/preview',json={'activity_ids':[aid]})
        self.assertEqual(selected.status_code,200,selected.text)
        self.assertEqual(selected.json()['errors'],[])
        payload={'previews':[{'preview_token':b['preview_token'],'expected_revision':b['revision']} for b in selected.json()['batches']]}
        headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':str(uuid4())}
        created=self.client.post('/hub-v5/manual/runs',json=payload,headers=headers)
        again=self.client.post('/hub-v5/manual/runs',json=payload,headers=headers)
        manual=created.json()['items'][0]
        self.assertEqual(manual['id'],again.json()['items'][0]['id'])
        queued=self.request('GET',expired_path).json()['renewal_run']
        self.assertEqual((queued['id'],queued['status'],queued['activity_count']),(manual['id'],'queued',1))
        item,creds=self.claim(manual)
        event=self.ar('POST',f'/agent/items/{item}/events',json={**creds,'source_id':'verification','stage':'waiting_verification','message':'等待验证'})
        self.assertEqual(event.status_code,200,event.text)
        running=self.request('GET',expired_path).json()['renewal_run']
        self.assertEqual((running['item_id'],running['status'],running['stage']),(item,'running','waiting_verification'))
        records=self.scan_flash(item,creds,[self.observation('expired',-1,'expired'),self.observation('unselected',-2,'expired')])
        self.assertEqual([r['external_id'] for r in records],['expired'])
        self.assertEqual(self.step_flash(item,creds,records[0]['id'],'terminate_intent').status_code,409)
        self.assertEqual(self.step_flash(item,creds,records[0]['id'],'copy_intent').status_code,200)
        self.assertEqual(self.request('POST','/hub-v5/flash-sales/preview',json={'activity_ids':[aid]}).status_code,200)
        rid=records[0]['id']
        start=datetime.now(timezone.utc)+timedelta(minutes=5)
        published={'new_activity_id':'new','starts_at':start.isoformat(),'ends_at':(start+timedelta(hours=72)).isoformat()}
        for stage, fields in [('draft_confirmed',{'new_activity_id':'new'}),('publish_intent',published),
                              ('published',{**published,'evidence':'已核对'})]:
            result=self.step_flash(item,creds,rid,stage,**fields)
            self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.finish_flash(item,creds).json()['status'],'succeeded')
        completed=self.request('GET',expired_path).json()['renewal_run']
        self.assertEqual((completed['id'],completed['status'],completed['succeeded']),(manual['id'],'succeeded',1))

    def test_unknown_result_cannot_be_retried_or_cancelled_blindly(self):
        run,item,creds=self.flash_run();rid=self.scan_flash(item,creds,[self.observation()])[0]['id']
        self.assertEqual(self.step_flash(item,creds,rid,'terminate_intent').status_code,200)
        self.assertEqual(self.step_flash(item,creds,rid,'unknown',error='超时').status_code,200)
        report=self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed'})
        self.assertEqual(report.json()['status'],'awaiting_attention')
        for action in ('retry','cancel'):
            self.assertEqual(self.request('POST',f'/hub-v5/run-items/{item}/resolve',json={'action':action}).status_code,409)
        self.assertEqual(self.request('POST',f'/hub-v5/flash-sales/{rid}/resolve',json={'action':'cancel','evidence':'未核对'}).status_code,409)
        resumed=self.request('POST',f'/hub-v5/flash-sales/{rid}/resolve',json={'action':'resume','verified_stage':'terminated','evidence':'已核对平台显示旧活动终止，尚未复制'})
        self.assertEqual(resumed.status_code,200,resumed.text)
        self.assertTrue(resumed.json()['terminated'])
        item,creds=self.claim(run)
        self.assertEqual(self.scan_flash(item,creds,[self.observation(status='terminated')])[0]['stage'],'terminated')
        self.assertEqual(self.step_flash(item,creds,rid,'terminate_intent').status_code,409)

    def test_recheck_expired_moves_to_user_choice(self):
        run,item,creds=self.flash_run();rid=self.scan_flash(item,creds,[self.observation()])[0]['id']
        observation={**self.observation(hours=-1,status='expired'),'product_count':0}
        recheck=self.ar('POST',f'/agent/items/{item}/flash-sales/{rid}/recheck',json={**creds,'activity':observation})
        self.assertEqual(recheck.status_code,200,recheck.text)
        self.assertFalse(recheck.json()['eligible'])
        self.assertEqual(self.step_flash(item,creds,rid,'skipped',evidence='等待用户选择').status_code,200)
        self.assertEqual(self.finish_flash(item,creds).status_code,200)
        expired=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales?status=expired').json()
        self.assertEqual(expired['total'],1)
        self.assertNotIn('product_count',expired['items'][0])
        self.assertTrue(expired['items'][0]['can_renew'])

    def test_permissions_stop_fencing_and_missing_receipt(self):
        run,item,creds=self.flash_run();rid=self.scan_flash(item,creds,[self.observation()])[0]['id']
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'succeeded'}).json()['status'],'awaiting_attention')
        # 另一公司和旧租约均不能修改台账。
        self.assertEqual(self.request('GET',f'/hub-v5/run-items/{item}/flash-sales',uid=5).status_code,404)
        self.assertEqual(self.step_flash(item,{**creds,'fencing':creds['fencing']+1},rid,'terminate_intent').status_code,409)

    def test_stop_blocks_new_intents_and_keeps_known_stage(self):
        run,item,creds=self.flash_run();rid=self.scan_flash(item,creds,[self.observation()])[0]['id']
        self.assertEqual(self.request('POST',f"/hub-v5/runs/{run['id']}/stop",json={}).status_code,200)
        self.assertEqual(self.step_flash(item,creds,rid,'terminate_intent').status_code,409)

    def test_published_old_activity_cannot_create_another_successor(self):
        run,item,creds=self.flash_run();rid=self.scan_flash(item,creds,[self.observation()])[0]['id']
        for stage in ('terminate_intent','terminated','copy_intent'):
            self.assertEqual(self.step_flash(item,creds,rid,stage).status_code,200)
        self.assertEqual(self.step_flash(item,creds,rid,'draft_confirmed',new_activity_id='successor').status_code,200)
        start=datetime.now(timezone.utc)+timedelta(minutes=5);end=start+timedelta(hours=72)
        window={'new_activity_id':'successor','starts_at':start.isoformat(),'ends_at':end.isoformat()}
        self.assertEqual(self.step_flash(item,creds,rid,'publish_intent',**window).status_code,200)
        self.assertEqual(self.step_flash(item,creds,rid,'published',evidence='平台已核实',**window).status_code,200)
        self.assertEqual(self.finish_flash(item,creds).json()['status'],'succeeded')
        run,item,creds=self.flash_run()
        self.assertEqual(self.scan_flash(item,creds,[self.observation()]),[])
        self.assertEqual(self.finish_flash(item,creds).json()['status'],'succeeded')

    def test_manual_confirmation_persists_summary_and_releases_guard(self):
        run,item,creds=self.flash_run();rid=self.scan_flash(item,creds,[self.observation()])[0]['id']
        self.assertEqual(self.step_flash(item,creds,rid,'terminate_intent').status_code,200)
        self.assertEqual(self.step_flash(item,creds,rid,'unknown',error='需要核对').status_code,200)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed'}).json()['status'],'awaiting_attention')
        start=datetime.now(timezone.utc);end=start+timedelta(hours=72)
        result=self.request('POST',f'/hub-v5/flash-sales/{rid}/resolve',json={'action':'confirm-published','new_activity_id':'manual-new',
            'starts_at':start.isoformat(),'ends_at':end.isoformat(),'evidence':'平台核对新活动ID与起止时间均正确'})
        self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            saved=db.get(MatrixItem,item)
            self.assertEqual(saved.status,'succeeded');self.assertEqual(saved.result['flash_sale']['succeeded'],1)
            self.assertTrue(saved.result['flash_sale']['complete'])

    def test_missing_selected_activity_is_reported_as_skipped(self):
        run,item,creds=self.flash_run()
        self.scan_flash(item,creds,[self.observation('expired',-1,'expired')])
        self.finish_flash(item,creds)
        expired_path=f'/hub-v5/environments/{self.env}/flash-sales?status=expired'
        aid=self.request('GET',expired_path).json()['items'][0]['id']
        with self.sessions() as db:
            stored=db.get(MatrixRun,run['id']);stored.frozen={**stored.frozen,'config':{**stored.frozen['config'],'selected_flash_ids':[aid]}}
            saved=db.get(MatrixItem,item);saved.status='queued';saved.stage='queued'
            db.commit()
        item,creds=self.claim(run)
        self.assertEqual(self.scan_flash(item,creds,[]),[])
        result=self.finish_flash(item,creds)
        self.assertEqual(result.json()['result']['flash_sale']['skipped'],1)
        self.assertEqual(self.request('GET',expired_path).json()['total'],0)

    def readonly_sync(self):
        from app.hub_v5.flash_sales import COLLECT_TASK
        with self.sessions() as db:
            d=db.get(MatrixDevice,1);d.capabilities={**d.capabilities,COLLECT_TASK:['MY']};db.commit()
        headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':str(uuid4())}
        result=self.client.post(f'/hub-v5/environments/{self.env}/flash-sales/sync',json={},headers=headers)
        self.assertEqual(result.status_code,200,result.text)
        return result.json(),headers

    def test_store_readonly_sync_and_four_states(self):
        response=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales')
        self.assertEqual(response.status_code,200,response.text)
        self.assertIsNone(response.json()['snapshot']);self.assertIsNone(response.json()['counts'])
        self.assertEqual(self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales',uid=5).status_code,404)
        run,headers=self.readonly_sync()
        self.assertEqual(run['tasks'],['promotion.flash_sale.collect'])
        self.assertEqual(self.request('GET',f'/hub-v5/runs?environment_id={self.env}&task={TASK}').json()['items'],[])
        repeated=self.client.post(f'/hub-v5/environments/{self.env}/flash-sales/sync',json={},headers=headers)
        self.assertEqual(repeated.json()['id'],run['id'])
        another,_=self.readonly_sync();self.assertEqual(another['id'],run['id'])
        item,creds=self.claim(run)
        payload=[self.observation('near',1),self.observation('ended',-1,'expired'),self.observation('old',-80,'expired'),self.observation('future',12,'scheduled'),self.observation('stopped',-2,'terminated')]
        start=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat();payload[0]['starts_at']=start
        self.assertEqual(self.scan_flash(item,creds,payload),[])
        self.assertEqual(self.step_flash(item,creds,999,'terminate_intent').status_code,403)
        with self.sessions() as db:self.assertEqual(len(list(db.scalars(select(MatrixFlashRenewal)))),0)
        self.assertEqual(self.finish_flash(item,creds).json()['status'],'succeeded')
        data=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales').json()
        self.assertEqual(data['snapshot']['count'],5);self.assertEqual(data['total'],5)
        self.assertEqual(data['counts'],{'ongoing':1,'scheduled':1,'expired':2,'terminated':1,'unknown':0})
        near=next(a for a in data['items'] if a['external_id']=='near')
        self.assertIsNotNone(near['starts_at']);self.assertTrue(near['can_renew'])
        ended=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales?status=expired').json()
        self.assertEqual(ended['total'],1);self.assertTrue(ended['items'][0]['can_renew'])
        for status in ('ongoing','scheduled','terminated'):
            result=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales?status={status}').json()
            self.assertEqual(result['total'],1);self.assertTrue(result['items'][0]['can_renew'])

    def test_store_activity_groups_follow_the_server_clock_without_another_scan(self):
        run, _ = self.readonly_sync()
        item, creds = self.claim(run)
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=5)
        end = start + timedelta(hours=1)
        window = {'starts_at': start.isoformat(), 'ends_at': end.isoformat()}
        self.scan_flash(item, creds, [
            {**self.observation('timed', status='scheduled'), **window},
            {**self.observation('stopped', status='terminated'), **window},
            {**self.observation('uncertain', status='unknown'), **window},
            self.observation('older', -90, 'expired'),
        ])
        self.finish_flash(item, creds)
        path = f'/hub-v5/environments/{self.env}/flash-sales'

        for status, instant in (
            ('scheduled', start - timedelta(seconds=1)), ('ongoing', start),
            ('ongoing', end - timedelta(seconds=1)), ('expired', end),
        ):
            with self.subTest(status=status, instant=instant), patch.object(s, 'utcnow', return_value=instant.replace(tzinfo=None)):
                response = self.request('GET', path, params={'status':status, 'page_size':1})
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                self.assertEqual(data['total'], 1)
                self.assertEqual((data['items'][0]['external_id'], data['items'][0]['status']), ('timed', status))
                expected = {'scheduled': 0, 'ongoing': 0, 'expired': 1, 'terminated': 1, 'unknown': 1}
                expected[status] += 1
                self.assertEqual(data['counts'], expected)
                self.assertEqual(datetime.fromisoformat(data['as_of']), instant)

        with self.sessions() as db:
            stored = db.scalar(select(MatrixFlashActivity).where(MatrixFlashActivity.external_id == 'timed'))
            self.assertEqual(stored.status, 'scheduled')

    def test_local_shop_can_renew_without_pilot_after_confirming_seller(self):
        from app.hub_v5.flash_sales import COLLECT_TASK

        environment=self.request('GET','/hub-v5/environments').json()['items'][0]
        override=self.request('PATCH','/hub-v5/environments/overrides',json={
            'environments':[{'id':self.env,'expected_revision':environment['revision']}], 'shop_type':'local'})
        self.assertEqual(override.status_code,200,override.text)
        heartbeat=self.ar('POST','/agent/heartbeat',json={
            'install_uuid':str(UUID(int=1)), 'version':'5.5.22', 'hub_connected':True,
            'capabilities':{task:['MY','MY:local'] for task in (TASK,COLLECT_TASK)},
            'update_state':{'manual_flash_selection':True,'manual_flash_recheck':True}})
        self.assertEqual(heartbeat.status_code,200,heartbeat.text)

        headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':str(uuid4())}
        sync=self.client.post(f'/hub-v5/environments/{self.env}/flash-sales/sync',json={},headers=headers)
        self.assertEqual(sync.status_code,200,sync.text)
        item,creds=self.claim(sync.json())
        bound=self.ar('POST',f'/agent/items/{item}/environment-target',json={**creds,'seller_id':'1001'})
        self.assertEqual(bound.status_code,200,bound.text)
        observation=self.observation('expired',-1,'expired')
        self.assertEqual(self.scan_flash(item,creds,[observation]),[])
        self.assertEqual(self.finish_flash(item,creds).json()['status'],'succeeded')

        activities=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales').json()['items']
        preview=self.request('POST','/hub-v5/flash-sales/preview',json={'activity_ids':[activities[0]['id']]})
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.json()['errors'],[])
        previews=[{'preview_token':b['preview_token'],'expected_revision':b['revision']} for b in preview.json()['batches']]
        renewal=self.client.post('/hub-v5/manual/runs',json={'previews':previews},
            headers={**headers,'Idempotency-Key':str(uuid4())})
        self.assertEqual(renewal.status_code,200,renewal.text)
        item,creds=self.claim(renewal.json()['items'][0])
        scan_path=f'/agent/items/{item}/flash-sales/scan'
        body={**creds,'complete':True,'scope':'selected','activities':[observation]}
        self.assertEqual(self.ar('POST',scan_path,json=body).status_code,409)
        bound=self.ar('POST',f'/agent/items/{item}/environment-target',json={**creds,'seller_id':'1001'})
        self.assertEqual(bound.status_code,200,bound.text)
        self.assertEqual(bound.json()['identity']['shop_type'],'local')
        scanned=self.ar('POST',scan_path,json=body)
        self.assertEqual(scanned.status_code,200,scanned.text)
        rid=scanned.json()['renewals'][0]['id']
        preparation={'promotion_name':'测试秒杀[HT-1]','type_detail':9,'promotion_limit_dimension':4,
            'flash_sale_products':[{'product_id':'100','flash_sale_price':'23.45'}]}
        self.assertEqual(self.step_flash(item,creds,rid,'prepared',preparation=preparation).status_code,200)
        start=(datetime.now(timezone.utc)+timedelta(minutes=3)).replace(microsecond=0)
        times={'starts_at':start.isoformat(),'ends_at':(start+timedelta(hours=72)).isoformat()}
        self.assertEqual(self.step_flash(item,creds,rid,'publish_intent',**times).status_code,200)
        self.assertEqual(self.step_flash(item,creds,rid,'created',new_activity_id='new-local').status_code,200)
        self.assertEqual(self.step_flash(item,creds,rid,'published',evidence='平台已核对',**times).status_code,200)
        self.assertEqual(self.finish_flash(item,creds).json()['status'],'succeeded')

    def test_cross_store_expiry_reminder_routes_are_removed(self):
        path='/hub-v5/flash-sales/expired'
        self.assertEqual(self.request('GET',path).status_code,404)
        for suffix in ('/preview', '/dismiss'):
            self.assertEqual(self.request('POST',path+suffix,json={'activity_ids':[1]}).status_code,404)

    def test_manual_selection_renews_each_confirmed_status_and_preserves_existing_guards(self):
        _, item, creds = self.flash_run()
        observations = [
            self.observation('far', 44, 'ongoing'),
            self.observation('future', 48, 'scheduled'),
            self.observation('stopped', 40, 'terminated'),
            self.observation('ended', -80, 'expired'),
            self.observation('unconfirmed', 20, 'unknown'),
            self.observation('other', 1, 'scheduled'),
        ]
        self.assertEqual(self.scan_flash(item, creds, observations), [])
        self.finish_flash(item, creds)
        data = self.request('GET', f'/hub-v5/environments/{self.env}/flash-sales').json()
        selected = {'activity_ids': [a['id'] for a in data['items'] if a['external_id'] != 'other']}
        path = '/hub-v5/flash-sales/preview'
        preview = self.request('POST', path, json=selected)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertIn('更新连接器', preview.json()['errors'][0])

        self.allow_manual_selection()
        preview = self.request('POST', path, json=selected)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()['errors'], [])
        batches = preview.json()['batches']
        created = self.client.post('/hub-v5/manual/runs',
            json={'previews': [{'preview_token': b['preview_token'], 'expected_revision': b['revision']} for b in batches]},
            headers={'Authorization': f'Bearer {self.tokens[1]}', 'Idempotency-Key': str(uuid4())})
        self.assertEqual(created.status_code, 200, created.text)
        item, creds = self.claim(created.json()['items'][0])
        scan_path = f'/agent/items/{item}/flash-sales/scan'
        body = {**creds, 'complete': True, 'scope': 'selected'}
        self.assertEqual(self.ar('POST', scan_path, json={**body, 'activities': observations}).status_code, 422)
        scan = self.ar('POST', scan_path, json={**body, 'activities': observations[:-1]})
        self.assertEqual(scan.status_code, 200, scan.text)
        self.assertEqual({row['external_id'] for row in scan.json()['renewals']}, {'far', 'future', 'stopped', 'ended'})
        for row in scan.json()['renewals']:
            rid = row['id']
            needs_termination = row['external_id'] in {'far', 'future'}
            stage = 'terminate_intent' if needs_termination else 'copy_intent'
            blocked_stage = 'copy_intent' if needs_termination else 'terminate_intent'
            self.assertEqual(self.step_flash(item, creds, rid, blocked_stage).status_code, 409)
            step = self.step_flash(item, creds, rid, stage)
            self.assertEqual(step.status_code, 200, step.text)
        duplicate = self.request('POST', path, json=selected)
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertEqual(duplicate.json()['errors'], [])

    def test_complete_empty_sync_replaces_current_data_and_failed_scan_preserves_it(self):
        run,_=self.readonly_sync();item,creds=self.claim(run)
        self.scan_flash(item,creds,[self.observation('ended',-1,'expired')]);self.finish_flash(item,creds)
        run,_=self.readonly_sync();item,creds=self.claim(run)
        bad=self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':False,'activities':[]})
        self.assertEqual(bad.status_code,422)
        self.assertEqual(self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales').json()['snapshot']['count'],1)
        self.assertEqual(self.scan_flash(item,creds,[]),[]);self.finish_flash(item,creds)
        data=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales').json()
        self.assertIsNotNone(data['snapshot']);self.assertEqual(data['snapshot']['count'],0)
        self.assertEqual(data['total'],0);self.assertEqual(sum(data['counts'].values()),0)
        self.assertEqual(self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales?status=expired').json()['total'],0)

    def test_sync_requires_declared_readonly_capability(self):
        response=self.client.post(f'/hub-v5/environments/{self.env}/flash-sales/sync',json={},headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':str(uuid4())})
        self.assertEqual(response.status_code,422,response.text)
        self.assertIn('同步秒杀活动',response.json()['detail'])

    def schedule_fixture(self, times=None):
        from app.models import HubAgent
        from app.hub_v5.models import MatrixAccess
        with self.sessions() as db:
            d=db.get(MatrixDevice,1);d.capabilities={**d.capabilities,TASK:['MY']};db.commit()
        op=self.operation(tasks=[TASK])
        payload={'name':'每日检查','operation_id':op['id'],'agent_id':1,'environment_ids':[self.env],'scheduled':True}
        if times is not None:payload['times']=times
        response=self.request('POST','/hub-v5/plans',json=payload)
        self.assertEqual(response.status_code,200,response.text)
        plan=response.json()
        now=datetime.now(timezone.utc).replace(hour=1,minute=0,second=10,microsecond=0)
        with self.sessions() as db:
            db.get(MatrixPlan,plan['id']).updated_at=now.replace(tzinfo=None)-timedelta(minutes=1)
            db.get(HubAgent,1).last_seen_at=now.replace(tzinfo=None)
            for access in db.scalars(select(MatrixAccess).where(MatrixAccess.agent_id==1)):access.seen_at=now.replace(tzinfo=None)
            db.commit()
        return plan,now

    def run_schedule(self, plan, now):
        from app.hub_v5.worker import schedule_plan
        with patch('app.hub_v5.service.utcnow',return_value=now.replace(tzinfo=None)):
            with self.sessions() as db:schedule_plan(db,plan['id'],now)

    def test_twice_daily_defaults_and_deduplication(self):
        from app.models import HubAgent
        p,now=self.schedule_fixture()
        self.assertEqual(p['times'],['09:00','21:00'])
        self.assertNotIn('interval_hours',p)
        self.run_schedule(p,now);self.run_schedule(p,now+timedelta(seconds=5))
        with self.sessions() as db:
            self.assertEqual(len(list(db.scalars(select(MatrixRun)))),1)
            for run in db.scalars(select(MatrixRun)):run.status='succeeded'
            for item in db.scalars(select(MatrixItem)):item.status='succeeded'
            later=now+timedelta(hours=12)
            db.get(HubAgent,1).last_seen_at=later.replace(tzinfo=None)
            from app.hub_v5.models import MatrixAccess
            for access in db.scalars(select(MatrixAccess)):access.seen_at=later.replace(tzinfo=None)
            db.commit()
        self.run_schedule(p,later);self.run_schedule(p,later+timedelta(seconds=5))
        with self.sessions() as db:
            self.assertEqual([f.status for f in db.scalars(select(MatrixFire).order_by(MatrixFire.fire_at))],['created','created'])
            self.assertEqual(len(list(db.scalars(select(MatrixRun)))),2)

    def test_offline_renewal_coalesces_to_latest_slot_on_reconnect(self):
        from app.models import HubAgent
        p,now=self.schedule_fixture()
        with self.sessions() as db:
            db.get(HubAgent,1).last_seen_at=now.replace(tzinfo=None)-timedelta(hours=1);db.commit()
        self.run_schedule(p,now)
        self.run_schedule(p,now+timedelta(hours=12))
        with self.sessions() as db:
            self.assertEqual([f.status for f in db.scalars(select(MatrixFire).order_by(MatrixFire.fire_at))],['missed','waiting_device'])
            self.assertEqual(len(list(db.scalars(select(MatrixRun)))),0)
            recovered=now+timedelta(hours=13)
            db.get(HubAgent,1).last_seen_at=recovered.replace(tzinfo=None)
            from app.hub_v5.models import MatrixAccess
            for access in db.scalars(select(MatrixAccess)):access.seen_at=recovered.replace(tzinfo=None)
            db.commit()
        self.run_schedule(p,recovered);self.run_schedule(p,recovered+timedelta(seconds=5))
        with self.sessions() as db:
            self.assertEqual([f.status for f in db.scalars(select(MatrixFire).order_by(MatrixFire.fire_at))],['missed','created'])
            self.assertEqual(len(list(db.scalars(select(MatrixRun)))),1)

    def test_twice_daily_time_validation(self):
        p,_=self.schedule_fixture()
        common={k:p[k] for k in ('name','operation_id','agent_id','environment_ids')}
        for times in (['09:00'],['09:00','09:00'],['25:00','21:00']):
            response=self.request('POST','/hub-v5/plans',json={**common,'times':times})
            self.assertEqual(response.status_code,422,response.text)
        response=self.request('POST','/hub-v5/plans',json={**common,'times':['20:30','08:30']})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['times'],['08:30','20:30'])

    def test_legacy_interval_input_becomes_twice_daily(self):
        p,_=self.schedule_fixture()
        response=self.request('PATCH',f"/hub-v5/plans/{p['id']}",json={**{k:p[k] for k in ('name','operation_id','agent_id','environment_ids')},'schedule_mode':'interval','interval_hours':2,'expected_revision':p['revision']})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['times'],['09:00','21:00'])
        with self.sessions() as db:
            self.assertNotIn('schedule_mode',db.get(MatrixPlan,p['id']).config)

    def test_paused_device_does_not_backfill_skipped_slot(self):
        p,now=self.schedule_fixture()
        with self.sessions() as db:
            db.get(MatrixDevice,1).paused=True;db.commit()
        self.run_schedule(p,now)
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(MatrixFire)).status,'missed')
            db.get(MatrixDevice,1).paused=False;db.commit()
        self.run_schedule(p,now+timedelta(seconds=15))
        with self.sessions() as db:self.assertEqual(len(list(db.scalars(select(MatrixRun)))),0)

    def test_busy_renewal_does_not_create_duplicate_or_backfill(self):
        p,now=self.schedule_fixture()
        self.run_schedule(p,now)
        from app.models import HubAgent
        later=now+timedelta(hours=12)
        with self.sessions() as db:
            db.get(HubAgent,1).last_seen_at=later.replace(tzinfo=None);db.commit()
        self.run_schedule(p,later)
        with self.sessions() as db:
            self.assertEqual(len(list(db.scalars(select(MatrixRun)))),1)
            latest=db.scalar(select(MatrixFire).order_by(MatrixFire.fire_at.desc()))
            self.assertEqual(latest.status,'skipped_busy')
            for run in db.scalars(select(MatrixRun)):run.status='succeeded'
            db.commit()
        self.run_schedule(p,later+timedelta(seconds=10))
        with self.sessions() as db:self.assertEqual(len(list(db.scalars(select(MatrixRun)))),1)

    def test_daily_schedule_migration_preserves_history_and_other_task_time(self):
        import importlib
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from app.hub_v5.models import MatrixOperation,MatrixPlanVersion
        renewal=self.operation(tasks=[TASK],flash_sale={'threshold_hours':12})
        other=self.plan(scheduled=True,time='14:30')
        with self.sessions() as db:
            plan=MatrixPlan(company_id=1,owner_id=1,agent_id=1,name='旧间隔计划',revision=3,config={'operation_id':renewal['id'],'environment_ids':[self.env],'scheduled':True,'schedule_mode':'interval','interval_hours':2,'time':'09:00','timezone':'Asia/Shanghai'})
            db.add(plan);db.flush();identity=plan.id
            db.add(MatrixPlanVersion(plan_id=identity,revision=3,payload={'old':'snapshot'}));db.commit()
        migration=importlib.import_module('migrations.versions.20261115_81_daily_flash_schedule')
        with self.engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):migration.upgrade()
        with self.sessions() as db:
            changed=db.get(MatrixPlan,identity)
            self.assertEqual(changed.config['times'],['09:00','21:00'])
            self.assertEqual(changed.revision,4)
            self.assertNotIn('interval_hours',changed.config)
            self.assertEqual(db.get(MatrixPlan,other['id']).config['times'],['14:30'])
            self.assertEqual(db.get(MatrixOperation,renewal['id']).config['flash_sale']['threshold_hours'],24)
            history=list(db.scalars(select(MatrixPlanVersion).where(MatrixPlanVersion.plan_id==identity).order_by(MatrixPlanVersion.revision)))
            self.assertEqual(history[0].payload,{'old':'snapshot'})
            self.assertEqual(history[1].payload['times'],['09:00','21:00'])

    def test_partial_scan_preserves_full_snapshot_and_history(self):
        run,item,creds=self.flash_run()
        self.scan_flash(item,creds,[self.observation('expired',-1,'expired'),self.observation('terminated',-2,'terminated')])
        with self.sessions() as db:
            snapshot=db.scalar(select(MatrixFlashSnapshot));before=(snapshot.observed_at,snapshot.activity_count)
        response=self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':True,'scope':'ongoing','activities':[self.observation()]})
        self.assertEqual(response.status_code,200,response.text)
        with self.sessions() as db:
            snapshot=db.scalar(select(MatrixFlashSnapshot))
            self.assertEqual((snapshot.observed_at,snapshot.activity_count),before)
            self.assertTrue(all(a.present for a in db.scalars(select(MatrixFlashActivity))))
        invalid=self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':True,'scope':'ongoing','activities':[self.observation('expired',-1,'expired')]})
        self.assertEqual(invalid.status_code,422)
        invalid=self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':True,'scope':'selected','activities':[]})
        self.assertEqual(invalid.status_code,422)

    def test_api_creation_persists_preparation_before_termination_and_id_after_creation(self):
        run,item,creds=self.flash_run();rid=self.scan_flash(item,creds,[self.observation()])[0]['id']
        preparation={'promotion_name':f'秒杀[HT-R{rid}]','type_detail':9,'promotion_limit_dimension':4,
            'flash_sale_products':[{'product_id':'100','flash_sale_price':'23.45'}]}
        result=self.step_flash(item,creds,rid,'prepared',preparation=preparation)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['preparation'],preparation);self.assertIsNone(result.json()['new_activity_id'])
        changed={**preparation,'flash_sale_products':[{'product_id':'100','flash_sale_price':'1'}]}
        self.assertEqual(self.step_flash(item,creds,rid,'prepared',preparation=changed).status_code,409)
        again=self.scan_flash(item,creds,[self.observation()])[0]
        self.assertEqual(again['preparation'],preparation)
        start=datetime.now(timezone.utc)+timedelta(minutes=6);end=start+timedelta(hours=72)
        times={'starts_at':start.isoformat(),'ends_at':end.isoformat()}
        self.assertEqual(self.step_flash(item,creds,rid,'publish_intent',**times).status_code,409)
        for stage in ('terminate_intent','terminated','publish_intent'):
            result=self.step_flash(item,creds,rid,stage,**(times if stage=='publish_intent' else {}))
            self.assertEqual(result.status_code,200,result.text)
        result=self.step_flash(item,creds,rid,'created',new_activity_id='platform-new')
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['new_activity_id'],'platform-new')
        path=f'/hub-v5/environments/{self.env}/flash-sales?status=scheduled'
        self.assertEqual(self.request('GET',path).json()['total'],0)
        result=self.step_flash(item,creds,rid,'published',new_activity_id='platform-new',evidence='已核对接口商品价格和时间',**times)
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(result.json()['terminated'])
        published=self.request('GET',path).json()
        self.assertEqual(published['counts']['scheduled'],1)
        self.assertEqual(published['snapshot']['count'],1)
        activity=published['items'][0]
        self.assertEqual((activity['external_id'],activity['name'],activity['status']),
                         ('platform-new',preparation['promotion_name'],'scheduled'))
        self.assertNotIn('product_count',activity)
        replay=self.step_flash(item,creds,rid,'published',new_activity_id='platform-new',evidence='已核对接口商品价格和时间',**times)
        self.assertEqual(replay.status_code,200,replay.text)
        self.assertEqual([row['id'] for row in self.request('GET',path).json()['items']],[activity['id']])
        self.assertEqual(self.finish_flash(item,creds).json()['status'],'succeeded')

        sync, _ = self.readonly_sync()
        sync_item, sync_creds = self.claim(sync)
        self.scan_flash(sync_item, sync_creds,[{**self.observation('platform-new', status='terminated'),
            **times,'name':'平台改名后的活动'}])
        ended=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales?status=terminated').json()['items']
        self.assertEqual([(row['id'],row['name']) for row in ended],[(activity['id'],'平台改名后的活动')])
        self.assertEqual(self.request('GET',path).json()['total'],0)

    def test_renewal_number_tracks_published_activity_ids_across_legacy_and_new_names(self):
        external = 'original'
        for expected in (1, 2, 3):
            with self.subTest(expected=expected):
                _, item, creds = self.flash_run()
                # 平台名称可由用户修改，已发布链仍为续期编号提供下限。
                activity = {**self.observation(external), 'name': '测试秒杀[HT-R99]'}
                record = self.scan_flash(item, creds, [activity])[0]
                self.assertEqual(record['renewal_number'], expected)
                rid = record['id']
                suffix = f'[HT-R{rid}]' if expected == 1 else f'[HT-{expected}]'
                preparation = {'promotion_name': f'测试秒杀{suffix}', 'type_detail': 9,
                    'promotion_limit_dimension': 4, 'flash_sale_products': [{'product_id': '100', 'flash_sale_price': '23.45'}]}
                wrong = {**preparation, 'promotion_name': f'测试秒杀[HT-{expected + 1}]'}
                self.assertEqual(self.step_flash(item, creds, rid, 'prepared', preparation=wrong).status_code, 422)
                response = self.step_flash(item, creds, rid, 'prepared', preparation=preparation)
                self.assertEqual(response.status_code, 200, response.text)
                for stage in ('terminate_intent', 'terminated'):
                    self.assertEqual(self.step_flash(item, creds, rid, stage).status_code, 200)
                start = datetime.now(timezone.utc) + timedelta(minutes=3)
                times = {'starts_at': start.isoformat(), 'ends_at': (start + timedelta(hours=72)).isoformat()}
                self.assertEqual(self.step_flash(item, creds, rid, 'publish_intent', **times).status_code, 200)
                external = f'generation-{expected}'
                self.assertEqual(self.step_flash(item, creds, rid, 'created', new_activity_id=external).status_code, 200)
                response = self.step_flash(item, creds, rid, 'published', new_activity_id=external, evidence='平台已核对', **times)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(self.finish_flash(item, creds).json()['status'], 'succeeded')

    def test_numbered_source_without_published_history_advances_after_review(self):
        activity = {**self.observation('expired', -1, 'expired'), 'name': '测试秒杀[HT-1]'}
        _, item, creds = self.flash_run()
        self.assertEqual(self.scan_flash(item, creds, [activity]), [])
        self.finish_flash(item, creds)
        path = f'/hub-v5/environments/{self.env}/flash-sales?status=expired'
        activity_id = self.request('GET', path).json()['items'][0]['id']
        self.allow_manual_selection()

        def claim_selection():
            preview = self.request('POST', '/hub-v5/flash-sales/preview', json={'activity_ids': [activity_id]}).json()
            previews = [{'preview_token': batch['preview_token'], 'expected_revision': batch['revision']}
                        for batch in preview['batches']]
            response = self.client.post('/hub-v5/manual/runs', json={'previews': previews},
                headers={'Authorization': f'Bearer {self.tokens[1]}', 'Idempotency-Key': str(uuid4())})
            self.assertEqual(response.status_code, 200, response.text)
            item, creds = self.claim(response.json()['items'][0])
            scan = self.ar('POST', f'/agent/items/{item}/flash-sales/scan',
                json={**creds, 'complete': True, 'scope': 'selected', 'activities': [activity]})
            self.assertEqual(scan.status_code, 200, scan.text)
            return item, creds, scan.json()

        old_item, old_creds, old_scan = claim_selection()
        old_record = old_scan['renewals'][0]
        self.assertEqual(old_record['renewal_number'], 2)
        renewal_id = old_record['id']
        failed = self.step_flash(old_item, old_creds, renewal_id, 'failed', error='平台读取失败')
        self.assertEqual(failed.status_code, 200, failed.text)
        self.finish_flash(old_item, old_creds)

        item, creds, scan = claim_selection()
        self.assertEqual([row['id'] for row in scan['reviews']], [renewal_id])
        reviewed = self.ar('POST', f'/agent/items/{item}/flash-sales/{renewal_id}/review',
            json={**creds, 'outcome': 'not-executed', 'message': '已核对没有创建新活动'})
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertEqual(reviewed.json()['renewal']['renewal_number'], 2)
        preparation = {'promotion_name': activity['name'], 'type_detail': 9, 'promotion_limit_dimension': 4,
            'flash_sale_products': [{'product_id': '100', 'flash_sale_price': '23.45'}]}
        self.assertEqual(self.step_flash(item, creds, renewal_id, 'prepared', preparation=preparation).status_code, 422)
        preparation['promotion_name'] = '测试秒杀[HT-2]'
        response = self.step_flash(item, creds, renewal_id, 'prepared', preparation=preparation)
        self.assertEqual(response.status_code, 200, response.text)

    def test_unsent_or_rejected_requests_can_fail_but_uncertain_requests_cannot(self):
        run,item,creds=self.flash_run();rid=self.scan_flash(item,creds,[self.observation()])[0]['id']
        self.assertEqual(self.step_flash(item,creds,rid,'terminate_intent').status_code,200)
        self.assertEqual(self.step_flash(item,creds,rid,'failed',error='不确定').status_code,409)
        result=self.step_flash(item,creds,rid,'failed',request_outcome='not_sent',error='本机检查失败，尚未发送请求')
        self.assertEqual(result.status_code,200,result.text)
        self.assertFalse(result.json()['terminated']);self.assertIn('尚未发送',result.json()['error'])

    def test_selected_scan_rejects_other_activities_and_claim_has_scoped_targets(self):
        run,item,creds=self.flash_run()
        self.scan_flash(item,creds,[self.observation('expired',-1,'expired')]);self.finish_flash(item,creds)
        aid=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales?status=expired').json()['items'][0]['id']
        self.allow_manual_selection()
        preview=self.request('POST','/hub-v5/flash-sales/preview',json={'activity_ids':[aid]}).json()
        self.assertEqual(preview['errors'],[])
        created=self.client.post('/hub-v5/manual/runs',json={'previews':[{'preview_token':b['preview_token'],'expected_revision':b['revision']} for b in preview['batches']]},headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':str(uuid4())}).json()['items'][0]
        item=created['items'][0]['id']
        claimed=self.ar('POST',f'/agent/items/{item}/claim',json={}).json()
        self.assertEqual(claimed['config']['flash_sale_targets'],[{'external_id':'expired','name':'测试秒杀'}])
        creds={k:claimed[k] for k in ('claim_token','fencing')}
        response=self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':True,'scope':'selected','activities':[self.observation('other',-1,'expired')]})
        self.assertEqual(response.status_code,422)
        response=self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':True,'scope':'selected','activities':[self.observation('expired',-1,'expired')]})
        self.assertEqual(response.status_code,200,response.text)


    def end_previous_run(self,run,item):
        from app.hub_v5.models import MatrixAttempt
        with self.sessions() as db:
            previous=db.get(MatrixItem,item)
            db.get(MatrixRun,run['id']).status='failed';previous.status='failed'
            previous.stage='precheck_failed';previous.error='执行器或插件版本已变化，请重新预览创建运行'
            db.get(MatrixAttempt,previous.attempt_id).status='failed'
            s.release_guard(db,previous);db.commit()

    def test_new_run_adopts_confirmed_unexecuted_records_from_failed_previous_run(self):
        run,item,creds=self.flash_run()
        observations=[self.observation('one'),self.observation('two')]
        before=self.scan_flash(item,creds,observations)
        self.end_previous_run(run,item)
        new_run,new_item,new_creds=self.flash_run()
        response=self.ar('POST',f'/agent/items/{new_item}/flash-sales/scan',json={**new_creds,'complete':True,'scope':'ongoing','activities':observations})
        self.assertEqual(response.status_code,200,response.text)
        result=response.json()
        self.assertEqual([r['id'] for r in result['renewals']],[r['id'] for r in before])
        self.assertEqual(result['blocked'],[])
        self.assertTrue(all(r['item_id']==new_item and r['stage']=='pending' for r in result['renewals']))
        with self.sessions() as db:
            self.assertEqual(len(list(db.scalars(select(MatrixFlashRenewal)))),2)
            self.assertEqual(db.get(MatrixRun,run['id']).status,'failed')
        events=self.request('GET',f"/hub-v5/runs/{new_run['id']}/events").json()
        self.assertTrue(any(e['kind']=='flash.reassigned' and e['payload']['old_run_id']==run['id'] for e in events))

    def test_unknown_previous_record_blocks_instead_of_reporting_zero_work_success(self):
        run,item,creds=self.flash_run()
        old=self.scan_flash(item,creds,[self.observation()])[0]
        self.step_flash(item,creds,old['id'],'terminate_intent');self.step_flash(item,creds,old['id'],'unknown',error='请求响应丢失')
        self.end_previous_run(run,item)
        new_run,new_item,new_creds=self.flash_run()
        response=self.ar('POST',f'/agent/items/{new_item}/flash-sales/scan',json={**new_creds,'complete':True,'scope':'ongoing','activities':[self.observation()]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['renewals'],[])
        self.assertEqual(response.json()['blocked'][0]['run_id'],run['id'])
        completed=self.ar('POST',f'/agent/items/{new_item}/flash-sales/complete',json=new_creds)
        self.assertEqual(completed.json()['blocked_count'],1)
        report=self.ar('POST',f'/agent/items/{new_item}/report',json={**new_creds,'status':'succeeded','message':'不应误报成功'})
        self.assertEqual(report.status_code,200,report.text)
        self.assertEqual(report.json()['status'],'failed')
        self.assertIn(f"原运行 #{run['id']}",report.json()['error'])
        with self.sessions() as db:
            row=db.get(MatrixFlashRenewal,old['id'])
            self.assertEqual((row.item_id,row.stage),(item,'unknown'))

    def test_selected_review_handles_previous_results_individually_under_the_environment_lock(self):
        self.sessions.configure(autoflush=False)
        old_run,old_item,old_creds=self.flash_run()
        sources={name:self.observation(name) for name in ('safe','confirmed','uncertain','already')}
        sources.update({name:self.observation(name,-1,'expired') for name in ('fresh','unavailable')})
        original={r['external_id']:r for r in self.scan_flash(old_item,old_creds,list(sources.values()))}
        start=datetime.now(timezone.utc)+timedelta(minutes=5)
        times={'starts_at':start.isoformat(),'ends_at':(start+timedelta(hours=72)).isoformat()}
        for name,row in original.items():
            rid=row['id']
            prepare={'promotion_name':f'秒杀[HT-R{rid}]','type_detail':9,'promotion_limit_dimension':4,
                'flash_sale_products':[{'product_id':'100','flash_sale_price':'23.45'}]}
            self.assertEqual(self.step_flash(old_item,old_creds,rid,'prepared',preparation=prepare).status_code,200)
            for stage in ('terminate_intent','terminated'):
                self.assertEqual(self.step_flash(old_item,old_creds,rid,stage).status_code,200)
            self.assertEqual(self.step_flash(old_item,old_creds,rid,'publish_intent',**times).status_code,200)
            if name=='safe':
                self.assertEqual(self.step_flash(old_item,old_creds,rid,'failed',request_outcome='not_sent',error='请求未发出').status_code,200)
            elif name=='already':
                self.assertEqual(self.step_flash(old_item,old_creds,rid,'published',new_activity_id='already-new',evidence='已核对',**times).status_code,200)
            else:
                self.assertEqual(self.step_flash(old_item,old_creds,rid,'unknown',error='发布请求结果不明确').status_code,200)
        self.assertEqual(self.finish_flash(old_item,old_creds).json()['status'],'awaiting_attention')

        self.allow_manual_selection()
        activities=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales').json()['items']
        self.assertIn('already-new',{row['external_id'] for row in activities})
        preview=self.request('POST','/hub-v5/flash-sales/preview',json={
            'activity_ids':[row['id'] for row in activities if row['external_id'] in sources],
        })
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.json()['errors'],[])
        def create():
            return self.client.post('/hub-v5/manual/runs',json={'previews':[
                {'preview_token':b['preview_token'],'expected_revision':b['revision']} for b in preview.json()['batches']]},
                headers={'Authorization':f'Bearer {self.tokens[1]}','Idempotency-Key':str(uuid4())}).json()['items'][0]
        new_run=create()
        item,creds=self.claim(new_run)
        second=create()['items'][0]['id']
        self.assertEqual(self.ar('POST',f'/agent/items/{second}/claim',json={}).status_code,409)
        scan=self.ar('POST',f'/agent/items/{item}/flash-sales/scan',json={**creds,'complete':True,'scope':'selected',
            'activities':[dict(row,status='terminated') if name in original else row for name,row in sources.items() if name!='unavailable'],
            'lookup_errors':{'unavailable':'未找到唯一活动'}})
        self.assertEqual(scan.status_code,200,scan.text)
        self.assertEqual({r['external_id'] for r in scan.json()['reviews']},{'safe','confirmed','uncertain'})
        reviewed_records={r['external_id']:r for r in scan.json()['reviews']}
        fresh=scan.json()['renewals'][0]
        self.assertEqual(fresh['external_id'],'fresh')
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/flash-sales/complete',json=creds).status_code,409)

        def review(name,outcome,**extra):
            rid=original[name]['id']
            response=self.ar('POST',f'/agent/items/{item}/flash-sales/{rid}/review',
                json={**creds,'outcome':outcome,'message':'已复核平台',**extra})
            self.assertEqual(response.status_code,200,response.text)
            return response.json()['renewal']
        resumed=review('safe','terminated')
        self.assertEqual(review('safe','terminated'),resumed)
        self.assertEqual((resumed['id'],resumed['stage'],resumed['preparation']),
            (original['safe']['id'],'terminated',reviewed_records['safe']['preparation']))
        self.assertIsNone(review('confirmed','completed',new_activity_id='verified-new',**times))
        self.assertIsNone(review('uncertain','terminated'))
        self.assertEqual(self.step_flash(item,creds,original['uncertain']['id'],'publish_intent',**times).status_code,404)
        self.assertEqual(self.step_flash(item,creds,resumed['id'],'publish_intent',**times).status_code,200)
        self.assertEqual(self.step_flash(item,creds,resumed['id'],'published',new_activity_id='safe-new',evidence='已核对',**times).status_code,200)
        self.assertEqual(self.step_flash(item,creds,fresh['id'],'skipped').status_code,200)
        self.assertEqual(self.finish_flash(item,creds).json()['status'],'partial_success')
        results=self.request('GET',f'/hub-v5/run-items/{item}/flash-sales').json()['outcomes']
        self.assertEqual({r['external_id']:(r['stage'],r.get('new_activity_id')) for r in results},
            {'unavailable':('unknown',None),'uncertain':('unknown',None),
             'already':('published','already-new'),'confirmed':('published','verified-new')})
        detail=self.request('GET',f"/hub-v5/runs/{new_run['id']}?include_flash_results=true")
        self.assertEqual(detail.status_code,200,detail.text)
        by_id={r['external_id']:r for r in detail.json()['items'][0]['flash_sale_results']}
        self.assertEqual({identity:row['status'] for identity,row in by_id.items()},
            {'safe':'succeeded','fresh':'skipped','already':'already_renewed','confirmed':'already_renewed',
             'unavailable':'awaiting_attention','uncertain':'awaiting_attention'})
        for identity in ('safe','already','confirmed'):
            self.assertEqual(by_id[identity]['new_activity_name'],f"秒杀[HT-R{original[identity]['id']}]")
        store=self.request('GET',f'/hub-v5/environments/{self.env}/flash-sales').json()
        self.assertEqual((store['renewal_run']['id'],store['renewal_run']['status']), (second,'queued'))
        safe=next(row for row in store['items'] if row['external_id']=='safe')
        self.assertEqual(safe['renewal']['new_activity_name'],by_id['safe']['new_activity_name'])
        history=self.request('GET',f'/hub-v5/runs?environment_id={self.env}&task={TASK}').json()
        self.assertIn(new_run['id'],{row['id'] for row in history['items']})
        self.assertIn('未找到唯一活动',by_id['unavailable']['reason'])
        previous=self.request('GET',f"/hub-v5/runs/{old_run['id']}?include_flash_results=true").json()
        self.assertEqual(previous['status'],'awaiting_attention')
        prior_safe=next(row for row in previous['items'][0]['flash_sale_results'] if row['external_id']=='safe')
        self.assertEqual((prior_safe['status'],prior_safe['reason'],prior_safe['continued_run_id']),
                         ('failed','请求未发出',new_run['id']))
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixFlashRenewal,original['uncertain']['id']).item_id,old_item)
            self.assertEqual(len(list(db.scalars(select(MatrixFlashRenewal)))),5)
            self.assertEqual(db.scalar(select(HubRuntimeLock.matrix_item_id)), old_item)

    def test_failed_or_disconnected_recheck_restores_unresolved_environment_lock(self):
        from app.hub_v5.models import MatrixAttempt

        self.sessions.configure(autoflush=False)
        _, old_item, old_creds = self.flash_run()
        old, = self.scan_flash(old_item, old_creds, [self.observation('uncertain'), self.observation('unrelated', -1, 'expired')])
        self.assertEqual(self.step_flash(old_item, old_creds, old['id'], 'terminate_intent').status_code, 200)
        self.assertEqual(self.step_flash(old_item, old_creds, old['id'], 'unknown').status_code, 200)
        old_report = self.ar('POST', f'/agent/items/{old_item}/report', json={**old_creds, 'status': 'failed'})
        self.assertEqual(old_report.json()['status'], 'awaiting_attention')

        self.allow_manual_selection()
        activities = self.request('GET', f'/hub-v5/environments/{self.env}/flash-sales').json()['items']
        unrelated = next(row['id'] for row in activities if row['external_id'] == 'unrelated')
        normal_run, _ = self.make_run()
        normal_claim = f"/agent/items/{normal_run['items'][0]['id']}/claim"

        def claim_recheck(activity_id=unrelated):
            preview = self.request('POST', '/hub-v5/flash-sales/preview', json={'activity_ids': [activity_id]})
            self.assertEqual(preview.json()['errors'], [])
            return self.claim(self.direct_manual_run(preview.json(), str(uuid4())).json()['items'][0])

        def expire(item):
            with self.sessions() as db:
                attempt = db.get(MatrixAttempt, db.get(MatrixItem, item).attempt_id)
                attempt.lease_until = s.utcnow() - timedelta(seconds=1)
                db.commit()
                s.sweep(db)

        def confirm_published(renewal_id, successor_id):
            start = datetime.now(timezone.utc)
            resolved = self.request('POST', f'/hub-v5/flash-sales/{renewal_id}/resolve', json={
                'action': 'confirm-published', 'new_activity_id': successor_id,
                'starts_at': start.isoformat(), 'ends_at': (start + timedelta(hours=72)).isoformat(),
                'evidence': '测试中已核对平台活动',
            })
            self.assertEqual(resolved.status_code, 200, resolved.text)

        for outcome in ('failed', 'cancelled', 'disconnected'):
            with self.subTest(outcome=outcome):
                item, creds = claim_recheck()
                with self.sessions() as db:
                    self.assertEqual(db.scalar(select(HubRuntimeLock.matrix_item_id)), item)
                if outcome == 'disconnected':
                    expire(item)
                else:
                    reply = self.ar('POST', f'/agent/items/{item}/report', json={**creds, 'status': outcome})
                    self.assertEqual(reply.status_code, 200, reply.text)
                with self.sessions() as db:
                    lock = db.scalar(select(HubRuntimeLock))
                    self.assertEqual(lock.matrix_item_id, old_item)
                    self.assertEqual(lock.fencing, creds['fencing'])
                    self.assertEqual(db.get(MatrixItem, old_item).status, 'awaiting_attention')
                    self.assertEqual(db.get(MatrixItem, item).status, 'failed' if outcome == 'disconnected' else outcome)
                self.assertEqual(self.ar('POST', normal_claim, json={}).status_code, 409)
                self.assertEqual(self.ar('POST', f'/agent/items/{item}/renew', json=creds).status_code, 409)

        # 修复前已丢失的锁在下一次领取时也应补回。
        with self.sessions() as db:
            db.scalar(select(HubRuntimeLock)).matrix_item_id = None
            db.commit()
        self.assertEqual(self.ar('POST', normal_claim, json={}).status_code, 409)
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(HubRuntimeLock.matrix_item_id)), old_item)

        item, creds = claim_recheck()
        scan = self.ar('POST', f'/agent/items/{item}/flash-sales/scan', json={
            **creds, 'complete': True, 'scope': 'selected', 'activities': [self.observation('unrelated', -1, 'expired')],
        })
        self.assertEqual(scan.status_code, 200, scan.text)
        new, = scan.json()['renewals']
        self.assertEqual(self.step_flash(item, creds, new['id'], 'copy_intent').status_code, 200)
        expire(item)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixItem, item).status, 'awaiting_attention')
            self.assertEqual(db.scalar(select(HubRuntimeLock.matrix_item_id)), item)
        confirm_published(new['id'], 'new-verified-successor')
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(HubRuntimeLock.matrix_item_id)), old_item)
        self.assertEqual(self.ar('POST', normal_claim, json={}).status_code, 409)

        item, creds = claim_recheck(old['activity_id'])
        confirm_published(old['id'], 'old-verified-successor')
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(HubRuntimeLock.matrix_item_id)), item)
        reply = self.ar('POST', f'/agent/items/{item}/report', json={**creds, 'status': 'failed'})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(self.ar('POST', normal_claim, json={}).status_code, 200)

    def test_active_or_other_owner_records_cannot_be_adopted(self):
        from app.hub_v5.models import MatrixAttempt
        run,item,creds=self.flash_run();self.scan_flash(item,creds,[self.observation()])
        self.end_previous_run(run,item)
        new_run,new_item,new_creds=self.flash_run()
        for case in ('queued','live_lease','other_owner'):
            with self.subTest(case=case):
                with self.sessions() as db:
                    old_item=db.get(MatrixItem,item);old_run=db.get(MatrixRun,run['id']);attempt=db.get(MatrixAttempt,old_item.attempt_id)
                    old_item.status='queued' if case=='queued' else 'failed'
                    old_run.status='queued' if case=='queued' else 'failed'
                    old_run.owner_id=2 if case=='other_owner' else 1
                    attempt.status='running' if case=='live_lease' else 'failed'
                    attempt.lease_until=datetime.now(timezone.utc).replace(tzinfo=None)+timedelta(minutes=1)
                    db.commit()
                response=self.ar('POST',f'/agent/items/{new_item}/flash-sales/scan',json={**new_creds,'complete':True,'scope':'ongoing','activities':[self.observation()]})
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual(response.json()['renewals'],[]);self.assertEqual(len(response.json()['blocked']),1)



    def test_confirm_created_activity_closes_interrupted_run_and_defers_unexecuted_remaining(self):
        self.confirm_interrupted_run()

    def test_reconfirm_same_created_activity_repairs_legacy_incomplete_resolution(self):
        self.confirm_interrupted_run(already_confirmed=True)

    def confirm_interrupted_run(self,already_confirmed=False):
        run,item,creds=self.flash_run()
        records=self.scan_flash(item,creds,[self.observation('one'),self.observation('two')])
        rid=records[0]['id']
        for stage in ('terminate_intent','terminated','copy_intent'):
            self.assertEqual(self.step_flash(item,creds,rid,stage).status_code,200)
        self.step_flash(item,creds,rid,'draft_confirmed',new_activity_id='new-one')
        start=datetime.now(timezone.utc)+timedelta(minutes=6);end=start+timedelta(hours=72)
        times={'starts_at':start.isoformat(),'ends_at':end.isoformat()}
        self.step_flash(item,creds,rid,'publish_intent',**times)
        self.step_flash(item,creds,rid,'created',new_activity_id='new-one')
        self.step_flash(item,creds,rid,'unknown',error='此前误把未开始状态判为未发布')
        self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed'})
        if already_confirmed:
            with self.sessions() as db:
                row=db.get(MatrixFlashRenewal,rid);row.stage='published'
                row.starts_at=(start+timedelta(minutes=14)).replace(tzinfo=None)
                row.ends_at=(end+timedelta(minutes=14)).replace(tzinfo=None)
                db.commit()
            rejected=self.request('POST',f'/hub-v5/flash-sales/{rid}/resolve',json={'action':'confirm-published','new_activity_id':'another-id','evidence':'禁止替换已确认ID',**times})
            self.assertEqual(rejected.status_code,409,rejected.text)
        result=self.request('POST',f'/hub-v5/flash-sales/{rid}/resolve',json={'action':'confirm-published','new_activity_id':'new-one','evidence':'只读核验ID、时间及全部商品价格一致',**times})
        self.assertEqual(result.status_code,200,result.text)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixFlashRenewal,rid).stage,'published')
            self.assertEqual(db.get(MatrixFlashRenewal,rid).starts_at,start.replace(tzinfo=None))
            self.assertEqual(db.get(MatrixFlashRenewal,records[1]['id']).stage,'skipped')
            self.assertEqual(db.get(MatrixItem,item).status,'partial_success')
            self.assertEqual(db.get(MatrixItem,item).stage,'partial_success')
            self.assertEqual(db.get(MatrixRun,run['id']).status,'partial_success')
        new_run,new_item,new_creds=self.flash_run()
        rows=self.scan_flash(new_item,new_creds,[self.observation('two')])
        self.assertEqual([r['id'] for r in rows],[records[1]['id']])
        self.assertEqual(rows[0]['stage'],'pending')


def load_tests(loader, tests, pattern):
    # 复用矩阵HTTP fixture，不重复运行导入基类的全部回归用例。
    return unittest.TestSuite(FlashSaleTests(name) for name in FlashSaleTests.__dict__ if name.startswith('test_'))
