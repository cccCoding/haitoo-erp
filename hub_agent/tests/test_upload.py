import asyncio
import importlib
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hubstudio import HubstudioClient, HubAccount


class HubstudioClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_failure_keeps_code_and_message_without_response_secrets(self):
        response = {"code": 1001, "msg": "已达到可打开环境数量上限 password='hidden password' otpSecret=hidden-otp https://local.test/?token=hidden-query",
                    "data": {"accountPassword": "hidden-data"}}
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=response))
        http = httpx.AsyncClient(transport=transport)
        with patch('hubstudio.httpx.AsyncClient', return_value=http):
            with self.assertRaises(RuntimeError) as caught:
                await HubstudioClient('http://127.0.0.1:6873').start('env-4')
        detail = str(caught.exception)
        self.assertIn('/api/v1/browser/start', detail)
        self.assertIn('code=1001', detail)
        self.assertIn('已达到可打开环境数量上限', detail)
        self.assertNotIn('hidden', detail)

    async def test_start_failure_keeps_nested_status_code_and_message(self):
        client = HubstudioClient('local')
        client.post = AsyncMock(return_value={'statusCode': '2002', 'message': '环境启动失败'})
        with self.assertRaisesRegex(RuntimeError, 'statusCode=2002.*环境启动失败'):
            await client.start('env-4')

    async def test_invalid_debugging_port_names_the_bad_response_field(self):
        client = HubstudioClient('local')
        client.post = AsyncMock(return_value={'debuggingPort': 'not-a-port'})
        with self.assertRaisesRegex(RuntimeError, 'browser/start.*debuggingPort.*整数'):
            await client.start('env-4')

    async def test_invalid_api_response_has_explicit_error(self):
        for payload in ([], {'code': 0, 'data': None}):
            transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
            http = httpx.AsyncClient(transport=transport)
            with patch('hubstudio.httpx.AsyncClient', return_value=http):
                with self.assertRaisesRegex(RuntimeError, '/api/v1/browser/start.*响应'):
                    await HubstudioClient('http://127.0.0.1:6873').start('env-4')

    async def test_environment_snapshot_shows_accounts_without_credentials(self):
        client = HubstudioClient("local")
        client.post = AsyncMock(return_value={"list": [{"containerCode": 10, "accounts": [
            {"accountName": "shop@example.com", "accountPassword": "private", "otpSecret": "private-otp"},
            {"accountName": "shop@example.com"}, {"accountName": ""}]}], "total": 1})
        result = await client.environments()
        self.assertEqual(result[0]["account_names"], ["shop@example.com"])
        self.assertNotIn("private", json.dumps(result))
    async def test_bound_account_is_exactly_matched_and_secrets_are_not_in_repr(self):
        client = HubstudioClient("http://127.0.0.1:6873")
        client.post = AsyncMock(side_effect=[
            {"list": [{"containerCode": 10, "accounts": [{"name": "Shop", "accountName": "shop@example.com"}]}]},
            {"list": [{"name": "Shop", "accountName": "shop@example.com", "accountPassword": "private-password", "otpSecret": "private-otp", "domainName": "https://seller-my.tiktok.com/"}], "total": 1}])
        account = await client.bound_account("10")
        self.assertEqual(account.password, "private-password")
        self.assertEqual(account.login_url, "https://seller-my.tiktok.com/")
        self.assertNotIn("private", repr(account))
        self.assertNotIn("shop@example.com", repr(account))
        self.assertEqual(client.post.await_args_list[0].args[1]["containerCodes"], ["10"])

    async def test_optional_account_name_accepts_null_missing_and_empty(self):
        for bound_name in (None, ''):
            for detail_name in (None, ''):
                with self.subTest(bound_name=bound_name, detail_name=detail_name):
                    client = HubstudioClient('local')
                    client.post = AsyncMock(side_effect=[
                        {'list': [{'containerCode': 10, 'accounts': [{'name': bound_name, 'accountName': 'shop@example.com'}]}]},
                        {'list': [{'name': detail_name, 'accountName': 'shop@example.com', 'accountPassword': 'private', 'siteName': 'TikTok', 'domainName': None}], 'total': 1}])
                    account = await client.bound_account('10')
                    self.assertEqual(account.password, 'private')
                    self.assertNotIn('name', client.post.await_args.args[1])

    async def test_unnamed_binding_still_rejects_ambiguous_or_named_accounts(self):
        record = {'name': None, 'accountName': 'shop@example.com', 'accountPassword': 'private', 'siteName': 'TikTok'}
        for records in ([record, dict(record)], [{**record, 'name': 'Other'}]):
            client = HubstudioClient('local')
            client.post = AsyncMock(side_effect=[
                {'list': [{'containerCode': 10, 'accounts': [{'accountName': 'shop@example.com'}]}]},
                {'list': records, 'total': len(records)}])
            with self.assertRaisesRegex(RuntimeError, '唯一匹配'):
                await client.bound_account('10')

    async def test_unbound_or_duplicate_or_foreign_accounts_are_rejected(self):
        for bound in ([], [{"name": "Shop", "accountName": "a"}, {"name": "Other", "accountName": "b"}]):
            client = HubstudioClient("local")
            client.post = AsyncMock(return_value={"list": [{"containerCode": 10, "accounts": bound}]})
            with self.assertRaisesRegex(RuntimeError, "唯一绑定"):
                await client.bound_account("10")
            self.assertEqual(client.post.await_count, 1)
        client = HubstudioClient("local")
        client.post = AsyncMock(side_effect=[
            {"list": [{"containerCode": 10, "accounts": [{"name": "Shop", "accountName": "a"}]}]},
            {"list": [{"name": "Shop", "accountName": "a", "accountPassword": "secret", "domainName": "https://seller-my.tiktok.com.evil.example/"}], "total": 1}])
        with self.assertRaisesRegex(RuntimeError, "卖家地址"):
            await client.bound_account("10")

    async def test_password_permission_missing_does_not_invent_credentials(self):
        client = HubstudioClient("local")
        client.post = AsyncMock(side_effect=[
            {"list": [{"containerCode": 10, "accounts": [{"name": "Shop", "accountName": "a"}]}]},
            {"list": [{"name": "Shop", "accountName": "a", "accountPassword": None, "domainName": "https://seller-my.tiktok.com/"}], "total": 1}])
        self.assertIsNone((await client.bound_account("10")).password)
    async def test_paginated_local_scope_and_secret_filter(self):
        client = HubstudioClient("http://127.0.0.1:6873")
        client.post = AsyncMock(side_effect=[{"list": [{"containerCode": i, "containerName": f"Env {i}", "tagName": "Group", "proxyPassword": "private", "lastCountry": "MY"} for i in range(200)], "total": 201}, {"list": [{"containerCode": 200, "containerName": "Last"}], "total": 201}])
        result = await client.environments()
        self.assertEqual(len(result), 201)
        self.assertEqual(client.post.await_args_list[1].args[1], {"current": 2, "size": 200})
        self.assertNotIn("proxyPassword", json.dumps(result))
        self.assertNotIn("MY", json.dumps(result))
        self.assertEqual(result[0]["metadata_fields"], {"group": "Group"})
        self.assertEqual(result[-1]["metadata_fields"], {})

    async def test_incomplete_duplicate_and_changing_snapshot_rejected(self):
        for pages in ([{"list": [], "total": 1}], [{"list": [{"containerCode": 1}, {"containerCode": 1}], "total": 2}], [{"list": [{"containerCode": 1}], "total": 2}, {"list": [{"containerCode": 2}], "total": 3}]):
            client = HubstudioClient("http://127.0.0.1:6873"); client.post = AsyncMock(side_effect=pages)
            with self.assertRaises(RuntimeError): await client.environments()

    async def test_start_uses_local_session_and_boolean_parameter(self):
        client = HubstudioClient("http://127.0.0.1:6873", {"app_secret": "not-sent"})
        client.post = AsyncMock(return_value={"statusCode": "0", "debuggingPort": "1234"})
        self.assertEqual(await client.start("env"), 1234)
        self.assertEqual(client.post.await_args.args[1], {"containerCode": "env", "shouldCloseTabsOnOpen": False})


class UploadTests(unittest.IsolatedAsyncioTestCase):
    async def test_erp_errors_include_endpoint_status_and_safe_public_reason(self):
        for response in (httpx.Response(409, json={'detail': '环境被占用 token=private', 'data': {'password': 'private'}}),
                         httpx.Response(502, text='<html>private proxy response</html>'),
                         httpx.Response(200, text='private invalid json'),
                         httpx.Response(422, json={'detail': [{'input': 'private', 'msg': 'bad'}]})):
            transport = httpx.MockTransport(lambda request: response)
            http = httpx.AsyncClient(transport=transport)
            with patch.object(self.agent.httpx, 'AsyncClient', return_value=http):
                with self.assertRaises(self.agent.ERPRequestError) as caught:
                    await self.agent.ERPClient('https://api.haitorok.com', 'private').post('/hub-v5/agent/heartbeat', json={})
            message = str(caught.exception)
            self.assertIn('/hub-v5/agent/heartbeat', message)
            self.assertIn(f'HTTP {response.status_code}', message)
            self.assertNotIn('private', message)
            if response.status_code == 409:self.assertIn('环境被占用', message)

    async def test_sync_network_failure_records_target_and_reason_in_state_and_log(self):
        runtime = self.agent.AgentRuntime({})
        runtime.client = MagicMock()
        error = httpx.ReadTimeout('', request=httpx.Request('GET', 'https://api.test/hub-v5/agent/config?token=private'))
        runtime.client.request = AsyncMock(side_effect=error)
        with patch.object(self.agent, 'logger') as log:
            await runtime.sync()
        self.assertIn('等待响应超时', runtime.state['sync_error'])
        self.assertIn('/hub-v5/agent/config', runtime.state['sync_error'])
        self.assertNotIn('private', str(log.mock_calls))
        self.assertIn('ReadTimeout', str(log.mock_calls))

    async def test_task_report_failure_preserves_original_and_delivery_errors(self):
        runtime = self.agent.AgentRuntime({})
        runtime.client = MagicMock()
        runtime.client.report = AsyncMock(side_effect=[{}, {}, {}, RuntimeError('ERP报告不可用 token=private')])
        claim = {'task': {'id': 12, 'export_filename': 'test.xlsx'}, 'claim_token': 'private', 'hubstudio': {'container_code': 'env'}}
        with patch.object(self.agent.HubstudioClient, 'bound_account', AsyncMock(side_effect=RuntimeError('未配置绑定账号'))), \
             patch.object(self.agent.HubstudioClient, 'start', AsyncMock(side_effect=RuntimeError('环境被员工使用'))), \
             patch.object(self.agent, 'logger') as log:
            await runtime.execute(claim)
        detail = str(log.mock_calls)
        self.assertIn('环境被员工使用', detail)
        self.assertIn('ERP报告不可用', detail)
        self.assertNotIn('private', detail)

    async def test_log_writer_uses_utf8_with_windows_default_encoding(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-c", "import locale; locale.getencoding = lambda: 'cp936'; "
                 "import haitoo_hub_agent as agent; agent.logger.info('商品导入成功'); "
                 "import logging; logging.shutdown()"],
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "HAITOO_AGENT_DATA_DIR": directory},
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("商品导入成功", (Path(directory) / "agent.log").read_text(encoding="utf-8"))

    async def test_abort_stops_execution_reports_attention_and_pauses_queue(self):
        for submitting in (False, True):
            with self.subTest(submitting=submitting):
                runtime = self.agent.AgentRuntime({})
                runtime.client = MagicMock(); runtime.client.report = AsyncMock(); runtime.client.download = AsyncMock()
                claim = {"task": {"id": 12, "export_filename": "test.xlsx"}, "claim_token": "token", "hubstudio": {"container_code": "env"}}
                runtime.current_claim = claim
                started = asyncio.Event()
                async def upload(port, path, before_import, *args):
                    if submitting:
                        await before_import()
                    started.set()
                    await asyncio.Event().wait()
                with patch.object(self.agent.HubstudioClient, "start", AsyncMock(return_value=1234)), \
                     patch.object(self.agent.HubstudioClient, "bound_account", AsyncMock(side_effect=RuntimeError("manual login"))), \
                     patch.object(self.agent, "upload_and_import", side_effect=upload):
                    runtime.execution = asyncio.create_task(runtime.execute(claim))
                    await started.wait()
                    await runtime.abort_task(12)
                    await runtime.abort_task(12)  # 重复请求不能二次打断中止报告。
                    with self.assertRaises(asyncio.CancelledError):
                        await runtime.execution
                self.assertTrue(runtime.state["paused"])
                reports = [call.args for call in runtime.client.report.await_args_list]
                self.assertEqual(reports[-1][2:4], ("awaiting_attention", "manually_aborted"))
                self.assertIn("结果未知" if submitting else "尚未进入导入阶段", reports[-1][4])
                self.assertFalse(any(call[2] == "completed" for call in reports))

    async def test_abort_rejects_tasks_not_running_on_this_computer(self):
        runtime = self.agent.AgentRuntime({})
        with self.assertRaises(self.agent.ERPRequestError):
            await runtime.abort_task(99)
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        (Path(cls.temp.name) / "test.xlsx").write_bytes(b"test workbook")
        os.environ["HAITOO_AGENT_DATA_DIR"] = cls.temp.name
        cls.agent = importlib.import_module("haitoo_hub_agent")

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("HAITOO_AGENT_DATA_DIR", None)
        import logging
        for handler in list(logging.getLogger().handlers):
            if getattr(handler, "baseFilename", "") == str(Path(cls.temp.name) / "agent.log"):
                logging.getLogger().removeHandler(handler); handler.close()
        cls.temp.cleanup()

    def setUp(self):
        self.real_verification = self.agent.has_upload_verification
        verification_patch = patch.object(self.agent, "has_upload_verification", AsyncMock(return_value=False))
        verification_patch.start(); self.addCleanup(verification_patch.stop)
        self.login_language_patch = patch.object(self.agent, "login_page_language", AsyncMock(return_value="zh"))
        self.login_language_patch.start(); self.addCleanup(self.login_language_patch.stop)

    def controls(self, count=1, success=True):
        language_patch = patch.object(self.agent, "ensure_simplified_chinese", AsyncMock())
        language_patch.start(); self.addCleanup(language_patch.stop)
        file_input = AsyncMock(); file_input.count.return_value = count; file_input.is_enabled.return_value = True
        submit = AsyncMock(); submit.count.return_value = 1; submit.is_enabled.return_value = True
        success_control = AsyncMock(); success_control.count.return_value = 0
        if not success:
            async def wait_success(**kwargs):
                if kwargs.get("timeout") == 60_000:
                    raise self.agent.PlaywrightTimeoutError("unknown result")
            success_control.wait_for.side_effect = wait_success
        login = AsyncMock(); login.count.return_value = 0
        errors = AsyncMock(); errors.count.return_value = 0
        page = MagicMock(); page.url = "https://seller.tiktokglobalshop.com/products/bulk-upload"; page.goto = AsyncMock(); page.locator.return_value = file_input
        chinese = AsyncMock(); chinese.count.return_value = 1; chinese.is_visible.return_value = True
        page.get_by_text.return_value = success_control
        page.get_by_text.side_effect = lambda text, **kwargs: chinese if isinstance(text, re.Pattern) and text.pattern == r"^\s*简体中文\s*$" else success_control
        alert = MagicMock(); alert.filter.return_value = errors
        import_button = AsyncMock(); import_button.count.return_value = 1; import_button.is_enabled.return_value = True
        missing_step = AsyncMock(); missing_step.count.return_value = 0
        page.import_button = import_button
        def role_control(role, **kwargs):
            if role == 'alert':return alert
            pattern = kwargs['name'].pattern
            if 'Step' in pattern:return missing_step
            if 'log' in pattern:return login
            if '导入' in pattern:return import_button
            return submit
        page.get_by_role.side_effect = role_control
        context = MagicMock(); context.new_page = AsyncMock(return_value=page)
        browser = MagicMock(); browser.contexts = [context]; browser.close = AsyncMock()
        playwright = MagicMock(); playwright.chromium.connect_over_cdp = AsyncMock(return_value=browser)
        manager = MagicMock(); manager.__aenter__ = AsyncMock(return_value=playwright); manager.__aexit__ = AsyncMock(return_value=False)
        return manager, submit, file_input, page

    async def test_verification_detection_uses_visible_container_or_prompt(self):
        page = MagicMock()
        container = AsyncMock(); page.locator.return_value = container
        prompt = MagicMock(); prompt.count = AsyncMock(return_value=1)
        prompt.nth.return_value.is_visible = AsyncMock(return_value=False)
        page.get_by_text.return_value = prompt
        container.count.return_value = 1
        self.assertTrue(await self.real_verification(page))
        container.count.return_value = 0
        self.assertFalse(await self.real_verification(page))
        prompt.nth.return_value.is_visible.return_value = True
        self.assertTrue(await self.real_verification(page))
        pattern = page.get_by_text.call_args.args[0]
        self.assertRegex('请完成下列验证后继续:', pattern)
        self.assertRegex('Drag the slider to complete the puzzle', pattern)

    async def test_verification_wait_can_be_cancelled(self):
        page = MagicMock(); page.bring_to_front = AsyncMock()
        stop = AsyncMock(side_effect=asyncio.CancelledError)
        with patch.object(self.agent, 'has_upload_verification', AsyncMock(return_value=True)):
            with self.assertRaises(asyncio.CancelledError):
                await self.agent.wait_upload_verification(page, stop)

    async def test_upload_uses_150_seconds_for_each_control(self):
        manager, _, _, _ = self.controls()
        with patch.object(self.agent, 'async_playwright', return_value=manager), patch.object(self.agent, 'wait_upload_control', AsyncMock()) as wait:
            await self.agent.upload_and_import(1234, Path(self.temp.name) / 'test.xlsx')
        self.assertEqual([call.args[2] for call in wait.await_args_list], [150_000] * 3)

    async def test_upload_verification_pauses_control_deadline_and_resumes(self):
        page = MagicMock(); page.bring_to_front = AsyncMock()
        control, report, stop = AsyncMock(), AsyncMock(), AsyncMock()
        clock = [0]
        async def sleep(_):clock[0] += 200
        with patch.object(self.agent, 'has_upload_verification', AsyncMock(side_effect=[True, True, False, False])), \
             patch.object(self.agent.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(self.agent.asyncio, 'sleep', side_effect=sleep), \
             patch.object(self.agent, 'check_import_data_error', AsyncMock()), \
             patch.object(self.agent, 'check_duplicate_upload', AsyncMock()):
            await self.agent.wait_upload_control(page, control, 150_000, stop, report)
        self.assertEqual(control.wait_for.await_args.kwargs['timeout'], 1000)
        self.assertEqual([call.args[0] for call in report.await_args_list], ['waiting_verification', 'upload_parsing'])
        page.bring_to_front.assert_awaited_once()
        self.assertGreater(stop.await_count, 1)

    async def test_upload_verification_timeout_never_waits_for_import_control(self):
        page = MagicMock(); page.bring_to_front = AsyncMock()
        control = AsyncMock(); clock = [0]
        async def sleep(_):clock[0] += 600
        with patch.object(self.agent, 'has_upload_verification', AsyncMock(return_value=True)), \
             patch.object(self.agent.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(self.agent.asyncio, 'sleep', side_effect=sleep):
            with self.assertRaisesRegex(RuntimeError, '安全验证超时'):
                await self.agent.wait_upload_control(page, control, 150_000)
        control.wait_for.assert_not_awaited()

    async def test_auto_login_uses_email_form_once_and_never_logs_secrets(self):
        page = MagicMock(); page.url = "https://seller.tiktokshopglobalselling.com/account/login"
        switch = AsyncMock(); switch.count.return_value = 1; switch.is_visible.return_value = True
        page.get_by_text.return_value = switch
        email, password, login = AsyncMock(), AsyncMock(), AsyncMock()
        for control in (email, password, login):
            control.count.return_value = 1; control.is_visible.return_value = True
        login.is_enabled.return_value = True
        page.locator.side_effect = [email, password]
        page.get_by_role.return_value = login
        account = HubAccount("shop@example.com", "private-password", None, "https://seller-my.tiktok.com/")
        with patch.object(self.agent, "logger") as logger:
            self.assertTrue(await self.agent.attempt_account_login(page, account))
        switch.click.assert_not_awaited()
        email.fill.assert_awaited_once_with(account.account_name)
        password.fill.assert_awaited_once_with(account.password)
        login.click.assert_awaited_once()
        self.assertNotIn(account.password, str(logger.mock_calls))

    async def test_phone_form_switches_to_email_before_filling_credentials(self):
        page = MagicMock(); page.url = "https://seller-my.tiktok.com/account/login"
        email, password, login, switch = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
        for control in (email, password, login, switch):
            control.count.return_value = 1; control.is_visible.return_value = True
        email.count.return_value = 0
        login.is_enabled.return_value = True
        page.locator.side_effect = [email, password]
        page.get_by_text.return_value = switch; page.get_by_role.return_value = login
        async def switch_email():
            email.fill.assert_not_awaited(); password.fill.assert_not_awaited()
            email.count.return_value = 1
        switch.click.side_effect = switch_email
        account = HubAccount("shop@example.com", "private-password", None, "https://seller-my.tiktok.com/")
        self.assertTrue(await self.agent.attempt_account_login(page, account))
        switch.click.assert_awaited_once()
        email.fill.assert_awaited_once_with(account.account_name)
        password.fill.assert_awaited_once_with(account.password)
        login.click.assert_awaited_once()

    async def test_phone_form_without_email_switch_never_fills_credentials(self):
        page = MagicMock(); page.url = "https://seller-my.tiktok.com/account/login"
        email, switch = AsyncMock(), AsyncMock()
        email.count.return_value = 0; switch.count.return_value = 0
        page.locator.return_value = email; page.get_by_text.return_value = switch
        account = HubAccount("shop@example.com", "private-password", None, "https://seller-my.tiktok.com/")
        self.assertFalse(await self.agent.attempt_account_login(page, account))
        email.fill.assert_not_awaited(); page.get_by_role.assert_not_called()

    async def test_login_page_language_reads_chinese_us_and_uk_without_clicking(self):
        self.login_language_patch.stop()
        for text, expected in (("简体中文", "zh"), ("US English", "en"), ("UK English", "en")):
            page = MagicMock(); language = AsyncMock()
            language.count.return_value = 1; language.is_visible.return_value = True
            language.inner_text.return_value = text; page.get_by_text.return_value = language
            self.assertEqual(await self.agent.login_page_language(page), expected)
            language.click.assert_not_awaited()
            self.assertRegex(text, page.get_by_text.call_args.args[0])

    async def test_english_login_uses_english_email_entry_without_changing_language(self):
        page = MagicMock(); page.url = "https://seller-my.tiktok.com/account/login"
        email, password, login, switch = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
        email.count.return_value = 0
        for control in (password, login, switch):
            control.count.return_value = 1; control.is_visible.return_value = True
        email.is_visible.return_value = True
        async def switched():
            email.count.return_value = 1
        switch.click.side_effect = switched
        page.locator.side_effect = [email, password]; page.get_by_role.return_value = login
        page.get_by_text.return_value = switch
        account = HubAccount("shop@example.com", "private-password", None, "https://seller-my.tiktok.com/")
        with patch.object(self.agent, "login_page_language", AsyncMock(return_value="en")), \
             patch.object(self.agent, "ensure_simplified_chinese", AsyncMock()) as change:
            self.assertTrue(await self.agent.attempt_account_login(page, account))
        self.assertRegex("Log in with email", page.get_by_text.call_args.args[0])
        switch.click.assert_awaited_once(); change.assert_not_awaited()

    async def test_upload_language_menu_switches_verifies_and_closes(self):
        page = MagicMock(); page.url = "https://seller-my.tiktok.com/product/batch/publish"
        language, option, chinese = AsyncMock(), AsyncMock(), AsyncMock()
        for control in (language, option, chinese):
            control.count.return_value = 1; control.is_visible.return_value = True
        language.inner_text.return_value = "US English"
        page.get_by_text.side_effect = [language, option, chinese]
        page.locator.return_value.wait_for = AsyncMock()
        events = []
        report = AsyncMock()
        async def opened(_, *args): events.append("open")
        async def closed(_): events.append("close")
        async def choose(): events.append("choose")
        option.click.side_effect = choose
        with patch.object(self.agent, "toggle_account_menu", side_effect=opened), \
             patch.object(self.agent, "close_account_menu", side_effect=closed), \
             patch.object(self.agent, "account_menu_visible", AsyncMock(return_value=False)), \
             patch.object(self.agent, "confirm_chinese_after_switch", AsyncMock(side_effect=opened)):
            await self.agent.ensure_simplified_chinese(page, report)
        self.assertEqual([call.args[0] for call in report.await_args_list], ["checking_language", "checking_language", "switching_language", "verifying_language", "language_ready", "closing_account_menu", "account_menu_closed"])
        self.assertEqual(events, ["open", "choose", "close", "open", "close"])
        language.click.assert_awaited_once()

    async def test_language_verification_reopens_menu_after_refresh(self):
        page = MagicMock(); chinese = AsyncMock()
        chinese.count.return_value = 0; page.get_by_text.return_value = chinese
        report = AsyncMock()
        with patch.object(self.agent, "unique_visible", AsyncMock(side_effect=[None, None, None, chinese])), \
             patch.object(self.agent, "account_menu_visible", AsyncMock(return_value=False)), \
             patch.object(self.agent, "toggle_account_menu", AsyncMock()) as toggle, \
             patch.object(self.agent.asyncio, "sleep", AsyncMock()):
            await self.agent.confirm_chinese_after_switch(page, report)
        self.assertEqual(toggle.await_count, 2)
        self.assertEqual(report.await_count, 2)

    async def test_language_verification_has_total_timeout(self):
        page = MagicMock(); chinese = AsyncMock(); chinese.count.return_value = 0
        page.get_by_text.return_value = chinese
        with patch.object(self.agent, "account_menu_visible", AsyncMock(return_value=True)):
            with self.assertRaises(self.agent.PlaywrightTimeoutError):
                await self.agent.confirm_chinese_after_switch(page, timeout=0.01)

    async def test_upload_language_chinese_still_opens_and_closes_account_menu(self):
        page = MagicMock(); page.url = "https://seller-my.tiktok.com/product/batch/publish"
        chinese = AsyncMock(); chinese.count.return_value = 1; chinese.is_visible.return_value = True
        chinese.inner_text.return_value = "简体中文"; page.get_by_text.return_value = chinese
        with patch.object(self.agent, "toggle_account_menu", AsyncMock()) as opened, \
             patch.object(self.agent, "close_account_menu", AsyncMock()) as closed, \
             patch.object(self.agent, "account_menu_visible", AsyncMock(return_value=False)):
            await self.agent.ensure_simplified_chinese(page)
        opened.assert_awaited_once(); closed.assert_awaited_once(); chinese.click.assert_not_awaited()

    async def test_language_failure_prevents_file_upload(self):
        manager, submit, file_input, page = self.controls()
        with patch.object(self.agent, "async_playwright", return_value=manager), \
             patch.object(self.agent, "ensure_simplified_chinese", AsyncMock(side_effect=RuntimeError("账号菜单语言未确认"))):
            with self.assertRaisesRegex(RuntimeError, "账号菜单语言未确认"):
                await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx")
        file_input.set_input_files.assert_not_awaited(); submit.click.assert_not_awaited()

    async def test_language_timeout_reports_exact_step_without_success(self):
        page = MagicMock(); page.url = "https://seller-my.tiktok.com/product/batch/publish"
        language = AsyncMock(); language.wait_for.side_effect = self.agent.PlaywrightTimeoutError("raw page data")
        page.get_by_text.return_value = language
        report = AsyncMock()
        with patch.object(self.agent, "account_menu_visible", AsyncMock(return_value=False)), \
             patch.object(self.agent, "toggle_account_menu", AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "读取账号菜单当前语言"):
                await self.agent.ensure_simplified_chinese(page, report)
        self.assertEqual(report.await_args.args[0], "language_failed")
        self.assertIn("尚未上传", report.await_args.args[1])
        self.assertNotIn("raw page data", report.await_args.args[1])
        self.assertNotIn("language_ready", [call.args[0] for call in report.await_args_list])

    async def test_runtime_persists_browser_progress_in_task_logs(self):
        runtime = self.agent.AgentRuntime({})
        runtime.client = MagicMock(); runtime.client.report = AsyncMock(); runtime.client.download = AsyncMock()
        claim = {"task": {"id": 12, "export_filename": "test.xlsx"}, "claim_token": "token", "hubstudio": {"container_code": "env"}}
        async def browser(port, path, before_import, login_required, upload_ready, account, on_progress):
            for stage in ("logged_in", "checking_language", "switching_language", "language_ready", "account_menu_closed"):
                await on_progress(stage, "测试阶段")
            await upload_ready()
            await on_progress("upload_parsing", "等待解析")
            await before_import()
        with patch.object(self.agent.HubstudioClient, "start", AsyncMock(return_value=1234)), \
             patch.object(self.agent.HubstudioClient, "bound_account", AsyncMock(side_effect=RuntimeError("manual login"))), \
             patch.object(self.agent, "upload_and_import", side_effect=browser):
            await runtime.execute(claim)
        stages = [call.args[3] for call in runtime.client.report.await_args_list]
        self.assertEqual(stages[-9:], ["logged_in", "checking_language", "switching_language", "language_ready", "account_menu_closed", "uploading", "upload_parsing", "importing", "imported"])

    async def test_account_menu_close_falls_back_to_account_toggle(self):
        page = MagicMock(); page.keyboard.press = AsyncMock()
        with patch.object(self.agent, "account_menu_visible", AsyncMock(return_value=True)), \
             patch.object(self.agent, "wait_account_menu_hidden", AsyncMock(side_effect=[self.agent.PlaywrightTimeoutError("still open"), None])) as wait, \
             patch.object(self.agent, "toggle_account_menu", AsyncMock()) as toggle:
            await self.agent.close_account_menu(page)
        page.keyboard.press.assert_awaited_once_with("Escape")
        toggle.assert_awaited_once_with(page)
        self.assertEqual(wait.await_count, 2)

    async def test_closed_account_menu_is_not_toggled_open_when_closing(self):
        page = MagicMock(); page.keyboard.press = AsyncMock()
        with patch.object(self.agent, "account_menu_visible", AsyncMock(return_value=False)), \
             patch.object(self.agent, "toggle_account_menu", AsyncMock()) as toggle:
            await self.agent.close_account_menu(page)
        toggle.assert_not_awaited(); page.keyboard.press.assert_not_awaited()

    async def test_account_menu_marker_accepts_logout_row_with_email(self):
        page = MagicMock()
        language = AsyncMock(); language.count.return_value = 0
        logout = AsyncMock(); logout.count.return_value = 1; logout.is_visible.return_value = True
        page.get_by_text.side_effect = [language, logout]
        self.assertTrue(await self.agent.account_menu_visible(page))
        self.assertRegex("退出登录 l***c@hotmail.com （主账号）", page.get_by_text.call_args.args[0])

    async def test_language_menu_is_closed_before_upload(self):
        manager, _, file_input, page = self.controls()
        checked = False
        async def check_language(_, callback=None):
            nonlocal checked
            file_input.set_input_files.assert_not_awaited()
            checked = True
        async def upload(_):
            self.assertTrue(checked)
        file_input.set_input_files.side_effect = upload
        with patch.object(self.agent, "async_playwright", return_value=manager), \
             patch.object(self.agent, "ensure_simplified_chinese", side_effect=check_language):
            await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx")
        file_input.set_input_files.assert_awaited_once()

    async def test_password_fill_errors_do_not_leak_credentials(self):
        page = MagicMock(); page.url = "https://seller.tiktokshopglobalselling.com/account/login"
        switch = AsyncMock(); switch.count.return_value = 0; page.get_by_text.return_value = switch
        email, password, login = AsyncMock(), AsyncMock(), AsyncMock()
        for control in (email, password, login):
            control.count.return_value = 1; control.is_visible.return_value = True
        password.fill.side_effect = self.agent.PlaywrightError("value private-password")
        page.locator.side_effect = [email, password]; page.get_by_role.return_value = login
        account = HubAccount("shop@example.com", "private-password", None, "https://seller-my.tiktok.com/")
        with patch.object(self.agent, "logger") as logger:
            self.assertFalse(await self.agent.attempt_account_login(page, account))
        self.assertNotIn(account.password, str(logger.mock_calls))
        login.click.assert_not_awaited()

    async def test_login_timeout_logs_step_and_type_without_raw_error(self):
        page = MagicMock(); page.url = "https://seller-my.tiktok.com/account/login"
        email = AsyncMock(); email.count.return_value = 1; email.is_visible.return_value = True
        email.wait_for.side_effect = self.agent.PlaywrightTimeoutError("private-password page content")
        page.locator.return_value = email
        account = HubAccount("shop@example.com", "private-password", None, "https://seller-my.tiktok.com/")
        with patch.object(self.agent, "logger") as logger:
            self.assertFalse(await self.agent.attempt_account_login(page, account))
        output = str(logger.mock_calls)
        self.assertIn("等待可见邮箱输入框", output)
        self.assertIn("TimeoutError", output)
        self.assertNotIn(account.password, output)
        self.assertNotIn("page content", output)
        email.fill.assert_not_awaited()

    async def test_hidden_login_button_is_ignored(self):
        page = MagicMock(); page.url = "https://seller-my.tiktok.com/account/login"
        email, password, hidden_login, visible_login = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
        for control in (email, password):
            control.count.return_value = 1; control.is_visible.return_value = True
        hidden_login.is_visible.return_value = False; visible_login.is_visible.return_value = True
        candidates = MagicMock(); candidates.count = AsyncMock(return_value=2)
        candidates.nth.side_effect = [hidden_login, visible_login]
        page.locator.side_effect = [email, password]; page.get_by_role.return_value = candidates
        account = HubAccount("shop@example.com", "private-password", None, "https://seller-my.tiktok.com/")
        self.assertTrue(await self.agent.attempt_account_login(page, account))
        hidden_login.click.assert_not_awaited(); visible_login.click.assert_awaited_once()
        pattern = page.get_by_role.call_args.kwargs["name"]
        self.assertRegex("登 录", pattern)

    async def test_auto_login_never_fills_foreign_origin_or_missing_password(self):
        page = MagicMock(); page.url = "https://other.example/login"
        account = HubAccount("shop@example.com", "private-password", None, "https://seller-my.tiktok.com/")
        self.assertFalse(await self.agent.attempt_account_login(page, account))
        page.locator.assert_not_called()
        account.password = None
        page.url = account.login_url
        self.assertFalse(await self.agent.attempt_account_login(page, account))
        page.locator.assert_not_called()

    async def test_explicit_success_and_regex(self):
        manager, submit, file_input, page = self.controls()
        before_import = AsyncMock()
        with patch.object(self.agent, "async_playwright", return_value=manager):
            await self.agent.upload_and_import(1234, (Path(self.temp.name) / "test.xlsx"), before_import)
        before_import.assert_awaited_once(); page.import_button.click.assert_awaited_once(); submit.click.assert_not_awaited(); file_input.set_input_files.assert_awaited_once()
        self.assertIsInstance(page.get_by_role.call_args_list[0].kwargs["name"], re.Pattern)

    async def test_matrix_upload_reuses_page_and_cross_border_route(self):
        from plugins.tiktok import profile
        _,_,file_input,page=self.controls()
        page.url=profile('MY')['upload_url']
        ready=AsyncMock();ready.count.return_value=1;ready.inner_text.return_value='10款商品准备就绪'
        success=AsyncMock();success.count.return_value=0
        receipt=AsyncMock();receipt.count.return_value=1;receipt.inner_text.return_value='成功导入10款商品'
        def text(value,**kwargs):
            if isinstance(value,re.Pattern):
                if '准备就绪' in value.pattern:return ready
                if '成功导入' in value.pattern:return receipt
            return success
        page.get_by_text.side_effect=text
        before=AsyncMock();stop=AsyncMock()
        with patch.object(self.agent,'async_playwright') as browser:
            result=await self.agent.upload_and_import(1234,Path(self.temp.name)/'test.xlsx',
                before_import=before,page=page,site='MY',expected_count=10,
                upload_url=profile('MY')['upload_url'],check_stop=stop)
        browser.assert_not_called()
        page.goto.assert_awaited_once_with(profile('MY')['upload_url'],wait_until='domcontentloaded')
        file_input.set_input_files.assert_awaited_once()
        before.assert_awaited_once();page.import_button.click.assert_awaited_once()
        self.assertEqual(result,{'accepted':list(range(10)),'rejected':[],'receipt':'成功导入10款商品'})
        self.assertGreater(stop.await_count,0)

    async def test_matrix_partial_ready_imports_and_returns_counts(self):
        from plugins.tiktok import profile
        _,_,file_input,page=self.controls()
        page.url=profile('MY')['upload_url']
        ready=AsyncMock();ready.count.return_value=1;ready.inner_text.return_value='6款商品准备就绪'
        success=AsyncMock();success.count.return_value=0
        receipt=AsyncMock();receipt.count.return_value=1;receipt.inner_text.return_value='成功导入6款商品'
        def text(value,**kwargs):
            if isinstance(value,re.Pattern):
                if '准备就绪' in value.pattern:return ready
                if '成功导入' in value.pattern:return receipt
            return success
        page.get_by_text.side_effect=text
        before=AsyncMock();stop=AsyncMock()
        with patch.object(self.agent,'async_playwright') as browser:
            result=await self.agent.upload_and_import(1234,Path(self.temp.name)/'test.xlsx',
                before_import=before,page=page,site='MY',expected_count=10,
                upload_url=profile('MY')['upload_url'],check_stop=stop)
        browser.assert_not_called()
        page.goto.assert_awaited_once_with(profile('MY')['upload_url'],wait_until='domcontentloaded')
        file_input.set_input_files.assert_awaited_once()
        before.assert_awaited_once();page.import_button.click.assert_awaited_once()
        self.assertEqual(result,{'accepted_count':6,'imported_count':10,'receipt':'成功导入6款商品'})
        self.assertGreater(stop.await_count,0)

    async def test_matrix_eight_ready_with_two_errors_imports_and_returns_counts(self):
        from plugins.tiktok import profile
        _,_,file_input,page=self.controls()
        page.url=profile('MY')['upload_url']
        ready=AsyncMock();ready.count.return_value=1;ready.inner_text.return_value='8款商品准备就绪'
        success=AsyncMock();success.count.return_value=0
        receipt=AsyncMock();receipt.count.return_value=1;receipt.inner_text.return_value='成功导入8款商品'
        error=AsyncMock();error.count.return_value=1;error.is_visible.return_value=True;error.inner_text.return_value='2 款商品存在错误'
        def text(value,**kwargs):
            if isinstance(value,re.Pattern):
                if value.search('2 款商品存在错误'):return error
                if '准备就绪' in value.pattern:return ready
                if '成功导入' in value.pattern:return receipt
            return success
        page.get_by_text.side_effect=text
        before=AsyncMock();stop=AsyncMock()
        with patch.object(self.agent,'async_playwright') as browser:
            result=await self.agent.upload_and_import(1234,Path(self.temp.name)/'test.xlsx',
                before_import=before,page=page,site='MY',expected_count=10,
                upload_url=profile('MY')['upload_url'],check_stop=stop)
        browser.assert_not_called()
        page.goto.assert_awaited_once_with(profile('MY')['upload_url'],wait_until='domcontentloaded')
        file_input.set_input_files.assert_awaited_once()
        before.assert_awaited_once();page.import_button.click.assert_awaited_once()
        self.assertEqual(result,{'accepted_count':8,'imported_count':10,'receipt':'成功导入8款商品'})
        self.assertGreater(stop.await_count,0)

    async def test_partial_receipt_must_match_ready_count(self):
        from plugins.tiktok import profile
        _,_,file_input,page=self.controls()
        page.url=profile('MY')['upload_url']
        ready=AsyncMock();ready.count.return_value=1;ready.inner_text.return_value='6款商品准备就绪'
        success=AsyncMock();success.count.return_value=0
        receipt=AsyncMock();receipt.count.return_value=1;receipt.inner_text.return_value='成功导入5款商品'
        def text(value,**kwargs):
            if isinstance(value,re.Pattern):
                if '准备就绪' in value.pattern:return ready
                if '成功导入' in value.pattern:return receipt
            return success
        page.get_by_text.side_effect=text
        before=AsyncMock();stop=AsyncMock()
        with patch.object(self.agent,'async_playwright') as browser:
            with self.assertRaisesRegex(RuntimeError,"平台受理数量不一致"):
                result=await self.agent.upload_and_import(1234,Path(self.temp.name)/'test.xlsx',
                    before_import=before,page=page,site='MY',expected_count=10,
                    upload_url=profile('MY')['upload_url'],check_stop=stop)
        browser.assert_not_called()
        page.goto.assert_awaited_once_with(profile('MY')['upload_url'],wait_until='domcontentloaded')
        file_input.set_input_files.assert_awaited_once()
        before.assert_awaited_once();page.import_button.click.assert_awaited_once()
        self.assertGreater(stop.await_count,0)

    async def test_matrix_uses_updated_error_count_after_import_without_success_notice(self):
        from plugins.tiktok import profile

        _, submit, _, page = self.controls()
        page.url = profile('MY')['upload_url']
        ready = AsyncMock()
        ready.count.return_value = 1
        ready.inner_text.return_value = '30款商品准备就绪'
        success = AsyncMock()
        success.count.return_value = 0
        error = AsyncMock()
        error.count.return_value = 1
        error.inner_text.return_value = '10 款商品存在错误'

        async def click_import():
            error.inner_text.return_value = '查看出错商品'

        async def wait_for_success(*, state, timeout):
            if timeout == 60_000:
                error.inner_text.return_value = '11 款商品存在错误'
                await asyncio.Event().wait()

        def text(value, **kwargs):
            if isinstance(value, re.Pattern):
                if '准备就绪' in value.pattern:
                    return ready
                if value.search('11 款商品存在错误'):
                    return error
            return success

        page.import_button.click.side_effect = click_import
        success.wait_for.side_effect = wait_for_success
        page.get_by_text.side_effect = text
        before_import, progress = AsyncMock(), AsyncMock()
        result = await self.agent.upload_and_import(
            1234, Path(self.temp.name) / 'test.xlsx', page=page, site='MY', expected_count=40,
            upload_url=profile('MY')['upload_url'], before_import=before_import, on_progress=progress,
        )

        self.assertEqual(result, {'accepted_count': 29, 'imported_count': 40, 'receipt': '平台提示 11 款商品存在错误'})
        self.assertIn('成功 29 款、失败 11 款', progress.await_args.args[1])
        before_import.assert_awaited_once()
        page.import_button.click.assert_awaited_once()
        submit.click.assert_not_awaited()

    async def test_unusable_error_counts_do_not_confirm_an_import(self):
        page = MagicMock()
        errors = AsyncMock()
        page.get_by_text.return_value = errors
        for counts in ([9], [41], [11, 12]):
            matches = [AsyncMock(**{'inner_text.return_value': f'{count} 款商品存在错误'}) for count in counts]
            errors.count.return_value = len(matches)
            errors.inner_text.return_value = f'{counts[0]} 款商品存在错误'
            errors.nth = MagicMock(side_effect=matches.__getitem__)
            with self.subTest(counts=counts), self.assertRaises(self.agent.ImportDataError):
                await self.agent.check_import_data_error(page, allowed_error_count=10, import_total=40)
        errors.count.return_value = 1
        errors.inner_text.return_value = '40 款商品存在错误'
        self.assertEqual(await self.agent.check_import_data_error(page, allowed_error_count=10, import_total=40), 40)

    async def test_stopped_matrix_upload_never_selects_file(self):
        _,_,file_input,page=self.controls()
        with self.assertRaises(asyncio.CancelledError):
            await self.agent.upload_and_import(1234,Path(self.temp.name)/'test.xlsx',page=page,
                check_stop=AsyncMock(side_effect=asyncio.CancelledError))
        file_input.set_input_files.assert_not_awaited();page.import_button.click.assert_not_awaited()

    @unittest.skipUnless(os.getenv('HAITOO_MATRIX_BROWSER_TESTS')=='1','需启用隔离矩阵浏览器测试')
    async def test_cross_border_upload_in_isolated_browser(self):
        from playwright.async_api import async_playwright
        from plugins.tiktok import profile
        async with async_playwright() as playwright:
            browser=await playwright.chromium.launch(channel=os.getenv('HAITOO_BROWSER_CHANNEL') or 'chrome')
            try:
                page=await browser.new_page()
                async def route(request):
                    await request.fulfill(content_type='text/html',body='''<!doctype html><meta charset="utf-8">
                        <div>平台限制商家每天最多上传240个商品。</div>
                        <button id="step1" aria-expanded="true" onclick="this.setAttribute('aria-expanded','false');window.firstClicks=(window.firstClicks||0)+1">第 1 步 : 下载模板</button>
                        <button id="step2" aria-expanded="false" onclick="this.setAttribute('aria-expanded','true');document.querySelector('#upload').hidden=false;window.secondClicks=(window.secondClicks||0)+1">第 2 步 : 上传电子表格</button>
                        <div id="upload" hidden><button id="attachment" onclick="choose()">在这里添加表格附件</button></div>
                        <span id="file"></span><span id="ready"></span>
                        <button onclick="document.querySelector('#result').textContent='10 件商品导入成功'">导入</button>
                        <span id="result"></span><script>
                        function choose(){
                            const input=document.createElement('input');input.type='file';input.hidden=true;
                            input.onchange=()=>{document.querySelector('#file').textContent=input.files[0].name;document.querySelector('#ready').textContent='10款商品准备就绪';};
                            document.body.append(input);input.click();
                        }</script>''')
                await page.route('**/*',route)
                before=AsyncMock()
                async def upload_ready():
                    self.assertEqual(await page.locator('#step1').get_attribute('aria-expanded'),'false')
                    self.assertEqual(await page.locator('#step2').get_attribute('aria-expanded'),'true')
                    # 再次准备页面时，已经展开的第二步保持可上传状态。
                    await self.agent.expand_upload_steps(page)
                    self.assertEqual(await page.evaluate('[window.firstClicks,window.secondClicks]'),[1,1])
                    self.assertEqual(await page.locator('input[type=file]').count(),0)
                report=AsyncMock()
                result=await self.agent.upload_and_import(1234,Path(self.temp.name)/'test.xlsx',page=page,
                    before_import=before,on_upload_ready=upload_ready,on_progress=report,
                    site='MY',expected_count=10,upload_url=profile('MY')['upload_url'])
                self.assertEqual(page.url,profile('MY')['upload_url'])
                self.assertEqual(result['accepted'],list(range(10)))
                self.assertEqual(result['rejected'],[])
                self.assertEqual(result['receipt'],'10 件商品导入成功')
                before.assert_awaited_once()
                self.assertIn('language_ready',[call.args[0] for call in report.await_args_list])
            finally:
                await browser.close()

    async def test_import_is_reported_before_click_and_never_publishes(self):
        manager, submit, _, page = self.controls()
        async def importing():
            page.import_button.click.assert_not_awaited()
            submit.click.assert_not_awaited()
        with patch.object(self.agent, "async_playwright", return_value=manager):
            await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx", before_import=importing)
        page.import_button.click.assert_awaited_once()
        submit.click.assert_not_awaited()

    def test_import_receipt_pattern_extracts_quantity_and_rejects_parent_text(self):
        pattern=self.agent.IMPORT_RECEIPT_PATTERN
        for text,count in (('10 件商品导入成功',10),('成功导入10款商品',10),(' 2款商品导入成功！ ',2),('1,000 个商品导入成功',1000),('0 件商品导入成功',0)):
            with self.subTest(text=text):
                match=pattern.fullmatch(text)
                self.assertIsNotNone(match)
                self.assertEqual(int((match.group(1) or match.group(2)).replace(',','')),count)
        for text in ('平台最多上传240个商品。10 件商品导入成功','第1步 10款商品准备就绪 10 件商品导入成功','导入成功','上传10件商品失败'):
            self.assertIsNone(pattern.search(text))

    async def test_success_pattern_matches_import_success_anywhere(self):
        manager, _, _, page = self.controls()
        with patch.object(self.agent, "async_playwright", return_value=manager):
            await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx")
        pattern = next(call.args[0] for call in page.get_by_text.call_args_list
                       if isinstance(call.args[0], re.Pattern) and "导入成功" in call.args[0].pattern)
        for text in ("1 件商品导入成功", "14 件商品导入成功", "导入成功", " 2款商品导入成功！ ", "本次商品导入成功，请前往管理商品", "0 件商品导入成功"):
            self.assertRegex(text, pattern)
        for text in ("上传成功", "1 款商品准备就绪", "导入失败", "发布成功"):
            self.assertIsNone(pattern.search(text))

    async def test_existing_visible_import_success_prevents_click(self):
        manager, submit, _, page = self.controls()
        success = MagicMock(); success.count = AsyncMock(return_value=1)
        success.nth.return_value.is_visible = AsyncMock(return_value=True)
        original = page.get_by_text.side_effect
        page.get_by_text.side_effect = lambda text, **kwargs: success if isinstance(text, re.Pattern) and "导入成功" in text.pattern else original(text, **kwargs)
        before_import = AsyncMock()
        with patch.object(self.agent, "async_playwright", return_value=manager):
            with self.assertRaisesRegex(RuntimeError, "已有导入成功"):
                await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx", before_import)
        before_import.assert_not_awaited()
        page.import_button.click.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_runtime_reports_imported_on_success(self):
        runtime = self.agent.AgentRuntime({})
        runtime.client = MagicMock(); runtime.client.report = AsyncMock(); runtime.client.download = AsyncMock()
        claim = {"task": {"id": 12, "export_filename": "test.xlsx"}, "claim_token": "token", "hubstudio": {"container_code": "env"}}
        with patch.object(self.agent.HubstudioClient, "start", AsyncMock(return_value=1234)), \
             patch.object(self.agent.HubstudioClient, "bound_account", AsyncMock(side_effect=RuntimeError("manual login"))), \
             patch.object(self.agent, "upload_and_import", AsyncMock()):
            await runtime.execute(claim)
        self.assertEqual(runtime.client.report.await_args.args[2:4], ("completed", "imported"))
        self.assertIn("导入成功", runtime.state["status"])

    async def test_import_report_failure_prevents_import_and_publish(self):
        manager, submit, _, page = self.controls()
        with patch.object(self.agent, "async_playwright", return_value=manager):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx", before_import=AsyncMock(side_effect=RuntimeError("offline")))
        page.import_button.click.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_ambiguous_import_button_does_not_import_or_publish(self):
        manager, submit, _, page = self.controls()
        page.import_button.count.return_value = 2
        with patch.object(self.agent, "async_playwright", return_value=manager):
            with self.assertRaisesRegex(RuntimeError, "导入按钮不唯一"):
                await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx")
        page.import_button.click.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_duplicate_file_stops_without_importing_or_publishing(self):
        manager, submit, _, page = self.controls()
        duplicate = MagicMock(); duplicate.count = AsyncMock(return_value=1)
        duplicate.nth.return_value.is_visible = AsyncMock(return_value=True)
        original = page.get_by_text.side_effect
        page.get_by_text.side_effect = lambda text, **kwargs: duplicate if isinstance(text, re.Pattern) and "文件已存在" in text.pattern else original(text, **kwargs)
        with patch.object(self.agent, "async_playwright", return_value=manager):
            with self.assertRaisesRegex(self.agent.DuplicateUploadError, "查看上传记录"):
                await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx")
        page.import_button.click.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_late_duplicate_is_detected_while_waiting_for_ready(self):
        page = MagicMock()
        duplicate = MagicMock(); duplicate.count = AsyncMock(side_effect=[0, 1])
        duplicate.nth.return_value.is_visible = AsyncMock(return_value=True)
        no_error = AsyncMock(); no_error.count.return_value = 0
        page.get_by_text.side_effect = lambda pattern: duplicate if "文件已存在" in pattern.pattern else no_error
        ready = AsyncMock(); ready.wait_for.side_effect = self.agent.PlaywrightTimeoutError("not ready")
        with self.assertRaises(self.agent.DuplicateUploadError):
            await self.agent.wait_upload_control(page, ready, 120_000)
        ready.wait_for.assert_awaited_once()

    async def test_duplicate_failure_is_reported_and_queue_is_paused(self):
        runtime = self.agent.AgentRuntime({})
        runtime.client = MagicMock(); runtime.client.report = AsyncMock(); runtime.client.download = AsyncMock()
        claim = {"task": {"id": 12, "export_filename": "test.xlsx"}, "claim_token": "token", "hubstudio": {"container_code": "env"}}
        with patch.object(self.agent.HubstudioClient, "start", AsyncMock(return_value=1234)), \
             patch.object(self.agent.HubstudioClient, "bound_account", AsyncMock(side_effect=RuntimeError("manual login"))), \
             patch.object(self.agent, "upload_and_import", AsyncMock(side_effect=self.agent.DuplicateUploadError("此文件已存在，请查看上传记录"))):
            await runtime.execute(claim)
        self.assertTrue(runtime.state["paused"])
        self.assertEqual(runtime.client.report.await_args.args[2:4], ("failed", "duplicate_file"))

    async def test_my_upload_address_keeps_region_and_step_after_login(self):
        manager, _, _, page = self.controls()
        account = HubAccount("shop@example.com", "password", None, "https://seller-my.tiktok.com/")
        with patch.object(self.agent, "async_playwright", return_value=manager):
            await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx", account=account)
        page.goto.assert_awaited_once_with(
            "https://seller-my.tiktok.com/product/batch/publish?entry-from=hub&shop_region=MY&step=2",
            wait_until="domcontentloaded")

    async def test_oversized_workbook_never_connects_or_uploads(self):
        path = Path(self.temp.name) / "oversized.xlsx"
        with path.open("wb") as workbook:
            workbook.truncate(self.agent.MAX_UPLOAD_BYTES + 1)
        try:
            with patch.object(self.agent, "async_playwright") as playwright:
                with self.assertRaisesRegex(RuntimeError, "20 MB"):
                    await self.agent.upload_and_import(1234, path)
            playwright.assert_not_called()
        finally:
            path.unlink()

    async def test_login_redirect_waits_then_resumes_same_upload(self):
        manager, submit, file_input, page = self.controls()
        page.url = "https://seller.tiktokshopglobalselling.com/account/login"
        page.bring_to_front = AsyncMock()
        login_required, upload_ready = AsyncMock(), AsyncMock()
        real_sleep = asyncio.sleep
        async def finish_login(_):
            if "login" not in page.url:
                await real_sleep(0)
                return
            file_input.set_input_files.assert_not_awaited()
            submit.click.assert_not_awaited()
            page.url = self.agent.BULK_UPLOAD_URL
        with patch.object(self.agent, "async_playwright", return_value=manager), \
             patch.object(self.agent.asyncio, "sleep", side_effect=finish_login):
            await self.agent.upload_and_import(1234, (Path(self.temp.name) / "test.xlsx"), on_login_required=login_required, on_upload_ready=upload_ready)
        login_required.assert_awaited_once()
        upload_ready.assert_awaited_once()
        file_input.set_input_files.assert_awaited_once()
        page.import_button.click.assert_awaited_once()
        submit.click.assert_not_awaited()
        self.assertEqual(page.goto.await_count, 2)

    async def test_shared_login_session_returns_to_upload_before_using_file(self):
        manager, submit, file_input, page = self.controls()
        page.url = 'https://seller.tiktokshopglobalselling.com/account/login'
        session = MagicMock()
        checks = 0
        async def finish_login(*_):
            nonlocal checks
            checks += 1
            if checks == 1:
                file_input.set_input_files.assert_not_awaited()
                page.import_button.click.assert_not_awaited()
                page.url = 'https://seller.tiktokshopglobalselling.com/'
                return True
            return False
        session.wait = AsyncMock(side_effect=finish_login)
        async def navigate(url, **_):
            if checks:page.url = url
        page.goto.side_effect = navigate
        with patch.object(self.agent, 'async_playwright', return_value=manager):
            await self.agent.upload_and_import(1234, Path(self.temp.name) / 'test.xlsx',
                login_session=session, check_stop=AsyncMock())
        self.assertEqual(page.goto.await_count, 2)
        self.assertEqual(page.url, self.agent.BULK_UPLOAD_URL)
        file_input.set_input_files.assert_awaited_once()
        page.import_button.click.assert_awaited_once()
        submit.click.assert_not_awaited()

    async def test_login_timeout_never_uploads_or_submits(self):
        manager, submit, file_input, page = self.controls()
        page.url = "https://seller.tiktokshopglobalselling.com/account/login"
        page.bring_to_front = AsyncMock()
        login_required = AsyncMock()
        with patch.object(self.agent, "async_playwright", return_value=manager), \
             patch.object(self.agent, "LOGIN_WAIT_SECONDS", 0), \
             patch.object(self.agent.asyncio, "sleep", new_callable=AsyncMock):
            with self.assertRaisesRegex(RuntimeError, "登录超时"):
                await self.agent.upload_and_import(1234, (Path(self.temp.name) / "test.xlsx"), on_login_required=login_required)
        login_required.assert_awaited_once()
        file_input.set_input_files.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_navigation_interrupted_by_login_is_handled(self):
        _, _, _, page = self.controls()
        page.url = "https://seller.tiktokshopglobalselling.com/account/login"
        page.goto.side_effect = self.agent.PlaywrightError("net::ERR_ABORTED")
        await self.agent.open_bulk_upload(page)
        page.url = self.agent.BULK_UPLOAD_URL
        with self.assertRaises(self.agent.PlaywrightError):
            await self.agent.open_bulk_upload(page)

    async def test_upload_error_popup_fails_before_waiting_for_filename_or_import(self):
        manager, submit, file_input, page = self.controls()
        error = AsyncMock(); error.count.return_value = 1; error.is_visible.return_value = True
        original = page.get_by_text.side_effect
        page.get_by_text.side_effect = lambda text, **kwargs: error if isinstance(text, re.Pattern) and "出错" in text.pattern else original(text, **kwargs)
        with patch.object(self.agent, "async_playwright", return_value=manager):
            with self.assertRaises(self.agent.ImportDataError):
                await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx")
        file_input.set_input_files.assert_awaited_once()
        page.import_button.click.assert_not_awaited(); submit.click.assert_not_awaited()

    async def test_data_error_appearing_during_upload_wait_stops_on_next_check(self):
        page = MagicMock(); page.context.pages = []; page.frames = []
        error = AsyncMock(); error.count.return_value = 0; error.is_visible.return_value = True
        page.get_by_text.return_value = error
        ready = AsyncMock()
        async def pending(**kwargs):
            error.count.return_value = 1
            raise self.agent.PlaywrightTimeoutError("not ready")
        ready.wait_for.side_effect = pending
        with self.assertRaises(self.agent.ImportDataError):
            await self.agent.wait_upload_control(page, ready, 120_000)
        ready.wait_for.assert_awaited_once()

    async def test_visible_iframe_editor_is_checked_but_hidden_iframe_is_ignored(self):
        for visible in (True, False):
            page = MagicMock(); page.context.pages = []
            main = AsyncMock(); main.count.return_value = 0; page.get_by_text.return_value = main
            frame = MagicMock(); frame.is_detached.return_value = False
            frame.parent_frame = page.main_frame; page.main_frame.parent_frame = None
            element = MagicMock(); element.is_visible = AsyncMock(return_value=visible); element.dispose = AsyncMock()
            frame.frame_element = AsyncMock(return_value=element)
            error = AsyncMock(); error.count.return_value = 1; error.is_visible.return_value = True
            frame.get_by_text.return_value = error; page.frames = [page.main_frame, frame]
            if visible:
                with self.assertRaises(self.agent.ImportDataError):
                    await self.agent.check_import_data_error(page)
            else:
                await self.agent.check_import_data_error(page)
                frame.get_by_text.assert_not_called()
            element.dispose.assert_awaited_once()

    async def test_related_popup_is_checked_and_unrelated_page_is_ignored(self):
        for related in (True, False):
            page = MagicMock(); page.frames = []
            no_error = AsyncMock(); no_error.count.return_value = 0; page.get_by_text.return_value = no_error
            popup = MagicMock(); popup.is_closed.return_value = False; popup.frames = []
            popup.opener = AsyncMock(return_value=page if related else None)
            error = AsyncMock(); error.count.return_value = 1; error.is_visible.return_value = True
            popup.get_by_text.return_value = error; page.context.pages = [page, popup]
            if related:
                with self.assertRaises(self.agent.ImportDataError):
                    await self.agent.check_import_data_error(page)
            else:
                await self.agent.check_import_data_error(page)
                popup.get_by_text.assert_not_called()

    async def test_error_products_popup_after_import_fails_without_publishing(self):
        manager, submit, _, page = self.controls()
        error = AsyncMock(); error.count.return_value = 0; error.is_visible.return_value = True
        async def imported(): error.count.return_value = 1
        page.import_button.click.side_effect = imported
        original = page.get_by_text.side_effect
        page.get_by_text.side_effect = lambda text, **kwargs: error if isinstance(text, re.Pattern) and "出错" in text.pattern else original(text, **kwargs)
        with patch.object(self.agent, "async_playwright", return_value=manager):
            with self.assertRaisesRegex(self.agent.ImportDataError, "上传成功，添加商品失败（数据错误）"):
                await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx")
        page.import_button.click.assert_awaited_once(); submit.click.assert_not_awaited()
        pattern = next(call.args[0] for call in page.get_by_text.call_args_list
                       if isinstance(call.args[0], re.Pattern) and "出错" in call.args[0].pattern)
        for text in ("无法导入出错商品，请更正。", "修复 1 件出错的商品"):
            self.assertRegex(text, pattern)

    async def test_all_products_invalid_stops_upload_with_count_before_import(self):
        manager, submit, _, page = self.controls()
        error = AsyncMock(); error.count.return_value = 1; error.is_visible.return_value = True
        # 平台把数字和说明拆成子元素时，文本可能包含换行。
        error.inner_text.return_value = '10\n款商品存在错误'
        original = page.get_by_text.side_effect
        page.get_by_text.side_effect = lambda text, **kwargs: error if isinstance(text, re.Pattern) and text.search(error.inner_text.return_value) else original(text, **kwargs)
        before_import = AsyncMock()
        with patch.object(self.agent, 'async_playwright', return_value=manager):
            with self.assertRaisesRegex(self.agent.ImportDataError, '平台提示 10 款商品存在错误'):
                await self.agent.upload_and_import(1234, Path(self.temp.name) / 'test.xlsx', before_import=before_import)
        before_import.assert_not_awaited()
        page.import_button.click.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_invalid_product_count_matches_positive_counts_and_ignores_zero_or_hidden(self):
        page = MagicMock(); page.context.pages = []; page.frames = []
        control = AsyncMock(); control.is_visible.return_value = True
        def locate(pattern):
            control.count.return_value = int(bool(pattern.search(control.inner_text.return_value)))
            return control
        page.get_by_text.side_effect = locate
        for text in ('1款商品存在错误', '10 款商品存在错误', '1,000 件商品存在错误', '2 个商品存在错误'):
            control.inner_text.return_value = text
            with self.subTest(text=text), self.assertRaises(self.agent.ImportDataError):
                await self.agent.check_import_data_error(page)
        for text in ('0 款商品存在错误', '10款商品准备就绪', '平台最多上传240个商品'):
            control.inner_text.return_value = text
            with self.subTest(text=text):await self.agent.check_import_data_error(page)
        control.inner_text.return_value = '10款商品存在错误'
        control.is_visible.return_value = False
        await self.agent.check_import_data_error(page)

    async def test_import_data_error_detected_while_success_is_still_pending(self):
        page = MagicMock(); success = AsyncMock()
        error = AsyncMock(); error.count.return_value = 1; error.is_visible.side_effect = [False, True]
        page.get_by_text.return_value = error
        async def pending(**kwargs):
            await asyncio.Event().wait()
        success.wait_for.side_effect = pending
        with self.assertRaises(self.agent.ImportDataError):
            await self.agent.wait_import_result(page, success)

    async def test_hidden_error_products_does_not_fail_import(self):
        page = MagicMock(); success = AsyncMock()
        error = AsyncMock(); error.count.return_value = 1; error.is_visible.return_value = False
        page.get_by_text.return_value = error
        await self.agent.wait_import_result(page, success)

    async def test_runtime_reports_data_error_as_failed_instead_of_attention(self):
        runtime = self.agent.AgentRuntime({})
        runtime.client = MagicMock(); runtime.client.report = AsyncMock(); runtime.client.download = AsyncMock()
        claim = {"task": {"id": 12, "export_filename": "test.xlsx"}, "claim_token": "token", "hubstudio": {"container_code": "env"}}
        with patch.object(self.agent.HubstudioClient, "start", AsyncMock(return_value=1234)), \
             patch.object(self.agent.HubstudioClient, "bound_account", AsyncMock(side_effect=RuntimeError("manual login"))), \
             patch.object(self.agent, "upload_and_import", AsyncMock(side_effect=self.agent.ImportDataError("上传成功，添加商品失败（数据错误）；请人工查看处理"))):
            await runtime.execute(claim)
        self.assertEqual(runtime.client.report.await_args.args[2:4], ("failed", "import_data_error"))
        self.assertIn("请人工", runtime.client.report.await_args.args[4])
        self.assertFalse(any(call.args[2] == "completed" for call in runtime.client.report.await_args_list))

    async def test_unknown_result_never_counts_as_completed(self):
        manager, submit, _, page = self.controls(success=False)
        with patch.object(self.agent, "async_playwright", return_value=manager):
            with self.assertRaisesRegex(RuntimeError, "导入结果未知"):
                await self.agent.upload_and_import(1234, Path(self.temp.name) / "test.xlsx")
        page.import_button.click.assert_awaited_once()
        submit.click.assert_not_awaited()

    async def test_ambiguous_upload_control_does_not_click(self):
        manager, submit, _, _ = self.controls(count=2)
        with patch.object(self.agent, "async_playwright", return_value=manager):
            with self.assertRaisesRegex(RuntimeError, "唯一"): await self.agent.upload_and_import(1234, (Path(self.temp.name) / "test.xlsx"))
        submit.click.assert_not_awaited()

    async def test_failed_pre_submit_report_prevents_click(self):
        manager, submit, _, _ = self.controls()
        with patch.object(self.agent, "async_playwright", return_value=manager):
            with self.assertRaises(RuntimeError): await self.agent.upload_and_import(1234, (Path(self.temp.name) / "test.xlsx"), AsyncMock(side_effect=RuntimeError("offline")))
        submit.click.assert_not_awaited()

    async def test_failed_sync_preserves_previous_snapshot(self):
        runtime = self.agent.AgentRuntime({})
        runtime.client = MagicMock(); runtime.client.request = AsyncMock(return_value={"user": {"id": 1, "name": "U"}})
        runtime.client.post = AsyncMock()
        runtime.state["environments"] = [{"id": 1, "name": "last good"}]
        with patch.object(self.agent.HubstudioClient, "environments", AsyncMock(side_effect=RuntimeError("partial page"))): await runtime.sync()
        self.assertEqual(runtime.state["environments"][0]["name"], "last good")
        self.assertIsNone(runtime.synced_monotonic)
        runtime.client.post.assert_not_awaited()

    async def test_complete_sync_uploads_directory_before_marking_it_fresh(self):
        runtime = self.agent.AgentRuntime({"auto_upload_container_code": "env-2"})
        runtime.client = MagicMock(); runtime.client.request = AsyncMock(return_value={"user": {"id": 1, "name": "User"}})
        runtime.client.post = AsyncMock()
        runtime.matrix.sync = AsyncMock(return_value=True)
        items = [{"container_code": "env-1", "name": "One", "metadata_fields": {}}, {"container_code": "env-2", "name": "Two", "metadata_fields": {}}]
        with patch.object(self.agent.HubstudioClient, "environments", AsyncMock(return_value=items)), patch.object(self.agent, "save_config") as save:
            await runtime.sync()
        runtime.client.post.assert_not_awaited(); save.assert_not_called()
        self.assertTrue(all("auto_upload_enabled" not in e for e in runtime.state["environments"]))
        self.assertIsNotNone(runtime.synced_monotonic)
        runtime.matrix.sync.assert_awaited_once_with(items)

    async def test_connector_runtime_uses_only_erp_matrix_tasks_and_stops_cleanly(self):
        runtime = self.agent.AgentRuntime({})
        client = MagicMock(); client.request = AsyncMock(return_value={"user": {"id": 1, "name": "User"}})
        async def try_next():
            runtime.state["stop"] = True
            return True
        runtime.matrix.enabled = True
        runtime.matrix.try_next = AsyncMock(side_effect=try_next)
        runtime.connector.start = AsyncMock(); runtime.connector.close = AsyncMock()
        runtime.heartbeat_loop = AsyncMock(); runtime.sync_loop = AsyncMock(); runtime.authorization_loop = AsyncMock()
        with patch.object(self.agent.keyring, "get_password", return_value="token"), patch.object(self.agent, "ERPClient", return_value=client), patch.object(self.agent.webbrowser, "open") as browser:
            await runtime.run()
        runtime.matrix.try_next.assert_awaited_once()
        self.assertFalse(hasattr(runtime, "claim_next"))
        runtime.connector.close.assert_awaited_once()
        browser.assert_not_called()


    async def test_rebind_changes_installation_only_after_target_erp_authorizes(self):
        agent = self.agent
        config = {'install_uuid': 'existing-id', 'hubstudio_url': 'http://127.0.0.1:6874', 'autostart': False, 'matrix_hub_identity': 'old-team'}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            original = json.dumps(config).encode('utf-8')
            path.write_bytes(original)
            with patch.object(agent, 'CONFIG_PATH', path), patch.object(agent, 'require_connector_stopped') as stopped, \
                 patch.object(agent, 'request_pairing_token', AsyncMock(return_value=('new-token', 'new-device'))) as pair, \
                 patch.object(agent.keyring, 'get_password', return_value='old-token'), \
                 patch.object(agent.keyring, 'set_password') as store, patch.object(agent, 'ERPClient') as client:
                async def get_profile(*args):
                    self.assertEqual(path.read_bytes(), original)
                    store.assert_not_called()
                    return {'user': {'id': 2, 'name': '王好好'}}
                client.return_value.request = AsyncMock(side_effect=get_profile)
                self.assertEqual(await agent.rebind_account(), '王好好')
                pair.assert_awaited_once_with(require_browser=True)
                client.assert_called_once_with(agent.API_URL, 'new-token')
                client.return_value.request.assert_awaited_once_with('GET', '/hub-v5/agent/config')
                store.assert_called_once_with(agent.SERVICE_NAME, agent.TOKEN_KEY, 'new-token')
                self.assertEqual(stopped.call_count, 2)
            rebound = json.loads(path.read_text(encoding='utf-8'))
            self.assertNotEqual(rebound.pop('install_uuid'), config['install_uuid'])
            self.assertEqual(rebound, {'erp_url': agent.API_URL, 'hubstudio_url': config['hubstudio_url'], 'autostart': False})
            backups = list(path.parent.glob('config.json.before-rebind-*.bak'))
            self.assertEqual([backup.read_bytes() for backup in backups], [original])
            self.assertEqual(list(path.parent.glob('config.json.rebind-*.json')), [])

    async def test_rebind_leaves_running_connector_config_untouched(self):
        agent = self.agent
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            original = b'{"install_uuid": "existing-id"}'
            path.write_bytes(original)
            with patch.object(agent, 'CONFIG_PATH', path), patch.object(agent.socket, 'socket') as socket, \
                 patch.object(agent, 'request_pairing_token') as pair:
                connection = socket.return_value.__enter__.return_value
                connection.connect_ex.return_value = 0
                with self.assertRaisesRegex(RuntimeError, '请先退出正在运行的连接器'):
                    await agent.rebind_account()
                connection.connect_ex.assert_called_once_with(('127.0.0.1', agent.STATUS_PORT))
                pair.assert_not_called()
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.glob('config.json.*')), [])

    async def test_rebind_timeout_and_credential_failure_keep_previous_binding(self):
        agent = self.agent
        for pairing_error in (TimeoutError('配对已超时'), None):
            with self.subTest(pairing_error=pairing_error), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'config.json'
                original = b'{"install_uuid": "existing-id"}'
                path.write_bytes(original)
                with patch.object(agent, 'CONFIG_PATH', path), patch.object(agent, 'require_connector_stopped'), \
                     patch.object(agent, 'request_pairing_token', AsyncMock(return_value=('new-token', 'new-device'), side_effect=pairing_error)), \
                     patch.object(agent.keyring, 'get_password', return_value='old-token'), \
                     patch.object(agent.keyring, 'set_password', side_effect=RuntimeError('凭据写入失败')) as store, \
                     patch.object(agent, 'ERPClient') as client:
                    client.return_value.request = AsyncMock(return_value={'user': {'id': 2, 'name': '王好好'}})
                    with self.assertRaises(TimeoutError if pairing_error else RuntimeError):
                        await agent.rebind_account()
                    if pairing_error:
                        store.assert_not_called()
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(list(path.parent.glob('config.json.rebind-*.json')), [])

    def test_config_recovers_interrupted_rebind_only_for_saved_token(self):
        agent = self.agent
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            path.write_text('{"install_uuid": "old-id"}', encoding='utf-8')
            with patch.object(agent, 'CONFIG_PATH', path), patch.object(agent.keyring, 'get_password', return_value='old-token') as read:
                pending = agent.rebind_config_path('new-token')
                agent.save_config({'install_uuid': 'new-id'}, path=pending)
                self.assertEqual(agent.load_config()['install_uuid'], 'old-id')
                self.assertTrue(pending.exists())
                read.return_value = 'new-token'
                self.assertEqual(agent.load_config()['install_uuid'], 'new-id')
                self.assertFalse(pending.exists())

    async def test_pairing_uses_erp_page_and_preserves_installation_and_validation_config(self):
        agent = self.agent
        config = {'install_uuid': 'stable-installation', 'matrix_collection_validation_sites': ['MY']}
        response = MagicMock()
        response.json.side_effect = [{'code': 'one-time-code'}, {'status': 'completed', 'agent_token': 'device-token'}]
        http = AsyncMock()
        http.__aenter__.return_value = http
        http.post.return_value = response; http.get.return_value = response
        with patch.object(agent.httpx, 'AsyncClient', return_value=http), patch.object(agent.asyncio, 'sleep', AsyncMock()), patch.object(agent.webbrowser, 'open') as browser, patch.object(agent.keyring, 'set_password') as store, patch.object(agent, 'save_config') as save:
            token = await agent.pair_with_erp(config)
        self.assertEqual(token, 'device-token')
        self.assertIn('/settings/shops?tab=environments&hub_agent_pair=one-time-code', browser.call_args.args[0])
        store.assert_called_once_with(agent.SERVICE_NAME, agent.TOKEN_KEY, 'device-token')
        self.assertEqual(save.call_args.args[0]['install_uuid'], 'stable-installation')
        self.assertEqual(config['matrix_collection_validation_sites'], ['MY'])

if __name__ == "__main__": unittest.main()
