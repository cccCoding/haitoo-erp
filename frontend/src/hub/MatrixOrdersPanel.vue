<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref} from 'vue'
import axios from 'axios'
import FinanceDateRangePicker from '../FinanceDateRangePicker.vue'
import {dialogFocus as vDialogFocus} from '../dialog-focus'
import {financeRangePreset, validateFinanceDateRange} from '../finance'
import {label, matrixRequestError, matrixTime} from './matrix'
import './matrix-shop-detail.css'

type Amounts = {currency:string; revenue:string; settlement:string}
type Statement = {statement_number:string|null; settled_on:string; totals:Amounts[]; skus:(Amounts & {sku_number:string})[]}
type OrderRow = {
  id:number; order_number:string; created_at:string|null; order_status:string|null;
  items:{seller_sku:string;quantity:number}[]|null; totals:Amounts[]; statements:Statement[];
}
type SyncRun = {id:number; status:string; stage:string; error:string|null; saved_batches?:number; total_batches?:number}
type ReportRun = SyncRun & {orders_saved:boolean; collection_pending?:boolean}
type ShopType = 'cross_border' | 'local'
type OrderList = {
  orders:OrderRow[]; total:number; synced_at:string|null; sync:SyncRun|null;
  site:'MY'|null; shop_type:ShopType|null; environment_revision:number;
  settlement:{synced_at:string|null; covered_through:string|null; sync:SyncRun|null};
  report_sync:ReportRun|null; report_sync_supported:boolean;
}
type ImportKind = '' | 'orders' | 'settlements'
type OrderFilters = {start:string; end:string; order_number?:string; order_statuses?:string[]}

const props = defineProps<{token:string; installUuid?:string; readOnly?:boolean; environment:{id:number; name:string}}>()
const emit = defineEmits<{changed:[]; unauthorized:[]}>()
const api = axios.create({baseURL:import.meta.env.VITE_API_URL || 'http://localhost:8000'})
const endpoint = `/hub-v5/environments/${props.environment.id}`
const dateLayer = `matrix-order-date-layer-${props.environment.id}`
const auth = () => ({Authorization:`Bearer ${props.token}`, ...(props.installUuid ? {'X-Matrix-Install-UUID':props.installUuid} : {})})
const pageSizes = [20, 50, 100, 500]
const pageSize = ref(50), page = ref(1), expanded = ref<number|null>(null)
const data = ref<OrderList|null>(null), scroll = ref<HTMLElement|null>(null)
const loading = ref(false), submitting = ref(false), loadingError = ref(''), submitError = ref(''), notice = ref('')
const importing = ref(false), uploading = ref(false), importError = ref(''), importKind = ref<ImportKind>('')
const selectedSite = ref<'MY'|''>(''), selectedShopType = ref<ShopType|''>(''), savingProfile = ref(false)
const file = ref<File|null>(null), sheets = ref<string[]>([]), sheet = ref('')
const defaultRange = financeRangePreset('last30')
const start = ref(defaultRange.start), end = ref(defaultRange.end), orderNumber = ref('')
const filters = ref<OrderFilters>(defaultRange)
const selectedStatuses = ref<string[]>([]), availableStatuses = ref<string[]>([])
const statusDetails = ref<HTMLDetailsElement|null>(null)
const statusLoading = ref(false), statusError = ref('')
const statusOptions = computed(() => [...new Set([...availableStatuses.value, ...selectedStatuses.value])])
const statusLabel = computed(() => selectedStatuses.value.length > 1
  ? `已选 ${selectedStatuses.value.length} 项`
  : selectedStatuses.value[0] || '全部状态')
const dateError = computed(() => validateFinanceDateRange(start.value, end.value))
const pageCount = computed(() => Math.max(1, Math.ceil((data.value?.total || 0) / pageSize.value)))
const isActive = (run?:SyncRun|null) => run?.status === 'queued' || run?.status === 'running'
const legacyOrders = computed(() => data.value?.sync)
const legacySettlements = computed(() => data.value?.settlement.sync)
const statusRun = computed(() => data.value?.report_sync)
const anyActive = computed(() => isActive(statusRun.value) || isActive(legacyOrders.value) || isActive(legacySettlements.value))
const showLegacy = computed(() => !statusRun.value || isActive(legacyOrders.value) || isActive(legacySettlements.value))
const reportFailed = computed(() => ['failed','partial_success','awaiting_attention'].includes(statusRun.value?.status || ''))
const profileReady = computed(() => !!(data.value?.site && data.value.shop_type))
const canSaveProfile = computed(() => !!(data.value && (data.value.site || selectedSite.value) && (data.value.shop_type || selectedShopType.value)))
const importConfig = computed(() => importKind.value === 'orders'
  ? {ext:'.csv', format:'CSV', max:64, source:'管理订单'}
  : {ext:'.xlsx', format:'XLSX', max:20, source:data.value?.shop_type === 'local' ? '财务 → 交易 → 已结算' : '财务 → 结算单'})
let disposed = false, request = 0, syncKey = ''
let timer:ReturnType<typeof setInterval> | undefined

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
  if (!quiet) loading.value = true
  try {
    const response = await api.get<OrderList>(`${endpoint}/orders`, {headers:auth(), paramsSerializer:{indexes:null}, params:{
      page:page.value, page_size:pageSize.value, ...filters.value,
    }})
    if (disposed || id !== request) return
    const wasActive = anyActive.value
    data.value = response.data
    loadingError.value = ''
    if (wasActive && !anyActive.value) emit('changed')
  } catch (cause) {
    if (!disposed && id === request && (!quiet || !data.value)) loadingError.value = failure(cause)
  } finally {
    if (id === request) loading.value = false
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
  filters.value = {
    start:start.value, end:end.value, order_number:orderNumber.value.trim() || undefined,
    order_statuses:[...selectedStatuses.value],
  }
  closeStatusFilter()
  changePage(1)
}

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

async function synchronize() {
  if (props.readOnly || !profileReady.value || submitting.value || anyActive.value || !data.value?.report_sync_supported) return
  submitting.value = true
  submitError.value = notice.value = ''
  syncKey ||= crypto.randomUUID()
  try {
    const response = await api.post<{run_id:number}>(`${endpoint}/orders/sync-all`, {}, {headers:{...auth(), 'Idempotency-Key':syncKey}})
    if (disposed) return
    syncKey = ''
    if (data.value) data.value.report_sync = {id:response.data.run_id, status:'queued', stage:'queued', error:null, orders_saved:false}
    emit('changed')
    await load(true)
  } catch (cause) {
    if (!disposed) {
      if (axios.isAxiosError(cause) && cause.response) syncKey = ''
      submitError.value = failure(cause)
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
    if (!loading.value && !submitting.value && !uploading.value && !savingProfile.value && (anyActive.value || !data.value?.report_sync_supported || syncKey)) void load(true)
  }, 5000)
})
onUnmounted(() => {
  disposed = true
  document.removeEventListener('pointerdown', closeStatusFilterOutside)
  if (timer) clearInterval(timer)
})
</script>

<template>
  <div :inert="importing">
    <div v-if="statusRun || legacyOrders || legacySettlements || data?.synced_at || data?.settlement.covered_through" class="order-status" role="status">
      <div class="mx-shop-meta order-sync-meta">
        <span v-if="statusRun" class="order-sync-summary">
          <span class="order-pill" :data-tone="tone(statusRun.status)">{{statusRun.status === 'succeeded' ? '同步成功' : label(statusRun.status)}}</span>
          #{{statusRun.id}}
        </span>
        <template v-if="showLegacy">
          <span v-if="legacyOrders" class="order-sync-summary">订单 #{{legacyOrders.id}} <span class="order-pill" :data-tone="tone(legacyOrders.status)">{{label(legacyOrders.status)}}</span></span>
          <span v-if="legacySettlements" class="order-sync-summary">结算单 #{{legacySettlements.id}} <span class="order-pill" :data-tone="tone(legacySettlements.status)">{{label(legacySettlements.status)}}</span>
            <span v-if="legacySettlements.total_batches && legacySettlements.status !== 'succeeded'">已保存 {{legacySettlements.saved_batches}} / {{legacySettlements.total_batches}} 批</span>
          </span>
        </template>
        <span v-if="data?.synced_at">订单同步于 {{matrixTime(data.synced_at)}}</span>
        <span v-if="data?.settlement.covered_through">结算覆盖至 {{data.settlement.covered_through}}</span>
      </div>
      <div v-if="statusRun && statusRun.status !== 'succeeded'" class="order-sync-progress">
        <span v-if="statusRun.collection_pending">店铺采集完成后同步订单和结算单</span>
        <template v-else>
          <span>订单 {{statusRun.orders_saved ? '已保存' : statusRun.status === 'queued' ? '待处理' : statusRun.status === 'running' ? '正在同步' : '未完成'}}</span>
          <span>结算单 {{statusRun.total_batches ? `已保存 ${statusRun.saved_batches} / ${statusRun.total_batches} 批` : statusRun.orders_saved ? statusRun.status === 'running' ? '正在同步' : '未完成' : '待处理'}}</span>
        </template>
        <span v-if="statusRun.status === 'running' && statusRun.stage !== statusRun.status">{{label(statusRun.stage)}}</span>
      </div>
      <p v-if="reportFailed && statusRun?.error" class="order-sync-error">{{statusRun.error}}</p>
      <p v-if="showLegacy && (legacyOrders?.error || legacySettlements?.error)" class="order-sync-error">{{[legacyOrders?.error,legacySettlements?.error].filter(Boolean).join('。')}}</p>
    </div>
    <div :id="dateLayer"></div>
    <div class="mx-shop-toolbar order-toolbar">
      <form class="order-filters" aria-label="订单筛选" @submit.prevent="applyFilters">
        <label class="order-number-filter">
          <span>订单 ID</span>
          <input v-model="orderNumber" type="search" placeholder="请输入订单 ID" maxlength="120" autocomplete="off">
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
        <div class="order-date">
          <FinanceDateRangePicker v-model:start="start" v-model:end="end" :clearable="false" :teleport-to="'#'+dateLayer"/>
        </div>
        <button type="submit" class="mx-shop-button" :disabled="loading || !!dateError">查询</button>
      </form>
      <div v-if="!readOnly" class="order-actions">
        <button type="button" class="mx-shop-button" :disabled="!profileReady" aria-haspopup="dialog" @click="openImport">导入</button>
        <button type="button" class="primary mx-shop-button" :disabled="!profileReady || submitting || anyActive || !data?.report_sync_supported" @click="synchronize">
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
    <p v-else-if="data && !readOnly && !data.report_sync_supported" class="order-hint">请更新或重启连接器以使用订单和结算单同步。</p>
    <p v-else-if="data && !readOnly && !data.settlement.covered_through && !anyActive" class="order-hint">首次同步结算单时覆盖最近 90 天（含当天），更早的数据可通过「导入」补录。</p>

    <p v-if="loadingError" class="order-message order-error" role="alert">{{loadingError}} <button type="button" class="order-link" :disabled="loading" @click="load()">重试</button></p>
    <p v-if="submitError" class="order-message order-error" role="alert">{{submitError}}</p>
    <p v-if="notice" class="order-message" role="status">{{notice}}</p>

    <div ref="scroll" class="mx-shop-table order-table" :aria-busy="loading">
      <table>
        <thead><tr><th scope="col">订单 ID</th><th scope="col">创建时间</th><th scope="col">卖家 SKU</th><th scope="col" class="number-cell">数量</th><th scope="col">订单状态</th><th scope="col" class="number-cell">结算金额</th><th scope="col">操作</th></tr></thead>
        <tbody>
          <tr v-if="!data?.orders.length"><td colspan="7" class="order-empty">
            <span v-if="loading" role="status">正在读取订单…</span>
            <span v-else-if="!loadingError">{{filters.order_statuses?.length ? '未找到符合条件的订单' : filters.order_number ? '所选日期范围内未找到该订单' : '所选日期范围内暂无订单'}}</span>
          </td></tr>
          <template v-for="order in data?.orders" :key="order.id">
            <tr :class="{'order-expanded':expanded === order.id}">
              <td class="order-id">{{order.order_number}}</td><td>{{order.created_at ? matrixTime(order.created_at) : '—'}}</td>
              <td><div v-for="sku in order.items" :key="sku.seller_sku">{{sku.seller_sku || '—'}}</div><span v-if="!order.items">—</span></td>
              <td class="number-cell"><div v-for="sku in order.items" :key="sku.seller_sku">{{sku.quantity}}</div><span v-if="!order.items">—</span></td>
              <td><span v-if="order.order_status" class="order-pill" :data-tone="orderTone(order.order_status)">{{order.order_status}}</span><span v-else>—</span></td>
              <td class="number-cell order-amount"><div v-for="total in order.totals" :key="total.currency">{{total.currency}} {{amount(total.settlement)}}</div><span v-if="!order.totals.length">—</span></td>
              <td><button v-if="order.statements.length" class="order-link" type="button" :aria-expanded="expanded === order.id" :aria-label="`${expanded === order.id ? '收起' : '展开'}订单 ${order.order_number} 的结算明细`" @click="expanded = expanded === order.id ? null : order.id">{{expanded === order.id ? '收起' : '结算明细'}}</button><span v-else>—</span></td>
            </tr>
            <tr v-if="expanded === order.id">
              <td colspan="7" class="order-details">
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
  </div>
  <Teleport to="body">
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
.order-status{margin-bottom:14px}
.order-toolbar{align-items:flex-end}
.order-filters,.order-actions{display:flex;align-items:flex-end;gap:8px;flex-wrap:wrap}
.order-number-filter{display:grid;gap:5px;width:184px;max-width:100%;margin:0;color:var(--erp-text-secondary);font-size:12px}
.order-number-filter input{width:100%;min-width:0;height:34px;margin:0;padding:6px 12px;border:1px solid #dfe3ef;border-radius:6px;background:var(--erp-surface);color:var(--erp-text);font:inherit}
.order-number-filter input:focus-visible{outline:2px solid var(--erp-primary);outline-offset:1px}
.order-status-filter{display:grid;gap:5px;width:164px;max-width:100%;min-width:0;color:var(--erp-text-secondary);font-size:12px}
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
@media(max-width:700px){
  .order-filters{width:100%;min-width:0}
  .order-date{width:auto;flex:1 1 170px}
  .order-actions{margin-left:auto}
}
@media(max-width:520px){
  .order-filters{display:grid;grid-template-columns:minmax(0,1fr) auto}
  .order-number-filter,.order-status-filter{grid-column:1 / -1}
}
</style>
