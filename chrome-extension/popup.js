import {permissions,register} from './bridge.js'
import {request} from './api.js'
const bind=document.querySelector('#bind'), bound=document.querySelector('#bound')
const message=document.querySelector('#error'), input=document.querySelector('input')
const button=bind.querySelector('button')
const {session}=await chrome.storage.local.get('session')

if(session){
  bound.hidden=false
  bound.querySelector('p').textContent=session.name+' · '+session.web
  input.hidden=true
  button.textContent='更新授权'
  bind.querySelector('p').textContent='请允许访问已绑定的 ERP 和 TK 图片域名，完成后刷新 ERP 页面。'
  try{
    if(await chrome.permissions.contains(permissions(session))){
      const {connected,total}=await register(session.web)
      document.querySelector('#connection').textContent=!total
        ?'请打开上方地址对应的 ERP 页面。'
        :connected===total?'已连接 '+connected+' 个 ERP 页面，可返回商品采集箱重试。'
        :'部分页面未连接，请检查插件的网站访问权限并刷新 ERP 页面。'
      bind.hidden=true
    }
  }catch(e){message.textContent=e.message}
}
button.onclick=async()=>{
  button.disabled=true
  try {
    const config=session || JSON.parse(input.value.trim())
    if(!await chrome.permissions.request(permissions(config))) throw Error('未允许访问 ERP 和 TK 图片域名')
    const {api,web,code}=config
    if(!session){
      const result=await request({api,token:code},'pair','POST')
      await chrome.storage.local.set({session:{api,web:new URL(web).origin,token:result.token,name:result.name}})
    }
    await register(web)
    location.reload()
  } catch(e) {message.textContent=e instanceof SyntaxError?'请输入完整授权码':e.message}
  finally{button.disabled=false}
}
document.querySelector('#logout').onclick=async()=>{
  await chrome.runtime.sendMessage({type:'clear'})
  await chrome.storage.local.remove('session')
  await chrome.scripting.unregisterContentScripts({ids:['tk-transfer']}).catch(()=>{})
  try {await request(session,'session','DELETE')}
  catch {alert('本机已退出。若网络异常，请在 ERP 撤销全部授权。')}
  location.reload()
}
