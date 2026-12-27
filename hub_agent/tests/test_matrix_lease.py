"""模拟网络波动及服务器拒绝，不连接真实设备。"""
import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from connector import ERPRequestError
from matrix_runtime import MatrixRuntime


class LeaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.item = {'id': 750, 'result': {'retransmit_only': True}, 'submission': 'not_started'}
        self.claim = {'item': self.item, 'claim_token': 'test', 'fencing': 1,
                      'lease_seconds': 90, 'tasks': ['shop.collect']}
        self.client = SimpleNamespace(request=AsyncMock(return_value={'items': [self.item]}),
                                      post=AsyncMock())
        host = SimpleNamespace(client=self.client, config={}, state={}, synced_monotonic=time.monotonic())
        self.runtime = MatrixRuntime(host, directory.name, lambda _: None, None)
        self.runtime.enabled = True
        self.runtime.run_attention = AsyncMock(return_value=False)

    async def test_refresh_after_renewal(self):
        self.runtime.progress = AsyncMock()
        self.runtime.check_stop = AsyncMock()
        ui = SimpleNamespace(scan=AsyncMock(return_value=[{'external_id':'new'}]))
        rpc = AsyncMock()
        await self.runtime.refresh_after_renewal(ui, rpc)
        ui.scan.assert_awaited_once_with()
        rpc.assert_awaited_once_with('refresh', {'complete':True,'scope':'all','activities':ui.scan.return_value})
        rpc.reset_mock()
        ui.scan.side_effect = RuntimeError('分页不完整')
        await self.runtime.refresh_after_renewal(ui, rpc)
        rpc.assert_not_awaited()
        self.assertIn('手动同步', self.runtime.progress.await_args.args[1])
        ui.scan.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.runtime.refresh_after_renewal(ui, rpc)

    async def test_retry_blocks_business_until_renewed_then_stops_after_report(self):
        runtime = self.runtime
        self.client.post.side_effect = [self.claim, httpx.ReadTimeout('timeout'), ERPRequestError(503, 'busy'),
                                        {'stop_requested': False, 'lease_seconds': 89}, {}]
        blocked = asyncio.Event()
        resumed = asyncio.Event()
        delays = []
        sleep = asyncio.sleep

        async def tick(delay):
            delays.append(delay)
            if delay == 5:
                blocked.set()
                await sleep(0)
                self.assertFalse(resumed.is_set())
            if len(delays) > 3:
                await resumed.wait()
                await sleep(0)

        async def business():
            await blocked.wait()
            await runtime.check_stop()
            resumed.set()
            await runtime._report({'status': 'succeeded'})

        runtime.execute = business
        with patch('matrix_runtime.asyncio.sleep', tick):
            await asyncio.wait_for(runtime.run_next(), 2)
        self.assertEqual(delays[:3], [15, 5, 5])
        self.assertTrue(resumed.is_set())
        self.assertFalse(runtime.lost_lease)
        self.assertEqual([c.args[0].split('/')[-1] for c in self.client.post.await_args_list],
                         ['claim', 'renew', 'renew', 'renew', 'report'])

    async def test_revoked_lease_interrupts_blocked_browser(self):
        for status in (401, 403, 409):
            self.client.post.reset_mock()
            self.client.post.side_effect = [self.claim, ERPRequestError(status, '拒绝')]
            self.runtime.execute = asyncio.Event().wait
            with patch('matrix_runtime.asyncio.sleep', AsyncMock()):
                await asyncio.wait_for(self.runtime.run_next(), 2)
            self.assertTrue(self.runtime.lost_lease)
            self.assertEqual(self.client.post.await_count, 2)
            self.assertIsNone(self.runtime.claim)

    async def test_expiry_after_timeout_no_new_request(self):
        self.client.post.side_effect = [self.claim, httpx.ConnectError('offline')]
        self.runtime.execute = asyncio.Event().wait

        async def tick(delay):
            if delay == 5:
                self.runtime._wall_deadline = 0

        with patch('matrix_runtime.asyncio.sleep', tick):
            await asyncio.wait_for(self.runtime.run_next(), 2)
        self.assertTrue(self.runtime.lost_lease)
        self.assertEqual(self.client.post.await_count, 2)

    async def test_report_retries_original_failure(self):
        self.client.post.side_effect = [self.claim, httpx.ReadTimeout('timeout'), {}]
        with patch('matrix_runtime.asyncio.sleep', AsyncMock()):
            await self.runtime.run_next()
        first, second = self.client.post.await_args_list[1:]
        self.assertEqual(first, second)
        self.assertTrue(first.args[0].endswith('/report'))
        self.assertEqual(first.kwargs['json']['status'], 'failed')
        self.assertIn('本机没有固定采集包', first.kwargs['json']['message'])

    async def test_success_response_lost_never_replaced_with_failure(self):
        self.runtime.claim = self.claim
        self.runtime.upload_collection = AsyncMock(return_value=None)
        journal = self.runtime.journal()
        journal.parent.mkdir()
        journal.write_text('{"collection":{"products":[]}}')
        self.client.post.side_effect = [httpx.ReadTimeout('lost'), ERPRequestError(409, '已结束')]
        with patch('matrix_runtime.asyncio.sleep', AsyncMock()):
            await self.runtime.execute()
        self.assertEqual([c.kwargs['json']['status'] for c in self.client.post.await_args_list],
                         ['succeeded', 'succeeded'])

    async def test_heartbeat_does_not_renew_active_item(self):
        self.runtime.claim = self.claim
        self.client.post.return_value = {'enabled': True, 'paused': False}
        await self.runtime.heartbeat(process_commands=False)
        self.client.post.assert_awaited_once()
        self.assertTrue(self.client.post.await_args.args[0].endswith('/heartbeat'))

    async def test_device_identity_conflict_stops_task_but_timeout_does_not(self):
        self.runtime.claim = self.claim
        self.client.post.side_effect = [httpx.ReadTimeout('offline'), ERPRequestError(409, '身份冲突')]
        with self.assertRaises(httpx.ReadTimeout):
            await self.runtime.heartbeat(process_commands=False)
        self.assertFalse(self.runtime.lost_lease)
        with self.assertRaises(ERPRequestError):
            await self.runtime.heartbeat(process_commands=False)
        self.assertTrue(self.runtime.lost_lease)

    async def test_report_retry_stops_at_expiry(self):
        self.runtime.claim = self.claim
        self.client.post.side_effect = httpx.ReadTimeout('offline')

        async def expire(delay):
            self.runtime._deadline = 0

        with patch('matrix_runtime.asyncio.sleep', expire):
            await self.runtime._report({'status': 'failed'})
        self.assertTrue(self.runtime.lost_lease)
        self.client.post.assert_awaited_once()
