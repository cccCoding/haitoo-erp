"""错误应保留定位信息，同时避免凭据和响应原文进入排错输出。"""
import sys
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from error_diagnostics import execution_error, response_detail, safe_text
from connector import ERPRequestError


class ErrorDiagnosticsTests(unittest.TestCase):
    def test_redacts_full_quoted_secrets_url_credentials_query_and_fragment(self):
        text = '''POST https://alice:private-user@api.test/path?token=private-query#private-fragment
{"accountPassword": "private password with spaces", "otpSecret": "private-otp", "X-Hub-Agent-Token": "private-token", "api_key": "private-key"}
Authorization: Basic private-auth
Cookie: session=private-cookie; more=private-more
Bearer private-bearer'''
        detail = safe_text(text, 2000)
        self.assertIn('POST https://api.test/path', detail)
        self.assertNotIn('private', detail)
        self.assertNotIn('\n', detail)

    def test_pairing_code_is_not_logged_in_url_path(self):
        self.assertNotIn('private-pair', safe_text('GET https://api.test/hub-agent/pairings/private-pair'))

    def test_browser_fill_call_values_are_hidden(self):
        self.assertNotIn('private', safe_text('locator.fill("private password")\n- fill(\'private email\')'))

    def test_empty_network_error_still_shows_operation_target_and_reason(self):
        request = httpx.Request('POST', 'http://127.0.0.1:6873/api/v1/browser/start?token=private')
        for kind, reason in ((httpx.ConnectError, '无法建立连接'), (httpx.ReadTimeout, '等待响应超时'), (httpx.ConnectTimeout, '连接超时')):
            detail = execution_error(kind('', request=request))
            self.assertIn(reason, detail)
            self.assertIn('POST http://127.0.0.1:6873/api/v1/browser/start', detail)
            self.assertNotIn('private', detail)

    def test_cause_status_and_empty_exception_are_retained(self):
        self.assertIn('HTTP 409', execution_error(ERPRequestError(409, '环境占用')))
        self.assertEqual(execution_error(TimeoutError()), 'TimeoutError')
        outer = RuntimeError('采集失败')
        outer.__cause__ = ValueError('SKU数量不是整数 password="private password"')
        detail = execution_error(outer)
        self.assertIn('SKU数量不是整数', detail)
        self.assertNotIn('private', detail)
        self.assertLessEqual(len(execution_error(outer, 12)), 12)

    def test_only_public_response_message_is_used(self):
        for body, expected in (({'detail': '设备已撤销'}, '设备已撤销'),
                               ({'message': '服务维护 token=private'}, '服务维护'),
                               ({'detail': [{'input': 'private', 'msg': 'bad'}]}, '参数校验失败'),
                               ([], '结构不正确')):
            detail = response_detail(httpx.Response(409, json=body))
            self.assertIn(expected, detail)
            self.assertNotIn('private', detail)
        self.assertNotIn('private', response_detail(httpx.Response(502, text='<html>private</html>')))
