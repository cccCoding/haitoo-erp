<script setup lang="ts">
import {computed, onUnmounted, ref, watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import {dialogFocus as vDialogFocus} from '../dialog-focus'
import {matrixRequestError} from './matrix'
import type {ShopTemplate, ShopTemplatePreview, ShopTemplateSettings} from './shop-templates'
import './matrix-shop-detail.css'

type Operation = {kind:'smart'} | {kind:'automation'; template:ShopTemplate; enabled:boolean}

const props = defineProps<{api:AxiosInstance; token:string; environmentId:number; active:boolean}>()
const emit = defineEmits<{changed:[]; unauthorized:[]; 'open-orders':[]}>()
const endpoint = `/hub-v5/environments/${props.environmentId}/shop-settings`
const auth = () => ({headers:{Authorization:`Bearer ${props.token}`}})
const settings = ref<ShopTemplateSettings|null>(null)
const loading = ref(false), error = ref(''), notice = ref('')
const creating = ref(false), name = ref('')
const saving = ref(false), createError = ref('')
const operation = ref<Operation|null>(null), preview = ref<ShopTemplatePreview|null>(null)
const page = ref(1), previewLoading = ref(false), confirming = ref(false), previewError = ref(''), previewNotice = ref('')
const pageCount = computed(() => Math.max(1, Math.ceil((preview.value?.total || 0) / (preview.value?.page_size || 1))))
const previewTitle = computed(() => operation.value?.kind === 'automation'
  ? `${operation.value.enabled ? '开启' : '关闭'} ${operation.value.template.name} 的自动匹配`
  : '智能匹配预览')
const rowLabels = {added:'新增归类', changed:'更换模板', removed:'取消归类', retained:'保留原归类'}
const reasonLabels = {fixed:'已有固定归类', unclassified:'已手动设为未归类', longer_name:'已匹配更长的模板名称'}
let disposed = false

function failure(cause:unknown) {
  if (axios.isAxiosError(cause) && cause.response?.status === 401) emit('unauthorized')
  return matrixRequestError(cause)
}

async function loadSettings() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const {data} = await props.api.get<ShopTemplateSettings>(endpoint, auth())
    if (!disposed) settings.value = data
  } catch (cause) {
    if (!disposed) error.value = failure(cause)
  } finally {
    loading.value = false
  }
}

watch(() => props.active, active => {
  if (active) void loadSettings()
  else closeCreate()
}, {immediate:true})

function openCreate() {
  if (loading.value || operation.value) return
  name.value = createError.value = ''
  creating.value = true
}

function closeCreate() {
  if (!saving.value) creating.value = false
}

async function createTemplate() {
  const templateName = name.value.trim()
  if (!creating.value || saving.value || loading.value || !templateName) return
  saving.value = true
  createError.value = notice.value = ''
  try {
    const {data} = await props.api.post<ShopTemplate>(`${endpoint}/templates`, {name:templateName}, auth())
    if (disposed) return
    if (settings.value && !settings.value.templates.some(template => template.id === data.id)) settings.value.templates.push(data)
    creating.value = false
    notice.value = `已新增产品模板「${data.name}」，自动匹配已开启。`
    emit('changed')
  } catch (cause) {
    if (!disposed) createError.value = failure(cause)
  } finally {
    saving.value = false
  }
}

function operationRequest(current:Operation) {
  return current.kind === 'smart' ? {url:`${endpoint}/smart-match`, payload:{}}
    : {url:`${endpoint}/templates/${current.template.id}/automation`, payload:{enabled:current.enabled}}
}

function openPreview(current:Operation) {
  operation.value = current
  preview.value = null
  page.value = 1
  notice.value = previewNotice.value = ''
  void loadPreview()
}

function closePreview() {
  if (!confirming.value) operation.value = null
}

async function loadPreview(nextPage = 1) {
  const current = operation.value
  if (!current || confirming.value) return
  previewLoading.value = true
  previewError.value = ''
  try {
    const {url, payload} = operationRequest(current)
    const fetchPage = (number:number) => props.api.post<ShopTemplatePreview>(`${url}/preview`, payload, {...auth(), params:{page:number}})
    let {data} = await fetchPage(nextPage)
    if (disposed || operation.value !== current) return
    if (preview.value && preview.value.version !== data.version) {
      previewNotice.value = '订单 SKU 或模板归类已变化，预览已更新。'
      if (nextPage !== 1) {
        nextPage = 1
        ;({data} = await fetchPage(nextPage))
      }
    }
    if (disposed || operation.value !== current) return
    preview.value = data
    page.value = nextPage
  } catch (cause) {
    if (!disposed && operation.value === current) {
      preview.value = null
      previewError.value = failure(cause)
    }
  } finally {
    if (operation.value === current) previewLoading.value = false
  }
}

async function confirm() {
  const current = operation.value
  const reviewed = preview.value
  if (!current || !reviewed || previewLoading.value || confirming.value) return
  const {url, payload} = operationRequest(current)
  confirming.value = true
  previewError.value = ''
  try {
    const {data} = await props.api.post<{saved:number}>(`${url}/confirm`, {...payload, version:reviewed.version}, auth())
    if (disposed) return
    operation.value = null
    if (current.kind === 'smart') {
      notice.value = `已固定归类 ${data.saved} 个卖家 SKU。`
    } else {
      current.template.auto_match = current.enabled
      notice.value = `已${current.enabled ? '开启' : '关闭'}「${current.template.name}」的自动匹配。`
    }
    emit('changed')
  } catch (cause) {
    if (!disposed) {
      previewError.value = failure(cause)
      if (axios.isAxiosError(cause) && cause.response?.status === 409) {
        preview.value = null
        void loadSettings()
      }
    }
  } finally {
    confirming.value = false
  }
}

onUnmounted(() => { disposed = true })
</script>

<template>
  <div :inert="creating || !!operation">
    <p v-if="error" class="mx-shop-empty" role="alert">{{error}} <button class="mx-shop-button" type="button" @click="loadSettings">重试</button></p>
    <p v-else-if="!settings" class="mx-shop-empty" role="status">正在读取店铺设置…</p>
    <p v-else-if="settings.status === 'unsupported'" class="mx-shop-empty">当前仅支持马来西亚站点的订单 SKU 归类。</p>
    <p v-else-if="settings.status === 'needs_profile'" class="mx-shop-empty">
      请先在历史订单页设置站点和店铺类型。
      <button class="mx-shop-button" type="button" @click="emit('open-orders')">前往历史订单</button>
    </p>
    <section v-else class="template-settings" aria-labelledby="matrix-product-templates-title">
      <div class="template-toolbar">
        <div>
          <h3 id="matrix-product-templates-title">产品模板</h3>
          <p>本公司公开货盘的模板会自动导入并开启匹配。多个模板命中卖家 SKU 时取最长名称。</p>
        </div>
        <div class="template-toolbar-actions">
          <button v-if="settings.templates.some(template => !template.auto_match)" type="button" class="mx-shop-button" :disabled="loading" aria-haspopup="dialog" @click="openPreview({kind:'smart'})">智能匹配历史订单</button>
          <button type="button" class="mx-shop-button primary erp-add" :disabled="loading" aria-haspopup="dialog" @click="openCreate">新增产品模板</button>
        </div>
      </div>
      <p v-if="notice" class="template-notice" role="status">{{notice}}</p>
      <div v-if="settings.templates.length" class="mx-shop-table template-list">
        <table>
          <thead><tr><th scope="col">模板名称</th><th scope="col">自动匹配</th><th scope="col">操作</th></tr></thead>
          <tbody>
            <tr v-for="template in settings.templates" :key="template.id">
              <th scope="row">{{template.name}}</th>
              <td><span class="template-status" :class="{'is-enabled':template.auto_match}">{{template.auto_match ? '已开启' : '已关闭'}}</span></td>
              <td><button type="button" class="mx-shop-button" aria-haspopup="dialog" :disabled="loading"
                :aria-label="`${template.auto_match ? '关闭' : '开启'} ${template.name} 的自动匹配`"
                @click="openPreview({kind:'automation',template,enabled:!template.auto_match})">{{template.auto_match ? '关闭' : '开启'}}</button></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="template-empty">
        <strong>本店暂无产品模板</strong>
        <p>添加模板后，即可按模板名称自动匹配卖家 SKU。</p>
      </div>
    </section>
  </div>

  <Teleport to="body">
    <div v-if="creating && active" class="modal-backdrop mx-template-backdrop" @click.self="closeCreate">
      <section v-dialog-focus="{close:closeCreate,busy:saving}" class="modal-card mx-template-dialog template-create-dialog" role="dialog" aria-modal="true" aria-labelledby="matrix-template-create-title">
        <h2 id="matrix-template-create-title">新增产品模板</h2>
        <form @submit.prevent="createTemplate">
          <label class="template-field">模板名称
            <input v-model="name" type="text" maxlength="120" placeholder="例如 M05L" :disabled="saving" required @input="createError = ''" />
          </label>
          <p v-if="createError" class="template-error" role="alert">{{createError}}</p>
          <div class="modal-actions template-create-actions">
            <p>保存后默认开启自动匹配。</p>
            <button type="button" class="mx-shop-button" :disabled="saving" @click="closeCreate">取消</button>
            <button type="submit" class="mx-shop-button primary" :disabled="saving || loading || !name.trim()">{{saving ? '保存中…' : '保存'}}</button>
          </div>
        </form>
      </section>
    </div>
    <div v-if="operation && active" class="modal-backdrop mx-template-backdrop" @click.self="closePreview">
      <section v-dialog-focus="{close:closePreview,busy:confirming}" class="modal-card mx-template-dialog" role="dialog" aria-modal="true" aria-labelledby="matrix-template-preview-title">
        <h2 id="matrix-template-preview-title">{{previewTitle}}</h2>
        <p v-if="operation.kind === 'smart'">仅检查全店历史订单中尚未归类的卖家 SKU，确认后保存为固定归类。</p>
        <p v-else>以下预览按卖家 SKU 去重。此设置也适用于未来的订单。</p>
        <p v-if="previewLoading" role="status">正在计算匹配结果…</p>
        <p v-if="previewNotice" role="status">{{previewNotice}}</p>
        <p v-if="previewError" class="template-error" role="alert">{{previewError}}</p>
        <template v-if="preview">
          <ul class="template-counts" aria-label="匹配结果统计">
            <li v-for="(label, kind) in rowLabels" v-show="operation.kind === 'automation' || kind === 'added'" :key="kind">{{label}} {{preview.counts[kind] || 0}}</li>
            <li v-if="operation.kind === 'smart'">未命中 {{preview.counts.unmatched || 0}}</li>
          </ul>
          <div v-if="preview.rows.length" class="mx-shop-table template-preview-table" :aria-busy="previewLoading">
            <table>
              <thead><tr><th scope="col">卖家 SKU</th><th v-if="operation.kind === 'automation'" scope="col">原产品模板</th><th scope="col">产品模板</th><th v-if="operation.kind === 'automation'" scope="col">结果</th></tr></thead>
              <tbody>
                <tr v-for="row in preview.rows" :key="row.seller_sku">
                  <td>{{row.seller_sku}}</td><td v-if="operation.kind === 'automation'">{{row.before?.name || '未归类'}}</td><td>{{row.after?.name || '未归类'}}</td>
                  <td v-if="operation.kind === 'automation'">{{rowLabels[row.kind]}}<small v-if="row.reason">{{reasonLabels[row.reason]}}</small></td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else>{{operation.kind === 'smart' ? '没有可确认的匹配建议。' : '当前没有匹配该模板名称的卖家 SKU。'}}</p>
          <div v-if="pageCount > 1" class="mx-shop-pagination" aria-label="预览分页">
            <span>第 {{page}} / {{pageCount}} 页</span>
            <button class="mx-shop-button" type="button" :disabled="previewLoading || confirming || page <= 1" @click="loadPreview(page - 1)">上一页</button>
            <button class="mx-shop-button" type="button" :disabled="previewLoading || confirming || page >= pageCount" @click="loadPreview(page + 1)">下一页</button>
          </div>
        </template>
        <div class="modal-actions">
          <button class="mx-shop-button" type="button" :disabled="confirming" @click="closePreview">取消</button>
          <button v-if="!preview && previewError" class="mx-shop-button" type="button" :disabled="previewLoading" @click="loadPreview()">重新预览</button>
          <button class="mx-shop-button primary" type="button" :disabled="!preview || previewLoading || confirming || (operation.kind === 'smart' && !preview.total)" @click="confirm">{{confirming ? '保存中…' : '确认保存'}}</button>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.template-toolbar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px 24px; margin-bottom: 16px; }
.template-toolbar h3 { margin: 0 0 4px; color: var(--erp-text); font-size: 17px; }
.template-toolbar p { margin: 0; color: var(--erp-muted); font-size: 13px; line-height: 1.55; }
.template-toolbar-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.template-toolbar-actions .primary { font-weight: 650; }
.template-list thead th:last-child, .template-list tbody td:last-child { width: 1%; text-align: right; }
.template-list thead th:nth-child(2) { width: 116px; }
.template-list tbody th, .template-list tbody td { vertical-align: middle; }
.template-list tbody th { position: static; background: transparent; color: var(--erp-text); font-size: 13px; font-weight: 650; white-space: normal; overflow-wrap: anywhere; }
.template-list tbody tr:last-child th { border-bottom: 0; }
.template-list td .mx-shop-button { min-height: 29px; padding-block: 3px; }
.template-status { display: inline-flex; align-items: center; gap: 5px; padding: 2px 8px; border-radius: 12px; background: var(--erp-surface-subtle); color: var(--erp-muted); }
.template-status::before { width: 5px; height: 5px; border-radius: 50%; background: currentColor; content: ''; }
.template-status.is-enabled { background: #eaf6ef; color: #20704b; }
.template-empty { padding: 26px 16px; text-align: center; border: 1px dashed var(--erp-border); border-radius: 8px; background: var(--erp-surface-subtle); }
.template-empty strong { font-size: 14px; color: var(--erp-text); }
.template-empty p { margin: 5px 0 0; color: var(--erp-muted); font-size: 13px; }
.template-notice { margin: 0 0 10px; padding: 8px 12px; border-radius: 6px; background: #eaf6ef; color: #20704b; font-size: 13px; overflow-wrap: anywhere; }

.modal-card.template-create-dialog { width: min(480px, 100%); border-radius: 12px; }
.template-create-dialog h2 { margin: 0 0 16px; font-size: 19px; }
.template-field input:focus-visible { outline: 2px solid var(--erp-primary); outline-offset: 2px; }
.template-create-dialog .template-field { display: grid; gap: 6px; margin: 0; color: var(--erp-text-secondary); }
.template-create-dialog .template-field input { min-width: 0; min-height: 37px; margin: 0; padding: 8px 10px; border: 1px solid var(--erp-control-border); border-radius: 6px; font-size: 13px; }
.template-create-dialog .template-create-actions { align-items: center; padding-top: 14px; border-top: 1px solid var(--erp-border); }
.template-create-dialog .template-create-actions p { flex: 1 1 145px; margin: 0; font-size: 12px; }

.template-error, .mx-template-dialog .template-error { margin: 10px 0 0; color: var(--erp-danger); font-size: 13px; }
.template-counts { display: flex; flex-wrap: wrap; gap: 6px 16px; padding: 0; margin: 0 0 12px; list-style: none; font-size: 13px; }
.template-preview-table { max-height: 44vh; }
.template-preview-table td:first-child { min-width: 120px; max-width: 330px; white-space: normal; overflow-wrap: anywhere; }
.template-preview-table small { display: block; color: var(--erp-muted); }

@media (max-width: 480px) {
  .template-list thead th, .template-list tbody th, .template-list td { padding-inline: 8px; }
  .template-list thead th:nth-child(2) { width: 82px; }
}
</style>
