import test from 'node:test'
import assert from 'node:assert/strict'
import { createServer as createHttpServer } from 'node:http'
import { createServer } from 'vite'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

test('账号菜单按成员身份显示资料、设置入口或货盘有效期', async () => {
  const transport = createHttpServer()
  const server = await createServer({ server: { middlewareMode: true, hmr: { server: transport } }, appType: 'custom' })
  try {
    const { default: AccountMenu } = await server.ssrLoadModule('/src/AccountMenu.vue')
    const render = member => renderToString(h(AccountMenu, { name: 'Fss', member }))
    const admin = await render({ role: '公司管理员', code: 'FS', canEdit: true })
    assert.match(admin, /Fss.*公司管理员.*用户代码.*FS.*账号设置.*退出登录/s)
    assert.doesNotMatch(admin, /所属组别|到期时间|有效期/)

    const member = await render({ role: '普通运营', group: '运营一组', canEdit: false })
    assert.match(member, />运营<.*所属组别.*运营一组.*退出登录/s)
    assert.doesNotMatch(member, /所属公司|普通运营|账号设置|用户代码|到期时间|有效期/)

    assert.doesNotMatch(member, /account-panel.*(公司成员|Fss|>运营<)/s)
    const designer = await render({ role: '普通美工', canEdit: false })
    assert.match(designer, />美工</)
    assert.doesNotMatch(designer, /普通美工/)
    assert.match(await render({ role: '美工组长', canEdit: false }), />美工组长</)

    const empty = await render({ role: '普通运营', canEdit: false })
    assert.doesNotMatch(empty, /member-details|到期时间/)
    assert.match(empty, /退出登录/)

    const supply = await render()
    assert.match(supply, /有效期暂不可用.*到期时间.*退出登录/s)
    assert.doesNotMatch(supply, /公司成员|账号设置/)
  } finally {
    await server.close()
  }
})
