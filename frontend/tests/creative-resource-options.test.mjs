import test from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'vite'
import { createServer as createHttpServer } from 'node:http'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

test('共享资源按本人优先分组，同名选项显示所属成员并保留选择值', async () => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: { server: createHttpServer() } }, appType: 'custom',
  })
  try {
    const { default: Options } = await server.ssrLoadModule('/src/CreativeResourceOptions.vue')
    const items = [
      { id: 22, user_id: 2, user_name: '张三', name: '正面' },
      { id: 11, user_id: 1, user_name: '李四', name: '正面' },
    ]
    const render = change => renderToString(h(Options, { items, userId: 1, label: '白底图', ...change }))
    const html = await render({})
    assert.match(html, /我的白底图.*value="11".*其他成员的白底图.*value="22".*张三.*#22/s)
    assert.match(await render({ prefix: 'personal:' }), /value="personal:22"/)
    assert.doesNotMatch(await render({ userId: 3 }), /我的白底图/)
  } finally {
    await server.close()
  }
})
