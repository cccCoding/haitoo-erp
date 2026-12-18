export function imageMime(bytes: Uint8Array) {
  const matches = (...signature: number[]) => signature.every((v, i) => bytes[i] === v)
  if (matches(255, 216, 255)) return 'image/jpeg'
  if (matches(137, 80, 78, 71, 13, 10, 26, 10)) return 'image/png'
  if (matches(82, 73, 70, 70) && String.fromCharCode(...bytes.slice(8, 12)) === 'WEBP') return 'image/webp'
  throw Error('仅支持 JPG、PNG、WebP 图片')
}

// 浏览器可能按扩展名推断类型。签名、摘要和直传都使用同一份原始内容。
export async function templateImage(file: File) {
  const bytes = new Uint8Array(await file.arrayBuffer())
  try {
    return new Blob([bytes], { type: imageMime(bytes) })
  } catch {
    throw Error(`图片「${file.name}」格式无效，请使用 JPG、PNG 或 WebP 图片`)
  }
}
