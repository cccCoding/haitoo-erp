<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import {analysisPeriodLabel, productAnalysisHeading, display, gmvScope, gmvText, label, matrixRequestError, snapshotTime, percent, productShare} from './matrix'
import {dialogFocus as vDialogFocus} from '../dialog-focus'
import './matrix-shop-detail.css'

type Sku = {external_id?:string; seller_sku?:string; stock?:number; price?:string; sale_price?:string}
type Product = {
  external_id:string; name:string; historical_order_count?:number|null;
  impressions?:number; clicks?:number; traffic_reason?:string; gmv?:number;
  sales_count?:number; skus?:Sku[];
}
type ProductSnapshot = {
  id:number; observed_at?:string|null; committed_at?:string|null; section_observed_at?:{products?:string|null;analysis?:string|null};
  currency:string; collection_kind:string; active:number|null; sku_count?:number|null; sales_covered?:number; traffic_covered:number; zero_impressions?:number|null;
  impressions?:number|null; clicks?:number|null;
  ctr?:number|null; sell_through_rate?:number|null; gmv?:number|string|null; gmv_scope?:string|null;
  window_start?:string|null; window_end?:string|null;
}
type ProductList = {snapshot:ProductSnapshot|null; products:Product[]; total:number}
type ProductSync = {id:number; status:string; stage:string; error:string|null; snapshot_committed:boolean}

const props = defineProps<{api:AxiosInstance; token:string; environmentId:number; shopName:string; active:boolean; ordersRevision:number; readOnly?:boolean; syncEnabled:boolean}>()
const emit = defineEmits<{unauthorized:[]; 'open-run':[id:number]}>()
const data = ref<ProductList|null>(null), loading = ref(false), error = ref('')
const productTime = computed(() => snapshotTime(data.value?.snapshot?.active,data.value?.snapshot,'products'))
const analysisTime = computed(() => snapshotTime(data.value?.snapshot?.window_end,data.value?.snapshot,'analysis'))
const syncDialog = ref(false)
const syncOptions = [
  {key:'product_list', title:'商品列表', description:'更新在售商品、SKU、库存和价格'},
  {key:'analysis', title:'商品分析', description:'更新近30天的曝光、点击、GMV 和归因成交件数'},
] as const
const selected = ref({product_list:true, analysis:true})
const scope = computed(() => selected.value.product_list
  ? (selected.value.analysis ? 'both' : 'product_list')
  : (selected.value.analysis ? 'analysis' : null))
watch(scope,()=>{syncKey=undefined;syncError.value=''})
watch(()=>props.active,active=>{if(!active) syncDialog.value=false})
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
  if (run.status === 'succeeded') return '已同步所选商品数据'
  return `商品同步${label(run.status)}${run.error ? `：${run.error}` : ''}`
})
const sortOptions = [
  ['sales_count', '归因成交件数'], ['historical_order_count', '历史订单数'], ['gmv', 'GMV'],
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
  const period = snapshot.window_end ? analysisPeriodLabel([snapshot]) : '未采集分析'
  return [
    {label:'在售商品', value:display(snapshot.active), counts:snapshot.sku_count==null?'':`共 ${display(snapshot.sku_count)} 个 SKU`},
    {
      label:'零曝光占比', value:percent(productShare(snapshot.zero_impressions,snapshot.traffic_covered)), detail:period,
      counts:snapshot.window_end && snapshot.active!=null && snapshot.active>0 ? `零曝光 ${display(snapshot.zero_impressions)} 款 · 覆盖率 ${percent(productShare(snapshot.traffic_covered,snapshot.active),1)}` : '',
      title:`零曝光商品数 ÷ 有分析记录的在售商品数。分析覆盖 ${display(snapshot.traffic_covered)}/${display(snapshot.active)}，未匹配商品不参与计算。`,
    },
    {
      label:'点击率', value:percent(snapshot.ctr), detail:period,
      counts:snapshot.impressions == null && snapshot.clicks == null
        ? '' : `曝光 ${display(snapshot.impressions)} · 点击 ${display(snapshot.clicks)}`,
    },
    {label:'动销率', value:percent(snapshot.sell_through_rate), detail:period,
      counts:snapshot.sales_covered && snapshot.sell_through_rate!=null ? `有成交 ${display(Math.round(snapshot.sell_through_rate*snapshot.sales_covered))} 款` : ''},
    {label:'GMV', value:gmvText(snapshot), detail:period, counts:gmvScope(snapshot)},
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
  if (run?.snapshot_committed && (previous?.id !== run.id || !previous.snapshot_committed || previous.status !== run.status)) changePage(1)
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

function openSync() {
  if (!data.value || loading.value) return
  selected.value = {product_list:data.value.snapshot === null, analysis:true}
  syncError.value = ''
  syncDialog.value = true
}

function closeSync() {
  if (submitting.value) return
  syncDialog.value = false
  syncError.value = ''
}

async function synchronize() {
  if (props.readOnly || !canSync.value || !scope.value) return
  submitting.value = true
  syncError.value = ''
  ++syncGeneration
  try {
    syncKey ??= crypto.randomUUID()
    const {data} = await props.api.post<ProductSync>(`${productPath}/sync`, {scope:scope.value}, {
      headers:{...auth(), 'Idempotency-Key':syncKey}, signal:lifetime.signal,
    })
    syncKey = undefined
    syncDialog.value = false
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
  <div :aria-busy="loading" :inert="syncDialog">
    <div v-if="data?.snapshot || !readOnly" class="mx-shop-topbar">
      <div v-if="data?.snapshot || syncError || syncMessage" class="mx-product-status">
        <p v-if="data?.snapshot" class="mx-shop-meta">
          <span>快照 #{{data.snapshot.id}}</span>
          <span :title="productTime?.title">商品列表 {{productTime?.full ?? '未采集'}}{{productTime?.tone?'（超过24小时）':''}}</span>
          <span :title="analysisTime?.title">商品分析 {{analysisTime?.full ?? '未采集'}}{{analysisTime?.tone?'（超过24小时）':''}}</span>
        </p>
        <p v-if="syncError && !syncDialog" class="mx-product-sync-status" role="alert">{{syncError}}</p>
        <div v-else-if="syncMessage" class="mx-product-sync-status">
          <span role="status">{{syncMessage}}</span>
          <button v-if="sync" class="mx-shop-button" type="button" @click="emit('open-run', sync.id)">查看运行</button>
        </div>
      </div>
      <div v-if="!readOnly" class="mx-product-sync">
        <button class="mx-shop-button primary" type="button" :disabled="!canSync || loading || !data" aria-haspopup="dialog"
          @click="openSync">{{submitting || syncing ? '同步中…' : '同步'}}</button>
      </div>
    </div>
    <Teleport to="body">
    <div v-if="syncDialog && !readOnly" class="modal-backdrop shop-sync-backdrop" @click.self="closeSync">
      <section v-dialog-focus="{close:closeSync,busy:submitting}" class="modal-card shop-sync-dialog"
        role="dialog" aria-modal="true" aria-labelledby="product-sync-title" aria-describedby="product-sync-shop">
        <header class="shop-sync-header">
          <div>
            <h2 id="product-sync-title">同步商品数据</h2>
            <p id="product-sync-shop">{{shopName}}</p>
          </div>
          <button type="button" class="mx-shop-button shop-sync-close" aria-label="关闭同步弹窗" :disabled="submitting" @click="closeSync">×</button>
        </header>
        <form class="shop-sync-form" @submit.prevent="synchronize">
          <fieldset :disabled="!canSync">
            <legend>选择同步范围 <small>可多选</small></legend>
            <label v-for="option in syncOptions" :key="option.key" class="shop-sync-choice" :class="{selected:selected[option.key]}">
              <span><strong>{{option.title}}</strong><small>{{option.description}}</small></span>
              <input type="checkbox" v-model="selected[option.key]" :aria-label="option.title">
            </label>
          </fieldset>
          <p v-if="syncError" class="mx-product-sync-status" role="alert">{{syncError}}</p>
          <p v-else-if="!scope || syncing" class="mx-product-sync-status" role="status">{{syncing?'当前店铺正在同步，请等待完成。':'请至少选择一项。'}}</p>
          <footer class="shop-sync-footer">
            <button type="button" class="mx-shop-button" :disabled="submitting" @click="closeSync">取消</button>
            <button type="submit" class="mx-shop-button primary" :disabled="!canSync || !scope">{{submitting?'提交中…':'确认同步'}}</button>
          </footer>
        </form>
      </section>
    </div>
    </Teleport>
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
          <colgroup span="3"></colgroup>
          <colgroup span="5"></colgroup>
          <colgroup span="1"></colgroup>
          <thead>
            <tr>
              <th scope="col" rowspan="2">商品ID</th>
              <th scope="col" rowspan="2">名称</th>
              <th scope="col" rowspan="2" title="按当前商品快照的 SKU ID 匹配本环境已同步或导入的订单，按订单 ID 去重。缺少 SKU ID 的明细无法匹配。">历史订单数</th>
              <th scope="colgroup" colspan="5" class="mx-analysis-group">{{productAnalysisHeading(data.snapshot)}}</th>
              <th scope="col" rowspan="2">SKU 明细</th>
            </tr>
            <tr>
              <th scope="col">曝光</th>
              <th scope="col">点击</th>
              <th scope="col">点击率</th>
              <th scope="col">GMV</th>
              <th scope="col">归因成交件数</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!data.products.length"><td colspan="9" class="mx-shop-empty">{{loading?'正在读取商品…':data.snapshot.active==null?'分析已保存，采集商品列表后可查看在售商品明细':'暂无符合条件的商品'}}</td></tr>
            <tr v-for="p in data.products" :key="p.external_id">
              <td>{{p.external_id}}</td>
              <td class="mx-product-name"><span :title="p.name">{{p.name}}</span></td>
              <td>{{display(p.historical_order_count)}}</td>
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

<style scoped src="./matrix-shop-sync.css"></style>
<style scoped>
.mx-shop-metrics{display:grid;grid-template-columns: .85fr 1.25fr 1.15fr .9fr 1fr;margin:0 0 16px;border:1px solid var(--erp-border);border-radius:10px;background:var(--erp-surface);font-variant-numeric:tabular-nums}
.mx-shop-metrics>div{min-width:0;padding:0 18px;margin:16px 0}
.mx-shop-metrics>div+div{border-left:1px solid var(--erp-border)}
.mx-shop-metrics dt{display:flex;align-items:baseline;gap:8px;color:var(--erp-text-secondary);font-size:13px;font-weight:500}
.mx-shop-metrics small{color:var(--erp-muted);font-size:11px;font-weight:400}
.mx-shop-metrics dd{display:grid;gap:6px;margin:7px 0 0;color:var(--erp-text);font-size:21px;line-height:1.25;font-weight:600;overflow-wrap:anywhere}
.mx-shop-metrics .mx-metric-counts{font-size:12px;line-height:1.5}
@media(max-width:1100px){
  .mx-shop-metrics>div{padding:0 12px}
  .mx-shop-metrics dd{font-size:18px}
}
@media(max-width:850px){
  .mx-shop-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}
  .mx-shop-metrics>div:nth-child(odd){border-left:none}
  .mx-shop-metrics>div:last-child{grid-column:1/-1}
  .mx-shop-topbar{flex-wrap:wrap}
}
.mx-product-status{min-width:0;overflow-wrap:anywhere}
.mx-product-status .mx-shop-meta{align-items:center;margin:0}
.mx-product-sync{display:flex;align-items:center;gap:8px;flex:none;margin-inline-start:auto}
.mx-product-search{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:0 0 16px}
.mx-product-sync-status{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:4px 0 0;color:var(--erp-muted);font-size:12px}
.mx-product-sync-status[role="alert"]{color:#a8263a}
.mx-product-sort{display:flex;align-items:center;flex-wrap:wrap;gap:8px;min-width:0}
.mx-product-search select,.mx-product-search input{width:auto;min-width:0;max-width:100%;height:34px;min-height:34px;margin:0;padding:6px 10px;border:1px solid var(--erp-control-border);border-radius:6px;background-color:var(--erp-surface);color:var(--erp-text);font-size:12px}
.mx-product-search input{flex:0 1 260px}
.mx-product-sort select{padding-inline-end:22px}
/* 两行表头一起吸顶，避免各列滚动时相互遮挡。 */
.mx-product-table>table>thead{position:sticky;top:0;z-index:1}
.mx-product-table>table>thead th{position:static;padding-block:6px}
.mx-product-table>table>thead .mx-analysis-group{text-align:center;color:var(--erp-text-secondary);background:var(--erp-surface-subtle)}
.mx-product-table .mx-product-name{min-width:160px;max-width:300px;white-space:normal;overflow-wrap:anywhere}
.mx-product-name>span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden}
.mx-product-table td small{display:block;margin-top:4px;color:var(--erp-muted)}
.mx-sku-details{margin-top:10px}
.mx-product-table summary{cursor:pointer;color:var(--erp-primary)}
</style>
