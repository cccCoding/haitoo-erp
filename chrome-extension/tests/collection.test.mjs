import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import vm from 'node:vm'

const load = name => readFileSync(new URL('../'+name,import.meta.url),'utf8')
const parse = vm.runInNewContext(load('parser.js')+'; readTkProduct')
// 取自四个 MY 分享页的真实序号、规格顺序和重叠关系。测试不保留跟踪参数或图片文件。
const samples = [
  ['1737011286732538995',6,['A1']],
  ['1737091471569093747',9,['A1','A2','A3','A4','A5','A6','A7']],
  ['1736936765741171827',10,'1 2 3 4 6 7 8 9 11 14 15 16 17 18 21 22 23 24 25 26 27 28 31 32 33'.split(' ')],
  ['1737091584087983219',10,Array.from({length:12},(_,i)=>String(i+1))]
]
function fixture([id,count,labels]){
  const url=i=>'https://p16-oec-sg.ibyteimg.com/'+id+'/'+i+'.webp'
  const track={children:Array.from({length:count},(_,i)=>({dataset:{index:String(i)},querySelector:()=>null}))}
  const images=Array.from({length:count},(_,i)=>({
    src:url(i),parentElement:{innerText:(i+1)+' / '+count},closest:q=>q==='.slick-track'?track:null
  })).reverse()
  const row={children:[]}
  const sku=labels.map((alt,i)=>{
    const parentElement={innerText:alt,parentElement:row}
    row.children.push(parentElement)
    return {src:url(count-1+i),alt,parentElement}
  })
  const root={children:[{querySelector:()=>sku[0]},null,{querySelectorAll:()=>sku}]}
  const quantity={parentElement:{parentElement:{parentElement:root}}}
  images.push(...sku,{parentElement:{innerText:'评价'}})
  return {images,querySelector:q=>q==='h1'?{innerText:'商品标题'}:quantity}
}
for (const sample of samples) test(sample[0],()=>{
  const [id,count,labels]=sample
  const result=parse(fixture(sample),id)
  assert.equal(result.product_id,id)
  assert.equal(result.gallery.length,count)
  assert.ok(result.gallery[0].url.endsWith('/0.webp'))
  assert.equal(result.gallery.at(-1).url,result.sku[0].url)
  assert.deepEqual(Array.from(result.sku,x=>x.label),labels)
})
test('轮播共 11 页，末页无页码视频，保留前 10 张展示图',()=>{
  const doc=fixture(['1',11,['A']])
  const track=doc.images.shift().closest('.slick-track')
  track.children[10].querySelector=q=>q==='video'?{}:null
  const result=parse(doc,'1')
  assert.deepEqual(Array.from(result.gallery,x=>x.url),doc.images.slice(0,10).reverse().map(x=>x.src))
  assert.equal(result.sku[0].label,'A')
  doc.images.shift()
  assert.throws(()=>parse(doc,'1'),/未加载完整/)
})
test('视频在首位或中间时按原页码排序，轮播外的视频不能补缺页',()=>{
  const doc=fixture(['1',4,['A']])
  const track=doc.images[0].closest('.slick-track')
  doc.images.splice(3,1)
  doc.images.splice(1,1)
  doc.querySelectorAll=()=>[{},{}]
  assert.throws(()=>parse(doc,'1'),/未加载完整/)
  for (const i of [0,2]) track.children[i].querySelector=q=>q==='video'?{}:null
  assert.deepEqual(Array.from(parse(doc,'1').gallery,x=>x.url),[doc.images[1].src,doc.images[0].src])
})
test('拒绝缺页、未加载款式、空规格与缺失图片',()=>{
  const doc=fixture(samples[1])
  doc.images.shift()
  assert.throws(()=>parse(doc,'1'),/完整/)
  const partial=fixture(samples[1])
  partial.images[9].parentElement.parentElement.children.push({})
  assert.throws(()=>parse(partial,'1'),/不完整/)
  assert.throws(()=>parse(fixture(['1',3,[]]),'1'))
  const missing=fixture(samples[0])
  missing.images[6].src=''
  assert.throws(()=>parse(missing,'1'),/未加载/)
})

test('插件消息到采集提交，仅提交链接',async()=>{
  let listener,submitted,requests=[]
  const session={token:'test',api:'https://api.example.com'}
  const chrome={storage:{local:{setAccessLevel(){},get:async()=>({session})}},
    runtime:{onMessage:{addListener:cb=>{listener=cb}}}}
  const fetch=async(url,init)=>{
    assert.equal(init.credentials,'omit')
    requests.push(url)
    assert.equal(init.headers.Authorization,'Bearer test')
    if(url.endsWith('/items')){submitted=JSON.parse(init.body);return Response.json({id:1})}
    throw Error('未知请求')
  }
  vm.runInNewContext(load('api.js').replace('export ','')+load('worker.js').replace(/^import .*$/gm,''),
    {chrome,fetch,URL,crypto,AbortSignal})
  const product_id=samples[2][0],origin='https://www.tiktok.com'
  const run=type=>new Promise(resolve=>listener({type,product_id,body:parse(fixture(samples[2]),product_id)},
    {origin,url:origin+'/view/product/'+product_id+'?test=1'},resolve))
  assert.equal((await run('capture')).id,1)
  assert.equal(submitted.sku.length,25)
  assert.equal(submitted.gallery.length,10)
  assert.ok(submitted.sku[0].url.includes('ibyteimg.com'))
  assert.deepEqual(requests,[session.api+'/tk-collection/items'])
})

test('首次采集和再次打开已采集商品都只显示不可点击的状态',async()=>{
  const button={style:{}}, hint={style:{}}
  const shadow={querySelector:selector=>selector==='button'?button:hint}
  const document={createElement:()=>({style:{},attachShadow:()=>shadow}),documentElement:{append(){}}}
  const product_id=samples[0][0]
  let exists=false,focus
  const chrome={runtime:{sendMessage:async({type})=>{
    if(type==='claim')return {}
    if(type==='check')return {exists,id:exists?1:undefined}
    assert.equal(type,'capture')
    exists=true
    return {id:1,gallery:6,sku:1}
  }}}
  vm.runInNewContext(load('content.js'),{document,chrome,location:{pathname:'/view/product/'+product_id},
    tkPanel:()=>({}),readTkProduct:()=>parse(fixture(samples[0]),product_id),
    setInterval(){},window:{addEventListener:(_,cb)=>{focus=cb}}})
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(button.hidden,false)
  assert.equal(shadow.innerHTML.match(/<button\b/g).length,1)
  await button.onclick({isTrusted:true})
  assert.equal(button.hidden,true)
  assert.equal(hint.textContent,'已采集')
  await focus()
  assert.equal(button.hidden,true)
  assert.equal(hint.textContent,'已采集')
})

function batchFixture(){
  let batch, listener, alarm, removed
  const pages=[], posts=[], reports=[]
  let urls=[]
  const chrome={
    runtime:{getURL:path=>'chrome-extension://test/'+path,onMessage:{addListener:cb=>{listener=cb}}},
    storage:{
      local:{setAccessLevel(){},get:async()=>({session:{api:'https://erp.test',web:'https://erp.test',token:'test'}})},
      session:{get:async()=>({batch:structuredClone(batch)}),set:async data=>{batch=structuredClone(data.batch)}}
    },
    tabs:{create:async({active,windowId})=>{assert.equal(active,true);assert.equal(windowId,42);return {id:7}},update:async(id,{url})=>{assert.equal(id,7);pages.push(url)},
      onRemoved:{addListener:cb=>{removed=cb}}},
    alarms:{create(){},clear(){},onAlarm:{addListener:cb=>{alarm=cb}}}
  }
  const fetch=async(url,init)=>{
    if (url.endsWith('/start')) return Response.json({urls})
    if (url.endsWith('/report')) {
      reports.push(JSON.parse(init.body))
      return Response.json({ok:true})
    }
    if (url.endsWith('/items')) {
      posts.push(JSON.parse(init.body).product_id)
      return Response.json({exists:false})
    }
    return Response.json({exists:url.endsWith(samples[1][0])})
  }
  const source=['api.js','batch.js','worker.js'].map(load).join('\n').replace(/^import .*$/gm,'').replaceAll('export ','')
  vm.runInNewContext(source,{chrome,crypto,URL,fetch,AbortSignal,Date:{now:()=>batch?.deadline || 0}})
  const send=({text,...message},sender={tab:{windowId:42},frameId:0,origin:'https://erp.test',url:'https://erp.test/tk-collection'})=>{
    if (text) urls=text.split(/\s+/)
    return new Promise(resolve=>listener({batchId:'a'.repeat(32),...message},sender,resolve))
  }
  const page=(product_id,id=7)=>({tab:{id},frameId:0,documentId:product_id,origin:'https://www.tiktok.com',
    url:'https://www.tiktok.com/view/product/'+product_id})
  return {send,page,pages,posts,reports,state:()=>batch,timeout:()=>alarm({name:'tk-batch'}),removed}
}

test('马来西亚 Shop 两种链接与商品直链按 ID 去重并清除参数',async()=>{
  const {send,page,pages,state}=batchFixture()
  const shop='https://shop.tiktok.com/my/pdp/'
  const id=samples[0][0]
  const links=[shop+'baju-kurung/'+id+'?source=product_detail',shop+'123/#test',
    page(id).url,shop+id,shop+'shirt/123']
  await send({type:'start',text:links.join('\n')})
  assert.deepEqual(pages,[page(id).url])
  assert.deepEqual(state().items,[{id,url:page(id).url},{id:'123',url:page('123').url}])
})

test('拒绝无效的 Shop 路径和仿冒域名',async()=>{
  const shop='https://shop.tiktok.com/my/pdp/'
  for(const text of [shop+'shirt',shop+'shirt/0',shop+'a/b/123',shop.replace('.com/','.com.example.org/')+'123']){
    const {send,pages}=batchFixture()
    assert.match((await send({type:'start',text})).error,/不支持的商品链接/)
    assert.deepEqual(pages,[])
  }
})

test('批量任务自动查重、提交并在同一标签页继续，其他标签页保持手动',async()=>{
  const {send,page,pages,posts,reports,state}=batchFixture()
  const first=page(samples[0][0]), second=page(samples[1][0])
  const short='https://vt.tiktok.com/Test/'
  await send({type:'start',text:[first.url,first.url+'?a=1',short].join('\n')})
  assert.deepEqual(pages,[first.url])
  assert.equal((await send({type:'claim',product_id:samples[0][0]},page(samples[0][0],8))).key,undefined)
  for (const [i,sender] of [first,second].entries()) {
    const document=fixture(samples[i])
    const shadow={querySelector:()=>({style:{}})}
    document.createElement=()=>({style:{},attachShadow:()=>shadow})
    document.documentElement={append(){}}
    vm.runInNewContext(load('parser.js')+load('content.js'),{document,location:new URL(sender.url),
      chrome:{runtime:{sendMessage:m=>send(m,sender)}},window:{addEventListener(){}},setInterval(){}})
    await new Promise(resolve=>setImmediate(resolve))
    assert.equal(state().index,i+1)
  }
  assert.deepEqual(pages,[first.url,short])
  assert.deepEqual(posts,[samples[0][0]])
  assert.deepEqual(reports.map(r=>[r.index,r.status,r.product_id]),[[0,'saved',samples[0][0]],[1,'skipped',samples[1][0]]])
  assert.equal(state().status,'已完成')
})

test('拒绝无效链接，失败和超时继续，迟到或停止后的消息无效',async()=>{
  const {send,page,pages,state,timeout,reports}=batchFixture()
  assert.ok((await send({type:'start',text:'https://tiktok.com.example.org/view/product/1'})).error)
  const text=['1','2','3'].map(id=>page(id).url).join(' ')
  await send({type:'start',text})
  assert.ok((await send({type:'start',text})).error)
  const {key}=await send({type:'claim',product_id:'1'},page('1'))
  const failure={type:'finish',product_id:'1',key,error:'未找到规格'}
  await Promise.all([send(failure,page('1')),send(failure,page('1'))])
  assert.equal(state().index,1)
  await timeout()
  assert.equal(reports.filter(r=>r.status==='failed').length,2)
  assert.equal(pages.length,3)
  const claim=await send({type:'claim',product_id:'3'},page('3'))
  await send({type:'stop'})
  assert.match((await send({type:'check',product_id:'3',key:claim.key},page('3'))).error,/停止/)
  assert.equal(state().index,2)
})

test('关闭专用标签页停止队列',async()=>{
  const {send,page,state,removed}=batchFixture()
  await send({type:'start',text:page('1').url})
  await removed(8)
  assert.equal(state().tab,7)
  await removed(7)
  assert.equal(state().tab,null)
})

test('转存只允许已绑定的 ERP 顶层页面下载 TK 图片，不传凭据',async()=>{
  let listener
  const web='https://erp.example.com'
  const chrome={storage:{local:{setAccessLevel(){},get:async()=>({session:{web}})}},
    runtime:{onMessage:{addListener:cb=>{listener=cb}}}}
  const fetch=async(src,init)=>{
    assert.equal(init.credentials,'omit')
    assert.equal(init.redirect,'error')
    assert.equal(init.headers,undefined)
    return new Response('abc')
  }
  vm.runInNewContext(load('worker.js').replace(/^import .*$/gm,''),{chrome,fetch,URL,AbortSignal,btoa})
  const run=(origin,url,frameId=0)=>new Promise(resolve=>listener({type:'tk-image',url},
    {origin,url:origin+'/tk-collection',frameId},resolve))
  const url='https://img.ibyteimg.com/a.png'
  assert.ok((await run('https://example.com',url)).error)
  assert.ok((await run(web,'https://example.com/a.png')).error)
  assert.ok((await run(web,url,1)).error)
  assert.equal((await run(web,url)).data,btoa('abc'))
})

test('批量采集只允许绑定 ERP 的顶层页面操作指定批次',async()=>{
  const {send,page,pages,reports}=batchFixture()
  const start={type:'start',text:page('1').url}
  for(const sender of [page('1'),{frameId:1,origin:'https://erp.test',url:'https://erp.test/'}])
    assert.ok((await send(start,sender)).error)
  assert.ok((await send({...start,batchId:'../'})).error)
  assert.equal(pages.length,0)
  await send(start)
  assert.ok((await send({type:'stop',batchId:'b'.repeat(32)})).error)
  await send({type:'stop'})
  assert.equal(reports[0].status,'stopped')
})

test('首次绑定合并申请权限，已有授权可直接注册 ERP 脚本',async()=>{
  assert.doesNotMatch(load('popup.html'),/textarea|启用 ERP 图片转存|开始采集/)
  for (const existing of [false,true]){
    const config={api:'https://api.test',web:'https://erp.test',code:'test'}
    const scripts=[],origins=[],nodes=new Map()
    function querySelector(key){
      if(!nodes.has(key))nodes.set(key,{querySelector,value:JSON.stringify(config)})
      return nodes.get(key)
    }
    const chrome={
      storage:{local:{get:async()=>({session:existing?config:null}),set:async()=>{}}},
      permissions:{contains:async()=>true,request:async data=>{origins.push(...data.origins);return true}},
      tabs:{query:async()=>[]},scripting:{getRegisteredContentScripts:async()=>[],registerContentScripts:async list=>scripts.push(...list)}
    }
    const source=load('bridge.js').replaceAll('export ','')+load('popup.js').replace(/^import .*$/gm,'')
    await vm.runInNewContext('(async()=>{'+source+'})()',{chrome,URL,document:{querySelector},
      location:{reload(){}},request:async()=>({name:'user',token:'test'})})
    if(!existing){
      await querySelector('button').onclick()
      assert.deepEqual(origins,['https://api.test/*','https://erp.test/*','https://*.ibyteimg.com/*','https://*.tiktokcdn.com/*'])
    }else assert.equal(querySelector('#bind').hidden,true)
    assert.equal(scripts[0].js[0],'transfer.js')
    assert.equal(scripts[0].matches[0],'https://erp.test/*')
  }
})

test('更新与启动恢复 ERP 连接，仅注入同源且已打开的页面，未授权时不注入',async()=>{
  const web='http://localhost:5173',targets=[],events={},scripts=[]
  let allowed=true
  const chrome={
    storage:{local:{setAccessLevel(){},get:async()=>({session:{web,api:'http://localhost:8001'}})}},
    runtime:{onInstalled:{addListener:f=>events.install=f},onStartup:{addListener:f=>events.start=f},
      onMessage:{addListener(){}}},
    permissions:{contains:async()=>allowed},
    tabs:{query:async()=>[{id:1,url:web+'/tk-collection'},{id:2,url:'http://localhost:5174/'},
      {id:3,url:web,discarded:true},{id:4,url:web}]},
    scripting:{getRegisteredContentScripts:async()=>scripts,
      registerContentScripts:async list=>scripts.push(...list),updateContentScripts:async()=>{},
      executeScript:async({target,files})=>{
        targets.push([target.tabId,files[0]])
        if(target.tabId===4)throw Error('标签页已关闭')
      }}
  }
  const source=load('bridge.js').replaceAll('export ','')+load('worker.js').replace(/^import .*$/gm,'')
  vm.runInNewContext(source,{chrome,URL})
  for(const action of [events.install,events.start]){
    action()
    await new Promise(resolve=>setImmediate(resolve))
  }
  assert.equal(scripts.length,1)
  assert.deepEqual(targets,[[1,'transfer.js'],[4,'transfer.js'],[1,'transfer.js'],[4,'transfer.js']])
  allowed=false
  events.start()
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(targets.length,4)
})

test('反复打开插件只转发一次重试请求，旧页面标记不影响重新连接',async()=>{
  const attrs=new Map([['data-tk-capture','1']]),listeners=[],sent=[],responses=[]
  const location={origin:'https://erp.test'}
  const window={addEventListener:(_,fn)=>listeners.push(fn),postMessage:r=>responses.push(r)}
  const chrome={runtime:{id:'test',sendMessage:async m=>{sent.push(m);return {}}}}
  const context=vm.createContext({window,location,chrome,document:{documentElement:{setAttribute:(k,v)=>attrs.set(k,v),hasAttribute:k=>attrs.has(k)}}})
  for(let i=0;i<3;i++){
    assert.equal(vm.runInContext(load('transfer.js'),context),true)
    if(i===0)attrs.delete('data-tk-capture')
  }
  assert.equal(listeners.length,1)
  assert.equal(attrs.get('data-tk-transfer'),'1')
  const event={source:window,origin:location.origin,data:{type:'tk-capture-request',id:'123',action:'start',batchId:'a'.repeat(32)}}
  await listeners[0](event)
  chrome.runtime.id=undefined
  await listeners[0](event)
  assert.equal(sent.length,1)
  assert.equal(sent[0].batchId,event.data.batchId)
  assert.equal(responses.length,1)
})
