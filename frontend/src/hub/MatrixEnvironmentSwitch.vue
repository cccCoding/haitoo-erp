<script setup lang="ts">
import {ref, watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import {matrixRequestError, shopTypeLabel, type ShopEnvironment} from './matrix'

const props = defineProps<{api: AxiosInstance; token: string; currentId?: number}>()
const emit = defineEmits<{select: [row: ShopEnvironment]; unauthorized: []}>()
const picker = ref<HTMLDialogElement>()
const open = ref(false)
const search = ref('')
const page = ref(1)
const pageSize = 20
const total = ref(0)
const rows = ref<ShopEnvironment[]>([])
const loading = ref(false)
const error = ref('')
const retry = ref(0)

function show() {
  search.value = ''
  page.value = 1
  open.value = true
  picker.value?.showModal()
}

function select(row: ShopEnvironment) {
  picker.value?.close()
  emit('select', row)
}

watch(search, () => { page.value = 1 })
watch([open, search, page, retry, () => props.token], ([visible, term, current], previous, onCleanup) => {
  if (!visible) return
  const request = new AbortController()
  loading.value = true
  error.value = ''
  rows.value = []
  const timer = window.setTimeout(async () => {
    try {
      const {data} = await props.api.get<{items: ShopEnvironment[]; total: number}>('/hub-v5/environments', {
        headers: {Authorization: `Bearer ${props.token}`},
        params: {q: term.trim(), page: current, page_size: pageSize},
        signal: request.signal,
      })
      if (request.signal.aborted) return
      rows.value = data.items
      total.value = data.total
    } catch (cause) {
      if (request.signal.aborted || axios.isCancel(cause)) return
      if (axios.isAxiosError(cause) && cause.response?.status === 401) emit('unauthorized')
      error.value = matrixRequestError(cause)
    } finally {
      if (!request.signal.aborted) loading.value = false
    }
  }, previous[0] && term !== previous[1] ? 250 : 0)
  onCleanup(() => { window.clearTimeout(timer); request.abort() })
})
</script>

<template>
  <button type="button" class="switch" aria-haspopup="dialog" @click="show">
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7h17l-4-4M21 17H4l4 4"/></svg>
    切换环境
  </button>
  <dialog ref="picker" aria-label="切换环境" @close="open=false">
    <div class="heading">
      <strong>切换环境</strong>
      <button type="button" aria-label="关闭" @click="picker?.close()">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5l14 14M5 19L19 5"/></svg>
      </button>
    </div>
    <input v-model="search" type="search" placeholder="搜索店铺、环境名称或编号" aria-label="搜索环境" autofocus/>
    <p v-if="loading" role="status">正在加载环境…</p>
    <p v-else-if="error" role="alert">{{error}} <button type="button" @click="retry++">重试</button></p>
    <div v-else class="results">
      <p v-if="!rows.length" role="status">没有匹配的环境</p>
      <button v-for="row in rows" :key="row.id" type="button" :disabled="row.id===currentId" @click="select(row)">
        <span>{{row.shop?.name || row.name}}
          <small><template v-if="row.shop?.name && row.shop.name!==row.name">{{row.name}} · </template>{{row.container_code}} · {{row.site || '未知站点'}} · {{shopTypeLabel(row.shop_type)}}</small>
        </span>
        <b v-if="row.id===currentId">当前</b>
      </button>
    </div>
    <div v-if="!loading && !error && (total>pageSize || page>1)" class="pages">
      <button type="button" :disabled="page===1" @click="page--">上一页</button>
      {{page}} / {{Math.ceil(total/pageSize)}}
      <button type="button" :disabled="page*pageSize>=total" @click="page++">下一页</button>
    </div>
  </dialog>
</template>

<style scoped>
button{display:inline-flex;align-items:center;gap:6px;width:auto;margin:0;padding:5px 8px;background:transparent;border:0;border-radius:6px;color:var(--erp-muted);font:inherit;font-size:12px;cursor:pointer}
button.switch,button:enabled:hover,.results button:disabled{background:var(--erp-primary-soft);color:var(--erp-primary)}
button.switch:hover{box-shadow:inset 0 0 0 1px var(--erp-primary-border)}
button:disabled{cursor:default}
svg{width:15px;height:15px;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;fill:none}
dialog{box-sizing:border-box;width:min(420px,calc(100vw - 32px));padding:18px;border:0;border-radius:14px;color:inherit;background:white;box-shadow:0 18px 64px #172b5030}
dialog::backdrop{background:#12204345}
.heading,.pages{display:flex;align-items:center;justify-content:space-between;font-size:16px}
input{box-sizing:border-box;width:100%;height:36px;margin:12px 0;padding:0 10px;border:1px solid var(--erp-control-border);border-radius:7px;background:white;color:inherit;font-size:13px}
input:focus,button:focus-visible{outline:2px solid var(--erp-primary);outline-offset:-2px}
.results,dialog>p{height:min(360px,50vh);overflow:auto;overscroll-behavior:contain}
.results button{width:100%;justify-content:space-between;padding:9px 10px;text-align:left;font-size:14px;line-height:20px;overflow-wrap:anywhere;white-space:normal}
small{display:block;color:var(--erp-muted);font-size:12px}
b{flex:none;font-size:12px}
p,.pages{margin:0;text-align:center;color:var(--erp-muted);font-size:13px}
p{box-sizing:border-box;padding:30px 0}
.pages{padding-top:10px;border-top:1px solid var(--erp-control-border)}
.pages button:disabled{opacity:.45}
</style>
