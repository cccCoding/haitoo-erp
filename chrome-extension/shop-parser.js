// MY 桌面商品页的轮播和款式在同一双栏容器内。只读商品区，排除详情、评价及推荐。
function readShopProduct(doc, product_id) {
  const canonical=doc.querySelector('link[rel="canonical"]')?.href
  if (canonical && tkProductId(new URL(canonical))!==product_id) throw Error('商品已切换，请刷新重试')
  const heading=doc.querySelector('h1')
  const title=heading?.textContent.trim()
  if (!title) throw Error('未找到商品标题')
  const detail=heading.closest('[class*="detail-"]')
  const track=detail?.parentElement.querySelector('[class*="media-"] .slick-track')
  if (!track) throw Error('未找到商品轮播图')

  // 折叠的款式也在 DOM 中。按整行读取，不能按当前可见数量或展示图数量截断。
  const row=Array.from(detail.querySelectorAll('.flex-wrap')).find(el=>
    el.querySelector(':scope > div > img[alt] + span'))
  if (!row || row.children.length>100) throw Error('未识别到 SKU 图')
  const sku=Array.from(row.children,card=>{
    const img=card.querySelector(':scope > img')
    const label=card.querySelector(':scope > span')?.textContent.trim()
    if (!label || label!==img?.alt.trim()) throw Error('款式与 SKU 图片不匹配')
    return {url:shopPicture(img),label}
  })

  const slides=Array.from(track.children).filter(el=>!el.classList.contains('slick-cloned'))
  const gallery=[]
  for (const [index,slide] of slides.entries()) {
    if (Number(slide.dataset.index)!==index) throw Error('商品页码不一致')
    if (slide.querySelector('video')) continue
    const img=slide.querySelector('picture img') || slide.querySelector('img')
    // 切换款式会在末尾插入 SKU 预览，原始轮播图的 alt 为商品标题。
    if (index===slides.length-1 && img?.alt!==title && sku.some(s=>s.label===img?.alt)) continue
    const url=shopPicture(img)
    if (!gallery.some(pic=>pic.url===url)) gallery.push({url})
  }
  if (!gallery.length || gallery.length>100) throw Error('展示图未加载完整')
  return {product_id,title,gallery,sku}
}

function shopPicture(img) {
  // 懒加载图片的 currentSrc 可能仍为空，保留原始 CDN 签名和尺寸参数。
  for (const src of [img?.currentSrc,img?.src,img?.dataset?.src]) {
    if (!src?.startsWith('https://')) continue
    const url=new URL(src)
    if (!url.username && !url.password && !url.port && /\.(ibyteimg|tiktokcdn)\.com$/.test(url.hostname))
      return url.href
  }
  throw Error('商品图片未加载完整')
}
