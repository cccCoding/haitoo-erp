import test from 'node:test'
import assert from 'node:assert/strict'
import {historyTaskName,historyStatus,historyStatusText,historyCancellation,historyDuration,historyStopStage} from '../src/hub/matrix.ts'

test('history names include flash-sale tasks without implying listing or collection',()=>{
 assert.equal(historyTaskName(['promotion.flash_sale.renew']),'秒杀续期')
 assert.equal(historyTaskName(['promotion.flash_sale.collect']),'同步秒杀活动')
 assert.equal(historyTaskName(['shop.collect']),'店铺采集')
 assert.equal(historyTaskName(['listing.catalog','shop.collect']),'自动上品 + 店铺采集')
})
test('environment history prioritizes the exact environment over batch and related shop results',()=>{
 const run={status:'partial_success',items:[{environment_id:1,status:'succeeded'},{environment_id:2,status:'cancelled'}]}
 assert.equal(historyStatus(run,{id:1}),'succeeded')
 assert.equal(historyStatus(run,{id:2}),'cancelled')
 assert.equal(historyStatus(run,null),'partial_success')
 assert.equal(historyStatus(run,{id:3}),'mixed')
 assert.equal(historyStatusText('mixed'),'多项结果')
 assert.equal(historyStatus({...run,items:[run.items[1]]},{id:3}),'cancelled')
 assert.equal(historyStatus({status:'running',items:[{environment_id:1,status:'running',stage:'waiting_verification'}]},{id:1}),'waiting_verification')
})
test('cancellation information never treats missing shop identity as a cause',()=>{
 assert.equal(historyCancellation({status:'cancelled',error:'用户停止执行'},{}),'用户停止执行')
 assert.equal(historyCancellation({status:'cancelled',attempts:[]},{stop_requested:true}),'排队期间取消，尚未开始执行')
 assert.equal(historyCancellation({status:'cancelled',attempts:[{id:1}]},{}),'未记录取消原因，请查看详情')
 assert.equal(historyStopStage({status:'cancelled',attempts:[]}),'尚未开始执行')
 assert.equal(historyStopStage({status:'cancelled',attempts:[{}],execution:{stop_stage:'collecting_products'}}),'采集商品和流量')
 assert.equal(historyStopStage({status:'failed',attempts:[{}]}),'未记录，请查看详情')
 assert.equal(historyCancellation({status:'succeeded'},{}),'')
})
test('duration uses attempt timestamps and never infers an end time for cancelled tasks',()=>{
 const execution={started_at:'2026-11-17T01:00:00Z',ended_at:'2026-11-17T01:01:05Z'}
 assert.equal(historyDuration({status:'cancelled',execution}),'耗时 1分5秒')
 assert.equal(historyDuration({status:'cancelled',execution:{started_at:execution.started_at}}),'')
 assert.equal(historyDuration({status:'running',execution:{started_at:execution.started_at}},Date.parse(execution.ended_at)),'已执行 1分5秒')
 assert.equal(historyDuration({status:'queued',execution:{}}),'')
 assert.equal(historyDuration({status:'failed',execution:{...execution,ended_at:'invalid'}}),'')
})
