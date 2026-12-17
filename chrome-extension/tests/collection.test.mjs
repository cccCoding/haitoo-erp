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
  const images=Array.from({length:count},(_,i)=>({src:url(i),parentElement:{innerText:(i+1)+' / '+count}})).reverse()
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
  const pages=[], posts=[]
  const chrome={
    runtime:{getURL:path=>'chrome-extension://test/'+path,onMessage:{addListener:cb=>{listener=cb}}},
    storage:{
      local:{setAccessLevel(){},get:async()=>({session:{api:'https://erp.test',token:'test'}})},
      session:{get:async()=>({batch:structuredClone(batch)}),set:async data=>{batch=structuredClone(data.batch)}}
    },
    tabs:{create:async()=>({id:7}),update:async(id,{url})=>{assert.equal(id,7);pages.push(url)},
      onRemoved:{addListener:cb=>{removed=cb}}},
    alarms:{create(){},clear(){},onAlarm:{addListener:cb=>{alarm=cb}}}
  }
  const fetch=async(url,init)=>{
    if (url.endsWith('/items')) {
      posts.push(JSON.parse(init.body).product_id)
      return Response.json({exists:false})
    }
    return Response.json({exists:url.endsWith(samples[1][0])})
  }
  const source=['api.js','batch.js','worker.js'].map(load).join('\n').replace(/^import .*$/gm,'').replaceAll('export ','')
  vm.runInNewContext(source,{chrome,crypto,URL,fetch,AbortSignal,Date:{now:()=>batch?.deadline || 0}})
  const send=(message,sender={url:chrome.runtime.getURL('popup.html')})=>new Promise(resolve=>listener(message,sender,resolve))
  const page=(product_id,id=7)=>({tab:{id},frameId:0,documentId:product_id,origin:'https://www.tiktok.com',
    url:'https://www.tiktok.com/view/product/'+product_id})
  return {send,page,pages,posts,state:()=>batch,timeout:()=>alarm({name:'tk-batch'}),removed}
}

test('批量任务自动查重、提交并在同一标签页继续，其他标签页保持手动',async()=>{
  const {send,page,pages,posts,state}=batchFixture()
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
  assert.deepEqual([state().saved,state().skipped,state().status],[1,1,'已完成'])
})

test('拒绝无效链接，失败和超时继续，迟到或停止后的消息无效',async()=>{
  const {send,page,pages,state,timeout}=batchFixture()
  assert.ok((await send({type:'start',text:'https://tiktok.com.example.org/view/product/1'})).error)
  const text=['1','2','3'].map(id=>page(id).url).join(' ')
  await send({type:'start',text})
  assert.ok((await send({type:'start',text})).error)
  const {key}=await send({type:'claim',product_id:'1'},page('1'))
  const failure={type:'finish',product_id:'1',key,error:'未找到规格'}
  await Promise.all([send(failure,page('1')),send(failure,page('1'))])
  assert.equal(state().index,1)
  await timeout()
  assert.equal(state().errors.length,2)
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
