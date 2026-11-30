"""只读检查不发布、不终止；匹配歧义和人工恢复均保持保守边界。"""
import sys
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugins.flash_sales import inspect_renewal, ReadOnlyFlashPage, CREATE_PATH, TERMINATE_PATH, PageBlocked


class AttentionTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, stage='unknown'):
        now = datetime.now(timezone.utc)
        record = {'id':1,'stage':stage,'external_id':'old','name':'活动','terminated':False,
                  'preparation':{'promotion_name':'活动[HT-R1]'},'starts_at':now.isoformat(),'ends_at':(now+timedelta(hours=72)).isoformat()}
        ui = AsyncMock()
        ui.scan.return_value = []
        ui.lookup.return_value = {'status':'ongoing'}
        ui.verify.return_value = '已核验活动、商品及时间'
        return record, ui

    async def test_unknown_empty_search_never_means_not_executed(self):
        record, ui = self.fixture()
        self.assertEqual((await inspect_renewal(ui, record))['outcome'],'unknown')
        ui.lookup.assert_not_awaited()
        ui.publish.assert_not_awaited()
        ui.terminate.assert_not_awaited()

    async def test_one_successor_auto_fills_id_and_verifies_products(self):
        record, ui = self.fixture()
        ui.scan.return_value = [{'external_id':'new','name':'活动[HT-R1]'}]
        result = await inspect_renewal(ui, record)
        self.assertEqual(result['outcome'],'completed')
        self.assertEqual(result['new_activity_id'],'new')
        ui.verify.assert_awaited_once()
        ui.publish.assert_not_awaited()
        ui.terminate.assert_not_awaited()

    async def test_multiple_matches_cannot_complete(self):
        record, ui = self.fixture()
        ui.scan.return_value = [{'external_id':str(i),'name':'活动[HT-R1]'} for i in (2,3)]
        self.assertEqual((await inspect_renewal(ui, record))['outcome'],'unknown')
        ui.verify.assert_not_awaited()

    async def test_numbered_successor_needs_name_and_saved_window(self):
        record, ui = self.fixture()
        name = '活动[HT-1]'
        record['preparation']['promotion_name'] = name
        ui.scan.return_value = [{'external_id': 'unrelated', 'name': name,
                                 'starts_at': '2026-01-01T00:00:00Z', 'ends_at': '2026-01-04T00:00:00Z'}]
        self.assertEqual((await inspect_renewal(ui, record))['outcome'], 'unknown')
        ui.verify.assert_not_awaited()
        ui.scan.return_value.append({'external_id': 'new', 'name': name,
                                     'starts_at': record['starts_at'], 'ends_at': record['ends_at']})
        self.assertEqual((await inspect_renewal(ui, record))['new_activity_id'], 'new')
        ui.verify.assert_awaited_once()

    async def test_known_safe_stage_checks_original_platform_status(self):
        record, ui = self.fixture('prepared')
        ui.lookup.return_value = {'status':'terminated'}
        self.assertEqual((await inspect_renewal(ui, record))['outcome'],'terminated')
        ui.lookup.assert_awaited_once_with('old','活动')

    async def test_manually_ended_activity_can_already_be_expired(self):
        record, ui = self.fixture('terminated')
        record['terminated'] = True
        ui.lookup.return_value = {'status':'expired'}
        self.assertEqual((await inspect_renewal(ui, record))['outcome'],'terminated')
        ui.terminate.assert_not_awaited()

    async def test_missing_legacy_marker_stays_unknown_after_manual_stage_choice(self):
        record, ui = self.fixture('pending')
        record['preparation'] = None
        record['recovery_requires_match'] = True
        self.assertEqual((await inspect_renewal(ui, record))['outcome'],'unknown')
        ui.publish.assert_not_awaited()
        ui.terminate.assert_not_awaited()

    async def test_read_only_adapter_rejects_write_endpoints(self):
        ui = ReadOnlyFlashPage(AsyncMock(), AsyncMock())
        for path in (CREATE_PATH, TERMINATE_PATH):
            with self.assertRaises(PageBlocked):await ui.api_request({},path,mutation=True)
            with self.assertRaises(PageBlocked):await ui.api_request({},path,mutation=False)


class AttentionRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_check_uses_own_lease_without_requeueing_original_item(self):
        import tempfile
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        with tempfile.TemporaryDirectory() as directory:
            client = SimpleNamespace(request=AsyncMock(return_value={'items':[{'id':9}]}), post=AsyncMock())
            claim = {'id':9,'claim_token':'c'*32,'fencing':3,'item':{'id':4,'submission':'unknown'},'renewal':None}
            client.post.side_effect = [claim, {'status':'completed'}]
            host = SimpleNamespace(config={},state={},client=client,current_claim=None)
            runtime = MatrixRuntime(host,directory,lambda c:None,AsyncMock())
            self.assertTrue(await runtime.run_attention())
            self.assertIsNone(runtime.attention_claim)
            self.assertIsNone(runtime.claim)
            paths=[call.args[0] for call in client.post.await_args_list]
            self.assertEqual(paths,['/hub-v5/agent/attention-checks/9/claim','/hub-v5/agent/attention-checks/9/report'])
            self.assertEqual(client.post.await_args_list[-1].kwargs['json']['outcome'],'unknown')
            runtime.upload.assert_not_awaited()

    async def test_existing_local_receipt_is_bound_to_original_file_digest(self):
        import tempfile,json
        from types import SimpleNamespace
        from matrix_runtime import MatrixRuntime
        with tempfile.TemporaryDirectory() as directory:
            journal=Path(directory)/'journal';journal.mkdir()
            (journal/'4.json').write_text(json.dumps({'file_sha256':'f'*64,'listing_receipt':{'accepted':[0],'rejected':[],'receipt':'原平台回执'},'collection':{'products':[]}}))
            client=SimpleNamespace(request=AsyncMock(return_value={'items':[{'id':9}]}),post=AsyncMock())
            client.post.side_effect=[{'id':9,'claim_token':'c'*32,'fencing':3,'item':{'id':4,'submission':'unknown'},'renewal':None},{}]
            runtime=MatrixRuntime(SimpleNamespace(config={},state={},client=client,current_claim=None),directory,lambda c:None,AsyncMock())
            await runtime.run_attention()
            report=client.post.await_args_list[-1].kwargs['json']
            self.assertEqual(report['file_sha256'],'f'*64)
            self.assertEqual(report['listing_receipt']['accepted'],[0])
            self.assertTrue(report['local_collection'])
