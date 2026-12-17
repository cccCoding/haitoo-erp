import test from 'node:test'
import assert from 'node:assert/strict'
import {defaults, strategyForm, reconcile, exportName} from '../src/randomExport.ts'

test('新建策略默认每批抽取 50 条',()=>{
  assert.equal(defaults(null).count,50)
  assert.equal(defaults(3).count,50)
})

test('编辑表单保留平台参数且未保存的修改不影响原策略',()=>{
  const base={count:25,category_catalog_id:3,default_price:12,default_quantity:300}
  const tk=strategyForm({...base,category:'衣服',attributes:{pattern:['A','B']},cod:'N'})
  assert.deepEqual(tk,{...defaults(3),count:25,defaultPrice:12,defaultQuantity:300,category:'衣服',attributes:{pattern:'A, B'},cod:'N'})
  const data={...base,category_id:'100',shipping_channels:['fast']}
  const shopee=strategyForm(data)
  assert.equal(shopee.category,'100')
  shopee.shippingChannels.push('slow')
  assert.deepEqual(data.shipping_channels,['fast'])
})

test('只移除失效属性、物流渠道及类目，不改变其他参数',()=>{
  const form={...defaults(1),category:'shirt',defaultPrice:15,attributes:{material:'cotton，invalid',other:'gone',name:'active'}}
  const options={categories:[{name:'shirt'}],attributes_by_category:{shirt:[
    {field:'material',options:['cotton']},{field:'name',input_mode:'text'}]}}
  assert.ok(reconcile(form,'tiktok',options,true))
  assert.deepEqual(form.attributes,{material:'cotton',name:'active'})
  assert.ok(!reconcile(form,'tiktok',options,true))
  assert.ok(reconcile(form,'tiktok',{categories:[]},true))
  assert.deepEqual(form.attributes,{})
  assert.equal(form.defaultPrice,15)
  form.shippingChannels=['a','b']
  assert.ok(reconcile(form,'shopee',{categories:[],shipping_channels:[{field:'b'}]},true))
  assert.deepEqual(form.shippingChannels,['b'])
})

test('文件名过滤路径字符，同秒连续下载不会重名',()=>{
  const now=new Date(2026,11,17,14,30,25)
  const filename=()=>exportName('tiktok','a/b:*',50,now)
  assert.equal(filename(),'TikTok_a_b___50条_20261217_143025.xlsx')
  assert.equal(filename(),'TikTok_a_b___50条_20261217_143025_2.xlsx')
})
