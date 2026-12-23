import {request} from './api.js'
// 只在扩展后台修改队列。弹窗关闭、Service Worker 休眠后仍可继续。
const save = batch => chrome.storage.session.set({batch})
const alarmName = 'tk-batch'
let pending = Promise.resolve()
function update(action) {
  const next = pending.then(async()=>{
    const {batch} = await chrome.storage.session.get('batch')
    return action(batch)
  })
  pending = next.catch(()=>{})
  return next
}

function links(text) {
  const unique = new Map()
  for (const value of text.trim().split(/\s+/).filter(Boolean)) {
    let url
    try { url = new URL(value) } catch {}
    const main = ['www.tiktok.com','tiktok.com'].includes(url?.hostname)
    const shop = url?.hostname==='shop.tiktok.com'
    const product = shop
      ? /^\/my\/pdp(?:\/[^/]+)?\/([1-9]\d{0,31})\/?$/
      : /^\/view\/product\/([1-9]\d{0,31})\/?$/
    const id = (main || shop) && url.pathname.match(product)?.[1]
    const short = ['vt.tiktok.com','vm.tiktok.com'].includes(url?.hostname)
      ? /^\/[\w-]+\/?$/.test(url.pathname)
      : main && /^\/t\/[\w-]+\/?$/.test(url.pathname)
    if (!url || url.protocol!=='https:' || url.port || url.username || url.password ||
        !(id || short)) throw Error('不支持的商品链接：'+value.slice(0,80))
    const key = id || url.origin+url.pathname
    const target = id ? 'https://www.tiktok.com/view/product/'+id : url.href
    if (!unique.has(key)) unique.set(key,{url:target,id:id || null})
  }
  if (!unique.size) throw Error('请粘贴 TK 商品链接')
  return [...unique.values()]
}

async function report(batch,status,error='',product_id) {
  const {session}=await chrome.storage.local.get('session')
  if (!session) throw Error('请先绑定 ERP')
  await request(session,'batches/'+batch.batchId+'/report','POST',{
    index:batch.index,status,error:error.slice(0,300),product_id
  })
}

async function stop(batch, status) {
  batch.status = status
  batch.tab = null
  await save(batch)
  await chrome.alarms.clear(alarmName)
  if(batch.index<batch.items.length && batch.batchId)
    await report(batch,'stopped',status).catch(()=>{}) // 离线或授权失效时 ERP 按最后回报时间标记中断
}

async function advance(batch, result, error, productId) {
  if (result) {
    try {await report(batch,result,error,productId)}
    catch {return stop(batch,'结果同步失败，已停止')}
    batch.index++
  }
  if (batch.index===batch.items.length) return stop(batch,'已完成')
  batch.key = crypto.randomUUID()
  batch.document = null
  batch.deadline = Date.now()+120000
  await chrome.alarms.create(alarmName,{when:batch.deadline})
  await save(batch)
  try {
    await chrome.tabs.update(batch.tab,{url:batch.items[batch.index].url})
  } catch {
    await stop(batch,'无法打开采集页，已停止')
  }
}

function owns(batch, sender, key) {
  return batch?.tab!=null && batch.tab===sender.tab?.id &&
    batch.key===key && batch.document===sender.documentId
}

export function batchMessage(message,sender) {
  const {type,key,product_id} = message
  return update(async batch=>{
    if (type==='clear' && sender.url===chrome.runtime.getURL('popup.html')) {
      if (batch?.tab!=null) await stop(batch,'已退出授权')
      await chrome.storage.session.remove('batch')
      return {}
    }
    if (['start','stop','clear'].includes(type)) {
      const {session}=await chrome.storage.local.get('session')
      const {batchId}=message
      if (!session?.web || typeof batchId!=='string' || sender.frameId!==0 || sender.origin!==session.web ||
          new URL(sender.url).origin!==session.web || !/^[a-f0-9]{32}$/.test(batchId) || type==='clear')
        throw Error('请先在插件中绑定当前 ERP')
      if (type==='stop') {
        if(batch?.tab==null || batch.batchId!==batchId) throw Error('请在发起采集的浏览器中停止')
        await stop(batch,'已手动停止')
        return {}
      }
      if (batch?.tab!=null) throw Error('已有任务正在运行')
      const {urls}=await request(session,'batches/'+batchId+'/start','POST')
      try {
        const items=links(urls.join('\n'))
        const tab=await chrome.tabs.create({url:'about:blank',active:true,windowId:sender.tab.windowId})
        await advance({batchId,items,tab:tab.id,index:0,status:'采集中'})
      } catch(e) {
        await report({batchId,index:0},'stopped',e.message).catch(()=>{})
        throw e
      }
      return {}
    }
    if (batch?.tab==null || batch.tab!==sender.tab?.id || sender.frameId!==0) {
      if (key) throw Error('采集已停止')
      return {}
    }
    if (type==='claim' && !batch.document) {
      const expected = batch.items[batch.index].id
      if (expected && expected!==product_id) {
        await advance(batch,'failed','跳转后的商品 ID 不匹配')
        return {}
      }
      batch.document = sender.documentId
      await save(batch)
      return {key:batch.key}
    }
    if (!owns(batch,sender,key)) throw Error('该条采集任务已结束')
    if (type==='finish') {
      if (message.authError) await stop(batch,'授权异常，已停止')
      else if (message.error) await advance(batch,'failed',message.error,product_id)
      else await advance(batch,message.exists?'skipped':'saved',undefined,product_id)
    }
    return {}
  })
}

chrome.tabs.onRemoved.addListener(id=>update(batch=>{
  if (batch?.tab===id) return stop(batch,'采集页已关闭，已停止')
}))
chrome.alarms.onAlarm.addListener(alarm=>{
  if (alarm.name===alarmName) return update(batch=>{
    if (batch?.tab!=null && Date.now()>=batch.deadline)
      return advance(batch,'failed','超时，请检查链接、登录状态或页面验证')
  })
})
