"""任务级卖家登录；凭据只在宿主内存使用，验证码始终交给人工。"""
import asyncio
import re
import time
from playwright.async_api import Error as BrowserError
from hubstudio import seller_url, HubAccountError


async def verification_visible(page):
    controls = page.locator(
        '#captcha_container:visible, #captcha-verify-container:visible, .captcha_verify_container:visible, '
        'input[autocomplete="one-time-code"]:visible, input[placeholder*="验证码"]:visible, '
        'input[placeholder*="verification code" i]:visible, input[placeholder*="security code" i]:visible')
    if await controls.count():
        return True
    prompts = page.get_by_text(re.compile(
        r'输入.{0,12}验证码|验证码已发送|请输入.{0,12}验证代码|请完成安全验证|拖动滑块|拖动完成上方拼图|'
        r'enter.{0,30}(?:(?:verification|security|6.?digit)\s*)?code|verification code.{0,30}sent|check your email|'
        r'complete the following verification|drag the slider|verify you are human', re.I))
    for prompt in await prompts.all():
        if await prompt.is_visible():
            return True
    return False


class SellerLogin:
    def __init__(self, hub, container_code, attempt_login):
        self.hub, self.container_code, self.attempt_login = hub, container_code, attempt_login
        self.attempted = False

    async def wait(self, page, check_stop, progress):
        deadline = time.monotonic() + 600
        announced = None
        submitted = False
        submitted_at = None
        waited = False
        while True:
            await check_stop()
            if time.monotonic() >= deadline:
                raise RuntimeError('等待 TikTok 登录或验证码处理超时（10 分钟），请在当前环境完成后重试')
            try:
                if not seller_url(page.url):
                    raise RuntimeError('登录页面不属于受支持的 TikTok 卖家网站，未使用凭据')
                challenge = await verification_visible(page)
                form = page.locator('input[type="password"]:visible')
                is_login = 'login' in page.url.lower() or bool(await form.count())
                if not is_login and not challenge:
                    return waited
                waited = True
                if challenge:
                    stage, message = 'waiting_verification', 'TikTok 要求邮箱/短信验证码或安全验证，请在当前 HubStudio 环境人工完成；最多等待10分钟，完成后自动继续'
                elif not self.attempted:
                    self.attempted = True
                    await progress('auto_login', '登录已失效，正在读取当前环境绑定账号并尝试邮箱密码登录')
                    try:
                        account = await self.hub.bound_account(self.container_code)
                    except HubAccountError as exc:
                        stage, message = 'waiting_login', f'读取绑定账号失败：{exc}；请人工登录，最多等待10分钟'
                    except Exception:
                        # Local API 异常可能携带账号数据，不回传原始内容。
                        stage, message = 'waiting_login', '无法读取当前环境唯一绑定的 TikTok 账号，请核对绑定关系与账号读取权限并人工登录；最多等待10分钟'
                    else:
                        if not account.password or '@' not in account.account_name:
                            stage, message = 'waiting_login', '当前环境绑定账号缺少邮箱或可用密码，请人工登录；最多等待10分钟'
                        elif self.attempt_login and await self.attempt_login(page, account):
                            submitted = True
                            submitted_at = time.monotonic()
                            stage, message = 'login_submitted', '已提交邮箱密码登录，正在等待平台确认；若出现验证码，请在当前环境人工完成'
                        else:
                            stage, message = 'waiting_login', '自动邮箱登录未完成，请核对登录表单并人工登录；最多等待10分钟'
                elif submitted and time.monotonic() - submitted_at < 15:
                    stage, message = 'login_submitted', '已提交邮箱密码登录，正在等待平台确认；若出现验证码，请在当前环境人工完成'
                elif announced and announced[0] == 'waiting_login':
                    stage, message = announced
                else:
                    stage, message = 'waiting_login', 'TikTok 尚未完成登录，请在当前环境核对登录结果并人工处理；最多等待10分钟，完成后自动继续'
                if announced != (stage, message):
                    announced = stage, message
                    await page.bring_to_front()
                    await progress(stage, message)
            except BrowserError as exc:
                if 'Execution context was destroyed' not in str(exc):
                    raise
            await asyncio.sleep(1)
