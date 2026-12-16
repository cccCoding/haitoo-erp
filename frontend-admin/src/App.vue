<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import axios from 'axios'
import DataManagement from './DataManagement.vue'
import MatrixManagement from './MatrixManagement.vue'
import ImageConversionIssues from './ImageConversionIssues.vue'
import { dialogFocus as vDialogFocus } from './dialog-focus'

const api = axios.create({ baseURL: import.meta.env.VITE_API_URL || 'http://localhost:8001' })
const token = ref(localStorage.getItem('haitoro_admin_token') || '')
const email = ref(''), password = ref('')
const user = ref<any>(null), overview = ref<any>(null), providers = ref<any[]>([]), companies = ref<any[]>([])
const defaultQueueSettings = {
  submit_interval_ms: 1000, result_interval_ms: 5000, result_concurrency: 5,
  image_conversion_concurrency: 2, image_download_mbps: 8, image_upload_mbps: 2,
}
const queueSettings = ref({ ...defaultQueueSettings })
const loading = ref(false), saving = ref(''), error = ref('')
const toast = ref(''), toastKind = ref<'ok' | 'error'>('ok')
const refreshing = ref(false)
const overviewRefresh = ref(0)
const pageDescriptions: Record<string, string> = { overview: '查看平台规模、任务状态与队列健康情况', companies: '管理企业开通与管理员账号', models: '管理印花模型与任务提交参数', matrix: '按公司排查异常、运行与计划调度，管理设备及连接器版本', data: '跨公司查阅模板、创作素材、素材、产品和店铺数据' }
const route = useRoute()
const activePage = computed(() => route.name)
const matrixManagement = ref<InstanceType<typeof MatrixManagement> | null>(null)
const dataManagement = ref<InstanceType<typeof DataManagement> | null>(null)
const showCompanyForm = ref(false)
// 采集与 TK 矩阵使用行内开关直接保存；保存成功后才更新界面状态，失败保持原值。
const featureSaving = ref<Record<string, boolean>>({})
function featureBusy(company: any, feature: 'collection' | 'matrix' | 'tk-collection') { return Boolean(featureSaving.value[`${company.id}:${feature}`]) }
async function toggleCompanyFeature(company: any, feature: 'collection' | 'matrix' | 'tk-collection') {
  const key = feature === 'tk-collection' ? 'tk_collection_enabled' : feature === 'collection' ? 'cross_company_collect_enabled' : 'tk_matrix_enabled'
  const busyKey = `${company.id}:${feature}`
  if (featureSaving.value[busyKey]) return
  featureSaving.value = { ...featureSaving.value, [busyKey]: true }
  const next = !company[key]
  try {
    if (feature === 'tk-collection') {
      await api.put(`/admin/companies/${company.id}/tk-collection`, { enabled: next }, { headers: headers.value })
      company.tk_collection_enabled = next
    } else if (feature === 'collection') {
      await api.put(`/admin/companies/${company.id}/cross-company-collection`, { enabled: next }, { headers: headers.value })
      company.cross_company_collect_enabled = next
    } else {
      const { data } = await api.put(`/admin/companies/${company.id}/tk-matrix`, { enabled: next }, { headers: headers.value })
      company.tk_matrix_enabled = Boolean(data.enabled)
    }
    showToast(feature === 'tk-collection' ? (next ? '已开启 TK 商品采集' : '已关闭 TK 商品采集') : feature === 'collection' ? (next ? '已开启采集权限' : '已关闭采集权限') : (next ? '已启用 TK 矩阵' : '已停用 TK 矩阵'))
  } catch (e: any) {
    showToast(e.response?.data?.detail || '配置保存失败，请重试', 'error')
  } finally {
    const remaining = { ...featureSaving.value }
    delete remaining[busyKey]
    featureSaving.value = remaining
  }
}
const passwordTarget = ref<{ companyId: number; adminId: number; name: string; email: string } | null>(null)
const newPassword = ref(''), confirmPassword = ref(''), passwordError = ref('')
const showProviderForm = ref(false)
const companyForm = ref({ name: '', admin_name: '', admin_email: '', admin_password: '' })
const providerForm = ref({ provider: '', display_name: '', model: '', enabled: false, is_default: false, images_per_task: 1 })
const headers = computed(() => ({ Authorization: `Bearer ${token.value}` }))
// 后端统一返回 Unix 毫秒时间戳；所有日期时间固定按 UTC+8 展示。
const nativeToLocaleString = Date.prototype.toLocaleString
const nativeToLocaleDateString = Date.prototype.toLocaleDateString
Date.prototype.toLocaleString = function (...args: Parameters<typeof Date.prototype.toLocaleString>) {
  const [locales, options] = args
  return nativeToLocaleString.call(this, locales ?? 'zh-CN', { ...options, timeZone: 'Asia/Shanghai' })
}
Date.prototype.toLocaleDateString = function (...args: Parameters<typeof Date.prototype.toLocaleDateString>) {
  const [locales, options] = args
  return nativeToLocaleDateString.call(this, locales ?? 'zh-CN', { ...options, timeZone: 'Asia/Shanghai' })
}

async function loadAdmin() {
  const h = { headers: headers.value }
  const [me, stats, models, companyRows, queue] = await Promise.all([api.get('/me', h), api.get('/admin/overview', h), api.get('/admin/ai-providers', h), api.get('/admin/companies', h), api.get('/admin/task-queue-settings', h)])
  if (me.data.user.role !== 'super_admin') throw new Error('该账号不是超级管理员')
  user.value = me.data.user; overview.value = stats.data; providers.value = models.data; companies.value = companyRows.data; queueSettings.value = { ...defaultQueueSettings, ...queue.data }
}

async function refreshPage() {
  if (refreshing.value) return
  refreshing.value = true; error.value = ''
  try {
    if (!user.value || activePage.value !== 'data') await loadAdmin()
    if (activePage.value === 'overview') overviewRefresh.value += 1
    if (activePage.value === 'data') await dataManagement.value?.refresh()
    if (activePage.value === 'matrix') await matrixManagement.value?.refresh()
  } catch (e: any) { error.value = e.response?.data?.detail || '刷新失败，请稍后重试' }
  finally { refreshing.value = false }
}
async function loadImageIssuePage(page: number) {
  return (await api.get('/admin/image-conversion-issues', { headers: headers.value, params: { page } })).data
}
function closeCompanyForm() { if (saving.value !== 'company') showCompanyForm.value = false }
function closeProviderForm() { if (saving.value !== providerForm.value.provider) showProviderForm.value = false }

async function login() {
  try {
    loading.value = true; error.value = ''
    const { data } = await api.post('/auth/login', { email: email.value, password: password.value })
    token.value = data.access_token; localStorage.setItem('haitoro_admin_token', token.value)
    await loadAdmin()
  } catch (e: any) {
    localStorage.removeItem('haitoro_admin_token'); token.value = ''
    const detail = e.response?.data?.detail
    error.value = typeof detail === 'string' && detail.trim() ? detail : (e.message || '登录失败，请使用超级管理员账号')
  } finally { loading.value = false }
}
async function saveProvider(provider: any) {
  try {
    saving.value = provider.provider; error.value = ''
    await api.put(`/admin/ai-providers/${provider.provider}`, { model: provider.model, enabled: provider.enabled, is_default: provider.is_default, images_per_task: provider.images_per_task }, { headers: headers.value })
    await loadAdmin()
  } catch (e: any) { error.value = e.response?.data?.detail || '保存失败' }
  finally { saving.value = '' }
}
async function setDefault(provider: any) {
  await saveProvider({ ...provider, is_default: true })
}
function openProviderForm(provider: any) { error.value = ''; providerForm.value = { provider: provider.provider, display_name: provider.display_name, model: provider.model, enabled: provider.enabled, is_default: provider.is_default, images_per_task: provider.images_per_task }; showProviderForm.value = true }
async function saveProviderForm() { try { saving.value = providerForm.value.provider; error.value = ''; await api.put(`/admin/ai-providers/${providerForm.value.provider}`, { model: providerForm.value.model, enabled: providerForm.value.enabled, is_default: providerForm.value.is_default, images_per_task: providerForm.value.images_per_task }, { headers: headers.value }); showProviderForm.value = false; await loadAdmin(); showToast('模型配置已保存') } catch (e: any) { error.value = e.response?.data?.detail || '保存失败' } finally { saving.value = '' } }
async function saveQueueSettings() {
  if (saving.value === 'queue') return
  try {
    saving.value = 'queue'; error.value = ''
    const { data } = await api.put('/admin/task-queue-settings', queueSettings.value, { headers: headers.value })
    queueSettings.value = { ...defaultQueueSettings, ...data }
    showToast('任务队列配置已保存')
  } catch (e: any) { error.value = e.response?.data?.detail || '保存失败' }
  finally { saving.value = '' }
}
function sizeInMiB(bytes: number) { return (bytes / (1024 * 1024)).toFixed(1) }
async function createCompany() { if (companyForm.value.admin_password.length < 8) { error.value = '公司管理员密码至少需要 8 个字符'; return } try { saving.value = 'company'; error.value = ''; await api.post('/admin/companies', companyForm.value, { headers: headers.value }); companyForm.value = { name: '', admin_name: '', admin_email: '', admin_password: '' }; showCompanyForm.value = false; await loadAdmin() } catch (e: any) { error.value = e.response?.data?.detail || '创建公司失败' } finally { saving.value = '' } }
function openPasswordForm(company: any, admin: any) {
  passwordTarget.value = { companyId: company.id, adminId: admin.id, name: admin.name, email: admin.email }
  newPassword.value = ''; confirmPassword.value = ''; passwordError.value = ''
}
function closePasswordForm() {
  passwordTarget.value = null
  newPassword.value = ''; confirmPassword.value = ''; passwordError.value = ''
}
watch(() => route.path, () => {
  showCompanyForm.value = false
  showProviderForm.value = false
  closePasswordForm()
  error.value = ''
})
async function updateAdminPassword() {
  if (!passwordTarget.value) return
  if (newPassword.value.length < 8 || newPassword.value.length > 128) { passwordError.value = '密码需为 8–128 个字符'; return }
  if (newPassword.value !== confirmPassword.value) { passwordError.value = '两次输入的密码不一致'; return }
  try {
    saving.value = 'password'; passwordError.value = ''
    await api.put(`/admin/companies/${passwordTarget.value.companyId}/admins/${passwordTarget.value.adminId}/password`, { password: newPassword.value }, { headers: headers.value })
    closePasswordForm()
    showToast('管理员密码已修改，原登录会话已失效')
  } catch (e: any) { passwordError.value = e.response?.data?.detail || '修改密码失败' }
  finally { saving.value = '' }
}
let toastTimer: ReturnType<typeof setTimeout> | undefined
function showToast(message: string, kind: 'ok' | 'error' = 'ok') { toast.value = message; toastKind.value = kind; if (toastTimer) clearTimeout(toastTimer); toastTimer = setTimeout(() => { toast.value = '' }, 3000) }
function logout() { localStorage.removeItem('haitoro_admin_token'); token.value = ''; user.value = null; overview.value = null; providers.value = []; companies.value = [] }
api.interceptors.response.use(
  response => response,
  requestError => {
    if (requestError.response?.data?.detail === '登录已失效') {
      logout()
      showToast('登录已失效，请重新登录')
    }
    return Promise.reject(requestError)
  },
)
onMounted(() => token.value && loadAdmin().catch((e: any) => {
  if (e.response?.status === 401 || e.response?.status === 403) logout()
  else error.value = e.response?.data?.detail || '加载失败，请点击刷新重试'
}))
</script>

<template>
  <main v-if="!token" class="login-page">
    <form class="login-card" @submit.prevent="login"><img class="mark" src="/brand-icon.png?v=mint-mark" alt="" width="34" height="34" /><p class="eyebrow">海拓 · Haitoro</p><h1>超级管理员后台</h1><p>管理平台运行概况和印花贴合模型。</p><label>邮箱<input v-model="email" type="email" autocomplete="username" required /></label><label>密码<input v-model="password" type="password" autocomplete="current-password" required /></label><button class="primary" type="submit" :disabled="loading">{{ loading ? '登录中…' : '登录后台' }}</button><small>仅超级管理员可访问</small><p v-if="error" class="error">{{ error }}</p></form>
  </main>
  <main v-else class="shell">
    <aside><div class="brand"><img src="/brand-icon.png?v=mint-mark" alt="" width="34" height="34" /> 海拓</div><p>平台后台</p><nav aria-label="后台导航"><RouterLink :to="{name:'overview'}" :class="{active:activePage==='overview'}">概览</RouterLink><RouterLink :to="{name:'companies'}" :class="{active:activePage==='companies'}">公司管理</RouterLink><RouterLink :to="{name:'models'}" :class="{active:activePage==='models'}">模型管理</RouterLink><RouterLink :to="{name:'data'}" :class="{active:activePage==='data'}">数据管理</RouterLink><RouterLink :to="{name:'matrix'}" :class="{active:activePage==='matrix'}">矩阵管理</RouterLink></nav><div class="operator"><b>{{ user?.name }}</b><small>超级管理员</small><button @click="logout">退出登录</button></div></aside>
    <section class="content"><header><div><h1>{{activePage==='overview'?'平台概览':activePage==='companies'?'公司管理':activePage==='models'?'模型管理':activePage==='matrix'?'矩阵管理':'数据管理'}}</h1><p class="page-description">{{ pageDescriptions[String(activePage)] }}</p></div><button v-if="activePage!=='data'" class="refresh" :disabled="refreshing" :aria-busy="refreshing" @click="refreshPage">{{ refreshing ? '刷新中…' : '刷新数据' }}</button></header>
      <section class="page"><template v-if="activePage==='overview'"><div class="metrics"><article><span>公司</span><b>{{ overview?.companies ?? '—' }}</b><small>已开通企业</small></article><article><span>店铺</span><b>{{ overview?.shops ?? '—' }}</b><small>已授权店铺</small></article><article><span>平台用户</span><b>{{ overview?.users ?? '—' }}</b><small>含平台管理员</small></article><article><span>进行中任务</span><b>{{ overview?.running_tasks ?? '—' }}</b><small>累计 {{ overview?.tasks ?? 0 }} 个任务</small></article></div><section class="panel queue-health" :class="{'queue-alert':overview?.queue?.alert}"><div class="heading"><div><h2>印花任务队列</h2><p>告警阈值：待处理超过 200 个、最早等待超过 10 分钟，或近 15 分钟失败率超过 10%。</p></div><span class="queue-health-state">{{!overview?.queue?'尚未加载':overview.queue.alert?'需要关注':'运行正常'}}</span></div><div class="queue-metrics"><article><span>待处理</span><b>{{overview?.queue?.queued ?? 0}}</b><small>其中重试 {{overview?.queue?.retrying ?? 0}} 个任务</small></article><article><span>运行中</span><b>{{overview?.queue?.running ?? 0}}</b><small>最早等待 {{overview?.queue?.oldest_wait_minutes ?? 0}} 分钟</small></article><article><span>近 1 小时吞吐</span><b>{{overview?.queue?.completed_prints_last_hour ?? 0}}</b><small>{{overview?.queue?.completed_tasks_last_hour ?? 0}} 个任务</small></article><article><span>近 15 分钟失败率</span><b>{{overview?.queue?.failure_rate_15m ?? 0}}%</b><small>近 1 小时最终失败 {{overview?.queue?.failed_tasks_last_hour ?? 0}} 个任务</small></article></div>
        <div v-if="overview?.queue?.image_conversion" class="queue-metrics image-queue-metrics">
          <article><span>图片处理积压</span><b>{{ overview.queue.image_conversion.unfinished }}</b><small>{{ overview.queue.processing_images }} 个任务，最早等待 {{ overview.queue.image_conversion.oldest_wait_minutes }} 分钟</small></article>
          <article><span>近 1 小时转成 WebP</span><b>{{ overview.queue.image_conversion.converted }}</b><small>回退原图 {{ overview.queue.image_conversion.original }} 张</small></article>
          <article><span>近 1 小时处理后体积</span><b>{{ sizeInMiB(overview.queue.image_conversion.result_bytes) }} MiB</b><small>处理前 {{ sizeInMiB(overview.queue.image_conversion.original_bytes) }} MiB</small></article>
          <article><span>近 1 小时图片处理失败</span><b>{{ overview.queue.image_conversion.failed }}</b></article>
        </div>
        <div class="queue-model-table"><div class="queue-model-head"><span>平台</span><span>模型</span><span>待处理</span><span>运行中</span><span>最终失败</span></div><div v-for="item in overview?.queue?.model_backlog || []" :key="`${item.provider}-${item.model}`" class="queue-model-row"><b>{{item.provider}}</b><code>{{item.model}}</code><span>{{item.queued}}</span><span>{{item.running}}<small v-if="item.processing_images" class="queue-model-converting">图片处理中 {{ item.processing_images }}</small></span><span :class="item.failed?'bad':''">{{item.failed}}</span></div><p v-if="!(overview?.queue?.model_backlog?.length)" class="queue-empty">当前没有积压或失败任务。</p></div></section>
        <ImageConversionIssues v-if="user" :load-page="loadImageIssuePage" :refresh-key="overviewRefresh" />
        </template>
        <template v-else-if="activePage==='companies'">
          <section class="panel companies">
            <div class="heading heading-actions"><div></div><button class="primary compact" @click="showCompanyForm=true">开通公司</button></div>
            <div class="company-table">
              <div class="company-head"><span>公司</span><span>管理员账号</span><span>邮箱</span><span>开通时间</span><span>采集</span><span>TK 商品采集</span><span>TK 矩阵</span><span>操作</span></div>
              <div v-for="company in companies" :key="company.id" class="company-row">
                <span class="company-name"><b>{{ company.name }}</b></span>
                <div class="company-admin-cell" data-label="管理员账号">
                  <div v-for="admin in company.admin_users" :key="admin.id" class="company-admin-slot"><b>{{ admin.name }}</b></div>
                  <small v-if="!company.admin_users.length" class="company-admin-empty">未配置管理员</small>
                </div>
                <div class="company-admin-cell" data-label="邮箱">
                  <div v-for="admin in company.admin_users" :key="admin.id" class="company-admin-slot"><span>{{ admin.email }}</span></div>
                </div>
                <span class="company-created" data-label="开通时间">{{ new Date(company.created_at).toLocaleDateString() }}</span>
                <div class="company-feature" data-label="采集">
                  <button type="button" class="switch" role="switch" :aria-checked="Boolean(company.cross_company_collect_enabled)" :aria-busy="featureBusy(company,'collection')" :aria-label="`${company.name}的采集权限，当前${company.cross_company_collect_enabled ? '已开启' : '未开启'}`" :title="company.cross_company_collect_enabled ? '点击关闭采集权限' : '点击开启采集权限'" :disabled="featureBusy(company,'collection')" @click="toggleCompanyFeature(company,'collection')"><span class="switch-track" aria-hidden="true"><span class="switch-knob"></span></span></button>
                </div>
                <div class="company-feature" data-label="TK 商品采集">
                  <button type="button" class="switch" role="switch" :aria-checked="Boolean(company.tk_collection_enabled)" :aria-busy="featureBusy(company,'tk-collection')" :aria-label="`${company.name}的 TK 商品采集开关，当前${company.tk_collection_enabled ? '已启用' : '未启用'}`" :title="company.tk_collection_enabled ? '点击停用 TK 商品采集' : '点击启用 TK 商品采集'" :disabled="featureBusy(company,'tk-collection')" @click="toggleCompanyFeature(company,'tk-collection')"><span class="switch-track" aria-hidden="true"><span class="switch-knob"></span></span></button>
                </div>
                <div class="company-feature" data-label="TK 矩阵">
                  <button type="button" class="switch" role="switch" :aria-checked="Boolean(company.tk_matrix_enabled)" :aria-busy="featureBusy(company,'matrix')" :aria-label="`${company.name}的 TK 矩阵开关，当前${company.tk_matrix_enabled ? '已启用' : '未启用'}`" :title="company.tk_matrix_enabled ? '点击停用 TK 矩阵' : '点击启用 TK 矩阵'" :disabled="featureBusy(company,'matrix')" @click="toggleCompanyFeature(company,'matrix')"><span class="switch-track" aria-hidden="true"><span class="switch-knob"></span></span></button>
                </div>
                <div class="company-admin-cell" data-label="操作">
                  <div v-for="admin in company.admin_users" :key="admin.id" class="company-admin-slot"><button class="secondary" type="button" @click="openPasswordForm(company, admin)">修改密码</button></div>
                </div>
              </div>
            </div>
            <p v-if="!companies.length" class="empty">暂无公司，点击“开通公司”创建企业账号。</p>
          </section>
        </template>
        <MatrixManagement v-else-if="activePage==='matrix'" ref="matrixManagement" :token="token" :companies="companies" @unauthorized="logout" />
        <DataManagement v-else-if="activePage==='data'" ref="dataManagement" :token="token" :companies="companies" @unauthorized="logout" />
        <section v-else class="panel model-panel">
          <div class="heading model-heading">
            <div><p class="section-kicker">AI CONFIGURATION</p><h2>印花贴合模型</h2><p>查询启动间隔控制全局请求频率。下载和上传限速由所有图片处理任务共享。</p></div>
            <form class="queue-setting-form" @submit.prevent="saveQueueSettings">
              <label>提交间隔（毫秒）<input v-model.number="queueSettings.submit_interval_ms" type="number" min="1" max="3600000" step="1" required :disabled="saving==='queue'" /></label>
              <label>查询启动间隔（毫秒）<input v-model.number="queueSettings.result_interval_ms" type="number" min="1" max="3600000" step="1" required :disabled="saving==='queue'" /></label>
              <label>结果查询并发数<input v-model.number="queueSettings.result_concurrency" type="number" min="1" max="20" step="1" required :disabled="saving==='queue'" /></label>
              <label>图片处理并发数<input v-model.number="queueSettings.image_conversion_concurrency" type="number" min="1" max="8" step="1" required :disabled="saving==='queue'" /></label>
              <label>图片下载限速（Mbps）<input v-model.number="queueSettings.image_download_mbps" type="number" min="1" max="1000" step="1" required :disabled="saving==='queue'" /></label>
              <label>图片上传限速（Mbps）<input v-model.number="queueSettings.image_upload_mbps" type="number" min="1" max="1000" step="1" required :disabled="saving==='queue'" /></label>
              <button type="submit" class="secondary" :disabled="saving==='queue'">{{saving==='queue'?'保存中…':'保存队列配置'}}</button>
            </form>
          </div>
          <div class="provider-list"><div class="provider-list-head"><span>平台</span><span>模型标识</span><span>单个任务</span><span>启用状态</span><span>操作</span></div><article v-for="provider in providers" :key="provider.provider" class="provider-row"><div><div class="provider-platform-name"><em v-if="provider.is_default">默认</em><b>{{ provider.display_name }}</b></div></div><code>{{ provider.model }}</code><span>{{ provider.images_per_task }} 张图</span><div class="provider-enabled"><span :class="provider.enabled ? 'ok' : 'bad'">{{ provider.enabled ? '已启用' : '已停用' }}</span></div><div class="provider-row-actions"><button class="secondary" :disabled="!provider.enabled || provider.is_default || Boolean(saving)" @click="setDefault(provider)">设为默认</button><button class="primary compact" @click="openProviderForm(provider)">修改</button></div></article></div>
          <p v-if="!overview?.storage_ready" class="notice">需要配置 R2 存储和公网访问地址。未配置时，图片无法上传，AI 任务将失败。</p>
        </section>
        <p v-if="error" class="error banner" role="alert">{{ error }}</p>
      </section>
      <footer class="site-footer">
        <a href="https://beian.miit.gov.cn/" target="_blank" rel="noopener noreferrer">粤ICP备2026142752号-1</a>
      </footer>
    </section>
  </main>
  <div v-if="showCompanyForm" v-dialog-focus="{close:closeCompanyForm,busy:saving==='company'}" class="modal-backdrop" @click.self="closeCompanyForm"><form class="modal" role="dialog" aria-modal="true" aria-labelledby="company-dialog-title" @submit.prevent="createCompany"><button class="close" type="button" :disabled="saving==='company'" @click="closeCompanyForm">关闭</button><h2 id="company-dialog-title">开通公司</h2><p>创建公司和管理员账号。</p><p v-if="error" class="error">{{error}}</p><label>公司名称<input v-model="companyForm.name" maxlength="120" required /></label><label>管理员姓名<input v-model="companyForm.admin_name" maxlength="80" required /></label><label>管理员邮箱<input v-model="companyForm.admin_email" type="email" required /></label><label>初始密码<input v-model="companyForm.admin_password" type="password" minlength="8" placeholder="至少 8 个字符" required /><small>至少 8 个字符</small></label><button class="primary" type="submit" :disabled="saving==='company'">{{saving==='company'?'开通中…':'确认开通'}}</button></form></div>
  <div v-if="passwordTarget" v-dialog-focus="{close:closePasswordForm,busy:saving==='password'}" class="modal-backdrop" @click.self="saving !== 'password' && closePasswordForm()"><form class="modal" role="dialog" aria-modal="true" aria-labelledby="password-dialog-title" @submit.prevent="updateAdminPassword"><button class="close" type="button" :disabled="saving==='password'" @click="closePasswordForm">关闭</button><h2 id="password-dialog-title">修改管理员密码</h2><p>{{passwordTarget.name}} · {{passwordTarget.email}}</p><p v-if="passwordError" class="error" role="alert">{{passwordError}}</p><label>新密码<input v-model="newPassword" type="password" autocomplete="new-password" minlength="8" maxlength="128" required /><small>8–128 个字符</small></label><label>确认新密码<input v-model="confirmPassword" type="password" autocomplete="new-password" minlength="8" maxlength="128" required /></label><button class="primary" type="submit" :disabled="saving==='password'">{{saving==='password'?'保存中…':'确认修改'}}</button></form></div>
  <div v-if="showProviderForm" v-dialog-focus="{close:closeProviderForm,busy:saving===providerForm.provider}" class="modal-backdrop" @click.self="closeProviderForm"><form class="modal provider-modal" role="dialog" aria-modal="true" aria-labelledby="provider-dialog-title" @submit.prevent="saveProviderForm"><button class="close" type="button" :disabled="saving===providerForm.provider" @click="closeProviderForm">关闭</button><p class="section-kicker">模型配置</p><h2 id="provider-dialog-title">修改 {{ providerForm.display_name }}</h2><p>调整每条任务提交给服务商的印花数量。</p><p v-if="error" class="error" role="alert">{{error}}</p><label>模型标识<input v-model="providerForm.model" maxlength="120" required placeholder="输入服务商提供的模型 ID" /></label><div class="modal-field-grid"><label>单个任务印花图数量<input v-model.number="providerForm.images_per_task" type="number" min="1" max="100" step="1" required /><small>批量快捷操作会按此数量拆成多条独立任务。</small></label></div><div class="modal-tip"><b>结果映射要求</b><span>只有服务商明确保证输出顺序与输入印花一致时才能设为大于 1；不确定时必须保持 1，避免结果关联错图。</span></div><label class="modal-switch"><input v-model="providerForm.enabled" type="checkbox" /> 启用此模型</label><div class="modal-actions"><button class="secondary" type="button" :disabled="saving===providerForm.provider" @click="closeProviderForm">取消</button><button class="primary" type="submit" :disabled="saving===providerForm.provider">{{saving===providerForm.provider?'保存中…':'保存修改'}}</button></div></form></div>
  <div v-if="toast" class="toast" :class="{'toast-error': toastKind === 'error'}" :role="toastKind === 'error' ? 'alert' : 'status'">{{ toast }}</div>
  <footer v-if="!token" class="site-footer">
    <a href="https://beian.miit.gov.cn/" target="_blank" rel="noopener noreferrer">粤ICP备2026142752号-1</a>
  </footer>
</template>

<style scoped>
.content { min-width: 0; }
</style>
