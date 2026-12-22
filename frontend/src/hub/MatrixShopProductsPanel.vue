<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import {analysisPeriodLabel, display, gmvScope, gmvText, label, matrixRequestError, snapshotTime, percent, productShare, viewPeriod} from './matrix'
import './matrix-shop-detail.css'

type Sku = {external_id?:string; seller_sku?:string; stock?:number; price?:string; sale_price?:string}
type Product = {
  external_id:string; name:string; historical_order_count?:number|null; views?:number; views_reason?:string;
  impressions?:number; clicks?:number; traffic_reason?:string; gmv?:number;
  sales_count?:number; skus?:Sku[];
}
type ProductSnapshot = {
  id:number; observed_at?:string|null; committed_at?:string|null; section_observed_at?:{products?:string|null};
  currency:string; collection_kind:string; active:number; zero_views?:number|null;
  impressions?:number|null; clicks?:number|null;
  ctr?:number|null; sell_through_rate?:number|null; gmv?:number|string|null; gmv_scope?:string|null;
  window_start?:string|null; window_end?:string|null;
}
type ProductList = {snapshot:ProductSnapshot|null; products:Product[]; total:number}
type ProductSync = {id:number; status:string; stage:string; error:string|null; snapshot_committed:boolean}

const props = defineProps<{api:AxiosInstance; token:string; environmentId:number; active:boolean; ordersRevision:number; readOnly?:boolean; syncEnabled:boolean}>()
const emit = defineEmits<{unauthorized:[]; 'open-run':[id:number]}>()
const data = ref<ProductList|null>(null), loading = ref(false), error = ref('')
const productTime = computed(() => snapshotTime(data.value?.snapshot?.active,data.value?.snapshot,'products'))
const sync = ref<ProductSync|null>(null), submitting = ref(false), syncError = ref('')
const syncing = computed(() => sync.value?.status === 'queued' || sync.value?.status === 'running')
const canSync = computed(() => props.syncEnabled && !submitting.value && !syncing.value && sync.value?.status !== 'awaiting_attention')
const syncMessage = computed(() => {
  const run = sync.value
  if (!run || submitting.value) return ''
  if (run.status === 'queued') return '商品同步已排队'
  if (run.stage === 'waiting_verification' && run.status === 'running') return '请在 HubStudio 中完成安全验证，同步将自动继续'
  if (run.stage === 'waiting_login' && run.status === 'running') return '请在 HubStudio 中登录店铺，同步将自动继续'
  if (run.status === 'running') return `正在同步商品 · ${label(run.stage)}`
  if (run.status === 'succeeded') return '商品和商品分析数据已同步'
  return `商品同步${label(run.status)}${run.error ? `：${run.error}` : ''}`
})
const sortOptions = [
  ['sales_count', '归因成交件数'], ['historical_order_count', '历史订单数'], ['gmv', 'GMV'], ['views', '浏览次数'],
  ['impressions', '曝光'], ['clicks', '点击'], ['ctr', '点击率'],
] as const
type ProductFilters = {q:string; sort_by:(typeof sortOptions)[number][0]; sort_order:'desc'|'asc'}
const filters = ref<ProductFilters>({q:'', sort_by:'sales_count', sort_order:'desc'})
const draftFilters = ref({...filters.value})
const page = ref(1), pageSize = ref(50)
const expandedSkus = ref<Record<string, boolean>>({})
const pages = computed(() => Math.max(1, Math.ceil((data.value?.total ?? 0) / pageSize.value)))
const metrics = computed(() => {
  const snapshot = data.value?.snapshot
  if (!snapshot) return []
  const period = analysisPeriodLabel([snapshot])
  return [
    {
      label:'零浏览占比', value:percent(productShare(snapshot.zero_views,snapshot.active),1), detail:viewPeriod,
      counts:snapshot.zero_views == null ? '' : `${display(snapshot.zero_views)} 件`,
    },
    {
      label:'点击率', value:percent(snapshot.ctr), detail:period,
      counts:snapshot.impressions == null && snapshot.clicks == null
        ? '' : `曝光 ${display(snapshot.impressions)} · 点击 ${display(snapshot.clicks)}`,
    },
    {label:'动销率', value:percent(snapshot.sell_through_rate), detail:period},
    {label:'GMV', value:gmvText(snapshot), detail:period, title:gmvScope(snapshot)},
  ]
})
const lifetime = new AbortController()
const productPath = `/hub-v5/environments/${props.environmentId}/products`
const auth = () => ({Authorization:`Bearer ${props.token}`})
let listRequest:AbortController|undefined
let syncTimer:ReturnType<typeof setInterval>|undefined
let polling = false, syncGeneration = 0
let syncKey:string|undefined

function requestError(cause:unknown) {
  if (lifetime.signal.aborted || axios.isCancel(cause)) return ''
  if (axios.isAxiosError(cause) && cause.response?.status === 401) emit('unauthorized')
  return matrixRequestError(cause)
}

async function load() {
  listRequest?.abort()
  const request = listRequest = new AbortController()
  loading.value = true
  error.value = ''
  try {
    const response = await props.api.get<ProductList>(productPath, {
      headers:auth(), params:{page:page.value, page_size:pageSize.value, ...filters.value},
      signal:request.signal,
    })
    if (request.signal.aborted) return
    data.value = response.data
    expandedSkus.value = {}
  } catch (cause) {
    if (!request.signal.aborted) error.value = requestError(cause)
  } finally {
    if (listRequest === request) loading.value = false
  }
}

function updateSync(run:ProductSync|null) {
  const previous = sync.value
  sync.value = run
  if (run && previous?.id !== run.id) {
    syncError.value = ''
    syncKey = undefined
  }
  if (run?.snapshot_committed && (previous?.id !== run.id || !previous.snapshot_committed)) changePage(1)
}

async function pollSync() {
  if (props.readOnly || polling || submitting.value || (!props.active && !syncing.value)) return
  polling = true
  const generation = syncGeneration
  try {
    const {data} = await props.api.get<ProductSync|null>(`${productPath}/sync`, {headers:auth(), signal:lifetime.signal})
    if (!lifetime.signal.aborted && generation === syncGeneration) updateSync(data)
  } catch (cause) {
    if (generation === syncGeneration) requestError(cause)
  } finally {
    polling = false
  }
}

async function synchronize() {
  if (props.readOnly || !canSync.value) return
  submitting.value = true
  syncError.value = ''
  ++syncGeneration
  try {
    syncKey ??= crypto.randomUUID()
    const {data} = await props.api.post<ProductSync>(`${productPath}/sync`, {}, {
      headers:{...auth(), 'Idempotency-Key':syncKey}, signal:lifetime.signal,
    })
    syncKey = undefined
    if (!lifetime.signal.aborted) updateSync(data)
  } catch (cause) {
    syncError.value = requestError(cause)
  } finally {
    submitting.value = false
  }
}

function changePage(next:number) {
  page.value = next
  void load()
}

function search() {
  if (loading.value) return
  filters.value = {...draftFilters.value}
  changePage(1)
}

onMounted(() => {
  void load()
  void pollSync()
  syncTimer = setInterval(pollSync, 5000)
})
watch([() => props.active, () => props.ordersRevision], ([active]) => { if (active) void load() })
onUnmounted(() => {
  clearInterval(syncTimer)
  listRequest?.abort()
  lifetime.abort()
})
</script>

<template>
  <div :aria-busy="loading">
    <div v-if="data?.snapshot || !readOnly" class="mx-shop-topbar">
      <div v-if="data?.snapshot || syncError || syncMessage" class="mx-product-status">
        <p v-if="data?.snapshot" class="mx-shop-meta">
          <span>快照 #{{data.snapshot.id}}</span>
          <span v-if="productTime" :title="productTime.title">{{productTime.source==='采集时间'?'商品采集于':productTime.source}} {{productTime.full}}<template v-if="productTime.tone">（数据超过24小时）</template></span>
          <span>浏览次数取平台商品管理页近28天数据。其他分析数据取平台商品数据分析近30天数据。</span>
        </p>
        <p v-if="syncError" class="mx-product-sync-status" role="alert">{{syncError}}</p>
        <div v-else-if="syncMessage" class="mx-product-sync-status">
          <span role="status">{{syncMessage}}</span>
          <button v-if="sync" class="mx-shop-button" type="button" @click="emit('open-run', sync.id)">查看运行</button>
        </div>
      </div>
      <button v-if="!readOnly" class="mx-shop-button primary mx-product-sync" type="button"
        :disabled="!canSync" title="同步当前店铺的商品和商品分析数据"
        @click="synchronize">{{submitting || syncing ? '同步中…' : '同步'}}</button>
    </div>
    <dl v-if="metrics.length" class="mx-shop-metrics" aria-label="商品经营指标">
      <div v-for="metric in metrics" :key="metric.label" :title="metric.title">
        <dt>{{metric.label}} <small v-if="metric.detail">{{metric.detail}}</small></dt>
        <dd>
          <span>{{metric.value}}</span>
          <small v-if="metric.counts" class="mx-metric-counts">{{metric.counts}}</small>
        </dd>
      </div>
    </dl>
    <form v-if="data?.snapshot" class="mx-product-search" @submit.prevent="search">
      <input v-model="draftFilters.q" type="search" placeholder="商品名 / 商品ID" aria-label="搜索商品"/>
      <div class="mx-product-sort">
        <select v-model="draftFilters.sort_by" aria-label="排序字段" :disabled="loading">
          <option v-for="[value, label] in sortOptions" :key="value" :value="value">{{label}}</option>
        </select>
        <select v-model="draftFilters.sort_order" aria-label="排序方向" :disabled="loading">
          <option value="desc">倒序</option>
          <option value="asc">顺序</option>
        </select>
        <button class="mx-shop-button" type="submit" :disabled="loading">搜索</button>
      </div>
    </form>
    <div v-if="error" class="mx-shop-empty" role="alert">{{error}} <button class="mx-shop-button" type="button" @click="load">重试</button></div>
    <p v-else-if="loading && !data" class="mx-shop-empty" role="status">正在读取商品…</p>
    <p v-else-if="data && !data.snapshot" class="mx-shop-empty">尚未采集商品数据</p>
    <template v-else-if="data?.snapshot">
      <div class="mx-shop-table mx-product-table">
        <table>
          <thead><tr><th>商品ID</th><th>名称</th><th title="按当前商品快照的 SKU ID 匹配本环境已同步或导入的订单，按订单 ID 去重。缺少 SKU ID 的明细无法匹配。">历史订单数</th><th>浏览次数</th><th>曝光</th><th>点击</th><th>点击率</th><th>GMV</th><th>归因成交件数</th><th>SKU 明细</th></tr></thead>
          <tbody>
            <tr v-if="!data.products.length"><td colspan="10" class="mx-shop-empty">{{loading?'正在读取商品…':'暂无符合条件的商品'}}</td></tr>
            <tr v-for="p in data.products" :key="p.external_id">
              <td>{{p.external_id}}</td>
              <td class="mx-product-name"><span :title="p.name">{{p.name}}</span></td>
              <td>{{display(p.historical_order_count)}}</td>
              <td :title="p.views_reason">{{display(p.views)}}</td>
              <td :title="p.traffic_reason">{{display(p.impressions)}}<small v-if="p.traffic_reason">{{p.traffic_reason==='商品分析分页未匹配到该商品'?'分析列表未覆盖':'平台无分析记录'}}</small></td>
              <td :title="p.traffic_reason">{{display(p.clicks)}}</td>
              <td>{{percent(p.impressions && p.impressions > 0 && p.clicks != null ? p.clicks / p.impressions : null)}}</td>
              <td :title="p.traffic_reason">{{display(p.gmv)}} {{p.gmv!=null?data.snapshot.currency:''}}</td>
              <td>{{display(p.sales_count)}}</td>
              <td>
                <details v-if="p.skus?.length" :open="expandedSkus[p.external_id] || false" @toggle="expandedSkus[p.external_id]=($event.target as HTMLDetailsElement).open">
                  <summary>查看 {{p.skus.length}} 条 SKU</summary>
                  <table v-if="expandedSkus[p.external_id]" class="mx-sku-details">
                    <thead><tr><th>SKU ID</th><th>商家SKU</th><th>库存</th><th>原价（MYR）</th><th>促销价（MYR）</th></tr></thead>
                    <tbody><tr v-for="(sku,i) in p.skus" :key="i"><td>{{sku.external_id||'—'}}</td><td>{{sku.seller_sku||'—'}}</td><td>{{display(sku.stock)}}</td><td>{{sku.price}}</td><td>{{sku.sale_price||'—'}}</td></tr></tbody>
                  </table>
                </details>
                <span v-else>—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <footer class="mx-shop-pagination" aria-label="商品分页">
        <span>共 {{data.total}} 个商品<template v-if="['product_management','product_analysis'].includes(data.snapshot.collection_kind)"> · 在售 {{display(data.snapshot.active)}} 个商品</template></span>
        <label>每页 <select v-model.number="pageSize" :disabled="loading" @change="changePage(1)"><option :value="25">25</option><option :value="50">50</option><option :value="100">100</option></select></label>
        <button class="mx-shop-button" type="button" :disabled="loading||page<=1" @click="changePage(page-1)">上一页</button>
        <span>第 {{page}} / {{pages}} 页</span>
        <button class="mx-shop-button" type="button" :disabled="loading||page>=pages" @click="changePage(page+1)">下一页</button>
      </footer>
    </template>
  </div>
</template>

<style scoped>
.mx-shop-metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin:0 0 14px}
.mx-shop-metrics>div{min-width:0;padding:8px 12px;border:1px solid var(--erp-border);border-radius:6px;background:var(--erp-surface-subtle)}
.mx-shop-metrics dt{color:var(--erp-muted);font-size:12px}
.mx-shop-metrics small{font-size:10px}
.mx-shop-metrics dd{display:flex;align-items:baseline;flex-wrap:wrap;gap:2px 12px;margin:4px 0 0;font-size:14px;font-weight:600;overflow-wrap:anywhere}
.mx-shop-metrics .mx-metric-counts{color:var(--erp-muted);font-size:11px;font-weight:400}
@media(max-width:700px){
  .mx-shop-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}
}
.mx-product-status{min-width:0;overflow-wrap:anywhere}
.mx-product-status .mx-shop-meta{align-items:center;margin:0}
.mx-product-sync{flex:none;margin-inline-start:auto}
.mx-product-search{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:0 0 16px}
.mx-product-sync-status{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:4px 0 0;color:var(--erp-muted);font-size:12px}
.mx-product-sync-status[role="alert"]{color:#a8263a}
.mx-product-sort{display:flex;align-items:center;flex-wrap:wrap;gap:8px;min-width:0}
.mx-product-search select,.mx-product-search input{width:auto;min-width:0;max-width:100%;height:34px;min-height:34px;margin:0;padding:6px 10px;border:1px solid var(--erp-control-border);border-radius:6px;background-color:var(--erp-surface);color:var(--erp-text);font-size:12px}
.mx-product-search input{flex:0 1 260px}
.mx-product-sort select{padding-inline-end:22px}
.mx-product-table .mx-product-name{min-width:160px;max-width:300px;white-space:normal;overflow-wrap:anywhere}
.mx-product-name>span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden}
.mx-product-table td small{display:block;margin-top:4px;color:var(--erp-muted)}
.mx-sku-details{margin-top:10px}
.mx-product-table summary{cursor:pointer;color:var(--erp-primary)}
</style>
