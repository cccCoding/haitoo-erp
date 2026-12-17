import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {forEachLimit,transferImages,validatePicture} from '../src/tkTransfer.ts'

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
test('处理 3 件商品，每件同时最多传 2 张，异常时等待在途请求结束',async()=>{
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
