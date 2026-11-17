import test from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'vite'
import {createServer as createHttpServer} from 'node:http'
import {h} from 'vue'
import {renderToString} from 'vue/server-renderer'

test('history cancellation targets queued items and respects permissions and pending state',async()=>{
 const transport=createHttpServer()
 const server=await createServer({server:{middlewareMode:true,hmr:{server:transport}},appType:'custom'})
 try{
  const {default:History}=await server.ssrLoadModule('/src/hub/MatrixRunHistory.vue')
  const queued={id:10,environment_id:1,environment_name:'女装3',status:'queued',collection_status:'not_requested'}
  const run={id:55,status:'queued',created_at:'2026-11-17T01:48:33Z',tasks:['shop.collect'],items:[queued]}
  const base={scope:{id:1,name:'女装3'},runs:[run],total:1,page:1,loading:false,error:'',scrollTop:0,canManage:()=>true}
  const render=change=>renderToString(h(History,{...base,...change}))
  const cancelLabel='aria-label="取消女装3的排队任务 #55"'
  assert.ok((await render({})).includes(cancelLabel))
  assert.ok(!(await render({canManage:()=>false})).includes(cancelLabel))
  assert.ok(!(await render({runs:[{...run,items:[{...queued,status:'running'}]}]})).includes(cancelLabel))
  assert.ok(!(await render({runs:[{...run,stop_requested:true}]})).includes(cancelLabel))
  const pending=await render({busy:true,cancellingItemId:10})
  assert.match(pending,/<button[^>]*disabled[^>]*aria-label="取消女装3的排队任务 #55"[^>]*>取消中…/)
  const mixed=await render({runs:[{...run,status:'running',items:[{...queued,id:11,environment_name:'女装4',status:'running'},queued]}]})
  assert.equal((mixed.match(/aria-label="取消/g)||[]).length,1)
  assert.ok(mixed.includes(cancelLabel))
 }finally{await server.close()}
})
