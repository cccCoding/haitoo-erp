<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import FinanceBreakdown from './FinanceBreakdown.vue'
import TitlePagination from './TitlePagination.vue'
import axios from 'axios'
import { beijingInput, financeDefaults, financeInstant, financeQueryKey, validateFinanceQuery, validateFinanceUnitCost } from './finance'
import { dialogFocus as vDialogFocus } from './dialog-focus'
import SearchableSelect from './SearchableSelect.vue'
import DateTimePicker from './DateTimePicker.vue'
import FinanceDateRangePicker from './FinanceDateRangePicker.vue'

type DeletionCounts = {expenses:number; links:number; jobs:number; matches:number; disputes:number; orders:number; bills:number; erp_items:number; sku_costs:number; exchange_rates:number; ad_costs:number}
type DeletionPreview = {shop:Shop; counts:DeletionCounts; preview_token:string}
type ShopType = 'cross_border'|'local'
type Shop = {id:number; name:string; shop_type:ShopType; has_platform_data:boolean}
type Rate = {currency:string; rate:string|null; legacy:{shop_id:number;rate:string}[]}
type Sku = {shop_id:number; shop_name:string; base_sku:string; unit_cost:string|null; updated_at:string|null}
type Order = {id:number; shop_id:number; shop_name:string; shop_type:ShopType; order_number:string; paid_at:string; sales:string|null; settlement:string|null; cost:string|null; profit:string|null; statuses:string[]; currencies:any[]; items:any[]; bills:any[]}
type Summary = {[key:string]:any;shop_id:number|null; shop_name:string; order_count:number; converted_count:number; calculated_count:number; pending_count:number; erp_only_count:number; unit_count:number; calculated_unit_count:number; avg_profit_per_unit:string|null; sales:string|null; settlement:string|null; cost:string|null; profit:string|null; ad_cost:string|null; profit_after_ads:string|null; ad_record_count:number; ad_missing_currencies:string[]}
type Results = {summaries:Summary[]; total:Summary; orders:{items:Order[]; total:number}}
const props = defineProps<{token:string; user:any}>()
const emit = defineEmits<{unauthorized:[]}>()
const api = axios.create({baseURL:import.meta.env.VITE_API_URL || 'http://localhost:8000'})
const auth = () => ({headers:{Authorization:`Bearer ${props.token}`}})
const storageKey = `haitoro_finance_shop_${props.user.company_id}_${props.user.id}`
const shops = ref<Shop[]>([]), selectedShopIds = ref<number[]>([]), shopSearch = ref('')
const shopDropdown = ref<HTMLDetailsElement|null>(null)
function closeShopDropdownOutside(event: PointerEvent) {
  const dropdown = shopDropdown.value
  if (dropdown?.open && event.target instanceof Node && !dropdown.contains(event.target)) dropdown.open=false
}
const defaults = financeDefaults(), start = ref(defaults.start), end = ref(defaults.end)
const applied = ref<{ids:number[]; start:string; end:string}|null>(null)
const results = ref<Results|null>(null), pending = ref<{items:any[];total:number}>({items:[],total:0})
const skuSearch=ref(''), skuCostStatus=ref('unset'), selectedSkus=ref<string[]>([])
const expenseSearch=ref('')
const costDates=ref<Record<string,{start:string;end:string}>>({
  ads:{...defaults}, expenses:{...defaults}
})
const costPaths:Record<string,string>={skus:'sku-costs',ads:'ad-costs',expenses:'expenses'}
const appliedCost=ref('')
const costQueryError=computed(()=>{
  if(main.value!=='cost')return ''
  const range=costDates.value[tab.value]
  if(!selectedShopIds.value.length)return '请至少选择一个店铺'
  if(!range)return ''
  return validateFinanceQuery(selectedShopIds.value,range.start,range.end)
})
const costQuery=computed(()=>{
  if(main.value!=='cost'||costQueryError.value)return ''
  const params=new URLSearchParams()
  selectedShopIds.value.forEach(id=>params.append('shop_ids',String(id)))
  const range=costDates.value[tab.value]
  if(range){
    params.set('paid_from',financeInstant(range.start))
    params.set('paid_to',financeInstant(range.end,'end'))
  }
  if(tab.value==='skus'){
    params.set('sku_search',skuSearch.value.trim())
    params.set('sku_cost_status',skuCostStatus.value)
  }else if(tab.value==='expenses')params.set('note',expenseSearch.value.trim())
  return params.toString()
})
const costDirty=computed(()=>costQuery.value!==appliedCost.value)
function searchCosts(){
  if(!costQuery.value||saving.value)return
  error.value=''
  return reloadList(1,false,listPageSize.value,costQuery.value)
}

const rates = ref<Rate[]>([]), rateInputs = ref<Record<string,string>>({})
const loading = ref(false), saving = ref(false), initializing = ref(true), error = ref(''), notice = ref('')
const tab = ref('profit'), detail = ref<Order|null>(null), shopDialog = ref<'form'|'import'|'link'|'settings'|null>(null)
const managedShopSearch = ref(''), editingShopId = ref<number|null>(null), shopNameInput = ref<HTMLInputElement|null>(null)
const shopDraftName = ref(''), shopDraftType = ref<ShopType>('cross_border'), shopFormError = ref('')
const showImport = ref(false), importShopId = ref<number|null>(null), importKind = ref<'platform'|'erp'|'advertising'>('platform'), importFile = ref<File|null>(null)
const importSheets = ref<string[]>([]), importSheet = ref(''), importError = ref(''), fileInputKey = ref(0)
const history = ref<any[]>([])
const showDeletion = ref(false), deletionShopId = ref<number|null>(null), deletionPreview = ref<DeletionPreview|null>(null)
const deletionName = ref(''), deletionError = ref(''), previewLoading = ref(false)
let previewGeneration = 0
const deletionCountLabels: [keyof DeletionCounts,string][] = [['expenses','其他成本'],['links','矩阵关联'],['jobs','同步任务'],['matches','匹配记录'],['disputes','账单冲突'],['orders','财务订单'],['bills','后台账单'],['erp_items','ERP 商品明细'],['sku_costs','SKU 成本配置'],['exchange_rates','待统一的旧店铺汇率'],['ad_costs','广告日成本']]
function deletionSummary(counts:DeletionCounts) { return deletionCountLabels.map(([key,label])=>`${label} ${counts[key] ?? 0} 条`).join('，') }
const showCostDialog = ref(false), costDialogSkus = ref<{shop_id:number; base_sku:string}[]>([]), unitCost = ref(''), costFormError = ref('')
const exporting = ref('')
let generation = 0, disposed = false
const shopOptions = computed(() => shops.value.filter(s => s.name.toLowerCase().includes(shopSearch.value.trim().toLowerCase())))
const managedShops = computed(() => shops.value.filter(s => s.name.toLowerCase().includes(managedShopSearch.value.trim().toLowerCase())))
const shopPage = ref(1), shopPageSize = ref(20)
const shopPages = computed(() => Math.max(1, Math.ceil(managedShops.value.length / shopPageSize.value)))
const visibleShops = computed(() => {
  const offset = (shopPage.value - 1) * shopPageSize.value
  return managedShops.value.slice(offset, offset + shopPageSize.value)
})
watch([managedShopSearch, shopPageSize], () => { shopPage.value = 1 }, {flush:'sync'})
watch(shopPages, pages => { shopPage.value = Math.min(shopPage.value, pages) })
const editingShop = computed(() => shops.value.find(s => s.id===editingShopId.value))
const shopFormChanged = computed(() => !editingShop.value || shopDraftName.value.trim()!==editingShop.value.name || shopDraftType.value!==editingShop.value.shop_type)
const queryError = computed(() => validateFinanceQuery(selectedShopIds.value, start.value, end.value))
const dirty = computed(() => !!applied.value && financeQueryKey(selectedShopIds.value,start.value,end.value) !== financeQueryKey(applied.value.ids,applied.value.start,applied.value.end))
const main=ref('profit'), autoMode=ref(true)
const automatic=computed(()=>importKind.value==='erp' && autoMode.value)
const pendingReason=ref('')
const reasonLabels:Record<string,string>={missing:'矩阵未找到订单',unlinked:'店铺未关联',invalid:'关联失效',ready:'待重新匹配'}
const sourceLabels:Record<string,string>={matrix:'TK 矩阵订单',manual:'人工指定',specified:'指定店铺导入',bill:'结算账单',legacy:'历史自动匹配'}
const reconciliationHelp:Record<string,string>={
  pending:'已导入 ERP 订单，但尚未确定所属店铺。系统按订单编号自动核对已关联的 TK 矩阵订单和结算账单。重新自动匹配会检查全部待匹配订单，不受筛选条件限制。',
  missing_erp:'已获取平台结算账单，但缺少对应的 ERP 订单数据。请补导 ERP 数据，以获取商品 SKU、数量及下单时间。',
  missing_bill:'已导入 ERP 订单并确定所属店铺，但尚未获取对应结算账单。请等待平台结算及自动同步，或手动补导账单。',
  conflict:'同一订单匹配到多个店铺，或不同来源的结算数据存在差异。请核对后确认订单归属或选择正确的结算账单。',
  history:'查看财务数据的导入、同步、修改及其他操作记录，便于追溯数据变更。'
}
const tabs:Record<string,string[][]>={
  cost:[['skus','SKU 成本'],['ads','广告成本'],['expenses','其他成本']],
  check:[['pending','ERP 待匹配'],['missing_erp','待补 ERP'],['missing_bill','缺少结算'],['conflict','匹配冲突'],['history','操作记录']]
}
const operation:Record<string,string>={link:'矩阵关联',matrix:'矩阵自动同步',match:'处理对账',expense:'其他成本',multi_erp:'多店铺 ERP',sku:'SKU 成本',rate:'汇率设置'}
const columns=[['total_count','总订单'],['order_count','已结算'],['erp_only_count','未结算'],['unit_count','总销量'],['sales','销售额'],['settlement','结算金额'],['cost','商品成本'],['ad_cost','广告成本'],['other_cost','其他成本'],['net_profit','核算利润'],['avg_profit_per_unit','件均利润']]
const sortKey=ref('net_profit'), direction=ref(-1)
function sortBy(k:string){direction.value=sortKey.value===k?-direction.value:-1; sortKey.value=k}
const profitPage=ref(1), profitPageSize=ref(20)
const profitPanel=ref<HTMLElement|null>(null)
function changeProfitPage(page:number, size=profitPageSize.value){
  profitPageSize.value=size
  profitPage.value=page
  if(profitPanel.value && profitPanel.value.getBoundingClientRect().top<0)
    profitPanel.value.scrollIntoView({block:'start'})
}
watch([sortKey,direction,()=>applied.value && financeQueryKey(applied.value.ids,applied.value.start,applied.value.end)],
  ()=>{profitPage.value=1})
const summaryRows=computed(()=>{
  if(!results.value)return []
  const counts=(row:Summary):Summary=>({...row,total_count:row.order_count+row.erp_only_count})
  const rows=results.value.summaries.map(counts).sort((a,b)=>{
    const x=a[sortKey.value], y=b[sortKey.value]
    return x===null?Number(y!==null):y===null?-1:(Number(x)-Number(y))*direction.value
  })
  const offset=(profitPage.value-1)*profitPageSize.value
  return [...rows.slice(offset,offset+profitPageSize.value),counts(results.value.total)]
})
const drillKinds:Record<string,string>={
  total_count:'all',order_count:'settled',erp_only_count:'unsettled',unit_count:'skus',cost:'skus',ad_cost:'ads',other_cost:'expenses'
}
const breakdown=ref<{ids:number[];name:string;start:string;end:string;kind:string}|null>(null)
function drill(row:Summary,kind:string){
  const query=applied.value
  if(!query)return
  breakdown.value={...query, ids:row.shop_id?[row.shop_id]:[...query.ids],
    name:row.shop_id?row.shop_name:'所选店铺合计（'+query.ids.length+' 家）',kind}
}
function reconcile(kind:string){
  main.value='check'
  changeTab(kind)
}
type MatrixChoice = {value:number; name:string; matrix_id:number; shop_type:ShopType; label:string}
type SyncSettings = {sync_settlements:boolean; sync_ads:boolean}
type MatrixLink = SyncSettings & {name:string; status:string; synced_at:string|null}
const syncDraft=ref<SyncSettings>({sync_settlements:false,sync_ads:false})
function syncLabel(link:SyncSettings){
  return [link.sync_settlements && '结算单',link.sync_ads && '广告费用'].filter(Boolean).join('、') || '仅订单匹配'
}
const matrix=ref<{choices:MatrixChoice[];links:Record<number,MatrixLink>}>({choices:[],links:{}})
const matrixNames=ref<Record<string,string>>({})
const matrixLoading=ref(false), matrixFailed=ref(false)
const matrixSearch=ref(''), selectedEnv=ref('')
const choiceKey=(choice:MatrixChoice)=>choice.value+':'+choice.matrix_id
const matrixOptions=computed(()=>{
  const query=matrixSearch.value.trim().toLowerCase()
  return matrix.value.choices.filter(c=>(shopDialog.value==='import'||c.shop_type===editingShop.value?.shop_type) && c.label.toLowerCase().includes(query))
})
const selectedChoice=computed(()=>matrixOptions.value.find(c=>choiceKey(c)===selectedEnv.value))
const matrixBatch=computed(()=>matrix.value.choices
  .filter(c=>choiceKey(c) in matrixNames.value)
  .map(c=>({name:matrixNames.value[choiceKey(c)].trim(),matrix:{environment_id:c.value,matrix_id:c.matrix_id,...syncDraft.value}})))
const batchError=computed(()=>{
  if(matrixBatch.value.length!==Object.keys(matrixNames.value).length)return '部分已选店铺已不可导入，请清空后重新选择'
  if(matrixBatch.value.length>500)return '一次最多导入 500 家店铺'
  const names=new Set(shops.value.map(s=>s.name))
  for(const item of matrixBatch.value){
    if(!item.name || item.name.length>120)return '请将每家财务店铺名称设为 1 至 120 个字符'
    if(names.has(item.name))return '财务店铺名称“'+item.name+'”重复，请修改名称'
    names.add(item.name)
  }
  return ''
})
const allVisibleSelected=computed(()=>matrixOptions.value.length>0 && matrixOptions.value.every(c=>choiceKey(c) in matrixNames.value))
function selectMatrix(choices:MatrixChoice[],checked:boolean){
  shopFormError.value=''
  for(const choice of choices){
    const key=choiceKey(choice)
    if(checked)matrixNames.value[key]??=choice.name.trim()
    else delete matrixNames.value[key]
  }
}
let matrixRequest=0
async function refreshMatrix(){
  const request=++matrixRequest
  matrixLoading.value=true
  try{
    const {data}=await api.get('/finance/matrix',auth())
    if(!disposed && request===matrixRequest){matrix.value=data;matrixFailed.value=false}
  }catch(e){
    if(!disposed && request===matrixRequest){matrixFailed.value=true;fail(e)}
  }finally{if(request===matrixRequest)matrixLoading.value=false}
}
async function matrixAction(action:'link'|'unlink'|'sync'|'settings',shop:Shop){
  if(saving.value)return
  if(action==='unlink'&&!confirm('解除“'+shop.name+'”的矩阵关联？历史账单和人工归属会保留。仅依靠该关联匹配的 ERP 订单将退回待匹配。'))return
  const url='/finance/shops/'+shop.id+'/matrix'
  saving.value=true;shopFormError.value='';error.value=''
  try{
    if(action==='unlink')await api.delete(url,auth())
    else if(action==='settings')await api.put(url+'/settings',syncDraft.value,auth())
    else if(action==='sync')await api.post(url+'/sync',{},auth())
    else {
      const choice=selectedChoice.value
      if(!choice)return
      await api.put(url,{environment_id:choice.value,matrix_id:choice.matrix_id,...syncDraft.value},auth())
    }
    shopDialog.value=null
    selectedEnv.value=''
    notice.value=shop.name+(action==='unlink'?' 已解除关联':action==='settings'?' 已保存同步设置':' 已提交同步任务')
    await refreshMatrix()
  }catch(e){shopFormError.value=fail(e)}finally{saving.value=false}
}
let polling:ReturnType<typeof setInterval>|undefined
const page=ref(1), term=ref(''), list=ref<{total:number;items:any[];reasons?:Record<string,number>;counts?:{all:number;set:number;unset:number}}>({total:0,items:[]})
const showShopFilter = computed(() => ['missing_erp','missing_bill','conflict'].includes(tab.value))
const reconciliationShopId = ref<number|null>(null)
const reconciliationShops = computed(() => [{id:null,name:'全部店铺'}, ...shops.value])
const skuPageSizes=[200,500,1000,2000]
const skuPageSize=ref(skuPageSizes[0]), otherPageSize=ref(20), listLoading=ref(false)
const listPageSize=computed(()=>tab.value==='skus' ? skuPageSize.value : otherPageSize.value)
const historyPage=ref(1), historyPageSize=ref(20)
const historyRows=computed(()=>{
  const start=(historyPage.value-1)*historyPageSize.value
  return history.value.slice(start,start+historyPageSize.value)
})
watch(history,()=>{historyPage.value=1})
let listRequest=0
async function reloadList(target=1,download=false,size=listPageSize.value,filters=appliedCost.value):Promise<void>{
  const cost=main.value==='cost'
  if(cost ? !filters : main.value!=='check'||tab.value==='history')return
  const path=cost ? costPaths[tab.value] : 'reconciliation'
  const params=new URLSearchParams(cost?filters:'')
  params.set('page',String(target));params.set('page_size',String(size))
  if(!cost){
    if(tab.value==='pending')params.set('reason',pendingReason.value)
    if(showShopFilter.value && reconciliationShopId.value!==null)params.set('shop_id',String(reconciliationShopId.value))
    params.set('q',term.value);params.set('kind',tab.value);params.set('download',String(download))
  }
  const request=download ? listRequest : ++listRequest
  if(!download)listLoading.value=true
  try{
    const {data}=await api.get('/finance/'+path+'?'+params,{...auth(),responseType:download?'blob':'json'})
    if(download){
      const a=document.createElement('a');a.href=URL.createObjectURL(data);a.download='财务对账.xlsx';a.click()
      setTimeout(()=>URL.revokeObjectURL(a.href),1000);return
    }
    if(request===listRequest){
      const last=Math.max(1,Math.ceil(data.total/size))
      if(target>last)return reloadList(last,false,size,filters)
      if(cost){appliedCost.value=filters;selectedSkus.value=[]}
      list.value=data;page.value=target
      if(tab.value==='skus')skuPageSize.value=size
      else otherPageSize.value=size
    }
  }catch(e){if(request===listRequest)fail(e)}finally{
    if(!download && request===listRequest)listLoading.value=false
  }
}
function changeTab(value:string){
  reconciliationShopId.value=null
  draft.value=null;tab.value=value;term.value='';pendingReason.value='';list.value={items:[],total:0};listRequest++
  page.value=1;listLoading.value=false;historyPage.value=1
  appliedCost.value='';selectedSkus.value=[]
  if(main.value==='cost'){searchCosts();return}
  if(value==='history')loadHistory().catch(fail)
  else reloadList()
}
function switchMain(value:string){
  main.value=value
  if(value==='shops'){refreshMatrix();managedShopSearch.value='';return}
  changeTab(value==='profit'||value==='settings' ? value : tabs[value][0][0])
  if(value==='settings'){settings().catch(fail);return}
  if(value==='profit'){settings().catch(fail);loadResults()}
}
async function mutate(work:()=>Promise<any>){
  if(saving.value)return
  saving.value=true;error.value=''
  try{
    const response=await work()
    draft.value=null;notice.value=response?.data?.summary||'已保存'
    await Promise.all([settings(),loadResults(),reloadList(),loadHistory()])
  }catch(e){fail(e)}finally{saving.value=false}
}
function closeExpense(){if(!saving.value)draft.value=null}
const draft=ref<any>(null)
function expenseForm(row?:any){
  if(saving.value)return
  error.value=''
  draft.value=row ? {...row} : {shop_id:selectedShopIds.value[0],amount:'',note:'',currency:'CNY',cost_date:beijingInput(new Date())}
}
function saveExpense(){
  const d=draft.value
  mutate(()=>d.id?api.put('/finance/expenses/'+d.id,d,auth()):api.post('/finance/expenses',d,auth()))
}
function removeExpense(r:any){
  if(confirm('确认删除 '+shopName(r.shop_id)+' '+r.cost_date+' 其他成本 '+r.amount+' '+r.currency+' '+r.note+'？'))mutate(()=>api.delete('/finance/expenses/'+r.id,auth()))
}
function rematch(){
  mutate(()=>api.post('/finance/rematch',{},auth()))
}
function resolveRow(r:any,choice?:string){
  if(!confirm('确认处理订单 '+r.order_number+'？此操作会更新核算数据。'))return
  mutate(()=>choice?api.post('/finance/disputes/'+r.id+'/'+choice,r.options,auth()):api.post('/finance/matches/'+r.id+'/'+r.target,{},auth()))
}
function linesText(lines:any[][]){return lines.map(v=>[v[0],v[1],v[2],'结算 '+v[3],'收入 '+v[4]].filter(Boolean).join(' · ')).join(' / ')||'无账单'}



const allPageSelected = computed(() => !!list.value.items.length && list.value.items.every(s => selectedSkus.value.includes(skuKey(s))))
const importShop = computed(() => shops.value.find(shop => shop.id===importShopId.value))
const importShopOptions = computed(() => shops.value.map(shop => ({value:shop.id,label:`${shop.name} · ${shopTypeLabel(shop.shop_type)}`})))
const importRule = computed(() => importKind.value==='advertising' ? '同日期、同币种的成本先汇总；重导覆盖对应日成本，其他记录保留。日期为 -、合计、总计的汇总行忽略。成本允许为零，不能为负数。' : importKind.value==='erp' ? '同订单重复 SKU 数量相加；重导将替换该订单全部商品。' :
  importShop.value?.shop_type==='local' ? '仅读取订单交易。同店铺、同订单的行先汇总；重导覆盖该订单金额，其他订单保留。重导须包含该订单的完整账单。' :
  '同一订单、结算单、SKU 的订单交易逐行汇总，金额相同的行也计入。重导覆盖对应组，其他组保留；重导须包含对应组的全部记录。')
function shopTypeLabel(value:ShopType) { return value==='local' ? '本土店' : '跨境店' }
function shopName(id:number) { return shops.value.find(s => s.id===id)?.name || '店铺已删除' }
function amount(value:string|null) { if(value===null) return '—'; const [whole, cents='00']=value.split('.'); return `¥ ${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${cents.padEnd(2,'0')}` }
function date(value:string|null) { if(!value)return '—'; return new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Hong_Kong',hour12:false}) }
function fail(e:any) {
  if (e.response?.status===401) emit('unauthorized')
  const value = e.response?.data?.detail
  const message = typeof value==='string' ? value : value?.message || '操作失败，请重试'
  error.value = message
  return message
}
async function settings() {
  const {data} = await api.get('/finance/settings',auth())
  if (disposed) return
  rates.value = data.rates
  rateInputs.value = Object.fromEntries(rates.value.map(r => [r.currency,r.rate ?? '']))
}
async function loadHistory() { const {data} = await api.get('/finance/imports?include_settings=true',auth()); if (!disposed) history.value=data }
async function loadShops() {
  const {data}=await api.get('/finance/shops',auth()); if (disposed) return
  shops.value=data
}
function openShopDialog(shop?:Shop,mode:'form'|'link'|'import'|'settings'='form') {
  const link=mode==='settings' && shop ? matrix.value.links[shop.id] : undefined
  syncDraft.value={sync_settlements:link?.sync_settlements ?? false,sync_ads:link?.sync_ads ?? false}
  selectedEnv.value=''
  matrixSearch.value=''
  matrixNames.value={}
  editingShopId.value=shop?.id ?? null
  shopDraftName.value=shop?.name ?? ''
  shopDraftType.value=shop?.shop_type ?? 'cross_border'
  shopFormError.value=''
  shopDialog.value=mode
  if(mode==='import')void refreshMatrix()
}
function closeShopDialog() {
  if(!saving.value)shopDialog.value=null
}
async function loadResults(next = applied.value): Promise<boolean> {
  if (!next) return false
  const id = ++generation, query = {...next, ids:[...next.ids]}
  loading.value=true; error.value=''
  try {
    const params = new URLSearchParams()
    query.ids.forEach(s => params.append('shop_ids',String(s)))
    params.set('paid_from',financeInstant(query.start)); params.set('paid_to',financeInstant(query.end,'end'))
    params.set('page_size','1');params.set('sku_page_size','1')
    const pendingParams = new URLSearchParams()
    query.ids.forEach(s => pendingParams.append('shop_ids',String(s)))
    pendingParams.set('page_size','1')
    const [response, missing] = await Promise.all([
      api.get('/finance/results?'+params,auth()), api.get('/finance/pending-payment-time?'+pendingParams,auth())
    ])
    if (id!==generation || disposed) return false
    results.value=response.data; pending.value=missing.data; applied.value=query
    return true
  } catch(e:any) { if (id===generation && !disposed) fail(e); return false }
  finally { if (id===generation && !disposed) loading.value=false }
}
async function search() {
  if (queryError.value) { error.value=queryError.value; return }
  const next={ids:[...selectedShopIds.value],start:start.value,end:end.value}
  detail.value=null
  if (selectedShopIds.value.length===1) localStorage.setItem(storageKey,String(selectedShopIds.value[0]))
  await loadResults(next)
}
async function exportOrders(kind:'profit'|'missing-bills'|'pending-order-time',shopId:number|null=null) {
  if (!applied.value || exporting.value) return
  const key=`${kind}:${shopId ?? 'all'}`, params=new URLSearchParams()
  ;(shopId===null ? applied.value.ids : [shopId]).forEach(id=>params.append('shop_ids',String(id)))
  if (kind!=='pending-order-time') {
    params.set('paid_from',financeInstant(applied.value.start)); params.set('paid_to',financeInstant(applied.value.end,'end'))
  }
  exporting.value=key; error.value=''
  try {
    const {data}=await api.get(`/finance/exports/${kind}?${params}`,{...auth(),responseType:'blob'})
    const url=URL.createObjectURL(data), link=document.createElement('a')
    link.href=url; link.download=kind==='profit'?'店铺利润.xlsx':kind==='missing-bills' ? '缺后台账单订单.xlsx' : '下单时间待补订单.xlsx'
    document.body.appendChild(link); link.click(); link.remove(); setTimeout(()=>URL.revokeObjectURL(url),1000)
  } catch(e:any) {
    if (e.response?.data instanceof Blob) {
      try { e.response.data=JSON.parse(await e.response.data.text()) } catch {}
    }
    fail(e)
  } finally { exporting.value='' }
}
function skuKey(sku:Pick<Sku,'shop_id'|'base_sku'>) { return JSON.stringify([sku.shop_id,sku.base_sku]) }
function toggleAll() { selectedSkus.value=allPageSelected.value ? [] : list.value.items.map(s=>skuKey(s)) }
async function importMatrixShops(){
  const batch=matrixBatch.value
  if(saving.value || matrixFailed.value || !batch.length || batchError.value)return
  saving.value=true
  shopFormError.value=error.value=''
  try{
    const {data}=await api.post<Shop[]>('/finance/shops/from-matrix',batch,auth())
    const allSelected=selectedShopIds.value.length===shops.value.length
    shops.value.push(...data)
    managedShopSearch.value=''
    shopPage.value=Math.floor((shops.value.length-data.length)/shopPageSize.value)+1
    shopDialog.value=null
    notice.value='已导入 '+data.length+' 家店铺，已分别提交同步任务'
    await refreshMatrix()
    if(allSelected && selectedShopIds.value.length<500){
      selectedShopIds.value=shops.value.slice(0,500).map(s=>s.id)
      await search()
    }
  }catch(e:any){
    if(shopDialog.value==='import'){
      shopFormError.value=fail(e)
      await refreshMatrix()
    }else error.value='店铺已导入，查询结果刷新失败，请重新查询'
  }finally{saving.value=false}
}
async function saveShop() {
  if (saving.value || !shopFormChanged.value) return
  const name=shopDraftName.value.trim(), editing=editingShop.value
  shopFormError.value=''
  if (!name) { shopFormError.value='请输入店铺名称'; shopNameInput.value?.focus(); return }
  if (shops.value.some(s => s.id!==editing?.id && s.name===name)) { shopFormError.value='已有同名店铺，请使用其他名称'; return }
  saving.value=true
  let saved=false
  try {
    const payload={name,shop_type:shopDraftType.value}
    const {data}=editing ? await api.patch(`/finance/shops/${editing.id}`,payload,auth()) : await api.post('/finance/shops',payload,auth())
    shops.value=editing ? shops.value.map(s=>s.id===data.id ? data : s) : [...shops.value,data]
    editingShopId.value=data.id; shopDraftName.value=data.name; shopDraftType.value=data.shop_type
    if (!managedShops.value.some(s=>s.id===data.id)) managedShopSearch.value=''
    shopPage.value = Math.floor(managedShops.value.findIndex(s => s.id === data.id) / shopPageSize.value) + 1
    if (detail.value && detail.value.shop_id===data.id) detail.value={...detail.value,shop_name:data.name,shop_type:data.shop_type}
    saved=true
    shopDialog.value=null
    notice.value=editing ? '店铺信息已保存' : '已新增店铺“'+data.name+'”'
    if (!editing && selectedShopIds.value.length===shops.value.length-1 && shops.value.length<=500) {
      selectedShopIds.value=shops.value.map(s=>s.id); await search()
    } else if (!selectedShopIds.value.length) { selectedShopIds.value=[data.id]; await search() }
    else if (editing && !await loadResults()) error.value='店铺已保存，查询结果刷新失败，请返回利润分析重新查询'
    if (editing) await loadHistory()
  } catch(e:any) {
    if (e.response?.status===401) emit('unauthorized')
    if(saved) error.value='店铺已保存，部分数据刷新失败，请返回利润分析重新查询'
    else shopFormError.value=typeof e.response?.data?.detail==='string' ? e.response.data.detail : '保存失败，请重试'
  } finally { saving.value=false }
}
function closeDeletion() {
  if (saving.value) return
  showDeletion.value=false; previewGeneration++; previewLoading.value=false
}
async function openDeletion(shopId:number) {
  showDeletion.value=true
  deletionShopId.value=shopId
  deletionPreview.value=null; deletionName.value=''; deletionError.value=''
  const id=++previewGeneration
  previewLoading.value=true
  try {
    const {data}=await api.get(`/finance/shops/${shopId}/deletion-preview`,auth())
    if (id===previewGeneration && !disposed) deletionPreview.value=data
  } catch(e:any) {
    if (id===previewGeneration && !disposed) deletionError.value=fail(e)
  } finally { if (id===previewGeneration && !disposed) previewLoading.value=false }
}
async function deleteShop() {
  const preview=deletionPreview.value
  if (saving.value || !preview || deletionName.value!==preview.shop.name) return
  saving.value=true; deletionError.value=''; error.value=''
  let deleted=false
  try {
    await api.delete(`/finance/shops/${preview.shop.id}`,{...auth(),data:{confirm_name:deletionName.value,preview_token:preview.preview_token}})
    deleted=true; showDeletion.value=false; previewGeneration++
    generation++; loading.value=false; results.value=null; applied.value=null; pending.value={items:[],total:0}
    detail.value=null; selectedSkus.value=[]
    shops.value=shops.value.filter(shop=>shop.id!==preview.shop.id);refreshMatrix()
    selectedShopIds.value=selectedShopIds.value.filter(id=>id!==preview.shop.id)
    if (localStorage.getItem(storageKey)===String(preview.shop.id)) localStorage.removeItem(storageKey)
    notice.value=`财务店铺“${preview.shop.name}”及全部关联数据已删除。`
    await Promise.all([loadShops(),settings(),loadHistory()])
    selectedShopIds.value=selectedShopIds.value.filter(id=>shops.value.some(shop=>shop.id===id))
    if (!selectedShopIds.value.length) selectedShopIds.value=shops.value.slice(0,500).map(s=>s.id)
    if (selectedShopIds.value.length && !queryError.value && !await loadResults({ids:[...selectedShopIds.value],start:start.value,end:end.value})) error.value='店铺已删除，请刷新页面'
  } catch(e:any) {
    if (deleted) error.value='店铺已删除，请刷新页面'
    else {
      deletionError.value=fail(e)
      if ([404,409].includes(e.response?.status)) { deletionPreview.value=null; deletionName.value='' }
    }
  } finally { saving.value=false }
}
function openImport() {
  importKind.value='erp'
  autoMode.value=true
  importShopId.value=null
  importFile.value=null; importSheets.value=[]; importSheet.value=''; importError.value=''; fileInputKey.value++; showImport.value=true
}
function selectImportShop(value:string|number|null) {
  importShopId.value=typeof value==='number' ? value : null
  importSheets.value=[]; importSheet.value=''; importError.value=''
}
function fileChanged(event:Event) {
  importFile.value=(event.target as HTMLInputElement).files?.[0] || null
  importSheets.value=[]; importSheet.value=''; importError.value=''
}
async function upload() {
  importError.value=''
  if ((!automatic.value && !importShopId.value) || !importFile.value) { importError.value='请选择目标店铺和 XLSX 文件'; return }
  if (!/\.xlsx$/i.test(importFile.value.name) || importFile.value.size>20*1024*1024) { importError.value='仅支持不超过 20MB 的 XLSX 文件'; return }
  if (importSheets.value.length && !importSheet.value) { importError.value='请选择需要导入的工作表'; return }
  saving.value=true; error.value=''
  try {
    const data = new FormData(); data.append('file',importFile.value); if (importSheet.value) data.append('sheet_name',importSheet.value)
    const response = await api.post(automatic.value?'/finance/imports/erp':`/finance/shops/${importShopId.value}/imports/${importKind.value}`,data,auth())
    const c=response.data
    notice.value=c.summary ? [c.summary,...Object.entries(c.shops).map(([id,v]:[string,any])=>shopName(Number(id))+' 新增 '+v.created+'，更新 '+v.updated+'，未变化 '+v.unchanged)].join(' · ') : `导入成功：新增 ${c.created}，更新 ${c.updated}，未变化 ${c.unchanged} ${c.unit}；忽略${importKind.value==='advertising' ? '汇总' : '非订单'}行 ${c.ignored}。`
    showImport.value=false; selectedSkus.value=[]
    await Promise.all([settings(),loadHistory(),loadResults(),loadShops(),reloadList()])
  } catch(e:any) {
    const sheets=e.response?.data?.detail?.sheets
    if (sheets) { importSheets.value=sheets; importSheet.value=''; importError.value='检测到多个符合条件的工作表，请选择后重新导入' }
    else importError.value=fail(e)
  } finally { saving.value=false }
}
function openCostDialog() {
  if (!selectedSkus.value.length) return
  costDialogSkus.value=list.value.items.filter(s => selectedSkus.value.includes(skuKey(s))).map(s => ({shop_id:s.shop_id,base_sku:s.base_sku})); unitCost.value=''; costFormError.value=''; showCostDialog.value=true
}
async function saveSkuCosts() {
  costFormError.value=validateFinanceUnitCost(unitCost.value)
  if (costFormError.value || saving.value) return
  saving.value=true; error.value=''
  try {
    const {data}=await api.put('/finance/sku-costs',{items:costDialogSkus.value,unit_cost:unitCost.value.trim()},auth())
    notice.value=`已保存 ${data.updated} 条店铺 SKU 的单件衣服成本，相关历史订单已重新核算。`
    showCostDialog.value=false; selectedSkus.value=[]; await reloadList(page.value)
  } catch(e:any) { costFormError.value=fail(e) } finally { saving.value=false }
}
async function saveRates() {
  const changedRates=rates.value.filter(r=>r.currency!=='CNY' && rateInputs.value[r.currency]!=='' && rateInputs.value[r.currency]!==r.rate)
  const items=changedRates.map(r=>({currency:r.currency,rate:rateInputs.value[r.currency]}))
  if (!items.length) { notice.value='没有需要保存的修改'; return }
  saving.value=true; error.value=''
  try {
    await api.put('/finance/exchange-rates',{items},auth())
    notice.value='公司汇率已保存，所有店铺的历史订单、广告和其他成本均按新汇率核算。'
    await Promise.all([settings(),loadResults()])
  } catch(e:any) { fail(e) } finally { saving.value=false }
}
onMounted(async () => {
  document.addEventListener('pointerdown',closeShopDropdownOutside,true)
  try {
    await loadShops(); if(disposed)return
    polling=setInterval(()=>{if(main.value==='shops'&&!saving.value)refreshMatrix()},8000)
    selectedShopIds.value=shops.value.slice(0,500).map(s=>s.id)
    await Promise.all([settings(),loadHistory()])
    if (!disposed && selectedShopIds.value.length) await search()
  } catch(e:any) { if (!disposed) fail(e) } finally { if (!disposed) initializing.value=false }
})
onUnmounted(() => { clearInterval(polling); document.removeEventListener('pointerdown',closeShopDropdownOutside,true); disposed=true; generation++ })
</script>

<template>
  <section class="page finance-page">
    <header class="finance-title">
      <div class="material-usage-tabs" role="navigation" aria-label="财务统计"><button v-for="[key,label] in [['profit','利润分析'],['check','数据对账'],['cost','成本管理'],['shops','店铺管理'],['settings','汇率设置']]" :key="key" :aria-current="main===key?'page':undefined" :class="{active:main===key}" :disabled="saving||initializing" @click="switchMain(key)">{{label}}</button></div>
      <button class="primary" @click="openImport" :disabled="!shops.length || saving">导入数据</button>
    </header>
    <p v-if="error && !draft" class="finance-alert finance-error" role="alert">{{error}}</p>
    <p v-if="notice" class="finance-alert finance-success" role="status">{{notice}}<button aria-label="关闭提示" @click="notice=''">×</button></p>
    <section v-if="main==='profit'||main==='cost'" class="finance-panel finance-filters" aria-label="财务查询条件">
      <nav v-if="main==='cost'" class="finance-tabs" aria-label="成本管理">
        <button v-for="[key,label] in tabs.cost" :key="key" :class="{active:tab===key}" :aria-current="tab===key?'page':undefined"
          :disabled="initializing||saving" @click="changeTab(key)">{{label}}</button>
      </nav>
      <div class="finance-filter-fields" :class="{'cost-filters':main==='cost'}">
        <div class="finance-shop-field"><label id="finance-shop-label">店铺 <b>*</b></label><details ref="shopDropdown" class="finance-shop-select"><summary aria-labelledby="finance-shop-label">{{selectedShopIds.length ? `已选择 ${selectedShopIds.length} 个店铺` : '请选择店铺'}}<span>⌄</span></summary><div class="finance-shop-options"><input v-model="shopSearch" aria-label="搜索店铺" placeholder="搜索店铺名称"/><button @click="selectedShopIds=shopOptions.slice(0,500).map(s=>s.id)">全选</button><button @click="selectedShopIds=[]">清空</button><label v-for="shop in shopOptions" :key="shop.id"><input v-model="selectedShopIds" type="checkbox" :value="shop.id" :aria-label="shop.name"/>{{shop.name}}</label><p v-if="!shopOptions.length">暂无店铺</p></div></details></div>
        <template v-if="main==='cost'">
          <template v-if="tab==='skus'">
            <label>成本状态<select v-model="skuCostStatus" aria-label="成本设置状态" @change="searchCosts">
              <option value="all">全部状态</option><option value="set">已设置</option><option value="unset">未设置</option>
            </select></label>
            <label>基础 SKU<input v-model="skuSearch" type="search" maxlength="120" placeholder="输入基础 SKU 前缀" @keyup.enter="searchCosts"/></label>
          </template>
          <FinanceDateRangePicker v-else :key="tab" v-model:start="costDates[tab].start" v-model:end="costDates[tab].end"
            :label="tab==='ads'?'广告日期':'记账日期'"
            :disabled="saving||initializing"/>
          <label v-if="tab==='expenses'">备注<input v-model="expenseSearch" type="search" maxlength="523" placeholder="搜索备注关键词" @keyup.enter="searchCosts"/></label>
          <button class="primary finance-query" :disabled="listLoading||saving||initializing||!!costQueryError" @click="searchCosts">{{listLoading?'查询中…':'查询'}}</button>
          <button v-if="tab==='expenses'" class="primary finance-query erp-add" :disabled="saving||!shops.length" @click="expenseForm()">记一笔</button>
        </template>
        <template v-else>
        <FinanceDateRangePicker :preset-keys="['lastMonth','thisMonth','last30','last90','last180','last365']" v-model:start="start" v-model:end="end" :disabled="saving || initializing"/>
        <button class="primary finance-query" :disabled="loading || saving || initializing || !!queryError" @click="search">{{loading ? '查询中…' : '查询'}}</button>
        </template>
      </div>
      <div v-if="main==='profit' && selectedShopIds.length" class="finance-shop-tags">
        <span v-for="id in selectedShopIds.slice(0,4)" :key="id">{{shopName(id)}}</span>
        <span v-if="selectedShopIds.length > 4">另 {{selectedShopIds.length - 4}} 家</span>
      </div>
      <div v-if="main==='cost' && !initializing && !listLoading && (costQueryError || costDirty)" class="finance-filter-note">
        <span v-if="costQueryError" class="finance-invalid">{{costQueryError}}</span><strong v-else>筛选条件未应用，请点击查询</strong>
      </div>
      <div v-if="main==='profit' && (queryError || dirty)" class="finance-filter-note"><span v-if="queryError" class="finance-invalid">{{queryError}}</span><strong v-else-if="dirty">筛选条件未应用，请点击查询</strong></div>
    </section>
    <p v-if="initializing" class="empty">正在加载财务数据…</p>
    <section v-else-if="!shops.length && main!=='shops' && main!=='settings'" class="finance-panel finance-empty"><h2>先添加一个店铺</h2><p>在店铺管理中新增店铺后，即可导入后台账单、ERP 商品明细和广告成本。</p><button class="primary" @click="switchMain('shops')">打开店铺管理</button></section>
    <template v-if="main==='profit' && results && applied">
      <section ref="profitPanel" class="finance-panel">
        <div class="finance-section-title"><h2>店铺利润分析</h2><button :disabled="!!exporting" @click="exportOrders('profit')">导出利润表</button></div>
        <p class="finance-applied-range">{{applied.start}} 至 {{applied.end}} · 北京时间 · 人民币</p>
        <div class="finance-table-scroll"><table class="finance-table profit-table">
          <thead><tr><th>店铺</th><th v-for="[k,label] in columns" :key="k"><button @click="sortBy(k)">{{label}} {{sortKey===k?(direction===1?'↑':'↓'):'↕'}}</button></th><th>核算进度</th></tr></thead>
          <tbody><tr v-for="r in summaryRows" :key="r.shop_id??0">
            <td><button @click="drill(r,'all')">{{r.shop_id?r.shop_name:results.summaries.length>profitPageSize?'全部合计':'合计'}}</button></td>
            <td v-for="[k,label] in columns" :key="k" :class="{'finance-negative':Number(r[k])<0,'total-profit':r.shop_id===null && k==='net_profit'}">
              <button v-if="drillKinds[k]" :title="'查看'+label+'明细'" @click="drill(r,drillKinds[k])">{{k.endsWith('_count')?r[k]:amount(r[k])}}</button>
              <template v-else>{{amount(r[k])}}</template>
            </td>
            <td class="progress-cell">
              <div v-if="r.total_count" class="accounting-progress">
                <div class="progress-counts">
                  <button @click="drill(r,'calculated')">已核算 <b>{{r.calculated_count}}</b></button>
                  <button :class="{warning:r.pending_count+r.erp_only_count}" @click="drill(r,'pending')">待核算 <b>{{r.pending_count+r.erp_only_count}}</b></button>
                </div>
                <div class="progress-track" aria-hidden="true"><span :style="{width:(100*r.calculated_count/r.total_count)+'%'}"></span></div>
              </div>
              <span v-else class="no-orders">暂无订单</span>
              <small v-if="r.conflict_count"><button class="warning" @click="reconcile('conflict')">账单冲突 {{r.conflict_count}} 单 →</button></small>
              <small v-if="r.ad_missing_currencies.length || r.other_missing_currencies.length" class="warning">费用缺汇率 {{[...new Set([...r.ad_missing_currencies,...r.other_missing_currencies])].join('、')}}</small>
            </td>
          </tr></tbody>
        </table></div>
        <TitlePagination label="店铺利润分析" class="finance-list-pagination"
          :total="results.summaries.length" :page="profitPage" :page-size="profitPageSize" :disabled="loading"
          @page="changeProfitPage($event)" @page-size="changeProfitPage(1,$event)"/>
        <div class="profit-notes">
          <span v-if="results.total.partial" class="warning">部分核算，利润仅含已核算订单并扣除费用</span>
          <button v-if="pending.total" @click="reconcile('missing_erp')">另有 {{pending.total}} 单待补 ERP，未计入日期范围 →</button>
          <button @click="switchMain('check')">查看对账 →</button>
        </div>
        <p class="finance-footnote">核算利润＝已核算订单结算金额 − 对应商品成本 − 广告成本 − 其他成本。件均利润＝核算利润 ÷ 已核算订单的商品件数。订单按下单日期统计，费用按记账日期扣除。总销量为已结算和未结算订单的 ERP 商品件数之和。</p>
      </section>
    </template>





    <p v-if="main==='profit' && !initializing && shops.length && !results" class="finance-panel finance-footnote">请选择店铺并点击查询。</p>
    <section v-if="((main==='cost' && shops.length)||main==='check') && !initializing" class="finance-panel finance-workspace" :class="{'cost-results':main==='cost'}" :aria-busy="listLoading">
        <nav v-if="main==='check'" class="finance-tabs" aria-label="财务明细"><button v-for="item in tabs[main]" :key="item[0]" :class="{active:tab===item[0]}" @click="changeTab(item[0])">{{item[1]}}</button></nav>
        <template v-if="main==='check'">
          <div v-if="tab!=='history'" class="finance-actions reconciliation-actions">
            <input v-model="term" placeholder="搜索订单编号" @keyup.enter="reloadList()"/>
            <SearchableSelect v-if="showShopFilter" v-model="reconciliationShopId" :options="reconciliationShops"
              value-key="id" label-key="name" aria-label="对账店铺" search-placeholder="搜索店铺名称"
              no-match-label="未找到匹配的店铺" @change="reloadList()"/>
            <select v-if="tab==='pending'" v-model="pendingReason" aria-label="待匹配原因" @change="reloadList()">
              <option value="">全部待匹配原因</option>
              <option v-for="(label,key) in reasonLabels" :key="key" :value="key">{{label}}（{{list.reasons?.[key]||0}}）</option>
            </select>
            <button class="primary" @click="reloadList()">查询</button>
            <button class="secondary" @click="reloadList(1,true)">导出</button>
            <button v-if="tab==='pending'" class="secondary" :disabled="saving||listLoading" @click="rematch">重新自动匹配</button>
          </div>
          <p class="finance-footnote reconciliation-help">
            对账范围涵盖{{showShopFilter && reconciliationShopId!==null ? '所选店铺' : '本公司全部店铺'}}，不限下单日期。<br>
            {{reconciliationHelp[tab]}}
            <span v-if="tab==='history'">仅显示最近 100 次操作。历史导入记录不代表数据仍然存在。</span>
          </p>
        </template>
        <template v-if="main==='check' && tab!=='history'">
          <div class="finance-table-scroll"><table class="finance-table">
            <thead><tr><th>订单编号</th><th>{{tab==='pending'?'TK 矩阵店铺':'店铺'}}</th>
              <th v-if="tab==='pending'">待匹配原因</th><th v-else-if="tab==='missing_bill'">归属来源</th>
              <th>待处理内容</th><th>操作</th></tr></thead>
            <tbody><tr v-for="r in list.items" :key="r.state+r.id">
              <td>{{r.order_number}}</td><td>{{r.matrix_names?.join('、')||r.shop_name}}
                <template v-if="r.state==='conflict'">
                  <small v-for="(ids,key) in r.evidence" :key="key"><template v-if="ids.length">{{sourceLabels[key]}} · {{ids.join('、')}}</template></small>
                </template>
              </td>
              <td v-if="tab==='pending'">{{reasonLabels[r.reason]}}
                <button v-if="['unlinked','invalid'].includes(r.reason)" @click="switchMain('shops')">{{r.reason==='invalid'?'检查关联':'去关联'}} →</button>
              </td>
              <td v-else-if="tab==='missing_bill'">{{sourceLabels[r.source]}}</td>
              <td v-if="r.options" class="wrap">现有账单 · {{linesText(r.options.current)}}
                <div v-for="(lines,k) in r.options.choices" :key="k">矩阵 {{String(k)==='0'?'':'账号 '+k}} · {{linesText(lines as any[][])}}</div>
              </td>
              <td v-else-if="r.payload">{{date(r.payload.time+'Z')}}<small v-for="(v,k) in r.payload.items" :key="k">{{k}} × {{(v as any[])[1]}}</small></td>
              <td v-else>{{tab==='missing_erp'?'补导 ERP 商品及下单时间':'等待同步或补导结算单'}}</td>
              <td v-if="r.options"><button @click="resolveRow(r,'keep')">保留原账单</button>
                <button v-for="(_,k) in r.options.choices" :key="k" @click="resolveRow(r,String(k))">采用矩阵 {{String(k)==='0'?'':k}}</button>
              </td>
              <td v-else-if="r.payload"><select v-model="r.target" aria-label="指定店铺"><option :value="undefined">请选择店铺</option>
                <option v-for="s in shops.filter(s=>!r.candidates.length||r.candidates.includes(s.id))" :key="s.id" :value="s.id">{{s.name}}</option></select>
                <button :disabled="!r.target||saving" @click="resolveRow(r)">确认归属</button></td>
              <td v-else><button @click="openImport();importKind=tab==='missing_erp'?'erp':'platform';importShopId=r.shop_id;autoMode=false">补导</button></td>
            </tr></tbody></table></div>
        </template>
        <template v-else-if="tab==='expenses'">
          <p class="finance-footnote">费用在记账当天全额扣除。外币按公司当前汇率换算，修改汇率会更新历史核算。</p>
          <div class="finance-table-scroll"><table class="finance-table">
            <thead><tr><th>店铺</th><th>记账日期</th><th>原币金额</th><th>人民币</th><th>备注</th><th>最后操作</th><th>操作</th></tr></thead>
            <tbody><tr v-for="r in list.items" :key="r.id">
              <td>{{shopName(r.shop_id)}}</td><td>{{r.cost_date}}</td><td>{{r.amount}} {{r.currency}}</td>
              <td>{{r.cny_amount===null?'缺汇率':amount(r.cny_amount)}}</td><td class="wrap">{{r.note||'—'}}</td>
              <td>#{{r.updated_by}}<small>{{date(r.updated_at)}}</small></td><td><button @click="expenseForm(r)">编辑</button><button @click="removeExpense(r)">删除</button></td>
            </tr><tr v-if="!list.total && !listLoading"><td colspan="7" class="finance-empty-cell">暂无符合条件的其他成本</td></tr></tbody></table></div>
        </template>
        <TitlePagination v-if="(main==='check'&&tab!=='history')||tab==='expenses'" class="finance-list-pagination"
          :label="tab==='expenses'?'其他成本':'数据对账'" :total="list.total" :page="page" :page-size="listPageSize"
          :disabled="loading||saving||listLoading" @page="reloadList($event)" @page-size="reloadList(1,false,$event)"/>
        <template v-if="tab==='skus'">
          <div class="cost-summary">
            <div>全部 SKU <b>{{list.counts?.all ?? '—'}}</b>　已设置 <b>{{list.counts?.set ?? '—'}}</b>　未设置 <b class="unset-count">{{list.counts?.unset ?? '—'}}</b></div>
            <button class="primary" :disabled="saving||listLoading||costDirty||!selectedSkus.length" @click="openCostDialog">批量设置成本{{selectedSkus.length?'（'+selectedSkus.length+'）':''}}</button>
          </div>
          <p class="finance-footnote">按店铺和基础 SKU 分别计数，前缀区分大小写。修改成本会重算该店铺对应 SKU 的全部历史订单。</p>
          <div class="finance-table-scroll"><table class="finance-table">
            <thead><tr><th><input type="checkbox" aria-label="选择本页所有 SKU" :checked="allPageSelected" :disabled="listLoading||costDirty||!list.total" @change="toggleAll"/></th>
              <th>店铺</th><th>基础 SKU</th><th>单件成本（人民币）</th><th>状态</th><th>最后修改时间</th></tr></thead>
            <tbody><tr v-for="sku in list.items" :key="skuKey(sku)">
              <td><input v-model="selectedSkus" type="checkbox" :value="skuKey(sku)" :aria-label="'选择 '+sku.shop_name+' '+sku.base_sku" :disabled="listLoading||costDirty"/></td>
              <td>{{sku.shop_name}}</td><td><strong>{{sku.base_sku}}</strong></td><td>{{amount(sku.unit_cost)}}</td>
              <td><span class="finance-badge" :class="sku.unit_cost===null?'warning':'complete'">{{sku.unit_cost===null?'未设置':'已设置'}}</span></td>
              <td>{{sku.updated_at?date(sku.updated_at):'—'}}</td>
            </tr><tr v-if="!list.total && !listLoading"><td colspan="6" class="finance-empty-cell">暂无符合条件的 SKU</td></tr></tbody>
          </table></div>
        </template>
        <template v-else-if="tab==='ads'">
          <p class="finance-footnote">广告日期按北京时间筛选，矩阵同步广告概览成本，同日同币种以手工导入为准。广告费在概览扣减，不分摊到订单；汇总按店铺、币种换算后取分，可能与逐行人民币金额合计存在尾差。</p>
          <div class="finance-table-scroll"><table class="finance-table"><thead><tr><th>广告日期</th><th>店铺</th><th>来源</th><th>原币成本</th><th>币种</th><th>人民币汇率</th><th>人民币金额</th><th>状态</th></tr></thead><tbody>
            <tr v-for="row in list.items" :key="row.id"><td>{{row.cost_date}}</td><td>{{row.shop_name}}</td><td>{{row.source==='matrix'?'矩阵采集':'手工导入'}}</td><td>{{row.amount}}</td><td>{{row.currency}}</td><td>{{row.rate ?? '待设置'}}</td><td>{{amount(row.cny_amount)}}</td><td><span class="finance-badge" :class="row.status==='缺汇率' ? 'warning' : 'complete'">{{row.status}}</span></td></tr>
            <tr v-if="!list.total && !listLoading"><td colspan="8" class="finance-empty-cell">当前店铺与日期范围没有广告记录</td></tr>
          </tbody></table></div>
        </template>
        <TitlePagination v-if="tab==='skus'||tab==='ads'" class="finance-list-pagination"
          :sizes="tab==='skus'?skuPageSizes:undefined"
          :label="tab==='skus'?'SKU 成本':'广告成本'" :total="list.total" :page="page" :page-size="listPageSize"
          :disabled="listLoading||saving||costDirty" @page="reloadList($event)" @page-size="reloadList(1,false,$event)"/>
    <section v-if="tab==='history'" aria-label="操作记录">
      <div class="finance-table-scroll"><table class="finance-table"><thead><tr><th>操作时间</th><th>店铺</th><th>操作 / 文件</th><th>操作人</th><th>结果</th></tr></thead><tbody>
        <tr v-for="item in historyRows" :key="item.id"><td>{{date(item.created_at)}}</td><td>{{item.shop_name}}<small v-if="item.shop_deleted">店铺已删除</small></td><td>{{operation[item.kind] || (item.kind==='deletion' ? '删除财务店铺' : item.kind==='erp' ? '导入 ERP 数据' : item.kind==='advertising' ? '导入广告成本' : '导入店铺后台数据')}}<small v-if="item.filename">{{item.filename}}</small></td><td>{{item.created_by ? item.created_by_name || '用户 #' + item.created_by : '系统'}}</td><td class="finance-history-result"><template v-if="item.kind==='deletion'">{{deletionSummary(item.counts)}}</template><template v-else-if="item.counts.summary">{{item.counts.summary}}</template><template v-else>新增 {{item.counts.created}}，更新 {{item.counts.updated}}，未变化 {{item.counts.unchanged}} {{item.counts.unit}}<small v-if="item.kind==='advertising'">忽略汇总行 {{item.counts.ignored}} 条</small></template></td></tr>
        <tr v-if="!history.length"><td colspan="5" class="finance-empty-cell">暂无操作记录</td></tr>
      </tbody></table></div>
      <TitlePagination label="操作记录" class="finance-list-pagination" :total="history.length"
        :page="historyPage" :page-size="historyPageSize" :disabled="saving"
        @page="historyPage=$event" @page-size="historyPageSize=$event;historyPage=1"/>
    </section>
    </section>

    <div v-if="showDeletion" class="modal-backdrop" @click.self="closeDeletion">
      <section v-dialog-focus="{close:closeDeletion,busy:saving}" class="modal-card finance-modal finance-deletion-modal" role="dialog" aria-modal="true" aria-labelledby="finance-deletion-title">
        <h2 id="finance-deletion-title">删除财务店铺</h2>
        <p class="finance-deletion-warning">将永久删除“{{deletionPreview?.shop.name || shopName(deletionShopId!)}}”及其全部财务数据，无法撤销。矩阵原始数据及公司统一汇率不受影响。</p>
        <p v-if="previewLoading" role="status" class="finance-footnote">正在预览删除范围…</p>
        <template v-if="deletionPreview">
          <dl class="finance-deletion-counts"><template v-for="[key,label] in deletionCountLabels" :key="key"><dt>{{label}}</dt><dd>{{deletionPreview.counts[key] ?? 0}} 条</dd></template></dl>
          <label>输入完整店铺名称确认：{{deletionPreview.shop.name}}<input v-model="deletionName" aria-label="输入完整店铺名称确认删除" autocomplete="off" :disabled="saving" placeholder="请输入完整店铺名称"/></label>
        </template>
        <p v-if="deletionError" class="finance-invalid" role="alert">{{deletionError}}</p>
        <div class="modal-actions"><button :disabled="saving" @click="closeDeletion">取消</button><button v-if="deletionShopId && !deletionPreview && !previewLoading" :disabled="saving" @click="openDeletion(deletionShopId)">重新预览</button><button class="finance-danger-solid" :disabled="saving || previewLoading || !deletionPreview || deletionName!==deletionPreview.shop.name" @click="deleteShop">{{saving ? '正在删除…' : '永久删除店铺及全部数据'}}</button></div>
      </section>
    </div>
    <div v-if="showCostDialog" class="modal-backdrop" @click.self="!saving && (showCostDialog=false)"><section v-dialog-focus="{close:()=>showCostDialog=false,busy:saving}" class="modal-card finance-modal" role="dialog" aria-modal="true" aria-labelledby="finance-cost-title"><h2 id="finance-cost-title">批量设置成本</h2><p class="finance-footnote">为已选 {{costDialogSkus.length}} 条店铺 SKU 设置人民币单件衣服成本，将覆盖所选店铺对应 SKU 的原成本，并重新核算全部历史订单。</p><label>单件衣服成本<input v-model="unitCost" type="text" inputmode="decimal" aria-label="单件衣服成本" placeholder="输入单件衣服成本" :disabled="saving" @keyup.enter="saveSkuCosts"/></label><p v-if="costFormError" class="finance-invalid" role="alert">{{costFormError}}</p><div class="modal-actions"><button :disabled="saving" @click="showCostDialog=false">取消</button><button class="primary" :disabled="saving || !unitCost.trim()" @click="saveSkuCosts">{{saving ? '保存中…' : '确定'}}</button></div></section></div>
    <section v-if="main==='settings' && !initializing" class="finance-panel" aria-label="汇率设置">
      <div class="finance-settings">
        <div class="finance-section-title">
          <h2>公司统一汇率</h2>
          <button class="primary" :disabled="saving" @click="saveRates">保存汇率</button>
        </div>
        <p class="finance-footnote">每个币种只需设置一次，所有店铺及新店铺共用。保存后，历史订单、广告和其他成本都会按新汇率重算。人民币汇率固定为 1。</p>
        <div v-for="rate in rates" :key="rate.currency">
          <label class="finance-rate-row">
            <span>1 {{rate.currency}} =</span>
            <input v-model="rateInputs[rate.currency]" type="text" inputmode="decimal"
              :disabled="rate.currency==='CNY' || saving" :aria-label="rate.currency+' 兑人民币汇率'" placeholder="输入人民币汇率"/>
            <span>人民币</span>
          </label>
          <p v-if="rate.legacy.length" class="finance-footnote warning">
            旧汇率待统一，保存前各店沿用原值。{{rate.legacy.map(v=>shopName(v.shop_id)+' '+v.rate).join('、')}}
          </p>
        </div>
        <p v-if="!rates.length" class="empty">导入账单、广告成本或录入其他成本后，相关币种会显示在这里。</p>
      </div>
    </section>
    <section v-if="main==='shops'" class="finance-panel">
      <div class="finance-section-title shop-toolbar">
        <h2>财务店铺 <span>{{shops.length}}</span></h2>
        <div class="finance-actions">
          <input v-model="managedShopSearch" type="search" aria-label="搜索店铺名称" placeholder="搜索店铺名称"/>
          <button class="primary erp-add" :disabled="saving" @click="openShopDialog()">新增店铺</button>
        </div>
      </div>
      <div class="finance-table-scroll">
        <table class="finance-table shop-list" aria-label="财务店铺列表">
          <thead><tr><th>店铺名称</th><th>店铺类型</th><th>TK 矩阵店铺</th><th>同步选项</th><th>同步状态</th><th>最近同步</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="shop in visibleShops" :key="shop.id">
              <td><strong>{{shop.name}}</strong><small>{{shop.has_platform_data?'已有后台账单':'暂无后台账单'}}</small></td>
              <td>{{shopTypeLabel(shop.shop_type)}}</td>
              <td>{{matrix.links[shop.id]?.name || '未关联'}}</td>
              <td>{{matrix.links[shop.id] ? syncLabel(matrix.links[shop.id]) : '—'}}</td>
              <td><span :class="{'warning':matrix.links[shop.id] && !['已同步','同步中'].includes(matrix.links[shop.id].status)}">{{matrix.links[shop.id]?.status || '手动导入'}}</span></td>
              <td>{{date(matrix.links[shop.id]?.synced_at)}}</td>
              <td><div class="finance-shop-actions">
                <button :disabled="saving" @click="openShopDialog(shop)">编辑</button>
                <template v-if="matrix.links[shop.id]">
                  <button :disabled="saving" @click="openShopDialog(shop,'settings')">同步设置</button>
                  <button v-if="matrix.links[shop.id].sync_settlements || matrix.links[shop.id].sync_ads" :disabled="saving || matrix.links[shop.id].status==='同步中'" @click="matrixAction('sync',shop)">重新同步</button>
                  <button :disabled="saving" @click="matrixAction('unlink',shop)">解除关联</button>
                </template>
                <button v-else :disabled="saving" @click="openShopDialog(shop,'link')">关联 TK 矩阵</button>
                <button class="remove-shop" :disabled="saving" :aria-label="'删除店铺 '+shop.name" @click="openDeletion(shop.id)">删除</button>
              </div></td>
            </tr>
            <tr v-if="!managedShops.length"><td colspan="7" class="empty">{{shops.length?'未找到匹配的店铺':'暂无店铺，点击「新增店铺」开始添加'}}</td></tr>
          </tbody>
        </table>
      </div>
      <TitlePagination label="财务店铺" class="finance-list-pagination" :total="managedShops.length"
        :page="shopPage" :page-size="shopPageSize" :disabled="saving"
        @page="shopPage=$event" @page-size="shopPageSize=$event"/>
    </section>
    <div v-if="draft" class="modal-backdrop" @click.self="closeExpense">
      <form v-dialog-focus="{close:closeExpense,busy:saving}" class="modal-card finance-modal expense-modal"
        role="dialog" aria-modal="true" aria-labelledby="expense-title" @submit.prevent="saveExpense">
        <h2 id="expense-title">{{draft.id?'编辑其他成本':'新增其他成本'}}</h2>
        <fieldset :disabled="saving">
          <label>店铺<select v-model="draft.shop_id" required><option v-for="s in shops" :key="s.id" :value="s.id">{{s.name}}</option></select></label>
          <label>记账日期<DateTimePicker v-model="draft.cost_date" label="记账日期" date-only :disabled="saving"/></label>
          <label>金额<input v-model="draft.amount" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,6})?" required/></label>
          <label>币种<input v-model="draft.currency" maxlength="3" pattern="[A-Z]{3}" required @input="draft.currency=draft.currency.toUpperCase()"/></label>
          <label class="expense-note">备注
            <textarea v-model="draft.note" rows="3" maxlength="523" placeholder="填写费用用途，例如 11 月仓库租金"></textarea>
          </label>
        </fieldset>
        <p v-if="error" role="alert" class="finance-invalid">{{error}}</p>
        <div class="modal-actions">
          <button type="button" :disabled="saving" @click="closeExpense">取消</button>
          <button type="submit" class="primary" :disabled="saving">{{saving?'保存中…':'保存'}}</button>
        </div>
      </form>
    </div>
    <div v-if="shopDialog" class="modal-backdrop" @click.self="closeShopDialog">
      <section v-dialog-focus="{close:closeShopDialog,busy:saving}" class="modal-card finance-modal" :class="{'matrix-picker':shopDialog!=='form','sync-settings':shopDialog==='settings'}" role="dialog" aria-modal="true" aria-labelledby="shop-dialog-title">
        <h2 id="shop-dialog-title">{{shopDialog==='settings'?'同步设置':shopDialog==='link'?'关联 TK 矩阵':editingShop?'编辑店铺':'新增店铺'}}</h2>
        <nav v-if="!editingShop" class="finance-tabs" aria-label="新增方式">
          <button :class="{active:shopDialog==='form'}" :disabled="saving" @click="openShopDialog()">手动新增</button>
          <button :class="{active:shopDialog==='import'}" :disabled="saving" @click="openShopDialog(undefined,'import')">从 TK 矩阵导入</button>
        </nav>
        <template v-if="shopDialog!=='form'">
          <p v-if="editingShop" class="matrix-target">财务店铺 <strong>{{editingShop.name}}</strong> · {{shopTypeLabel(editingShop.shop_type)}} · 马来西亚</p>
          <template v-if="shopDialog!=='settings'">
            <input v-model="matrixSearch" type="search" aria-label="搜索 TK 店铺" placeholder="搜索 TK 店铺名称或编号" :disabled="saving" @input="selectedEnv='';shopFormError=''"/>
            <div class="matrix-caption">
              <template v-if="shopDialog==='import'">
                <label><input type="checkbox" :checked="allVisibleSelected" :disabled="saving||!matrixOptions.length"
                  @change="selectMatrix(matrixOptions,!allVisibleSelected)" />全选{{matrixSearch.trim()?'搜索结果':''}}（{{matrixOptions.length}}）</label>
                <span>已选 {{Object.keys(matrixNames).length}} 家 <button :disabled="saving||!Object.keys(matrixNames).length" @click="matrixNames={};shopFormError=''">清空</button></span>
              </template>
              <template v-else>选择 TK 店铺 <span>共 {{matrixOptions.length}} 家</span></template>
            </div>
            <div class="matrix-options" :role="editingShop?'radiogroup':'group'" aria-label="可关联的 TK 店铺">
              <div v-for="choice in matrixOptions" :key="choiceKey(choice)" class="matrix-row">
                <label :class="{chosen:editingShop?selectedEnv===choiceKey(choice):choiceKey(choice) in matrixNames}">
                  <input v-if="editingShop" v-model="selectedEnv" type="radio" name="finance-matrix-shop" :value="choiceKey(choice)" :disabled="saving" @change="shopFormError=''"/>
                  <input v-else type="checkbox" :checked="choiceKey(choice) in matrixNames" :disabled="saving"
                    @change="selectMatrix([choice],!(choiceKey(choice) in matrixNames))"/>
                  <span>{{choice.label}} · {{shopTypeLabel(choice.shop_type)}}</span>
                </label>
                <label v-if="!editingShop && choiceKey(choice) in matrixNames" class="matrix-name">财务店名
                  <input v-model="matrixNames[choiceKey(choice)]" :aria-label="choice.label+' 的财务店名'" maxlength="120" :disabled="saving" @input="shopFormError=''"/>
                </label>
              </div>
              <p v-if="matrixFailed">店铺列表加载失败，<button @click="refreshMatrix()">重试</button></p>
              <p v-else-if="!matrixOptions.length">{{matrixLoading?'正在加载店铺…':matrixSearch.trim()?'未找到匹配的店铺，请更换关键词':editingShop?'暂无可关联的同类型 TK 店铺':'暂无可导入的马来西亚 TK 店铺，已关联的店铺不会重复显示'}}</p>
            </div>
            <p v-if="shopDialog==='import' && batchError" class="finance-invalid" role="alert">{{batchError}}</p>
          </template>
          <div class="sync-options" role="group" aria-label="自动同步数据">
            <strong>{{shopDialog==='import'?'本批店铺自动同步':'自动同步'}}</strong>
            <label><input type="checkbox" v-model="syncDraft.sync_settlements" :disabled="saving"/>结算单</label>
            <label><input type="checkbox" v-model="syncDraft.sync_ads" :disabled="saving" aria-describedby="ad-sync-warning"/>广告费用</label>
            <p id="ad-sync-warning" class="ad-sync-warning">如店铺广告有使用净销售额模式，<strong>请勿同步广告费用</strong>，该模式广告费用在结算时扣减。</p>
            <p>开启后补同步历史数据，关闭后保留已有数据。ERP 订单始终自动匹配。</p>
          </div>
          <p v-if="shopFormError" role="alert" class="finance-invalid">{{shopFormError}}</p>
          <div class="modal-actions">
            <span>{{syncLabel(syncDraft)}}</span>
            <button :disabled="saving" @click="closeShopDialog">取消</button>
            <button v-if="shopDialog==='settings' && editingShop" class="primary" :disabled="saving" @click="matrixAction('settings',editingShop)">{{saving?'正在保存…':'保存设置'}}</button>
            <button v-else-if="editingShop" class="primary" :disabled="!selectedChoice||saving||matrixFailed" @click="matrixAction('link',editingShop)">{{saving?'正在关联…':'确认关联'}}</button>
            <button v-else class="primary" :disabled="!matrixBatch.length||saving||matrixFailed||!!batchError" @click="importMatrixShops">{{saving?'正在导入…':'确认导入'+(matrixBatch.length?'（'+matrixBatch.length+'）':'')}}</button>
          </div>
        </template>
        <form v-else @submit.prevent="saveShop">
          <label>店铺名称<input ref="shopNameInput" v-model="shopDraftName" required maxlength="120" placeholder="输入店铺名称" :disabled="saving" :aria-invalid="!!shopFormError" @input="shopFormError=''"/></label>
          <label>店铺类型<select v-model="shopDraftType" :disabled="saving || editingShop?.has_platform_data || !!matrix.links[editingShopId??0]" @change="shopFormError=''">
            <option value="cross_border">跨境店</option><option value="local">本土店</option>
          </select></label>
          <p class="finance-footnote">{{editingShop?.has_platform_data?'已有后台账单，店铺类型已固定。':matrix.links[editingShopId??0]?'修改类型前请先解除矩阵关联。':'跨境店按结算单和 SKU 区分明细，本土店按订单汇总。'}}</p>
          <p v-if="shopFormError" role="alert" class="finance-invalid">{{shopFormError}}</p>
          <div class="modal-actions">
            <button type="button" :disabled="saving" @click="closeShopDialog">取消</button>
            <button class="primary" type="submit" :disabled="saving || !shopDraftName.trim() || !shopFormChanged">{{saving?'保存中…':editingShop?'保存修改':'新增店铺'}}</button>
          </div>
        </form>
      </section>
    </div>
    <div v-if="showImport" class="modal-backdrop" @click.self="!saving && (showImport=false)">
      <section v-dialog-focus="{close:()=>showImport=false,busy:saving}" class="modal-card finance-modal" role="dialog" aria-modal="true" aria-labelledby="finance-import-title">
        <h2 id="finance-import-title">导入数据</h2>
        <label>数据类型<select v-model="importKind" :disabled="saving" @change="importSheets=[];importSheet='';importError=''"><option value="erp">ERP 数据</option><option value="platform">店铺后台数据</option><option value="advertising">广告成本</option></select></label>
        <div class="finance-import-columns" aria-live="polite"><strong>{{importKind==='advertising' ? '广告成本' : importKind==='erp' ? 'ERP 数据' : importShop ? shopTypeLabel(importShop.shop_type)+'后台数据' : '店铺后台数据'}}必填列</strong><p v-if="importKind==='advertising'">日期、成本、币种。支持 Excel 日期或 YYYY-MM-DD 文本，币种如 USD、CNY。</p><p v-else-if="importKind==='erp'">订单编号、平台 SKU、商品数量、下单时间。</p><template v-else-if="importShop"><p v-if="importShop.shop_type==='cross_border'">交易类型、订单 ID、货币、结算总金额、总收入、结算单 ID、SKU ID。</p><p v-else>交易类型、订单 ID、货币、结算总金额、总收入。</p></template><p v-else>请先选择目标店铺，以确定后台数据必填列。</p></div>
        <label v-if="importKind==='erp'">导入方式<select v-model="autoMode"><option :value="true">多店铺自动匹配</option><option :value="false">指定店铺</option></select></label>
        <div v-if="!automatic" class="finance-import-shop-field"><span>目标店铺 <b>*</b></span><SearchableSelect :model-value="importShopId" :options="importShopOptions" aria-label="目标店铺" placeholder="请选择一个目标店铺" search-placeholder="搜索店铺名称" empty-label="暂无店铺，请先在店铺管理中新增" no-match-label="没有匹配的店铺" :disabled="saving" @update:model-value="selectImportShop"/></div>
        <label>XLSX 文件<input :key="fileInputKey" type="file" accept=".xlsx" :disabled="saving" @change="fileChanged"/></label>
        <label v-if="importSheets.length">选择工作表<select v-model="importSheet" :disabled="saving"><option value="">请选择工作表</option><option v-for="name in importSheets" :key="name">{{name}}</option></select></label>
        <p class="finance-footnote">最多 20MB、50,000 行。{{importRule}}</p>
        <p v-if="importError" class="finance-invalid" role="alert">{{importError}}</p>
        <div class="modal-actions"><button :disabled="saving" @click="showImport=false">取消</button><button class="primary" :disabled="saving || (!automatic && !importShopId) || !importFile" @click="upload">{{saving ? '正在导入…' : '导入并保存'}}</button></div>
      </section>
    </div>
    <FinanceBreakdown v-if="breakdown" :scope="breakdown" :api="api" :token="token"
      :shop-name="shopName" :amount="amount" :date="date" @close="breakdown=null" @detail="detail=$event" @unauthorized="emit('unauthorized')"/>
    <div v-if="detail" class="modal-backdrop" @click.self="detail=null"><section v-dialog-focus="{close:()=>detail=null}" class="modal-card finance-detail" role="dialog" aria-modal="true" aria-labelledby="finance-detail-title"><div class="finance-section-title"><h2 id="finance-detail-title">订单核算明细</h2><button aria-label="关闭明细" @click="detail=null">关闭</button></div><p>{{detail.shop_name}} · {{detail.order_number}}<br/>下单时间：{{date(detail.paid_at)}}</p><div class="finance-detail-metrics"><span>销售额<strong>{{amount(detail.sales)}}</strong></span><span>结算金额<strong>{{amount(detail.settlement)}}</strong></span><span>衣服成本<strong>{{amount(detail.cost)}}</strong></span><span>利润<strong>{{amount(detail.profit)}}</strong></span></div><h3>原币汇总与汇率</h3><div class="finance-table-scroll"><table class="finance-table"><thead><tr><th>币种</th><th>总收入</th><th>结算总金额</th><th>人民币汇率</th></tr></thead><tbody><tr v-for="c in detail.currencies" :key="c.currency"><td>{{c.currency}}</td><td>{{c.revenue}}</td><td>{{c.settlement}}</td><td>{{c.rate ?? '待设置'}}</td></tr></tbody></table></div><h3>商品成本</h3><div class="finance-table-scroll"><table class="finance-table"><thead><tr><th>平台 SKU</th><th>数量</th><th>单件成本</th><th>商品成本</th></tr></thead><tbody><tr v-for="item in detail.items" :key="item.platform_sku"><td>{{item.platform_sku}}</td><td>{{item.quantity}}</td><td>{{amount(item.unit_cost)}}</td><td>{{amount(item.line_cost)}}</td></tr></tbody></table></div><h3>订单结算记录</h3><div class="finance-table-scroll"><table class="finance-table"><thead><tr><th v-if="detail.shop_type==='cross_border'">结算单 ID</th><th v-if="detail.shop_type==='cross_border'">SKU ID</th><th>币种</th><th>结算金额</th><th>总收入</th><th>来源</th></tr></thead><tbody><tr v-for="(b,index) in detail.bills" :key="index"><td v-if="detail.shop_type==='cross_border'">{{b.settlement_id}}</td><td v-if="detail.shop_type==='cross_border'">{{b.sku_id || '历史待补'}}</td><td>{{b.currency}}</td><td>{{b.settlement}}</td><td>{{b.revenue}}</td><td>{{b.source==='matrix'?'TK 矩阵':'手动导入'}}</td></tr></tbody></table></div><details v-for="(b,index) in detail.bills" :key="`source-${index}`" class="finance-bill-sources"><summary>{{detail.shop_type==='cross_border' ? '结算单 '+b.settlement_id : '本土店订单账单'}} · 查看原始明细（{{b.source_details?.length || 0}} 条）</summary><div class="finance-table-scroll"><table class="finance-table"><thead><tr><th v-if="detail.shop_type==='cross_border'">SKU ID</th><th>币种</th><th>结算金额</th><th>总收入</th></tr></thead><tbody><tr v-for="(source,sourceIndex) in b.source_details" :key="sourceIndex"><td v-if="detail.shop_type==='cross_border'">{{source.sku_id || '—'}}</td><td>{{source.currency}}<small>{{source.settled_on}}</small></td><td>{{source.settlement}}</td><td>{{source.revenue}}</td></tr></tbody></table></div></details></section></div>
  </section>
</template>

<style scoped>
.finance-footnote.reconciliation-help { line-height:1.8; margin:12px 0; }
.reconciliation-actions button { min-height:42px; padding:8px 20px; }
.reconciliation-actions .search-select { width:240px; max-width:100%; margin-top:0; }
.reconciliation-actions :deep(.search-select-trigger) { height:42px; }
.reconciliation-actions .secondary { background:color-mix(in srgb, var(--erp-primary) 10%, white); }
.finance-tabs button{font-size:13px;flex:0 0 auto;width:auto}
.finance-danger,.finance-danger-solid,.finance-deletion-modal .modal-actions button{min-height:42px;padding:10px 14px;border-radius:10px;font:inherit;font-size:13px;box-shadow:none}.finance-danger:focus-visible,.finance-danger-solid:focus-visible{outline:2px solid #b91c1c;outline-offset:3px}.finance-deletion-modal .modal-actions{flex-wrap:wrap}.finance-danger{color:#b91c1c;border:1px solid #fecaca;background:#fff}.finance-danger-solid{color:white;background:#b91c1c;border:1px solid #b91c1c}.finance-deletion-warning{padding:12px;background:#fef2f2;color:#991b1b;font-size:13px;line-height:1.8;border-radius:8px}.finance-deletion-counts{display:grid;grid-template-columns:1fr auto;gap:10px;font-size:13px;color:#334155;margin-top:20px}.finance-deletion-counts dd{margin:0;font-weight:600}.finance-history-result{white-space:normal;min-width:220px}.finance-modal{max-height:90vh;overflow:auto}

.finance-other-cost input{width:145px!important;max-width:180px}.finance-other-cost small{white-space:normal;max-width:180px}.finance-summary td small.finance-invalid{color:#b91c1c}.finance-missing-bill-export,.finance-pending-export-title{display:flex;align-items:center;gap:10px}.finance-missing-bill-export{margin-top:5px;font-size:11px;color:#64748b}.finance-missing-bill-export button,.finance-pending-export-title button{font-size:12px;color:var(--erp-primary);border:1px solid var(--erp-control-border);border-radius:7px;padding:5px 10px;background:#fff;white-space:nowrap}
.finance-import-shop-field{display:flex;flex-direction:column;gap:8px;margin-top:16px;font-size:13px;color:#334155}.finance-import-shop-field b{color:#dc2626}.finance-import-shop-field :deep(.search-select-trigger){min-height:42px;border-radius:10px;font-size:13px}.finance-import-shop-field :deep(.search-select-search input){font-size:13px}.finance-import-shop-field :deep(.search-select-search input::placeholder){font-size:12px}
.shop-toolbar{flex-wrap:wrap}
.finance-list-pagination{margin-top:16px}
.shop-toolbar h2 span{font-size:14px;font-weight:500;color:var(--erp-muted);margin-left:6px}
.shop-list td:first-child,.shop-list td:nth-child(3){white-space:normal;overflow-wrap:anywhere;min-width:100px;max-width:260px}
.shop-list th:last-child{text-align:right}
.shop-list tbody tr:hover{background:var(--erp-surface-subtle)}
.finance-shop-actions{display:flex;justify-content:flex-end;align-items:center;gap:16px}
.finance-shop-actions button{background:none;border:none;padding:6px 0;font:inherit;box-shadow:none;color:var(--erp-primary)}
.finance-shop-actions button:hover{text-decoration:underline}
.finance-shop-actions .remove-shop{color:#b91c1c}
@media(max-width:650px){.shop-toolbar .finance-actions{width:100%}.shop-toolbar .finance-actions input{flex:1;min-width:100px}}
.finance-order-toolbar select{width:160px;min-width:0;margin:0}
.finance-bill-sources{margin-top:14px;font-size:12px;color:#64748b}.finance-bill-sources summary{cursor:pointer;margin-bottom:10px}
.finance-import-columns{margin-top:16px;padding:12px 14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;font-size:12px;line-height:1.7;color:#64748b}.finance-import-columns strong{color:#334155}.finance-import-columns p{margin:6px 0 0}

.finance-applied-range{font-size:12px;color:#64748b;margin:0 0 14px}.finance-page button:disabled{opacity:.5;cursor:not-allowed}.finance-page{max-width:1600px;padding-bottom:40px}.finance-title,.finance-section-title,.finance-actions{display:flex;align-items:center;justify-content:space-between;gap:12px}.finance-page .finance-title{height:auto;min-height:0;padding:0;background:transparent;border:0;margin-bottom:24px}.finance-title h1{font-size:26px;margin:0 0 7px}.finance-title p,.finance-footnote,.finance-filter-note{color:#64748b;font-size:13px}.finance-title p{margin:0}.finance-actions{justify-content:flex-start;flex-wrap:wrap}.finance-panel{background:white;border:1px solid #e2e8f0;border-radius:12px;margin-bottom:20px;padding:22px;min-width:0}.finance-filter-fields{display:grid;grid-template-columns:minmax(200px,260px) minmax(280px,320px) max-content;gap:16px;align-items:start}.finance-filter-fields>label,.finance-modal label{display:flex;flex-direction:column;gap:8px;font-size:13px;color:#334155}.finance-filter-fields b,.finance-shop-field b,.finance-modal b{color:#dc2626}.finance-filter-fields input{padding:10px 12px;border:1px solid #cbd5e1;border-radius:6px;font:inherit;background:#fff;width:100%;box-sizing:border-box;min-height:40px}.finance-query{margin-top:25px;min-height:40px;min-width:85px}.finance-shop-field>label{display:block;font-size:13px;margin-bottom:8px}.finance-shop-select{position:relative}.finance-shop-select summary{display:flex;justify-content:space-between;border:1px solid #cbd5e1;border-radius:6px;padding:10px 12px;cursor:pointer;list-style:none;font-size:13px;min-height:40px;box-sizing:border-box}.finance-shop-select summary::-webkit-details-marker{display:none}.finance-shop-options{position:absolute;top:44px;left:0;right:0;z-index:8;background:white;border:1px solid #cbd5e1;border-radius:8px;box-shadow:0 8px 25px #0f172a18;max-height:260px;overflow:auto;padding:10px;min-width:230px}.finance-shop-options>input{width:100%;box-sizing:border-box;margin-bottom:10px}.finance-shop-options>input::placeholder{font-size:12px}.finance-shop-options>label{display:flex;align-items:center;gap:9px;padding:9px 4px;font-size:13px}.finance-shop-options input[type=checkbox],.finance-table input[type=checkbox]{width:16px;height:16px;min-height:0;accent-color:#2563eb;margin:0}.finance-shop-tags{display:flex;flex-wrap:wrap;gap:5px;margin-top:7px}.finance-shop-tags span{overflow-wrap:anywhere;font-size:11px;color:#1d4ed8;background:#eff6ff;border-radius:4px;padding:3px 6px}.finance-filter-note{display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-top:14px}.finance-filter-note strong{color:#b45309;font-weight:500}.finance-invalid,.finance-negative{color:#b91c1c}.finance-section-title{margin-bottom:16px;flex-wrap:wrap}.finance-section-title h2{font-size:17px;margin:0}.finance-section-title h3{font-size:15px;margin:0}.finance-section-title>span{font-size:12px;color:#64748b}.finance-section-title h2>span{font-size:12px;font-weight:400;color:#64748b;margin-left:8px}.finance-table-scroll{overflow-x:auto;max-width:100%;border:1px solid #e2e8f0;border-radius:7px}.finance-table{border-collapse:collapse;width:100%;font-size:13px;white-space:nowrap}.finance-table th{background:#f8fafc;color:#64748b;font-weight:500;text-align:left;padding:12px 14px}.finance-table td{padding:14px;border-top:1px solid #eef2f6;vertical-align:middle}.finance-table td small{display:block;font-size:11px;color:#64748b;margin-top:5px}.finance-table td strong{font-weight:600}.finance-total td{background:#f8fafc;font-weight:600}.finance-summary td{padding:18px 14px}.finance-summary td:nth-child(n+2):nth-child(-n+7){font-size:16px}.finance-badge{display:inline-block;padding:4px 7px;border-radius:5px;font-size:11px;margin:2px 3px 2px 0}.finance-badge.warning{color:#92400e;background:#fff7ed}.finance-badge.complete{color:#166534;background:#f0fdf4}.finance-footnote{line-height:1.7;margin:13px 0 0}.finance-workspace{padding-top:0}.finance-tabs{display:flex;gap:24px;border-bottom:1px solid #e2e8f0;margin-bottom:20px;overflow-x:auto}.finance-tabs button{border:0;border-bottom:2px solid transparent;border-radius:0;background:transparent;box-shadow:none;padding:17px 0;color:#64748b;white-space:nowrap}.finance-tabs button.active{border-bottom-color:#2563eb;color:#2563eb;font-weight:600}.finance-empty-cell{text-align:center;color:#64748b;padding:36px!important}.finance-sku-toolbar span{font-size:12px;color:#64748b}.finance-settings{display:block;max-width:760px}.finance-settings>section{min-width:0}.finance-rate-row{display:grid;grid-template-columns:64px minmax(0,140px) max-content;font-variant-numeric:tabular-nums;align-items:center;gap:10px;margin-top:15px;font-size:13px}.finance-rate-row small{display:block;color:#64748b;margin-top:5px}.finance-settings input{width:100%;box-sizing:border-box}.finance-pending summary{margin-top:12px;font-size:13px;color:#2563eb;cursor:pointer}.finance-pending details .finance-table-scroll{margin-top:16px}.finance-alert{padding:12px 16px;font-size:13px;border-radius:7px;line-height:1.7}.finance-error{background:#fef2f2;color:#b91c1c}.finance-success{background:#eff6ff;color:#1d4ed8;display:flex;justify-content:space-between;gap:14px}.finance-success button{background:transparent;border:0;color:inherit;padding:0 4px}.finance-empty{text-align:center;padding:50px 20px}.finance-empty h2{font-size:19px}.finance-empty p{color:#64748b;font-size:14px}.finance-modal{width:480px;max-width:calc(100vw - 36px);box-sizing:border-box}.finance-modal h2{font-size:21px;margin:0 0 24px}.finance-modal label{margin-top:16px}.finance-detail{width:1000px;max-width:calc(100vw - 36px);max-height:85vh;overflow:auto;box-sizing:border-box}.finance-detail h3{font-size:15px;margin-top:24px}.finance-detail>p{font-size:13px;line-height:1.8;color:#64748b}.finance-detail-metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:15px;background:#f8fafc;border-radius:8px;padding:20px}.finance-detail-metrics span{font-size:12px;color:#64748b}.finance-detail-metrics strong{display:block;color:#0f172a;font-size:19px;margin-top:7px}.finance-order-id{font-family:ui-monospace,monospace}.finance-panel[aria-busy=true]{opacity:.65;pointer-events:none}@media(max-width:1200px){.finance-filter-fields{grid-template-columns:1fr 1fr}.finance-query{margin-top:25px;width:100%}.finance-title{align-items:flex-start}}@media(max-width:760px){.finance-page{padding:18px!important}.finance-title{flex-direction:column;gap:18px}.finance-panel{padding:16px}.finance-filter-fields{grid-template-columns:1fr}.finance-query{margin-top:0}.finance-filter-fields input{padding:10px 12px;border:1px solid #cbd5e1;border-radius:6px;font:inherit;background:#fff;font-size:13px;min-width:0}.finance-filter-note{line-height:1.8}.finance-settings{grid-template-columns:1fr}.finance-tabs{gap:18px}.finance-detail-metrics{grid-template-columns:1fr 1fr}.finance-modal,.finance-detail{padding:20px}.finance-title h1{font-size:23px}}
/* 财务页面的文本输入、选择框和弹窗使用同一套控件样式。 */
.finance-page input:not([type='checkbox']),
.finance-page select {
  box-sizing: border-box;
  min-height: 42px;
  padding: 10px 12px;
  border: 1px solid #dfe3ef;
  border-radius: 10px;
  background: #fff;
  color: #334155;
  font: inherit;
  font-size: 13px;
  line-height: 20px;
  transition: border-color .15s ease, box-shadow .15s ease;
}
.finance-page input:not([type='checkbox'])::placeholder {
  color: #94a3b8;
  font-size: 12px;
}
.finance-page input:not([type='checkbox']):focus,
.finance-page select:focus,
.finance-page .finance-shop-select summary:focus-visible {
  border-color: var(--erp-primary);
  outline: none;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--erp-primary) 12.2%, transparent);
}
.finance-page input:not([type='checkbox']):disabled,
.finance-page select:disabled {
  background: #f8fafc;
  color: #94a3b8;
  cursor: not-allowed;
}
.finance-page .finance-shop-select summary {
  min-height: 42px;
  border-color: #dfe3ef;
  border-radius: 10px;
}
.finance-page .finance-shop-options { top: 46px; }
.finance-page input[type='file'] { padding: 6px 8px; }
.finance-page input[type='file']::file-selector-button {
  padding: 6px 10px;
  margin-right: 10px;
  border: 0;
  border-radius: 6px;
  background: var(--erp-primary-soft);
  color: var(--erp-primary);
  font: inherit;
  cursor: pointer;
}
@media (min-width: 761px) and (max-width: 1200px) {
  .finance-filter-fields { grid-template-columns: minmax(160px,240px) minmax(260px,320px) max-content; }
  .finance-query { width: auto; }
}
@media (max-width: 760px) {
  .finance-settings input { min-width: 0; }
}
.finance-page{width:100%;min-width:0;box-sizing:border-box}
.finance-panel:has(.cost-filters){padding-top:0;container-type:inline-size}
.finance-filter-fields.cost-filters{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-end}
.cost-filters .finance-shop-field{width:205px;max-width:100%}
.cost-filters :deep(.finance-range-field){width:250px;max-width:100%}
.cost-filters>label input{width:185px;max-width:100%}
.cost-filters>label select{min-width:126px;margin:0}
.cost-filters .finance-query{margin:0;min-height:42px;padding:10px 18px}
.finance-workspace.cost-results{padding-top:20px}
.cost-results .finance-footnote{margin:0 0 14px}
.cost-summary{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;font-size:14px;color:var(--erp-muted);margin-bottom:12px}
.cost-summary b{color:var(--erp-text);font-size:18px;margin-left:5px}
.cost-summary .unset-count{color:#b45309}
@container(max-width:920px){.cost-filters .finance-shop-field{width:155px}.cost-filters>label input{width:140px}.finance-filter-fields.cost-filters{gap:10px}.cost-filters :deep(.finance-range-field){width:228px}}
@container(max-width:790px){.cost-filters .finance-shop-field{width:136px}.cost-filters>label input{width:120px}.cost-filters>label select{min-width:106px}.cost-filters .finance-query{min-width:70px;padding-inline:12px}.cost-filters :deep(.finance-range-field){width:220px}}
@container(max-width:705px){.cost-filters>*,.cost-filters :deep(.finance-range-field){flex:1 1 40%}.cost-filters>label input{width:100%}}
@container(max-width:500px){.cost-filters>*,.cost-filters :deep(.finance-range-field){flex:1 1 100%}}
.finance-title{flex-wrap:wrap}
.finance-title .material-usage-tabs{min-width:0;max-width:100%;overflow:auto}
.finance-title .material-usage-tabs button{flex:none;white-space:nowrap}
.profit-table button{background:none;color:var(--erp-primary);box-shadow:none;border:none;padding:0;min-height:0;font:inherit}
.profit-table th button{color:inherit}.profit-table tbody tr:last-child{background:var(--erp-primary-tint);font-weight:700}
.profit-table .total-profit{color:var(--erp-primary)}
.profit-table .progress-cell small{display:block;white-space:normal;line-height:1.5}
.profit-table td.progress-cell{padding-block:9px}
.accounting-progress{width:max-content;min-width:150px;margin-left:auto}
.progress-counts{display:flex;justify-content:space-between;gap:14px;font-size:12px;line-height:20px}
.progress-counts b{font-size:13px}
.progress-track{height:4px;margin-top:4px;border-radius:4px;background:#e2e8f0;overflow:hidden}
.progress-track span{display:block;height:100%;background:var(--erp-primary);border-radius:inherit}
.no-orders{font-size:12px;color:#64748b}
.profit-table tbody button:hover,.profit-notes button:hover{text-decoration:underline}
.profit-table .warning,.profit-notes .warning{color:#b45309}
.profit-table .finance-negative button{color:#b91c1c}
.profit-table :is(td,th){padding-inline:10px}
.profit-notes{display:flex;flex-wrap:wrap;align-items:center;gap:14px;margin-top:12px;font-size:13px}
.profit-notes button{padding:0;background:none;border:0;box-shadow:none;color:var(--erp-primary);font:inherit;min-height:0}
.profit-notes button:last-child{margin-left:auto}
.profit-table td:not(:first-child),.profit-table th:not(:first-child){text-align:right;font-variant-numeric:tabular-nums}
.finance-page .finance-negative{color:#bc3039!important}.finance-page .warning{color:#aa5b08}
.expense-modal fieldset{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;border:0;padding:0;margin:0;min-width:0}
.expense-modal label{min-width:0;margin:0}
.expense-modal :is(input,select,textarea){width:100%;min-width:0;box-sizing:border-box}
.expense-modal .expense-note{grid-column:1/-1}
.expense-modal textarea{resize:vertical;padding:10px 12px;border:1px solid var(--erp-border);border-radius:8px;font:inherit;line-height:1.6}
@media(max-width:480px){.expense-modal fieldset{grid-template-columns:minmax(0,1fr)}}
.finance-table td.wrap{white-space:normal;overflow-wrap:anywhere;max-width:480px}
.finance-actions>input,.finance-actions>select{max-width:250px}
.finance-modal.matrix-picker{width:720px;height:min(640px,90dvh);display:flex;flex-direction:column}
.finance-modal.matrix-picker.sync-settings{width:520px;height:auto}
.sync-options{display:flex;flex-wrap:wrap;align-items:center;gap:10px 20px;margin-top:12px;padding:14px 16px;background:var(--erp-surface-subtle);border-radius:10px;font-size:14px}
.sync-options label{margin:0;flex-direction:row;align-items:center;gap:7px;cursor:pointer}
.sync-options p{width:100%;margin:0;font-size:13px;color:var(--erp-muted);line-height:1.6}
.sync-options .ad-sync-warning{color:#92400e;background:#fffbeb;border-radius:6px;padding:8px 10px;box-sizing:border-box}
.matrix-picker h2{margin-bottom:10px}
.matrix-picker .finance-tabs{flex:none}
.matrix-picker .matrix-target{overflow-wrap:anywhere;margin-bottom:18px}
.matrix-target strong{color:var(--erp-text);margin-left:6px}
.matrix-picker>input{width:100%;flex:none}
.matrix-caption{display:flex;justify-content:space-between;margin:18px 0 10px;font-size:14px;font-weight:600}
.matrix-caption span,.matrix-picker .modal-actions span{font-size:13px;color:var(--erp-muted);font-weight:400}
.matrix-options{flex:1;min-height:96px;overflow:auto;overscroll-behavior:contain;border:1px solid var(--erp-border);border-radius:10px}
.matrix-options label{margin:0;flex-direction:row;align-items:center;gap:12px;padding:14px 16px;font-size:14px;font-weight:500;cursor:pointer;overflow-wrap:anywhere}
.matrix-caption{align-items:center}
.matrix-caption label{margin:0;flex-direction:row;align-items:center;cursor:pointer}
.matrix-caption button{background:none;padding:3px 6px;color:var(--erp-primary);box-shadow:none;border:none}
.matrix-options label.matrix-name{padding:0 16px 12px 45px;cursor:default;font-size:13px}
.matrix-name input{flex:1;min-width:0}
.matrix-row+.matrix-row{border-top:1px solid var(--erp-border)}
.matrix-options label:hover{background:var(--erp-surface-subtle)}
.matrix-options label.chosen{color:var(--erp-primary);background:var(--erp-primary-soft)}
.finance-page .matrix-picker input[type=checkbox],.finance-page .matrix-options input[type=radio]{appearance:auto;accent-color:var(--erp-primary);width:17px;height:17px;min-height:0;flex:none;margin:0;padding:0}
.matrix-options p{margin:30px 12px;text-align:center}
.matrix-picker .modal-actions{margin-top:20px;align-items:center;flex-wrap:wrap}
.matrix-picker .modal-actions span{margin-right:auto}
@media(max-width:600px){.matrix-picker .modal-actions span{width:100%}}
</style>
