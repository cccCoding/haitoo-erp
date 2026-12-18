// 同一扩展的隔离环境中只安装一次，避免多次打开弹窗触发重复采集。
if (!globalThis.tkTransferInstalled) {
  globalThis.tkTransferInstalled=true
  // 仅转发允许的操作，凭据只保存在扩展内。
  window.addEventListener('message',async event=>{
    if(!chrome.runtime?.id)return
    if(event.source!==window || event.origin!==location.origin || typeof event.data?.id!=='string')return
    const {type,id,url,action,batchId}=event.data
    let command
    if(type==='tk-image-request' && typeof url==='string')command={type:'tk-image',url}
    else if(type==='tk-capture-request' && ['start','stop'].includes(action))command={type:action,batchId}
    else return
    let result
    try{result=await chrome.runtime.sendMessage(command)}
    catch{result={error:'请检查插件授权并刷新 ERP 页面'}}
    window.postMessage({type:type.replace('-request','-result'),id,...result},location.origin)
  })
}
document.documentElement.setAttribute('data-tk-transfer','1')
document.documentElement.setAttribute('data-tk-capture','1')
document.documentElement.hasAttribute('data-tk-capture')
