"""平台矩阵排障的租户隔离、筛选、跨日期异常及调度证据。"""
from datetime import datetime, timedelta
from app.hub_v5.models import (MatrixRun, MatrixItem, MatrixEnvironment, MatrixShop, MatrixEvent,
    MatrixPlan, MatrixPlanVersion, MatrixFire, MatrixAttentionCheck, MatrixAudit, MatrixCompany, MatrixAccess,
    MatrixDevice, MatrixCommand, MatrixFlashActivity, MatrixFlashRenewal)
import unittest
from tests.test_supply_catalog import SupplyFixture, TEST_PASSWORD_HASH
from app.hub_v5.api import router
from app.hub_v5.management import platform_router
from app.models import User, Role, HubAgent, HubUploadTask, SupplyJob
from app.security import create_access_token, create_matrix_view_token


class AdminMatrixDiagnosticsTests(SupplyFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.app.include_router(router)
        self.app.include_router(platform_router)
        with self.sessions() as db:
            admin = User(id=8,company_id=None,email='super@example.com',name='平台管理员',role=Role.SUPER_ADMIN,password_hash=TEST_PASSWORD_HASH)
            db.add(admin)
            db.commit()
            self.tokens[8] = create_access_token(admin)

    def seed_diagnostics(self):
        now = datetime.utcnow()
        with self.sessions() as db:
            for identity, company, owner, status, stage, age in (
                (101,1,1,'awaiting_attention','connection_lost',30),
                (102,1,2,'running','waiting_verification',0),
                (103,1,2,'failed','collect',0),
                (104,1,1,'succeeded','completed',0),
                (201,2,5,'awaiting_attention','connection_lost',40)):
                db.add(HubAgent(id=identity,company_id=company,user_id=owner,name=f'设备{identity}',platform='macos',token_hash=str(identity).ljust(64,'0')))
                db.add(MatrixEnvironment(id=identity,company_id=company,hub_identity='team',container_code=f'env-{identity}',
                    name=f'环境{identity}',observed_site='MY'))
                db.add(MatrixShop(id=identity,company_id=company,site='MY',external_id=f'shop-{identity}',name=f'店铺{identity}'))
                db.add(MatrixRun(id=identity,company_id=company,owner_id=owner,agent_id=identity,plan_id=None,
                    plan_revision=0,idempotency_key=str(identity),request_hash='hash',
                    frozen={'config':{'tasks':['shop.collect']},'environments':[{'id':identity,'name':f'环境{identity}'}]},
                    status=status,created_at=now-timedelta(days=age)))
                db.add(MatrixItem(id=identity,company_id=company,run_id=identity,environment_id=identity,
                    agent_id=identity,shop_id=identity,status=status,stage=stage,error='设备失联' if age else None))
                db.add(MatrixEvent(run_id=identity,seq=1,source_id=str(identity),kind='step',payload={'item_id':identity,'message':f'事件{identity}'}))
            db.add(MatrixPlan(id=101,company_id=1,owner_id=1,agent_id=104,name='当前计划名称',config={'scheduled':True},revision=2))
            db.add(MatrixPlanVersion(plan_id=101,revision=1,payload={'name':'历史计划名称','agent_id':101}))
            db.add(MatrixFire(id=101,plan_id=101,revision=1,fire_at=now,status='failed',reason_code='preflight_failed',
                reason='环境已不可用',first_checked_at=now,checked_at=now))
            db.add(MatrixFire(id=102,plan_id=101,revision=2,fire_at=now-timedelta(hours=1),status='waiting_device'))
            db.add(MatrixPlan(id=201,company_id=2,owner_id=5,agent_id=201,name='其他公司计划',config={'scheduled':True},revision=1))
            db.add(MatrixFire(id=201,plan_id=201,revision=1,fire_at=now,status='created',run_id=201))
            db.commit()
        return now

    def get(self, suffix, company=1, uid=8):
        response = self.request('GET',f'/admin/matrix/companies/{company}/{suffix}',uid=uid)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def test_unresolved_is_company_scoped_and_ignores_creation_date(self):
        now = self.seed_diagnostics()
        date = (now+timedelta(hours=8)).date().isoformat()
        data = self.get(f'runs?unresolved=true&start={date}&end={date}')
        self.assertEqual([r['id'] for r in data['items']], [101,102])
        self.assertEqual(data['total'],2)
        self.assertEqual([r['attention_count'] for r in data['items']], [1,1])
        self.assertEqual(self.get('runs?unresolved=true&user_id=2')['total'],1)
        self.assertEqual(self.get('runs?status=waiting_verification')['items'][0]['id'],102)
        self.assertEqual(self.get('runs?unresolved=true&page_size=1&page=2')['items'][0]['id'],102)
        with self.sessions() as db:
            db.get(MatrixRun,101).status='succeeded'
            db.get(MatrixItem,101).status='succeeded'
            db.commit()
        self.assertEqual(self.get('runs?unresolved=true')['total'],1)

    def test_run_filters_and_detail_events_do_not_depend_on_member_permissions(self):
        now = self.seed_diagnostics()
        date = (now+timedelta(hours=8)).date().isoformat()
        data = self.get(f'runs?start={date}&end={date}&user_id=2&status=failed&task=shop.collect&site=MY&q=店铺103')
        self.assertEqual([r['id'] for r in data['items']], [103])
        self.assertEqual(self.get('runs?run_id=101')['total'],1)
        self.assertEqual(self.get('runs?q=env-102')['items'][0]['id'],102)
        self.assertEqual(self.get('runs?q=%25')['total'],0)
        self.assertEqual(self.get('runs/103')['owner_id'],2)
        self.assertEqual(self.get('runs/103/events?item_id=103')[0]['payload']['message'],'事件103')
        self.assertEqual(self.get('runs/103/events?after_seq=1'),[])
        for path in ('runs/201','runs/201/events','runs/103/events?item_id=201','runs?user_id=5','fires?plan_id=201'):
            self.assertEqual(self.request('GET',f'/admin/matrix/companies/1/{path}',uid=8).status_code,404,path)
        for path in ('runs','runs/101','runs/101/events','fires'):
            for uid in (1,2,5):
                self.assertEqual(self.request('GET',f'/admin/matrix/companies/1/{path}',uid=uid).status_code,403,path)
        self.assertEqual(self.request('GET','/admin/matrix/companies/1/runs?status=invalid',uid=8).status_code,422)
        self.assertEqual(self.request('GET','/admin/matrix/companies/1/fires?start=2026-11-16&end=2026-11-15',uid=8).status_code,422)

    def test_run_environment_names_preserve_snapshot_and_fall_back_for_legacy_items(self):
        self.seed_diagnostics()
        with self.sessions() as db:
            db.get(MatrixEnvironment,101).name='后来改过的环境名称'
            db.add(MatrixEnvironment(id=301,company_id=1,hub_identity='team',container_code='second-env',name='第二个执行环境'))
            db.add(MatrixItem(id=301,company_id=1,run_id=101,environment_id=301,agent_id=101,status='failed',stage='collect'))
            db.commit()
        run=self.get('runs?run_id=101')['items'][0]
        self.assertEqual(run['environments'],[{'id':101,'name':'环境101'},{'id':301,'name':'第二个执行环境'}])
        self.assertEqual(run['environment_count'],2)
        self.assertEqual(self.get('runs?unresolved=true')['items'][0]['environments'],run['environments'])

    def test_fire_history_preserves_plan_revision_reason_and_missing_legacy_evidence(self):
        self.seed_diagnostics()
        data = self.get('fires')
        self.assertEqual(data['total'],2)
        first, legacy = data['items']
        self.assertEqual(first['plan_name'],'历史计划名称')
        self.assertEqual(first['reason'],'环境已不可用')
        self.assertIsNotNone(first['checked_at'])
        self.assertFalse(first['will_retry'])
        self.assertIsNone(first['run_id'])
        self.assertEqual(legacy['reason'],'历史记录未保存具体原因')
        self.assertIsNone(legacy['checked_at'])
        self.assertTrue(legacy['will_retry'])
        self.assertEqual(self.get('fires?status=failed&plan_id=101')['total'],1)
        self.assertEqual(self.get('fires?agent_id=101')['items'][0]['id'],101)
        self.assertEqual(self.get('fires?agent_id=104')['items'][0]['id'],102)
        self.assertEqual(self.get('fires?page_size=1&page=2')['items'][0]['id'],102)

    def test_platform_admin_can_end_offline_unsubmitted_item(self):
        self.seed_diagnostics()
        suffix = 'run-items/101/attention'
        info = self.get(suffix)
        self.assertFalse(info['check_available'])
        self.assertEqual([action['action'] for action in info['actions']], ['end'])
        path = f'/admin/matrix/companies/1/{suffix}/resolve'
        body = {'revision': info['revision'], 'action': 'end'}
        self.assertEqual(self.request('POST',path,uid=1,json=body).status_code,403)
        with self.sessions() as db:
            view_token = create_matrix_view_token(db.get(User,8),db.get(User,1))
        self.assertEqual(self.client.post(path,json=body,headers={'Authorization':f'Bearer {view_token}'}).status_code,403)
        other_company = self.request('POST','/admin/matrix/companies/2/run-items/101/attention/resolve',uid=8,json=body)
        self.assertEqual(other_company.status_code,404)
        running = self.get('run-items/102/attention')
        self.assertEqual(self.request('POST','/admin/matrix/companies/1/run-items/102/attention/resolve',uid=8,
            json={'revision':running['revision'],'action':'end'}).status_code,409)
        self.assertEqual(self.request('POST',path,uid=8,json=body).status_code,200)
        self.assertEqual(self.request('POST',path,uid=8,json=body).status_code,409)
        self.assertEqual([run['id'] for run in self.get('runs?unresolved=true')['items']],[102])
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixItem,101).status,'cancelled')
            audit = db.query(MatrixAudit).filter_by(action='attention.end', subject_id=101).one()
            self.assertEqual((audit.company_id,audit.actor_id),(1,8))
            self.assertEqual(db.query(MatrixAttentionCheck).count(),0)

    def test_platform_admin_checks_and_confirms_unknown_upload_under_own_identity(self):
        now = self.seed_diagnostics()
        with self.sessions() as db:
            item = db.get(MatrixItem,101)
            item.submission = 'unknown'
            item.upload_task_id = 101
            item.supply_job_id = 101
            db.get(MatrixRun,101).frozen = {'config':{'tasks':['listing.catalog']},
                'environments':[{'id':101,'name':'环境101','container_code':'env-101','site':'MY','shop_type':'cross_border'}]}
            db.add(HubUploadTask(id=101,company_id=1,created_by=1,agent_id=101,matrix_item_id=101,
                export_filename='products.xlsx',status='awaiting_attention'))
            db.add(SupplyJob(id=101,company_id=1,user_id=1,idempotency_key='products',request_hash='hash',
                template_id=1,category_catalog_id=1,state='completed',snapshot={'strategy':{'link_count':1}}))
            db.add(MatrixCompany(company_id=1,enabled=True,listing_enabled=True))
            db.add(MatrixDevice(agent_id=101,install_uuid='00000000-0000-4000-8000-000000000101',version='5.6.1',
                hub_identity='team',hub_connected=True,capabilities={'attention.check':['MY']}))
            db.add(MatrixAccess(agent_id=101,environment_id=101,seen_at=now))
            db.get(HubAgent,101).last_seen_at = now
            db.commit()
        suffix = 'run-items/101/attention'
        path = f'/admin/matrix/companies/1/{suffix}'
        info = self.get(suffix)
        self.assertTrue(info['check_available'])
        self.assertEqual(info['state'],'idle')
        self.assertIsNone(info['check_id'])
        self.assertEqual([action['action'] for action in info['manual_actions']],['completed','not-executed'])
        self.assertEqual(self.request('POST',path+'/platform',uid=8,json={}).status_code,200)
        queued = self.request('POST',path+'/checks',uid=8,json={})
        self.assertEqual(queued.status_code,200,queued.text)
        self.assertEqual(queued.json()['state'],'queued')
        self.assertEqual(self.request('POST',path+'/resolve',uid=8,json={'revision':info['revision'],'action':'end'}).status_code,409)
        done = self.request('POST',path+'/resolve',uid=8,json={'revision':info['revision'],'action':'completed'})
        self.assertEqual(done.status_code,200,done.text)
        self.assertTrue(done.json()['completed'])
        with self.sessions() as db:
            self.assertEqual(db.get(HubUploadTask,101).resolved_by,8)
            check = db.get(MatrixAttentionCheck,queued.json()['check_id'])
            self.assertEqual((check.actor_id,check.status),(8,'expired'))
            self.assertEqual(db.query(MatrixCommand).filter_by(kind='open_platform',agent_id=101).count(),1)

    def test_platform_attention_targets_only_renewals_of_the_selected_item(self):
        now = self.seed_diagnostics()
        with self.sessions() as db:
            run = db.get(MatrixRun,101)
            run.frozen = {**run.frozen,'config':{'tasks':['promotion.flash_sale.renew']}}
            for identity, item, stage in ((111,101,'unknown'),(112,101,'published'),(113,102,'unknown')):
                db.add(MatrixFlashActivity(id=identity,company_id=1,environment_id=item,external_id=str(identity),
                    name=f'活动{identity}',status='expired',ends_at=now,observed_at=now,source_item_id=item))
                db.add(MatrixFlashRenewal(id=identity,company_id=1,activity_id=identity,item_id=item,stage=stage))
            db.commit()
        target = self.get('runs/101')['items'][0]['attention_renewals']
        self.assertEqual([row['id'] for row in target],[111])
        suffix = 'run-items/101/attention'
        path = f'/admin/matrix/companies/1/{suffix}'
        self.assertEqual(self.request('GET',path+'?renewal_id=113',uid=8).status_code,404)
        info = self.get(suffix+'?renewal_id=111')
        done = self.request('POST',path+'/resolve',uid=8,json={'renewal_id':111,'revision':info['revision'],'action':'completed'})
        self.assertEqual(done.status_code,200,done.text)
        self.assertEqual(self.get('runs/101')['items'][0]['attention_renewals'],[])

