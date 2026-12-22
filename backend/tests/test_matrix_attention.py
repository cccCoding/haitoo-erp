"""待处理检查的 HTTP 权限、租约和结构化确认回归。"""
from datetime import timedelta
from sqlalchemy import event
from app.hub_v5.models import MatrixDevice, MatrixItem, MatrixAttentionCheck, MatrixFlashRenewal, MatrixRun
from app.hub_v5 import service as s
from test_flash_sales import FlashSaleTests


class AttentionChecksTests(FlashSaleTests):
    def attention_setup(self, stage='unknown', count=1):
        run, item, creds = self.flash_run()
        records = self.scan_flash(item, creds, [self.observation(str(i)) for i in range(count)])
        self.ar('POST', f'/agent/items/{item}/report', json={**creds, 'status':'failed', 'message':'平台响应中断'})
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {**device.capabilities, 'attention.check':['MY']}
            for record in records: db.get(MatrixFlashRenewal, record['id']).stage = stage
            db.get(MatrixItem, item).status = 'awaiting_attention'
            db.commit()
        return item, records

    def attention_start(self, item, rid=None):
        r = self.request('POST', f'/hub-v5/run-items/{item}/attention/checks', json={'renewal_id':rid})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def attention_claim(self, identity):
        r = self.ar('POST', f'/agent/attention-checks/{identity}/claim', json={})
        self.assertEqual(r.status_code, 200, r.text)
        return {'claim_token':r.json()['claim_token'], 'fencing':r.json()['fencing']}

    def attention_decide(self, item, info, action, rid=None):
        return self.request('POST', f'/hub-v5/run-items/{item}/attention/resolve',
                            json={'revision':info['revision'], 'renewal_id':rid, 'action':action})

    def test_attention_checks_reuse_lease_and_reject_late_reports(self):
        item, records = self.attention_setup()
        rid = records[0]['id']
        info = self.attention_start(item, rid)
        self.assertEqual(info['check_id'], self.attention_start(item, rid)['check_id'])
        run_columns = []
        def capture(conn, cursor, statement, parameters, context, executemany):
            if 'matrix_runs' in statement and cursor.description:
                run_columns.extend(column[0].removeprefix('matrix_runs_') for column in cursor.description)
        event.listen(self.engine, 'after_cursor_execute', capture)
        try:
            queue = self.ar('GET', '/agent/attention-checks')
        finally:
            event.remove(self.engine, 'after_cursor_execute', capture)
        self.assertEqual(queue.status_code, 200, queue.text)
        self.assertEqual(queue.json(), {'items': [{'id': info['check_id']}]})
        self.assertIn('stop_requested', run_columns)
        self.assertNotIn('frozen', run_columns)
        creds = self.attention_claim(info['check_id'])
        with self.sessions() as db:
            check = db.get(MatrixAttentionCheck, info['check_id'])
            check.expires_at = s.utcnow()-timedelta(seconds=1)
            db.commit()
        late = self.ar('POST', f"/agent/attention-checks/{info['check_id']}/report", json={**creds,'outcome':'unknown'})
        self.assertEqual(late.status_code,409)
        self.assertNotEqual(info['check_id'], self.attention_start(item, rid)['check_id'])

    def test_attention_manual_completion_without_ids_or_evidence(self):
        item, records = self.attention_setup(count=2)
        with self.sessions() as db:
            device = db.get(MatrixDevice,1)
            device.capabilities = {}
            db.commit()
        rid = records[0]['id']
        info = self.attention_start(item, rid)
        self.assertFalse(info['check_available'])
        done = self.attention_decide(item, info, 'completed', rid)
        self.assertEqual(done.status_code,200,done.text)
        with self.sessions() as db:
            row = db.get(MatrixFlashRenewal,rid)
            self.assertEqual(row.stage,'published')
            self.assertIsNone(row.new_activity_id)
            self.assertIsNone(row.starts_at)
            self.assertEqual(db.get(MatrixItem,item).status,'awaiting_attention')
            self.assertEqual(db.get(MatrixItem,item).result['attention_decisions'][str(rid)]['source'],'manual')
        stale = self.attention_decide(item, info, 'completed', rid)
        self.assertEqual(stale.status_code,409)
        second = self.attention_start(item,records[1]['id'])
        self.assertEqual(self.attention_decide(item,second,'completed',records[1]['id']).status_code,200)
        with self.sessions() as db:self.assertEqual(db.get(MatrixItem,item).status,'succeeded')

    def test_attention_empty_scan_cannot_clear_unknown_write(self):
        item, records = self.attention_setup()
        info = self.attention_start(item, records[0]['id'])
        creds = self.attention_claim(info['check_id'])
        r = self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'not-executed'})
        self.assertEqual(r.status_code,409)
        r = self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'unknown','message':'未找到唯一活动'})
        self.assertEqual(r.status_code,200,r.text)
        state = self.request('GET', f'/hub-v5/run-items/{item}/attention',params={'renewal_id':records[0]['id']}).json()
        self.assertFalse(state['actions'])
        self.assertTrue(state['manual_actions'])

    def test_attention_system_completion_and_environment_isolation(self):
        item, records = self.attention_setup()
        rid=records[0]['id']
        info=self.attention_start(item,rid)
        denied=self.ar('POST',f"/agent/attention-checks/{info['check_id']}/claim",agent=2,json={})
        self.assertEqual(denied.status_code,404)
        creds=self.attention_claim(info['check_id'])
        start=s.utcnow()
        r=self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'completed','message':'已核对唯一活动及商品','new_activity_id':'unique-new','starts_at':start.isoformat()+'Z','ends_at':(start+timedelta(hours=72)).isoformat()+'Z'})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.attention_decide(item,info,'not-executed',rid).status_code,409)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixItem,item).status,'succeeded')
            self.assertEqual(db.get(MatrixFlashRenewal,rid).new_activity_id,'unique-new')

    def test_attention_safe_resume_only_after_checked_or_manual_choice(self):
        item,records=self.attention_setup(stage='prepared')
        rid=records[0]['id']
        info=self.attention_start(item,rid)
        creds=self.attention_claim(info['check_id'])
        self.assertEqual(self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'not-executed','message':'原活动未终止'}).status_code,200)
        info=self.request('GET',f'/hub-v5/run-items/{item}/attention',params={'renewal_id':rid}).json()
        self.assertIn('continue',[a['action'] for a in info['actions']])
        r=self.attention_decide(item,info,'continue',rid)
        self.assertEqual(r.status_code,200,r.text)
        with self.sessions() as db:self.assertEqual(db.get(MatrixItem,item).status,'queued')

    def test_manual_reselection_recovers_cancelled_rows_and_checks_version(self):
        old_item, records = self.attention_setup(stage='pending', count=3)
        safe, attempted, changed = [r['id'] for r in records]
        for rid in (safe, attempted, changed):
            info = self.request('GET', f'/hub-v5/run-items/{old_item}/attention',
                                params={'renewal_id':rid}).json()
            self.assertEqual(self.attention_decide(old_item, info, 'end', rid).status_code, 200)
        with self.sessions() as db:
            s.event(db, db.get(MatrixItem, old_item), 'flash.step',
                    {'stage':'flash_terminate_intent', 'renewal_id':attempted})
            db.commit()
        self.allow_manual_selection()
        preview = self.request('POST', '/hub-v5/flash-sales/preview',
                               json={'activity_ids':[r['activity_id'] for r in records]}).json()
        self.assertEqual(preview['errors'], [])
        item, creds = self.claim(self.direct_manual_run(preview).json()['items'][0])
        path = f'/agent/items/{item}/flash-sales'
        scan = self.ar('POST', f'{path}/scan', json={**creds, 'complete':True, 'scope':'selected',
                       'activities':[self.observation(r['external_id']) for r in records]}).json()
        self.assertEqual(scan['renewals'], [])
        self.assertEqual({r['id']:r['stage'] for r in scan['reviews']},
                         {safe:'pending', attempted:'pending', changed:'pending'})
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixFlashRenewal, safe).stage, 'cancelled')
            row = db.get(MatrixItem, old_item)
            row.result = {**row.result, 'attention_recovery':{str(changed):True}}
            db.commit()
        def review(rid):
            response = self.ar('POST', f'{path}/{rid}/review',
                               json={**creds, 'outcome':'not-executed', 'message':'原活动仍进行中'})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['renewal']
        self.assertEqual(review(attempted)['stage'], 'pending')
        self.assertIsNone(review(changed))
        resumed = review(safe)
        self.assertEqual((resumed['id'], resumed['item_id'], resumed['stage']), (safe, item, 'pending'))
        self.assertEqual(review(safe), resumed)

    def test_cancelled_renewal_restarts_from_platform_state_even_with_old_draft(self):
        old_item, (record,) = self.attention_setup(stage='pending')
        rid = record['id']
        info = self.request('GET', f'/hub-v5/run-items/{old_item}/attention', params={'renewal_id':rid}).json()
        self.assertEqual(self.attention_decide(old_item, info, 'end', rid).status_code, 200)
        with self.sessions() as db:
            row = db.get(MatrixFlashRenewal, rid)
            row.terminated, row.new_activity_id, row.evidence = True, 'old-draft', '上次核对'
            row.starts_at = s.utcnow()
            row.ends_at = row.starts_at + timedelta(hours=72)
            previous = db.get(MatrixItem, old_item)
            previous.result = {**previous.result, 'attention_recovery':{str(rid):True},
                'flash_sale':{**previous.result['flash_sale'], 'preparations':{str(rid):{'promotion_name':'旧配置'}}}}
            db.commit()
        result = self.dashboard(grouped=True, renewal='eligible')
        self.assertEqual(result['groups'][0]['eligible_ids'], [record['activity_id']])
        self.assertEqual(result['items'][0]['renewal'], 'cancelled')
        self.allow_manual_selection()
        preview = self.request('POST', '/hub-v5/flash-sales/preview', json={'activity_ids':[record['activity_id']]}).json()
        item, creds = self.claim(self.direct_manual_run(preview).json()['items'][0])
        path = f'/agent/items/{item}/flash-sales'
        scan = self.ar('POST', f'{path}/scan', json={**creds, 'complete':True, 'scope':'selected',
            'activities':[self.observation(record['external_id'], -1, 'expired')]}).json()
        check = scan['reviews'][0]
        self.assertEqual(check['stage'], 'pending')
        self.assertFalse(any(check[k] for k in ('terminated','new_activity_id','preparation','recovery_requires_match')))
        retry = self.ar('POST', f'{path}/{rid}/review', json={**creds, 'outcome':'not-executed',
            'message':'原活动已过期'}).json()['renewal']
        self.assertEqual((retry['id'], retry['item_id'], retry['stage']), (rid, item, 'pending'))
        self.assertFalse(any(retry[k] for k in ('terminated','new_activity_id','preparation','starts_at','ends_at','evidence')))
        with self.sessions() as db:
            old = db.get(MatrixItem, old_item).result['flash_sale']['transferred_results'][str(rid)]
            self.assertEqual((old['stage'], old['new_activity_id']), ('cancelled','old-draft'))
        preparation = {'promotion_name': '重新续期[HT-1]', 'type_detail': 9, 'promotion_limit_dimension': 4,
                       'flash_sale_products': [{'product_id': '100', 'flash_sale_price': '23.45'}]}
        self.assertEqual(self.step_flash(item, creds, rid, 'prepared', preparation=preparation).status_code, 200)
        start = s.utcnow() + timedelta(minutes=5)
        intent = self.step_flash(item, creds, rid, 'publish_intent', starts_at=s.instant(start).isoformat(),
                                 ends_at=s.instant(start + timedelta(hours=72)).isoformat())
        self.assertEqual(intent.status_code, 200, intent.text)
        failed = self.step_flash(item, creds, rid, 'failed', request_outcome='rejected', error='平台拒绝发布')
        self.assertEqual(failed.status_code, 200, failed.text)
        self.assertEqual(failed.json()['error'], '平台拒绝发布')

    def test_unstarted_flash_rows_can_cancel_or_continue_without_a_check(self):
        item, records = self.attention_setup(stage='pending', count=2)
        cancel_id, continue_id = (record['id'] for record in records)
        path = f'/hub-v5/run-items/{item}/attention'
        with self.sessions() as db:
            device = db.get(MatrixDevice, 1)
            device.capabilities = {k:v for k,v in device.capabilities.items() if k != 'attention.check'}
            db.commit()
        detail = self.request('GET', f'/hub-v5/run-items/{item}/flash-sales').json()
        self.assertEqual(detail['item_status'], 'awaiting_attention')
        self.assertTrue(all(row['unstarted'] for row in detail['items']))
        info = self.request('GET', path, params={'renewal_id':cancel_id}).json()
        self.assertEqual([a['action'] for a in info['actions']], ['continue', 'end'])
        self.assertFalse(info['check_available'])
        self.assertEqual(self.attention_decide(item, info, 'end', cancel_id).status_code, 200)
        self.assertEqual(self.attention_start(item, cancel_id)['actions'], [])
        info = self.request('GET', path, params={'renewal_id':continue_id}).json()
        response = self.attention_decide(item, info, 'continue', continue_id)
        self.assertEqual(response.status_code, 200, response.text)
        claim = self.ar('POST', f'/agent/items/{item}/claim', json={})
        self.assertEqual(claim.status_code, 200, claim.text)
        self.assertEqual(claim.json()['attention_renewals'], [])
        self.assertEqual(self.attention_decide(item, info, 'end', continue_id).status_code, 409)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixFlashRenewal, cancel_id).stage, 'cancelled')
            self.assertEqual(db.get(MatrixFlashRenewal, continue_id).stage, 'pending')
            self.assertEqual(db.query(MatrixAttentionCheck).count(), 0)

    def test_unstarted_flash_cancel_does_not_clear_another_unknown_result(self):
        item, records = self.attention_setup(stage='pending', count=2)
        pending_id, unknown_id = (record['id'] for record in records)
        with self.sessions() as db:
            db.get(MatrixFlashRenewal, unknown_id).stage = 'unknown'
            db.commit()
        info = self.attention_start(item, pending_id)
        self.assertIsNone(info['check_id'])
        self.assertEqual([a['action'] for a in info['actions']], ['end'])
        self.assertEqual(self.attention_decide(item, info, 'continue', pending_id).status_code, 409)
        self.assertEqual(self.attention_decide(item, info, 'end', pending_id).status_code, 200)
        with self.sessions() as db:
            self.assertEqual(db.get(MatrixFlashRenewal, unknown_id).stage, 'unknown')
            self.assertEqual(db.get(MatrixItem, item).status, 'awaiting_attention')

    def test_attention_stop_invalidates_check_report(self):
        item,records=self.attention_setup()
        info=self.attention_start(item,records[0]['id'])
        creds=self.attention_claim(info['check_id'])
        with self.sessions() as db:
            db.get(MatrixRun,db.get(MatrixItem,item).run_id).stop_requested=True
            db.commit()
        r=self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'unknown'})
        self.assertEqual(r.status_code,409)

    def attention_collection_setup(self, listing=False):
        run,_ = self.make_run(self.plan(listing=listing))
        item, creds = self.claim(run)
        self.bind(item,creds)
        self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed'})
        with self.sessions() as db:
            device=db.get(MatrixDevice,1)
            device.capabilities={**device.capabilities,'attention.check':['MY']}
            db.commit()
        return item,creds

    def test_attention_collection_check_does_not_queue_execution(self):
        item,_=self.attention_collection_setup()
        info=self.attention_start(item)
        creds=self.attention_claim(info['check_id'])
        report=self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'not-executed','local_collection':True,'message':'原设备有采集包'})
        self.assertEqual(report.status_code,200,report.text)
        with self.sessions() as db:self.assertNotEqual(db.get(MatrixItem,item).status,'queued')
        info=self.request('GET',f'/hub-v5/run-items/{item}/attention').json()
        self.assertEqual(self.attention_decide(item,info,'continue').status_code,200)
        with self.sessions() as db:self.assertTrue(db.get(MatrixItem,item).result['retransmit_only'])

    def test_attention_ordinary_unknown_cannot_claim_completed_without_receipt(self):
        item,_=self.attention_collection_setup()
        with self.sessions() as db:
            db.get(MatrixItem,item).submission='unknown'
            db.commit()
        info=self.attention_start(item)
        creds=self.attention_claim(info['check_id'])
        r=self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'completed'})
        self.assertEqual(r.status_code,409)
        r=self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'unknown','message':'无法匹配导入记录'})
        self.assertEqual(r.status_code,200,r.text)
        with self.sessions() as db:self.assertEqual(db.get(MatrixItem,item).status,'awaiting_attention')

    def test_attention_old_connector_does_not_offer_continue(self):
        item,records=self.attention_setup()
        rid=records[0]['id']
        with self.sessions() as db:
            db.get(MatrixDevice,1).capabilities={}
            db.commit()
        info=self.attention_start(item,rid)
        r=self.attention_decide(item,info,'not-executed',rid)
        self.assertEqual(r.status_code,200,r.text)
        self.assertNotIn('continue',[a['action'] for a in r.json()['actions']])
        self.assertIn('更新连接器',r.json()['check_unavailable_reason'])

    def test_attention_active_check_blocks_normal_device_claim(self):
        item,records=self.attention_setup()
        # 另一环境的任务可以先排队，但只读检查占用设备串行槽。
        envs=self.sync(1,[{'container_code':'env-1','name':'测试环境','site':'MY'},{'container_code':'env-2','name':'另一环境','site':'MY'}],version=int(__import__('time').time())+1)
        second=[e for e in envs if e!=self.env][0]
        run,_=self.make_run(ids=[second])
        info=self.attention_start(item,records[0]['id'])
        self.attention_claim(info['check_id'])
        r=self.ar('POST',f"/agent/items/{run['items'][0]['id']}/claim",json={})
        self.assertEqual(r.status_code,409)
        self.assertIn('只读检查',r.text)

    def test_attention_new_heartbeat_advertises_read_only_capability(self):
        import uuid
        r=self.ar('POST','/agent/heartbeat',json={'install_uuid':str(uuid.UUID(int=1)),'version':'5.4.7','hub_identity':'team-1','hub_connected':True,'capabilities':{'shop.collect':['MY'],'listing.catalog':['MY'],'attention.check':['MY']}})
        self.assertEqual(r.status_code,200,r.text)
        with self.sessions() as db:self.assertEqual(db.get(MatrixDevice,1).capabilities['attention.check'],['MY'])

    def attention_listing_setup(self):
        run,_=self.make_run(self.plan(listing=True))
        item,creds=self.claim(run)
        self.bind(item,creds)
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        with self.sessions() as db:
            self.finish_listing_fixture(db, item)
            db.get(MatrixDevice,1).capabilities={'shop.collect':['MY'],'listing.catalog':['MY'],'attention.check':['MY']}
            db.commit()
        self.ar('POST',f'/agent/items/{item}/listing-preparations',json=creds)
        self.assertEqual(self.ar('POST',f'/agent/items/{item}/submission',json=creds).status_code,200)
        self.ar('POST',f'/agent/items/{item}/report',json={**creds,'status':'failed','message':'回执丢失'})
        return item

    def test_attention_listing_can_confirm_before_or_during_an_environment_check(self):
        for state in ('idle', 'queued', 'running'):
            with self.subTest(state=state):
                item = self.attention_listing_setup()
                path = f'/hub-v5/run-items/{item}/attention'
                check_id = self.attention_start(item)['check_id'] if state != 'idle' else None
                creds = self.attention_claim(check_id) if state == 'running' else None
                response = self.request('GET', path)
                self.assertEqual(response.status_code, 200, response.text)
                info = response.json()
                self.assertEqual(info['state'], state)
                self.assertEqual(info['check_id'], check_id)
                self.assertEqual([action['action'] for action in info['manual_actions']], ['completed', 'not-executed'])

                done = self.attention_decide(item, info, 'completed')
                self.assertEqual(done.status_code, 200, done.text)
                self.assertIsNone(done.json()['check_id'])
                if state == 'queued':
                    queue = self.ar('GET', '/agent/attention-checks')
                    self.assertEqual(queue.json()['items'], [])
                elif state == 'running':
                    late = self.ar('POST', f'/agent/attention-checks/{check_id}/report', json={
                        **creds, 'outcome': 'unknown', 'file_sha256': 'a'*64,
                        'listing_receipt': {'accepted': [0], 'rejected': [], 'receipt': '迟到的部分回执'},
                    })
                    self.assertEqual(late.status_code, 409, late.text)
                with self.sessions() as db:
                    row = db.get(MatrixItem, item)
                    self.assertEqual(row.submission, 'confirmed')
                    self.assertEqual(row.result['attention_decisions']['item']['source'], 'manual')
                    checks = db.query(MatrixAttentionCheck).filter_by(item_id=item).all()
                    self.assertEqual([check.status for check in checks], ['expired'] if check_id else [])

    def test_attention_listing_restores_only_receipt_for_original_file(self):
        item=self.attention_listing_setup()
        info=self.attention_start(item)
        creds=self.attention_claim(info['check_id'])
        body={**creds,'outcome':'unknown','listing_receipt':{'accepted':list(range(10)),'rejected':[],'receipt':'本机已持久化的导入回执'},'file_sha256':'b'*64}
        path=f"/agent/attention-checks/{info['check_id']}/report"
        self.assertEqual(self.ar('POST',path,json=body).status_code,409)
        body['file_sha256']='a'*64
        self.assertEqual(self.ar('POST',path,json={**body,'listing_attempt_id':999}).status_code,409)
        r=self.ar('POST',path,json=body)
        self.assertEqual(r.status_code,200,r.text)
        with self.sessions() as db:self.assertEqual(db.get(MatrixItem,item).submission,'confirmed')
        info=self.request('GET',f'/hub-v5/run-items/{item}/attention').json()
        self.assertIn('continue',[a['action'] for a in info['actions']])

    def test_attention_partial_listing_forbids_whole_file_replay(self):
        item=self.attention_listing_setup()
        info=self.attention_start(item)
        creds=self.attention_claim(info['check_id'])
        r=self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'unknown','listing_receipt':{'accepted':[0],'rejected':[],'receipt':'部分回执'},'file_sha256':'a'*64})
        self.assertEqual(r.status_code,200,r.text)
        info=self.request('GET',f'/hub-v5/run-items/{item}/attention').json()
        self.assertNotIn('continue',[a['action'] for a in info['actions']])
        self.assertNotIn('not-executed',[a['action'] for a in info['manual_actions']])
        self.assertEqual(self.attention_decide(item,info,'completed').status_code,200)
        with self.sessions() as db:self.assertEqual(db.get(MatrixItem,item).result['attention_decisions']['item']['source'],'manual')

    def test_attention_listing_retry_uses_only_the_new_submission_receipt(self):
        item = self.attention_listing_setup()
        info = self.attention_start(item)
        creds = self.attention_claim(info['check_id'])
        response = self.ar('POST', f"/agent/attention-checks/{info['check_id']}/report", json={
            **creds, 'outcome': 'unknown', 'file_sha256': 'a' * 64,
            'listing_receipt': {'accepted': [], 'rejected': [0], 'receipt': '第一轮部分回执'},
        })
        self.assertEqual(response.status_code, 200, response.text)
        path = f'/hub-v5/run-items/{item}/attention'
        response = self.attention_decide(item, self.request('GET', path).json(), 'not-executed')
        self.assertEqual(response.status_code, 200, response.text)
        response = self.attention_decide(item, response.json(), 'continue')
        self.assertEqual(response.status_code, 200, response.text)
        with self.sessions() as db:
            row = db.get(MatrixItem, item)
            run_id = row.run_id
            self.assertNotIn('listing', row.result)
        _, creds = self.claim(self.request('GET', f'/hub-v5/runs/{run_id}').json())
        self.bind(item, creds)
        agent_path = f'/agent/items/{item}'
        response = self.ar('POST', agent_path + '/listing-preparations', json=creds)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['sha256'], 'a' * 64)
        response = self.ar('POST', agent_path + '/submission', json=creds)
        self.assertEqual(response.status_code, 200, response.text)
        response = self.ar('POST', agent_path + '/listing-result', json={
            **creds, 'accepted': list(range(10)), 'rejected': [], 'receipt': '第二轮全部接受',
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {'status': 'confirmed', 'partial': False})

    def test_attention_manual_flash_link_fills_only_unique_match(self):
        from app.hub_v5 import flash_sales as flash
        from app.hub_v5.schemas import FlashObservation
        item,records=self.attention_setup()
        rid=records[0]['id']
        with self.sessions() as db:
            db.get(MatrixDevice,1).capabilities={}
            row=db.get(MatrixItem,item)
            row.result={**row.result,'flash_sale':{**row.result['flash_sale'],'preparations':{str(rid):{'promotion_name':f'活动[HT-R{rid}]'}}}}
            db.commit()
        info=self.attention_start(item,rid)
        self.assertEqual(self.attention_decide(item,info,'completed',rid).status_code,200)
        start=s.utcnow()
        observation=FlashObservation(external_id='new-linked',name=f'活动[HT-R{rid}]',activity_type='商家秒杀活动',status='scheduled',starts_at=start.isoformat()+'Z',ends_at=(start+timedelta(hours=72)).isoformat()+'Z')
        with self.sessions() as db:
            flash.reconcile_manual_links(db,db.get(MatrixItem,item),[observation,observation])
            self.assertIsNone(db.get(MatrixFlashRenewal,rid).new_activity_id)
            flash.reconcile_manual_links(db,db.get(MatrixItem,item),[observation])
            db.commit()
            self.assertEqual(db.get(MatrixFlashRenewal,rid).new_activity_id,'new-linked')
            self.assertEqual(db.get(MatrixItem,item).result['attention_decisions'][str(rid)]['source'],'manual')

    def test_attention_manual_flash_link_requires_saved_times_for_numbered_name(self):
        from app.hub_v5 import flash_sales as flash
        from app.hub_v5.schemas import FlashObservation
        item,records=self.attention_setup()
        rid=records[0]['id']
        name='活动[HT-1]'
        start=s.utcnow()
        end=start+timedelta(hours=72)
        with self.sessions() as db:
            db.get(MatrixDevice,1).capabilities={}
            row=db.get(MatrixItem,item)
            row.result={**row.result,'flash_sale':{**row.result['flash_sale'],'preparations':{str(rid):{'promotion_name':name}}}}
            renewal=db.get(MatrixFlashRenewal,rid)
            renewal.starts_at,renewal.ends_at=start,end
            db.commit()
        self.assertEqual(self.attention_decide(item,self.attention_start(item,rid),'completed',rid).status_code,200)
        def observed(identity,offset):
            return FlashObservation(external_id=identity,name=name,activity_type='商家秒杀活动',status='scheduled',
                starts_at=(start+offset).isoformat()+'Z',ends_at=(end+offset).isoformat()+'Z')
        with self.sessions() as db:
            wrong=observed('wrong',timedelta(hours=1))
            flash.reconcile_manual_links(db,db.get(MatrixItem,item),[wrong])
            self.assertIsNone(db.get(MatrixFlashRenewal,rid).new_activity_id)
            flash.reconcile_manual_links(db,db.get(MatrixItem,item),[wrong,observed('new-linked',timedelta())])
            self.assertEqual(db.get(MatrixFlashRenewal,rid).new_activity_id,'new-linked')

    def test_attention_resume_freezes_current_executor_again(self):
        item,records=self.attention_setup(stage='prepared')
        rid=records[0]['id']
        info=self.attention_start(item,rid)
        creds=self.attention_claim(info['check_id'])
        self.ar('POST',f"/agent/attention-checks/{info['check_id']}/report",json={**creds,'outcome':'not-executed'})
        info=self.request('GET',f'/hub-v5/run-items/{item}/attention',params={'renewal_id':rid}).json()
        self.assertEqual(self.attention_decide(item,info,'continue',rid).status_code,200)
        with self.sessions() as db:
            db.get(MatrixDevice,1).version='99.0.0'
            db.commit()
        r=self.ar('POST',f'/agent/items/{item}/claim',json={})
        self.assertEqual(r.status_code,409)
        self.assertIn('版本已变化',r.text)



def load_tests(loader, tests, pattern):
    import unittest
    return unittest.TestSuite(AttentionChecksTests(name) for name in loader.getTestCaseNames(AttentionChecksTests)
                              if name in AttentionChecksTests.__dict__)
