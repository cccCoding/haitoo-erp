import test from 'node:test'
import assert from 'node:assert/strict'
import {styleCode,skuSalesByStyle} from '../src/hub/opportunity-skus.ts'

test('仅移除末尾尺码，保留款号和颜色',()=>{
  assert.equal(styleCode('M08LFSM7HD16-satu saiz'),'M08LFSM7HD16')
  assert.equal(styleCode('M05LFS1964WZ-L'),'M05LFS1964WZ')
  for (const size of ['S','M','XL','XXL','2XL','5XL','one size','均码']) {
    assert.equal(styleCode('ABC-RED-'+size),'ABC-RED')
  }
  assert.equal(styleCode('ABC-123'),'ABC-123')
  assert.equal(styleCode('M08L'),'M08L')
})

test('同店同款合并不同尺码的件数，保留平台 ID，跨店和无编码规格分开',()=>{
  const rows=skuSalesByStyle([
    {shop:2,code:'A-L',id:'1',sales:1},
    {shop:1,code:'A-S',id:'2',sales:2},
    {shop:1,code:'A-L',id:'3',sales:3},
    {shop:1,code:null,id:'4',sales:1},
    {shop:1,code:null,id:'5',sales:1},
  ])
  assert.equal(rows.length,4)
  assert.deepEqual(rows[0],{shop:1,code:'A',ids:new Set(['2','3']),sales:5})
})
