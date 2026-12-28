import test from 'node:test'
import assert from 'node:assert/strict'
import {productAnalysisHeading,collectionStepOptions,collectionStepResult,productShare,collectionTime,snapshotTime,environmentOrders,currentTaskSummary,display,percent,matrixTime,filterParams,deviceSetup,sortMatrixRows,matrixRequestError,orderTrendCards} from '../src/hub/matrix.ts'

test('detail timestamps use UTC+8 with second precision regardless of input offset',()=>{
 assert.equal(matrixTime('2026-11-12T13:50:00.673288+08:00'),'2026-11-12 13:50:00')
 assert.equal(matrixTime('2026-11-12T05:50:00Z'),'2026-11-12 13:50:00')
 assert.equal(matrixTime('2026-11-12T20:00:00Z'),'2026-11-13 04:00:00')
 assert.equal(matrixTime(null),'—')
})

test('matrix request errors show validation fields and reasons without echoing submitted values',()=>{
 const message=matrixRequestError({response:{status:422,data:{detail:[
  {type:'extra_forbidden',loc:['body','flash_sale'],msg:'Extra inputs are not permitted',input:{secret:'private-value'}},
  {type:'int_parsing',loc:['body','environment_ids',0],msg:'Input should be a valid integer',input:'private-value'},
 ]}}})
 assert.equal(message,'请求参数校验失败（HTTP 422）：body.flash_sale：Extra inputs are not permitted [extra_forbidden]；body.environment_ids.0：Input should be a valid integer [int_parsing]')
 assert.equal(message.includes('private-value'),false)
})

test('matrix request errors preserve business messages and handle missing or malformed details',()=>{
 assert.equal(matrixRequestError({response:{status:409,data:{detail:'执行预览已过期或配置已修改，请重新预览'}}}),'执行预览已过期或配置已修改，请重新预览')
 assert.equal(matrixRequestError({response:{status:500,data:'Internal Server Error'}}),'请求失败（HTTP 500），请重试')
 assert.equal(matrixRequestError({response:{status:422,data:{detail:[null,{},42]}}}),'请求失败（HTTP 422），请重试')
 for(const error of [null,undefined,new Error('Network Error')])assert.equal(matrixRequestError(error),'请求失败，请重试')
})
test('an online connector is not ready when HubStudio or its execution capabilities are missing',()=>{
 const now=Date.now(),config={enabled:true,listing_enabled:false}
 const device={is_active:true,online:true,version:'5.1.0',hub_identity:'team',hub_connected:false,sync_at:null,paused:false,capabilities:{}}
 assert.equal(deviceSetup(device,config,now).code,'hub')
 assert.equal(deviceSetup(device,config,now).canSync,true)
 assert.equal(deviceSetup({...device,hub_connected:true},config,now).code,'sync')
 assert.equal(deviceSetup({...device,hub_connected:true,sync_at:new Date(now).toISOString()},config,now).code,'capabilities')
 assert.equal(deviceSetup({...device,hub_connected:true,sync_at:new Date(now).toISOString(),capabilities:{'listing.catalog':['MY']}},config,now).code,'capabilities')
 assert.equal(deviceSetup({...device,hub_connected:true,sync_at:new Date(now).toISOString(),capabilities:{'shop.collect':['MY']}},config,now).code,'ready')
})
test('setup guidance respects company configuration, revoked grants, pause and stale directories',()=>{
 const now=Date.now(),config={enabled:true,listing_enabled:true}
 const device={is_active:true,online:true,version:'5.1.0',hub_identity:'team',hub_connected:true,sync_at:new Date(now).toISOString(),paused:false,capabilities:{'shop.collect':['MY']}}
 for(const [change,code] of [[{is_active:false},'revoked'],[{online:false},'offline'],[{hub_identity:''},'team'],[{paused:true},'paused'],[{sync_at:new Date(now-300001).toISOString()},'stale']])assert.equal(deviceSetup({...device,...change},config,now).code,code)
 assert.equal(deviceSetup(device,{enabled:false,listing_enabled:false},now).code,'disabled')
})
test('empty device filters are omitted from HTTP query parameters',()=>{
 assert.deepEqual(filterParams({agent_id:'',q:'',site:null,group:undefined}),{})
 assert.deepEqual(filterParams({agent_id:7,q:'测试环境',exact:'1\n2'}),{agent_id:7,q:'测试环境',exact:'1\n2'})
})
test('matrix filters omit an unset collected value and preserve explicit boolean filters',()=>{
 assert.deepEqual(filterParams({q:'',site:'',group:'',ungrouped:false,collected:''}),{ungrouped:false})
 for(const collected of [false,true,'false','true']){
  assert.deepEqual(filterParams({ungrouped:false,collected}),{ungrouped:false,collected})
 }
})
test('unknown values remain different from real zero',()=>{assert.equal(display(null),'—');assert.equal(display(0),'0');assert.equal(percent(null),'—');assert.equal(percent(0),'0.00%')})
test('order and sales cards distinguish effective, total, zero and missing data',()=>{
 const unknown={effective:null,total:null,missing_days:1}
 const rows=[{id:1,name:'M05L',effective:0,total:3050}]
 const cards=orderTrendCards([
  {key:'selected',start:'2026-12-01',end:'2026-12-03',orders:{effective:2,total:4,missing_days:0},
   sales:{effective:0,total:3050,missing_days:0,templates:rows}},
  {key:'today',start:'2026-12-06',end:'2026-12-06',orders:{effective:0,total:3,missing_days:0},
   sales:{effective:0,total:3050,missing_days:0,templates:rows}},
  {key:'yesterday',start:'2026-12-05',end:'2026-12-05',orders:unknown,sales:{...unknown,templates:[]}},
  {key:'week',start:'2026-11-30',end:'2026-12-06',orders:{effective:3,total:5,missing_days:1},
   sales:{effective:20,total:3070,missing_days:2,templates:rows}},
  {key:'history',start:'2025-11-12',end:'2026-12-06',orders:{effective:280,total:329,missing_days:0},
   sales:{effective:510,total:4900,missing_days:0,templates:rows}},
 ])
 assert.deepEqual(cards.map(({label,orders})=>[label,orders.effective,orders.total]),[['所选范围','2','4'],['今日','0','3'],['昨日','—','—'],['近 7 天','3','5'],['历史','280','329']])
 assert.equal(cards[0].note,'2026-12-01 至 2026-12-03')
 assert.equal(cards[0].sales.total,'3,050')
 assert.deepEqual(cards[0].sales.templates,rows)
 assert.equal(cards[1].note,'12-06')
 assert.equal(cards[2].orders.missing,'未统计')
 assert.equal(cards[3].note,'11-30 至 12-06')
 assert.equal(cards[3].sales.missing,'2 天数据不完整')
 assert.equal(cards[4].note,'2025-11-12 至 2026-12-06')
})

test('device readiness distinguishes member authorization from installed capabilities',()=>{
 const now=Date.now(),config={enabled:true,listing_enabled:true}
 const device={is_active:true,online:true,version:'5.1.0',hub_identity:'team',hub_connected:true,sync_at:new Date(now).toISOString(),paused:false,capabilities:{'shop.collect':['MY']},permissions:{enabled:false,collect_enabled:false,listing_enabled:false}}
 assert.equal(deviceSetup(device,config,now).code,'permission')
 assert.equal(deviceSetup(device,config,now).canSync,false)
 device.permissions.enabled=true
 assert.equal(deviceSetup(device,config,now).code,'operation_permission')
 assert.equal(deviceSetup(device,config,now).canSync,true)
 device.permissions.collect_enabled=true
 assert.equal(deviceSetup(device,config,now).code,'ready')
})

test('step groups preserve interleaved shops, retries and repeated stages',async()=>{
 const {groupRunEvents}=await import('../src/hub/matrix.ts')
 const event=(seq,item,attempt,stage)=>({seq,item_id:item,attempt_number:attempt,payload:{stage}})
 const groups=groupRunEvents([event(1,4,1,'collecting'),event(2,4,1,'collecting'),event(3,5,1,'collecting'),event(4,4,2,'collecting'),event(5,4,2,'uploading'),event(6,4,2,'collecting')])
 assert.deepEqual(groups.map(g=>[g.key,g.itemId,g.attempt,g.events.length]),[[1,4,1,2],[3,5,1,1],[4,4,2,1],[5,4,2,1],[6,4,2,1]])
 assert.equal(groupRunEvents([{seq:7,kind:'precheck.failed',payload:{message:'环境不可访问'}}])[0].stage,'precheck.failed')
})

test('one-click environment sync targets only eligible devices owned by the current member',async()=>{
 const {environmentSyncTargets}=await import('../src/hub/matrix.ts')
 const config={enabled:true,listing_enabled:false}
 const base={id:1,user_id:7,is_active:true,online:true,version:'5.1.1',hub_identity:'team',hub_connected:true,sync_at:new Date().toISOString(),paused:false,capabilities:{'shop.collect':['MY']}}
 const devices=[base,{...base,id:2,user_id:8},{...base,id:3,online:false},{...base,id:4,hub_identity:''},{...base,id:5,is_active:false},{...base,id:6,version:'协议4'},{...base,id:7,hub_connected:false},{...base,id:8,paused:true},{...base,id:9,permissions:{enabled:false,collect_enabled:false,listing_enabled:false}}]
 assert.deepEqual(environmentSyncTargets(devices,7,config).map(d=>d.id),[1,7,8])
 assert.deepEqual(environmentSyncTargets(devices,7,{...config,enabled:false}),[])
})

test('matrix sorting handles numeric amounts, keeps unknowns last and preserves default order',()=>{
 const rows=[{id:1,snapshot:{gmv:'10.00'}},{id:2,snapshot:null},{id:3,snapshot:{gmv:'2.50'}},{id:4,snapshot:{gmv:'0.00'}}]
 assert.deepEqual(sortMatrixRows(rows,'snapshot.gmv','asc').map(row=>row.id),[4,3,1,2])
 assert.deepEqual(sortMatrixRows(rows,'snapshot.gmv','desc').map(row=>row.id),[1,3,4,2])
 assert.deepEqual(sortMatrixRows(rows,'',null).map(row=>row.id),[1,2,3,4])
 assert.deepEqual(rows.map(row=>row.id),[1,2,3,4])
})
test('matrix sorting supports natural text, timestamps and stable ties',()=>{
 const rows=[{id:1,name:'女装10',snapshot:{clicks:1,observed_at:'2026-11-09T09:00:00+08:00'}},{id:2,name:'女装2',snapshot:{clicks:1,observed_at:'2026-11-09T02:00:00Z'}}]
 assert.deepEqual(sortMatrixRows(rows,'name','asc').map(row=>row.id),[2,1])
 assert.deepEqual(sortMatrixRows(rows,'snapshot.observed_at','asc').map(row=>row.id),[1,2])
 assert.deepEqual(sortMatrixRows(rows,'snapshot.clicks','desc').map(row=>row.id),[1,2])
})

test('run scope lists frozen environment names and codes with a fallback for missing names',async()=>{
 const {runEnvironmentScope}=await import('../src/hub/matrix.ts')
 assert.equal(runEnvironmentScope([{environment_id:1,environment_name:'马来店铺 A',container_code:'env-1'}]),'马来店铺 A / env-1')
 assert.equal(runEnvironmentScope([{environment_id:1,environment_name:'店铺 A'},{environment_id:2,container_code:'env-2'}]),'店铺 A、环境 #2 / env-2')
 assert.equal(runEnvironmentScope([]),'—')
 assert.deepEqual(filterParams({collected:false,q:''}),{collected:false})
})

test('listing quantity receipt shows accepted products over imported file total',async()=>{
 const {listingSummary}=await import('../src/hub/matrix.ts')
 assert.equal(listingSummary({accepted_count:6,imported_count:10,accepted:[],rejected:[]}), '成功 6 / 导入 10')
 assert.equal(listingSummary({accepted:[0,1],rejected:[]}), '成功 2 / 导入 2')
 assert.equal(listingSummary({accepted:[0],rejected:[1],details_unverified:true}), '已处理 · 已确认成功 1、拒绝 1')
 assert.equal(listingSummary({details_unverified:true}), '已处理 · 商品明细待核实')
})

test('verification reminders follow active stages and clear on resume or terminal status', async()=>{
 const {needsVerification,verificationItems,itemDisplayStatus,runDisplayStatus}=await import('../src/hub/matrix.ts')
 const item={id:1,status:'running',stage:'waiting_verification'}
 const run={status:'running',items:[item,{id:2,status:'succeeded',stage:'waiting_verification'}]}
 assert.equal(needsVerification(item),true)
 assert.equal(itemDisplayStatus(item),'waiting_verification')
 assert.equal(runDisplayStatus(run),'waiting_verification')
 assert.deepEqual(verificationItems(run).map(i=>i.id),[1])
 item.stage='upload_parsing'
 assert.equal(runDisplayStatus(run),'running')
 assert.equal(verificationItems(run).length,0)
 item.stage='waiting_verification';item.status='failed';run.status='failed'
 assert.equal(needsVerification(item),false)
 assert.equal(runDisplayStatus(run),'failed')
 assert.equal(itemDisplayStatus(item),'failed')
})
test('current task hint appears only when the latest execution needs intervention',()=>{
 const failed={tasks:['promotion.flash_sale.renew'],status:'failed',stage:'failed',submission:'not_started'}
 const waiting={tasks:['shop.collect'],status:'running',stage:'waiting_verification',submission:'not_started'}
 const unknown={tasks:['listing.catalog'],status:'awaiting_attention',stage:'awaiting_attention',submission:'unknown'}
 assert.deepEqual(currentTaskSummary([waiting,failed]),{text:'店铺采集 · 等待人工验证',tone:'awaiting_attention'})
 assert.deepEqual(currentTaskSummary([unknown,waiting]),{text:'自动上品 · 结果未知',tone:'awaiting_attention'})
 assert.equal(currentTaskSummary([failed,unknown]).text,'秒杀续期 · 失败待处理')
 assert.equal(currentTaskSummary([{...waiting,stage:'waiting_login'}]).text,'店铺采集 · 等待人工登录')
 assert.equal(currentTaskSummary([{...waiting,status:'awaiting_attention'}]).text,'店铺采集 · 待人工处理')
 assert.equal(currentTaskSummary([{...failed,tasks:['listing.catalog','shop.collect'],status:'partial_success'}]).text,'自动上品 + 店铺采集 · 部分成功')
 for(const status of ['queued','running','succeeded','cancelled']){
  const latest={tasks:['shop.orders.collect'],status,stage:'downloading_orders',submission:'not_started'}
  assert.equal(currentTaskSummary([latest,unknown,failed]),null)
 }
 assert.equal(currentTaskSummary(),null)
})

test('metric timestamps distinguish zero, missing, unknown and stale values in UTC+8',()=>{
 const stamp='2026-12-21T17:20:10Z'
 const at=hours=>collectionTime(0,stamp,Date.parse(stamp)+hours*3600000)
 assert.equal(collectionTime(null,stamp),null)
 assert.equal(collectionTime(0,null).text,'时间未知')
 assert.equal(at(24).text,'12-22 01:20')
 assert.match(at(24).title,/01:20:10/)
 assert.equal(at(24).tone,'')
 assert.equal(at(25).tone,'mx-stale')
 assert.equal(at(73).tone,'mx-expired')
})

test('independent and carried order counts retain their own observation time',()=>{
 const first='2026-12-21T10:00:00Z',second='2026-12-21T11:00:00Z'
 const snapshot={orders_total:10,quality:{previous_orders_total:10},section_observed_at:{orders:second}}
 assert.deepEqual(environmentOrders(snapshot,{total:5,observed_at:first}),{count:10,stamp:second,all:true})
 snapshot.section_observed_at.orders=first
 assert.deepEqual(environmentOrders(snapshot,{total:0,observed_at:second}),{count:0,stamp:second,all:true})
 assert.equal(environmentOrders({orders:3,observed_at:first}).stamp,undefined)
})

test('legacy product and GMV timestamps use the same snapshot as shop details',()=>{
 const now=Date.parse('2026-12-22T00:00:00Z')
 const snapshot={observed_at:'2026-12-07T09:50:42+08:00',committed_at:'2026-12-07T09:51:00+08:00',section_observed_at:{products:null,analysis:null}}
 for(const section of ['products','analysis']){
  const time=snapshotTime(0,snapshot,section,now)
  assert.equal(time.text,'12-07 09:50')
  assert.equal(time.full,'2026-12-07 09:50:42')
  assert.equal(time.tone,'mx-expired')
  assert.match(time.title,/快照采集时间/)
 }
 snapshot.section_observed_at={products:'2026-12-07T01:40:00Z',analysis:'2026-12-07T01:45:00Z'}
 assert.equal(snapshotTime(226,snapshot,'products').text,'12-07 09:40')
 assert.equal(snapshotTime(1504.74,snapshot,'analysis').text,'12-07 09:45')
 assert.equal(snapshotTime(null,snapshot,'analysis'),null)
 assert.equal(snapshotTime(1,{},'products').text,'时间未知')
 assert.match(snapshotTime(1,{committed_at:snapshot.committed_at},'products').title,/快照保存时间/)
})

test('商品列表与商品分析单独展示回执，未知曝光不计入占比',()=>{
 assert.deepEqual(collectionStepOptions.map(s=>s.id),['orders','settlements','product_list','analysis','ads'])
 const item={status:'partial_success',collection_status:'committed',result:{
  product_list_saved_at:'2026-12-23T10:00:00Z',collection_progress:{analysis:{status:'failed',error:'分析超时'}},
 }}
 assert.equal(collectionStepResult(item,'product_list').status,'succeeded')
 assert.equal(collectionStepResult(item,'analysis').retryable,true)
 assert.equal(collectionStepResult(item,'analysis').status,'failed')
 assert.equal(percent(productShare(300,900)),'33.33%')
 assert.equal(percent(productShare(0,0)),'—')
})

test('商品分析表头使用快照统计窗口且不包括次日零点',()=>{
 assert.equal(productAnalysisHeading({window_start:'2026-11-08T00:00:00+08:00',window_end:'2026-12-08T00:00:00+08:00'}),
  '商品分析 · 近30天（2026-11-08 至 2026-12-07）')
 assert.equal(productAnalysisHeading({window_start:'2026-12-25T00:00:00+08:00',window_end:'2027-01-01T00:00:00+08:00'}),
  '商品分析 · 近7天（2026-12-25 至 2026-12-31）')
 assert.equal(productAnalysisHeading({}),'商品分析 · 未采集')
})
