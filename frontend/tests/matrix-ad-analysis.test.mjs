import test from 'node:test'
import assert from 'node:assert/strict'
import {formatMetric,change,sortRows} from '../src/hub/ad-analysis.ts'

test('广告金额标注原币，订单与 ROI 分别展示，缺失不补零',()=>{
  assert.equal(formatMetric('cost',150,'USD'),'150.00 USD')
  assert.equal(formatMetric('revenue',0,'MYR'),'0.00 MYR')
  assert.equal(formatMetric('cpo',null,'USD'),'—')
  assert.equal(formatMetric('orders',94,'USD'),'94 单')
  assert.equal(formatMetric('roi',4.881,'USD'),'4.88')
})
test('环比必须两期完整且基数非零',()=>{
  const r={rows:[{},{}],days:2,summary:{covered:4,cost:125},previous:{covered:4,cost:100}}
  assert.equal(change(r,'cost'),'+25.0%')
  r.previous.cost=0
  assert.equal(change(r,'cost'),'—')
  r.previous.covered=3
  assert.equal(change(r,'cost'),'数据不全')
})
test('消耗排序时保留零值，缺采始终在末尾',()=>{
  const rows=[null,1,0,5].map(cost=>({cost}))
  assert.deepEqual(sortRows(rows,'cost',true).map(r=>r.cost),[0,1,5,null])
  assert.deepEqual(sortRows(rows,'cost',false).map(r=>r.cost),[5,1,0,null])
})

import {shopSyncPayload} from '../src/hub/matrix.ts'
test('只提交选中店铺和当前任务，订单不附带广告周期',()=>{
  assert.deepEqual(shopSyncPayload({step:'ads',ids:[6,12,6],days:90}),{
    tasks:['shop.collect'],collection_steps:['ads'],environment_ids:[6,12],all_filtered:false,ad_range:90
  })
  assert.deepEqual(shopSyncPayload({step:'orders',ids:[7,8]}),{
    tasks:['shop.collect'],collection_steps:['orders'],environment_ids:[7,8],all_filtered:false
  })
  assert.throws(()=>shopSyncPayload({step:'orders',ids:[]}))
})
