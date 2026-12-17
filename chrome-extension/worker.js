import {batchMessage} from './batch.js'
import {request} from './api.js'

chrome.storage.local.setAccessLevel({accessLevel:'TRUSTED_CONTEXTS'})

async function handle(message, sender) {
  const {type,product_id,body,key}=message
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
