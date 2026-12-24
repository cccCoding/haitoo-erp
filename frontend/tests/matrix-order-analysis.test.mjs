import test from 'node:test'
import assert from 'node:assert/strict'
import {analyzeOrders, shopPerformance} from '../src/hub/order-analysis.ts'

const dates = ['2026-12-01','2026-12-02','2026-12-03']
const shops = [
  {id:1, covered_through:dates[1], daily:{[dates[0]]:{orders:2,effective:1,sales:5,valid_sales:2,missing_items:0}}},
  {id:2, covered_through:null, daily:{[dates[0]]:{orders:3,effective:2,sales:null,valid_sales:null,missing_items:3}}},
]
test('汇总仅累计已知数据，区分零单和未统计', () => {
  const {summary, daily, rows} = analyzeOrders({dates,shops}, null)
  assert.deepEqual(summary,{orders:5,effective:3,sales:5,valid_sales:2,missing_items:3,known:3})
  assert.deepEqual(daily.map(day=>[day.orders,day.known]),[[5,2],[0,1],[null,0]])
  assert.deepEqual(rows.map(row=>row.shop.id),[2,1])
})
test('选店同步过滤趋势、销量和店铺排名', () => {
  const {summary, daily, rows} = analyzeOrders({dates,shops}, new Set([2]))
  assert.equal(summary.orders,3)
  assert.equal(summary.sales,null)
  assert.deepEqual(daily.map(day=>day.effective),[2,null,null])
  assert.deepEqual(rows.map(row=>row.shop.id),[2])
  assert.equal(analyzeOrders({dates,shops},new Set()).rows.length,0)
})

test('四个趋势分别与卡片合计一致，缺少明细的店铺不计入销量覆盖', () => {
  const {summary,daily} = analyzeOrders({dates,shops}, null)
  for (const key of ['effective','orders','valid_sales','sales']) {
    assert.equal(daily.reduce((sum, day) => sum + (day[key] ?? 0), 0), summary[key])
  }
  assert.deepEqual(daily.map(day => day.salesKnown), [1,1,0])
})

test('销量详情跨店合并同名模板，选店后与卡片合计一致', () => {
  const data = {dates, shops:[
    {...shops[0], templates:[{name:'M05L',effective:2,total:5}]},
    {id:3, daily:{[dates[1]]:{orders:2,effective:1,sales:6,valid_sales:4,missing_items:0}},
      templates:[{name:'M05L',effective:4,total:4},{name:null,effective:0,total:2}]},
  ]}
  const {templates, summary} = analyzeOrders(data, null)
  assert.deepEqual(templates, [
    {id:'M05L',name:'M05L',effective:6,total:9},
    {id:null,name:'未归类',effective:0,total:2},
  ])
  assert.equal(templates.reduce((n,t)=>n+t.total,0),summary.sales)
  assert.equal(templates.reduce((n,t)=>n+t.effective,0),summary.valid_sales)
  assert.deepEqual(analyzeOrders(data,new Set([1])).templates,[{id:'M05L',name:'M05L',effective:2,total:5}])
})

test('店铺表现按选店范围计算占比，搜索不改变分母，未知销量排在末尾',()=>{
  const report = analyzeOrders({dates,shops:shops.map(shop=>({...shop,
    name:'女装'+shop.id,environment:'Env'+shop.id,code:'990'+shop.id}))},null)
  const rows = (term,sort)=>shopPerformance(report,term,sort)
  assert.deepEqual(rows('','effective').map(r=>r.shop.id),[2,1])
  assert.deepEqual(rows('','valid_sales').map(r=>r.shop.id),[1,2])
  assert.deepEqual(rows('','sales').map(r=>r.shop.id),[1,2])
  assert.equal(rows('','rate')[0].rate,2/3)
  assert.deepEqual(rows('女装1','orders')[0].counts,[1,0,null])
  assert.equal(rows('9901','share')[0].share,1/3)
  assert.equal(rows('env2','effective')[0].shop.id,2)
  assert.deepEqual(rows('不存在','effective'),[])
})
