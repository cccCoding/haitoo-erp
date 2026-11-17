"""登录流程隔离回归，不访问真实平台或读取真实凭据。"""
import asyncio
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seller_login import SellerLogin
from hubstudio import HubAccount, HubAccountError
from plugins import tiktok


class LoginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.page = MagicMock()
        self.page.bring_to_front = AsyncMock()
        self.page.url = 'https://seller.tiktokshopglobalselling.com/account/login'
        self.challenge = False
        self.page.get_by_text.return_value.all = AsyncMock(return_value=[])
        def locator(selector):
            count = self.challenge if 'captcha' in selector else 'login' in self.page.url
            return SimpleNamespace(count=AsyncMock(return_value=int(count)))
        self.page.locator.side_effect = locator
        self.hub = SimpleNamespace(bound_account=AsyncMock(return_value=HubAccount('shop@example.com', 'private-password', None, self.page.url)))
        self.attempt = AsyncMock(return_value=True)
        self.session = SellerLogin(self.hub, 'env-7', self.attempt)
        self.progress = AsyncMock()
        self.stop = AsyncMock()

    def complete(self):
        self.challenge = False
        self.page.url = tiktok.profile('MY')['url']

    async def test_existing_session_never_reads_credentials(self):
        self.complete()
        self.assertFalse(await self.session.wait(self.page, self.stop, self.progress))
        self.hub.bound_account.assert_not_awaited()

    async def test_submitted_login_waits_for_manual_email_code_and_continues(self):
        steps = iter(['challenge', 'complete'])
        async def advance(_):
            if next(steps) == 'challenge':self.challenge = True
            else:self.complete()
        with patch('seller_login.asyncio.sleep', side_effect=advance):
            self.assertTrue(await self.session.wait(self.page, self.stop, self.progress))
        self.attempt.assert_awaited_once()
        self.hub.bound_account.assert_awaited_once_with('env-7')
        stages = [call.args[0] for call in self.progress.await_args_list]
        self.assertEqual(stages, ['auto_login', 'login_submitted', 'waiting_verification'])
        self.assertIn('人工完成', self.progress.await_args.args[1])
        self.assertNotIn('private-password', str(self.progress.mock_calls))

    async def test_missing_password_and_account_read_failure_fall_back_to_manual(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                self.setUp()
                if failure:self.hub.bound_account.side_effect = RuntimeError('private-password')
                else:self.hub.bound_account.return_value.password = None
                async def advance(_):self.complete()
                with patch('seller_login.asyncio.sleep', side_effect=advance):
                    await self.session.wait(self.page, self.stop, self.progress)
                self.attempt.assert_not_awaited()
                self.assertEqual(self.progress.await_args.args[0], 'waiting_login')
                self.assertNotIn('private-password', str(self.progress.mock_calls))

    async def test_binding_validation_failure_preserves_fixed_reason(self):
        self.hub.bound_account.side_effect = HubAccountError('无法唯一匹配环境绑定的平台账号，未使用凭据')
        async def advance(_):self.complete()
        with patch('seller_login.asyncio.sleep', side_effect=advance):
            await self.session.wait(self.page, self.stop, self.progress)
        self.assertIn('无法唯一匹配', self.progress.await_args.args[1])
        self.attempt.assert_not_awaited()

    async def test_failed_login_is_not_retried(self):
        self.attempt.return_value = False
        ticks = 0
        async def advance(_):
            nonlocal ticks
            ticks += 1
            if ticks == 3:self.complete()
        with patch('seller_login.asyncio.sleep', side_effect=advance):
            await self.session.wait(self.page, self.stop, self.progress)
        self.attempt.assert_awaited_once()
        self.assertEqual(self.progress.await_count, 2)

    async def test_manual_verification_before_login_does_not_fill_credentials(self):
        self.challenge = True
        async def advance(_):self.complete()
        with patch('seller_login.asyncio.sleep', side_effect=advance):
            await self.session.wait(self.page, self.stop, self.progress)
        self.hub.bound_account.assert_not_awaited()
        self.assertEqual(self.progress.await_args.args[0], 'waiting_verification')

    async def test_unknown_host_never_receives_credentials(self):
        self.page.url = 'https://example.com/login'
        with self.assertRaisesRegex(RuntimeError, '卖家网站'):
            await self.session.wait(self.page, self.stop, self.progress)
        self.hub.bound_account.assert_not_awaited()

    async def test_timeout_and_cancellation_stop_waiting(self):
        with patch('seller_login.time.monotonic', side_effect=[0, 601]):
            with self.assertRaisesRegex(RuntimeError, '超时'):
                await self.session.wait(self.page, self.stop, self.progress)
        self.stop.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.session.wait(self.page, self.stop, self.progress)
        self.hub.bound_account.assert_not_awaited()

    async def test_product_entry_returns_from_login_home_and_checks_business_control(self):
        self.page.goto = AsyncMock()
        self.page.get_by_role.return_value.wait_for = AsyncMock()
        session = SimpleNamespace(wait=AsyncMock(return_value=False))
        # 第一次打开商品入口被登录重定向到首页，第二次才进入商品页。
        calls = 0
        async def navigate(url, **_):
            nonlocal calls
            calls += 1
            self.page.url = 'https://seller.tiktokshopglobalselling.com/' if calls == 1 else url
        self.page.goto.side_effect = navigate
        await tiktok.open_environment(self.page, 'MY', self.stop, self.progress, login_session=session)
        self.assertEqual(self.page.goto.await_count, 2)
        self.page.get_by_role.return_value.wait_for.assert_awaited_once()
