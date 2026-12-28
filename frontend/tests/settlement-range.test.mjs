import test from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'vite'
import {createServer as createHttpServer} from 'node:http'
import {h} from 'vue'
import {renderToString} from 'vue/server-renderer'

test('settlement range is exclusive, defaults to 90 days and shows batch count', async()=>{
  const server = await createServer({server:{middlewareMode:true,hmr:{server:createHttpServer()}},appType:'custom'})
  try {
    const {default:Picker} = await server.ssrLoadModule('/src/hub/SettlementRangePicker.vue')
    for (const modelValue of [undefined,'incremental',30,60,90,180,360]) {
      const html = await renderToString(h(Picker,{modelValue}))
      const radios = html.match(/<input[^>]+type="radio"[^>]*>/g)
      assert.equal(radios.length,6)
      const checked = radios.filter(input=>input.includes('checked'))
      assert.equal(checked.length,1)
      assert.ok(checked[0].includes('value="'+(modelValue??90)+'"'))
      if (modelValue==='incremental') assert.match(html,/最晚结算日期前 6 天/)
      else assert.ok(html.includes('分 '+Math.ceil((modelValue??90)/90)+' 批'))
    }
  } finally {
    await server.close()
  }
})

test('广告周期默认近30天，可独立选择五档周期', async()=>{
  const server = await createServer({server:{middlewareMode:true,hmr:{server:createHttpServer()}},appType:'custom'})
  try {
    const {default:Picker} = await server.ssrLoadModule('/src/hub/AdRangePicker.vue')
    for (const modelValue of [undefined,7,30,90,180,365]) {
      const html = await renderToString(h(Picker,{modelValue}))
      const radios = html.match(/<input[^>]+type="radio"[^>]*>/g)
      assert.equal(radios.length,5)
      const checked = radios.filter(input=>input.includes('checked'))
      assert.equal(checked.length,1)
      assert.ok(checked[0].includes('value="'+(modelValue??30)+'"'))
    }
  } finally {
    await server.close()
  }
})
