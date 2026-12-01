<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import {display, matrixRequestError, matrixTime, percent} from './matrix'
import './matrix-shop-detail.css'

type Sku = {external_id?:string; name?:string; seller_sku?:string; stock?:number; price?:string; sale_price?:string}
type Product = {
  external_id:string; name:string; active:boolean; views?:number; views_reason?:string;
  impressions?:number; clicks?:number; traffic_reason?:string; gmv?:number;
  sales_count?:number; sku_count?:number; skus?:Sku[];
}
type ProductList = {
  snapshot:{id:number; observed_at:string; currency:string; collection_kind:string; active:number}|null;
  products:Product[]; total:number;
}

const props = defineProps<{api:AxiosInstance; token:string; shopId:number}>()
const emit = defineEmits<{unauthorized:[]}>()
const data = ref<ProductList|null>(null), loading = ref(false), error = ref('')
const sortOptions = [
  ['sales_count', '成交件数'], ['gmv', 'GMV'], ['views', '浏览次数'],
  ['impressions', '曝光'], ['clicks', '点击'], ['ctr', '点击率'],
] as const
type ProductFilters = {q:string; sort_by:(typeof sortOptions)[number][0]; sort_order:'desc'|'asc'}
const filters = ref<ProductFilters>({q:'', sort_by:'sales_count', sort_order:'desc'})
const draftFilters = ref({...filters.value})
const page = ref(1), pageSize = ref(50)
const expandedSkus = ref<Record<string, boolean>>({})
const pages = computed(() => Math.max(1, Math.ceil((data.value?.total ?? 0) / pageSize.value)))
const request = new AbortController()

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const response = await props.api.get<ProductList>(`/hub-v5/shops/${props.shopId}/snapshots`, {
      headers:{Authorization:`Bearer ${props.token}`},
      params:{page:page.value, page_size:pageSize.value, ...filters.value},
      signal:request.signal,
    })
    if (request.signal.aborted) return
    data.value = response.data
    expandedSkus.value = {}
  } catch (cause) {
    if (request.signal.aborted || axios.isCancel(cause)) return
    if (axios.isAxiosError(cause) && cause.response?.status === 401) emit('unauthorized')
    error.value = matrixRequestError(cause)
  } finally {
    loading.value = false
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

onMounted(load)
onUnmounted(() => request.abort())
</script>

<template>
  <div :aria-busy="loading">
    <p v-if="data?.snapshot" class="mx-shop-meta">
      快照 #{{data.snapshot.id}} · {{matrixTime(data.snapshot.observed_at)}} · 浏览次数取平台商品管理页近28天数据。其他分析数据取平台商品数据分析近30天数据。
    </p>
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
          <thead><tr><th>商品ID</th><th>名称</th><th>在售</th><th>浏览次数</th><th>曝光</th><th>点击</th><th>点击率</th><th>GMV</th><th>成交件数</th><th>SKU 数量</th><th>SKU 明细</th></tr></thead>
          <tbody>
            <tr v-if="!data.products.length"><td colspan="11" class="mx-shop-empty">{{loading?'正在读取商品…':'暂无符合条件的商品'}}</td></tr>
            <tr v-for="p in data.products" :key="p.external_id">
              <td>{{p.external_id}}</td>
              <td class="mx-product-name"><span :title="p.name">{{p.name}}</span></td>
              <td>{{p.active?'是':'否'}}</td>
              <td :title="p.views_reason">{{display(p.views)}}</td>
              <td :title="p.traffic_reason">{{display(p.impressions)}}<small v-if="p.traffic_reason">{{p.traffic_reason==='商品分析分页未匹配到该商品'?'分析列表未覆盖':'平台无分析记录'}}</small></td>
              <td :title="p.traffic_reason">{{display(p.clicks)}}</td>
              <td>{{percent(p.impressions && p.impressions > 0 && p.clicks != null ? p.clicks / p.impressions : null)}}</td>
              <td :title="p.traffic_reason">{{display(p.gmv)}} {{p.gmv!=null?data.snapshot.currency:''}}</td>
              <td>{{display(p.sales_count)}}</td><td>{{display(p.sku_count)}}</td>
              <td>
                <details v-if="p.skus?.length" :open="expandedSkus[p.external_id] || false" @toggle="expandedSkus[p.external_id]=($event.target as HTMLDetailsElement).open">
                  <summary>查看 {{p.skus.length}} 条 SKU</summary>
                  <table v-if="expandedSkus[p.external_id]" class="mx-sku-details">
                    <thead><tr><th>SKU ID</th><th>规格</th><th>商家SKU</th><th>库存</th><th>原价（MYR）</th><th>促销价（MYR）</th></tr></thead>
                    <tbody><tr v-for="(sku,i) in p.skus" :key="i"><td>{{sku.external_id||'—'}}</td><td>{{sku.name||'未单独展示'}}</td><td>{{sku.seller_sku||'—'}}</td><td>{{display(sku.stock)}}</td><td>{{sku.price}}</td><td>{{sku.sale_price||'—'}}</td></tr></tbody>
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
.mx-product-search{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:0 0 14px}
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
