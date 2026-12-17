import type {AxiosInstance} from 'axios'

export const TK_PRODUCT_CONCURRENCY = 6
const IMAGES_PER_PRODUCT = 3

function extensionBytes(url:string):Promise<Uint8Array> {
  return new Promise((resolve,reject)=>{
    if(!document.documentElement.hasAttribute('data-tk-transfer')){
      reject(Error('请检查采集插件授权并刷新 ERP 页面'))
      return
    }
    const id=crypto.randomUUID()
    const timer=window.setTimeout(()=>fail('请检查采集插件授权并刷新 ERP 页面'),30000)
    function clear(){
      window.clearTimeout(timer)
      window.removeEventListener('message',receive)
    }
    function fail(message:string){clear();reject(new Error(message))}
    function receive(event:MessageEvent){
      if(event.source!==window || event.origin!==location.origin ||
         event.data?.type!=='tk-image-result' || event.data.id!==id)return
      clear()
      if(!event.data.data)return fail(event.data.error || '插件下载失败')
      try{resolve(Uint8Array.from(atob(event.data.data),c=>c.charCodeAt(0)))}
      catch{fail('插件返回的图片无效')}
    }
    window.addEventListener('message',receive)
    window.postMessage({type:'tk-image-request',url,id},location.origin)
  })
}

async function download(url:string){
  const src=new URL(url)
  if(src.protocol!=='https:' || !/\.(ibyteimg|tiktokcdn)\.com$/.test(src.hostname))throw Error('不支持的图片地址')
  let response:Response
  try{
    response=await fetch(url,{credentials:'omit',referrerPolicy:'no-referrer',redirect:'error',signal:AbortSignal.timeout(25000)})
  }catch{return extensionBytes(url)}
  if(!response.ok || !response.body)throw Error('图片下载失败，请检查链接是否失效')
  const reader=response.body.getReader()
  const bytes=new Uint8Array(3145728)
  let size=0
  while(true){
    const {done,value}=await reader.read()
    if(done)return bytes.slice(0,size)
    if(size+value.length>bytes.length){await reader.cancel();throw Error('图片超过 3 MiB')}
    bytes.set(value,size)
    size+=value.length
  }
}

// 等待已经开始的请求结束再返回错误，避免重试时和上一轮写入重叠。
export async function forEachLimit<T>(values:T[],limit:number,apply:(value:T)=>Promise<void>){
  const pending=values.values()
  let failed=false
  async function next(){
    while(!failed){
      const entry=pending.next()
      if(entry.done)return
      try{await apply(entry.value)}
      catch(error){failed=true;throw error}
    }
  }
  const results=await Promise.allSettled(Array.from({length:Math.min(limit,values.length)},next))
  for(const result of results)if(result.status==='rejected')throw result.reason
}

export async function validatePicture(bytes:Uint8Array<ArrayBuffer>){
  if(!bytes.length || bytes.length>3145728)throw Error('图片为空或超过 3 MiB')
  const matches=(...signature:number[])=>signature.every((v,i)=>bytes[i]===v)
  const mime=matches(255,216,255)?'image/jpeg':
    matches(137,80,78,71,13,10,26,10)?'image/png':
    matches(82,73,70,70) && String.fromCharCode(...bytes.slice(8,12))==='WEBP'?'image/webp':''
  if(!mime)throw Error('仅支持 JPG、PNG、WebP 图片')
  const image=await createImageBitmap(new Blob([bytes],{type:mime})).catch(()=>{throw Error('图片损坏或格式不受支持')})
  const {width,height}=image
  image.close()
  if(!width||!height||width*height>89478485)throw Error('图片尺寸无效或像素过多')
  const hash=new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))
  const sha256=Array.from(hash,b=>b.toString(16).padStart(2,'0')).join('')
  return {mime,sha256,checksum:btoa(String.fromCharCode(...hash))}
}

// 同批次不同链接可能是同一图片。等待先到的请求登记完成后再查重。
const pendingHashes=new Map<string,Promise<void>>()
async function withDigest(sha:string,task:()=>Promise<void>){
  const previous=pendingHashes.get(sha)??Promise.resolve()
  const current=previous.then(task,task)
  pendingHashes.set(sha,current)
  try{await current}
  finally{if(pendingHashes.get(sha)===current)pendingHashes.delete(sha)}
}

export async function transferImages(client:AxiosInstance, item:{id:number,version:number},
  pictures:{id:number,url:string,stored:boolean}[], progress:(done:number,total:number)=>void){
  const unique=new Map(pictures.filter(p=>!p.stored).map(p=>[p.url,p.id]))
  let done=0
  progress(0,unique.size)
  await forEachLimit([...unique],IMAGES_PER_PRODUCT,async ([url,picture_id])=>{
    const pic={id:item.id,version:item.version,picture_id}
    const bytes=(await download(url)).slice()
    const {mime,sha256,checksum}=await validatePicture(bytes)
    await withDigest(sha256,async()=>{
      const {data}=await client.post('/presign',{...pic,sha256,mime,size:bytes.length})
      if(data.upload_url){
        if(data.checksum!==checksum)throw Error('上传授权摘要不匹配，请重试')
        const res=await fetch(data.upload_url,{method:'PUT',body:bytes,credentials:'omit',redirect:'error',
          headers:{'Content-Type':mime,'x-amz-checksum-sha256':checksum},signal:AbortSignal.timeout(60000)})
          .catch(()=>{throw Error('R2 直传失败，请检查网络和存储桶跨域配置')})
        if(!res.ok)throw Error('图片直传 R2 失败（'+res.status+'）')
      }
      await client.post('/finish-image',{...pic,upload_token:data.upload_token,file_token:data.file_token})
    })
    progress(++done,unique.size)
  })
}
