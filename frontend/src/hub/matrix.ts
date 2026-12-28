export const statusLabels:Record<string,string> = {queued:'排队中',running:'执行中',succeeded:'成功',partial_success:'部分成功',failed:'失败',cancelled:'已取消',permission_revoked:'权限已收回',manually_not_submitted:'已核对未提交',awaiting_attention:'待人工处理',not_started:'未提交',request_sent:'已发出提交',confirmed:'已确认',rejected:'平台拒绝',unknown:'结果未知',not_requested:'未采集',staged:'待校验',committed:'已同步',validation_failed:'校验失败',waiting_supply:'等待货盘',generating_file:'生成文件',file_ready:'文件就绪',prechecking:'预检查',collecting:'正在采集',uploading:'同步数据',waiting_login:'等待人工登录',submission_pending:'提交中',imported:'导入成功',connection_lost:'设备失联'}
export const label=(s:string)=>statusLabels[s] || s || '—'
export const needsVerification=(item:any)=>item?.status==='running'&&item.stage==='waiting_verification'
export const verificationItems=(run:any)=>(run?.items||[]).filter(needsVerification)
export const itemDisplayStatus=(item:any)=>needsVerification(item)?'waiting_verification':item?.status
export const runDisplayStatus=(run:any)=>run?.status==='running'&&verificationItems(run).length?'waiting_verification':run?.status
export const display=(v:unknown)=>v===null || v===undefined ? '—' : typeof v==='number' ? v.toLocaleString('zh-CN') : String(v)
export const percent=(v:number|null|undefined,digits=2)=>v===null || v===undefined ? '—' : `${(v*100).toFixed(digits)}%`
export const filterParams=(filters:Record<string,unknown>)=>Object.fromEntries(Object.entries(filters).filter(([,value])=>value!==''&&value!==null&&value!==undefined))
export const shopTypeLabel=(type?:string|null)=>type==='local'?'本土店':type==='cross_border'?'跨境店':'待设置'
export const collectionStepOptions = [
 {id:'orders',label:'订单'},
 {id:'settlements',label:'结算单'},
 {id:'product_list',label:'商品列表'},
 {id:'analysis',label:'商品分析'},
 {id:'ads',label:'广告数据'},
] as const
export const adRanges = [7,30,90,180,365] as const
export type AdRange = typeof adRanges[number]
export type ShopSync = {ids:number[]} & ({step:'orders'} | {step:'ads';days:AdRange})
export function shopSyncPayload(sync:ShopSync) {
 const ids=[...new Set(sync.ids)]
 if(!ids.length||ids.length>1000)throw new Error('请选择 1 至 1000 家店铺')
 return {tasks:['shop.collect'],collection_steps:[sync.step],environment_ids:ids,all_filtered:false,
  ...(sync.step==='ads'?{ad_range:sync.days}:{})}
}
export const adRangeLabel = (days:AdRange) => ({7:'近 7 天',30:'近 30 天',90:'近 3 个月',180:'近 6 个月',365:'近 12 个月'})[days]
export const historicalSteps = [...collectionStepOptions, {id:'products',label:'商品（列表及分析）'}] as const
export type CollectionStep = typeof historicalSteps[number]['id']

export function collectionStepResult(item:any, step:CollectionStep) {
 const receipt=item.result||{}
 const completed=step==='orders'?receipt.order_sync:step==='products'?item.collection_status==='committed':
  step==='settlements'?receipt.settlement_sync?.complete:receipt[step+'_saved_at']
 const savedAt=step==='orders'?receipt.order_sync?.synced_at:step==='settlements'?receipt.settlement_sync?.synced_at:receipt[step+'_saved_at']
 const progress=receipt.collection_progress?.[step]
 const status=completed?'succeeded':progress?.status==='running'&&item.status!=='running'?'failed':progress?.status||'not_requested'
 return {status,savedAt,error:progress?.error,retryable:!completed&&['failed','partial_success'].includes(item.status)}
}

export const mixedAnalysisPeriod='各店周期不同'
export function analysisPeriodLabel(windows:{window_start?:string|null;window_end?:string|null}[]){
 const periods=new Set(windows.map(({window_start,window_end})=>{
  const days=(Date.parse(window_end??'')-Date.parse(window_start??''))/86_400_000
  return Number.isInteger(days)&&days>0?`近${days}天`:'周期未知'
 }))
 return periods.size>1?mixedAnalysisPeriod:[...periods][0]??'近30天'
}

export function productAnalysisHeading(snapshot:{window_start?:string|null;window_end?:string|null}){
 const {window_start:start,window_end:end}=snapshot
 if(!start && !end)return '商品分析 · 未采集'
 const period=analysisPeriodLabel([snapshot])
 if(!start || !end || period==='周期未知')return '商品分析 · 周期未知'
 // 截止时间是次日零点，表头显示实际包含的最后一天。
 const lastDay=matrixTime(new Date(Date.parse(end)-1).toISOString()).slice(0,10)
 return `商品分析 · ${period}（${matrixTime(start).slice(0,10)} 至 ${lastDay}）`
}

export function productShare(count:number|null|undefined,active:number|null|undefined){
 return count==null||active==null||active<=0?null:count/active
}

type SnapshotGmv={gmv?:number|string|null;currency?:string|null;gmv_scope?:string|null}
export function gmvText(snapshot?:SnapshotGmv|null){
 return snapshot?.gmv==null?display(null):[display(snapshot.gmv),snapshot.currency].filter(Boolean).join(' ')
}
export function gmvScope(snapshot?:SnapshotGmv|null){
 if(snapshot?.gmv==null)return '尚无 GMV 数据'
 return snapshot.gmv_scope==='all_products'?'全部商品 GMV':'在售商品已知 GMV 小计'
}

export type OrderTrendDay={date:string;count:number|null}
type OrderTrendTotals={effective:number|null;total:number|null;missing_days:number}
export type OrderTrendSummary={
 key:'selected'|'today'|'yesterday'|'week'|'month'|'history';start:string|null;end:string|null;orders:OrderTrendTotals;
 sales:OrderTrendTotals & {templates:{id:number|null;name:string;effective:number;total:number}[]};
}

const trendPeriodLabels={selected:'所选范围',today:'今日',yesterday:'昨日',week:'近 7 天',month:'近 30 天',history:'历史'}
export function orderTrendCards(summary:OrderTrendSummary[]) {
 return summary.map(({key,start,end,orders,sales}) => {
  const single=start===end
  const format=(totals:OrderTrendTotals)=>({
   effective:display(totals.effective), total:display(totals.total),
   missing:!totals.missing_days ? '' : !single ? `${totals.missing_days} 天数据不完整` : totals.total===null ? '未统计' : '数据不完整',
  })
  const dateLabel=(day:string)=>key==='selected'||key==='history'?day:day.slice(5)
  const note=start && end ? (single ? dateLabel(start) : `${dateLabel(start)} 至 ${dateLabel(end)}`) : '全部已保存订单'
  return {key, label:trendPeriodLabels[key], note,
   orders:format(orders), sales:{...format(sales), templates:sales.templates}}
 })
}

// 明细统一按 UTC+8 展示，避免受浏览器所在时区影响。
export function matrixTime(value:string|null|undefined):string {
 if(!value)return '—'
 const date=new Date(value)
 if(!Number.isFinite(date.getTime()))return '—'
 return new Date(date.getTime()+8*60*60*1000).toISOString().slice(0,19).replace('T',' ')
}


export function collectionTime(value:unknown, stamp?:string|null, now=Date.now()){
 if(value==null)return null
 const full=matrixTime(stamp)
 if(!stamp||full==='—')return {text:'时间未知',title:'缺少独立采集时间',tone:''}
 const hours=(now-Date.parse(stamp))/3_600_000
 const tone=hours>72?'mx-expired':hours>24?'mx-stale':''
 return {text:full.slice(5,16),title:`采集时间 ${full}（北京时间）`,tone}
}

type TimedSnapshot={
 observed_at?:string|null;committed_at?:string|null
 section_observed_at?:{products?:string|null;analysis?:string|null}
}

export function snapshotTime(value:unknown,snapshot:TimedSnapshot|null|undefined,section:'products'|'analysis',now=Date.now()){
 const sources=[
  [snapshot?.section_observed_at?.[section],'采集时间'],
  [snapshot?.observed_at,'快照采集时间'],
  [snapshot?.committed_at,'快照保存时间'],
 ] as const
 for(const [stamp,source] of sources){
  if(!stamp||!Number.isFinite(Date.parse(stamp)))continue
  const time=collectionTime(value,stamp,now)
  const full=matrixTime(stamp)
  return time && {...time,full,source,title:`${source} ${full}（北京时间）`}
 }
 return value==null?null:{text:'时间未知',full:'时间未知',source:'',title:'缺少采集时间',tone:''}
}

type OrderSnapshot={
 orders_total?:number|null;orders?:number|null;observed_at?:string
 section_observed_at?:{orders?:string|null};quality?:{previous_orders_total?:number|null}
}
export function environmentOrders(snapshot?:OrderSnapshot|null, summary?:{total:number;observed_at:string}|null){
 const stamp=snapshot?.section_observed_at?.orders
 // 旧快照的整包时间仅用于判断先后，不作为订单采集时间展示。
 const compareAt=stamp??(snapshot?.quality?.previous_orders_total==null?snapshot?.observed_at:null)
 if(summary && (snapshot?.orders_total==null||!compareAt||Date.parse(summary.observed_at)>=Date.parse(compareAt))){
  return {count:summary.total,stamp:summary.observed_at,all:true}
 }
 return {count:snapshot?.orders_total??snapshot?.orders,stamp,all:snapshot?.orders_total!=null}
}

// 展示校验字段和原因，不回显可能包含凭据的 input 或整个响应体。
export function matrixRequestError(error:unknown):string {
 const response=(error as {response?:{status?:number;data?:{detail?:unknown}}}|null)?.response
 const detail=response?.data?.detail
 if(typeof detail==='string'&&detail.trim())return detail
 const status=response?.status
 const suffix=status?`（HTTP ${status}）`:''
 if(Array.isArray(detail)){
  const messages=detail.flatMap((issue:unknown)=>{
   if(typeof issue==='string')return issue.trim()?[issue]:[]
   if(!issue||typeof issue!=='object')return []
   const {loc,msg,type}=issue as {loc?:unknown;msg?:unknown;type?:unknown}
   if(typeof msg!=='string'||!msg.trim())return []
   const field=Array.isArray(loc)?loc.filter(part=>typeof part==='string'||typeof part==='number').join('.'):''
   return [`${field?`${field}：`:''}${msg}${typeof type==='string'&&type?` [${type}]`:''}`]
  })
  if(messages.length)return `${status===422?'请求参数校验失败':'请求失败'}${suffix}：${messages.join('；')}`
 }
 return `请求失败${suffix}，请重试`
}
type MatrixDeviceStatus = {is_active:boolean;online:boolean;version:string;hub_identity?:string|null;hub_connected:boolean;sync_at?:string|null;paused:boolean;capabilities?:Record<string,string[]>;permissions?:{enabled:boolean;collect_enabled:boolean;listing_enabled:boolean}}
export function deviceSetup(device:MatrixDeviceStatus,config:{enabled:boolean;listing_enabled:boolean},now=Date.now()){
 const result=(code:string,title:string,description:string,canSync=false)=>({code,title,description,canSync})
 if(!device.is_active)return result('revoked','授权已撤销','此电脑需要重新在 ERP 授权后才能连接。')
 if(!device.online)return result('offline','等待电脑上线','请在此电脑启动连接器，保持电脑与网络在线。')
 if(device.version==='协议4')return result('upgrade','需要更新连接器','此电脑使用旧版执行器，请更新为新版连接器。')
 if(device.permissions?.enabled===false)return result('permission','未获得矩阵授权','请联系公司管理员为此账号启用“使用矩阵”。')
 if(!config.enabled)return result('disabled','等待启用矩阵','请联系平台管理员在 admin 公司配置中启用 TK 矩阵。')
 if(!device.hub_identity)return result('team','待配置团队 ID','填写当前 HubStudio 团队的稳定 ID，同一团队的电脑保持一致。')
 if(!device.hub_connected)return result('hub','等待连接 HubStudio','请在此电脑启动并登录 HubStudio，确认 Local API 已开启，再点击重新连接。',true)
 if(!device.sync_at)return result('sync','等待同步环境','点击同步环境，完整目录上传后会显示在 ERP 环境列表中。',true)
 const syncTime=Date.parse(device.sync_at)
 if(!Number.isFinite(syncTime)||now-syncTime>300000)return result('stale','环境目录待更新','最近五分钟内没有完成同步，请重新同步环境。',true)
 if(device.paused)return result('paused','已暂停接收新任务','环境仍可同步；恢复后继续接收 ERP 下发的新任务。',true)
 if(device.permissions&&!device.permissions.collect_enabled&&!device.permissions.listing_enabled)return result('operation_permission','仅可查看和同步环境','尚未获得采集或上品授权，请联系公司管理员。',true)
 const collect=device.permissions?.collect_enabled!==false&&!!device.capabilities?.['shop.collect']?.length
 const listing=device.permissions?.listing_enabled!==false&&config.listing_enabled&&!!device.capabilities?.['listing.catalog']?.length
 if(!collect&&!listing)return result('capabilities','环境可同步，执行能力未开放','可先同步和查看环境；采集或上品需设备开放对应站点能力。',true)
 return result('ready','基础连接已就绪','可在环境列表选择环境并创建方案，实际执行以预览校验为准。',true)
}

// 按连续步骤分组，保留重试、重复步骤和不同店铺之间的时间顺序。
export function groupRunEvents(events:any[]){
 const groups:{key:number;stage:string;itemId:number|null;attempt:number|null;events:any[]}[]=[]
 for(const event of events){
  const stage=event.payload.stage||event.kind,itemId=event.item_id??null,attempt=event.attempt_number??null
  const previous=groups[groups.length-1]
  if(previous&&previous.stage===stage&&previous.itemId===itemId&&previous.attempt===attempt)previous.events.push(event)
  else groups.push({key:event.seq,stage,itemId,attempt,events:[event]})
 }
 return groups
}

Object.assign(statusLabels,{
 opening_orders:'打开全部订单',collection_orders:'采集订单总数',
 collection_reports_skipped:'跳过订单和结算单采集',
 checking_environment:'检查环境权限',starting_environment:'启动环境',connecting_browser:'连接浏览器',
 identity_confirmed:'店铺身份已确认',collection_window:'设置采集窗口',collecting_product_list:'采集商品列表',collecting_analysis:'采集商品分析',collecting_ads:'采集广告数据',collecting_products:'采集商品列表',
 collecting_orders:'采集订单',collecting_settlements:'采集结算单',
 collection_checked:'核对采集结果',validating_collection:'校验采集包',collection_committed:'快照已保存',
 downloading_file:'下载货盘文件',file_verified:'文件校验通过',checking_listing_result:'核对上品结果',
 'manual.resolve':'人工核对记录',expired:'租约已失效',
 'claimed':'领取任务','identity.confirmed':'店铺身份确认','item.result':'执行结果','precheck.failed':'预检查失败',
 'collection.committed':'采集快照已保存','collection.rejected':'采集数据校验失败',
 'listing.preparing':'准备上品货盘','submission.intent':'保存提交意图','listing.result':'平台上品结果',
 'lease.expired':'执行租约失效',checking_language:'检查页面语言',switching_language:'切换页面语言',
 verifying_language:'核对页面语言',language_ready:'页面语言就绪',closing_account_menu:'关闭账号菜单',
 account_menu_closed:'账号菜单已关闭',language_failed:'页面语言检查失败',logged_in:'登录就绪',upload_parsing:'解析上品文件'
})

export function environmentSyncTargets<T extends MatrixDeviceStatus&{user_id:number}>(devices:T[],userId:number,config:{enabled:boolean;listing_enabled:boolean}){
 return devices.filter(device=>device.user_id===userId&&deviceSetup(device,config).canSync)
}

Object.assign(statusLabels,{opening_shop:'打开商品管理页',environment_ready:'目标环境已就绪','environment.bound':'结果按环境归档'})

Object.assign(statusLabels,{collection_count:'读取在售商品总数'})

Object.assign(statusLabels,{auto_login:'正在自动登录',login_submitted:'等待登录确认',waiting_verification:'等待人工验证'})

export function sortMatrixRows<T>(rows:T[],key:string,direction:'asc'|'desc'|null):T[]{
 if(!key||!direction)return rows
 function value(row:T):string|number|null{
  const raw=key.split('.').reduce((current:any,part)=>current?.[part],row)
  if(raw==null||raw==='')return null
  if(key==='snapshot.observed_at'||key==='snapshot.committed_at'){
   const timestamp=Date.parse(String(raw))
   return Number.isFinite(timestamp)?timestamp:null
  }
  if(key.startsWith('snapshot.')){
   const number=Number(raw)
   return Number.isFinite(number)?number:null
  }
  return String(raw)
 }
 return [...rows].sort((left,right)=>{
  const a=value(left),b=value(right)
  if(a===null)return b===null?0:1
  if(b===null)return -1
  const comparison=typeof a==='number'&&typeof b==='number'?a-b:String(a).localeCompare(String(b),'zh-CN',{numeric:true})
  return direction==='asc'?comparison:-comparison
 })
}

export function runEnvironmentScope(items:{environment_name?:string|null;container_code?:string|null;environment_id:number;shop_type?:string|null}[]){
 return items.map(item=>[item.environment_name||`环境 #${item.environment_id}`,item.container_code,item.shop_type&&shopTypeLabel(item.shop_type)].filter(Boolean).join(' / ')).join('、')||'—'
}

Object.assign(statusLabels,{flash_scan:'扫描商家秒杀活动',flash_pending:'待处理',flash_prepared:'续期数据已准备',flash_terminate_intent:'准备终止',flash_terminated:'旧活动已终止',flash_copy_intent:'准备复制',flash_draft_confirmed:'草稿已确认',flash_publish_intent:'准备发布',flash_created:'新活动已创建，正在核对',flash_published:'新活动已发布',flash_unknown:'结果待核对',flash_failed:'续期失败',flash_skipped:'已跳过',flash_cancelled:'已取消',flash_attention:'待核对活动',flash_resolved:'人工核对完成'})
Object.assign(statusLabels,{
 opening_statements:'打开结算单',exporting_settlements:'请求导出',waiting_settlement_export:'等待报表生成',
 downloading_settlement_export:'下载报表',saving_settlement_export:'导入报表','settlements.batch_saved':'结算报表已保存',
 opening_order_export:'打开管理订单',exporting_orders:'导出全部订单',downloading_orders:'下载订单报表',
 saving_orders:'保存订单','orders.saved':'订单报表已保存',
 opening_upload:'打开上传页',upload_parsed:'准备导入',listing_receipt:'核对上品回执',
 opening_product_analysis:'打开商品分析',collecting_product_analysis:'采集商品分析',
 collecting_product_analysis_missing:'补查商品分析',collection_api_diagnostic:'正在采集',
})

export function listingSummary(listing:any):string {
 if(!listing)return ''
 const accepted=listing.accepted_count ?? listing.accepted?.length ?? 0
 const total=listing.imported_count ?? ((listing.accepted?.length ?? 0)+(listing.rejected?.length ?? 0))
 if(listing.details_unverified)return total?`已处理 · 已确认成功 ${accepted}、拒绝 ${total-accepted}`:'已处理 · 商品明细待核实'
 return `成功 ${accepted} / 导入 ${total}`
}

// 运行历史按本环境结果展示，取消原因与身份信息分开处理。

const taskNames:Record<string,string>={
 'listing.catalog':'自动上品','promotion.flash_sale.renew':'秒杀续期',
 'promotion.flash_sale.collect':'同步秒杀活动','shop.collect':'店铺采集','shop.settlements.collect':'同步结算单',
 'shop.orders.collect':'同步订单','shop.reports.collect':'同步订单和结算单',
}
export const historyTaskName=(tasks:string[]=[])=>Object.keys(taskNames).filter(task=>tasks.includes(task)).map(task=>taskNames[task]).join(' + ')||'—'

type CurrentTask = {tasks:string[];status:string;stage:string;submission:string}

export function currentTaskSummary(tasks:CurrentTask[]=[]){
 const [latest]=tasks
 if(!latest)return null
 const {status,stage,submission}=latest
 const waitingForUser=status==='running'&&['waiting_login','waiting_verification'].includes(stage)
 const unknown=submission==='unknown'
 const needsAttention=status==='awaiting_attention'||waitingForUser||(status==='running'&&unknown)
 if(!needsAttention&&status!=='failed'&&status!=='partial_success')return null
 const state=unknown?label('unknown'):waitingForUser?label(stage):status==='failed'?'失败待处理':label(status)
 const name=historyTaskName(latest.tasks)
 return {text:`${name==='—'?'矩阵任务':name} · ${state}`,tone:needsAttention||unknown?'awaiting_attention':'failed'}
}

export function historyStatus(run:any,scope:any){
 if(!scope)return runDisplayStatus(run)
 const exact=(run.items||[]).filter((item:any)=>item.environment_id===scope.id)
 const items=exact.length?exact:run.items||[]
 const statuses=new Set(items.map(itemDisplayStatus))
 return statuses.size===1?itemDisplayStatus(items[0]):items.length?'mixed':'unknown'
}
export const historyStatusText=(status:string)=>status==='mixed'?'多项结果':statusLabels[status]||status||'—'

export function historyCancellation(item:any,run:any){
 if(item.status!=='cancelled')return ''
 if(item.error)return item.error
 if(run.stop_requested&&!item.execution?.started_at&&!item.attempts?.length)return '排队期间取消，尚未开始执行'
 return '未记录取消原因，请查看详情'
}

export function historyStopStage(item:any){
 if(!['failed','cancelled','partial_success','awaiting_attention'].includes(item.status))return ''
 const stage=item.execution?.stop_stage
 if(stage)return statusLabels[stage]||'其他阶段，请查看执行步骤'
 if(!item.execution?.started_at&&!item.attempts?.length)return '尚未开始执行'
 return '未记录，请查看详情'
}

export function historyDuration(item:any,now=Date.now()){
 const start=Date.parse(item.execution?.started_at||'')
 const end=item.execution?.ended_at?Date.parse(item.execution.ended_at):item.status==='running'?now:NaN
 if(!Number.isFinite(start)||!Number.isFinite(end)||end<start)return ''
 const seconds=Math.floor((end-start)/1000)
 const duration=seconds>=3600?`${Math.floor(seconds/3600)}小时${Math.floor(seconds%3600/60)}分`:seconds>=60?`${Math.floor(seconds/60)}分${seconds%60}秒`:`${seconds}秒`
 return `${item.status==='running'?'已执行':'耗时'} ${duration}`
}

export type ShopEnvironment={id:number;name:string;container_code:string;site:string|null;shop_type:string|null;shop:{id:number;name:string}|null}

export const settlementRanges = ['incremental', 30, 60, 90, 180, 360] as const
export type SettlementRange = typeof settlementRanges[number]
