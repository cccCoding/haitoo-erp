// 内容脚本和后台共用相同的域名、路径及商品 ID 校验。长 ID 必须保留为字符串。
globalThis.tkProductId = function(url) {
  if (!url || url.username || url.password) return
  if (url.origin==='https://shop.tiktok.com')
    return url.pathname.match(/^\/my\/pdp\/(?:[^/]+\/)?([1-9]\d{0,31})\/?$/)?.[1]
  if (url.origin==='https://www.tiktok.com' || url.origin==='https://tiktok.com')
    return url.pathname.match(/^\/view\/product\/([1-9]\d{0,31})\/?$/)?.[1]
}
