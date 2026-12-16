// 只接受带完整页码的展示图和规格弹层中的款式组，避免混入评价、推荐商品及预览图。
function readTkProduct(doc, product_id) {
  const title = doc.querySelector('h1')?.innerText.trim()
  if (!title) throw Error('未找到商品标题')
  const gallery = new Map()
  let count = 0
  const url = image => {
    const src = image.currentSrc || image.src
    if (!src?.startsWith('https://') || (image.complete && !image.naturalWidth)) throw Error('高清图片未加载')
    return src
  }
  for (const img of doc.images) {
    const page = img.parentElement.innerText.trim().match(/^(\d+)\s*\/\s*(\d+)$/)
    if (!page) continue
    const index = Number(page[1])
    if (count && count !== Number(page[2])) throw Error('商品页码不一致')
    count = Number(page[2])
    gallery.set(index, {url:url(img)})
  }
  if (!count || count > 100 || gallery.size !== count || !gallery.has(1)) throw Error('展示图未加载完整')
  const ordered = Array.from({length:count}, (_,i) => gallery.get(i+1))
  if (ordered.includes(undefined)) throw Error('展示图缺页')
  const root = tkPanel(doc)
  if (!root) throw Error('请展开选择选项后重试')
  const options = root.children[2]
  const pictures = Array.from(options?.querySelectorAll('img') || [])
  if (!pictures.length) throw Error('未识别到 SKU 图')
  const row = pictures[0].parentElement.parentElement
  if (pictures.length !== row.children.length || pictures.length > 100) throw Error('SKU 图片不完整')
  const sku = pictures.map((img,i) => {
    const label = img.alt.trim()
    if (!label || row.children[i] !== img.parentElement || img.parentElement.innerText.trim() !== label)
      throw Error('款式与 SKU 图片不匹配')
    return {url:url(img), label}
  })
  return {product_id, title, gallery:ordered, sku}
}

function tkPanel(doc) {
  const root = doc.querySelector('#quantity')?.parentElement?.parentElement?.parentElement
  return root?.children[0]?.querySelector('img') ? root : null
}
