import {restoreBridge} from './bridge.js'
import {batchMessage} from './batch.js'
import {request} from './api.js'

chrome.storage.local.setAccessLevel({accessLevel:'TRUSTED_CONTEXTS'})

async function handle(message, sender) {
  const {type,product_id,body,key}=message
  if(type==="tk-image") return downloadForERP(message.url,sender)
  if (["start","stop","clear"].includes(type)) return batchMessage(message,sender)
  if (!/^https:\/\/(www\.)?tiktok\.com$/.test(sender.origin) ||
      new URL(sender.url).pathname.replace(/\/$/,'')!=='/view/product/'+product_id ||
      !/^[1-9]\d{0,31}$/.test(product_id)) throw Error('商品页面无效')
  if (type==="claim" || type==="finish") return batchMessage(message,sender)
  if (key) await batchMessage(message,sender)
  const {session}=await chrome.storage.local.get('session')
  if (!session) throw Error('请先在 Chrome 插件中绑定 ERP')
  if (type==='check') return request(session,'check?product_id='+product_id)
  if (type!=='capture' || product_id!==body.product_id) throw Error('商品已切换')
  for (const pic of [...body.gallery,...body.sku]) {
    const url = new URL(pic.url)
    if (url.protocol !== 'https:' || !/\.(ibyteimg|tiktokcdn)\.com$/.test(url.hostname))
      throw Error('不支持的商品图片域名')
  }
  return request(session,'items','POST',body)
}

chrome.runtime.onMessage.addListener((message,sender,respond)=>{
  handle(message,sender).then(respond,e=>respond({authError:e.authError,error:e.message==='Failed to fetch'?'网络请求失败，请检查 ERP 地址和访问权限':e.message}))
  return true
})

async function downloadForERP(url,sender) {
  const {session}=await chrome.storage.local.get('session')
  if(!session || sender.frameId!==0 || sender.origin!==session.web || new URL(sender.url).origin!==session.web)
    throw Error('请先绑定当前 ERP 并刷新页面')
  const src=new URL(url)
  if(src.protocol!=='https:' || src.username || src.password || src.port ||
     !/\.(ibyteimg|tiktokcdn)\.com$/.test(src.hostname)) throw Error('不支持的图片域名')
  const res=await fetch(src,{credentials:'omit',redirect:'error',referrerPolicy:'no-referrer',signal:AbortSignal.timeout(24000)})
  if(!res.ok)throw Error('图片下载失败，请检查链接是否失效')
  const reader=res.body.getReader()
  let size=0,binary=''
  while(true){
    const {done,value}=await reader.read()
    if(done)break
    size+=value.length
    if(size>3145728){await reader.cancel();throw Error('图片超过 3 MiB')}
    for(let i=0;i<value.length;i+=8192)binary+=String.fromCharCode(...value.subarray(i,i+8192))
  }
  return {data:btoa(binary)}
}

function reconnect(){
  restoreBridge().catch(e=>console.warn('恢复 ERP 页面连接失败',e.message))
}
chrome.runtime.onInstalled?.addListener(reconnect)
chrome.runtime.onStartup?.addListener(reconnect)
