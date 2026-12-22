import test from 'node:test'
import assert from 'node:assert/strict'
import {reviewSelection,groupActivities,selectionState,syncAge} from '../src/hub/flash-dashboard.ts'

const row={id:1,shop:10,external:'same',status:'ongoing',eligible:true,renewal:'none'}
test('跨店选择以内部 ID 区分相同平台 ID，使用刷新后的状态且不扩大范围',()=>{
  const other={...row,id:2,shop:20}
  const fresh={...other,status:'expired'}
  const {accepted,rejected}=reviewSelection([row,other],[
    fresh,{...row,eligible:false,renewal:'published'},{...row,id:3}
  ])
  assert.deepEqual(accepted,[fresh])
  assert.deepEqual(rejected.map(r=>r.reason),['已续期'])
})
test('排除不可见、店铺变化、待核对和忙碌活动',()=>{
  const rows=[1,2,3,4].map(id=>({...row,id}))
  const {accepted,rejected}=reviewSelection(rows,[
    {...rows[1],shop:30},{...rows[2],eligible:false,renewal:'attention'},{...rows[3],eligible:false}
  ])
  assert.equal(accepted.length,0)
  assert.equal(rejected.length,4)
  assert.equal(rejected[2].reason,'待处理')
  assert.match(rejected[3].reason,/占用/)
})

test('分组遵循服务端店铺顺序和组内顺序，未加载的活动也参与全选和半选',()=>{
  const groups=[{shop:20,ids:[4,3],eligible_ids:[4]},{shop:10,ids:[1,2],eligible_ids:[1,2]}]
  const rows=[row,{...row,id:3,shop:20},{...row,id:4,shop:20}]
  const blocks=groupActivities(groups,rows,new Set([1,3,4,99]))
  assert.deepEqual(blocks.map(g=>g.rows.map(a=>a.id)),[[4,3],[1]])
  assert.equal(blocks[0].selection.checked,true)
  assert.equal(blocks[1].selection.partial,true)
  assert.deepEqual(blocks[1].eligible_ids,[1,2])
})
test('跨页选择仅计算当前页且空页不选中',()=>{
  assert.deepEqual(selectionState([1,2],new Set([1,2,3])),{checked:true,partial:false,count:2})
  assert.deepEqual(selectionState([],new Set([1])),{checked:false,partial:false,count:0})
})

test('没有活动的店铺只勾选店铺，同编号的活动不受影响',()=>{
  const groups=[{shop:1,ids:[],eligible_ids:[]},{shop:10,ids:[1],eligible_ids:[1]}]
  const [empty, populated]=groupActivities(groups,[row],new Set(),new Set([1]))
  assert.deepEqual(empty.selection,{checked:true,partial:false,count:0})
  assert.equal(populated.selection.checked,false)
  assert.equal(groupActivities(groups,[row],new Set([1]))[0].selection.checked,false)
})

test('最近同步按实际时间判断 48 小时边界，未同步不标色',()=>{
  const observed='2026-12-20T00:00:00Z'
  const at=(hours,ms=0)=>syncAge(observed,Date.parse(observed)+hours*3600000+ms)
  assert.deepEqual(at(0),{text:'不到 1 小时前',tone:'ok'})
  assert.deepEqual(at(37.5),{text:'37 小时前',tone:'ok'})
  assert.deepEqual(at(48),{text:'48 小时前',tone:'ok'})
  assert.deepEqual(at(48,1),{text:'2 天前',tone:'yellow'})
  assert.deepEqual(at(73),{text:'3 天前',tone:'yellow'})
  assert.deepEqual(syncAge(null,Date.now()),{text:'—',tone:'muted'})
})
