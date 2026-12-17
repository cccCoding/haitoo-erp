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
    const id = url?.pathname.match(/^\/view\/product\/([1-9]\d{0,31})\/?$/)?.[1]
    const main = ['www.tiktok.com','tiktok.com'].includes(url?.hostname)
    const short = ['vt.tiktok.com','vm.tiktok.com'].includes(url?.hostname)
      ? /^\/[\w-]+\/?$/.test(url.pathname)
      : main && /^\/t\/[\w-]+\/?$/.test(url.pathname)
    if (!url || url.protocol!=='https:' || url.port || url.username || url.password ||
        !(main && id || short)) throw Error('不支持的商品链接：'+value.slice(0,80))
    const key = id || url.origin+url.pathname
    if (!unique.has(key)) unique.set(key,{url:url.href,id:id || null})
  }
  if (!unique.size) throw Error('请粘贴 TK 商品链接')
  return [...unique.values()]
}

async function stop(batch, status) {
  batch.status = status
  batch.tab = null
  await save(batch)
  await chrome.alarms.clear(alarmName)
}

async function advance(batch, result, error) {
  if (result) {
    if (error) batch.errors.push({url:batch.items[batch.index].url,error})
    else batch[result]++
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
    if (sender.url===chrome.runtime.getURL('popup.html')) {
      if (type==='start') {
        if (batch?.tab!=null) throw Error('已有任务正在运行')
        if (!(await chrome.storage.local.get('session')).session) throw Error('请先绑定 ERP')
        const items = links(message.text)
        const tab = await chrome.tabs.create({url:'about:blank'})
        await advance({items,tab:tab.id,index:0,saved:0,skipped:0,errors:[],status:'采集中'})
      } else if (type==='stop' && batch?.tab!=null) await stop(batch,'已停止')
      else if (type==='clear') {
        await chrome.storage.session.remove('batch')
        await chrome.alarms.clear(alarmName)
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
      else if (message.error) await advance(batch,'failed',message.error)
      else await advance(batch,message.exists?'skipped':'saved')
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
