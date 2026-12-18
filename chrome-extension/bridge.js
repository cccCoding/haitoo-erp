function pattern(value) {
  const u=new URL(value)
  if (u.protocol!=='https:' && !(u.protocol==='http:' && ['localhost','127.0.0.1'].includes(u.hostname))) throw Error('ERP 地址不安全')
  return u.protocol+'//'+u.hostname+'/*'
}
export function permissions({api,web}){
  return {origins:[...new Set([pattern(api),pattern(web),'https://*.ibyteimg.com/*','https://*.tiktokcdn.com/*'])]}
}

// 动态注册只覆盖后续导航，更新扩展或绑定时也要连接已经打开的 ERP 页。
export async function register(web){
  const origin=new URL(web).origin
  const script={id:'tk-transfer', matches:[pattern(web)], js:['transfer.js']}
  const registered=()=>chrome.scripting.getRegisteredContentScripts({ids:[script.id]})
  if(!(await registered()).length){
    try{await chrome.scripting.registerContentScripts([script])}
    catch(e){
      // 弹窗与后台可能同时恢复注册。
      if(!(await registered()).length)throw e
      await chrome.scripting.updateContentScripts([script])
    }
  }else await chrome.scripting.updateContentScripts([script])
  const tabs=await chrome.tabs.query({url:script.matches})
  const targets=tabs.filter(tab=>tab.url && new URL(tab.url).origin===origin && !tab.discarded)
  const results=await Promise.allSettled(targets.map(tab=>
    chrome.scripting.executeScript({target:{tabId:tab.id},files:script.js})))
  return {connected:results.filter(r=>r.status==='fulfilled' && r.value?.[0]?.result===true).length,total:targets.length}
}

export async function restoreBridge(){
  const {session}=await chrome.storage.local.get('session')
  if(session && await chrome.permissions.contains(permissions(session)))await register(session.web)
}
