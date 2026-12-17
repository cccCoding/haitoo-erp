import {request} from './api.js'
const bind=document.querySelector('#bind'), bound=document.querySelector('#bound')
const message=document.querySelector('#error'), input=document.querySelector('input')
const button=bind.querySelector('button')
const {session}=await chrome.storage.local.get('session')

function pattern(value) {
  const u=new URL(value)
  if (u.protocol!=='https:' && !(u.protocol==='http:' && ['localhost','127.0.0.1'].includes(u.hostname))) throw Error('ERP 地址不安全')
  return u.protocol+'//'+u.hostname+'/*'
}
function permissions({api,web}){
  return {origins:[...new Set([pattern(api),pattern(web),'https://*.ibyteimg.com/*','https://*.tiktokcdn.com/*'])]}
}
async function register(web){
  const script={id:'tk-transfer', matches:[pattern(web)], js:['transfer.js']}
  if((await chrome.scripting.getRegisteredContentScripts({ids:[script.id]})).length)
    await chrome.scripting.updateContentScripts([script])
  else await chrome.scripting.registerContentScripts([script])
}
if(session){
  bound.hidden=false
  bound.querySelector('p').textContent=session.name+' · '+session.web
  input.hidden=true
  button.textContent='更新授权'
  bind.querySelector('p').textContent='请允许访问已绑定的 ERP 和 TK 图片域名，完成后刷新 ERP 页面。'
  try{
    if(await chrome.permissions.contains(permissions(session))){
      await register(session.web)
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
    await register(web)
    if(!session){
      const result=await request({api,token:code},'pair','POST')
      await chrome.storage.local.set({session:{api,web:new URL(web).origin,token:result.token,name:result.name}})
    }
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
