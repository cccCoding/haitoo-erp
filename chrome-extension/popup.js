import {request} from './api.js'
const bind=document.querySelector('#bind'), bound=document.querySelector('#bound')
const message=document.querySelector('#error'), input=document.querySelector('input')
const {session}=await chrome.storage.local.get('session')
if(session){
  bind.hidden=true
  bound.hidden=false
  bound.querySelector('p').textContent=session.name+' · '+session.web
}
function address(value) {
  const u=new URL(value)
  if (u.protocol!=='https:' && !(u.protocol==='http:' && ['localhost','127.0.0.1'].includes(u.hostname))) throw Error('ERP 地址不安全')
  return u
}
bind.querySelector('button').onclick=async()=>{
  try {
    const {api,web,code}=JSON.parse(input.value.trim())
    const server=address(api), client=address(web)
    if(!await chrome.permissions.request({origins:[server.protocol+'//'+server.hostname+'/*']})) throw Error('未允许访问 ERP')
    const result=await request({api,token:code},'pair','POST')
    await chrome.storage.local.set({session:{api,web:client.origin,token:result.token,name:result.name}})
    location.reload()
  } catch(e) {message.textContent=e instanceof SyntaxError?'请输入完整授权码':e.message}
}
bound.querySelector('button').onclick=async()=>{
  try {await request(session,'session','DELETE')}
  catch {message.textContent='本机已退出。若网络异常，请在 ERP 撤销全部授权。'}
  await chrome.storage.local.remove('session')
  bound.hidden=true
  bind.hidden=false
}
