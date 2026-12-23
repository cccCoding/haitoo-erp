<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue'
import SettlementRangePicker from './SettlementRangePicker.vue'
import type {SettlementRange} from './matrix'
import axios from 'axios'
import FinanceDateRangePicker from '../FinanceDateRangePicker.vue'
import {dialogFocus as vDialogFocus} from '../dialog-focus'
import {financeRangePreset, validateFinanceDateRange} from '../finance'
import {label, matrixRequestError, matrixTime} from './matrix'
import type {ShopTemplateSettings, SkuTemplate} from './shop-templates'
import './matrix-shop-detail.css'

type Amounts = {currency:string; revenue:string; settlement:string}
type Statement = {statement_number:string|null; settled_on:string; totals:Amounts[]; skus:(Amounts & {sku_number:string})[]}
type OrderSku = {seller_sku:string; sku_id?:string; quantity:number; template?:SkuTemplate}
type OrderRow = {
  id:number; order_number:string; created_at:string|null; order_status:string|null;
  items:OrderSku[]|null; totals:Amounts[]; statements:Statement[];
}
type SyncRun = {id:number; status:string; stage:string; error:string|null; saved_batches?:number; total_batches?:number}
type ReportRun = SyncRun & {orders_saved:boolean; collection_pending?:boolean; skip_reason?:string|null; selected_steps?:('orders'|'settlements')[]}
type ShopType = 'cross_border' | 'local'
type OrderList = {
  orders:OrderRow[]; total:number; synced_at:string|null; sync:SyncRun|null; sync_supported:boolean;
  site:'MY'|null; shop_type:ShopType|null; environment_revision:number;
  settlement:{synced_at:string|null; covered_through:string|null; latest_settled_on:string|null; sync:SyncRun|null; sync_supported:boolean};
  report_sync:ReportRun|null; report_sync_supported:boolean;
}
const syncOptions = [
  {kind:'orders', title:'同步订单', description:'更新订单状态、卖家 SKU 和数量。'},
  {kind:'settlements', title:'同步结算单', description:'更新订单关联的结算明细和金额。'},
] as const
type SyncItem = (typeof syncOptions)[number]['kind']
const syncPaths = {orders:'orders/sync', settlements:'settlements/sync', both:'orders/sync-all'} as const
type SyncKind = keyof typeof syncPaths
type ImportKind = '' | 'orders' | 'settlements'
type SettlementStatus = 'settled' | 'no_record'
type ProductTemplateFilter = number | 'unclassified'
type OrderFilters = {start:string; end:string; order_number?:string; seller_sku_prefix?:string; product_template?:ProductTemplateFilter; order_statuses?:string[]; settlement_status?:SettlementStatus}

const props = defineProps<{
  token:string; installUuid?:string; readOnly?:boolean; environment:{id:number; name:string}; classificationRevision:number;
  activeView:'orders'|'order-analysis'|null; historyVisited:boolean;
}>()
const emit = defineEmits<{changed:[]; unauthorized:[]; 'open-settings':[]}>()
const api = axios.create({baseURL:import.meta.env.VITE_API_URL || 'http://localhost:8000'})
const endpoint = `/hub-v5/environments/${props.environment.id}`
const dateLayer = `matrix-order-date-layer-${props.environment.id}`
const auth = () => ({Authorization:`Bearer ${props.token}`, ...(props.installUuid ? {'X-Matrix-Install-UUID':props.installUuid} : {})})
const pageSizes = [20, 50, 100, 500]
const pageSize = ref(50), page = ref(1), expanded = ref<number|null>(null)
const data = ref<OrderList|null>(null), scroll = ref<HTMLElement|null>(null)
const loading = ref(false), submitting = ref(false), loadingError = ref(''), submitError = ref(''), notice = ref('')
const syncDialog = ref(false), syncError = ref('')
const settlementRange = ref<SettlementRange>(90)
const syncSelection = ref({orders:false, settlements:false})
const importing = ref(false), uploading = ref(false), importError = ref(''), importKind = ref<ImportKind>('')
const selectedSite = ref<'MY'|''>(''), selectedShopType = ref<ShopType|''>(''), savingProfile = ref(false)
const file = ref<File|null>(null), sheets = ref<string[]>([]), sheet = ref('')
const defaultRange = financeRangePreset('last30')
const start = ref(defaultRange.start), end = ref(defaultRange.end), orderNumber = ref('')
const sellerSkuPrefix = ref('')
const selectedProductTemplate = ref<ProductTemplateFilter | ''>('')
const filters = ref<OrderFilters>(defaultRange)
const selectedStatuses = ref<string[]>([]), availableStatuses = ref<string[]>([])
const selectedSettlementStatus = ref<SettlementStatus | ''>('')
const statusDetails = ref<HTMLDetailsElement|null>(null)
const statusLoading = ref(false), statusError = ref('')
const statusOptions = computed(() => [...new Set([...availableStatuses.value, ...selectedStatuses.value])])
const statusLabel = computed(() => selectedStatuses.value.length > 1
  ? `已选 ${selectedStatuses.value.length} 项`
  : selectedStatuses.value[0] || '全部状态')
const dateError = computed(() => validateFinanceDateRange(start.value, end.value))
const pageCount = computed(() => Math.max(1, Math.ceil((data.value?.total || 0) / pageSize.value)))
const isActive = (run?:SyncRun|null) => run?.status === 'queued' || run?.status === 'running'
const orderSync = computed(() => data.value?.sync)
const settlementSync = computed(() => data.value?.settlement.sync)
const statusRun = computed(() => data.value?.report_sync)
const anyActive = computed(() => isActive(statusRun.value) || isActive(orderSync.value) || isActive(settlementSync.value))
const visibleRuns = computed(() => {
  const runs = [
    {kind:'both', title:'订单和结算单', run:statusRun.value},
    {kind:'orders', title:'订单', run:orderSync.value},
    {kind:'settlements', title:'结算单', run:settlementSync.value},
  ].flatMap(({run, ...entry}) => run ? [{...entry, run}] : []).sort((a,b) => b.run.id - a.run.id)
  return runs.filter(({kind, run}, index) => {
    if (index === 0 || isActive(run)) return true
    if (!['failed','partial_success','awaiting_attention'].includes(run.status)) return false
    if (kind === 'both') return run.id > (orderSync.value?.id ?? 0) || run.id > (settlementSync.value?.id ?? 0)
    return run.id > (statusRun.value?.id ?? 0)
  })
})
const visibleReport = computed(() => visibleRuns.value.some(entry => entry.kind === 'both') ? statusRun.value : null)
const hasSyncStatus = computed(() => !!visibleRuns.value.length || !!data.value?.synced_at || !!data.value?.settlement.latest_settled_on || !!data.value?.settlement.covered_through)
const profileReady = computed(() => !!(data.value?.site && data.value.shop_type))
const selectedSkus = ref(new Map<string,number>())
const pageSkus = computed(() => {
  const skus = new Map<string,number>()
  for (const order of data.value?.orders || []) {
    for (const item of order.items || []) {
      if (selectableSku(item) && !skus.has(item.seller_sku)) skus.set(item.seller_sku, order.id)
    }
  }
  return skus
})
const selectedOnPage = computed(() => Array.from(pageSkus.value.keys()).filter(sku => selectedSkus.value.has(sku)).length)
const templateSettings = ref<ShopTemplateSettings|null>(null)
const noShopTemplates = computed(() => templateSettings.value?.status === 'ready' && !templateSettings.value.templates.length)
const assignmentDialog = ref(false), assignmentTemplate = ref<ProductTemplateFilter|null>(null)
const assignmentLoading = ref(false), assignmentSaving = ref(false), assignmentError = ref('')
const templateLoadError = ref('')
let templateRequest = 0
const syncSupported = computed(() => ({
  both:!!data.value?.report_sync_supported,
  orders:!!data.value?.sync_supported,
  settlements:!!data.value?.settlement.sync_supported,
}))
const syncAvailable = computed(() => Object.values(syncSupported.value).some(Boolean))
const selectedSyncKind = computed<SyncKind|null>(() => {
  const {orders, settlements} = syncSelection.value
  if (orders && settlements) return 'both'
  return orders ? 'orders' : settlements ? 'settlements' : null
})
const selectionSupported = computed(() => !!selectedSyncKind.value && syncSupported.value[selectedSyncKind.value])
const canSync = computed(() => !props.readOnly && profileReady.value && !submitting.value && !anyActive.value && syncAvailable.value)
function syncItemAvailable(kind:SyncItem) {
  return syncSupported.value[kind] || syncSupported.value.both
}
watch(syncSupported, () => {
  for (const {kind} of syncOptions) {
    if (!syncItemAvailable(kind)) syncSelection.value[kind] = false
  }
})
const canSaveProfile = computed(() => !!(data.value && (data.value.site || selectedSite.value) && (data.value.shop_type || selectedShopType.value)))
const importConfig = computed(() => importKind.value === 'orders'
  ? {ext:'.csv', format:'CSV', max:64, source:'管理订单'}
  : {ext:'.xlsx', format:'XLSX', max:20, source:data.value?.shop_type === 'local' ? '财务 → 交易 → 已结算' : '财务 → 结算单'})
let disposed = false, request = 0
const pendingSync:Partial<Record<SyncKind,{key:string; range?:SettlementRange; previousRun?:number}>> = {}
let timer:ReturnType<typeof setInterval> | undefined
let skuSearchTimer:ReturnType<typeof setTimeout> | undefined

function syncRun(kind:SyncKind, current:OrderList|null) {
  if (kind === 'orders') return current?.sync
  if (kind === 'settlements') return current?.settlement.sync
  return current?.report_sync
}

function amount(value:string) {
  const [whole, decimal = ''] = value.split('.')
  return `${whole}.${decimal.replace(/0+$/, '').padEnd(2, '0')}`
}

function tone(status?:string) {
  if (status === 'succeeded') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'partial_success' || status === 'awaiting_attention') return 'warning'
  if (status === 'running' || status === 'queued') return 'active'
  return 'neutral'
}

function orderTone(status:string) {
  if (/^(已完成|Completed|Delivered)$/i.test(status)) return 'success'
  if (/^(已取消|Cancelled|Canceled)$/i.test(status)) return 'neutral'
  if (/^(已发货|Shipped|In Transit)$/i.test(status)) return 'active'
  return 'warning'
}

function failure(cause:unknown) {
  if (axios.isAxiosError(cause) && cause.response?.status === 401) emit('unauthorized')
  return matrixRequestError(cause)
}

async function load(quiet = false) {
  const id = ++request
  const history = props.historyVisited
  if (!quiet) loading.value = true
  try {
    const response = await api.get<OrderList>(`${endpoint}/orders`, {headers:auth(), paramsSerializer:{indexes:null}, params:{
      ...(history ? {page:page.value, page_size:pageSize.value, ...filters.value} : {page:1, page_size:1, ...defaultRange}),
    }})
    if (disposed || id !== request) return
    const wasActive = anyActive.value
    const previous = data.value
    data.value = response.data
    for (const kind of Object.keys(pendingSync) as SyncKind[]) {
      const attempt = pendingSync[kind]
      const run = syncRun(kind, response.data)
      if (attempt && run && run.id !== attempt.previousRun) delete pendingSync[kind]
    }
    loadingError.value = ''
    if ((previous && previous.synced_at !== data.value.synced_at) || (wasActive && !anyActive.value)) emit('changed')
    if (history && page.value > pageCount.value) {
      page.value = pageCount.value
      expanded.value = null
      await load(quiet)
    }
  } catch (cause) {
    if (!disposed && id === request && (!quiet || !data.value)) loadingError.value = failure(cause)
  } finally {
    if (id === request) loading.value = false
  }
}

async function loadTemplates() {
  if (props.readOnly || !props.historyVisited || !profileReady.value) return
  const id = ++templateRequest
  assignmentLoading.value = true
  templateLoadError.value = ''
  try {
    const {data:result} = await api.get<ShopTemplateSettings>(`${endpoint}/shop-settings`, {headers:auth()})
    if (!disposed && id === templateRequest) templateSettings.value = result
  } catch (cause) {
    if (!disposed && id === templateRequest) templateLoadError.value = failure(cause)
  } finally {
    if (id === templateRequest) assignmentLoading.value = false
  }
}

watch(profileReady, () => { void loadTemplates() })
watch(() => props.activeView, view => {
  if (view !== 'orders') return
  void load()
  void loadTemplates()
})
watch(() => props.classificationRevision, () => {
  if (!props.historyVisited) return
  void loadTemplates()
  void load(true)
})
watch(filters, () => { selectedSkus.value.clear() })

function selectableSku(item:OrderSku) {
  if (!item.seller_sku) return false
  const {product_template:template, seller_sku_prefix:prefix} = filters.value
  if (template === undefined) return true
  const matchingTemplate = template === 'unclassified' ? !item.template : item.template?.id === template
  return matchingTemplate && item.seller_sku.startsWith(prefix || '')
}

function selectSku(sku:string, orderId:number, checked:boolean) {
  if (checked) selectedSkus.value.set(sku, orderId)
  else selectedSkus.value.delete(sku)
}

function selectPage(checked:boolean) {
  for (const [sku, orderId] of pageSkus.value) {
    if (!checked || !selectedSkus.value.has(sku)) selectSku(sku, orderId, checked)
  }
}

function openAssignment() {
  if (props.readOnly || !selectedSkus.value.size) return
  assignmentDialog.value = true
  assignmentTemplate.value = null
  assignmentError.value = ''
  void loadTemplates()
}

function closeAssignment() {
  if (!assignmentSaving.value) assignmentDialog.value = false
}

function openSettings() {
  closeAssignment()
  emit('open-settings')
}

async function saveAssignment() {
  const templateId = assignmentTemplate.value
  if (!assignmentDialog.value || !selectedSkus.value.size || templateId === null || assignmentLoading.value ||
      assignmentSaving.value || templateLoadError.value) return
  const skus = Array.from(selectedSkus.value, ([seller_sku, order_id]) => ({seller_sku, order_id}))
  if (skus.length > 10_000) {
    assignmentError.value = '每次最多处理 10,000 个卖家 SKU，请减少选择后重试。'
    return
  }
  assignmentSaving.value = true
  assignmentError.value = ''
  try {
    await api.patch(`${endpoint}/orders/sku-templates`, {
      skus, template_id:templateId,
    }, {headers:auth()})
    if (disposed) return
    const template = templateSettings.value?.templates.find(item => item.id === templateId)
    notice.value = templateId === 'unclassified' ? `已将所选 ${skus.length} 个卖家 SKU 设为未归类。`
      : `已将所选 ${skus.length} 个卖家 SKU 固定归类到「${template?.name ?? ''}」。`
    selectedSkus.value.clear()
    assignmentDialog.value = false
    await load(true)
  } catch (cause) {
    if (!disposed) {
      assignmentError.value = failure(cause)
      if (axios.isAxiosError(cause) && cause.response?.status === 409) {
        selectedSkus.value.clear()
        void load(true)
      }
    }
  } finally {
    assignmentSaving.value = false
  }
}

function changePage(next:number) {
  page.value = next
  expanded.value = null
  scroll.value?.scrollTo({top:0})
  void load()
}

function applyFilters() {
  if (loading.value || dateError.value) return
  clearTimeout(skuSearchTimer)
  filters.value = {
    start:start.value, end:end.value, order_number:orderNumber.value.trim() || undefined,
    seller_sku_prefix:sellerSkuPrefix.value.trim() || undefined,
    product_template:selectedProductTemplate.value || undefined,
    order_statuses:[...selectedStatuses.value],
    settlement_status:selectedSettlementStatus.value || undefined,
  }
  closeStatusFilter()
  changePage(1)
}

watch(sellerSkuPrefix, value => {
  clearTimeout(skuSearchTimer)
  const prefix = value.trim() || undefined
  if (prefix === filters.value.seller_sku_prefix) return
  skuSearchTimer = setTimeout(() => {
    filters.value = {...filters.value, seller_sku_prefix:prefix}
    changePage(1)
  }, 300)
})

async function loadStatuses() {
  if (statusLoading.value) return
  statusLoading.value = true
  statusError.value = ''
  try {
    const {data:result} = await api.get<{statuses:string[]}>(`${endpoint}/orders/statuses`, {headers:auth()})
    if (!disposed) availableStatuses.value = result.statuses
  } catch (cause) {
    if (!disposed) statusError.value = failure(cause)
  } finally {
    statusLoading.value = false
  }
}

function closeStatusFilter(restoreFocus = false) {
  const details = statusDetails.value
  if (!details?.open) return
  details.open = false
  if (restoreFocus) details.querySelector('summary')?.focus()
}

function closeStatusFilterOutside(event:PointerEvent) {
  if (event.target instanceof Node && !statusDetails.value?.contains(event.target)) closeStatusFilter()
}

async function saveProfile() {
  const current = data.value
  if (props.readOnly || !current || profileReady.value || !canSaveProfile.value || savingProfile.value) return
  savingProfile.value = true
  submitError.value = ''
  try {
    await api.patch('/hub-v5/environments/overrides', {
      environments:[{id:props.environment.id, expected_revision:current.environment_revision}],
      ...(!current.site ? {site:selectedSite.value} : {}),
      ...(!current.shop_type ? {shop_type:selectedShopType.value} : {}),
    }, {headers:auth()})
    await load()
  } catch (cause) {
    submitError.value = failure(cause)
    if (axios.isAxiosError(cause) && cause.response?.status === 409) await load()
  } finally {
    savingProfile.value = false
  }
}

function openSync() {
  if (!canSync.value) return
  settlementRange.value = 90
  syncSelection.value = {orders:syncItemAvailable('orders'), settlements:false}
  syncError.value = ''
  syncDialog.value = true
}

function closeSync() {
  if (!submitting.value) syncDialog.value = false
}

async function synchronize() {
  const kind = selectedSyncKind.value
  if (!syncDialog.value || !canSync.value || !kind || !selectionSupported.value) return
  submitting.value = true
  syncError.value = submitError.value = notice.value = ''
  const range = kind === 'orders' ? undefined : settlementRange.value
  if (pendingSync[kind]?.range !== range) delete pendingSync[kind]
  const attempt = pendingSync[kind] ??= {range, key:crypto.randomUUID(), previousRun:syncRun(kind, data.value)?.id}
  try {
    const response = await api.post<{run_id:number}>(`${endpoint}/${syncPaths[kind]}`, {settlement_range:range}, {headers:{...auth(), 'Idempotency-Key':attempt.key}})
    if (disposed) return
    delete pendingSync[kind]
    const run = {id:response.data.run_id, status:'queued', stage:'queued', error:null}
    if (data.value) {
      if (kind === 'orders') data.value.sync = run
      else if (kind === 'settlements') data.value.settlement.sync = run
      else data.value.report_sync = {...run, orders_saved:false}
    }
    syncDialog.value = false
    emit('changed')
    await load(true)
  } catch (cause) {
    if (!disposed) {
      const status = axios.isAxiosError(cause) ? cause.response?.status : undefined
      if (status && status < 500) delete pendingSync[kind]
      syncError.value = failure(cause)
    }
  } finally {
    submitting.value = false
  }
}

function resetFile() {
  file.value = null
  sheets.value = []
  sheet.value = ''
  importError.value = ''
}

function openImport() {
  if (props.readOnly || !profileReady.value) return
  importKind.value = ''
  resetFile()
  notice.value = ''
  importing.value = true
}

function closeImport() {
  if (!uploading.value) importing.value = false
}

function fileChanged(event:Event) {
  resetFile()
  file.value = (event.target as HTMLInputElement).files?.[0] || null
}

async function upload() {
  const kind = importKind.value
  if (props.readOnly || uploading.value || !kind || !file.value) return
  const config = importConfig.value
  if (!file.value.name.toLowerCase().endsWith(config.ext) || file.value.size > config.max * 1024 * 1024) {
    importError.value = `请选择不超过 ${config.max} MB 的 ${config.format} 文件`
    return
  }
  importError.value = ''
  uploading.value = true
  const payload = new FormData()
  payload.append('file', file.value)
  if (kind === 'settlements' && sheet.value) payload.append('sheet_name', sheet.value)
  try {
    const {data:counts} = await api.post(`${endpoint}/${kind}/import`, payload, {headers:auth()})
    if (disposed) return
    importing.value = false
    const unit = kind === 'orders' ? '笔订单' : '条结算明细'
    let ignored = ''
    if (kind === 'settlements' && counts.ignored) {
      const adjustments = Object.entries<string>(counts.adjustment_totals || {}).map(([currency, value]) => `${currency} ${amount(value)}`)
      ignored = adjustments.length ? `，另有 ${counts.ignored} 条非订单记录，合计 ${adjustments.join('、')}` : `，忽略 ${counts.ignored} 条非订单记录`
    }
    notice.value = `导入完成，新增 ${counts.created}、更新 ${counts.updated}、未变化 ${counts.unchanged} ${unit}${ignored}。`
    if (kind === 'orders') emit('changed')
    changePage(1)
  } catch (cause) {
    if (disposed) return
    const choices = axios.isAxiosError(cause) && cause.response?.data?.detail?.sheets
    if (kind === 'settlements' && Array.isArray(choices)) {
      sheets.value = choices
      sheet.value = ''
      importError.value = '请选择要导入的工作表。'
    } else {
      importError.value = failure(cause)
    }
  } finally {
    uploading.value = false
  }
}

onMounted(() => {
  document.addEventListener('pointerdown', closeStatusFilterOutside)
  void load()
  timer = setInterval(() => {
    if (!loading.value && !submitting.value && !uploading.value && !savingProfile.value && (anyActive.value || !syncSupported.value.both || Object.keys(pendingSync).length)) void load(true)
  }, 5000)
})
onUnmounted(() => {
  disposed = true
  document.removeEventListener('pointerdown', closeStatusFilterOutside)
  if (timer) clearInterval(timer)
  clearTimeout(skuSearchTimer)
})
</script>

<template>
  <div :inert="importing || syncDialog || assignmentDialog">
    <div v-if="hasSyncStatus || !readOnly" class="mx-shop-topbar order-topbar">
      <div v-if="hasSyncStatus" class="order-status" role="status">
        <div class="mx-shop-meta order-sync-meta">
          <span v-for="{kind,title,run} in visibleRuns" :key="kind" class="order-sync-summary">
            <span>{{kind==='both'&&visibleReport?.selected_steps?.length===1?(visibleReport.selected_steps[0]==='orders'?'订单':'结算单'):title}}同步 #{{run.id}}</span>
            <span v-if="kind === 'both' && visibleReport?.skip_reason" class="order-pill" :title="visibleReport.skip_reason">已跳过</span>
            <span v-else class="order-pill" :data-tone="tone(run.status)">{{label(run.status)}}</span>
            <span v-if="kind === 'settlements' && run.total_batches && run.status !== 'succeeded'">已保存 {{run.saved_batches}} / {{run.total_batches}} 批</span>
          </span>
          <span v-if="data?.synced_at">订单同步于 {{matrixTime(data.synced_at)}}</span>
          <span v-if="data?.settlement.synced_at">结算同步于 {{matrixTime(data.settlement.synced_at)}}</span>
          <span v-if="data?.settlement.latest_settled_on">最晚结算日 {{data.settlement.latest_settled_on}}</span>
          <span v-if="data?.settlement.covered_through">报表覆盖至 {{data.settlement.covered_through}}</span>
        </div>
        <div v-if="visibleReport && visibleReport.status !== 'succeeded'" class="order-sync-progress">
          <span v-if="visibleReport.collection_pending">店铺采集完成后同步订单和结算单</span>
          <template v-else>
            <span v-if="!visibleReport.selected_steps||visibleReport.selected_steps.includes('orders')">订单 {{visibleReport.orders_saved ? '已保存' : visibleReport.status === 'queued' ? '待处理' : visibleReport.status === 'running' ? '正在同步' : '未完成'}}</span>
            <span v-if="!visibleReport.selected_steps||visibleReport.selected_steps.includes('settlements')">结算单 {{visibleReport.total_batches ? `已保存 ${visibleReport.saved_batches} / ${visibleReport.total_batches} 批` : visibleReport.stage==='collecting_settlements'&&visibleReport.status==='running'?'正在同步':visibleReport.status==='queued'||visibleReport.status==='running'?'待处理':'未完成'}}</span>
          </template>
          <span v-if="visibleReport.status === 'running' && visibleReport.stage !== visibleReport.status">{{label(visibleReport.stage)}}</span>
        </div>
        <template v-for="{kind,title,run} in visibleRuns" :key="kind">
          <p v-if="run.error" class="order-sync-error">{{title}}同步 #{{run.id}} · {{run.error}}</p>
        </template>
      </div>
      <div v-if="!readOnly" class="order-actions">
        <button type="button" class="mx-shop-button" :disabled="!profileReady" aria-haspopup="dialog" @click="openImport">导入</button>
        <button type="button" class="primary mx-shop-button" :disabled="!canSync" aria-haspopup="dialog" @click="openSync">
          {{submitting || anyActive ? '同步中…' : '同步'}}
        </button>
      </div>
    </div>
    <form v-if="data && !readOnly && !profileReady" class="order-profile" @submit.prevent="saveProfile">
      <p>设置站点和店铺类型后即可导入或同步。</p>
      <label v-if="!data.site">站点
        <select v-model="selectedSite" :disabled="savingProfile">
          <option value="">请选择</option>
          <option value="MY">马来西亚（MY）</option>
        </select>
      </label>
      <label v-if="!data.shop_type">店铺类型
        <select v-model="selectedShopType" :disabled="savingProfile">
          <option value="">请选择</option>
          <option value="cross_border">跨境店</option>
          <option value="local">本土店</option>
        </select>
      </label>
      <button type="submit" class="mx-shop-button" :disabled="!canSaveProfile || savingProfile">保存设置</button>
    </form>
    <p v-else-if="data && !readOnly && !syncAvailable" class="order-hint">请更新或重启连接器以使用订单和结算单同步。</p>
    <p v-if="loadingError" class="order-message order-error" role="alert">{{loadingError}} <button type="button" class="order-link" :disabled="loading" @click="load()">重试</button></p>
    <p v-if="submitError" class="order-message order-error" role="alert">{{submitError}}</p>
    <p v-if="notice" class="order-message" role="status">{{notice}}</p>

    <div v-show="activeView === 'orders'" id="mx-shop-panel-orders" role="tabpanel" tabindex="0" aria-labelledby="mx-shop-tab-orders">
      <template v-if="historyVisited">
        <div :id="dateLayer"></div>
        <div class="mx-shop-toolbar order-toolbar">
          <form class="order-filters" aria-label="订单筛选" @submit.prevent="applyFilters">
            <label class="order-text-filter">
              <span>订单 ID</span>
              <input v-model="orderNumber" type="search" placeholder="请输入订单 ID" maxlength="120" autocomplete="off">
            </label>
            <label class="order-status-filter">
              <span>产品模板</span>
              <select v-model="selectedProductTemplate" :disabled="!profileReady || assignmentLoading">
                <option value="">全部模板</option>
                <option value="unclassified">未归类</option>
                <option v-for="item in templateSettings?.templates" :key="item.id" :value="item.id">{{item.name}}</option>
              </select>
            </label>
            <label class="order-text-filter">
              <span>卖家 SKU</span>
              <input v-model="sellerSkuPrefix" type="search" placeholder="输入卖家 SKU 前缀" maxlength="255" autocomplete="off">
            </label>
            <div class="order-status-filter">
              <span>订单状态</span>
              <details ref="statusDetails" @toggle="statusDetails?.open && loadStatuses()" @keydown.esc.stop="closeStatusFilter(true)">
                <summary :aria-label="`订单状态，${statusLabel}`" :title="selectedStatuses.join('、')">{{statusLabel}}</summary>
                <div class="order-status-options" :aria-busy="statusLoading">
                  <button v-if="selectedStatuses.length" class="order-link" type="button" @click="selectedStatuses=[]">清除选择</button>
                  <p v-if="statusLoading" role="status">正在读取订单状态…</p>
                  <p v-else-if="statusError" role="alert">{{statusError}} <button class="order-link" type="button" @click="loadStatuses">重试</button></p>
                  <p v-else-if="!statusOptions.length">暂无可选订单状态</p>
                  <label v-for="status in statusOptions" :key="status">
                    <input v-model="selectedStatuses" type="checkbox" :value="status"/>
                    <span>{{status}}</span>
                  </label>
                </div>
              </details>
            </div>
            <label class="order-status-filter">
              <span>结算状态</span>
              <select v-model="selectedSettlementStatus">
                <option value="">全部状态</option>
                <option value="settled">已结算</option>
                <option value="no_record">无结算记录</option>
              </select>
            </label>
            <div class="order-date">
              <FinanceDateRangePicker v-model:start="start" v-model:end="end" :clearable="false" :teleport-to="'#'+dateLayer"/>
            </div>
            <button type="submit" class="mx-shop-button" :disabled="loading || !!dateError">查询</button>
          </form>
        </div>

        <div v-if="!readOnly && profileReady && (selectedSkus.size || noShopTemplates)" class="order-sku-actions">
          <template v-if="selectedSkus.size">
            <span>已选 {{selectedSkus.size}} 个卖家 SKU</span>
            <button type="button" class="order-link" @click="selectedSkus.clear()">取消选择</button>
            <button type="button" class="mx-shop-button" aria-haspopup="dialog" @click="openAssignment">设置产品模板</button>
          </template>
          <template v-if="noShopTemplates">
            <span>本店暂无产品模板。</span>
            <button type="button" class="order-link" @click="openSettings">前往店铺设置</button>
          </template>
        </div>

        <div ref="scroll" class="mx-shop-table order-table" :aria-busy="loading">
          <table>
            <thead><tr><th scope="col">订单 ID</th><th scope="col">创建时间</th><th scope="col">
              <label class="sku-order-line"><input v-if="!readOnly && profileReady" type="checkbox" aria-label="全选当前页卖家 SKU"
                :checked="pageSkus.size > 0 && selectedOnPage === pageSkus.size" :indeterminate="selectedOnPage > 0 && selectedOnPage < pageSkus.size"
                :disabled="loading || !!loadingError || !pageSkus.size" @change="selectPage(($event.target as HTMLInputElement).checked)" />卖家 SKU</label>
            </th><th scope="col">产品模板</th><th scope="col" class="number-cell">数量</th><th scope="col">订单状态</th><th scope="col" class="number-cell">收入</th><th scope="col" class="number-cell">结算金额</th><th scope="col">操作</th></tr></thead>
            <tbody>
              <tr v-if="loading || loadingError || !data?.orders.length"><td colspan="9" class="order-empty">
                <span v-if="loading" role="status">正在读取订单…</span>
                <template v-else-if="!loadingError">
                  <span v-if="filters.product_template">未找到符合所选产品模板和其他筛选条件的订单。</span>
                  <span v-else-if="filters.seller_sku_prefix">当前筛选条件下未找到以「{{filters.seller_sku_prefix}}」开头的卖家 SKU。<template v-if="/[O0]/.test(filters.seller_sku_prefix)">请核对字母 O 和数字 0。</template></span>
                  <span v-else>{{filters.order_statuses?.length || filters.settlement_status ? '未找到符合条件的订单' : filters.order_number ? '所选日期范围内未找到该订单' : '所选日期范围内暂无订单'}}</span>
                </template>
              </td></tr>
              <template v-else v-for="order in data.orders" :key="order.id">
                <tr :class="{'order-expanded':expanded === order.id}">
                  <td class="order-id">{{order.order_number}}</td><td>{{order.created_at ? matrixTime(order.created_at) : '—'}}</td>
                  <td>
                    <div v-for="(sku, index) in order.items" :key="index" class="sku-order-line">
                      <label v-if="!readOnly && profileReady && selectableSku(sku)" class="sku-order-line">
                        <input type="checkbox" :checked="selectedSkus.has(sku.seller_sku)" :aria-label="`选择订单 ${order.order_number} 的卖家 SKU ${sku.seller_sku}`"
                          @change="selectSku(sku.seller_sku, order.id, ($event.target as HTMLInputElement).checked)" />{{sku.seller_sku}}
                      </label>
                      <span v-else>{{sku.seller_sku || '—'}}</span>
                    </div>
                    <span v-if="!order.items?.length">—</span>
                  </td>
                  <td><div v-for="(sku, index) in order.items" :key="index" class="sku-order-line">
                    {{sku.template?.name || (sku.seller_sku ? '未归类' : '—')}}
                  </div><span v-if="!order.items?.length">—</span></td>
                  <td class="number-cell"><div v-for="(sku, index) in order.items" :key="index" class="sku-order-quantity">{{sku.quantity}}</div><span v-if="!order.items?.length">—</span></td>
                  <td><span v-if="order.order_status" class="order-pill" :data-tone="orderTone(order.order_status)">{{order.order_status}}</span><span v-else>—</span></td>
                  <td class="number-cell order-amount"><div v-for="total in order.totals" :key="total.currency">{{total.currency}} {{amount(total.revenue)}}</div><span v-if="!order.totals.length">—</span></td>
                  <td class="number-cell order-amount"><div v-for="total in order.totals" :key="total.currency">{{total.currency}} {{amount(total.settlement)}}</div><span v-if="!order.totals.length">—</span></td>
                  <td><button v-if="order.statements.length" class="order-link" type="button" :aria-expanded="expanded === order.id" :aria-label="`${expanded === order.id ? '收起' : '展开'}订单 ${order.order_number} 的结算明细`" @click="expanded = expanded === order.id ? null : order.id">{{expanded === order.id ? '收起' : '结算明细'}}</button><span v-else>—</span></td>
                </tr>
                <tr v-if="expanded === order.id">
                  <td colspan="9" class="order-details">
                    <section v-for="statement in order.statements" :key="`${statement.statement_number}-${statement.settled_on}`">
                      <div class="order-statement-header">
                        <h3 v-if="statement.statement_number !== null">结算单 {{statement.statement_number}} <span>{{statement.settled_on}}</span></h3>
                        <h3 v-else>结算日期 {{statement.settled_on}}</h3>
                        <span v-for="total in statement.totals" :key="total.currency">{{total.currency}} 收入 {{amount(total.revenue)}} · 结算 {{amount(total.settlement)}}</span>
                      </div>
                      <table v-if="statement.skus.length">
                        <thead><tr><th scope="col">SKU ID</th><th scope="col">币种</th><th scope="col" class="number-cell">收入</th><th scope="col" class="number-cell">结算金额</th></tr></thead>
                        <tbody><tr v-for="sku in statement.skus" :key="sku.sku_number"><td>{{sku.sku_number}}</td><td>{{sku.currency}}</td><td class="number-cell">{{amount(sku.revenue)}}</td><td class="number-cell">{{amount(sku.settlement)}}</td></tr></tbody>
                      </table>
                    </section>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>

        <footer v-if="data" class="mx-shop-pagination" aria-label="订单分页">
          <span>共 {{data.total.toLocaleString('zh-CN')}} 笔订单</span>
          <label>每页 <select v-model.number="pageSize" :disabled="loading" @change="changePage(1)"><option v-for="size in pageSizes" :key="size" :value="size">{{size}}</option></select> 条</label>
          <button type="button" class="mx-shop-button" :disabled="loading || page <= 1" @click="changePage(page - 1)">上一页</button>
          <span>第 {{page}} / {{pageCount}} 页</span>
          <button type="button" class="mx-shop-button" :disabled="loading || page >= pageCount" @click="changePage(page + 1)">下一页</button>
        </footer>
      </template>
    </div>
    <div v-show="activeView === 'order-analysis'" id="mx-shop-panel-order-analysis" role="tabpanel" tabindex="0" aria-labelledby="mx-shop-tab-order-analysis">
      <slot name="analysis"/>
    </div>
  </div>
  <Teleport to="body">
    <div v-if="assignmentDialog" class="modal-backdrop mx-template-backdrop" @click.self="closeAssignment">
      <section v-dialog-focus="{close:closeAssignment,busy:assignmentSaving}" class="modal-card mx-template-dialog order-assignment-dialog" role="dialog" aria-modal="true" aria-labelledby="matrix-order-assignment-title">
        <h2 id="matrix-order-assignment-title">设置产品模板</h2>
        <p v-if="assignmentTemplate === 'unclassified'">所选 {{selectedSkus.size}} 个卖家 SKU 将在本店历史和新订单中保持未归类。</p>
        <p v-else>设置所选 {{selectedSkus.size}} 个卖家 SKU 的产品模板，适用于本店的历史和新订单。</p>
        <p v-if="assignmentLoading" role="status">正在读取本店产品模板…</p>
        <p v-else-if="templateLoadError" class="order-error" role="alert">{{templateLoadError}}</p>
        <template v-else-if="templateSettings?.status === 'ready'">
          <label>产品模板
            <select v-model="assignmentTemplate" :disabled="assignmentSaving">
              <option :value="null" disabled>请选择产品模板</option>
              <option value="unclassified">未归类</option>
              <option v-for="item in templateSettings.templates" :key="item.id" :value="item.id">{{item.name}}</option>
            </select>
          </label>
          <p v-if="!templateSettings.templates.length">本店暂无产品模板。<button type="button" class="order-link" @click="openSettings">前往店铺设置</button></p>
        </template>
        <p v-if="assignmentError" class="order-error" role="alert">{{assignmentError}}</p>
        <div class="modal-actions">
          <button type="button" class="mx-shop-button" :disabled="assignmentSaving" @click="closeAssignment">取消</button>
          <button v-if="templateLoadError" type="button" class="mx-shop-button" :disabled="assignmentLoading" @click="loadTemplates">重试</button>
          <button type="button" class="mx-shop-button primary" :disabled="assignmentSaving || !selectedSkus.size || assignmentTemplate === null || assignmentLoading || !!templateLoadError" @click="saveAssignment">{{assignmentSaving ? '保存中…' : '确认'}}</button>
        </div>
      </section>
    </div>
    <div v-if="syncDialog" class="modal-backdrop order-sync-backdrop" @click.self="closeSync">
      <section v-dialog-focus="{close:closeSync,busy:submitting}" class="modal-card order-sync-dialog" role="dialog" aria-modal="true" aria-labelledby="matrix-order-sync-title" aria-describedby="matrix-order-sync-shop">
        <header class="order-sync-header">
          <div>
            <h2 id="matrix-order-sync-title">同步店铺数据</h2>
            <p id="matrix-order-sync-shop">{{environment.name}}</p>
          </div>
          <button type="button" class="mx-shop-button order-sync-close" :disabled="submitting" aria-label="关闭同步弹窗" @click="closeSync">×</button>
        </header>
        <form class="order-sync-form" @submit.prevent="synchronize">
          <fieldset :disabled="submitting || anyActive">
            <legend>选择同步范围</legend>
            <label v-for="option in syncOptions" :key="option.kind" class="order-sync-choice"
              :class="{selected:syncSelection[option.kind], unavailable:!syncItemAvailable(option.kind)}">
              <span><strong>{{option.title}}</strong><small>{{syncItemAvailable(option.kind) ? option.description : '当前连接器暂不支持此同步方式'}}</small></span>
              <input v-model="syncSelection[option.kind]" type="checkbox" :aria-label="option.title" :disabled="!syncItemAvailable(option.kind)" @change="syncError=''">
            </label>
            <SettlementRangePicker v-if="syncSelection.settlements" v-model="settlementRange" />
          </fieldset>
          <p v-if="syncError" class="order-message order-error" role="alert">{{syncError}}</p>
          <p v-else-if="anyActive" class="order-message" role="status">当前店铺已有同步任务，请等待完成。</p>
          <p v-else-if="selectedSyncKind && !selectionSupported" class="order-message" role="status">{{selectedSyncKind === 'both' ? '当前连接器暂不支持同时同步，请选择一项。' : '当前连接器仅支持同时同步，请勾选两项。'}}</p>
          <footer class="order-sync-footer">
            <button type="button" class="mx-shop-button" :disabled="submitting" @click="closeSync">取消</button>
            <button type="submit" class="primary mx-shop-button" :disabled="!canSync || !selectionSupported">{{submitting ? '提交中…' : '开始同步'}}</button>
          </footer>
        </form>
      </section>
    </div>
    <div v-if="importing" class="modal-backdrop order-import-backdrop" @click.self="closeImport">
      <section v-dialog-focus="{close:closeImport,busy:uploading}" class="modal-card order-import" role="dialog" aria-modal="true" aria-labelledby="matrix-order-import-title">
        <header class="order-import-header">
          <div><h2 id="matrix-order-import-title">导入店铺数据</h2><p>店铺 {{environment.name}}</p></div>
          <button type="button" class="mx-shop-button" :disabled="uploading" aria-label="关闭导入" @click="closeImport">关闭 ×</button>
        </header>
        <form class="order-import-form" @submit.prevent="upload">
          <fieldset :disabled="uploading">
            <legend>导入类型</legend>
            <div class="order-import-types">
              <label :class="{selected:importKind === 'orders'}"><input v-model="importKind" type="radio" value="orders" @change="resetFile"><span>订单 <small>CSV</small></span></label>
              <label :class="{selected:importKind === 'settlements'}"><input v-model="importKind" type="radio" value="settlements" @change="resetFile"><span>结算单 <small>XLSX</small></span></label>
            </div>
          </fieldset>
          <label v-if="importKind" class="order-import-field">
            报表文件
            <input :key="importKind" type="file" :accept="importConfig.ext" :disabled="uploading" @change="fileChanged">
            <small>上传从「{{importConfig.source}}」导出的 {{importConfig.format}} 文件，最大 {{importConfig.max}} MB。</small>
          </label>
          <label v-if="sheets.length" class="order-import-field">工作表
            <select v-model="sheet" :disabled="uploading" required>
              <option value="">请选择工作表</option><option v-for="entry in sheets" :key="entry">{{entry}}</option>
            </select>
          </label>
          <p v-if="importError" class="order-message order-error" role="alert">{{importError}}</p>
          <div class="order-import-footer">
            <button type="button" class="mx-shop-button" :disabled="uploading" @click="closeImport">取消</button>
            <button type="submit" class="primary mx-shop-button" :disabled="uploading || !file || (sheets.length > 0 && !sheet)">{{uploading ? '导入中…' : '确认导入'}}</button>
          </div>
        </form>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.order-import-header{display:flex;align-items:center;justify-content:space-between;gap:12px}
.order-import-header h2{margin:0;font-size:19px;line-height:1.35}
.order-topbar{flex-wrap:wrap}
.order-status{flex:1 1 320px;min-width:0}
.order-actions{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-left:auto}
.order-sku-actions{display:flex;align-items:center;flex-wrap:wrap;gap:6px 12px;margin-bottom:10px;font-size:12px;color:var(--erp-muted)}
.sku-order-line{display:flex;align-items:center;gap:6px;min-height:24px}
.sku-order-line input{width:14px;height:14px;padding:0;margin:0;accent-color:var(--erp-primary)}
.sku-order-quantity{display:flex;align-items:center;justify-content:flex-end;min-height:24px}
.modal-card.order-assignment-dialog{width:min(460px,100%)}
.order-assignment-dialog .order-error{margin:10px 0 0;color:var(--erp-danger)}
.order-toolbar{align-items:flex-end}
.order-filters{display:flex;align-items:flex-end;gap:8px;flex-wrap:wrap}
.order-text-filter{display:grid;gap:5px;width:clamp(144px,11vw,184px);max-width:100%;margin:0;color:var(--erp-text-secondary);font-size:12px}
.order-text-filter input{width:100%;min-width:0;height:34px;margin:0;padding:6px 12px;border:1px solid #dfe3ef;border-radius:6px;background:var(--erp-surface);color:var(--erp-text);font:inherit}
.order-text-filter input:focus-visible{outline:2px solid var(--erp-primary);outline-offset:1px}
.order-status-filter{display:grid;gap:5px;width:clamp(118px,9vw,164px);max-width:100%;min-width:0;margin:0;color:var(--erp-text-secondary);font-size:12px}
.order-status-filter select{width:100%;min-width:0;height:34px;margin:0;padding:6px 10px;border:1px solid var(--erp-control-border);border-radius:6px;background:var(--erp-surface);color:var(--erp-text);font:inherit}
.order-status-filter select:focus-visible{outline:2px solid var(--erp-primary);outline-offset:1px}
.order-status-filter details{position:relative;min-width:0}
.order-status-filter summary{display:block;position:relative;height:34px;padding:6px 26px 6px 10px;border:1px solid var(--erp-control-border);border-radius:6px;background:var(--erp-surface);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer}
.order-status-filter summary::-webkit-details-marker{display:none}
.order-status-filter summary::after{content:"";position:absolute;right:12px;top:12px;width:6px;height:6px;border-right:1px solid currentColor;border-bottom:1px solid currentColor;transform:rotate(45deg)}
.order-status-filter summary:focus-visible{outline:2px solid var(--erp-primary);outline-offset:1px}
.order-status-options{position:absolute;z-index:5;top:calc(100% + 5px);inset-inline:0;max-height:208px;overflow:auto;padding:6px;border:1px solid var(--erp-control-border);border-radius:8px;background:var(--erp-surface);box-shadow:0 8px 18px rgb(var(--erp-shadow-rgb) / 12%)}
.order-status-options label{display:flex;align-items:center;gap:8px;padding:5px 6px;margin:0;color:var(--erp-text);font-size:12px;overflow-wrap:anywhere;cursor:pointer}
.order-status-options label:hover{background:var(--erp-surface-subtle)}
.order-status-options input{width:14px;height:14px;flex:none;margin:0;accent-color:var(--erp-primary)}
.order-status-options p,.order-status-options>button{margin:0;padding:5px 6px;font-size:12px;overflow-wrap:anywhere}
.order-date{width:264px;max-width:100%}
.order-date :deep(.finance-range-label){margin-bottom:5px;font-size:12px}
.order-date :deep(.finance-range-trigger){min-height:34px;padding:6px 12px;border-radius:6px;font-size:12px}
.order-link{padding:0;color:var(--erp-primary);box-shadow:none}
.order-link:hover:not(:disabled){text-decoration:underline}
.order-sync-meta{align-items:center;margin-bottom:0}
.order-sync-summary{display:inline-flex;align-items:center;gap:6px}
.order-sync-progress{display:flex;flex-wrap:wrap;gap:4px 16px;margin-top:4px;color:var(--erp-muted);font-size:12px}
.order-hint{color:var(--erp-muted)}
.order-hint,.order-message{margin:0 0 12px;font-size:12px}
.order-profile,.order-profile label{display:flex;align-items:center;flex-wrap:wrap;gap:8px;color:var(--erp-text-secondary);font-size:12px}
.order-profile{margin:0 0 12px}
.order-profile p,.order-profile label,.order-profile select{margin:0}
.order-profile select{width:auto;min-height:34px}
.order-message{padding:8px 12px;border-radius:8px;background:var(--erp-primary-soft);color:var(--erp-primary)}
.order-sync-error{margin:4px 0 0;color:#9a550e;font-size:12px}
.order-error{background:#fff0f2;color:#a8263a}
.order-pill{display:inline-block;padding:2px 7px;border-radius:5px;white-space:nowrap;font-size:12px;line-height:1.5;font-weight:600}
.order-pill[data-tone=neutral]{background:#edf0f5;color:#4b5a71}
.order-pill[data-tone=success]{background:#e6f5ed;color:#166640}
.order-pill[data-tone=active]{background:var(--erp-primary-soft);color:var(--erp-primary)}
.order-pill[data-tone=warning]{background:#fff1dc;color:#884b10}
.order-pill[data-tone=danger]{background:#ffe9ec;color:#a8263a}
.order-table th.number-cell,.order-table td.number-cell{text-align:right}
.order-table .order-empty{text-align:center;padding:44px 12px;color:var(--erp-muted)}
.order-id,.order-amount{font-weight:600}
.order-expanded{background:var(--erp-surface-subtle)}
.order-details{background:var(--erp-surface-subtle)}
.order-details section{margin:4px 0 10px;padding:9px 12px;border:1px solid var(--erp-border);border-radius:7px;background:var(--erp-surface,#fff)}
.order-statement-header{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:4px 16px;margin-bottom:8px}
.order-statement-header h3{margin:0;font-size:13px}
.order-statement-header h3 span,.order-statement-header>span{margin-left:6px;color:var(--erp-muted);font-size:12px;font-weight:400}
.order-import-backdrop{z-index:100}
.order-import{width:min(480px,calc(100vw - 28px));padding:0;overflow:auto}
.order-import-header{padding:18px 22px;border-bottom:1px solid var(--erp-border)}
.order-import-header p{margin:5px 0 0;color:var(--erp-muted);font-size:13px}
.order-import-form{padding:16px 22px 20px}
.order-import fieldset{min-width:0;margin:0;padding:0;border:0}
.order-import legend,.order-import-field{margin:0;color:var(--erp-text-secondary);font-size:13px;font-weight:600}
.order-import-types{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:8px}
.order-import-types label{display:flex;gap:8px;align-items:center;margin:0;padding:11px 10px;border:1px solid var(--erp-control-border);border-radius:8px;cursor:pointer}
.order-import-types label.selected{border-color:var(--erp-primary);background:var(--erp-primary-soft)}
.order-import-types input{width:auto;margin:0;accent-color:var(--erp-primary)}
.order-import-types small,.order-import-field small{color:var(--erp-muted);font-weight:400}
.order-import-types small{margin-left:4px}
.order-import-field{display:grid;gap:5px;margin-top:14px}
.order-import-field input,.order-import-field select{width:100%;min-width:0;margin:0;font-size:13px}
.order-import-field input::file-selector-button{margin-right:8px;padding:5px 9px;border:1px solid var(--erp-control-border);border-radius:5px;background:var(--erp-surface-subtle);color:var(--erp-text-secondary);font:inherit;cursor:pointer}
.order-import-form>.order-message{margin:12px 0 0}
.order-import-footer{display:flex;justify-content:flex-end;gap:8px;margin-top:18px}
.order-sync-backdrop{z-index:100}
.order-sync-dialog{
  width:min(460px,calc(100vw - 32px));max-height:calc(100dvh - 32px);padding:0;overflow:auto;
  color:var(--erp-text);background:var(--erp-surface);border:1px solid var(--erp-border);border-radius:16px;
  box-shadow:0 20px 64px rgb(var(--erp-shadow-rgb) / 22%);
}
.order-sync-header{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:22px 24px 16px;border-bottom:1px solid var(--erp-border)}
.order-sync-header h2{margin:0;font-size:21px;line-height:1.35}
.order-sync-header p{margin:5px 0 0;color:var(--erp-muted);font-size:13px;overflow-wrap:anywhere}
.order-sync-close{flex:none;width:34px;padding:0;border-color:transparent;background:var(--erp-surface-subtle);font-size:21px;line-height:1}
.order-sync-close:hover:not(:disabled){color:var(--erp-primary);background:var(--erp-primary-soft)}
.order-sync-form{padding:16px 24px 20px}
.order-sync-form fieldset{display:grid;gap:8px;min-width:0;margin:0;padding:0;border:0}
.order-sync-form legend{padding:0;margin:0 0 10px;color:var(--erp-text-secondary);font-size:13px;font-weight:600}
.order-sync-form legend small{margin-inline-start:4px;color:var(--erp-muted);font-size:12px;font-weight:400}
.order-sync-choice{
  display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:12px;margin:0;padding:10px 12px;
  border:1px solid var(--erp-control-border);border-radius:10px;cursor:pointer;
}
.order-sync-choice:hover:not(.unavailable){background:var(--erp-surface-subtle);border-color:var(--erp-primary-border)}
.order-sync-choice.selected:not(.unavailable){border-color:var(--erp-primary);background:var(--erp-primary-soft)}
.order-sync-choice:has(input:focus-visible){outline:2px solid var(--erp-primary);outline-offset:2px}
.order-sync-choice strong,.order-sync-choice small{display:block;line-height:1.5}
.order-sync-choice strong{font-size:14px}
.order-sync-choice small{margin-top:2px;color:var(--erp-muted);font-size:12px;font-weight:400}
.order-sync-choice input{width:16px;height:16px;margin:0;accent-color:var(--erp-primary)}
.order-sync-choice.unavailable,.order-sync-form fieldset:disabled .order-sync-choice{cursor:default}
.order-sync-choice.unavailable{background:var(--erp-surface-subtle);color:var(--erp-muted)}
.order-sync-form>.order-message{margin:12px 0 0}
.order-sync-footer{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}
.order-sync-footer button{min-height:38px;padding-inline:16px;font-size:13px}
@media(max-width:700px){
  .order-filters{width:100%;min-width:0}
  .order-date{width:auto;flex:1 1 170px}
}
@media(max-width:520px){
  .order-filters{display:grid;grid-template-columns:minmax(0,1fr) auto}
  .order-text-filter,.order-status-filter{grid-column:1 / -1;width:100%}
  .order-sync-header,.order-sync-form{padding-inline:16px}
}
</style>
