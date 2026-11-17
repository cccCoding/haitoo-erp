"""连接器统一错误摘要：供 ERP 和本机日志使用，不输出请求体、响应体或凭据。"""
import re
from urllib.parse import urlsplit

import httpx


def safe_text(value, limit=500):
    def clean_url(match):
        try:
            parsed = urlsplit(match.group())
            host = parsed.hostname or ''
            if ':' in host:
                host = '[' + host + ']'
            if parsed.port:
                host += ':' + str(parsed.port)
            path = re.sub(r'(/pairings/)[^/]+', r'\1[已隐藏]', parsed.path)
            return parsed.scheme + '://' + host + path
        except ValueError:
            return '[URL已隐藏]'

    text = re.sub(r'https?://[^\s\x27\x22<>]+', clean_url, str(value))
    # Cookie 可以含空格和分号，必须在合并行之前整行隐藏。
    text = re.sub(r'(?im)\b((?:set-cookie|cookie|authorization|proxy-authorization)\s*:)\s*[^\r\n]+', r'\1 [已隐藏]', text)
    text = re.sub(r'(?i)\b(Bearer|Basic)\s+[^\s,;\x27\x22]+', r'\1 [已隐藏]', text)
    text = re.sub(r'(?i)(\bfill\s*\()\s*(?:\x22(?:\\.|[^\x22\\])*\x22|\x27(?:\\.|[^\x27\\])*\x27)', r'\1[已隐藏]', text)
    text = re.sub(r'(?i)((?:[\w-]*(?:token|password|secret|cookie|api[_-]?key)[\w-]*)[\x27\x22]?\s*[:=]\s*)(?:\x22(?:\\.|[^\x22\\])*\x22|\x27(?:\\.|[^\x27\\])*\x27|[^\s,;]+)', r'\1[已隐藏]', text)
    return ' '.join(text.split())[:limit]


def execution_error(exc, limit=500):
    def describe(error):
        detail = str(error).strip()
        if isinstance(error, httpx.RequestError):
            reason = ('连接超时' if isinstance(error, httpx.ConnectTimeout) else
                      '等待响应超时' if isinstance(error, httpx.ReadTimeout) else
                      '发送请求超时' if isinstance(error, httpx.WriteTimeout) else
                      '等待连接池超时' if isinstance(error, httpx.PoolTimeout) else
                      '无法建立连接' if isinstance(error, httpx.ConnectError) else '网络请求失败')
            try:
                request = error.request
            except RuntimeError:
                request = None
            detail = reason + (f' {request.method} {request.url}' if request else '') + (f'；{detail}' if detail else '')
        status = getattr(error, 'status', None)
        if isinstance(status, int):
            detail = f'HTTP {status}；{detail}'
        return type(error).__name__ + (': ' + detail if detail else '')

    detail = describe(exc)
    cause = exc.__cause__
    if cause is not None and cause is not exc:
        detail += '；原因：' + describe(cause)
    return safe_text(detail, limit)


def response_detail(response):
    """提取服务端公开提示；拒绝输出 HTML、数据区和校验错误中的输入值。"""
    try:
        payload = response.json()
    except ValueError:
        return '服务端未返回有效 JSON 错误提示'
    if not isinstance(payload, dict):
        return '服务端错误响应结构不正确'
    for key in ('detail', 'message', 'msg'):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return safe_text(value, 300)
        if key == 'detail' and isinstance(value, list):
            return '请求参数校验失败，请检查连接器与服务端版本'
    return '服务端未提供具体错误提示'
