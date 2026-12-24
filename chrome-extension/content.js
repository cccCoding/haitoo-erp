;(() => {
  const host = document.createElement('div')
  host.style.cssText = 'position:fixed;right:20px;top:32%;z-index:2147483647'
  const shadow = host.attachShadow({mode:'closed'})
  shadow.innerHTML = `<style>
    div{display:grid;justify-items:end;gap:6px;font:13px/1.5 system-ui;color:#fff}
    button,span{border:0;border-radius:12px;background:#162b47;color:white;padding:10px 16px;box-shadow:0 4px 18px #0002}
    button{cursor:pointer;background:#1766e7;font-size:15px;font-weight:600}
    button:disabled{cursor:default}button:hover{filter:brightness(1.12)}
    span{max-width:225px}span:empty{display:none}
  </style><div><button>采集商品</button><span role="status"></span></div>`
  document.documentElement.append(host)
  const button = shadow.querySelector('button'), hint = shadow.querySelector('span')
  const id = () => tkProductId(location)
  const shop = location.origin==='https://shop.tiktok.com'
  const wait = ms => new Promise(resolve=>setTimeout(resolve, ms))
  let current, busy = false, revision = 0
  async function send(type, body, key) {
    const reply = await chrome.runtime.sendMessage({type, product_id:current, body, key})
    if (!reply || reply.error) throw Object.assign(Error(reply?.error || '插件连接中断，请刷新'),{authError:reply?.authError})
    return reply
  }
  function show(text, note='', disabled=false, color='#1766e7') {
    button.hidden = false
    hint.style.background = ''
    button.textContent = text
    hint.textContent = note
    button.disabled = disabled
    button.style.background = color
  }
  function done() {
    button.hidden = true
    hint.textContent = '已采集'
    hint.style.background = '#087965'
  }
  async function parse() {
    let opened = false, error = Error('未找到规格选项')
    const product = current
    try {
      for (let step=0;step<32;step++) {
        if (product !== id()) throw Error('商品已切换')
        if (shop) {
          try { return readShopProduct(document, product) } catch (e) { error=e }
        } else if (!tkPanel(document)) {
          const later = [...document.querySelectorAll('button')].find(b=>/^(以后再说|Not now|Maybe later|Nanti)$/i.test(b.innerText.trim()))
          if (later) later.click()
          else if (step%5===0) {
            const options = [...document.querySelectorAll('h2')].find(h=>/^(选择选项|Select options?|Choose options?|Pilih pilihan|Pilih variasi)$/i.test(h.innerText.trim()))
            if (options) { options.click(); opened=true }
          }
        } else {
          try { return readTkProduct(document, product) } catch (e) { error=e }
        }
        await wait(250)
      }
      throw error
    } finally {
      if (opened && product===id()) tkPanel(document)?.children[0]?.querySelector('div.w-24.h-24 > svg')?.parentElement.click()
    }
  }
  button.onclick = async event => {
    if (!event.isTrusted || busy || current !== id()) return
    await collect()
  }
  async function collect(key) {
    let outcome
    revision++
    busy = true
    try {
      show('正在采集…','正在核对商品和款式',true)
      const check = await send('check',null,key)
      if (check.exists) { outcome={exists:true}; return done() }
      const product = await parse()
      show('正在采集…',`正在保存链接 · ${product.gallery.length} 张展示图和 ${product.sku.length} 张 SKU 图`,true)
      if (current!==id()) throw Error('商品已切换')
      const result=await send('capture',product,key)
      outcome={exists:result.exists}
      done()
    } catch(e) {
      outcome={error:e.message,authError:e.authError}
      show('采集失败 · 重试',e.message,false,'#b23b31')
    } finally {
      busy=false
      if (key) await chrome.runtime.sendMessage({type:'finish',product_id:current,key,...outcome})
    }
  }
  let claimed=false
  async function sync(force=false) {
    if (busy || (!force && current===id())) return
    const request = ++revision
    const changed = current !== id()
    current=id()
    host.hidden=!current
    if (!current || (shop && (document.title==='Security Check' ||
        document.querySelector('meta[name="ssr-challenge-config"]')))) {
      host.hidden=true
      current=undefined
      return
    }
    if (changed) {
      button.hidden = true
      hint.textContent = ''
    }
    try {
      if (!claimed) {
        claimed=true
        busy=true
        let claim
        try { claim=await send('claim') } finally { busy=false }
        if (claim.key) return await collect(claim.key)
      }
      const result=await send('check')
      if (request===revision) {
        if (result.exists) done()
        else show('采集商品')
      }
    } catch(e) { if (request===revision) show('采集商品',e.message) }
  }
  sync(true)
  setInterval(()=>sync(),1000)
  window.addEventListener('focus',()=>sync(true))
})()
