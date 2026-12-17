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
document.querySelector('#logout').onclick=async()=>{
  await chrome.runtime.sendMessage({type:'clear'})
  try {await request(session,'session','DELETE')}
  catch {message.textContent='本机已退出。若网络异常，请在 ERP 撤销全部授权。'}
  await chrome.storage.local.remove('session')
  bound.hidden=true
  bind.hidden=false
}

if (session) {
  const links=document.querySelector('textarea')
  const start=document.querySelector('#start'), stop=document.querySelector('#stop')
  const retry=document.querySelector('#retry')
  function render(batch) {
    const running=batch?.tab!=null
    links.hidden=start.hidden=running
    stop.hidden=!running
    document.querySelector('#progress').textContent=batch
      ? `${batch.status} · 已处理 ${batch.index}/${batch.items.length}\n新增 ${batch.saved} · 已采集 ${batch.skipped} · 失败 ${batch.errors.length}` : ''
    document.querySelector('#errors').textContent=batch?.errors.map(x=>x.error+'\n'+x.url).join('\n') || ''
    retry.hidden=running || !batch || (!batch.errors.length && batch.index===batch.items.length)
    retry.onclick=()=>{links.value=[...batch.errors,...batch.items.slice(batch.index)].map(x=>x.url).join('\n')}
  }
  async function command(type) {
    message.textContent=''
    start.disabled=true
    try {
      const reply=await chrome.runtime.sendMessage({type,text:links.value})
      if (reply.error) throw Error(reply.error)
      links.value=''
    } catch(e) {message.textContent=e.message}
    finally {start.disabled=false}
  }
  start.onclick=()=>command('start')
  stop.onclick=()=>command('stop')
  chrome.storage.session.onChanged.addListener(({batch})=>{if(batch) render(batch.newValue)})
  render((await chrome.storage.session.get('batch')).batch)
}
