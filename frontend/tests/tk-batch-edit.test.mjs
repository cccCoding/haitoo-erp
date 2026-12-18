import test from 'node:test'
import assert from 'node:assert/strict'
import {batchLimitError,createDraft,movePicture,selectedEdit} from '../src/tkBatchEdit.ts'

const item={id:1,version:3,product_id:'123',title:'A.A.',gallery:[{id:7},{id:8},{id:9}],sku:[{id:10},{id:11}]}

test('逐行修改时每组至少保留一张图片',()=>{
  for(const field of ['gallery','sku']){
    const draft=createDraft(item)
    draft[field]=[]
    assert.ok(selectedEdit(item,draft,field).error)
  }
})

test('200 件可以打开批量修改，超过上限整批拦截',()=>{
  assert.equal(batchLimitError(200),'')
  assert.match(batchLimitError(201),/200/)
})

test('逐行编辑不影响原商品，只提交当前单选字段',()=>{
  const draft=createDraft(item)
  draft.title='独立标题'
  draft.sku.splice(0,1)
  const from={id:item.id,key:'gallery',index:0}
  movePicture(draft,from,{...from,id:2,index:2})
  movePicture(draft,from,{...from,key:'sku',index:1})
  assert.deepEqual(draft.gallery,item.gallery)
  movePicture(draft,from,{...from,index:2})
  assert.deepEqual(selectedEdit(item,draft,'gallery').body,
    {version:3,title:item.title,gallery:[8,9,7],sku:[10,11]})
  assert.deepEqual(selectedEdit(item,draft,'sku').body,
    {version:3,title:item.title,gallery:[7,8,9],sku:[11]})
  assert.deepEqual(selectedEdit(item,draft,'title').body,
    {version:3,title:'独立标题',gallery:[7,8,9],sku:[10,11]})
  draft.title='  '
  assert.ok(selectedEdit(item,draft,'title').error)
  assert.equal(selectedEdit(item,createDraft(item),'title').changed,false)
})
