<script setup lang="ts">
import SupplyConfirmDialog from './SupplyConfirmDialog.vue'
import { categorySiteLabel } from './category-sites'
import { shippingInsuranceError, shippingInsuranceSelection } from './tiktok-export'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import axios from 'axios'
import TemplateSelect from './TemplateSelect.vue'
import SupplyPersonalTitles from './SupplyPersonalTitles.vue'
import { SUPPLY_TITLE_MINIMUM, SUPPLY_TITLE_MAXIMUM } from './supply-title-rules'
import SearchableSelect from './SearchableSelect.vue'
import InfringementBadge from './InfringementBadge.vue'
import { titleMarket, titleMarkets, type TitleSite } from './title-markets'
import { dialogFocus as vDialogFocus } from './dialog-focus'
import { createSupplyRequestScope, createSupplySubmissionKeys, emptySupplyStrategy, supplyExpiryInput, supplyExpiryPayload, supplyFileStatus, supplyJobLabels, supplyJobSourceLabels, supplyStageLabels, supplyStrategyPayload, supplyTime, supplyTitleDiagnostics, unfinishedSupplyJob, validateSupplyStrategy, type PersonalTitleDialogMode, type SupplyUsageTask, type SupplyStrategyForm } from './supply-catalog'

const infringementLabels: Record<string, string> = { exclude: '过滤侵权', include: '不过滤侵权', only: '全部侵权' }
const props = defineProps<{ token: string; user: any; initialTab?: string }>()
const emit = defineEmits<{ unauthorized: []; changed: []; expiryLoaded: [number | null] }>()
const api = axios.create({ baseURL: import.meta.env.VITE_API_URL || 'http://localhost:8000' })
const headers = computed(() => ({ Authorization: `Bearer ${props.token}` }))
const context = ref<any>(null)
watch(() => context.value?.user, (account) => {
  if (props.user?.role === 'supply_user' && account?.id === props.user.id && account.supply_expires_at !== undefined) {
    emit('expiryLoaded', account.supply_expires_at)
  }
})
const canViewMaterials = computed(() => context.value?.can_view_materials ?? props.user.role !== 'supply_user')
const workspaceTabs = [{ key: 'strategies', label: '生成策略' }, { key: 'my-titles', label: '我的标题' }, { key: 'jobs', label: '生成记录' }]
const basicTabs = ['materials', 'templates', ...workspaceTabs.map(item => item.key)]
const tab = ref(basicTabs.includes(props.initialTab || '') && (props.initialTab !== 'materials' || canViewMaterials.value) ? props.initialTab! : 'templates'), loading = ref(true), busy = ref(''), error = ref(''), notice = ref('')
const canManage = computed(() => !!context.value?.can_manage)
const canAdmin = computed(() => !!context.value?.can_admin)
const tabs = computed(() => [
  { key: 'templates', label: '货盘模板' }, ...(canViewMaterials.value ? [{ key: 'materials', label: '货盘素材' }] : []),
  ...workspaceTabs,
  ...(canManage.value ? [{ key: 'template-titles', label: '模板标题库' }, { key: 'users', label: '用户与代理' }, { key: 'statistics', label: '数据统计' }] : []),
  ...(canAdmin.value ? [{ key: 'settings', label: 'AI 设置' }] : []),
])
const templates = ref<any[]>([]), catalogs = ref<any[]>([]), materials = ref<any[]>([]), materialTotal = ref(0), materialPage = ref(1), materialPageSize = ref(20)
const templateFilters = ref({ search: '', publicStatus: '' })
const appliedTemplateFilters = ref({ ...templateFilters.value })
const templateGroups = ref<{ id: number; name: string }[]>([])
const activeTemplateGroupId = ref<number | null>(null)
const activeTemplateGroupName = computed(() => templateGroups.value.find(group => group.id === activeTemplateGroupId.value)?.name || '全部模板')
const filteredTemplates = computed(() => templates.value.filter(item => {
  const { search, publicStatus } = appliedTemplateFilters.value
  return (activeTemplateGroupId.value === null || item.group_id === activeTemplateGroupId.value)
    && item.name.toLocaleLowerCase().includes(search.toLocaleLowerCase())
    && (publicStatus === '' || !!item.supply_public === (publicStatus === 'true'))
}))
const materialTemplate = ref<number | null>(null), materialListed = ref('true'), materialSearch = ref('')
const appliedMaterialFilters = ref({ templateId: null as number | null, listed: 'true', search: '' })
const materialResultListed = ref('true')
const materialsLoading = ref(false), materialPages = computed(() => Math.max(1, Math.ceil(materialTotal.value / materialPageSize.value)))
const showListingPicker = ref(false), listingCandidates = ref<any[]>([]), listingTotal = ref(0), listingPage = ref(1)
const listingLoading = ref(false), listingSelectedIds = ref<number[]>([]), listingTemplate = ref<number | null>(null)
const listingSearch = ref(''), listingError = ref(''), listingPageSize = ref(60)
const listingNotice = ref('')
const listingHoverPreview = ref<{ row: any; anchor: DOMRect; left: number; top: number; width: number; height: number } | null>(null)
const listingPages = computed(() => Math.max(1, Math.ceil(listingTotal.value / listingPageSize.value)))
const canListMaterial = (row: any) => !!row.sku && !!row.url && !!row.template_id
const selectableListingIds = computed<number[]>(() => listingCandidates.value.filter(canListMaterial).map(row => row.id))
const strategies = ref<any[]>([]), jobs = ref<any[]>([]), jobsLoading = ref(false), jobsScope = ref('own')
const jobPage = ref(1), jobPageSize = ref(30), jobTotal = ref(0), jobPages = computed(() => Math.max(1, Math.ceil(jobTotal.value / jobPageSize.value)))
const managers = ref<any[]>([])
const agents = ref<any[]>([]), users = ref<any[]>([]), statistics = ref<any>(null)
const userSearch = ref(''), appliedUserSearch = ref(''), usersLoading = ref(false)
const userPage = ref(1), userPageSize = ref(20), userTotal = ref(0)
const userPageSizeOptions = [20, 50, 100, 500, 1000]
const userPages = computed(() => Math.max(1, Math.ceil(userTotal.value / userPageSize.value)))
const usersScope = createSupplyRequestScope()
const aiConfig = ref({ api_key: '', configured: false }), showAiConfig = ref(false), agentForm = ref({ id: null as number | null, name: '' })
const showAgent = ref(false), showUser = ref(false), userEditing = ref<number | null>(null)
const userForm = ref({ name: '', email: '', password: '', agent_id: null as number | null, months: 12, is_active: true, supply_expires_at: '' })
const originalUserExpiry = ref('')
const renewUser = ref<any>(null), renewMonths = ref(12), templateEditing = ref<any>(null), fallbackTitle = ref('')
const showStrategy = ref(false), strategyEditing = ref<number | null>(null), strategyForm = ref<SupplyStrategyForm>(emptySupplyStrategy())
const strategyOptions = ref<any>(null), optionsLoading = ref(false), strategyError = ref(''), dialogError = ref('')
const personalTitlesSite = ref<TitleSite>('MY')
const personalTitleSearch = ref(''), personalTitlePage = ref(1), personalTitlePageSize = ref(20)
const personalTitlesDialog = ref<{ shared: boolean; pick: boolean; template: { id: number; name: string }; site: TitleSite; mode: PersonalTitleDialogMode } | null>(null)
const managingTitles = computed(() => tab.value === 'template-titles' && canManage.value)
const titleWorkspace = computed(() => managingTitles.value || tab.value === 'my-titles')
const syncSelection = ref<number[]>([])
const strategySync = ref(false)
const personalTitleCount = ref<number | null>(null), titleCountError = ref(''), titleCountRevision = ref(0)
const strategyCatalogs = computed(() => catalogs.value.filter(catalog => catalog.site === strategyForm.value.title_site))
const usageMaterial = ref<any>(null), usage = ref<SupplyUsageTask[]>([]), usageLoading = ref(false), jobDetail = ref<any>(null)
const jobLinks = computed(() => (jobDetail.value?.links || jobDetail.value?.drafts || []).map((row: any) => ({ ...row, diagnostics: supplyTitleDiagnostics(row) })))
const jobFallbackCount = computed(() => jobLinks.value.filter((row: any) => row.diagnostics.isFallback).length)
const usagePage = ref(1), usageTotal = ref(0), usageError = ref(''), usageRetryPage = ref(1), usagePageSize = 20
const usagePages = computed(() => Math.max(1, Math.ceil(usageTotal.value / usagePageSize)))
const usageScope = createSupplyRequestScope(), statisticsScope = createSupplyRequestScope()
const preview = ref<any>(null), selectedMaterialIds = ref<number[]>([])
const publicTemplates = computed(() => templates.value.filter(item => item.supply_public))
const matchedTitleTemplates = computed(() => {
  const search = personalTitleSearch.value.trim().toLocaleLowerCase()
  return publicTemplates.value.filter(item => item.name.toLocaleLowerCase().includes(search))
})
const allMatched = computed(() => matchedTitleTemplates.value.length > 0 &&
  matchedTitleTemplates.value.every(item => syncSelection.value.includes(item.id)))
const syncDialog = ref<{ ids: number[]; enabled: boolean; site: TitleSite } | null>(null)
watch([tab, personalTitlesSite, personalTitleSearch, () => props.token], () => {
  syncSelection.value = []
  syncDialog.value = null
})
function openSyncDialog(enabled: boolean) {
  dialogError.value = ''
  syncDialog.value = { ids: [...syncSelection.value], enabled, site: personalTitlesSite.value }
}
function closeSyncDialog() {
  if (!busy.value) syncDialog.value = null
}
function titleStats(item: any) { return item.title_stats?.[personalTitlesSite.value] }
function lastChange(item: any) {
  const change = item.title_changes?.[personalTitlesSite.value]
  return change ? `${change.updated_by} · ${supplyTime(change.updated_at)}` : '—'
}
async function setSync(ids: number[], enabled: boolean, site = personalTitlesSite.value) {
  const label = enabled ? '开启' : '关闭'
  await action('sync-titles', async () => {
    const { data } = await api.put('/supply/title-sync-settings', { site, template_ids: ids, enabled }, { headers: headers.value })
    syncDialog.value = null
    syncSelection.value = []
    titleCountRevision.value++
    await loadTemplates()
    notice.value = `${titleMarket(site).siteName} · 已${label}同步，更新 ${data.changed} 个模板`
  })
}
const personalTitlePages = computed(() => Math.max(1, Math.ceil(matchedTitleTemplates.value.length / personalTitlePageSize.value)))
const visibleTitleTemplates = computed(() => {
  const start = (personalTitlePage.value - 1) * personalTitlePageSize.value
  return matchedTitleTemplates.value.slice(start, start + personalTitlePageSize.value)
})
watch([personalTitleSearch, personalTitlePageSize, personalTitlesSite], () => { personalTitlePage.value = 1 })
watch(personalTitlePages, pages => { personalTitlePage.value = Math.min(personalTitlePage.value, pages) })
const selectedTemplate = computed(() => templates.value.find(item => item.id === strategyForm.value.template_id))
const titleShortage = computed(() => personalTitleCount.value === null ? 0 :
  Math.max(0, strategyForm.value.link_count - personalTitleCount.value))
const categoryAttributes = computed<any[]>(() => strategyOptions.value?.attributes_by_category?.[strategyForm.value.category_name] || [])
const expectedRows = computed(() => Math.max(1, selectedTemplate.value?.sizes?.length || 1) * Number(strategyForm.value.sku_count || 0) * Number(strategyForm.value.link_count || 0))
const myActiveJob = computed(() => jobs.value.some(item => (!item.user_id || item.user_id === props.user.id) && unfinishedSupplyJob(item)))
const jobPollInterval = computed(() => jobs.value.some(unfinishedSupplyJob) ? 5000 : 30000)
const submissionKeys = createSupplySubmissionKeys(() => crypto.randomUUID())
let pollTimer: ReturnType<typeof setInterval> | undefined
let templatePollTimer: ReturnType<typeof setInterval> | undefined
const templateClock = ref(Date.now())
const templatesScope = createSupplyRequestScope()
let managerRequest = 0, agentRequest = 0
let stopped = false, materialRequest = 0, listingRequest = 0, optionsRequest = 0, jobRequest = 0, accessRefreshing = false
const pollingAbort = new AbortController()
watch(strategyCatalogs, available => {
  if (strategyForm.value.category_catalog_id && !available.some(catalog => catalog.id === strategyForm.value.category_catalog_id)) {
    optionsRequest++
    strategyForm.value.category_catalog_id = null
    strategyForm.value.category_name = ''
    strategyForm.value.attributes = {}
    strategyForm.value.shipping_insurance = null
    strategyOptions.value = null
    optionsLoading.value = false
    strategyError.value = ''
  }
}, { flush: 'sync' })
watch(() => [showStrategy.value, strategyForm.value.title_mode, strategyForm.value.template_id,
  strategyForm.value.title_site, titleCountRevision.value, props.token] as const,
async ([open, mode, templateId, site], _, onCleanup) => {
  personalTitleCount.value = null
  titleCountError.value = ''
  if (!open || mode !== 'my_titles' || !templateId) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const { data } = await api.get(`/supply/templates/${templateId}/title-availability`, {
      headers: headers.value, params: { site }, signal: controller.signal,
    })
    if (!controller.signal.aborted) { personalTitleCount.value = data.available_count; strategySync.value = data.sync_enabled }
  } catch (e) {
    if (!controller.signal.aborted) titleCountError.value = fail(e, '加载个人标题数量失败')
  }
})
function openPersonalTitles(template: { id: number; name: string }, site: TitleSite, mode: PersonalTitleDialogMode, pick = false) {
  personalTitlesDialog.value = { template, site, mode, shared: managingTitles.value, pick }
}
function refreshPersonalTitles() {
  titleCountRevision.value++
  if (titleWorkspace.value) void refreshVisibleTemplates()
}
function startJobPolling() {
  if (pollTimer !== undefined) clearInterval(pollTimer)
  pollTimer = setInterval(() => { if (props.token && !document.hidden) void loadJobs(true) }, jobPollInterval.value)
}
watch(jobPollInterval, () => {
  if (!stopped && pollTimer !== undefined) startJobPolling()
})
const list = (data: any): any[] => Array.isArray(data) ? data : data?.items || []
function fail(e: any, fallback = '请求失败，请重试') {
  if (e.response?.status === 401) emit('unauthorized')
  if (e.response?.status === 403) void reconcileAccess()
  const detail = e.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map((item:any)=>`${({name:'名称',email:'邮箱',password:'密码',months:'有效期月数',supply_expires_at:'到期时间',price:'售价',stock:'库存',agent_id:'代理',category_name:'商品类目',template_id:'产品模板'} as Record<string,string>)[item.loc?.at(-1)] || '输入'}：${item.msg}`).join('；')
  return e.message === 'Network Error' ? '网络连接失败，请重试' : e.message || fallback
}
function clearManagementCache() {
  templatesScope.invalidate()
  closeUsage(); statisticsScope.invalidate(); usersScope.invalidate(); usersLoading.value=false
  materialRequest++; listingRequest++; jobRequest++; jobsLoading.value=false; managerRequest++; agentRequest++
  showListingPicker.value=false; listingCandidates.value=[]; listingSelectedIds.value=[]; listingTotal.value=0
  managers.value=[]; users.value=[]; agents.value=[]; statistics.value=null; materials.value=[]; jobs.value=[]
  templates.value=[]; templateGroups.value=[]; activeTemplateGroupId.value=null; selectedMaterialIds.value=[]; materialTotal.value=0; jobTotal.value=0
  showUser.value=false; showAgent.value=false; renewUser.value=null; templateEditing.value=null; usageMaterial.value=null; jobDetail.value=null; preview.value=null
  personalTitlesDialog.value=null
  personalTitleSearch.value=''; personalTitlePage.value=1
  aiConfig.value={api_key:'',configured:false}; showAiConfig.value=false; jobsScope.value='own'; jobPage.value=1
  userPage.value=1; userTotal.value=0; userSearch.value=''; appliedUserSearch.value=''
  materialListed.value='true'; appliedMaterialFilters.value.listed='true'; materialResultListed.value='true'; tab.value='templates'
}
watch(canViewMaterials, allowed => {
  if (allowed) return
  materialRequest++; materials.value=[]; materialTotal.value=0; selectedMaterialIds.value=[]; materialsLoading.value=false
  closeUsage(); preview.value=null
  if (tab.value==='materials') tab.value='templates'
})
watch(canManage, allowed => {
  if (!allowed) { closeUsage(); statisticsScope.invalidate(); statistics.value=null; usersScope.invalidate(); usersLoading.value=false; agentRequest++ }
}, { flush: 'sync' })
watch(() => [props.token, props.user.id, props.user.company_id], () => {
  templatesScope.invalidate()
  personalTitlesDialog.value=null
  closeUsage(); statisticsScope.invalidate(); statistics.value=null; usersScope.invalidate(); usersLoading.value=false; agentRequest++
}, { flush: 'sync' })
async function reconcileAccess() {
  if (stopped || accessRefreshing) return
  accessRefreshing=true
  try {
    const {data}=await api.get('/supply/context',{headers:headers.value})
    if (stopped) return
    const lostManagement=canManage.value && !data.can_manage
    context.value=data
    if (lostManagement) { clearManagementCache(); await Promise.allSettled([loadTemplates(),loadMaterials(),loadJobs(true)]) }
  } catch(e:any) {
    if (!stopped) { context.value=null; clearManagementCache(); if(e.response?.status===401) emit('unauthorized') }
  } finally { accessRefreshing=false }
}
async function action(key: string, work: () => Promise<void>) {
  if (busy.value) return
  busy.value = key; error.value = ''; notice.value = ''; dialogError.value = ''
  try { await work() } catch (e: any) { error.value = fail(e); dialogError.value = error.value }
  finally { busy.value = '' }
}
function imageUrl(url: string) { return url?.startsWith('/') ? `${api.defaults.baseURL}${url}` : url }
function templateLabel(id: number) { return templates.value.find(item => item.id === id)?.name || `模板 #${id}` }
function catalogLabel(type: string) { return type === 'tiktok_cross_border' ? '跨境店' : '本土店' }
function strategyCatalogLabel(catalogId: number) {
  const catalog = catalogs.value.find(item => item.id === catalogId)
  return catalog ? `${catalog.name}（${catalogLabel(catalog.template_type)} · ${categorySiteLabel(catalog.site)}）` : '—'
}
function progressLabel(job: any) {
  if (typeof job.progress === 'string') return job.progress
  if (typeof job.progress === 'number') return `${job.progress}%`
  if (job.progress && typeof job.progress === 'object') {
    if (job.progress.links_total !== undefined) return `链接 ${job.progress.links_done || 0}/${job.progress.links_total}`
    return Object.entries(job.progress).map(([key, value]) => `${({links: '链接', titles: '标题', completed: '已处理', total: '总数'} as Record<string,string>)[key] || key} ${value}`).join(' · ')
  }
  return ''
}
function accountStatus(item: any) {
  if (!item.is_active) return '已停用'
  if (item.expired || (item.supply_expires_at && new Date(item.supply_expires_at).getTime() <= Date.now())) return '已到期'
  return '使用中'
}
function canDownload(job: any) { return supplyFileStatus(job) === '可下载' }
async function loadTemplates() {
  const request = templatesScope.start()
  const [templateResponse, groupResponse] = await Promise.all([
    api.get('/supply/templates', { headers: headers.value, signal: request.signal,
      params: { include_title_counts: titleWorkspace.value || undefined } }),
    api.get('/supply/template-groups', { headers: headers.value, signal: request.signal }),
  ])
  if (stopped || !request.isCurrent()) return
  templates.value = list(templateResponse.data)
  templateGroups.value = list(groupResponse.data)
  templateClock.value = Date.now()
}
async function refreshVisibleTemplates() {
  templateClock.value = Date.now()
  if (stopped || !props.token || document.hidden || !['templates', 'my-titles', 'template-titles'].includes(tab.value) || loading.value || busy.value) return
  try { await loadTemplates() }
  catch (e: any) {
    if (!stopped && !axios.isCancel(e)) error.value = fail(e, '刷新模板失败')
  }
}
async function searchTemplates() {
  const filters = { ...templateFilters.value, search: templateFilters.value.search.trim() }
  await action('template-search', async () => {
    await loadTemplates()
    appliedTemplateFilters.value = filters
  })
}
async function searchMaterials() {
  appliedMaterialFilters.value = { templateId: materialTemplate.value, listed: materialListed.value, search: materialSearch.value.trim() }
  await loadMaterials(true)
}
async function loadMaterials(reset = false, preserveSelection = false) {
  if (!canViewMaterials.value) return
  if (reset) materialPage.value = 1
  const request = ++materialRequest
  const filters = { ...appliedMaterialFilters.value }
  materialsLoading.value = true
  try {
    const { data } = await api.get('/supply/materials', { headers: headers.value, params: {
      template_id: filters.templateId || undefined,
      listed: filters.listed === 'true', search: filters.search || undefined,
      page: materialPage.value, page_size: materialPageSize.value,
    } })
    if (stopped || request !== materialRequest || !canViewMaterials.value) return
    materials.value = list(data); materialTotal.value = data.total ?? materials.value.length
    materialResultListed.value = filters.listed
    selectedMaterialIds.value = preserveSelection ? selectedMaterialIds.value.filter(id => materials.value.some(item => item.id === id)) : []
    if (materialPage.value > materialPages.value) { materialPage.value = materialPages.value; await loadMaterials() }
  } catch (e: any) { if (!stopped && request === materialRequest) error.value = fail(e, '加载素材失败') }
  finally { if (request === materialRequest) materialsLoading.value = false }
}
function refreshVisibleMaterials() {
  if (!stopped && props.token && !document.hidden && tab.value === 'materials'
    && !loading.value && !materialsLoading.value && canViewMaterials.value) void loadMaterials(false, true)
}
async function loadStrategies() { strategies.value = list((await api.get('/supply/strategies', { headers: headers.value })).data) }
const selectedJobs = ref(new Set<number>())
const deletableJob = (row: { state: string }) => ['completed', 'failed', 'cancelled'].includes(row.state)
const pageJobIds = computed<number[]>(() => jobs.value.filter(deletableJob).map(row => row.id))
const pageJobCount = computed(() => pageJobIds.value.filter(id => selectedJobs.value.has(id)).length)
const pageChecked = computed(() => pageJobCount.value > 0 && pageJobCount.value === pageJobIds.value.length)
watch([tab, jobsScope, () => props.token], () => selectedJobs.value.clear())

function togglePageJobs() {
  const checked = pageChecked.value
  for (const id of pageJobIds.value) {
    if (checked) selectedJobs.value.delete(id)
    else selectedJobs.value.add(id)
  }
}

function requestJobDeletion(ids: number[]) {
  if (!ids.length || busy.value) return
  const scope = jobsScope.value
  pendingAction.value = {
    title: ids.length === 1 ? '删除生成记录' : '批量删除生成记录',
    summary: ids.length === 1 ? `确定删除任务 #${ids[0]} 的生成记录吗？` : `确定删除选中的 ${ids.length} 条生成记录吗？`,
    confirmLabel: '确认删除',
    run: () => action('delete-job-records', async () => {
      try {
        const { data } = await api.post('/supply/jobs/batch-delete', { ids, scope }, { headers: headers.value })
        for (const id of ids) selectedJobs.value.delete(id)
        notice.value = `已删除 ${data.deleted} 条生成记录`
      } catch (e: any) {
        if ([404, 409].includes(e.response?.status)) selectedJobs.value.clear()
        throw e
      } finally {
        await loadJobs()
      }
    }),
  }
}

async function loadJobs(silent = false): Promise<void> {
  if (stopped || (silent && jobsLoading.value)) return
  const request=++jobRequest
  jobsLoading.value = true
  try {
    const { data } = await api.get('/supply/jobs', { headers: headers.value, params: { scope: canManage.value ? jobsScope.value : 'own', page:jobPage.value, page_size:jobPageSize.value }, signal: pollingAbort.signal })
    if (stopped || request!==jobRequest) return
    jobs.value = list(data)
    jobTotal.value = data.total ?? jobs.value.length
    if (jobPage.value > jobPages.value) {
      jobPage.value = jobPages.value
      return loadJobs()
    }
    if (jobDetail.value) jobDetail.value = { ...jobDetail.value, ...jobs.value.find(item => item.id === jobDetail.value.id) }
  } catch (e: any) { if (!stopped && (!silent || [401,403].includes(e.response?.status))) error.value = fail(e, '加载生成记录失败') }
  finally { if (request === jobRequest) jobsLoading.value = false }
}
async function loadManagers() {
  const request = ++managerRequest
  const { data } = await api.get('/supply/managers', { headers: headers.value })
  if (!stopped && canManage.value && request === managerRequest) managers.value = list(data)
}
async function loadUsersAndManagers() {
  const results = await Promise.allSettled([loadUsers(), loadManagers()])
  const failure = results.find(item => item.status === 'rejected') as PromiseRejectedResult | undefined
  if (failure) throw failure.reason
}
async function loadUsers() {
  const request = ++agentRequest
  const results = await Promise.allSettled([
    api.get('/supply/agents', { headers: headers.value }).then(({ data }) => {
      if (!stopped && canManage.value && request === agentRequest) agents.value = list(data)
    }),
    loadUserPage(),
  ])
  const failure = results.find(item => item.status === 'rejected') as PromiseRejectedResult | undefined
  if (failure) throw failure.reason
}
async function loadUserPage(page = userPage.value) {
  if (!canManage.value || stopped) return
  const request = usersScope.start()
  usersLoading.value = true
  try {
    const { data } = await api.get('/supply/users', { headers: headers.value, signal: request.signal,
      params: { page, page_size: userPageSize.value, search: appliedUserSearch.value || undefined } })
    if (!request.isCurrent() || stopped || !canManage.value) return
    const pages = Math.max(1, Math.ceil(data.total / userPageSize.value))
    if (page > pages) { await loadUserPage(pages); return }
    users.value = list(data); userTotal.value = data.total; userPage.value = page
  } catch (e) { if (request.isCurrent() && !stopped) throw e }
  finally { if (request.isCurrent()) usersLoading.value = false }
}
async function searchUsers() {
  appliedUserSearch.value = userSearch.value.trim()
  await action('user-search', () => loadUserPage(1))
}
async function loadSettings() {
  const { data } = await api.get('/supply/ai-config', { headers: headers.value })
  aiConfig.value = { api_key: '', configured: !!data.configured }
}
async function loadStatistics() {
  const request = statisticsScope.start()
  try {
    const { data } = await api.get('/supply/statistics', { headers: headers.value, signal: request.signal })
    if (request.isCurrent() && !stopped && canManage.value) statistics.value = data
  } catch (e) { if (request.isCurrent() && !stopped) throw e }
}
async function reload() {
  loading.value = true; error.value = ''
  const managedBefore=canManage.value
  try {
    context.value = (await api.get('/supply/context', { headers: headers.value })).data
    if (!canManage.value && (managedBefore || !basicTabs.includes(tab.value))) clearManagementCache()
    if (!tabs.value.some(item => item.key===tab.value)) tab.value=canViewMaterials.value?'materials':'templates'
    const results = await Promise.allSettled([loadTemplates(), api.get('/supply/catalogs', { headers: headers.value }).then(result => { catalogs.value = list(result.data) }), loadStrategies(), loadJobs(), loadMaterials(), ...(tab.value === 'users' && canManage.value ? [loadUsersAndManagers()] : [])])
    const failure = results.find(result => result.status === 'rejected') as PromiseRejectedResult | undefined
    if (failure) throw failure.reason
  } catch (e: any) { error.value = fail(e) }
  finally { loading.value = false }
}
watch(tab, value => {
  closeUsage(); statisticsScope.invalidate()
  error.value = ''; notice.value = ''
  if (value === 'users') void action('load-users', loadUsersAndManagers)
  if (value === 'statistics') void action('load-statistics', loadStatistics)
  if (value === 'settings') void action('load-settings', loadSettings)
  if (value === 'jobs') void loadJobs()
  if (value === 'materials') refreshVisibleMaterials()
  if (titleWorkspace.value) void refreshVisibleTemplates()
}, { flush: 'sync' })
async function toggleListing(row: any) {
  await action(`material-${row.id}`, async () => {
    await api.patch(`/supply/materials/${row.id}`, { supply_listed: !row.supply_listed }, { headers: headers.value })
    notice.value = row.supply_listed ? '素材已下架，已提交任务继续使用快照。' : '素材已重新上架。'
    await Promise.all([loadMaterials(), loadTemplates()]); emit('changed')
  })
}
async function batchListing(listed: boolean) {
  if (!selectedMaterialIds.value.length) return
  await action('batch-listing', async () => {
    await api.patch('/supply/materials/batch', { material_ids: [...selectedMaterialIds.value], supply_listed: listed }, { headers: headers.value })
    await Promise.all([loadMaterials(), loadTemplates()]); emit('changed')
    notice.value = listed ? '所选素材已重新上架。' : '所选素材已下架，已提交任务继续使用快照。'
  })
}
function closeListingPicker() {
  if (busy.value) return
  showListingPicker.value=false; listingRequest++; listingSelectedIds.value=[]
}
function showListingHoverPreview(row: any, event: PointerEvent) {
  if (event.pointerType !== 'mouse' || !row.url) return
  const target = event.currentTarget as HTMLElement
  const image = target.querySelector('img')
  positionListingHoverPreview(row, target.getBoundingClientRect(), (image?.naturalWidth || 1) / (image?.naturalHeight || 1))
}
function positionListingHoverPreview(row: any, rect: DOMRect, ratio: number) {
  const imageWidth = Math.min(350, window.innerWidth - 34, Math.min(470, window.innerHeight - 34) * ratio)
  const width = imageWidth + 10, height = imageWidth / ratio + 10
  const left = rect.right + 12 + width <= window.innerWidth - 12 ? rect.right + 12 : rect.left - width - 12
  listingHoverPreview.value = { row, anchor: rect, width, height,
    left: Math.max(12, Math.min(left, window.innerWidth - width - 12)),
    top: Math.max(12, Math.min(rect.top, window.innerHeight - height - 12)) }
}
function resizeListingHoverPreview(event: Event) {
  const preview = listingHoverPreview.value, image = event.currentTarget as HTMLImageElement
  if (preview && image.naturalWidth && image.naturalHeight) {
    positionListingHoverPreview(preview.row, preview.anchor, image.naturalWidth / image.naturalHeight)
  }
}
function clearListingHoverPreview() { listingHoverPreview.value = null }
watch(showListingPicker, clearListingHoverPreview)
async function openListingPicker() {
  if (!canManage.value || busy.value) return
  listingTemplate.value=null; listingSearch.value=''
  listingCandidates.value=[]; listingTotal.value=0; listingSelectedIds.value=[]
  listingError.value=''; listingNotice.value=''; dialogError.value=''; showListingPicker.value=true
  await loadListingCandidates(true)
}
async function loadListingCandidates(reset = false) {
  if (!showListingPicker.value || !canManage.value) return
  clearListingHoverPreview()
  if (reset) listingPage.value=1
  const request=++listingRequest
  listingLoading.value=true; listingError.value=''; listingSelectedIds.value=[]; listingCandidates.value=[]
  try {
    const {data}=await api.get('/supply/materials',{headers:headers.value,params:{
      source:'library', template_id:listingTemplate.value || undefined,
      search:listingSearch.value.trim() || undefined,
      page:listingPage.value, page_size:listingPageSize.value,
    }})
    if (stopped || request!==listingRequest || !canManage.value) return
    listingCandidates.value=list(data); listingTotal.value=data.total ?? listingCandidates.value.length
    if (listingPage.value>listingPages.value) { listingPage.value=listingPages.value; await loadListingCandidates() }
  } catch(e:any) {
    if (!stopped && request===listingRequest) listingError.value=fail(e,'加载素材库失败')
  } finally { if (request===listingRequest) listingLoading.value=false }
}
async function listSelectedMaterials() {
  if (!listingSelectedIds.value.length || listingLoading.value) return
  await action('list-selected', async () => {
    listingError.value=''; listingNotice.value=''; clearListingHoverPreview()
    const ids=[...listingSelectedIds.value]
    const {data}=await api.patch('/supply/materials/batch',{material_ids:ids,supply_listed:true},{headers:headers.value})
    listingCandidates.value=listingCandidates.value.filter(row=>!ids.includes(row.id))
    listingTotal.value=Math.max(0,listingTotal.value-data.count); listingSelectedIds.value=[]
    listingNotice.value=`已上架 ${data.count} 条素材。`; notice.value=listingNotice.value
    materialListed.value='true'
    appliedMaterialFilters.value.listed='true'
    const refreshed=await Promise.allSettled([loadListingCandidates(),loadMaterials(true),loadTemplates()])
    const refreshFailure=refreshed.find(result=>result.status==='rejected') as PromiseRejectedResult | undefined
    if (refreshFailure) listingError.value=[listingError.value, `刷新数据失败：${fail(refreshFailure.reason)}`].filter(Boolean).join('；')
    emit('changed')
  })
}
function closeUsage() {
  usageScope.invalidate(); usageMaterial.value=null; usage.value=[]; usageLoading.value=false
  usagePage.value=1; usageTotal.value=0; usageError.value=''; usageRetryPage.value=1
}
async function showUsage(row: any) {
  closeUsage(); usageMaterial.value=row
  await loadUsage(1)
}
async function loadUsage(page: number) {
  if (!usageMaterial.value || usageLoading.value || stopped) return
  const identity = usageMaterial.value.id
  const request = usageScope.start()
  usageLoading.value=true; usageError.value=''; usageRetryPage.value=page
  try {
    const { data } = await api.get(`/supply/materials/${identity}/usage`, {
      headers: headers.value, params: { page, page_size: usagePageSize }, signal: request.signal,
    })
    if (request.isCurrent() && !stopped) {
      usage.value=data.items; usageTotal.value=data.total; usagePage.value=data.page
    }
  } catch (e: any) {
    if (request.isCurrent() && !stopped) usageError.value=fail(e, '加载使用记录失败，请重试')
  } finally { if (request.isCurrent()) usageLoading.value=false }
}
async function togglePublic(row: any) {
  await action(`template-${row.id}`, async () => {
    await api.patch(`/supply/templates/${row.id}`, { supply_public: !row.supply_public }, { headers: headers.value })
    await loadTemplates(); emit('changed'); notice.value = row.supply_public ? '模板已取消公开，已提交任务继续使用快照。' : '模板已公开。'
  })
}
function editFallback(row: any) { templateEditing.value = row; fallbackTitle.value = row.supply_fallback_title || ''; dialogError.value = '' }
async function saveFallback() {
  const title = fallbackTitle.value.trim().replace(/\s+/g, ' ')
  if (title.length < SUPPLY_TITLE_MINIMUM || title.length > SUPPLY_TITLE_MAXIMUM || !/^[\x20-\x7E]+$/.test(title)) { dialogError.value = '请填写 25–230 个字符的英文商品基础标题'; return }
  await action('fallback', async () => {
    await api.patch(`/supply/templates/${templateEditing.value.id}`, { supply_fallback_title: title }, { headers: headers.value })
    templateEditing.value = null; await loadTemplates(); emit('changed'); notice.value = '兜底基础标题已保存。'
  })
}
async function loadStrategyOptions(preserve = false) {
  const request = ++optionsRequest
  strategyOptions.value = null; optionsLoading.value = true; strategyError.value = ''
  if (!preserve) { strategyForm.value.category_name = ''; strategyForm.value.attributes = {}; strategyForm.value.shipping_insurance = null }
  const catalogId = strategyForm.value.category_catalog_id
  try {
    if (catalogId) {
      const { data } = await api.get(`/supply/catalogs/${catalogId}/options`, { headers: headers.value })
      if (request === optionsRequest && showStrategy.value) {
        strategyOptions.value = data
        strategyForm.value.shipping_insurance = shippingInsuranceSelection(data, preserve ? strategyForm.value.shipping_insurance : null)
      }
    }
  } catch (e: any) { if (request === optionsRequest) strategyError.value = fail(e, '加载类目选项失败') }
  finally { if (request === optionsRequest) optionsLoading.value = false }
}
function editStrategy(row?: any) {
  optionsRequest++
  optionsLoading.value = false
  strategyEditing.value = row?.id || null
  strategyForm.value = row ? supplyStrategyPayload({ ...emptySupplyStrategy(), ...row, infringement_filter: row.infringement_filter ?? 'include', attributes: Object.fromEntries(Object.entries(row.attributes || {}).map(([key,value])=>[key, Array.isArray(value) ? value.join(', ') : String(value)])) }) : emptySupplyStrategy()
  strategyError.value = ''; showStrategy.value = true
  if (strategyForm.value.category_catalog_id) void loadStrategyOptions(true)
  else strategyOptions.value = null
}
async function saveStrategy() {
  if (!strategyCatalogs.value.some(catalog => catalog.id === strategyForm.value.category_catalog_id)) {
    strategyError.value = '请选择标题词库站点对应的类目库'
    return
  }
  strategyError.value = validateSupplyStrategy(strategyForm.value, selectedTemplate.value?.sizes?.length || 1, categoryAttributes.value)
  if (!strategyError.value) strategyError.value = shippingInsuranceError(strategyForm.value.shipping_insurance, strategyOptions.value)
  if (strategyError.value) return
  if (!strategyOptions.value?.categories?.some((category: any) => category.name === strategyForm.value.category_name)) { strategyError.value = '商品类目已不可用，请重新选择'; return }
  if (!publicTemplates.value.some(item => item.id === strategyForm.value.template_id)) { strategyError.value = '产品模板已取消公开，请重新选择'; return }
  await action('strategy', async () => {
    const form = { ...supplyStrategyPayload(strategyForm.value), attributes: Object.fromEntries(categoryAttributes.value.filter(field => strategyForm.value.attributes[field.field]?.trim()).map(field => [field.field, strategyForm.value.attributes[field.field].trim()])) }
    try {
      if (strategyEditing.value) await api.patch(`/supply/strategies/${strategyEditing.value}`, form, { headers: headers.value })
      else await api.post('/supply/strategies', form, { headers: headers.value })
    } catch (e: any) { strategyError.value = fail(e); throw e }
    showStrategy.value = false; await loadStrategies(); notice.value = '策略已保存。'
  })
}
const pendingAction = ref<{
  title: string; summary: string; effect?: string; confirmLabel: string; run: () => Promise<void>
} | null>(null)
watch([tab, () => props.token], () => { pendingAction.value = null })

async function confirmAction() {
  const pending = pendingAction.value
  if (!pending || busy.value) return
  await pending.run()
  if (pendingAction.value === pending) pendingAction.value = null
}

function deleteStrategy({ id, name }: { id: number; name: string }) {
  pendingAction.value = {
    title: '删除生成策略', summary: `确定删除策略“${name}”吗？`,
    effect: '删除后无法恢复，历史生成任务会保留。', confirmLabel: '确认删除',
    run: () => action('delete-strategy', async () => {
      await api.delete(`/supply/strategies/${id}`, { headers: headers.value })
      await loadStrategies()
    }),
  }
}
async function submitStrategy(row: any) {
  await action(`submit-${row.id}`, async () => {
    await api.post('/supply/jobs', { strategy_id: row.id, idempotency_key: submissionKeys.forStrategy(row.id) }, { headers: headers.value })
    submissionKeys.complete(); jobPage.value=1; jobsScope.value='own'; await loadJobs(); tab.value = 'jobs'; notice.value = '任务已提交，后台完成后可在这里下载 Excel。'
  })
}
function cancelJob({ id }: { id: number }) {
  pendingAction.value = {
    title: '取消生成任务', summary: `确定取消生成任务 #${id} 吗？`,
    effect: '取消后任务不会自动恢复。', confirmLabel: '确认取消任务',
    run: () => action(`cancel-${id}`, async () => {
      await api.post(`/supply/jobs/${id}/cancel`, {}, { headers: headers.value })
      await loadJobs()
    }),
  }
}
async function viewJob(row: any) {
  await action('job-detail', async () => { jobDetail.value = (await api.get(`/supply/jobs/${row.id}`, { headers: headers.value })).data })
}
async function downloadSupplyWorkbook(path: string, filename: string, params?: { site: TitleSite }) {
  try {
    const { data } = await api.get(path, { headers: headers.value, params, responseType: 'blob' })
    const url = URL.createObjectURL(data), link = document.createElement('a')
    link.href = url; link.download = filename; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (e: any) {
    if (e.response?.data instanceof Blob) {
      try { e.response.data = JSON.parse(await e.response.data.text()) } catch { /* 保留请求错误。 */ }
    }
    throw e
  }
}
async function downloadJob(row: any) {
  await action(`download-${row.id}`, async () => {
    await downloadSupplyWorkbook(`/supply/jobs/${row.id}/download`, row.filename)
    row.downloaded = true
    const listedJob = jobs.value.find(item => item.id === row.id)
    if (listedJob) listedJob.downloaded = true
    if (jobDetail.value?.id === row.id) jobDetail.value.downloaded = true
    notice.value = '下载已开始，文件可下载期限为生成后 7 天。'
  })
}
async function exportPersonalTitles(template: { id: number; name: string }, site: TitleSite) {
  await action(`export-titles-${template.id}`, async () => {
    await downloadSupplyWorkbook(`/supply/templates/${template.id}/${managingTitles.value ? 'template-titles' : 'my-titles'}/export`,
      `${managingTitles.value ? '模板标题' : '个人标题'}_${site}_${template.name}.xlsx`, { site })
  })
}
function editAgent(row?: any) { agentForm.value = { id: row?.id || null, name: row?.name || '' }; dialogError.value = ''; showAgent.value = true }
async function saveAgent() {
  if (!agentForm.value.name.trim()) { dialogError.value = '请填写代理名称'; return }
  await action('agent', async () => {
    if (agentForm.value.id) await api.patch(`/supply/agents/${agentForm.value.id}`, { name: agentForm.value.name.trim() }, { headers: headers.value })
    else await api.post('/supply/agents', { name: agentForm.value.name.trim() }, { headers: headers.value })
    showAgent.value = false; await loadUsers(); notice.value = '代理已保存。'
  })
}
async function toggleUserMatrix(row:any) {
  const enabled=!row.matrix_enabled
  await action(`matrix-${row.id}`, async()=>{
    const {data}=await api.put(`/supply/users/${row.id}/matrix`, {enabled,expected_revision:row.matrix_revision}, {headers:headers.value})
    users.value=users.value.map(item=>item.id===row.id?data:item)
    notice.value=`${row.name} 的矩阵权限已${enabled?'开启':'关闭'}。`
  })
}
function editUser(row?: any) {
  userEditing.value = row?.id || null
  originalUserExpiry.value = supplyExpiryInput(row?.supply_expires_at)
  userForm.value = { name: row?.name || '', email: row?.email || '', password: '', agent_id: row?.agent_id || null, months: 12, is_active: row?.is_active ?? true, supply_expires_at: originalUserExpiry.value }
  dialogError.value = ''; showUser.value = true
}
async function saveUser() {
  const form = userForm.value
  if (!form.name.trim() || !form.email.trim() || !form.agent_id || (!userEditing.value && !form.password)) { dialogError.value = '请填写姓名、邮箱、密码并选择代理'; return }
  if (!userEditing.value && (!Number.isInteger(form.months) || form.months < 1)) { dialogError.value = '使用有效期必须为正整数月'; return }
  const expiry = userEditing.value ? supplyExpiryPayload(form.supply_expires_at) : null
  if (userEditing.value && !expiry) { dialogError.value = '请选择有效的到期时间（香港时间）'; return }
  await action('user', async () => {
    if (userEditing.value) await api.patch(`/supply/users/${userEditing.value}`, { name: form.name.trim(), email: form.email.trim(), agent_id: form.agent_id, ...(form.password ? { password: form.password } : {}), ...(form.supply_expires_at !== originalUserExpiry.value ? { supply_expires_at: expiry } : {}) }, { headers: headers.value })
    else await api.post('/supply/users', { name: form.name.trim(), email: form.email.trim(), password: form.password, agent_id: form.agent_id, months: form.months }, { headers: headers.value })
    showUser.value = false; userForm.value.password = ''; await loadUsers(); notice.value = '货盘用户已保存。'
  })
}
function toggleUser({ id, name, is_active }: { id: number; name: string; is_active: boolean }) {
  const run = () => action(`user-${id}`, async () => {
    await api.patch(`/supply/users/${id}`, { is_active: !is_active }, { headers: headers.value })
    await loadUsers()
    notice.value = is_active ? '账号已停用。' : '账号已恢复；到期时间不变。'
  })
  if (!is_active) return run()
  pendingAction.value = {
    title: '停用用户', summary: `确定停用用户“${name}”吗？`,
    effect: '该用户未完成的任务将被取消，停用期间无法下载文件。', confirmLabel: '确认停用', run,
  }
}
async function renew() {
  if (!Number.isInteger(renewMonths.value) || renewMonths.value < 1) { dialogError.value = '续期月数必须为正整数'; return }
  await action('renew', async () => {
    await api.post(`/supply/users/${renewUser.value.id}/renew`, { months: renewMonths.value }, { headers: headers.value })
    renewUser.value = null; await loadUsers(); notice.value = '账号已续期；人工停用状态保持不变。'
  })
}
function openAiConfig() {
  aiConfig.value.api_key = ''; dialogError.value = ''; showAiConfig.value = true
}
function closeAiConfig() {
  showAiConfig.value = false; aiConfig.value.api_key = ''; dialogError.value = ''
}
async function saveAi(test = false) {
  if (!test && !aiConfig.value.api_key.trim()) { dialogError.value = '请输入 DeepSeek API Key'; return }
  await action('ai-config', async () => {
    if (test) {
      const { data } = await api.post('/supply/ai-config/test', {}, { headers: headers.value })
      notice.value = data.message || 'DeepSeek 连接测试成功。'
    } else {
      const { data } = await api.put('/supply/ai-config', { api_key: aiConfig.value.api_key.trim() }, { headers: headers.value })
      aiConfig.value.configured = !!data.configured; closeAiConfig(); notice.value = '货盘 DeepSeek 配置已保存。'
    }
  })
}
onMounted(async () => {
  window.addEventListener('resize', clearListingHoverPreview)
  window.addEventListener('focus', refreshVisibleMaterials)
  document.addEventListener('visibilitychange', refreshVisibleMaterials)
  window.addEventListener('focus', refreshVisibleTemplates)
  document.addEventListener('visibilitychange', refreshVisibleTemplates)
  await reload()
  if (!stopped) {
    startJobPolling()
    templatePollTimer = setInterval(() => { void refreshVisibleTemplates() }, 60000)
  }
})
onUnmounted(() => { window.removeEventListener('resize', clearListingHoverPreview); window.removeEventListener('focus', refreshVisibleMaterials); document.removeEventListener('visibilitychange', refreshVisibleMaterials); window.removeEventListener('focus', refreshVisibleTemplates); document.removeEventListener('visibilitychange', refreshVisibleTemplates); stopped = true; templatesScope.invalidate(); if (templatePollTimer) clearInterval(templatePollTimer); closeUsage(); statisticsScope.invalidate(); usersScope.invalidate(); materialRequest++; listingRequest++; optionsRequest++; jobRequest++; pollingAbort.abort(); if (pollTimer) clearInterval(pollTimer) })
</script>

<template>
  <section class="page supply-catalog">
    <p v-if="error" class="error supply-message" role="alert">{{error}}</p><p v-if="notice" class="supply-notice" role="status">{{notice}}</p>
    <div v-if="loading && !context" class="empty">正在加载货盘…</div>
    <template v-else-if="context">
      <div class="material-usage-tabs supply-tabs" role="navigation" aria-label="货盘功能"><button v-for="item in tabs" :key="item.key" :class="{active:tab===item.key}" @click="tab=item.key">{{item.label}}</button></div>
      <section v-if="tab==='materials' && canViewMaterials">
        <form class="supply-filters supply-material-filters" @submit.prevent="searchMaterials"><label>产品模板<TemplateSelect v-model="materialTemplate" :templates="templates" all-label="全部模板"/></label><label v-if="canManage" class="supply-material-status-filter">上架状态<select v-model="materialListed" :disabled="materialsLoading || !!busy"><option value="true">已上架</option><option value="false">已下架</option></select></label><label class="supply-material-search-filter">搜索<input v-model="materialSearch" placeholder="素材名称或 SKU"/></label><button class="primary" :disabled="materialsLoading">查询</button></form>
        <div class="supply-section-heading"><span>共 {{materialTotal}} 条素材</span><div v-if="canManage" class="supply-actions"><button class="primary" :disabled="!!busy" @click="openListingPicker">上架</button><button v-if="materialResultListed==='true'" class="secondary" :disabled="!!busy || materialsLoading || !selectedMaterialIds.length" @click="batchListing(false)">批量下架</button><button v-else class="secondary" :disabled="!!busy || materialsLoading || !selectedMaterialIds.length" @click="batchListing(true)">批量重新上架</button></div></div>
        <div v-if="materialsLoading" class="empty" role="status">正在读取素材…</div>
        <div v-else class="supply-table-wrap supply-material-list" :class="{manageable:canManage}">
          <table aria-label="货盘素材列表">
            <thead><tr>
              <th v-if="canManage" class="supply-material-selection"><label class="supply-check"><input type="checkbox" :disabled="!materials.length || !!busy" :checked="materials.length>0 && selectedMaterialIds.length===materials.length" :indeterminate="selectedMaterialIds.length>0 && selectedMaterialIds.length<materials.length" aria-label="全选本页货盘素材" @change="selectedMaterialIds=selectedMaterialIds.length===materials.length?[]:materials.map(item=>item.id)"/>全选</label></th>
              <th>缩略图</th><th>SKU</th><th>模板</th><th>是否侵权</th><th>上架状态</th><th>本人使用次数</th><th v-if="canManage">使用情况</th><th v-if="canManage">操作</th>
            </tr></thead>
            <tbody><tr v-for="row in materials" :key="row.id" :class="{selected:selectedMaterialIds.includes(row.id)}">
              <td v-if="canManage" class="supply-material-selection"><input v-model="selectedMaterialIds" :disabled="!!busy" type="checkbox" :value="row.id" :aria-label="`选择素材 ${row.sku || row.id}`"/></td>
              <td><button type="button" class="material-list-thumbnail" :title="row.name || row.sku" :aria-label="`预览 ${row.sku || row.name}`" @click="preview=row"><img :src="imageUrl(row.url)" :alt="row.name || row.sku" loading="lazy"/></button></td>
              <td><code>{{row.sku || row.name || `素材 #${row.id}`}}</code></td>
              <td>{{row.template_name || templateLabel(row.template_id)}}</td>
              <td><InfringementBadge :is-infringing="!!row.is_infringing"/></td>
              <td><span class="supply-tag" :class="{listed:row.supply_listed}">{{row.supply_listed?'已上架':'已下架'}}</span></td>
              <td>本人已用 {{row.my_sku_use_count}}/{{row.sku_use_limit}}<small>{{row.my_sku_remaining > 0 ? `还可使用 ${row.my_sku_remaining} 次` : '已达使用上限'}}</small></td>
              <td v-if="canManage"><button type="button" class="supply-usage-button" @click="showUsage(row)">{{row.user_count || 0}} 人使用 · {{row.use_count || 0}} 次链接使用</button></td>
              <td v-if="canManage"><div class="supply-actions"><button type="button" class="secondary" :disabled="!!busy" @click="toggleListing(row)">{{row.supply_listed?'下架':'重新上架'}}</button></div></td>
            </tr></tbody>
          </table>
        </div>
        <p v-if="!materialsLoading && !materials.length" class="empty">暂无符合条件的素材。</p>
        <footer class="supply-pagination"><label>每页<select v-model.number="materialPageSize" :disabled="materialsLoading" @change="loadMaterials(true)"><option :value="20">20</option><option :value="50">50</option><option :value="100">100</option><option :value="500">500</option><option :value="1000">1000</option></select>条</label><button :disabled="materialsLoading || materialPage===1" @click="materialPage--;loadMaterials()">上一页</button><span>{{materialPage}} / {{materialPages}}</span><button :disabled="materialsLoading || materialPage>=materialPages" @click="materialPage++;loadMaterials()">下一页</button></footer>
      </section>
      <section v-else-if="tab==='templates'">
        <form class="supply-template-toolbar" @submit.prevent="searchTemplates">
          <input v-model="templateFilters.search" class="supply-template-search" aria-label="搜索模板名称" placeholder="搜索模板名称"/>
          <label v-if="user.role!=='supply_user'">是否公开<select v-model="templateFilters.publicStatus"><option value="">全部</option><option value="true">已公开</option><option value="false">未公开</option></select></label>
          <button type="submit" class="primary" :disabled="loading || !!busy">{{busy==='template-search'?'搜索中…':'搜索'}}</button>
        </form>
        <div class="template-layout supply-template-layout">
          <section class="groups" aria-label="模板分类">
            <div class="groups-heading"><h3>模板分类</h3></div>
            <button type="button" :class="{selected:activeTemplateGroupId===null}" :aria-pressed="activeTemplateGroupId===null" @click="activeTemplateGroupId=null">全部模板</button>
            <button v-for="group in templateGroups" :key="group.id" type="button" :class="{selected:activeTemplateGroupId===group.id}" :aria-pressed="activeTemplateGroupId===group.id" @click="activeTemplateGroupId=group.id">{{group.name}}</button>
          </section>
          <section class="supply-template-results">
            <div class="section-heading"><h2>{{activeTemplateGroupName}}</h2><span>{{filteredTemplates.length}} 个模板</span></div>
            <div class="supply-template-grid">
              <article v-for="item in filteredTemplates" :key="item.id" class="supply-card">
                <div class="supply-template-cover">
                  <button v-if="item.cover_url" type="button" class="supply-template-preview" :aria-label="`查看 ${item.name} 大图`" title="点击查看大图" @click="preview={url:item.cover_url,name:item.name,kind:'template'}">
                    <img :src="imageUrl(item.cover_url)" :alt="item.name" loading="lazy"/>
                  </button>
                  <span v-else>暂无模板图片</span>
                  <div class="supply-template-counts" :title="item.counts_updated_at != null ? `统计更新于 ${supplyTime(item.counts_updated_at)}。包含侵权素材，生成时按策略筛选。` : undefined">
                    <template v-if="item.counts_updated_at != null">
                      <span>上架素材数 <strong>{{item.material_count}}</strong></span>
                      <small v-if="templateClock - item.counts_updated_at > 600000">待更新</small>
                    </template>
                    <span v-else>统计中</span>
                  </div>
                </div>
                <div class="supply-section-heading"><h3 class="supply-template-text" :title="item.name">{{item.name}}</h3><span v-if="user.role!=='supply_user'" class="supply-tag" :class="{published:item.supply_public}">{{item.supply_public?'已公开':'未公开'}}</span></div>
                <div class="supply-template-field">
                  <span class="supply-template-field-label">模板描述</span>
                  <p class="supply-template-text supply-template-description" :title="item.description || '暂无模板描述'">{{item.description || '暂无模板描述'}}</p>
                </div>
                <div v-if="canManage" class="supply-template-field supply-template-title-field">
                  <span class="supply-template-field-label">兜底标题</span>
                  <p class="supply-template-text supply-fallback" :title="item.supply_fallback_title || '尚未设置兜底基础标题'">{{item.supply_fallback_title || '尚未设置兜底基础标题'}}</p>
                </div>
                <div v-if="canManage" class="supply-actions">
                  <button class="primary" :disabled="!!busy" @click="togglePublic(item)">{{item.supply_public?'取消公开':'公开'}}</button>
                  <button v-if="canAdmin" class="secondary" :disabled="!!busy" @click="editFallback(item)">兜底标题</button>
                </div>
              </article>
            </div><p v-if="!filteredTemplates.length" class="empty">暂无符合条件的产品模板。</p>
          </section>
        </div>
      </section>
      <section v-else-if="tab==='strategies'">
        <div class="supply-section-heading"><p>每个链接 5–9 个素材 SKU，每次生成 10–50 个商品组。同一账号每个 SKU 累计最多用于 3 个成功商品链接，含历史记录；重复下载 Excel 不计次。</p><button class="primary erp-add" :disabled="!!busy" @click="editStrategy()">新增策略</button></div>
        <div class="supply-table-wrap"><table><thead><tr><th>策略</th><th>产品模板</th><th>站点</th><th>类目库/店铺类型</th><th>类目</th><th>售价</th><th>生成数量</th><th>标题方式</th><th>侵权筛选</th><th>操作</th></tr></thead><tbody><tr v-for="row in strategies" :key="row.id"><td>{{row.name}}</td><td>{{templateLabel(row.template_id)}}</td><td>{{titleMarket(row.title_site || 'MY').siteName}}</td><td>{{strategyCatalogLabel(row.category_catalog_id)}}</td><td>{{row.category_name}}</td><td>{{row.price}}</td><td>{{row.sku_count}} SKU × {{row.link_count}} 链接</td><td>{{row.title_mode==='my_titles'?'我的标题':'词库生成'}}</td><td>{{infringementLabels[row.infringement_filter || 'include']}}</td><td><div class="supply-actions"><button class="primary" :disabled="!!busy || myActiveJob" @click="submitStrategy(row)">{{busy===`submit-${row.id}`?'提交中…':'生成表格'}}</button><button :disabled="!!busy" @click="editStrategy(row)">编辑</button><button class="danger" :disabled="!!busy" @click="deleteStrategy(row)">删除</button></div></td></tr></tbody></table></div><p v-if="myActiveJob" class="supply-help">你有一个未完成任务，完成或取消后可再次提交。</p><p v-if="!strategies.length" class="empty">尚未配置策略，创建策略后即可生成表格。</p>
      </section>
      <section v-else-if="titleWorkspace" class="supply-title-workspace" :aria-label="managingTitles ? '模板标题库' : '我的标题'">
        <div class="supply-title-filters">
          <div class="supply-title-sites" role="group" aria-label="标题站点">
            <button v-for="market in titleMarkets" :key="market.site" type="button"
              :aria-pressed="personalTitlesSite === market.site" @click="personalTitlesSite=market.site">
              {{market.siteName}}
            </button>
          </div>
          <input v-model="personalTitleSearch" type="search" aria-label="搜索模板名称" placeholder="搜索模板名称" />
        </div>
        <p v-if="managingTitles" class="supply-help">维护本站点的共享标题。保存后，开启同步的用户将在下一次生成或矩阵预览时使用最新内容。</p>
        <div v-else class="supply-actions sync-batch">
          <button class="primary" :disabled="!!busy || !syncSelection.length" @click="openSyncDialog(true)">批量开启同步</button>
          <button class="secondary" :disabled="!!busy || !syncSelection.length" @click="openSyncDialog(false)">批量关闭同步</button>
          <span>已选 {{syncSelection.length}} 个模板</span>
        </div>
        <div class="supply-table-wrap supply-title-templates">
          <table :aria-label="`${titleMarket(personalTitlesSite).siteName}标题模板`">
            <thead><tr>
              <th v-if="!managingTitles"><input type="checkbox" aria-label="全选所有匹配模板（含其他页）" title="全选所有匹配模板（含其他页）"
                :checked="allMatched" :indeterminate="!!syncSelection.length && !allMatched" :disabled="!!busy || !matchedTitleTemplates.length"
                @change="syncSelection=allMatched ? [] : matchedTitleTemplates.map(t=>t.id)" /></th>
              <th scope="col" class="title-thumbnail-cell">缩略图</th>
              <th scope="col">模板 / 分类</th>
              <th v-if="!managingTitles" scope="col">个人标题</th>
              <th scope="col">模板标题</th>
              <th v-if="managingTitles" scope="col">最近更新</th>
              <template v-else><th scope="col">可用</th><th scope="col">同步模板标题</th></template>
              <th scope="col">操作</th>
            </tr></thead>
            <tbody>
              <tr v-if="loading"><td :colspan="managingTitles ? 5 : 8" class="empty" role="status">正在加载模板…</td></tr>
              <tr v-else-if="!matchedTitleTemplates.length"><td :colspan="managingTitles ? 5 : 8" class="empty">{{personalTitleSearch.trim() ? '没有匹配的模板。' : '暂无公开模板。'}}</td></tr>
              <template v-else>
                <tr v-for="item in visibleTitleTemplates" :key="item.id">
                  <td v-if="!managingTitles"><input v-model="syncSelection" type="checkbox" :value="item.id" :disabled="!!busy" :aria-label="`选择模板 ${item.name}`" /></td>
                  <td class="title-thumbnail-cell">
                    <button v-if="item.cover_url" class="title-template-thumbnail" type="button" :aria-label="`查看 ${item.name} 的封面`"
                      @click="preview={url:item.cover_url,name:item.name,kind:'template'}">
                      <img :src="imageUrl(item.cover_url)" alt="" loading="lazy" />
                    </button>
                    <span v-else class="title-thumbnail-empty" aria-label="暂无封面">—</span>
                  </td>
                  <td class="title-name"><strong>{{item.name}}</strong><small>{{item.group_name || '未分类'}}</small></td>
                  <td v-if="!managingTitles">{{titleStats(item)?.personal_count ?? '—'}}</td>
                  <td>{{titleStats(item)?.template_count ?? '—'}}<template v-if="managingTitles && titleStats(item)"> / {{titleStats(item).template_limit}}</template></td>
                  <td v-if="managingTitles">{{lastChange(item)}}</td>
                  <template v-else>
                    <td><strong>{{titleStats(item)?.available_count ?? '—'}}</strong><small v-if="titleStats(item)?.sync_enabled && titleStats(item).overlap">去重 {{titleStats(item).overlap}}</small></td>
                    <td><button class="sync-toggle" role="switch" :aria-checked="!!titleStats(item)?.sync_enabled"
                      :aria-label="`${item.name} 同步模板标题`" :disabled="!!busy || !titleStats(item)"
                      @click="setSync([item.id], !titleStats(item).sync_enabled)"></button></td>
                  </template>
                  <td>
                    <div class="supply-actions supply-title-row-actions">
                      <button type="button" :aria-label="`查看 ${item.name} 的标题`"
                        @click="openPersonalTitles(item, personalTitlesSite, 'list')">查看</button>
                      <button type="button" :disabled="!!busy" :aria-label="`导出 ${item.name} 的标题`"
                        @click="exportPersonalTitles(item, personalTitlesSite)">{{busy===`export-titles-${item.id}` ? '导出中…' : '导出'}}</button>
                      <button type="button" :aria-label="`为 ${item.name} 导入 Excel 标题`"
                        @click="openPersonalTitles(item, personalTitlesSite, 'import')">Excel 导入</button>
                      <button type="button" :aria-label="`为 ${item.name} 手动添加标题`"
                        @click="openPersonalTitles(item, personalTitlesSite, 'manual')">手动添加</button>
                      <button v-if="!managingTitles" type="button" @click="openPersonalTitles(item, personalTitlesSite, 'list', true)">从模板库导入</button>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
        <footer v-if="!loading && publicTemplates.length" class="supply-pagination" aria-label="标题模板分页">
          <span aria-live="polite">共 {{matchedTitleTemplates.length}} 个模板</span>
          <label>每页<select v-model.number="personalTitlePageSize"><option :value="20">20</option><option :value="50">50</option><option :value="100">100</option></select>条</label>
          <button type="button" :disabled="personalTitlePage===1" @click="personalTitlePage--">上一页</button>
          <span>{{personalTitlePage}} / {{personalTitlePages}}</span>
          <button type="button" :disabled="personalTitlePage>=personalTitlePages" @click="personalTitlePage++">下一页</button>
        </footer>
      </section>
      <section v-else-if="tab==='jobs'">
        <div class="supply-section-heading jobs-heading">
          <p>后台处理期间可以离开页面；完成后下载 Excel，文件保留 7 天。</p>
          <div class="supply-actions supply-job-controls">
            <select v-if="canManage" v-model="jobsScope" aria-label="任务范围" :disabled="!!busy || jobsLoading" @change="jobPage=1;loadJobs()">
              <option value="own">我的任务</option><option value="company">公司任务</option>
            </select>
            <template v-if="selectedJobs.size">
              <span>已选 {{selectedJobs.size}} 条</span>
              <button :disabled="!!busy" @click="selectedJobs.clear()">清空已选</button>
            </template>
            <button class="job-batch-delete" :disabled="!!busy || jobsLoading || !selectedJobs.size || selectedJobs.size > 1000"
              @click="requestJobDeletion([...selectedJobs])">批量删除</button>
            <button class="secondary" :disabled="jobsLoading || !!busy" @click="loadJobs()">刷新记录</button>
          </div>
        </div>
        <p v-if="selectedJobs.size > 1000" role="alert" class="error">单次最多删除 1000 条生成记录，请减少勾选。</p>
        <div class="supply-table-wrap"><table><thead><tr>
          <th class="job-check"><input type="checkbox" aria-label="全选本页已结束的任务" title="全选本页已结束的任务"
            :checked="pageChecked" :indeterminate="pageJobCount > 0 && !pageChecked"
            :disabled="!!busy || jobsLoading || !pageJobIds.length" @change="togglePageJobs" /></th>
          <th>任务</th><th>策略</th><th v-if="canManage">用户 / 代理</th><th>状态</th><th>来源</th><th>进度</th><th>时间</th><th>是否已下载</th><th>文件 / 操作</th></tr></thead><tbody><tr v-for="row in jobs" :key="row.id">
          <td class="job-check"><input type="checkbox" v-model="selectedJobs" :value="row.id" :aria-label="`选择生成记录 #${row.id}`"
            :title="deletableJob(row) ? undefined : '任务结束后可删除'" :disabled="!!busy || jobsLoading || !deletableJob(row)" /></td>
          <td>#{{row.id}}</td><td class="supply-strategy-name">{{row.strategy_name || '—'}}</td><td v-if="canManage">{{row.user_name || '—'}}<small>{{row.agent_name || '内部使用'}}</small></td><td><span :class="['supply-tag',row.state]">{{supplyJobLabels[row.state] || row.state}}</span><small v-if="row.error" class="error">{{row.error}}</small></td><td><span class="supply-tag">{{supplyJobSourceLabels[row.source] || supplyJobSourceLabels.unknown}}</span></td><td>{{supplyStageLabels[row.stage] || row.stage || '等待处理'}}<small>{{progressLabel(row)}}</small></td><td>{{supplyTime(row.created_at)}}<small v-if="row.completed_at">完成：{{supplyTime(row.completed_at)}}</small></td><td>
          <span class="supply-tag" :class="row.downloaded ? 'downloaded' : 'not-downloaded'">
            {{row.downloaded ? '已下载' : '未下载'}}
          </span>
        </td><td><div class="supply-actions"><button v-if="canDownload(row)" class="primary" :disabled="!!busy" @click="downloadJob(row)">{{busy===`download-${row.id}`?'下载中…':'下载 Excel'}}</button><span v-else>{{supplyFileStatus(row)}}</span><button :disabled="!!busy" @click="viewJob(row)">详情</button><button v-if="unfinishedSupplyJob(row)" class="danger" :disabled="!!busy" @click="cancelJob(row)">取消</button>
          <button v-else-if="deletableJob(row)" class="danger" :disabled="!!busy || jobsLoading" @click="requestJobDeletion([row.id])">删除</button></div><small v-if="row.output_expires_at">到期：{{supplyTime(row.output_expires_at)}}</small></td></tr></tbody></table></div><p v-if="!jobs.length" class="empty">暂无生成记录。</p><footer class="supply-pagination"><span>共 {{jobTotal}} 条</span><label>每页<select v-model.number="jobPageSize" :disabled="jobsLoading" @change="jobPage=1;loadJobs()"><option :value="30">30</option><option :value="50">50</option><option :value="100">100</option></select>条</label><button :disabled="jobsLoading || jobPage===1" @click="jobPage--;loadJobs()">上一页</button><span>{{jobPage}} / {{jobPages}}</span><button :disabled="jobsLoading || jobPage>=jobPages" @click="jobPage++;loadJobs()">下一页</button></footer>
      </section>
      <section v-else-if="tab==='users' && canManage">
        <div class="supply-section-heading"><h3>货盘管理</h3></div>
        <div class="supply-table-wrap">
          <table>
            <thead><tr><th>成员</th><th>运营组</th><th>邮箱</th></tr></thead>
            <tbody><tr v-for="row in managers" :key="row.id"><td>{{row.name}}</td><td>{{row.group_name || '未分组'}}</td><td class="supply-email">{{row.email}}</td></tr></tbody>
          </table>
        </div><p v-if="!managers.length && busy!=='load-users' && !loading" class="empty">暂无已授予货盘管理权限的人员。</p>
        <div class="supply-section-heading"><h3>货盘代理</h3><button v-if="canAdmin" class="secondary erp-add" :disabled="!!busy" @click="editAgent()">新增货盘代理</button></div>
        <div class="supply-table-wrap">
          <table>
            <thead><tr><th>ID</th><th>创建时间</th><th>姓名</th><th v-if="canAdmin">操作</th></tr></thead>
            <tbody><tr v-for="row in agents" :key="row.id"><td>{{row.id}}</td><td>{{supplyTime(row.created_at)}}</td><td>{{row.name}}</td><td v-if="canAdmin"><button :disabled="!!busy" @click="editAgent(row)">编辑</button></td></tr></tbody>
          </table>
        </div><p v-if="!agents.length" class="empty">暂无代理。</p>
        <div class="supply-section-heading"><h3>货盘用户</h3><button v-if="canAdmin" class="secondary erp-add" :disabled="!!busy || !agents.length" @click="editUser()">创建货盘用户</button></div><p class="supply-help">账号由公司管理员创建，并绑定代理。“使用矩阵”默认关闭，开启后仅可访问本人矩阵数据；账号停用或到期后不可使用。{{canAdmin?'可在编辑中直接修改到期时间；修改时间或续期不会解除停用，恢复不会延长有效期。':'货盘管理员可查看用户信息，账号管理由公司管理员处理。'}}</p>
        <form class="supply-filters supply-user-filters" @submit.prevent="searchUsers"><label>搜索<input v-model="userSearch" type="search" placeholder="姓名、邮箱或代理名称" :disabled="usersLoading || !!busy"/></label><button class="primary" :disabled="usersLoading || !!busy">查询</button></form>
        <p v-if="usersLoading" class="supply-help" role="status">正在加载货盘用户…</p>
        <div class="supply-table-wrap" :aria-busy="usersLoading"><table><thead><tr><th>用户</th><th>邮箱</th><th>代理</th><th>状态</th><th>使用到期</th><th>使用矩阵</th><th v-if="canAdmin">操作</th></tr></thead><tbody><tr v-for="row in users" :key="row.id"><td>{{row.name}}</td><td class="supply-email">{{row.email}}</td><td>{{row.agent_name || agents.find(agent=>agent.id===row.agent_id)?.name || '—'}}</td><td>{{accountStatus(row)}}</td><td>{{supplyTime(row.supply_expires_at)}}</td><td><div class="supply-matrix-switch"><button type="button" role="switch" class="supply-matrix-toggle" :aria-checked="!!row.matrix_enabled" :aria-busy="busy===`matrix-${row.id}`" :disabled="!canAdmin||!!busy||(!row.matrix_enabled&&(!row.is_active||row.expired))" :aria-label="`允许 ${row.name} 使用矩阵`" @click="toggleUserMatrix(row)"><span aria-hidden="true"></span></button></div></td><td v-if="canAdmin"><div class="supply-actions"><button :disabled="!!busy" @click="editUser(row)">编辑</button><button :disabled="!!busy" @click="renewUser=row;renewMonths=12;dialogError=''">续期</button><button :class="{danger:row.is_active}" :disabled="!!busy" @click="toggleUser(row)">{{row.is_active?'停用':'恢复'}}</button></div></td></tr></tbody></table></div><p v-if="!users.length && !usersLoading" class="empty">{{appliedUserSearch ? '没有符合搜索条件的货盘用户。' : '暂无货盘用户。'}}</p>
        <footer class="supply-pagination" aria-label="货盘用户分页"><span>共 {{userTotal}} 条</span><label>每页 <select v-model.number="userPageSize" :disabled="usersLoading || !!busy" @change="action('load-users',()=>loadUserPage(1))"><option v-for="size in userPageSizeOptions" :key="size" :value="size">{{size}}</option></select> 条</label><button :disabled="usersLoading || !!busy || userPage===1" @click="action('load-users',()=>loadUserPage(userPage-1))">上一页</button><span>第 {{userPage}} / {{userPages}} 页</span><button :disabled="usersLoading || !!busy || userPage>=userPages" @click="action('load-users',()=>loadUserPage(userPage+1))">下一页</button></footer>
      </section>
      <section v-else-if="tab==='statistics' && canManage">
        <div class="supply-section-heading"><p>按成功完成任务中的最终素材统计，下载单独记录。</p><button class="secondary" :disabled="!!busy" @click="action('load-statistics',loadStatistics)">刷新统计</button></div>
        <div v-if="statistics" class="supply-metrics"><article><span>成功任务</span><b>{{statistics.summary?.success_count ?? statistics.summary?.job_count ?? statistics.job_count ?? 0}}</b></article><article><span>使用用户</span><b>{{statistics.summary?.user_count ?? statistics.user_count ?? 0}}</b></article><article><span>素材链接使用</span><b>{{statistics.summary?.use_count ?? 0}}</b></article><article><span>下载次数</span><b>{{statistics.summary?.download_count ?? statistics.download_count ?? 0}}</b></article></div>
        <h3>代理统计</h3><div class="supply-table-wrap"><table><thead><tr><th>代理</th><th>用户数</th><th>成功任务</th><th>下载次数</th></tr></thead><tbody><tr v-for="(row,index) in statistics?.agents || []" :key="row.agent_id || index"><td>{{row.agent_name || row.name || '内部使用'}}</td><td>{{row.user_count || 0}}</td><td>{{row.success_count ?? row.job_count ?? 0}}</td><td>{{row.download_count ?? '—'}}</td></tr></tbody></table></div>
      </section>
      <section v-else-if="tab==='settings' && canAdmin">
        <h3>货盘 DeepSeek 配置</h3>
        <p class="supply-help">固定使用 deepseek-flash，按策略所选站点的词库、模板确认属性及补充 AI 识图提示词生成。生成失败使用对应语言的兜底标题；未设置时使用兜底标题。已提交任务继续使用原快照。</p>
        <div class="shop-actions"><span class="miaoshou-status" :class="aiConfig.configured?'configured':'missing'">{{aiConfig.configured?'货盘 DeepSeek API Key 已配置':'请先配置货盘 DeepSeek API Key'}}</span><button class="secondary" :disabled="!!busy" @click="openAiConfig">{{aiConfig.configured?'更新 API Key':'配置 API Key'}}</button><button class="secondary" :disabled="!!busy || !aiConfig.configured" @click="saveAi(true)">{{busy==='ai-config'?'测试中…':'测试连接'}}</button></div>
      </section>
    </template>

    <div v-if="showListingPicker && canManage" class="modal-backdrop" @click.self="closeListingPicker">
      <section v-dialog-focus="{close:closeListingPicker,busy:!!busy}" class="modal-card supply-dialog supply-wide-dialog supply-listing-dialog" role="dialog" aria-modal="true" aria-labelledby="supply-listing-title">
        <button class="modal-close" :disabled="!!busy" aria-label="关闭上架窗口" @click="closeListingPicker">×</button>
        <h2 id="supply-listing-title">从素材库上架</h2>
        <div class="supply-listing-feedback" aria-live="polite">
          <p v-if="busy==='list-selected'" class="supply-message supply-listing-progress" role="status">正在上架所选素材，请稍候…</p>
          <template v-else>
            <p v-if="listingNotice" class="supply-notice" role="status">{{listingNotice}}</p>
            <p v-if="listingError || dialogError" class="error supply-message" role="alert">{{listingError || dialogError}}</p>
          </template>
        </div>
        <div class="supply-listing-content" @scroll.passive="clearListingHoverPreview">
        <form class="supply-filters" @submit.prevent="loadListingCandidates(true)">
          <label>产品模板<TemplateSelect v-model="listingTemplate" :disabled="!!busy" :templates="templates" all-label="全部模板"/></label>
          <label>搜索<input v-model="listingSearch" :disabled="!!busy" placeholder="素材名称或 SKU"/></label>
          <button class="secondary" :disabled="listingLoading || !!busy">查询</button>
        </form>
        <div class="supply-section-heading"><span>共 {{listingTotal}} 条可选素材</span><label class="supply-check"><input type="checkbox" :checked="selectableListingIds.length>0 && selectableListingIds.every(id=>listingSelectedIds.includes(id))" :indeterminate="listingSelectedIds.length>0 && listingSelectedIds.length<selectableListingIds.length" :disabled="listingLoading || !!busy || !selectableListingIds.length" @change="listingSelectedIds=listingSelectedIds.length===selectableListingIds.length?[]:[...selectableListingIds]"/>本页全选</label></div>
        <div v-if="listingLoading" class="empty" role="status">正在读取素材库…</div>
        <div v-else class="supply-material-grid">
          <label v-for="row in listingCandidates" :key="row.id" class="supply-material supply-listing-option" :class="{selected:listingSelectedIds.includes(row.id)}">
            <div class="supply-listing-image" @pointerenter="showListingHoverPreview(row, $event)" @pointerleave="clearListingHoverPreview"><img :src="imageUrl(row.url)" :alt="row.name || row.sku" loading="lazy"/></div>
            <input v-model="listingSelectedIds" class="supply-listing-checkbox" type="checkbox" :value="row.id" :disabled="!!busy || !canListMaterial(row)" :aria-label="`选择上架素材 ${row.sku || row.name}`"/>
            <div class="supply-material-body"><b>{{row.sku || row.name}}</b><small>{{row.template_name || templateLabel(row.template_id)}}</small><small v-if="!canListMaterial(row)">缺少模板、SKU 或图片，暂不能上架</small></div>
          </label>
        </div>
        <p v-if="!listingLoading && !listingCandidates.length && !listingError" class="empty">暂无符合条件的待上架素材。</p>
        <footer class="supply-pagination"><label>每页<select v-model.number="listingPageSize" :disabled="listingLoading || !!busy" @change="loadListingCandidates(true)"><option v-for="size in [60,150,300,900,1500]" :key="size" :value="size">{{size}}</option></select>条</label><button :disabled="listingLoading || !!busy || listingPage===1" @click="listingPage--;loadListingCandidates()">上一页</button><span>{{listingPage}} / {{listingPages}}</span><button :disabled="listingLoading || !!busy || listingPage>=listingPages" @click="listingPage++;loadListingCandidates()">下一页</button></footer>
        </div>
        <div class="modal-actions"><span>本页已选 {{listingSelectedIds.length}} 条</span><button class="ghost" :disabled="!!busy" @click="closeListingPicker">取消</button><button class="primary" :disabled="!!busy || listingLoading || !listingSelectedIds.length" @click="listSelectedMaterials">{{busy==='list-selected'?'上架中…':'确认上架'}}</button></div>
      </section>
    </div>

    <Teleport to="body">
      <div v-if="listingHoverPreview && showListingPicker && canManage" class="supply-listing-hover-preview" :style="{left:`${listingHoverPreview.left}px`,top:`${listingHoverPreview.top}px`,width:`${listingHoverPreview.width}px`,height:`${listingHoverPreview.height}px`}">
        <img :src="imageUrl(listingHoverPreview.row.url)" :alt="listingHoverPreview.row.name || listingHoverPreview.row.sku" @load="resizeListingHoverPreview"/>
      </div>
    </Teleport>

    <div v-if="showAiConfig && canAdmin" class="modal-backdrop" @click.self="!busy && closeAiConfig()">
      <section v-dialog-focus="{close:closeAiConfig,busy:!!busy}" class="modal-card supply-ai-dialog" role="dialog" aria-modal="true" aria-labelledby="supply-ai-title">
        <h2 id="supply-ai-title">{{aiConfig.configured?'更新':'配置'}}货盘 DeepSeek API Key</h2>
        <p>API Key 会加密保存，仅用于本公司的货盘商品标题生成。模型固定为 deepseek-flash。</p>
        <form @submit.prevent="saveAi()">
          <label>API Key<input v-model="aiConfig.api_key" type="password" maxlength="2048" autocomplete="new-password" :placeholder="aiConfig.configured?'输入新 API Key 以替换当前配置':'请输入 DeepSeek API Key'" required /></label>
          <p v-if="dialogError" class="error modal-error" role="alert">{{dialogError}}</p>
          <div class="modal-actions"><button type="button" class="ghost" :disabled="!!busy" @click="closeAiConfig">取消</button><button class="primary" :disabled="!!busy || !aiConfig.api_key.trim()">{{busy==='ai-config'?'保存中…':'安全保存'}}</button></div>
        </form>
      </section>
    </div>

    <div v-if="showStrategy" class="modal-backdrop" @click.self="!busy && (showStrategy=false)"><section v-dialog-focus="{close:()=>{showStrategy=false},busy:!!busy}" class="modal-card supply-dialog supply-strategy-dialog" role="dialog" aria-modal="true" aria-labelledby="supply-strategy-title"><button class="modal-close" :disabled="!!busy" aria-label="关闭策略" @click="showStrategy=false">×</button><h2 id="supply-strategy-title">{{strategyEditing?'编辑':'新增'}}生成策略</h2><form @submit.prevent="saveStrategy"><div class="supply-form-grid"><label>策略名称<input v-model="strategyForm.name" required maxlength="100"/></label><label>公开产品模板<TemplateSelect v-model="strategyForm.template_id" required :templates="publicTemplates"/></label><label>站点<select v-model="strategyForm.title_site" required><option v-for="market in titleMarkets" :key="market.site" :value="market.site">{{market.siteName}} · {{market.languageName}}</option></select></label><label>标题方式<select v-model="strategyForm.title_mode"><option value="word_library">词库生成</option><option value="my_titles">从我的标题选用</option></select></label><label>类目库 / 店铺类型<select v-model="strategyForm.category_catalog_id" required @change="loadStrategyOptions()"><option :value="null" disabled>请选择类目库</option><option v-for="row in strategyCatalogs" :key="row.id" :value="row.id">{{row.name}}（{{catalogLabel(row.template_type)}} · {{categorySiteLabel(row.site)}}）</option></select></label><div class="supply-field"><span>商品类目</span><SearchableSelect v-model="strategyForm.category_name" :options="strategyOptions?.categories || []" value-key="name" label-key="name" :disabled="optionsLoading" placeholder="请选择商品类目" @change="strategyForm.attributes={}"/></div><label>售价<input v-model="strategyForm.price" type="number" step="0.01" min="0.01" max="999999" required/></label><label>库存<input v-model.number="strategyForm.stock" type="number" min="0" max="999999" step="1" required/></label><label v-if="strategyOptions?.capabilities?.supports_cod !== false">货到付款（COD）<select v-model="strategyForm.cod"><option value="Y">Y</option><option value="N">N</option></select></label><label v-if="strategyOptions?.capabilities?.supports_shipping_insurance">运输保险（Shipping insurance）<select v-model="strategyForm.shipping_insurance" required><option v-for="value in strategyOptions.shipping_insurance_options" :key="value" :value="value">{{value}}</option></select><small>仅适用于 Tokopedia，默认 Optional。</small></label><label>每个链接素材 SKU 数<input v-model.number="strategyForm.sku_count" type="number" min="5" max="9" step="1" required/></label><label>侵权筛选<select v-model="strategyForm.infringement_filter"><option value="exclude">过滤侵权</option><option value="include">不过滤侵权</option><option value="only">全部侵权</option></select></label><label>链接数量<input v-model.number="strategyForm.link_count" type="number" min="10" max="50" step="1" required/></label></div><p class="supply-help">预计 {{expectedRows.toLocaleString()}} 个数据行 / 最多 4,994 行。每个素材按 {{selectedTemplate?.sizes?.length || 1}} 个尺码展开。</p><p class="supply-help">过滤侵权：仅使用不侵权素材；不过滤侵权：允许两种状态；全部侵权：仅使用侵权素材。任务采用提交时的标记。</p><p v-if="optionsLoading" class="supply-help">正在加载类目与属性…</p><section v-if="categoryAttributes.length" class="supply-attributes"><h3>类目属性</h3><div class="supply-form-grid"><label v-for="field in categoryAttributes" :key="field.field"><span>{{field.label || field.field}}<b v-if="field.required" class="required"> *</b></span><input v-model="strategyForm.attributes[field.field]" type="text" maxlength="500" :required="field.required" :placeholder="field.options?.length?'填写模板支持值':'按商品实际信息填写'"/><small v-if="field.options?.length">支持值：{{field.options.join('、')}}</small><small v-if="field.input_mode==='multiple'">多个值用逗号分隔。</small></label></div></section>
      <div v-if="strategyForm.title_mode==='my_titles' && selectedTemplate" class="supply-actions supply-title-availability">
        <span v-if="titleCountError" class="error" role="alert">{{titleCountError}}</span>
        <span v-else-if="personalTitleCount===null">正在加载可用标题数量…</span>
        <span v-else aria-live="polite">{{strategySync ? '个人 + 模板（去重后）' : '个人标题'}} · 可用 {{personalTitleCount}} 条标题<span v-if="titleShortage">，生成前还需补充 {{titleShortage}} 条</span></span>
        <button type="button" :disabled="!!busy" @click="openPersonalTitles(selectedTemplate,strategyForm.title_site,'manual')">添加标题</button>
      </div>
      <p v-if="strategyForm.title_mode==='word_library'" class="supply-help">提交前请管理员在“标题词库 → 对应站点 → 模板配置”中完善产品分类、性别、年龄及确认属性。站点兜底标题保存后即可使用，未设置时使用英文兜底。</p><p v-if="strategyError || dialogError" class="error" role="alert">{{strategyError || dialogError}}</p><div class="modal-actions"><button type="button" class="ghost" :disabled="!!busy" @click="showStrategy=false">取消</button><button class="primary" :disabled="!!busy || optionsLoading || !strategyOptions">{{busy==='strategy'?'保存中…':'保存策略'}}</button></div></form></section></div>
    <SupplyConfirmDialog v-if="pendingAction" :title="pendingAction.title" :summary="pendingAction.summary"
      :effect="pendingAction.effect" :confirm-label="pendingAction.confirmLabel" danger :busy="!!busy"
      @cancel="pendingAction=null" @confirm="confirmAction" />
    <div v-if="syncDialog" class="modal-backdrop" @click.self="closeSyncDialog">
      <section v-dialog-focus="{ close: closeSyncDialog, busy: !!busy }" class="modal-card sync-confirm"
        role="dialog" aria-modal="true" aria-labelledby="sync-title" aria-describedby="sync-summary sync-effect">
        <button class="modal-close" :disabled="!!busy" aria-label="关闭弹窗" @click="closeSyncDialog">×</button>
        <h2 id="sync-title">{{syncDialog.enabled ? '批量开启同步' : '批量关闭同步'}}</h2>
        <p id="sync-summary">已选择{{titleMarket(syncDialog.site).siteName}}站点的 <strong>{{syncDialog.ids.length}}</strong> 个模板。</p>
        <p id="sync-effect">{{syncDialog.enabled
          ? '开启后，将从个人标题和模板标题中去重抽取。'
          : '关闭后，将只使用个人标题，已导入的标题会保留。'}}</p>
        <p v-if="dialogError" class="error" role="alert">{{dialogError}}</p>
        <div class="modal-actions">
          <button class="secondary" :disabled="!!busy" @click="closeSyncDialog">取消</button>
          <button class="primary" :disabled="!!busy" @click="setSync(syncDialog.ids, syncDialog.enabled, syncDialog.site)">
            {{busy ? '提交中…' : syncDialog.enabled ? '确认开启' : '确认关闭'}}
          </button>
        </div>
      </section>
    </div>
    <SupplyPersonalTitles v-if="personalTitlesDialog" :api="api" :headers="headers"
      :shared="personalTitlesDialog.shared" :pick="personalTitlesDialog.pick" :template="personalTitlesDialog.template" :site="personalTitlesDialog.site" :mode="personalTitlesDialog.mode" :failure="fail"
      @close="personalTitlesDialog=null" @changed="refreshPersonalTitles" />
    <div v-if="templateEditing" class="modal-backdrop" @click.self="!busy && (templateEditing=null)"><section v-dialog-focus="{close:()=>{templateEditing=null},busy:!!busy}" class="modal-card supply-dialog" role="dialog" aria-modal="true" aria-labelledby="supply-fallback-title"><button class="modal-close" :disabled="!!busy" aria-label="关闭" @click="templateEditing=null">×</button><h2 id="supply-fallback-title">{{templateEditing.name}} · 兜底基础标题</h2><p>货盘按策略所选站点的词库生成标题，失败时优先使用对应语言的兜底标题；未设置时使用下方兜底标题。站点兜底标题在“标题词库 → 对应站点 → 模板配置”中维护。</p><form @submit.prevent="saveFallback"><label>货盘兜底标题<textarea v-model="fallbackTitle" rows="4" :minlength="SUPPLY_TITLE_MINIMUM" :maxlength="SUPPLY_TITLE_MAXIMUM" required placeholder="Printed Long Sleeve Nursing Maxi Dress"></textarea></label><p v-if="dialogError" class="error" role="alert">{{dialogError}}</p><div class="modal-actions"><button class="primary" :disabled="!!busy">保存货盘兜底标题</button></div></form></section></div>
    <div v-if="showAgent" class="modal-backdrop" @click.self="!busy && (showAgent=false)"><section v-dialog-focus="{close:()=>{showAgent=false},busy:!!busy}" class="modal-card supply-dialog" role="dialog" aria-modal="true" aria-labelledby="supply-agent-title"><button class="modal-close" :disabled="!!busy" aria-label="关闭" @click="showAgent=false">×</button><h2 id="supply-agent-title">{{agentForm.id?'编辑':'新增'}}代理</h2><form @submit.prevent="saveAgent"><label>代理名称<input v-model="agentForm.name" maxlength="100" required/></label><p v-if="dialogError" class="error" role="alert">{{dialogError}}</p><div class="modal-actions"><button class="primary" :disabled="!!busy">保存代理</button></div></form></section></div>
    <div v-if="showUser" class="modal-backdrop" @click.self="!busy && (showUser=false)"><section v-dialog-focus="{close:()=>{showUser=false},busy:!!busy}" class="modal-card supply-dialog" role="dialog" aria-modal="true" aria-labelledby="supply-user-title"><button class="modal-close" :disabled="!!busy" aria-label="关闭" @click="showUser=false">×</button><h2 id="supply-user-title">{{userEditing?'编辑':'创建'}}货盘用户</h2><form @submit.prevent="saveUser"><label>姓名<input v-model="userForm.name" maxlength="80" required/></label><label>邮箱<input v-model="userForm.email" type="email" maxlength="255" autocomplete="off" required/></label><label>{{userEditing?'重设密码（留空保留）':'密码'}}<input v-model="userForm.password" type="password" minlength="8" maxlength="72" :required="!userEditing" autocomplete="new-password"/></label><label>所属代理<select v-model="userForm.agent_id" required><option :value="null" disabled>请选择代理</option><option v-for="row in agents" :key="row.id" :value="row.id">{{row.name}}</option></select></label><label v-if="userEditing">使用到期时间<input v-model="userForm.supply_expires_at" type="datetime-local" step="1" min="0001-01-01T08:00:00" max="9999-12-31T23:59:59" required/></label><label v-else>使用有效期（月）<input v-model.number="userForm.months" type="number" min="1" max="1200" step="1" required/></label><p class="supply-help">{{userEditing?'可直接修改到期时间；设为已到期会取消未完成任务。修改时间不会解除停用；修改代理不影响历史任务统计。':'有效期从创建时间起按自然月计算，默认 12 个月。'}}</p><p v-if="dialogError" class="error" role="alert">{{dialogError}}</p><div class="modal-actions"><button class="primary" :disabled="!!busy">{{busy==='user'?'保存中…':'保存账号'}}</button></div></form></section></div>
    <div v-if="renewUser" class="modal-backdrop" @click.self="!busy && (renewUser=null)"><section v-dialog-focus="{close:()=>{renewUser=null},busy:!!busy}" class="modal-card supply-dialog" role="dialog" aria-modal="true" aria-labelledby="supply-renew-title"><button class="modal-close" :disabled="!!busy" aria-label="关闭" @click="renewUser=null">×</button><h2 id="supply-renew-title">{{renewUser.name}} · 续期</h2><p>当前到期：{{supplyTime(renewUser.supply_expires_at)}}。未到期从现有期限延长；已到期从现在延长。</p><form @submit.prevent="renew"><label>续期月数<input v-model.number="renewMonths" type="number" min="1" max="1200" step="1" required/></label><p v-if="dialogError" class="error" role="alert">{{dialogError}}</p><div class="modal-actions"><button class="primary" :disabled="!!busy">确认续期</button></div></form></section></div>
    <div v-if="usageMaterial" class="modal-backdrop" @click.self="closeUsage"><section v-dialog-focus="{close:closeUsage,busy:false}" class="modal-card supply-dialog supply-wide-dialog" role="dialog" aria-modal="true" aria-labelledby="supply-usage-title">
      <button class="modal-close" aria-label="关闭使用记录" @click="closeUsage">×</button>
      <h2 id="supply-usage-title">{{usageMaterial.sku || `素材 #${usageMaterial.id}`}} · 使用记录</h2>
      <p>按任务汇总，每页 20 个任务。仅记录成功任务最终使用的素材；被替换及失败任务不计入。</p>
      <p v-if="usageLoading" class="empty" role="status">正在加载…</p>
      <p v-if="usageError" class="error" role="alert">{{usageError}} <button class="secondary" :disabled="usageLoading" @click="loadUsage(usageRetryPage)">重试</button></p>
      <div v-if="usage.length" class="supply-table-wrap" :aria-busy="usageLoading"><table aria-label="素材使用任务记录">
        <thead><tr><th>用户</th><th>代理</th><th>任务</th><th>链接使用次数</th><th>完成时间</th></tr></thead>
        <tbody><tr v-for="row in usage" :key="row.job_id"><td>{{row.user_name || '—'}}</td><td>{{row.agent_name || '内部使用'}}</td><td>#{{row.job_id}}</td><td>{{row.link_count}}</td><td>{{supplyTime(row.completed_at)}}</td></tr></tbody>
      </table></div>
      <p v-if="!usageLoading && !usageError && !usage.length" class="empty">{{usageTotal?'本页暂无记录。':'暂无成功使用记录。'}}</p>
      <footer class="supply-pagination" role="navigation" aria-label="使用记录分页">
        <span>共 {{usageTotal}} 个任务 · 第 {{usagePage}} / {{usagePages}} 页</span>
        <button class="secondary" :disabled="usageLoading || usagePage<=1" @click="loadUsage(usagePage-1)">上一页</button>
        <button class="secondary" :disabled="usageLoading || usagePage>=usagePages" @click="loadUsage(usagePage+1)">下一页</button>
      </footer>
    </section></div>
    <div v-if="jobDetail" class="modal-backdrop" @click.self="jobDetail=null">
      <section v-dialog-focus="{close:()=>{jobDetail=null},busy:false}" class="modal-card supply-dialog supply-wide-dialog" role="dialog" aria-modal="true" aria-labelledby="supply-job-title">
        <button class="modal-close" aria-label="关闭" @click="jobDetail=null">×</button>
        <h2 id="supply-job-title">生成任务 #{{jobDetail.id}}</h2>
        <p>{{supplyJobLabels[jobDetail.state] || jobDetail.state}} · {{supplyStageLabels[jobDetail.stage] || jobDetail.stage}} · {{progressLabel(jobDetail)}}</p>
        <p v-if="jobDetail.error" class="error" role="alert">任务错误：{{jobDetail.error}}</p>
        <div class="supply-detail-grid">
          <span>提交时间：{{supplyTime(jobDetail.created_at)}}</span><span>完成时间：{{supplyTime(jobDetail.completed_at)}}</span>
          <span>用户：{{jobDetail.user_name || user.name}}</span><span>代理：{{jobDetail.agent_name || '内部使用'}}</span>
        </div>
        <p v-if="jobDetail.strategy || jobDetail.snapshot?.strategy" class="supply-help">快照：{{(jobDetail.strategy || jobDetail.snapshot.strategy).sku_count}} SKU × {{(jobDetail.strategy || jobDetail.snapshot.strategy).link_count}} 链接 · 售价 {{(jobDetail.strategy || jobDetail.snapshot.strategy).price}} · {{infringementLabels[(jobDetail.strategy || jobDetail.snapshot.strategy).infringement_filter || 'include']}}</p>
        <p v-if="canManage && jobFallbackCount" class="supply-title-summary">{{jobFallbackCount}} 条标题使用了兜底，请查看对应链接的失败原因。</p>
        <article v-for="(row,index) in jobLinks" :key="row.index ?? index" class="supply-link-preview">
          <div class="supply-link-heading">
            <b>链接 {{row.title_source==='my_titles'?`L${String(index+1).padStart(2,'0')}`:index+1}}</b>
            <span v-if="canManage || row.title_source==='my_titles'" class="supply-tag" :class="{'supply-title-fallback':row.diagnostics.isFallback}">{{row.diagnostics.sourceLabel}}</span>
          </div>
          <p class="supply-link-title">{{row.title}}</p>
          <div v-if="canManage && (row.diagnostics.error || row.diagnostics.warnings.length)" class="supply-title-diagnostics" :class="{'has-error':row.diagnostics.error}">
            <p v-if="row.diagnostics.error" class="supply-title-error">失败原因：{{row.diagnostics.error}}</p>
            <p v-for="warning in row.diagnostics.warnings" :key="warning" class="supply-title-warning">{{warning}}</p>
          </div>
          <div v-if="canManage && row.unretained_confirmed_attributes?.length" class="supply-title-diagnostics">
            <p>属性识别未保留以下确认属性，已允许继续生成标题：</p>
            <p v-for="attribute in row.unretained_confirmed_attributes" :key="attribute.tag" class="supply-title-warning">{{attribute.tag}}：{{attribute.value}}（{{attribute.reason}}）</p>
          </div>
          <div class="supply-link-images"><img v-for="(asset,assetIndex) in row.materials || row.assets || []" :key="asset.id || assetIndex" :src="imageUrl(asset.url || asset.image_url)" :alt="asset.sku || '素材'" loading="lazy"/></div>
        </article>
        <div class="modal-actions"><button v-if="canDownload(jobDetail)" class="primary" :disabled="!!busy" @click="downloadJob(jobDetail)">下载 Excel</button><span v-else>{{supplyFileStatus(jobDetail)}}</span></div>
      </section>
    </div>
    <div v-if="preview" class="modal-backdrop" @click.self="preview=null"><section v-dialog-focus="{close:()=>{preview=null},busy:false}" class="modal-card supply-dialog supply-image-dialog" role="dialog" aria-modal="true" :aria-label="preview.kind==='template'?'模板图片预览':'素材图片预览'"><button class="modal-close" aria-label="关闭预览" @click="preview=null">×</button><img :src="imageUrl(preview.url)" :alt="preview.name || preview.sku"/><p>{{preview.sku || preview.name}}</p></section></div>
  </section>
</template>

<style scoped>
.supply-title-availability{margin:16px 0;font-size:13px;color:var(--erp-muted)}
.supply-title-workspace{min-width:0}
.supply-title-filters{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;margin-top:4px}
.supply-title-filters input[type=search]{width:min(100%,250px);min-height:38px;margin:0}
.supply-title-sites{display:inline-flex;gap:4px;padding:4px;background:var(--erp-surface-subtle);border:1px solid var(--erp-border);border-radius:10px}
.supply-title-sites button{min-height:34px;padding:6px 15px;border-radius:7px;color:var(--erp-muted);font-size:13px;white-space:nowrap}
.supply-title-sites button[aria-pressed=true]{background:var(--erp-surface,#fff);color:var(--erp-primary);box-shadow:0 1px 3px #1623381a;font-weight:650}
.sync-batch{margin:12px 0;color:var(--erp-muted);font-size:13px}
.sync-confirm{position:relative;width:min(420px,calc(100vw - 32px));padding:24px;border-radius:16px}
.sync-confirm h2{margin:0 36px 18px 0;font-size:19px}
.sync-confirm p{margin:8px 0;font-size:14px;line-height:1.65}
.sync-confirm strong{color:var(--erp-primary)}
.sync-confirm #sync-effect{color:var(--erp-muted)}
.sync-confirm .modal-actions{display:flex;justify-content:flex-end;gap:10px;margin-top:22px}
.sync-batch button{min-height:32px;padding:6px 12px;border-radius:7px}
.sync-batch .primary{background:var(--erp-primary);color:white}
.sync-batch .secondary{background:#e2e8f0;color:#334155}
.sync-batch button:disabled{opacity:.65;cursor:not-allowed}
.supply-title-templates table{table-layout:auto;min-width:790px}
.supply-title-templates input[type=checkbox]{width:16px;height:16px;vertical-align:middle;margin:0}
.supply-title-templates th{white-space:nowrap}
.supply-title-templates tbody td{vertical-align:middle;font-variant-numeric:tabular-nums}
.supply-title-templates .title-name{min-width:100px;max-width:250px;overflow-wrap:anywhere}
.supply-title-templates small{display:block;font-size:12px;color:var(--erp-muted);margin-top:3px;white-space:normal}
.supply-title-templates .sync-toggle{display:inline-flex;align-items:center;vertical-align:middle;border:none;background:none;padding:6px}
.sync-toggle:before{content:"";width:30px;height:18px;border-radius:12px;background:radial-gradient(circle at 9px 9px,white 6px,transparent 7px),#94a3b8}
.sync-toggle[aria-checked=true]:before{background:radial-gradient(circle at 21px 9px,white 6px,transparent 7px),var(--erp-primary)}
.title-template-thumbnail{display:inline-block;width:44px;height:44px;padding:0;border:1px solid var(--erp-border);border-radius:7px;overflow:hidden;vertical-align:middle;cursor:zoom-in}
.title-template-thumbnail img{display:block;width:100%;height:100%;object-fit:cover}
.title-thumbnail-empty{color:var(--erp-muted)}
.supply-title-templates .supply-title-row-actions{gap:2px 16px}
.supply-title-templates .supply-title-row-actions button{min-height:30px;padding:4px 0;border:0;background:transparent;box-shadow:none;color:var(--erp-primary);font-size:13px}
.supply-title-templates .supply-title-row-actions button:hover{text-decoration:underline;text-underline-offset:3px}
.supply-title-templates .supply-title-row-actions button:focus-visible{outline:2px solid var(--erp-primary);outline-offset:2px}
.supply-title-workspace .supply-pagination{margin-top:0}
@media(max-width:1050px){
  .supply-table-wrap.supply-title-templates :is(th,td){padding:10px}
  .supply-title-templates .supply-title-row-actions{gap:0 10px}
}
@media(max-width:670px){
  .title-template-thumbnail{width:24px;height:27px;border-radius:4px}
  .supply-table-wrap.supply-title-templates :is(th,td){padding:9px 5px;min-width:0}
  .supply-table-wrap.supply-title-templates th{font-size:12px;white-space:normal}
  .supply-title-templates .supply-title-row-actions{gap:0 9px}
  .supply-title-templates .supply-title-row-actions button{font-size:12px}
}
.supply-link-title{white-space:pre-wrap;overflow-wrap:anywhere}
.supply-matrix-switch{display:flex;align-items:center;gap:8px;white-space:nowrap}
.supply-catalog .supply-matrix-toggle{display:inline-flex;align-items:center;flex:none;justify-content:flex-start;width:38px;min-width:38px;height:22px;min-height:22px;margin:0;padding:3px;border:0;border-radius:999px;background:#c5cad5;box-shadow:none;cursor:pointer;transition:background .15s}
.supply-catalog .supply-matrix-toggle>span{display:block;width:16px;height:16px;border-radius:50%;background:#fff;box-shadow:0 1px 3px #0002;transition:transform .15s}
.supply-catalog .supply-matrix-toggle[aria-checked=true]{background:var(--erp-primary)}.supply-catalog .supply-matrix-toggle[aria-checked=true]>span{transform:translateX(16px)}
.supply-catalog .supply-matrix-toggle:disabled{opacity:.45;cursor:not-allowed}.supply-catalog .supply-matrix-toggle:focus-visible{outline:2px solid var(--erp-primary);outline-offset:3px}
@media(prefers-reduced-motion:reduce){.supply-catalog .supply-matrix-toggle,.supply-catalog .supply-matrix-toggle>span{transition:none}}

.supply-link-heading{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.supply-title-summary,.supply-tag.supply-title-fallback{background:#fff6df;color:#875c12}
.supply-title-summary{padding:12px 14px;border-radius:8px}
.supply-title-diagnostics{margin:0 0 14px;padding:10px 14px;border-radius:8px;background:#f8fafc;overflow-wrap:anywhere}
.supply-title-diagnostics.has-error{background:#fff7ed;border:1px solid #fed7aa}
.supply-title-diagnostics p{margin:4px 0;white-space:pre-wrap}
.supply-title-diagnostics .supply-title-error{color:#9a3412}
.supply-title-diagnostics .supply-title-warning{color:#64748b}

.supply-strategy-name{max-width:240px;overflow-wrap:anywhere}
.supply-filters.supply-user-filters>label{flex:0 1 320px;width:320px;min-width:0;max-width:100%}
.supply-tag.listed{background:#eaf9ef;color:#167144}
.supply-tag.downloaded{color:#475569}
.supply-tag.not-downloaded{background:#fef3c7;color:#92400e}
.supply-table-wrap.supply-material-list{margin:0;border-color:var(--erp-border);border-radius:15px}
.supply-material-list table{min-width:560px;table-layout:auto}
.supply-material-list.manageable table{min-width:900px}
.supply-table-wrap.supply-material-list th{background:var(--erp-surface-subtle);color:var(--erp-muted);font-size:12px}
.supply-table-wrap.supply-material-list th,.supply-table-wrap.supply-material-list td{padding:14px 19px;vertical-align:middle}
.supply-material-list tr.selected{background:var(--erp-primary-soft)}
.supply-material-list .supply-material-selection{min-width:60px;width:60px}
.supply-material-list code{display:block;max-width:260px;overflow-wrap:anywhere}
.supply-material-list .material-list-thumbnail img{width:50px;height:64px;object-fit:cover}
.supply-template-toolbar{display:flex;align-items:end;flex-wrap:wrap;gap:12px;margin-bottom:20px}
.supply-template-toolbar .supply-template-search{width:280px;max-width:100%}
.supply-template-toolbar label{width:180px;max-width:100%}
.supply-template-toolbar select{margin:0}
.supply-template-layout{grid-template-columns:190px minmax(0,1fr)}
.supply-template-results{min-width:0}
.supply-template-layout .groups button{overflow-wrap:anywhere}
@media(max-width:800px){.supply-template-layout{grid-template-columns:minmax(0,1fr)}}
.supply-ai-dialog{max-width:calc(100vw - 32px)}
.supply-ai-dialog label{display:block;color:inherit}
.supply-ai-dialog input{padding:12px;border-color:var(--erp-control-border);border-radius:10px}
.supply-catalog{min-width:0}.supply-section-heading{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:18px}.supply-section-heading h3{margin:0}.supply-section-heading p{color:#64748b;margin:6px 0}.supply-tabs{overflow-x:auto}.supply-tabs button{flex-shrink:0;white-space:nowrap}.supply-message,.supply-notice{padding:12px 16px;border-radius:8px;margin:12px 0}.supply-message{background:#fff1f2}.supply-notice{background:#effaf3;color:#166534}.supply-filters{display:flex;flex-wrap:wrap;align-items:end;gap:12px;background:#fff;border:1px solid #e2e8f0;padding:16px;border-radius:12px;margin-bottom:18px}.supply-filters label{min-width:140px;flex:1;margin:0}.supply-catalog label,.supply-field{display:flex;flex-direction:column;gap:8px;color:#475569;font-size:13px}.supply-catalog input,.supply-catalog select,.supply-catalog textarea{border:1px solid #d8dfeb;border-radius:7px;background:white;padding:9px 11px;width:100%;font:inherit;color:#0f172a;box-sizing:border-box}.supply-catalog input[type=checkbox]{width:auto;accent-color:var(--erp-primary)}.supply-catalog input:focus,.supply-catalog select:focus,.supply-catalog textarea:focus{outline:2px solid #a5b4fc;outline-offset:1px}.supply-catalog button:disabled{opacity:.5;cursor:not-allowed}.supply-actions{display:flex;align-items:center;flex-wrap:wrap;gap:8px}.supply-actions button{font-size:12px;padding:8px 11px;white-space:nowrap}.supply-check{flex-direction:row!important;align-items:center;white-space:nowrap}.supply-material-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:16px}.supply-material{position:relative;overflow:hidden;background:white;border:1px solid #e2e8f0;border-radius:12px}.supply-image{width:100%;height:220px;border:0!important;border-radius:0!important;background:#f4f6fa!important;padding:0!important}.supply-image img{width:100%;height:100%;object-fit:contain}.supply-select{position:absolute;left:10px;top:10px;background:white;border-radius:5px;padding:7px}.supply-material-body{padding:14px;display:flex;flex-direction:column;gap:9px}.supply-material-body b{font-size:14px;overflow-wrap:anywhere}.supply-material small,.supply-table-wrap small{font-size:12px;color:#64748b;display:block}.supply-tags{display:flex;gap:7px;flex-wrap:wrap}.supply-tag{display:inline-flex;padding:4px 8px;background:#f1f5f9;border-radius:6px;color:#64748b;white-space:nowrap;font-size:12px}.supply-tag.completed{background:#eaf9ef;color:#167144}.supply-tag.failed{background:#fff0f0;color:#b42318}.supply-tag.retry_wait{background:#fff6df;color:#9a6700}.supply-tag.running,.supply-tag.queued{background:#eef2ff;color:#465fe0}.supply-usage-button{padding:0!important;text-align:left!important;color:var(--erp-primary)!important;font-size:12px;border:0!important;background:transparent!important}.supply-pagination{display:flex;align-items:center;justify-content:flex-end;gap:12px;margin-top:20px;color:#64748b;font-size:13px}.supply-pagination label{flex-direction:row;align-items:center}.supply-pagination select{width:75px}.supply-template-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:16px}.supply-card{border:1px solid #e2e8f0;border-radius:12px;padding:20px;background:#fff}.supply-card p{color:#64748b;font-size:13px;line-height:1.6}.supply-fallback{min-height:44px;overflow-wrap:anywhere}.supply-table-wrap{overflow-x:auto;border:1px solid #e2e8f0;border-radius:10px;background:white;margin:14px 0 24px}.supply-table-wrap table{width:100%;border-collapse:collapse;text-align:left;font-size:13px}.supply-table-wrap th{background:#f8fafc;color:#64748b;font-weight:500;padding:12px 16px;white-space:nowrap}.supply-table-wrap td{padding:14px 16px;border-top:1px solid #eef1f5;vertical-align:top;min-width:85px}.supply-table-wrap small{margin-top:7px;max-width:250px;overflow-wrap:anywhere}.supply-help{color:#64748b;font-size:13px;line-height:1.7}.supply-email{overflow-wrap:anywhere}.supply-metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:26px}.supply-metrics article{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:20px;display:flex;flex-direction:column;gap:12px}.supply-metrics span{font-size:13px;color:#64748b}.supply-metrics b{font-size:28px}.supply-settings{max-width:620px;margin-bottom:24px}.supply-settings label{margin:16px 0}.supply-dialog{position:relative;width:min(560px,calc(100vw - 32px));max-height:90vh;overflow:auto;padding:28px}.supply-dialog p{color:#64748b;line-height:1.65;font-size:13px}.supply-dialog p.error{color:#b42318}.supply-dialog form>label{margin-top:16px}.supply-strategy-dialog,.supply-wide-dialog{width:min(900px,calc(100vw - 32px))}.supply-form-grid,.supply-detail-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px}.supply-attributes{border-top:1px solid #e2e8f0;padding-top:8px;margin:20px 0}.supply-attributes small{line-height:1.6;color:#64748b;overflow-wrap:anywhere}.supply-image-dialog{text-align:center}.supply-image-dialog img{max-width:100%;max-height:70vh;object-fit:contain}.supply-detail-grid{font-size:13px;color:#64748b}.supply-link-preview{border-top:1px solid #e2e8f0;padding:16px 0}.supply-link-images{display:flex;gap:8px;overflow:auto}.supply-link-images img{width:100px;height:100px;object-fit:contain;background:#f8fafc}.required{color:#dc2626}@media(max-width:800px){.supply-section-heading{flex-wrap:wrap}.supply-form-grid,.supply-detail-grid{grid-template-columns:1fr}.supply-metrics{grid-template-columns:repeat(2,1fr)}.supply-dialog{padding:24px 18px}.supply-pagination{flex-wrap:wrap;justify-content:center}.supply-material-grid{grid-template-columns:repeat(auto-fill,minmax(170px,1fr))}}
.supply-section-heading.jobs-heading,.supply-actions.supply-job-controls{flex-wrap:wrap}
.supply-job-controls button.job-batch-delete{background:#b42318;color:white;border:0;border-radius:8px;padding:0 14px}
.supply-job-controls button.job-batch-delete:disabled{opacity:.45;cursor:not-allowed}
.supply-table-wrap .job-check{width:42px;min-width:42px;text-align:center}
.job-check input[type=checkbox]{width:16px;height:16px;margin:0;vertical-align:middle}
.supply-job-controls select,.supply-job-controls button{height:36px;box-sizing:border-box;margin:0;font-size:13px}
.supply-job-controls select{width:auto;min-width:120px}
.supply-template-grid{grid-template-columns:repeat(auto-fill,minmax(min(280px,100%),1fr))}
.supply-card{min-width:0;display:flex;flex-direction:column}
.supply-template-cover{position:relative;height:220px;display:flex;align-items:center;justify-content:center;background:#f4f6fa;border-radius:8px;overflow:hidden;margin-bottom:16px;color:#64748b;font-size:13px}
.supply-template-counts{position:absolute;right:8px;top:8px;display:flex;flex-direction:column;gap:3px;padding:7px 9px;border:1px solid var(--erp-control-border);border-radius:7px;background:rgba(255,255,255,.94);color:#475569;font-size:12px;line-height:1.5;box-shadow:0 2px 6px #00000008}
.supply-template-counts strong{color:var(--erp-primary-hover);font-variant-numeric:tabular-nums}
.supply-template-counts small{color:#946200}
.supply-template-cover img{width:100%;height:100%;object-fit:contain}
.supply-template-cover .supply-template-preview{display:block;width:100%;height:100%;padding:0;border:0;border-radius:0;background:transparent;cursor:zoom-in}
.supply-template-preview:focus-visible{outline:2px solid var(--erp-primary);outline-offset:-3px}
.supply-card .supply-section-heading{flex-wrap:nowrap;align-items:flex-start;margin-bottom:0}
.supply-card h3{min-width:0;overflow-wrap:anywhere}
.supply-tag.published{background:#eaf9ef;color:#167144;flex-shrink:0}
.supply-template-field{min-width:0;margin-top:16px}
.supply-template-field-label{display:block;margin-bottom:6px;color:#64748b;font-size:12px;font-weight:600}
.supply-card .supply-template-text{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:4;overflow:hidden;white-space:pre-wrap;overflow-wrap:anywhere}
.supply-template-field p{margin:0;min-height:0}
.supply-template-title-field{padding:12px;background:var(--erp-surface-subtle);border:1px solid var(--erp-border);border-radius:8px}
.supply-template-title-field .supply-template-field-label{color:var(--erp-primary)}
.supply-template-title-field .supply-fallback{color:#334155;font-weight:500}
.supply-card .supply-actions{margin-top:auto;padding-top:18px}
.supply-listing-dialog{max-width:calc(100vw - 32px);display:flex;flex-direction:column;overflow:hidden}
.supply-listing-content{min-height:0;overflow:auto;padding:2px}
.supply-listing-feedback{flex-shrink:0}
.supply-listing-feedback .supply-listing-progress{background:#eef2ff;color:#465fe0}
.supply-listing-feedback .supply-notice{color:#166534}
.supply-listing-dialog .supply-filters{border:0;border-radius:0;padding:0;background:transparent}
.supply-listing-dialog .supply-filters label{flex:0 1 200px;max-width:100%}
.supply-listing-dialog h2,.supply-listing-dialog .modal-actions{flex-shrink:0}
.supply-listing-option{cursor:pointer;gap:0!important;min-width:0}
.supply-listing-dialog .supply-listing-option,.supply-listing-dialog .supply-filters label{margin:0}
.supply-listing-option.selected{border-color:var(--erp-primary);box-shadow:0 0 0 1px var(--erp-text)}
.supply-listing-image{height:120px;background:#f4f6fa}
.supply-listing-image img{width:100%;height:100%;object-fit:contain}
.supply-listing-hover-preview{position:fixed;z-index:100;pointer-events:none;box-sizing:border-box;padding:4px;border:1px solid #e2e8f0;border-radius:10px;background:#fff;box-shadow:0 12px 40px rgb(var(--erp-shadow-rgb) / 25.1%)}
.supply-listing-hover-preview img{display:block;width:100%;height:100%;object-fit:contain;border-radius:6px}
.supply-listing-checkbox{position:absolute;top:6px;left:6px}
.supply-listing-option .supply-material-body{padding:8px;gap:4px}
.supply-listing-option .supply-material-body b{font-size:12px}
.supply-listing-option .supply-material-body small{font-size:11px}
.supply-listing-dialog .modal-actions{flex-wrap:wrap}
.supply-listing-dialog .supply-material-grid{grid-template-columns:repeat(auto-fill,minmax(min(120px,100%),1fr));gap:10px}
.supply-filters.supply-material-filters{background:transparent;border:0;border-radius:0;padding:0}
.supply-material-filters label{flex:0 0 220px;width:220px;min-width:0;max-width:100%}
.supply-material-filters .supply-material-status-filter{flex-basis:160px;width:160px}
.supply-material-filters .supply-material-search-filter{flex-basis:240px;width:240px}
</style>
