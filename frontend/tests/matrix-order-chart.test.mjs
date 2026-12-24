import test from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'vite'
import {h} from 'vue'
import {renderToString} from 'vue/server-renderer'

test('单店与汇总趋势标注每日数量，保留零值并跳过未统计日期', async () => {
  const server = await createServer({server:{middlewareMode:true,hmr:false},appType:'custom'})
  try {
    const {default:Chart} = await server.ssrLoadModule('/src/hub/MatrixOrderChart.vue')
    for (const props of [{}, {metric:'有效销量', unit:'件'}]) {
      const days = [0,null,26,36].map((count,i) => ({date:'2026-12-0'+(i+1),count}))
      const html = await renderToString(h(Chart,{days,...props}))
      const labels = [...html.matchAll(/class="trend-quantity"[^>]*>(\d+)</g)].map(match=>Number(match[1]))
      assert.deepEqual(labels.sort((a,b)=>a-b), [0,26,36])
    }
  } finally {
    await server.close()
  }
})

test('店铺占比按当前数量排序，区分零值、缺失和单店全占比', async () => {
  const server = await createServer({server:{middlewareMode:true,hmr:false},appType:'custom'})
  try {
    const {default:Share} = await server.ssrLoadModule('/src/hub/MatrixShopShare.vue')
    const render = (values,total) => renderToString(h(Share,{
      shops:values.map((value,id)=>({id,name:'店'+id,code:String(id),value})),total,unit:'单',
    }))
    const html = await render([0,null,144,156,88],388)
    assert.ok(html.indexOf('40.2%') < html.indexOf('37.1%'))
    assert.equal(html.match(/<circle/g).length,3)
    assert.match(html,/未统计/)
    assert.match(html,/0\.0%/)
    assert.match(await render([6],6),/100\.0%/)
    assert.match(await render([0],0),/暂无占比/)
    assert.doesNotMatch(await render([null],null),/NaN|Infinity|0\.0%/)
  } finally {
    await server.close()
  }
})

test('店铺详情和订单分析的销量弹窗默认只展示有效销量环形图，合计为零时显示横线', async () => {
  const server = await createServer({server:{middlewareMode:true,hmr:false},appType:'custom'})
  try {
    const {default:Dialog} = await server.ssrLoadModule('/src/hub/MatrixSalesDialog.vue')
    async function render(label, effective) {
      const ctx = {}
      const templates = [
        {id:1,name:'M05L',effective,total:3},
        {id:null,name:'未归类',effective:0,total:5},
      ]
      await renderToString(h(Dialog,{label,note:'今天',sales:{
        effective:String(effective),total:'8',missing:'',templates,
      }}),ctx)
      return ctx.teleports.body
    }
    for (const label of ['筛选范围','所选范围','今日','昨日','近 7 天','近 30 天','历史']) {
      const html = await render(label,2)
      assert.equal(html.match(/<svg/g).length,1)
      assert.doesNotMatch(html,/<table|NaN|Infinity/)
      assert.match(html,/aria-pressed="true"[^>]*>有效销量/)
      assert.match(html,/aria-pressed="false"[^>]*>总销量/)
      assert.match(html,/M05L · 2 件 · 100.0%/)
      assert.match(html,/未归类.*0 件.*0.0%/s)
      assert.doesNotMatch(html,/62.5%|37.5%/)
    }
    const empty = await render('历史',0)
    assert.match(empty,/暂无占比/)
    assert.doesNotMatch(empty,/NaN|Infinity|0.0%/)
  } finally {
    await server.close()
  }
})
