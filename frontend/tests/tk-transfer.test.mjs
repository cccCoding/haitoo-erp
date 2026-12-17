import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {forEachLimit,TK_PRODUCT_CONCURRENCY,transferImages,validatePicture} from '../src/tkTransfer.ts'

const png=Uint8Array.from([137,80,78,71,13,10,26,10,0])
const checksum=createHash('sha256').update(png).digest('base64')
function bitmap(t,width=64,height=64){
  const old=globalThis.createImageBitmap
  globalThis.createImageBitmap=async()=>({width,height,close(){}})
  t.after(()=>{globalThis.createImageBitmap=old})
}
test('拒绝错误格式、损坏图片、文件和像素超限',async t=>{
  bitmap(t,10000,10000)
  await assert.rejects(validatePicture(png),/尺寸/)
  await assert.rejects(validatePicture(new Uint8Array(3145729)),/3 MiB/)
  await assert.rejects(validatePicture(Uint8Array.from([137,80,0])),/支持/)
  globalThis.createImageBitmap=async()=>{throw Error()}
  await assert.rejects(validatePicture(png),/损坏/)
})
test('已保存图片跳过，重复内容只直传一次，授权按图片分别提交',async t=>{
  bitmap(t)
  let saved=false,puts=0,downloads=0
  const old=globalThis.fetch
  t.after(()=>{globalThis.fetch=old})
  globalThis.fetch=async(url,opts)=>{
    assert.equal(opts.credentials,'omit')
    if(opts.method==='PUT'){
      assert.equal(opts.headers['x-amz-checksum-sha256'],checksum)
      assert.equal(opts.headers.Authorization,undefined)
      assert.deepEqual(opts.body,png)
      puts++
    }else downloads++
    return new Response(png)
  }
  const committed=[]
  const client={post:async(path,pic)=>{
    assert.ok(!('bytes' in pic))
    if(path==='/presign')return {data:saved?{file_token:'existing'}:{upload_url:'https://r2.example/put',upload_token:'tmp',checksum}}
    assert.equal(path,'/finish-image')
    committed.push(pic)
    saved=true
  }}
  const photos=['a','a','b','c'].map((key,id)=>({id,url:'https://img.ibyteimg.com/'+key,stored:key==='c'}))
  await transferImages(client,{id:7,version:2},photos,()=>{})
  assert.equal(puts,1)
  assert.equal(downloads,2)
  assert.equal(committed.length,2)
  assert.equal(committed[1].file_token,'existing')
})
test('并发异常时等待在途请求结束',async()=>{
  let active=0,peak=0
  const values=[1,2,3,4,5]
  await assert.rejects(forEachLimit(values,3,async id=>forEachLimit(values,2,async pic=>{
    peak=Math.max(++active,peak)
    await new Promise(resolve=>setTimeout(resolve,2))
    active--
    if(id===1&&pic===1)throw Error('failed')
  })),/failed/)
  assert.equal(peak,6)
  assert.equal(active,0)
})

test('批量转存最多同时处理 6 件商品、每件 3 张图片',async t=>{
  bitmap(t)
  const old=globalThis.fetch
  t.after(()=>{globalThis.fetch=old})
  const active=new Map()
  let products=0,perItem=0,total=0
  globalThis.fetch=async url=>{
    const id=new URL(url).pathname.split('/')[1]
    active.set(id,(active.get(id)??0)+1)
    products=Math.max(products,active.size)
    perItem=Math.max(perItem,active.get(id))
    total=Math.max(total,[...active.values()].reduce((a,b)=>a+b,0))
    await new Promise(resolve=>setImmediate(resolve))
    if(active.get(id)===1)active.delete(id)
    else active.set(id,active.get(id)-1)
    return new Response(png)
  }
  const client={post:async()=>({data:{file_token:'existing'}})}
  await forEachLimit([1,2,3,4,5,6,7],TK_PRODUCT_CONCURRENCY,async id=>{
    const photos=[1,2,3,4].map(pic=>({id:pic,url:'https://img.ibyteimg.com/'+id+'/'+pic,stored:false}))
    await transferImages(client,{id,version:1},photos,()=>{})
  })
  assert.deepEqual([products,perItem,total],[6,3,18])
})
