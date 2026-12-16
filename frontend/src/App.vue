<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import axios from 'axios'
import TkCollection from './TkCollection.vue'
import TemplateSelect from './TemplateSelect.vue'
import DateTimePicker from './DateTimePicker.vue'
import { dateTimeInstant } from './date-time'
import { candidateUnavailable, createImagePreparer, type AICandidate, type AIPreparation } from './ai-image-preparation'
import SearchableSelect from './SearchableSelect.vue'
import ShopDataHeading from './ShopDataHeading.vue'
import CrossCompanyCollection from './CrossCompanyCollection.vue'
import MaterialTransferDialog from './MaterialTransferDialog.vue'
import CreativeUploadNotice from './CreativeUploadNotice.vue'
import CreativeMaterials from './CreativeMaterials.vue'
import CreativeTasks from './CreativeTasks.vue'
import CreativeResourceOptions from './CreativeResourceOptions.vue'
import PrintFitSecondStage from './PrintFitSecondStage.vue'
import { printFitReferenceLibraries, printFitSecondStage, type CreativeMaterialImage, type CreativePromptPreset, type CreativePromptStage, type PrintFitSecondStageInput, type PrintFitSelection } from './creative-materials'
import { creativeSourceFolder, creativeTaskLabel, type CreativeTaskOption } from './creative-tasks'
import CreativeResourcePagination from './CreativeResourcePagination.vue'
import TaskResultGallery from './TaskResultGallery.vue'
import AIImagePreparationPanel from './AIImagePreparationPanel.vue'
import MemberAISettings from './MemberAISettings.vue'
import MemberGroupCard from './MemberGroupCard.vue'
import AccountMenu from './AccountMenu.vue'
import { uploadCreativeImages, type CreativeSubmissionNotice, type CreativeUploadAsset } from './creative-upload'
import InfringementToggle from './InfringementToggle.vue'
import InfringementBadge from './InfringementBadge.vue'
import InfringementActions from './InfringementActions.vue'
import StyleSelect from './StyleSelect.vue'
import { applySelectedStyle, commonStyleTemplate, materialStyleKinds, styleOptions, type MaterialStyle, type MaterialStyleKind } from './material-styles'
import { deduplicatedImageUpload, imageSha256, transferItem, type MaterialTransferItem } from './material-transfer'
import { dialogFocus as vDialogFocus } from './dialog-focus'
import { categorySites, categorySiteLabel } from './category-sites'
import { titleMarket, titleMarkets, titleMarketParams, invalidateTitleMarket, type TitleSite } from './title-markets'
import { batchTitleRequest, createBatchTitleGenerator, emptyTitleGenerationProgress, hasValidBatchTitles, isUnfinishedTitle, titleGenerationStatusLabels, type BatchTitleGroup } from './batch-title-generation'
import { createPersistentTitleGenerator } from './persistent-title-generation'
import { createTaskBatchRetrier } from './task-batch-retry'
import { createTaskPageLoader } from './task-page-loader'
import { shippingInsuranceError, shippingInsuranceSelection, type ShippingInsurance } from './tiktok-export'

const pageSizeOptions = [20, 50, 100, 500, 1000]
const SupplyCatalog = defineAsyncComponent(() => import('./SupplyCatalog.vue'))
const TitleLibrary = defineAsyncComponent(() => import('./TitleLibrary.vue'))
const TKMatrix = defineAsyncComponent(() => import('./hub/TKMatrix.vue'))
const FinancePage = defineAsyncComponent(() => import('./FinancePage.vue'))
const OperationStatistics = defineAsyncComponent(() => import('./OperationStatistics.vue'))
const productLibraryPageSizeOptions = [...pageSizeOptions, 2000]
const materialPageSizeOptions = [...pageSizeOptions, 2000]

const api = axios.create({ baseURL: import.meta.env.VITE_API_URL || 'http://localhost:8000' })
const token = ref(localStorage.getItem('haitoro_token') || '')

const aiCandidates = ref<Record<string,AICandidate>>({})
const aiPreparationProgress = ref<AIPreparation | null>(null), aiPreparationRetrying = ref(false)
const aiPreparationBusy = ref(false), aiPreparationSubmitting = ref(false), aiPreparationError = ref('')
const aiPreparationJobId = ref<number | null>(null), showImagePreparationDialog = ref(false)
const aiReviewContext = ref<any>(null)
const aiPreparationFailed = computed(() => !!aiPreparationError.value || !!aiPreparationProgress.value?.failed)
const aiPreparationRunning = computed(() => aiPreparationBusy.value || aiPreparationRetrying.value || aiPreparationProgress.value?.state === 'running')
const aiPreparationInline = computed(() => aiReviewContext.value?.kind === 'claim' && showBatchClaimDialog.value || aiReviewContext.value?.kind === 'review' && showBatchImageReviewDialog.value || aiReviewContext.value?.kind === 'workspace' && showDraftImageDialog.value)
function preparationMessage(exc:any) { return typeof exc.response?.data?.detail === 'string' ? exc.response.data.detail : exc.message || '图片保存失败，请稍后重试' }
function preparationStorageKey() { return user.value ? `haitoro_image_preparation:${user.value.company_id}:${user.value.id}` : null }
function savePreparationReference() {
  const key=preparationStorageKey()
  if(!key || !aiPreparationJobId.value) return
  try { localStorage.setItem(key,JSON.stringify({id:aiPreparationJobId.value,context:aiReviewContext.value})) } catch { /* 存储空间不可用时，本页仍可继续等待。 */ }
}
function updateImagePreparation(data:AIPreparation) {
  aiPreparationError.value=''
  aiPreparationProgress.value=data
  aiPreparationJobId.value=data.id
  savePreparationReference()
  for (const item of data.items) {
    const existing=aiCandidates.value[item.source_url] || {id:item.candidate_id,source_url:item.source_url,display_url:item.source_url,state:item.state}
    const next={...existing,state:item.state,error:item.error,display_url:item.url || existing.display_url}
    aiCandidates.value[item.source_url]=next
    if(item.url) aiCandidates.value[item.url]=next
  }
}
const imagePreparer = createImagePreparer(api, () => `Bearer ${token.value}`, updateImagePreparation, undefined, data=>{
  updateImagePreparation(data)
  if(!aiPreparationInline.value && !showImagePreparationDialog.value) void monitorImagePreparation()
})
function rememberCandidates(value:any) {
  if(!value || typeof value!=='object') return
  if(Array.isArray(value)) { value.forEach(rememberCandidates); return }
  if(Array.isArray(value.result_images)) for(const item of value.result_images) {
    aiCandidates.value[item.source_url]=item
    aiCandidates.value[item.display_url]=item
  }
  for(const [key,item] of Object.entries(value)) if(!['result_images','parameters','result_map'].includes(key)) rememberCandidates(item)
}
function originalCandidateUrl(url:string) { return aiCandidates.value[url]?.source_url || url }
function candidateSelectable(url:string) { return !candidateUnavailable(aiCandidates.value[url]) }
function candidateStatusText(url:string) {
  const item=aiCandidates.value[url]
  if(!item) return ''
  if(item.state==='ready') return '已永久保存'
  if(candidateUnavailable(item)) return item.error || '候选图已过期，无法采用'
  return item.expires_at ? `候选图保留至 ${new Date(item.expires_at).toLocaleDateString()}` : ''
}
async function prepareImageUrls(urls:string[]) {
  const candidates=urls.map(url=>aiCandidates.value[url]).filter((item):item is AICandidate=>Boolean(item))
  const invalid=candidates.find(item=>candidateUnavailable(item))
  if(invalid) throw new Error(invalid.error || '所选候选图已过期，无法采用')
  const ids=[...new Set(candidates.filter(item=>item.state!=='ready').map(item=>item.id))]
  if(!ids.length) return
  if(aiPreparationBusy.value || aiPreparationRetrying.value) throw new Error('图片正在保存，请勿重复提交')
  if(aiPreparationProgress.value?.state==='running' && ids.some(id=>!aiPreparationProgress.value!.items.some(item=>item.candidate_id===id))) throw new Error('已有一批图片正在保存，请先在任务中心查看进度')
  imagePreparer.cancel()
  aiPreparationBusy.value=true; aiPreparationError.value=''; aiPreparationSubmitting.value=false
  if(!aiPreparationInline.value) showImagePreparationDialog.value=true
  try { await imagePreparer.prepare(ids) }
  catch(exc) { if(!preparationMessage(exc).includes('停止等待')) aiPreparationError.value=preparationMessage(exc); throw exc }
  finally { aiPreparationBusy.value=false }
}
async function retryImagePreparation() {
  if(!aiPreparationProgress.value || aiPreparationRunning.value) return
  imagePreparer.cancel()
  aiPreparationRetrying.value=true
  aiPreparationError.value=''
  try { await imagePreparer.retry(aiPreparationProgress.value.id); showToast('图片已永久保存，请确认审核') }
  catch(e:any) { if(!preparationMessage(e).includes('停止等待')) aiPreparationError.value=preparationMessage(e) }
  finally { aiPreparationRetrying.value=false }
}
function stopImagePreparation() { imagePreparer.cancel(); aiPreparationProgress.value=null; aiPreparationJobId.value=null; aiPreparationError.value=''; aiPreparationSubmitting.value=false; showImagePreparationDialog.value=false }
function clearImagePreparation() {
  const key=preparationStorageKey()
  if(key) { try { localStorage.removeItem(key) } catch { /* 浏览器禁用本地存储不影响已完成的审核。 */ } }
  stopImagePreparation(); aiReviewContext.value=null
}
async function monitorImagePreparation() {
  const id=aiPreparationJobId.value
  if(!id) return
  try { await imagePreparer.resume(id) }
  catch(exc:any) { if(aiPreparationJobId.value===id && !String(exc.message).includes('停止等待')) aiPreparationError.value=preparationMessage(exc) }
}
function backgroundImagePreparation() {
  if(aiPreparationSubmitting.value) return
  imagePreparer.cancel()
  showImagePreparationDialog.value=false
  if(aiReviewContext.value?.kind==='claim') showBatchClaimDialog.value=false
  if(aiReviewContext.value?.kind==='review') showBatchImageReviewDialog.value=false
  if(aiReviewContext.value?.kind==='workspace') showDraftImageDialog.value=false
  // 只恢复进度查询，不延续被关闭页面中的审核提交。
  void monitorImagePreparation()
}
function adjustImagePreparation() { clearImagePreparation() }
function closeImageWorkspace() {
  if(aiPreparationSubmitting.value) return
  if(aiReviewContext.value?.kind==='workspace' && aiPreparationRunning.value) backgroundImagePreparation()
  else if(!imageConfirmSaving.value) showDraftImageDialog.value=false
}
async function restoreImagePreparation() {
  const key=preparationStorageKey()
  if(!key) return
  try {
    const saved=JSON.parse(localStorage.getItem(key) || 'null')
    if(saved && Number.isSafeInteger(saved.id) && saved.id>0) { aiPreparationJobId.value=saved.id; aiReviewContext.value=saved.context; await monitorImagePreparation() }
  } catch { /* 忽略已损坏的本地进度记录。 */ }
}
async function openImagePreparation() {
  if(!aiPreparationBusy.value && !aiPreparationRetrying.value) { imagePreparer.cancel(); void monitorImagePreparation() }
  const context=aiReviewContext.value
  if(context?.kind==='claim') {
    selectedTaskIds.value=context.taskIds
    await openBatchClaimDialog(context.taskIds)
    selectedBatchClaimImages.value=new Set(context.selected)
    batchClaimInfringement.value={...context.infringement}
  } else if(context?.kind==='review') {
    selectedDraftIds.value=context.draftIds
    await openBatchImageReview(context.taskType,context.draftIds,true)
    batchImageReviewSelections.value={...context.selections}
    batchCarouselReviewNextStage.value=context.nextStage
  } else if(context?.kind==='workspace') {
    await openImageWorkspace({id:context.draftId},context.mode)
    if(imageDraft.value) { imageDraft.value.carousel_items=context.items; carouselConfirmNextStage.value=context.nextStage }
  } else showImagePreparationDialog.value=true
  if(!aiPreparationInline.value) showImagePreparationDialog.value=true
}
watch(token,()=>{ taskPageLoader.cancel(); stopImagePreparation(); aiCandidates.value={}; aiReviewContext.value=null }, { flush: 'sync' })
const isAdoptionRequest=(url:string)=>/\/(claim-materials|images\/confirm|apply)$/.test(url) || url.endsWith('/drafts/batch-image-review/confirm')
api.interceptors.request.use(async config=>{
  if(isAdoptionRequest(config.url || '')) {
    const requestToken=token.value
    const payload=config.data || {}
    const urls=[...(payload.result_urls || []),...(payload.result_url ? [payload.result_url] : []),
      ...(payload.image_items || []).map((item:any)=>item.result_url),
      ...(payload.selections || []).flatMap((item:any)=>item.result_urls || [])]
    await prepareImageUrls(urls)
    if(requestToken!==token.value) throw new Error('登录状态已变化，请重新确认审核')
    if(aiPreparationProgress.value) aiPreparationSubmitting.value=true
  }
  return config
})
api.interceptors.response.use(response=>{
  if(!response.config.headers?.Authorization || String(response.config.headers.Authorization)===`Bearer ${token.value}`) {
    rememberCandidates(response.data)
    if(isAdoptionRequest(response.config.url || '') && aiPreparationProgress.value?.state==='ready') clearImagePreparation()
  }
  return response
},exc=>{
  if(isAdoptionRequest(exc.config?.url || '')) aiPreparationSubmitting.value=false
  return Promise.reject(exc)
})
const grsaiCompanyId=ref(''), grsaiCompanyEnabled=ref(false), grsaiOverrideCount=ref(0), grsaiStorageSaving=ref(false)
const storageMember=ref<any>(null), showCompanyStorage=ref(false), companyStorageDraft=ref(''), companyStorageError=ref('')
function openCompanyStorage() { companyStorageDraft.value=grsaiCompanyId.value; companyStorageError.value=''; showCompanyStorage.value=true }
async function loadGrsaiStorage() {
  const {data}=await api.get('/company/grsai-storage',{headers:{Authorization:`Bearer ${token.value}`}})
  grsaiCompanyId.value=data.storage_id || ''; grsaiCompanyEnabled.value=data.direct_enabled; grsaiOverrideCount.value=data.override_count
}
async function saveGrsaiStorage() {
  grsaiStorageSaving.value=true
  try {
    await api.put('/company/grsai-storage',{storage_id:companyStorageDraft.value.trim() || null},{headers:headers.value})
    await loadGrsaiStorage(); showCompanyStorage.value=false; showToast('公司默认存储库已保存')
  } catch(e:any) { companyStorageError.value=typeof e.response?.data?.detail==='string' ? e.response.data.detail : '保存失败，请检查存储库 ID' }
  finally {grsaiStorageSaving.value=false}
}
async function resetGrsaiStorage() {
  if(!confirm(`将 ${grsaiOverrideCount.value} 位成员的单独存储设置恢复为公司默认，包含停用成员。API Key 保持不变。确认继续？`)) return
  grsaiStorageSaving.value=true
  try {
    const {data}=await api.post('/members/grsai-storage/use-company-default',{}, {headers:headers.value})
    await refreshMemberList(); showToast(`已更新 ${data.updated} 个成员的存储设置`)
  } catch(e:any) {showToast(e.response?.data?.detail || '更新失败')}
  finally {grsaiStorageSaving.value=false}
}
function openMemberStorage(member:any) { storageMember.value=member }

const route = useRoute()
const router = useRouter()
const workspaceRouteNames = new Set(['tk-collection', 'collection', 'collection-history', 'operation-statistics', 'templates', 'pod', 'creative-resources', 'tasks', 'materials', 'drafts', 'product-library', 'title-library', 'supply', 'miaoshou', 'members', 'finance', 'shops', 'tiktok-catalogs'])
const page = computed<string>({
  get: () => workspaceRouteNames.has(String(route.name)) ? String(route.name) : 'templates',
  set: value => { if (workspaceRouteNames.has(value) && value !== route.name) void router.push({ name: value }) },
})
const email = ref('')
const password = ref('')
const user = ref<any>(null), company = ref<any>(null), shops = ref<any[]>([]), templates = ref<any[]>([]), templateGroups = ref<any[]>([]), tasks = ref<any[]>([]), materialAssets = ref<any[]>([]), drafts = ref<any[]>([]), members = ref<any[]>([]), operatorGroups = ref<any[]>([]), aiProviders = ref<any[]>([])
const canEditMyAccount = computed(() => user.value?.role === 'company_admin')
watch(()=>user.value ? `${user.value.company_id}:${user.value.id}` : '',()=>{ stopImagePreparation(); aiReviewContext.value=null; if(user.value) void restoreImagePreparation() })
const loading = ref(false), error = ref('')
const toast = ref('')
const tkCollectionEnabled = ref(false)
const crossCompanyCollectionEnabled = ref(false)
const materialCollectionDetail = ref<any>(null)
const templateQuery = ref(''), activeGroupId = ref<number | null>(null), selectedTemplateId = ref<number | null>(null)
const showGroupDialog = ref(false), showTemplateDialog = ref(false), templateFormTab = ref<'basic' | 'product' | 'logistics' | 'ai-prompts'>('basic'), newGroupName = ref(''), newTemplateName = ref(''), newTemplateDescription = ref(''), newTemplateTitleTemplate = ref(''), newTemplateProductDescription = ref(''), newTemplateSizeChart = ref<File | null>(null), newTemplateSizeChartPreview = ref(''), newTemplateGroupId = ref<number | null>(null), newTemplateImage = ref<File | null>(null), newTemplateImagePreview = ref(''), newPackageWeight = ref<number | null>(null), newPackageLength = ref<number | null>(null), newPackageWidth = ref<number | null>(null), newPackageHeight = ref<number | null>(null), newSkuSizeOptions = ref<string[]>([]), newTemplateAiPrompts = ref<{name:string; content:string}[]>([]), editingTemplate = ref<any>(null)
const showMemberDialog = ref(false), editingMember = ref<any>(null), memberForm = ref({ name: '', user_code: '', email: '', password: '', is_active: true, role: 'member', group_id: null as number | null, design_group_id: null as number | null }), memberSaving = ref(false), memberFormError = ref(''), memberListRefreshing = ref(false)
const memberSupplyGrantSaving = ref(false)
const memberCreativeGrantSaving = ref(false)
const memberPermissionDetails = [
  {
    label: '货盘管理',
    eligible: '普通运营和运营组长',
    actions: [
      '上架、下架货盘素材，设置本公司产品模板的公开状态。',
      '查看本公司的货盘用户、代理、任务及数据统计。',
      '货盘用户和代理的增改、兜底标题及 AI 配置由公司管理员管理。',
    ],
  },
  {
    label: '创作管理',
    eligible: '普通运营、运营组长、普通美工和美工组长',
    actions: [
      '新建、重命名和同层移动本公司的创作素材目录。',
      '可删除空目录，关联的创作任务须已完成。',
      '创建创作任务。',
    ],
  },
  {
    label: '标题词库管理',
    eligible: '普通运营和运营组长',
    actions: [
      '管理本公司词库的关键词、分类和标签。',
      '维护模板词库配置，管理词库导入和入库。',
      '查看本公司的词库使用统计。',
    ],
  },
]
const memberPermissionDetail = ref<typeof memberPermissionDetails[number] | null>(null)
function closeMemberPermissionDetail() { memberPermissionDetail.value = null }
const creativeEmployeeRoles = ['member', 'team_leader', 'designer', 'design_leader']
const canManageCreative = computed(() => user.value?.role === 'company_admin' ||
  (creativeEmployeeRoles.includes(user.value?.role) && user.value?.creative_admin === true))
const memberMatrixGrantSaving = ref(false)
const memberMatrixGrants = ref<Record<number,{enabled:boolean;view_scope:'own'|'company';revision:number}>>({})
const memberTitleGrantSaving = ref(false)
const showOperatorGroupDialog = ref(false), editingOperatorGroup = ref<any>(null), operatorGroupForm = ref({ name: '', leader_user_id: null as number | null }), operatorGroupSaving = ref(false), operatorGroupError = ref('')
const showMyAccountDialog = ref(false), myName = ref(''), myUserCode = ref(''), myAccountSaving = ref(false)
const managedShops = ref<any[]>([]), shopLoading = ref(false), shopError = ref('')
const showMiaoshouDialog = ref(false), miaoshouForm = ref({ app_id: '', app_secret: '' }), miaoshouSaving = ref(false)
const tiktokCatalogs = ref<any[]>([]), tiktokCatalogLoading = ref(false), tiktokCatalogError = ref(''), tiktokCatalogListRefreshing = ref(false)
const showTiktokCatalogDialog = ref(false), tiktokCatalogName = ref(''), tiktokCatalogFile = ref<File | null>(null)
const tiktokCatalogSite = ref('MY'), tiktokCatalogSiteFilter = ref('')
const tiktokCatalogTypeTab = ref<'tiktok_local'|'tiktok_cross_border'|'shopee_basic'>('tiktok_local')
const showTiktokCatalogDetailDialog = ref(false), managingTiktokCatalog = ref<any>(null), managingTiktokCatalogOptions = ref<any>(null), managingTiktokCategory = ref('')
const materialUploading = ref(false), materialUploadError = ref('')
const materialTemplateDownloading = ref(false), materialImportPreviewing = ref(false), materialImportSaving = ref(false)
const materialImportFileInput = ref<HTMLInputElement | null>(null), showMaterialImportDialog = ref(false)
const materialImportItems = ref<{url:string; exists:boolean; selected:boolean; is_infringing:boolean; style_id:number | null; failed?:boolean}[]>([])
const materialImportTemplateId = ref<number | null>(null), materialImportError = ref('')
const materialImportSelectedCount = computed(() => materialImportItems.value.filter(item => item.selected).length)
function materialSourceLabel(source:string) { return ({ai_created:'AI创作',local_upload:'本地上传',imported:'导入',cross_company:'采集',tk_collection:'TK 采集'} as Record<string,string>)[source] || '本地上传' }

const selectedMaterialAssetIds = ref<number[]>([]), materialTemplateFilterId = ref<number | null>(null), showMaterialDraftDialog = ref(false), materialDraftTemplateId = ref<number | null>(null), materialDraftTitle = ref(''), materialDraftProductDescription = ref(''), materialDraftSizeChartPreview = ref(''), materialDraftTitleGenerating = ref(false), materialDraftSaving = ref(false)
const materialDraftAdditionalRequirements = ref(''), showDraftAdditionalRequirements = ref(false), showDraftTitleHelp = ref(false)
watch(showMaterialDraftDialog, () => { materialDraftTitleSite.value = 'MY'; materialDraftTitleResult.value=null; materialDraftAdditionalRequirements.value = ''; showDraftAdditionalRequirements.value = false; showDraftTitleHelp.value = false })

const materialTitlePlatform = ref('TikTok')
const materialDraftTitleSite = ref<TitleSite>('MY'), materialBatchTitleSite = ref<TitleSite>('MY')
let materialDraftGenerationRevision = 0
watch([showMaterialDraftDialog, materialDraftTitleSite], () => { materialDraftGenerationRevision++; materialDraftTitleResult.value = null }, { flush: 'sync' })
type TitleMethod = 'prompt' | 'library'
const materialDraftTitleMethod = ref<TitleMethod>('prompt'), materialBatchTitleMethod = ref<TitleMethod>('prompt')
const materialDraftTitleResult = ref<any>(null)
const materialDraftTitleManualRevision = ref(0)
watch(materialDraftTitle,()=>{materialDraftTitleManualRevision.value++})
const libraryDraftMode = ref(false), libraryDraftSelection = ref<any[]>([]), materialDraftTitleEdited = ref(false)
const materialDraftAssets = ref<any[]>([]), draggedMaterialDraftAssetId = ref<number | null>(null)
type MaterialUsageTab = 'unused' | 'used'
const activeMaterialUsageTab = ref<MaterialUsageTab>('unused')
const materialUsageTabs: {key: MaterialUsageTab; label: string}[] = [{key:'unused', label:'未使用'}, {key:'used', label:'已使用'}]
type MaterialBatchGroup = BatchTitleGroup & {manualTitle?:boolean; generation_id?:number; titleWarnings?:string[]; titleKeywords?:any[];assets:any[]; additionalRequirements:string; showAdditionalRequirements:boolean; showTitleHelp:boolean}
const showMaterialBatchDraftDialog = ref(false), materialBatchGroupSize = ref<5|6|7|8>(5), materialBatchMode = ref<'sequential'|'random'>('sequential'), materialBatchGroups = ref<MaterialBatchGroup[]>([]), materialBatchSaving = ref(false)
const draggedMaterialBatchAsset = ref<{groupIndex:number; assetId:number} | null>(null)
let materialBatchGroupId = 0
const materialBatchTitleProgress = ref(emptyTitleGenerationProgress())
const materialBatchControlsLocked = computed(() => materialBatchSaving.value || materialBatchTitleProgress.value.running)
const materialBatchTitlesValid = computed(() => hasValidBatchTitles(materialBatchGroups.value))
const materialBatchUnfinishedTitles = computed(() => materialBatchGroups.value.filter(isUnfinishedTitle))
const legacyMaterialBatchTitleGenerator = createBatchTitleGenerator<MaterialBatchGroup>({
  progress: materialBatchTitleProgress.value,
  generate: async (group, signal) => {
    const request = batchTitleRequest(draftSelectionTemplateId.value!, libraryDraftMode.value, group.assets[0], group.additionalRequirements)
    const { data } = await api.post(request.url, request.payload, { headers: headers.value, signal, timeout: 60000 })
    return data.title
  },
  isCurrent: group => showMaterialBatchDraftDialog.value && materialBatchGroups.value.includes(group),
  onFatal: message => showToast(message),
  onGenerated: group => {group.titleMarketStale=false;group.generation_id=undefined;group.titleWarnings=[];group.titleKeywords=[]},
})
const persistentMaterialBatchTitleGenerator = createPersistentTitleGenerator<MaterialBatchGroup>({
  progress: materialBatchTitleProgress.value,
  submit: async groups => (await api.post('/title-generation-jobs', {template_id:draftSelectionTemplateId.value, request_key:crypto.randomUUID(), from_library:libraryDraftMode.value, platform:materialTitlePlatform.value, ...titleMarketParams(materialBatchTitleSite.value), groups:groups.map(group=>({key:String(group.id),source:libraryDraftMode.value?librarySource(group.assets[0]):{source_type:'material',id:group.assets[0].id}}))}, {headers:headers.value})).data,
  poll: async id => (await api.get(`/title-tasks/${id}`,{headers:headers.value})).data,
  cancel: async id => api.post(`/title-tasks/${id}/cancel`,{}, {headers:headers.value}),
  isCurrent: group => showMaterialBatchDraftDialog.value && materialBatchGroups.value.includes(group),
  onError: message => showToast(message),
})
const materialBatchTitleGenerator = {
  run(groups:MaterialBatchGroup[], method:TitleMethod='prompt') {
    materialBatchTitleMethod.value=method
    return (method==='library'?persistentMaterialBatchTitleGenerator:legacyMaterialBatchTitleGenerator).run(groups.filter(group=>!group.manualTitle))
  },
  stop(){persistentMaterialBatchTitleGenerator.stop();legacyMaterialBatchTitleGenerator.stop()},
  reset(){persistentMaterialBatchTitleGenerator.reset();legacyMaterialBatchTitleGenerator.reset()},
}
watch(materialBatchTitleSite, () => { materialBatchTitleGenerator.reset(); invalidateTitleMarket(materialBatchGroups.value) }, { flush: 'sync' })
watch(materialTitlePlatform,()=>{materialDraftTitleResult.value=null;materialBatchTitleGenerator.reset();for(const group of materialBatchGroups.value){group.generation_id=undefined;group.titleWarnings=[];group.titleKeywords=[]}})
watch(showMaterialBatchDraftDialog, visible => {
  if (visible) materialBatchTitleSite.value = 'MY'
  if (!visible) materialBatchTitleGenerator.reset()
  for (const group of materialBatchGroups.value) { group.additionalRequirements = ''; group.showAdditionalRequirements = false; group.showTitleHelp = false }
}, { flush: 'sync' })
const pendingMaterialUploadFiles = ref<{file:File; preview:string; selected:boolean; is_infringing:boolean; style_id:number | null}[]>([]), showMaterialUploadDialog = ref(false), materialUploadTemplateId = ref<number | null>(null)
watch(showMaterialUploadDialog, visible => {
  if (!visible) clearMaterialUploadPreviews()
}, { flush: 'sync' })
function clearMaterialUploadPreviews() {
  pendingMaterialUploadFiles.value.forEach(item => URL.revokeObjectURL(item.preview))
  pendingMaterialUploadFiles.value = []
}
onUnmounted(clearMaterialUploadPreviews)
const batchClaimInfringement = ref<Record<string, boolean>>({})
function setImportInfringement(value:boolean) { materialImportItems.value.forEach(item => { if(item.selected) item.is_infringing=value }) }
function setUploadInfringement(value:boolean) { pendingMaterialUploadFiles.value.forEach(item => { if(item.selected) item.is_infringing=value }) }
function setBatchClaimInfringement(value:boolean) { selectedBatchClaimImages.value.forEach(key => { batchClaimInfringement.value[key]=value }) }
const MATERIAL_UPLOAD_MAX_FILES = 100, IMAGE_UPLOAD_RETRY = 2
const templateSaving = ref(false)
const ALLOWED_IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp'], MAX_IMAGE_BYTES = 3 * 1024 * 1024
const showDraftEditDialog = ref(false), editingDraft = ref<any>(null), draftEditTitle = ref(''), draftEditProductDescription = ref(''), draftEditSaving = ref(false), draftEditError = ref('')
const publishingDraftId = ref<number | null>(null), skippingCarouselDraftId = ref<number | null>(null), skippingMainImageDraftId = ref<number | null>(null), dispatchingDraftStage = ref<''|'carousel_pending'|'main_image_pending'|'ready_to_publish'>('')
const selectedDraftIds = ref<number[]>([]), showTiktokExportDialog = ref(false), tiktokExportOptions = ref<any>(null), tiktokExportLoading = ref(false), tiktokExportError = ref('')
const tiktokExportShippingInsurance = ref<ShippingInsurance | null>(null)
const showShopeeExportDialog = ref(false), shopeeExportOptions = ref<any>(null), shopeeExportLoading = ref(false), shopeeExportError = ref('')
const showMiaoshouPublishDialog = ref(false), miaoshouPublishDraftIds = ref<number[]>([]), miaoshouPublishShopId = ref<number | null>(null), miaoshouPublishing = ref(false), miaoshouPublishCompleted = ref(0), miaoshouPublishFailed = ref(0)
const showBatchCarouselDialog = ref(false), showBatchMainImageDialog = ref(false), batchCarouselSaving = ref(false), batchMainImageSaving = ref(false), batchCarouselSkipping = ref(false), batchMainImageSkipping = ref(false), batchCarouselSelections = ref<Record<number,string[]>>({}), batchMainImageSelections = ref<Record<number,string[]>>({})
const showBatchImageReviewDialog = ref(false), batchImageReviewLoading = ref(false), batchImageReviewSaving = ref(false), batchImageReviewType = ref<'carousel'|'main_image'>('carousel'), batchImageReviewDrafts = ref<any[]>([]), batchImageReviewSelections = ref<Record<number,string[]>>({}), batchCarouselReviewNextStage = ref<'main_image_pending'|'ready_to_publish'>('main_image_pending')
const MAX_DRAFT_BATCH_SIZE = 100
const tiktokExportCatalogId = ref<number | null>(null), tiktokExportCategory = ref(''), tiktokExportDefaultPrice = ref<number | null>(null), tiktokExportDefaultQuantity = ref<number>(999), tiktokExportCod = ref<'Y' | 'N'>('Y'), tiktokExportAttributes = ref<Record<string, string>>({}), tiktokExportOverrides = ref<Record<number, {price:number | null; quantity:number | null}>>({})
const TIKTOK_EXPORT_ATTRIBUTE_PRESETS_VERSION = 'v1'
const shopeeExportCatalogId = ref<number | null>(null), shopeeExportCategoryId = ref(''), shopeeExportDefaultPrice = ref<number | null>(null), shopeeExportDefaultQuantity = ref<number>(999), shopeeExportChannels = ref<string[]>([]), shopeeExportOverrides = ref<Record<number,{price:number|null;quantity:number|null}>>({})
const draftSourceFilter = ref<'' | 'tk_collection' | 'other'>('')
const draftPageSize = ref(20), currentDraftPage = ref(1), draftTemplateFilterId = ref<number | null>(null), draftCreatorFilterId = ref<number | null>(null), draftListRefreshing = ref(false)
const productLibraryItems = ref<any[]>([]), productLibraryTotal = ref(0), productLibraryPage = ref(1), productLibraryPageSize = ref(20), productLibraryLoading = ref(false), productLibraryImporting = ref(false), productLibraryDownloading = ref(false)
const productLibraryStatisticsSubmitting = ref(false)
const productLibraryStatisticsTask = ref<any>(null)
const productLibraryStatisticsRunning = computed(() => ['queued','running'].includes(productLibraryStatisticsTask.value?.status))
const productLibraryRankingItems = ref<any[]>([]), productLibraryRankingTotal = ref(0), productLibraryRankingPage = ref(1), productLibraryRankingPageSize = ref(20), productLibraryRankingLoading = ref(false)
const productLibraryRankingDate = ref<string | null>(null), productLibraryRankingThroughDate = ref<string | null>(null), productLibraryRankingError = ref('')
const productLibraryShops = ref<any[]>([]), productLibraryShopsLoading = ref(false), productLibraryAssigningId = ref<number | null>(null)
let productLibraryRankingRequestId = 0
const stagnantMaterials = ref<any[]>([]), stagnantTotal = ref(0), stagnantPage = ref(1), stagnantPageSize = ref(20), stagnantCreatorId = ref<number | null>(null), stagnantLoading = ref(false), stagnantError = ref('')
let stagnantRequestId = 0
const newImages = ref<any[]>([]), newImagesTotal = ref(0), newImagesPage = ref(1), newImagesPageSize = ref(20), newImagesCreatorId = ref<number | null>(null), newImagesUsageStatus = ref<'all'|'unused'|'used'>('all'), newImagesLoading = ref(false), newImagesError = ref('')
let newImagesRequestId = 0
type ProductLibraryTab = 'shops' | 'products' | 'top7' | 'top15' | 'top30' | 'new_images' | 'stagnant' | 'potential' | 'hot' | 'booming'
const activeProductLibraryTab = ref<ProductLibraryTab>('products')
const productLibraryTabs: {key:ProductLibraryTab;label:string}[] = [
  {key:'shops',label:'店铺管理'}, {key:'products',label:'排行榜'}, {key:'top7',label:'7天热销TOP50'}, {key:'top15',label:'15天热销TOP50'},
  {key:'top30',label:'30天热销TOP50'}, {key:'potential',label:'潜力款'},
  {key:'hot',label:'热销款'}, {key:'booming',label:'旺款'}, {key:'stagnant',label:'滞销款'}, {key:'new_images',label:'新图'},
]
const productLibraryRankingTabKeys = new Set<ProductLibraryTab>(['top7','top15','top30','potential','hot','booming'])
const productLibraryTopTabKeys = new Set<ProductLibraryTab>(['top7','top15','top30'])
const productLibraryCategoryDescriptions: Partial<Record<ProductLibraryTab,string>> = {
  stagnant:'素材创建超过 90 天且历史累计 0 订单',
  new_images:'近 5 天新增的素材',
  potential:'近7天销量大于30',
  hot:'近7天销量大于70',
  booming:'近7天销量大于130',
}
const productLibraryFilters = ref<{shops:{id:number;label:string}[];creators?:{id:number;name:string}[]}>({shops:[]})
const productLibrarySelectedShopIds = ref<number[]>([]), productLibraryShopSearch = ref('')
const productLibraryShopFilterDetails = ref<HTMLDetailsElement | null>(null)
function closeProductLibraryShopFilterOnOutsideClick(event: PointerEvent) {
  const details = productLibraryShopFilterDetails.value
  if (details?.open && !details.contains(event.target as Node)) details.open = false
}
const productLibraryShopOptions = computed(() => productLibraryFilters.value.shops.filter(shop => shop.label.toLocaleLowerCase().includes(productLibraryShopSearch.value.trim().toLocaleLowerCase())))
const productLibraryShopSelectionLabel = computed(() => productLibrarySelectedShopIds.value.length === 0 ? '全部店铺' : productLibrarySelectedShopIds.value.length === 1 ? productLibraryFilters.value.shops.find(shop => shop.id === productLibrarySelectedShopIds.value[0])?.label || '已选 1 家店铺' : `已选 ${productLibrarySelectedShopIds.value.length} 家店铺`)
const productLibraryTemplateFilter = ref(''), productLibrarySku = ref('')
const productLibraryCreatorId = ref<number | null>(null)
const productLibraryCreatorOptions = computed(() => productLibraryFilters.value.creators || (user.value?.role==='company_admin' ? members.value : []))
const appliedProductLibraryFilters = ref({sourceIds:[] as number[], template:'', sku:'', creatorId:null as number | null})
const rankingCreatorFilters = ref<Partial<Record<ProductLibraryTab, number | null>>>({})
const rankingShopFilters = ref<Partial<Record<ProductLibraryTab, number[]>>>({})
const MAX_PRODUCT_LIBRARY_SELECTION = 2000
const selectedProductLibraryIds = ref<number[]>([]), productLibraryBrokenImages = ref<number[]>([])
const showProductLibraryTemplateDialog = ref(false), productLibraryTargetTemplateId = ref<number | null>(null), productLibraryTemplateSaving = ref(false)
const productLibraryOrderProduct = ref<any | null>(null), productLibraryOrders = ref<any[]>([]), productLibraryOrderTotal = ref(0), productLibraryOrderCount = ref(0), productLibraryOrderPage = ref(1), productLibraryOrderPageSize = ref(20), productLibraryOrderLoading = ref(false)
let productLibraryOrderRequestId = 0
const productLibraryFileInput = ref<HTMLInputElement | null>(null)
type DraftTab = 'all' | 'pending' | 'carousel_pending' | 'main_image_pending' | 'ready_to_publish' | 'published'
const activeDraftTab = ref<DraftTab>('all'), draftTotal = ref(0), draftTabCounts = ref<Record<DraftTab, number>>({all:0,pending:0,carousel_pending:0,main_image_pending:0,ready_to_publish:0,published:0})
type DraftWorkStatus = 'all' | 'not_started' | 'in_progress' | 'awaiting_review' | 'failed'
const activeDraftWorkStatus = ref<DraftWorkStatus>('all'), draftWorkStatusCounts = ref<Record<DraftWorkStatus,number>>({all:0,not_started:0,in_progress:0,awaiting_review:0,failed:0})
const draftWorkStatusTabs:{key:DraftWorkStatus;label:string}[]=[{key:'all',label:'全部'},{key:'not_started',label:'未制作'},{key:'in_progress',label:'制作中'},{key:'awaiting_review',label:'待审核'},{key:'failed',label:'制作失败'}]
const draftTabs: {key:DraftTab;label:string}[] = [{key:'all',label:'全部'},{key:'pending',label:'待处理'},{key:'carousel_pending',label:'待制作轮播图'},{key:'main_image_pending',label:'待制作主图'},{key:'ready_to_publish',label:'待发布'},{key:'published',label:'发布成功'}]
const draftStatusLabels: Record<string,string> = {pending:'待处理',carousel_pending:'待制作轮播图',main_image_pending:'待制作主图',ready_to_publish:'待发布',published:'发布成功'}
type TaskType = 'sku_image' | 'carousel' | 'main_image'
const taskTypeLabels: Record<TaskType,string> = { sku_image:'SKU图', carousel:'轮播图', main_image:'首图' }
const taskStatusLabel: Record<string, string> = {
  queued: '排队中',
  running: '生成中',
  processing_images: '处理中',
  awaiting_selection: '待审核',
  completed: '已完成',
  failed: '失败',
}
const initialTaskParams = new URLSearchParams(location.search)
const initialTaskType = initialTaskParams.get('task_type')
const activeTaskType = ref<TaskType>(['sku_image','carousel','main_image'].includes(initialTaskType || '') ? initialTaskType as TaskType : 'sku_image')
const initialTaskPage = Number(initialTaskParams.get('task_page'))
const initialTaskPageSize = Number(initialTaskParams.get('task_page_size'))
const initialTaskCreator = initialTaskParams.get('task_creator')
const initialTaskStatus = initialTaskParams.get('task_status') || ''
const initialTaskFrom = initialTaskParams.get('task_from') || ''
const initialTaskTo = initialTaskParams.get('task_to') || ''
const initialTaskSkuQuery = initialTaskParams.get('task_skus') || ''
const initialTaskTemplateId = Number(initialTaskParams.get('task_template')) || null
const initialCreativeTaskId = Number(initialTaskParams.get('task_creative_task'))
const taskCreativeTaskFilterId = ref<number | null>(activeTaskType.value === 'sku_image' && Number.isSafeInteger(initialCreativeTaskId) && initialCreativeTaskId > 0 ? initialCreativeTaskId : null)
const taskCreativeTaskOptions = ref<CreativeTaskOption[]>([])
const taskCreativeTaskFilterOptions = computed(() => {
  const options = taskCreativeTaskOptions.value.map(task => ({
    value: task.id, label: creativeTaskLabel(task), search: `#${task.id} ${task.name}`,
  }))
  const id = taskCreativeTaskFilterId.value
  if (id !== null && !options.some(option => option.value === id)) options.unshift({ value: id, label: `#${id}`, search: `#${id}` })
  return [{ value: null, label: '全部关联任务', search: '' }, ...options]
})
const taskPageSize = ref(pageSizeOptions.includes(initialTaskPageSize) ? initialTaskPageSize : 20), currentTaskPage = ref(initialTaskPage > 0 ? initialTaskPage : 1), taskTotal = ref(0), taskActiveCount = ref(0), taskCreatorFilterId = ref<number | null>(initialTaskCreator && initialTaskCreator !== 'all' ? Number(initialTaskCreator) || null : null)
const taskTypeTotals = ref<Record<string,number>>({sku_image:0,carousel:0,main_image:0})
const taskTypeFilteredTotals = ref<Record<string,number | null>>({sku_image:null,carousel:null,main_image:null})
const taskTabStates = ref<Record<TaskType,any>>({sku_image:null,carousel:null,main_image:null})
const taskStatusFilter = ref(Object.keys(taskStatusLabel).includes(initialTaskStatus) ? initialTaskStatus : ''), taskCreatedFrom = ref(initialTaskFrom), taskCreatedTo = ref(initialTaskTo)
const taskSkuQuery = ref(initialTaskSkuQuery)
const taskTemplateFilterId = ref<number | null>(initialTaskTemplateId)
const appliedTaskFilters = ref({ creator_id: taskCreatorFilterId.value, status: taskStatusFilter.value, created_from: initialTaskFrom ? dateTimeInstant(initialTaskFrom) : '', created_to: initialTaskTo ? dateTimeInstant(initialTaskTo) : '', sku_query: initialTaskSkuQuery, template_id: initialTaskTemplateId, creative_task_id: taskCreativeTaskFilterId.value })
const selectedBatchClaimImages = ref(new Set<string>())
type ImageHoverPreview = {url:string; alt:string; left:number; top:number; width:number; height:number}
const batchClaimHoverPreview = ref<ImageHoverPreview | null>(null)
const materialHoverPreview = ref<ImageHoverPreview | null>(null)
const selectedTaskIds = ref<number[]>([]), showBatchClaimDialog = ref(false), batchClaimItems = ref<{taskId:number; taskLabel:string; url:string}[]>([]), batchClaimLoading = ref(false), batchClaiming = ref(false), batchClaimCompleted = ref(0), batchClaimTotal = ref(0), batchClaimFailed = ref(0)
const materialPageSize = ref(20), currentMaterialPage = ref(1), materialTotal = ref(0), materialCreatorFilterId = ref<number | null>(null), materialListRefreshing = ref(false)
type MaterialSourceType = '' | 'ai_created' | 'local_upload' | 'imported' | 'cross_company' | 'tk_collection'
const materialStyleFilterId = ref<number | null>(null)
const materialSourceTypeFilter = ref<MaterialSourceType>('')
const materialCreatedFrom = ref(''), materialCreatedTo = ref(''), materialSkuQuery = ref('')
const appliedMaterialFilters = ref<{template_id:number | null; creator_id:number | null; style_id:number | null; source_type:MaterialSourceType; created_from:string; created_to:string; sku_query:string}>({template_id:null, creator_id:null, style_id:null, source_type:'', created_from:'', created_to:'', sku_query:''})
watch(tkCollectionEnabled, enabled => {
  if (enabled) return
  if (draftSourceFilter.value) {
    draftSourceFilter.value = ''
    currentDraftPage.value = 1
    selectedDraftIds.value = []
  }
  if (materialSourceTypeFilter.value === 'tk_collection') materialSourceTypeFilter.value = ''
  if (appliedMaterialFilters.value.source_type === 'tk_collection') {
    appliedMaterialFilters.value.source_type = ''
    currentMaterialPage.value = 1
  }
}, { flush: 'sync' })
function materialQueryParams() { return {page:currentMaterialPage.value, page_size:materialPageSize.value, ...appliedMaterialFilters.value, sku_query:appliedMaterialFilters.value.sku_query.trim() || undefined, created_from:appliedMaterialFilters.value.created_from || undefined, created_to:appliedMaterialFilters.value.created_to || undefined, usage_status:activeMaterialUsageTab.value} }
const creatorFiltersInitialized = ref(false)
const previewImageUrl = ref(''), previewImageAlt = ref('')
type ImageWorkspaceMode = 'carousel' | 'full'
const showDraftImageDialog = ref(false), imageWorkspaceMode = ref<ImageWorkspaceMode>('full'), imageDraft = ref<any>(null), imageWorkspaceLoading = ref(false), imageTasksRefreshing = ref(false), imageTaskCreatingType = ref<''|'carousel'|'main_image'>(''), imageConfirmSaving = ref(false)
const carouselConfirmNextStage = ref<'main_image_pending'|'ready_to_publish'>('main_image_pending')
type MainReferenceMode = 'random_carousel'|'random_sku'|'manual'
const selectedImageSkus = ref<string[]>([]), selectedMainReferences = ref<string[]>([]), mainReferenceMode = ref<MainReferenceMode>('random_carousel')
// 轮播图与首图任务使用各自独立的一套生成参数，互不干扰。
type ImageQuality = '1K'
const carouselParams = ref<{prompt:string;provider:string;ratio:'1:1'|'3:4';quality:ImageQuality}>({prompt:'',provider:'',ratio:'1:1',quality:'1K'}), mainParams = ref<{prompt:string;provider:string;ratio:'1:1'|'3:4';quality:ImageQuality}>({prompt:'',provider:'',ratio:'1:1',quality:'1K'})
const batchCarouselParams = ref<{prompt:string;provider:string;ratio:'1:1'|'3:4';quality:ImageQuality}>({prompt:'',provider:'',ratio:'1:1',quality:'1K'})
const batchMainImageParams = ref<{prompt:string;provider:string;ratio:'1:1'|'3:4';quality:ImageQuality}>({prompt:'',provider:'',ratio:'1:1',quality:'1K'}), batchMainImageReferenceMode = ref<MainReferenceMode>('random_carousel')
const stagedFinalImageItems = ref<any[] | null>(null), draggedFinalImageUrl = ref('')
const showMainApplyDialog = ref(false), pendingMainApply = ref<{task:any;url:string}|null>(null), mainRemoveSku = ref('')
const showShopManagersDialog = ref(false), managingShop = ref<any>(null), selectedManagerIds = ref<number[]>([]), shopManagersSaving = ref(false)
const showTaskDetailDialog = ref(false), viewingTask = ref<any>(null), taskDetailLoading = ref(false)
const firstStagePreviewUnavailable = ref(false)
watch([showTaskDetailDialog, () => viewingTask.value?.first_stage_result?.image_url], () => {
  firstStagePreviewUnavailable.value = false
})
const taskListRefreshing = ref(false), retryingTaskId = ref<number | null>(null), batchRetryingTasks = ref(false), retryingWorkspaceTaskId = ref<number | null>(null)
type CreativeAsset = CreativeUploadAsset & { id: string; name: string; preview: string; source?: { folderId: number; imageId: number } }
type CreativeSubmission = {
  assets: CreativeAsset[]
  fields: { label: string; value: string }[]
  parameters: {
    template_id: number
    white_image_id: number
    provider: string
    ratio: '1:1' | '3:4'
    quality: '1K'
    creative_requirement: string
    second_stage?: PrintFitSecondStageInput
    creative_task_id?: number
    creative_material_image_ids?: number[]
  }
}
const maxCreativeAssets = 500
const defaultSkuSizes = ['S', 'M', 'L', 'XL', '2XL', '3XL', '4XL', '5XL']
const defaultPackageLogistics = { weight: 0.28, length: 30, width: 16, height: 2 }
const creativeAssets = ref<CreativeAsset[]>([]), showCreativeAssetsDialog = ref(false), creativeAssetError = ref(''), creativeSubmitError = ref(''), creativeRequirement = ref(''), creativePromptIndex = ref(''), creativeProvider = ref(''), creativeRatio = ref<'1:1' | '3:4'>('1:1'), creativeUploading = ref(false)
const creativeUploadedCount = computed(() => creativeAssets.value.filter(asset => asset.uploadedUrl).length)
const creativeSkippedCount = computed(() => creativeAssets.value.filter(asset => asset.skippedReason).length)
const creativeProcessedCount = computed(() => creativeUploadedCount.value + creativeSkippedCount.value)
const creativeUploadNotice = ref<CreativeSubmissionNotice | null>(null)
const pendingCreativeSubmission = ref<CreativeSubmission | null>(null)
const creativeReferences = ref<PrintFitSelection>({})
const creativeSecondStagePanel = ref<InstanceType<typeof PrintFitSecondStage> | null>(null)
const creativeSecondPrompt = ref(''), creativeSecondPromptError = ref('')
watch([creativeReferences, creativeSecondPrompt], () => { creativeSecondPromptError.value = '' })
const creativeFolderId = computed(() => creativeSourceFolder(creativeAssets.value))
const showCreativeTaskLink = computed(() => creativeAssets.value.length > 0 && creativeAssets.value.every(asset => asset.source))
const associatedCreativeTaskId = ref<number | null>(null)
const availableCreativeTasks = ref<CreativeTaskOption[]>([])
const creativeTaskOptionsLoading = ref(false), creativeTaskOptionsError = ref(''), creativeTaskOptionsRetry = ref(0)
const showCreativeTaskSelector = computed(() => showCreativeTaskLink.value && availableCreativeTasks.value.length > 0)
watch(creativeFolderId, () => { associatedCreativeTaskId.value = null }, { flush: 'sync' })
watch(token, () => {
  resetCreativeAssets()
  pendingCreativeSubmission.value = null
  creativeReferences.value = {}
  creativeAssetError.value = ''
  creativeSubmitError.value = ''
  creativeUploadNotice.value = null
  associatedCreativeTaskId.value = null
  taskCreativeTaskOptions.value = []
  taskCreativeTaskFilterId.value = null
  appliedTaskFilters.value.creative_task_id = null
  if (taskTabStates.value.sku_image) {
    taskTabStates.value.sku_image.creativeTaskId = null
    taskTabStates.value.sku_image.applied.creative_task_id = null
  }
}, { flush: 'sync' })
const templateWhiteImages = ref<any[]>([]), memberPrompts = ref<any[]>([]), selectedWhiteImageId = ref<number | null>(null), personalResourcesLoading = ref(false)
const secondStagePrompts = ref<CreativePromptPreset[]>([]), personalResourcesLoadError = ref(false)
let personalResourcesRequestId = 0
const resourceTabs = [
  { id: 'prompts', label: '创作要求' }, { id: 'white-images', label: '白底图' },
  { id: 'model-library', label: '人模库', library: 'models' },
  { id: 'background-library', label: '背景库', library: 'backgrounds' },
  { id: 'pose-library', label: '姿势库', library: 'poses' },
  { id: 'styles', label: '效果图分类' },
  { id: 'creative-materials', label: '创作素材', library: 'materials' },
  { id: 'creative-tasks', label: '创作任务' },
] as const
type ResourceTab = typeof resourceTabs[number]['id']
const personalResourceTab = ref<ResourceTab>('white-images'), managedResourceUserId = ref<number | null>(null), managedWhiteImages = ref<any[]>([]), managedPrompts = ref<any[]>([]), personalResourceSaving = ref(false)
const managedSecondStagePrompts = ref<CreativePromptPreset[]>([])
watch(token, () => { managedSecondStagePrompts.value = [] }, { flush: 'sync' })
const promptResourceStage = ref<CreativePromptStage>('first')
const promptResourceStages = [{ id: 'first', label: '一段创作要求' }, { id: 'second', label: '二段提示词' }] as const
const promptResourceLabel = computed(() => promptResourceStage.value === 'second' ? '二段提示词' : '创作要求')
const activeCreativeLibrary = computed(() => {
  const tab = resourceTabs.find(item => item.id === personalResourceTab.value)
  return tab && 'library' in tab ? tab : undefined
})
const editingWhiteImage = ref<any>(null), whiteImageForm = ref({ template_id: null as number | null, name: '', file: null as File | null })
const editingPersonalPrompt = ref<CreativePromptPreset | null>(null)
const personalPromptForm = ref({ template_id: null as number | null, stage: 'first' as CreativePromptStage, name: '', content: '' })
const resourceEditorType = ref<'white-images' | 'prompts' | null>(null), resourceEditorError = ref(''), resourceEditorUserId = ref<number | null>(null)
const promptEditorLabel = computed(() => personalPromptForm.value.stage === 'second' ? '二段提示词' : '创作要求')
const resourceEditorTitle = computed(() => resourceEditorType.value==='white-images'
  ? (editingWhiteImage.value ? '编辑白底图' : '新增白底图')
  : `${editingPersonalPrompt.value ? '编辑' : '新增'}${promptEditorLabel.value}`)
const matrixAuthorized=ref(false)
const nav = [{key:'templates', icon:'▦', label:'产品模板'}, {key:'pod', icon:'✦', label:'AI创作'}, {key:'creative-resources', icon:'▧', label:'创作资源'}, {key:'tasks', icon:'◌', label:'任务中心'}, {key:'materials', icon:'◈', label:'素材库'}, {key:'tk-collection', icon:'⇩', label:'商品采集箱'}, {key:'drafts', icon:'▤', label:'商品草稿'}, {key:'title-library', icon:'▤', label:'标题词库'}, {key:'supply', icon:'▦', label:'公开货盘'}, {key:'miaoshou', icon:'▤', label:'妙手店铺', adminOnly:true}, {key:'shops', icon:'▣', label:'TK 矩阵'}, {key:'tiktok-catalogs', icon:'▧', label:'类目管理', adminOnly:true}, {key:'members', icon:'♙', label:'成员管理', adminOnly:true}, {key:'operation-statistics', icon:'▥', label:'运营统计', adminOnly:true, hidden:false}, {key:'finance', icon:'¥', label:'财务统计', adminOnly:true}, {key:'product-library', icon:'▤', label:'产品统计'}]
const navGroups = [
  { key:'statistics', label:'数据统计', icon:'▥', pages:['product-library', 'finance'] },
  { key:'enterprise', label:'企业管理', icon:'⚙', pages:['members', 'operation-statistics', 'tiktok-catalogs', 'miaoshou'] },
]
const groupedNavKeys = new Set(navGroups.flatMap(group => group.pages))
const navGroupExpanded = ref<Record<string, boolean>>({})
watch(page, value => {
  const group = navGroups.find(group => group.pages.includes(value))
  if (group) navGroupExpanded.value[group.key] = true
}, { immediate: true })
const materialStyles = ref<MaterialStyle[]>([]), materialStylesLoading = ref(false)
const materialStyleLabels = computed(() => new Map(styleOptions(materialStyles.value, null).map(option => [option.value, option.label])))
const materialStyleTargetId = ref<number | null>(null), uploadStyleTargetId = ref<number | null>(null), importStyleTargetId = ref<number | null>(null)
const materialSettingKind = ref<'infringement' | 'style' | null>(null), materialSettingSaving = ref(false), materialSettingError = ref('')
const materialSettingAssetIds = ref<number[]>([]), materialSettingTemplateId = ref<number | null>(null), materialInfringementTarget = ref<boolean | null>(null)
const materialSettingTitle = computed(() => materialSettingKind.value === 'infringement' ? '设置侵权状态' : '设置效果图分类')
const materialSettingStyleOptions = computed(() => [{value:null, label:'未分组'}, ...(materialSettingTemplateId.value ? styleOptions(materialStyles.value, materialSettingTemplateId.value) : [])])
const resourceTemplateFilterId = ref<number | null>(null), resourceQuery = ref(''), managedResourcesLoading = ref(false)
const resourceWhiteImageStatus = ref<'active' | 'deleted'>('active')
const resourceStyleKind = ref<MaterialStyleKind | ''>('')
const appliedResourceFilters = ref({
  ownerId: null as number | null, templateId: null as number | null, query: '',
  whiteImageStatus: 'active' as typeof resourceWhiteImageStatus.value, styleKind: '' as typeof resourceStyleKind.value,
})
const resourceSearchBusy = computed(() => managedResourcesLoading.value || materialStylesLoading.value || personalResourceSaving.value)
const resourceOwners = computed(() => members.value.filter(member => ['company_admin','member','team_leader','designer','design_leader'].includes(member.role)))
const resourceFilterOwners = computed(() => {
  if (user.value?.role === 'company_admin') return resourceOwners.value
  const owners = new Map<number, string>([[user.value.id, user.value.name]])
  for (const item of [...managedWhiteImages.value, ...managedPrompts.value, ...managedSecondStagePrompts.value]) {
    owners.set(item.user_id, item.user_name || '历史成员')
  }
  return Array.from(owners, ([id, name]) => ({id, name}))
})
const matchesResourceOwner = (item: {user_id: number}) =>
  appliedResourceFilters.value.ownerId === null || item.user_id === appliedResourceFilters.value.ownerId
const resourceMatches = (item:any) => (!appliedResourceFilters.value.templateId || item.template_id===appliedResourceFilters.value.templateId) && `${item.name} ${item.content || ''}`.toLowerCase().includes(appliedResourceFilters.value.query)
const visibleManagedWhiteImages = computed(() => managedWhiteImages.value.filter(item => matchesResourceOwner(item) && resourceMatches(item) && (item.deleted_at!=null)===(appliedResourceFilters.value.whiteImageStatus==='deleted')))
const visibleManagedPrompts = computed(() => promptResourceStage.value === 'second'
  ? managedSecondStagePrompts.value.filter(item => matchesResourceOwner(item) && (!appliedResourceFilters.value.templateId || item.template_id === appliedResourceFilters.value.templateId)
    && item.name.toLowerCase().includes(appliedResourceFilters.value.query))
  : managedPrompts.value.filter(item => matchesResourceOwner(item) && resourceMatches(item)))
const visibleResourceStyles = computed(() => {
  const { ownerId, styleKind } = appliedResourceFilters.value
  return materialStyles.value.filter(item => resourceMatches(item)
    && (!styleKind || (item.kind || 'white_image') === styleKind)
    && (user.value?.role !== 'company_admin' || ownerId === null || item.created_by === ownerId))
})
const printFitReferenceLabels = new Map(printFitReferenceLibraries.map(({ library, label }) => [library, label.slice(0, -1)]))
const resourceCurrentPage = ref(1), resourcePageSize = ref(20)
const resourceTotal = computed(() => personalResourceTab.value==='white-images' ? visibleManagedWhiteImages.value.length : personalResourceTab.value==='prompts' ? visibleManagedPrompts.value.length : visibleResourceStyles.value.length)
const resourcePageCount = computed(() => Math.max(1,Math.ceil(resourceTotal.value/resourcePageSize.value)))
const resourceVisiblePage = computed(() => Math.min(resourceCurrentPage.value,resourcePageCount.value))
const resourcePaginationBusy = computed(() => personalResourceSaving.value || (personalResourceTab.value==='styles' ? materialStylesLoading.value : managedResourcesLoading.value))
function resourcePageItems<T>(items:T[]):T[] {
  const offset=(resourceVisiblePage.value-1)*resourcePageSize.value
  return items.slice(offset,offset+resourcePageSize.value)
}
const pagedManagedWhiteImages = computed(() => resourcePageItems(visibleManagedWhiteImages.value))
const pagedManagedPrompts = computed(() => resourcePageItems(visibleManagedPrompts.value))
const pagedResourceStyles = computed(() => resourcePageItems(visibleResourceStyles.value))
watch([personalResourceTab, promptResourceStage, resourcePageSize], () => { resourceCurrentPage.value=1 })
watch(resourcePageCount, count => { resourceCurrentPage.value=Math.min(resourceCurrentPage.value,count) })
function changeResourcePage(target:number) {
  if(resourcePaginationBusy.value) return
  resourceCurrentPage.value=Math.min(Math.max(1,target),resourcePageCount.value)
}
const materialStyleFilterOptions = computed(() => [
  {value:null, label:'全部效果图分类'}, {value:0, label:'未分组'},
  ...styleOptions(materialStyles.value, materialTemplateFilterId.value).map(option => ({...option,
    label: materialTemplateFilterId.value ? option.label : `${templates.value.find(item=>item.id===materialStyles.value.find(style=>style.id===option.value)?.template_id)?.name || '历史模板'} · ${option.label}`})),
])
let materialStylesRequestId = 0
async function loadMaterialStyles() {
  if (!token.value || !user.value || user.value.role==='supply_user') return
  const requestId = ++materialStylesRequestId
  materialStylesLoading.value=true
  try {
    const {data}=await api.get('/material-styles',{headers:headers.value})
    if(requestId===materialStylesRequestId) materialStyles.value=data.items || []
  } catch(e:any) { if(requestId===materialStylesRequestId) showToast(e.response?.data?.detail || '加载效果图分类失败，请重试') }
  finally { if(requestId===materialStylesRequestId) materialStylesLoading.value=false }
}
watch(materialUploadTemplateId, () => { pendingMaterialUploadFiles.value.forEach(item=>item.style_id=null); uploadStyleTargetId.value=null })
watch(materialImportTemplateId, () => { materialImportItems.value.forEach(item=>item.style_id=null); importStyleTargetId.value=null })
watch(materialTemplateFilterId, () => { materialStyleFilterId.value=null }, {flush:'sync'})
function openMaterialSetting(kind: 'infringement' | 'style') {
  if (materialSettingSaving.value || !selectedMaterialAssetIds.value.length) return
  const limit = kind === 'infringement' ? 1000 : 2000
  if (selectedMaterialAssetIds.value.length > limit) { showToast(`每次最多修改 ${limit} 张素材，请减少选择`); return }
  materialSettingAssetIds.value = [...selectedMaterialAssetIds.value]
  materialSettingTemplateId.value = commonStyleTemplate(materialAssets.value.filter(asset => materialSettingAssetIds.value.includes(asset.id)))
  materialInfringementTarget.value = null
  materialStyleTargetId.value = null
  materialSettingError.value = ''
  materialSettingKind.value = kind
}
function closeMaterialSetting() {
  if (!materialSettingSaving.value) materialSettingKind.value = null
}
async function confirmMaterialSetting() {
  const kind = materialSettingKind.value, ids = [...materialSettingAssetIds.value]
  if (!kind || !ids.length || materialSettingSaving.value) return
  const isInfringing = materialInfringementTarget.value, styleId = materialStyleTargetId.value
  if (kind === 'infringement' && isInfringing === null) { materialSettingError.value = '请选择侵权状态'; return }
  if (kind === 'style' && styleId !== null && !materialSettingTemplateId.value) { materialSettingError.value = '设置效果图分类时，请选择同一模板的素材'; return }
  materialSettingSaving.value = true
  materialSettingError.value = ''
  try {
    if (kind === 'infringement') {
      await api.patch(ids.length === 1 ? `/material-assets/${ids[0]}/infringement` : '/material-assets/infringement',
        {is_infringing:isInfringing, ...(ids.length === 1 ? {} : {material_asset_ids:ids})}, {headers:headers.value})
      await refreshMaterialList()
      showToast(`已将 ${ids.length} 张素材设为${isInfringing ? '侵权' : '不侵权'}`)
    } else {
      const {data} = await api.patch('/material-assets/style', {material_asset_ids:ids, style_id:styleId}, {headers:headers.value})
      await Promise.all([refreshMaterialList(), loadMaterialStyles()])
      showToast(`已将 ${data.count} 张素材设为${styleId === null ? '未分组' : '选中的效果图分类'}`)
    }
    materialSettingKind.value = null
  } catch(e:any) { materialSettingError.value = e.response?.data?.detail || '保存失败，请重试' }
  finally { materialSettingSaving.value = false }
}
const headers = computed(() => ({ Authorization: `Bearer ${token.value}` }))
async function fetchCreativeTaskOptions(signal: AbortSignal, folderId?: number) {
  const { data } = await api.get<{ items: CreativeTaskOption[] }>('/creative-tasks/options', {
    headers: headers.value, signal, timeout: 30000, params: { folder_id: folderId },
  })
  return data.items
}
const creativeTaskCompanyId = computed(() => user.value?.role === 'supply_user' ? null : user.value?.company_id)
watch([page, activeTaskType, token, creativeTaskCompanyId], async ([nextPage, type, session, companyId], _, onCleanup) => {
  if (nextPage !== 'tasks' || type !== 'sku_image' || !session || !companyId) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  try {
    const options = await fetchCreativeTaskOptions(request.signal)
    if (!request.signal.aborted) taskCreativeTaskOptions.value = options
  } catch {
    if (!request.signal.aborted) showToast('关联任务选项加载失败，请刷新页面重试')
  }
}, { immediate: true })
watch([page, creativeFolderId, token, creativeTaskOptionsRetry], async ([nextPage, folderId, session], _, onCleanup) => {
  availableCreativeTasks.value = []
  creativeTaskOptionsError.value = ''
  creativeTaskOptionsLoading.value = false
  if (nextPage !== 'pod' || folderId === null || !session) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  creativeTaskOptionsLoading.value = true
  try {
    const options = await fetchCreativeTaskOptions(request.signal, folderId)
    if (request.signal.aborted) return
    availableCreativeTasks.value = options
    if (!options.some(task => task.id === associatedCreativeTaskId.value)) associatedCreativeTaskId.value = null
  } catch {
    if (!request.signal.aborted) creativeTaskOptionsError.value = '无法加载关联任务'
  } finally {
    if (!request.signal.aborted) creativeTaskOptionsLoading.value = false
  }
})
const canViewProductStatistics = computed(() => ['company_admin', 'member', 'team_leader'].includes(user.value?.role))
const isDesignRole = computed(() => ['designer','design_leader'].includes(user.value?.role))
const designPages = new Set(['templates','pod','creative-resources','tasks'])
const visibleNav = computed(() => nav.filter(item => !item.hidden && (item.key!=='tk-collection'||tkCollectionEnabled.value) && (item.key!=='shops'||matrixAuthorized.value) && (user.value?.role === 'supply_user' ? ['supply','shops'].includes(item.key) : isDesignRole.value ? designPages.has(item.key) : !item.adminOnly || user.value?.role === 'company_admin')))
const designGroups = ref<any[]>([]), editingDesignGroup = ref<any>(null), showDesignGroupDialog = ref(false)
const designGroupForm = ref({name:'',leader_user_id:null as number | null}), designGroupBusy = ref(false), designGroupError = ref('')
const templateVisibilityBusy = ref<number | null>(null), downloadingTasks = ref(false)
const editingTemplateNote = ref<any>(null), templateNoteText = ref(''), templateNoteSaving = ref(false), templateNoteError = ref('')
const resultReviewTasks = ref<any[]>([]), showResultReviewDialog = ref(false), resultReviewLoading = ref(false)
function memberIsDesigner(member:any) { return ['designer','design_leader'].includes(member?.role) }
function designGroupName(id:number | null) { return designGroups.value.find(group=>group.id===id)?.name || '未分组' }
function resetMemberGroup() { memberForm.value.group_id=null; memberForm.value.design_group_id=null }
async function toggleTemplateVisibility(template:any) {
  if (templateVisibilityBusy.value) return
  try {
    templateVisibilityBusy.value=template.id
    const {data}=await api.patch(`/templates/${template.id}/design-visibility`,{is_public:!template.design_public},{headers:headers.value})
    template.design_public=data.design_public
    showToast(data.design_public ? '已公开给美工部' : '已取消对美工部公开')
  } catch(e:any) {showToast(e.response?.data?.detail || '设置公开状态失败')}
  finally {templateVisibilityBusy.value=null}
}
function openTemplateNote(template:any) {
  if (user.value?.role!=='design_leader' || templateNoteSaving.value) return
  editingTemplateNote.value=template
  templateNoteText.value=template.design_note || ''
  templateNoteError.value=''
}
async function saveTemplateNote() {
  if (!editingTemplateNote.value || templateNoteSaving.value) return
  const editorUserId=user.value?.id
  try {
    templateNoteSaving.value=true
    templateNoteError.value=''
    const {data}=await api.patch(`/templates/${editingTemplateNote.value.id}/design-note`,{note:templateNoteText.value},{headers:headers.value})
    if (user.value?.id!==editorUserId) return
    const template=templates.value.find(item=>item.id===data.id)
    if (template) template.design_note=data.design_note
    editingTemplateNote.value=null
    showToast(data.design_note ? '美工备注已保存' : '美工备注已清除')
  } catch(e:any) {if(user.value?.id===editorUserId) templateNoteError.value=e.response?.data?.detail || '保存美工备注失败，请重试'}
  finally {templateNoteSaving.value=false}
}
function taskDetailParams() { return {sku_query:appliedTaskFilters.value.sku_query || undefined} }
async function loadTaskDetails(ids:number[]) {
  const results:any[]=[]
  let cursor=0, failure:any=null
  await Promise.all(Array.from({length:Math.min(4,ids.length)},async()=>{
    while(cursor<ids.length && !failure) {
      const index=cursor++
      try {results[index]=(await api.get(`/tasks/${ids[index]}`,{headers:headers.value,params:taskDetailParams()})).data}
      catch(e){failure=e}
    }
  }))
  if(failure) throw failure
  return results
}
async function refreshReviewedTasks() {
  await refreshTaskList()
  if (showResultReviewDialog.value) {
    const ids=resultReviewTasks.value.map(task=>task.id)
    resultReviewTasks.value=await loadTaskDetails(ids)
  }
}
async function openResultReviewDialog() {
  showResultReviewDialog.value=true;resultReviewLoading.value=true;resultReviewTasks.value=[]
  try {resultReviewTasks.value=await loadTaskDetails(pagedTasks.value.filter(task=>selectedTaskIds.value.includes(task.id) && task.can_review).map(task=>task.id))}
  catch(e:any){showToast(e.response?.data?.detail || '加载审核图片失败');showResultReviewDialog.value=false}
  finally{resultReviewLoading.value=false}
}
async function downloadSelectedTasks() {
  if (downloadingTasks.value) return
  const ids=pagedTasks.value.filter(task=>selectedTaskIds.value.includes(task.id) && task.adopted_images?.length).map(task=>task.id)
  downloadingTasks.value=true
  try {
    for(let offset=0;offset<ids.length;offset+=1000) {
      const {data}=await api.post('/tasks/download',{task_ids:ids.slice(offset,offset+1000),sku_query:appliedTaskFilters.value.sku_query || undefined,request_key:crypto.randomUUID()},{headers:headers.value,responseType:'blob'})
      const url=URL.createObjectURL(data), link=document.createElement('a')
      link.href=url;link.download=`SKU图片-${Math.floor(offset/1000)+1}.zip`;document.body.appendChild(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000)
    }
    showToast('图片打包下载已开始')
  } catch(e:any) {
    let detail=e.response?.data?.detail
    if(e.response?.data instanceof Blob) {try {detail=JSON.parse(await e.response.data.text()).detail}catch{}}
    showToast(detail || '下载失败，请稍后重试')
  } finally{downloadingTasks.value=false}
}
function openDesignGroupDialog(group?:any) {editingDesignGroup.value=group || null;designGroupForm.value={name:group?.name || '',leader_user_id:null};designGroupError.value='';showDesignGroupDialog.value=true}
async function saveDesignGroup() {
  if(!designGroupForm.value.name.trim() || (!editingDesignGroup.value && !designGroupForm.value.leader_user_id)){designGroupError.value='请填写组名并选择组长';return}
  designGroupBusy.value=true;designGroupError.value=''
  try {
    if(editingDesignGroup.value) await api.patch(`/design-groups/${editingDesignGroup.value.id}`,{name:designGroupForm.value.name.trim()},{headers:headers.value})
    else await api.post('/design-groups',{...designGroupForm.value,name:designGroupForm.value.name.trim()},{headers:headers.value})
    showDesignGroupDialog.value=false;await refreshMemberList();showToast('美工组已保存')
  }catch(e:any){designGroupError.value=e.response?.data?.detail || '保存美工组失败'}finally{designGroupBusy.value=false}
}
async function deleteDesignGroup(group:any) {
  if(!confirm(`删除“${group.name}”后，组内成员恢复为未分组普通美工，确定删除？`))return
  try{await api.delete(`/design-groups/${group.id}`,{headers:headers.value});await refreshMemberList();showToast('美工组已删除')}catch(e:any){showToast(e.response?.data?.detail || '删除美工组失败')}
}
const primaryNav = computed(() => visibleNav.value.filter(item => !groupedNavKeys.has(item.key)))
const visibleNavGroups = computed(() => navGroups.map(group => ({
  ...group,
  items: group.pages.flatMap(key => visibleNav.value.filter(item => item.key === key)),
})).filter(group => group.items.length))
const pageTitle = computed(() => page.value === 'collection' ? '采集' : page.value === 'collection-history' ? '采集记录' : nav.find(x => x.key === page.value)?.label || '')
const filteredTemplates = computed(() => templates.value.filter(t => (!activeGroupId.value || t.group_id === activeGroupId.value) && t.name.toLowerCase().includes(templateQuery.value.trim().toLowerCase())))
function templateGroupIsEmpty(groupId: number) { return !templates.value.some(template => template.group_id === groupId) }
// 运营端接口只返回后台已启用的模型；这里再保留一次筛选，避免接口数据异常时将停用模型带入任务。
const availableAiProviders = computed(() => aiProviders.value.filter(provider => provider.enabled !== false))
// 密钥属于平台而不是具体模型。相同 credential_provider 的模型只显示一个入口。
const memberCredentialProviders = computed(() => {
  const seen = new Set<string>()
  return [...aiProviders.value, { provider: 'deepseek', credential_provider: 'deepseek', display_name: 'DeepSeek', credential_display_name: 'DeepSeek' }].filter(provider => {
    const credentialProvider = provider.credential_provider || provider.provider
    if (seen.has(credentialProvider)) return false
    seen.add(credentialProvider)
    return true
  }).map(provider => ({
    ...provider,
    credential_provider: provider.credential_provider || provider.provider,
    credential_display_name: provider.credential_provider === 'grsai' ? 'Grsai' : provider.display_name,
  }))
})
const selectedCreativeProvider = computed(() => availableAiProviders.value.find(provider => provider.provider === creativeProvider.value))
function providerUsesFixedSquare(provider: string) { return provider === 'grsai-gpt-image-2' }
watch(creativeProvider, provider => { if (providerUsesFixedSquare(provider)) creativeRatio.value = '1:1' })
for (const params of [carouselParams, mainParams, batchCarouselParams, batchMainImageParams]) {
  watch(() => [params.value, params.value.provider], () => {
    if (providerUsesFixedSquare(params.value.provider)) params.value.ratio = '1:1'
  }, { immediate: true })
}
const creativeCredentialError = computed(() => selectedCreativeProvider.value?.credential_configured === false
  ? `尚未配置个人 ${selectedCreativeProvider.value.display_name} 平台密钥，请联系公司管理员配置`
  : '')
const selectedTemplate = computed(() => templates.value.find(t => t.id === selectedTemplateId.value))
const templateCreativePrompts = computed(() => (selectedTemplate.value?.ai_prompts || []).filter((item:any) => item?.name && item?.content))
const hasCreativePromptPresets = computed(() => templateCreativePrompts.value.length > 0 || memberPrompts.value.length > 0)
watch(hasCreativePromptPresets, available => { if (!available) creativePromptIndex.value = '' })
const selectedWhiteImage = computed(() => templateWhiteImages.value.find(item => item.id === selectedWhiteImageId.value))
const selectedMaterialAssets = computed(() => materialAssets.value.filter(asset => selectedMaterialAssetIds.value.includes(asset.id)))
const filteredMaterialAssets = computed(() => materialAssets.value)
const allCurrentMaterialAssetsSelected = computed(() => { const selectable=filteredMaterialAssets.value.filter(asset=>asset.sku); return Boolean(selectable.length) && selectable.every(asset => selectedMaterialAssetIds.value.includes(asset.id)) })
const someCurrentMaterialAssetsSelected = computed(() => !allCurrentMaterialAssetsSelected.value && filteredMaterialAssets.value.some(asset => selectedMaterialAssetIds.value.includes(asset.id)))
const selectedMaterialTemplateId = computed(() => {
  const templateIds = [...new Set(selectedMaterialAssets.value.map(asset => asset.template_id).filter(Boolean))]
  return templateIds.length === 1 ? templateIds[0] : null
})
const materialDraftTemplate = computed(() => templates.value.find(template => template.id === materialDraftTemplateId.value))
const materialDraftSizes = computed(() => {
  const options = materialDraftTemplate.value?.sku_specifications?.size?.options || []
  return options.map((size: unknown) => String(size).trim()).filter(Boolean)
})
const materialDraftSkuCount = computed(() => materialDraftAssets.value.length)
const canCreateMaterialBatch = computed(() => selectedMaterialAssets.value.length >= 5 && Boolean(selectedMaterialTemplateId.value))
// 服务端按 Tab 返回数据；这里再按 display_tab 兜底，避免接口请求失败或旧服务未更新时，
// 已切换的 Tab 短暂显示上一页的混合数据。
const filteredDrafts = computed(() => activeDraftTab.value === 'all' ? drafts.value : drafts.value.filter(draft => draft.display_tab === activeDraftTab.value))
const draftPageCount = computed(() => Math.max(1, Math.ceil(draftTotal.value / draftPageSize.value)))
const visibleDraftPage = computed(() => Math.min(currentDraftPage.value, draftPageCount.value))
const pagedDrafts = computed(() => filteredDrafts.value)
const selectedDrafts = computed(() => filteredDrafts.value.filter(draft => selectedDraftIds.value.includes(draft.id)))
const allPagedDraftsSelected = computed(() => Boolean(pagedDrafts.value.length) && pagedDrafts.value.every(draft => selectedDraftIds.value.includes(draft.id)))
const batchDispatchEligible = computed(() => selectedDrafts.value.length > 0 && selectedDrafts.value.every(draft => draft.display_tab === 'pending'))
const crossBorderManagedShops = computed(() => managedShops.value.filter(shop => shop.shop_type !== 'local'))
const miaoshouAssignableShops = computed(() => shops.value.filter(shop => shop.shop_type !== 'local' && shop.external_shop_id))
const batchMiaoshouPublishEligible = computed(() => activeDraftTab.value === 'ready_to_publish' && selectedDrafts.value.length > 0 && selectedDrafts.value.every(draft => draft.display_tab === 'ready_to_publish'))
const tiktokExportEligible = computed(() => selectedDrafts.value.length > 0 && selectedDrafts.value.every(draft => draft.display_tab !== 'pending'))
const batchCarouselEligible = computed(() => activeDraftTab.value === 'carousel_pending' && ['all', 'not_started'].includes(activeDraftWorkStatus.value) && selectedDrafts.value.length > 0 && selectedDrafts.value.every(draft => draft.display_tab === 'carousel_pending' && draft.carousel_task_summary?.work_status === 'not_started'))
const batchCarouselReviewEligible = computed(() => activeDraftTab.value === 'carousel_pending' && selectedDrafts.value.length > 0 && selectedDrafts.value.every(draft => draft.carousel_task_summary?.work_status === 'awaiting_review'))
const batchCarouselSkipEligible = computed(() => activeDraftTab.value === 'carousel_pending' && selectedDrafts.value.length > 0 && selectedDrafts.value.every(draft => draft.display_tab === 'carousel_pending'))
const batchMainImageSkipEligible = computed(() => activeDraftTab.value === 'main_image_pending' && selectedDrafts.value.length > 0 && selectedDrafts.value.every(draft => draft.display_tab === 'main_image_pending'))
const batchMainImageEligible = computed(() => activeDraftTab.value === 'main_image_pending' && ['all', 'not_started'].includes(activeDraftWorkStatus.value) && selectedDrafts.value.length > 0 && selectedDrafts.value.every(draft => draft.display_tab === 'main_image_pending' && draft.main_image_task_summary?.work_status === 'not_started'))
const batchMainImageReviewEligible = computed(() => activeDraftTab.value === 'main_image_pending' && selectedDrafts.value.length > 0 && selectedDrafts.value.every(draft => draft.main_image_task_summary?.work_status === 'awaiting_review'))
const selectedTiktokCategoryAttributes = computed(() => tiktokExportOptions.value?.attributes_by_category?.[tiktokExportCategory.value] || [])
const managingTiktokCategoryAttributes = computed(() => managingTiktokCatalogOptions.value?.attributes_by_category?.[managingTiktokCategory.value] || [])
const activeTiktokCatalogs = computed(() => tiktokCatalogs.value.filter(catalog => (catalog.template_type || 'tiktok_local') === tiktokCatalogTypeTab.value && (!tiktokCatalogSiteFilter.value || catalog.site === tiktokCatalogSiteFilter.value)))
const tiktokExportCatalogs = computed(() => tiktokCatalogs.value.filter(catalog => ['tiktok_local', 'tiktok_cross_border'].includes(catalog.template_type || 'tiktok_local')))
const shopeeCatalogs = computed(() => tiktokCatalogs.value.filter(catalog => catalog.template_type === 'shopee_basic'))
function tiktokCatalogTypeLabel(type: string) { return type === 'shopee_basic' ? 'Shopee' : type === 'tiktok_cross_border' ? 'tk跨境店' : 'tk本土店' }
async function changeDraftPageSize() { if (draftListRefreshing.value) return; currentDraftPage.value = 1; selectedDraftIds.value=[]; await refreshDraftList() }
async function changeDraftTab(tab:DraftTab) { if (draftListRefreshing.value) return; activeDraftTab.value=tab; activeDraftWorkStatus.value='all'; currentDraftPage.value=1; selectedDraftIds.value=[]; await refreshDraftList() }
async function changeDraftWorkStatus(status:DraftWorkStatus) { if (draftListRefreshing.value) return; activeDraftWorkStatus.value=status; currentDraftPage.value=1; selectedDraftIds.value=[]; await refreshDraftList() }
async function changeDraftPage(next:number) { if (draftListRefreshing.value) return; currentDraftPage.value=next; selectedDraftIds.value=[]; await refreshDraftList() }
function toggleDraftSelection(draftId: number) {
  if (selectedDraftIds.value.includes(draftId)) {
    selectedDraftIds.value = selectedDraftIds.value.filter(id => id !== draftId)
    return
  }
  if (selectedDraftIds.value.length >= MAX_DRAFT_BATCH_SIZE) {
    showToast(`一次最多选择 ${MAX_DRAFT_BATCH_SIZE} 条商品草稿`)
    return
  }
  selectedDraftIds.value = [...selectedDraftIds.value, draftId]
}
function togglePagedDrafts() {
  const pageIds = pagedDrafts.value.map(draft => draft.id)
  if (allPagedDraftsSelected.value) {
    selectedDraftIds.value = selectedDraftIds.value.filter(id => !pageIds.includes(id))
    return
  }
  const remaining = MAX_DRAFT_BATCH_SIZE - selectedDraftIds.value.length
  const candidates = pageIds.filter(id => !selectedDraftIds.value.includes(id))
  const additions = candidates.slice(0, remaining)
  selectedDraftIds.value = [...selectedDraftIds.value, ...additions]
  if (additions.length < candidates.length) {
    showToast(`一次最多选择 ${MAX_DRAFT_BATCH_SIZE} 条商品草稿`)
  }
}
function draftQueryParams() {
  return {
    creator_id: draftCreatorFilterId.value, template_id: draftTemplateFilterId.value,
    source_type: tkCollectionEnabled.value && draftSourceFilter.value || undefined,
    tab: activeDraftTab.value, work_status: activeDraftWorkStatus.value,
    page: currentDraftPage.value, page_size: draftPageSize.value,
  }
}
async function changeDraftFilter() {
  currentDraftPage.value = 1
  selectedDraftIds.value = []
  await refreshDraftList()
}
async function refreshDraftList() {
  try {
    draftListRefreshing.value = true
    const { data } = await api.get('/drafts', { headers: headers.value, params: draftQueryParams() })
    drafts.value = data.items
    draftTotal.value = data.total
    draftTabCounts.value = data.tab_counts
    draftWorkStatusCounts.value = data.work_status_counts
    selectedDraftIds.value = selectedDraftIds.value.filter(id => data.items.some((draft:any) => draft.id === id))
  } catch (e:any) { showToast(e.response?.data?.detail || '刷新商品草稿失败') }
  finally { draftListRefreshing.value = false }
}
function draftWorkSummary(draft:any) { return draft.display_tab==='carousel_pending' ? draft.carousel_task_summary : draft.main_image_task_summary }
async function dispatchSelectedDrafts(targetStage:'carousel_pending'|'main_image_pending'|'ready_to_publish') {
  if (!batchDispatchEligible.value) { showToast('仅可分发待处理状态的商品草稿'); return }
  const targetLabel=draftStatusLabels[targetStage]
  try {
    dispatchingDraftStage.value=targetStage
    const {data}=await api.post('/drafts/dispatch',{draft_ids:selectedDraftIds.value,target_stage:targetStage},{headers:headers.value})
    selectedDraftIds.value=[]
    await refreshDraftList()
    showToast(`已将 ${data.total} 条草稿分发至${targetLabel}`)
  } catch(e:any) { showToast(e.response?.data?.detail || '分发商品草稿失败') }
  finally { dispatchingDraftStage.value='' }
}
function openBatchCarouselDialog() {
  if (!batchCarouselEligible.value) { showToast('仅可选择尚未创建轮播图任务的待制作草稿'); return }
  const defaultProvider = availableAiProviders.value.find(item=>item.is_default)?.provider || availableAiProviders.value[0]?.provider || ''
  batchCarouselParams.value={prompt:carouselParams.value.prompt || '保持服装款式、颜色和印花准确，生成自然真实、适合电商展示的商品场景图',provider:defaultProvider,ratio:carouselParams.value.ratio,quality:carouselParams.value.quality}
  batchCarouselSelections.value=Object.fromEntries(selectedDrafts.value.map(draft => [draft.id, (draft.sku_items || []).map((item:any)=>item.sku).filter(Boolean)]))
  showBatchCarouselDialog.value=true
}
function toggleBatchCarouselSku(draftId:number, sku:string) {
  const selected=batchCarouselSelections.value[draftId] || []
  batchCarouselSelections.value={...batchCarouselSelections.value,[draftId]:selected.includes(sku)?selected.filter(item=>item!==sku):[...selected,sku]}
}
function uniqueMainReferenceItems(items:any[]):any[] {
  const seen=new Set<string>()
  return items.filter(item=>{const url=String(item?.image_url || '').trim();if(!url || seen.has(url))return false;seen.add(url);return true})
}
function mainCarouselItems(draft:any):any[] { return uniqueMainReferenceItems((draft?.carousel_items || []).filter((item:any)=>item && item.source_type!=='sku' && item.source_type!=='main_image')) }
function mainSkuItems(draft:any):any[] { return uniqueMainReferenceItems(draft?.sku_items || []) }
function batchMainImageEffectiveMode(draft:any):MainReferenceMode { return batchMainImageReferenceMode.value==='random_carousel' && !mainCarouselItems(draft).length ? 'random_sku' : batchMainImageReferenceMode.value }
function batchMainImageReferenceItems(draft:any):any[] { return batchMainImageEffectiveMode(draft)==='random_sku' ? mainSkuItems(draft) : mainCarouselItems(draft) }
function openBatchMainImageDialog() {
  if (!batchMainImageEligible.value) { showToast('仅可选择尚未创建首图任务的待制作主图草稿'); return }
  const defaultProvider=availableAiProviders.value.find(item=>item.is_default)?.provider || availableAiProviders.value[0]?.provider || ''
  batchMainImageParams.value={prompt:mainParams.value.prompt || '以参考图为基础生成突出商品主体的电商首图，背景简洁、光线自然，保持款式与颜色准确',provider:defaultProvider,ratio:mainParams.value.ratio,quality:mainParams.value.quality}
  batchMainImageReferenceMode.value='random_carousel'
  batchMainImageSelections.value=Object.fromEntries(selectedDrafts.value.map(draft=>[draft.id,[]]))
  showBatchMainImageDialog.value=true
}
function toggleBatchMainImageReference(draftId:number, url:string) {
  const selected=batchMainImageSelections.value[draftId] || []
  batchMainImageSelections.value={...batchMainImageSelections.value,[draftId]:selected.includes(url)?selected.filter(item=>item!==url):[...selected,url].slice(0,9)}
}
function batchReviewTasks(draft:any) { return (draft.tasks || []).filter((task:any)=>task.result_urls?.length) }
function batchReviewPendingTasks(draft:any) { return batchReviewTasks(draft).filter((task:any)=>task.status==='awaiting_selection') }
function batchReviewSelectedCount(draft:any) { return batchReviewTasks(draft).filter((task:any)=>(batchImageReviewSelections.value[task.id] || []).length).length }
function batchReviewTotalTasks() { return batchImageReviewDrafts.value.reduce((total,draft)=>total+batchReviewTasks(draft).length,0) }
function batchReviewChosenTasks() { return Object.values(batchImageReviewSelections.value).filter(urls=>urls.length).length }
function toggleBatchReviewResult(task:any,url:string) {
  if(batchImageReviewSaving.value || aiPreparationRunning.value) return
  if(!candidateSelectable(url)) { showToast(candidateStatusText(url)); return }
  if (task.status !== 'awaiting_selection') return
  const selected=batchImageReviewSelections.value[task.id] || []
  const next=batchImageReviewType.value==='main_image'
    ? (selected.includes(url) ? [] : [url])
    : (selected.includes(url) ? selected.filter(item=>item!==url) : [...selected,url])
  batchImageReviewSelections.value={...batchImageReviewSelections.value,[task.id]:next}
}
function selectAllBatchReviewTasks(draft?:any) {
  if(batchImageReviewSaving.value || aiPreparationRunning.value) return
  const targets=draft ? [draft] : batchImageReviewDrafts.value
  const next={...batchImageReviewSelections.value}
  for (const item of targets) for (const task of batchReviewPendingTasks(item)) next[task.id]=batchImageReviewType.value==='main_image' ? task.result_urls.filter(candidateSelectable).slice(0,1) : task.result_urls.filter(candidateSelectable)
  batchImageReviewSelections.value=next
}
function clearBatchReviewDraft(draft:any) {
  if(batchImageReviewSaving.value || aiPreparationRunning.value) return
  const next={...batchImageReviewSelections.value}
  for (const task of batchReviewPendingTasks(draft)) next[task.id]=[]
  batchImageReviewSelections.value=next
}
async function openBatchImageReview(type:'carousel'|'main_image', draftIds:number[]=selectedDraftIds.value, restoring=false) {
  const eligible=type==='carousel' ? batchCarouselReviewEligible.value : batchMainImageReviewEligible.value
  if (!eligible && !restoring) { showToast(`请选择同处于待审核状态的${type==='carousel'?'轮播图':'首图'}草稿`); return }
  batchImageReviewType.value=type; batchImageReviewDrafts.value=[]; batchImageReviewSelections.value={}; batchCarouselReviewNextStage.value='main_image_pending'; showBatchImageReviewDialog.value=true
  try {
    batchImageReviewLoading.value=true
    const {data}=await api.get('/drafts/batch-image-review',{headers:headers.value,params:{draft_ids:draftIds,task_type:type},paramsSerializer:{indexes:null}})
    batchImageReviewDrafts.value=data.items || []
    const adopted:Record<number,string[]>={}
    for (const draft of batchImageReviewDrafts.value) for (const task of batchReviewTasks(draft)) {
      const adoptedUrls=(draft.carousel_items || []).filter((item:any)=>item.task_id===task.id).map((item:any)=>item.image_url)
      adopted[task.id]=adoptedUrls.length ? adoptedUrls.map(originalCandidateUrl) : (task.selected_result_url ? [task.selected_result_url] : [])
    }
    batchImageReviewSelections.value=adopted
  } catch(e:any) { showToast(e.response?.data?.detail || '加载批量审核候选图失败'); showBatchImageReviewDialog.value=false }
  finally { batchImageReviewLoading.value=false }
}
async function confirmBatchImageReview() {
  if(batchImageReviewSaving.value || aiPreparationRunning.value) return
  const selections=batchImageReviewDrafts.value.flatMap(draft=>batchReviewTasks(draft).flatMap((task:any)=>{
    const result_urls=batchImageReviewSelections.value[task.id] || []
    return result_urls.length ? [{draft_id:draft.id,task_id:task.id,result_urls}] : []
  }))
  if (!selections.length) { showToast('请至少选择一张候选图后再确认'); return }
  try {
    batchImageReviewSaving.value=true
    aiReviewContext.value={kind:'review',draftIds:batchImageReviewDrafts.value.map(draft=>draft.id),taskType:batchImageReviewType.value,selections:JSON.parse(JSON.stringify(batchImageReviewSelections.value)),nextStage:batchCarouselReviewNextStage.value}
    const {data}=await api.post('/drafts/batch-image-review/confirm',{task_type:batchImageReviewType.value,selections,...(batchImageReviewType.value==='carousel'?{next_stage:batchCarouselReviewNextStage.value}:{})},{headers:headers.value})
    showBatchImageReviewDialog.value=false; selectedDraftIds.value=[]; await refreshDraftList()
    const stageLabel=batchImageReviewType.value==='carousel' ? (batchCarouselReviewNextStage.value==='ready_to_publish'?'待发布':'首图创作') : '待发布'
    showToast(`已确认 ${data.reviewed_tasks} 个任务；${data.advanced_drafts} 条草稿进入${stageLabel}`)
  } catch(e:any) { showToast(e.response?.data?.detail || '批量确认图片失败') }
  finally { batchImageReviewSaving.value=false }
}
async function createBatchCarouselTasks() {
  if (!batchCarouselParams.value.prompt.trim()) { showToast('请填写轮播图的创作要求'); return }
  const batchDrafts=selectedDrafts.value.map(draft=>({draft_id:draft.id,source_skus:batchCarouselSelections.value[draft.id] || []}))
  if (batchDrafts.some(item=>!item.source_skus.length)) { showToast('每个草稿至少选择一张 SKU 图'); return }
  try {
    batchCarouselSaving.value=true
    const {data}=await api.post('/drafts/batch-carousel-tasks',{drafts:batchDrafts,provider:batchCarouselParams.value.provider,ratio:batchCarouselParams.value.ratio,quality:'1K',creative_requirement:batchCarouselParams.value.prompt.trim()},{headers:headers.value})
    showBatchCarouselDialog.value=false; selectedDraftIds.value=[]; await refreshDraftList()
    showToast(`已为 ${data.draft_total} 条草稿创建 ${data.total} 条轮播图任务`)
  } catch(e:any) { showToast(e.response?.data?.detail || '批量创建轮播图任务失败') }
  finally { batchCarouselSaving.value=false }
}
async function createBatchMainImageTasks() {
  if (!batchMainImageParams.value.prompt.trim()) { showToast('请填写首图的创作要求'); return }
  const batchDrafts=selectedDrafts.value.map(draft=>({draft_id:draft.id,reference_urls:batchMainImageReferenceMode.value==='manual' ? [...new Set(batchMainImageSelections.value[draft.id] || [])] : []}))
  if (batchMainImageReferenceMode.value==='manual' && batchDrafts.some(item=>!item.reference_urls.length)) { showToast('每个草稿至少选择一张参考图'); return }
  if (batchMainImageReferenceMode.value!=='manual' && selectedDrafts.value.some(draft=>!batchMainImageReferenceItems(draft).length)) { showToast('所选草稿缺少可用于制作首图的轮播图或 SKU 图'); return }
  try {
    batchMainImageSaving.value=true
    const {data}=await api.post('/drafts/batch-main-image-tasks',{drafts:batchDrafts,reference_mode:batchMainImageReferenceMode.value,provider:batchMainImageParams.value.provider,ratio:batchMainImageParams.value.ratio,quality:'1K',creative_requirement:batchMainImageParams.value.prompt.trim()},{headers:headers.value})
    showBatchMainImageDialog.value=false; selectedDraftIds.value=[]; await refreshDraftList()
    showToast(`已为 ${data.draft_total} 条草稿创建 ${data.total} 条首图任务`)
  } catch(e:any) { showToast(e.response?.data?.detail || '批量创建首图任务失败') }
  finally { batchMainImageSaving.value=false }
}
async function skipDraftCarousel(draft:any) {
  try {
    skippingCarouselDraftId.value=draft.id
    await api.post(`/drafts/${draft.id}/skip-carousel`,{}, {headers:headers.value})
    await refreshDraftList()
    showToast('已跳过轮播图制作，请继续制作主图')
  } catch(e:any) { showToast(e.response?.data?.detail || '跳过轮播图失败') }
  finally { skippingCarouselDraftId.value=null }
}
async function batchSkipDraftCarousel() {
  if (!batchCarouselSkipEligible.value) { showToast('仅可批量跳过待制作轮播图阶段的草稿'); return }
  try {
    batchCarouselSkipping.value=true
    const {data}=await api.post('/drafts/batch-skip-carousel',{draft_ids:selectedDraftIds.value},{headers:headers.value})
    selectedDraftIds.value=[]
    await refreshDraftList()
    showToast(`已跳过 ${data.total} 条草稿的轮播图制作`)
  } catch(e:any) { showToast(e.response?.data?.detail || '批量跳过轮播图制作失败') }
  finally { batchCarouselSkipping.value=false }
}
async function skipDraftMainImage(draft:any) {
  try {
    skippingMainImageDraftId.value=draft.id
    await api.post(`/drafts/${draft.id}/skip-main-image`,{}, {headers:headers.value})
    await refreshDraftList()
    showToast('已跳过首图制作，草稿已进入待发布')
  } catch(e:any) { showToast(e.response?.data?.detail || '跳过首图制作失败') }
  finally { skippingMainImageDraftId.value=null }
}
async function batchSkipDraftMainImage() {
  if (!batchMainImageSkipEligible.value) { showToast('仅可批量跳过待制作主图阶段的草稿'); return }
  try {
    batchMainImageSkipping.value=true
    const {data}=await api.post('/drafts/batch-skip-main-image',{draft_ids:selectedDraftIds.value},{headers:headers.value})
    selectedDraftIds.value=[]
    await refreshDraftList()
    showToast(`已跳过 ${data.total} 条草稿的首图制作`)
  } catch(e:any) { showToast(e.response?.data?.detail || '批量跳过首图制作失败') }
  finally { batchMainImageSkipping.value=false }
}
const taskPageCount = computed(() => Math.max(1, Math.ceil(taskTotal.value / taskPageSize.value)))
const visibleTaskPage = computed(() => Math.min(currentTaskPage.value, taskPageCount.value))
const pagedTasks = computed(() => tasks.value)
const claimablePagedTasks = computed(() => pagedTasks.value.filter(task => task.can_manage && ['awaiting_selection', 'completed'].includes(task.status) && (task.result_count || task.result_urls?.length)))
const retryablePagedTasks = computed(() => pagedTasks.value.filter(task => task.can_manage && task.status === 'failed'))
const selectablePagedTasks = computed(() => pagedTasks.value.filter(taskCanBeSelected))
const selectedClaimableTaskIds = computed(() => claimablePagedTasks.value.filter(task => selectedTaskIds.value.includes(task.id)).map(task => task.id))
const selectedRetryTaskIds = computed(() => retryablePagedTasks.value.filter(task => selectedTaskIds.value.includes(task.id)).map(task => task.id))
const allSelectableTasksSelected = computed(() => Boolean(selectablePagedTasks.value.length) && selectablePagedTasks.value.every(task => selectedTaskIds.value.includes(task.id)))
const someSelectableTasksSelected = computed(() => !allSelectableTasksSelected.value && selectablePagedTasks.value.some(task => selectedTaskIds.value.includes(task.id)))
const groupedBatchClaimItems = computed(() => {
  const groups = new Map<number, {taskId:number; taskLabel:string; urls:string[]}>()
  batchClaimItems.value.forEach(item => {
    const group = groups.get(item.taskId) || { taskId: item.taskId, taskLabel: item.taskLabel, urls: [] }
    group.urls.push(item.url); groups.set(item.taskId, group)
  })
  return [...groups.values()]
})
const allBatchClaimImagesSelected = computed(() => Boolean(batchClaimItems.value.length) && batchClaimItems.value.every(item => selectedBatchClaimImages.value.has(batchClaimImageKey(item.taskId, item.url))))
function createImageHoverPreview(event: Event, url: string, alt: string): ImageHoverPreview | null {
  if (event instanceof PointerEvent && event.pointerType === 'touch') return null
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const margin = 16, gap = 14
  const width = Math.min(360, window.innerWidth - margin * 2)
  const height = Math.min(480, window.innerHeight - margin * 2)
  const beside = rect.right + gap + width <= window.innerWidth - margin ? rect.right + gap : rect.left - gap - width
  return {
    url: imageUrl(url), alt, width, height,
    left: Math.max(margin, Math.min(beside, window.innerWidth - width - margin)),
    top: Math.max(margin, Math.min(rect.top + rect.height / 2 - height / 2, window.innerHeight - height - margin)),
  }
}
function showBatchClaimHoverPreview(event: Event, url: string, alt: string) {
  batchClaimHoverPreview.value = createImageHoverPreview(event, url, alt)
}
function showMaterialHoverPreview(event: Event, url: string, alt: string) {
  materialHoverPreview.value = createImageHoverPreview(event, url, alt)
}
function clearImageHoverPreviews() {
  batchClaimHoverPreview.value = null
  materialHoverPreview.value = null
}
watch([showMaterialUploadDialog, showMaterialImportDialog], () => { materialHoverPreview.value = null })
watch(showBatchClaimDialog, () => { batchClaimHoverPreview.value = null })
watch(batchClaiming, () => { batchClaimHoverPreview.value = null })
function batchClaimImageKey(taskId: number, url: string) { return `${taskId}:${url}` }
function toggleBatchClaimImage(taskId: number, url: string) {
  if(!candidateSelectable(url)) { showToast(candidateStatusText(url)); return }
  if (batchClaiming.value) return
  const key = batchClaimImageKey(taskId, url)
  if (selectedBatchClaimImages.value.has(key)) selectedBatchClaimImages.value.delete(key)
  else selectedBatchClaimImages.value.add(key)
}
function toggleAllBatchClaimImages() {
  if (batchClaimLoading.value || batchClaiming.value) return
  selectedBatchClaimImages.value = allBatchClaimImagesSelected.value ? new Set() : new Set(batchClaimItems.value.map(item => batchClaimImageKey(item.taskId, item.url)))
}
function syncTaskUrl() { if (page.value !== 'tasks') return; void router.replace({ name: 'tasks', query: { task_type:activeTaskType.value, task_page:String(currentTaskPage.value), task_page_size:String(taskPageSize.value), task_creator:taskCreatorFilterId.value ? String(taskCreatorFilterId.value) : 'all', task_status:taskStatusFilter.value, ...(taskCreatedFrom.value ? {task_from:taskCreatedFrom.value} : {}), ...(taskCreatedTo.value ? {task_to:taskCreatedTo.value} : {}), ...(activeTaskType.value==='sku_image' && taskSkuQuery.value.trim() ? {task_skus:taskSkuQuery.value} : {}), ...(activeTaskType.value==='sku_image' && taskTemplateFilterId.value ? {task_template:String(taskTemplateFilterId.value)} : {}), ...(activeTaskType.value==='sku_image' && appliedTaskFilters.value.creative_task_id ? {task_creative_task:String(appliedTaskFilters.value.creative_task_id)} : {}) } }) }
function clearTaskUrl() { if (route.query.task_type) void router.replace({ name: page.value }) }
watch(page,value=>{
  if (value !== 'members') closeMemberPermissionDetail()
  if (isDesignRole.value && !designPages.has(value)) { void router.replace({name:'templates'}); return }
  if (user.value && route.meta.requiresCompanyAdmin && user.value.role !== 'company_admin') { void router.replace({name:'templates'}); return }
  if (user.value?.role === 'supply_user' && value !== 'supply' && !(value === 'shops' && matrixAuthorized.value)) { void router.replace({name:'supply'}); return }
  value==='tasks'?syncTaskUrl():clearTaskUrl()
  shopError.value = ''
  if (value === 'creative-resources') {
    void enterCreativeResources()
    void refreshCreativeManagement()
  }
  if (value === 'materials') void loadMaterialStyles()
  if (value === 'product-library' && canViewProductStatistics.value) {
    if (user.value?.role !== 'company_admin' && activeProductLibraryTab.value === 'shops') activeProductLibraryTab.value = 'products'
    if (user.value?.role === 'company_admin') void loadProductLibraryStatisticsStatus()
    if (activeProductLibraryTab.value === 'shops') void loadProductLibraryShops()
    else if (activeProductLibraryTab.value === 'products') void loadProductLibrary(true)
    else if (activeProductLibraryTab.value === 'stagnant') void loadStagnantMaterials()
    else if (activeProductLibraryTab.value === 'new_images') void loadNewImages()
    else if (productLibraryRankingTabKeys.has(activeProductLibraryTab.value)) void loadProductLibraryRankingTab()
  }
  else { selectedProductLibraryIds.value = []; stagnantRequestId++; newImagesRequestId++; closeProductLibraryOrders() }
})
function applyTaskPage(data: any) {
  tasks.value = data.items || []
  taskTotal.value = data.total || 0
  taskTypeTotals.value = {...taskTypeTotals.value, ...(data.task_type_counts || {})}
  taskTypeFilteredTotals.value = {...taskTypeFilteredTotals.value, [activeTaskType.value]:data.total || 0}
  taskActiveCount.value = data.active_count || 0
  currentTaskPage.value = data.page || 1
  const selectableIds = new Set(tasks.value.filter(task => taskCanBeSelected(task)).map(task => task.id))
  selectedTaskIds.value = selectedTaskIds.value.filter(id => selectableIds.has(id))
  if (page.value === 'tasks') syncTaskUrl()
}
async function changeTaskPageSize() { if (taskListRefreshing.value) return; currentTaskPage.value = 1; selectedTaskIds.value = []; syncTaskUrl(); await refreshTaskList() }
async function changeTaskPage(targetPage: number) { if (taskListRefreshing.value) return; currentTaskPage.value = Math.min(Math.max(1, targetPage), taskPageCount.value); selectedTaskIds.value = []; syncTaskUrl(); await refreshTaskList() }
function taskQueryParams() { return { page: currentTaskPage.value, page_size: taskPageSize.value, task_type: activeTaskType.value, creator_id: appliedTaskFilters.value.creator_id ?? undefined, status: appliedTaskFilters.value.status || undefined, created_from: appliedTaskFilters.value.created_from || undefined, created_to: appliedTaskFilters.value.created_to || undefined, sku_query: activeTaskType.value==='sku_image' ? appliedTaskFilters.value.sku_query.trim() || undefined : undefined, template_id: activeTaskType.value==='sku_image' ? appliedTaskFilters.value.template_id ?? undefined : undefined, creative_task_id: activeTaskType.value==='sku_image' ? appliedTaskFilters.value.creative_task_id ?? undefined : undefined } }
const taskPageLoader = createTaskPageLoader(
  async (params: ReturnType<typeof taskQueryParams>, signal) => (await api.get('/tasks', {
    headers: headers.value, params, signal, timeout: 30000,
  })).data,
  applyTaskPage,
)
function snapshotTaskTab() {
  taskTabStates.value[activeTaskType.value] = { page:currentTaskPage.value, pageSize:taskPageSize.value, creator:taskCreatorFilterId.value, status:taskStatusFilter.value, from:taskCreatedFrom.value, to:taskCreatedTo.value, skuQuery:taskSkuQuery.value, templateId:taskTemplateFilterId.value, creativeTaskId:taskCreativeTaskFilterId.value, applied:{...appliedTaskFilters.value} }
}
async function switchTaskType(rawType:string) {
  const type=rawType as TaskType
  if (type===activeTaskType.value) return
  snapshotTaskTab(); activeTaskType.value=type
  const state=taskTabStates.value[type]
  currentTaskPage.value=state?.page || 1; taskPageSize.value=state?.pageSize || 20
  taskCreatorFilterId.value=state?.creator ?? user.value?.id ?? null; taskStatusFilter.value=state?.status ?? ''; taskCreatedFrom.value=state?.from || ''; taskCreatedTo.value=state?.to || ''
  taskSkuQuery.value=state?.skuQuery || ''
  taskTemplateFilterId.value=state?.templateId ?? null
  taskCreativeTaskFilterId.value=state?.creativeTaskId ?? null
  appliedTaskFilters.value=state?.applied || {creator_id:taskCreatorFilterId.value,status:taskStatusFilter.value,created_from:'',created_to:'',sku_query:'',template_id:null,creative_task_id:null}
  selectedTaskIds.value=[]
  syncTaskUrl()
  await refreshTaskList()
}
function taskTypeLabel(task:any) { return taskTypeLabels[(task?.task_type || 'sku_image') as TaskType] || 'SKU图' }
function toUtcIso(value: string) { return value ? dateTimeInstant(value) : '' }
async function searchTasks() {
  if (taskCreatedFrom.value && taskCreatedTo.value && new Date(taskCreatedFrom.value) > new Date(taskCreatedTo.value)) { showToast('创建开始时间不能晚于结束时间'); return }
  appliedTaskFilters.value = { creator_id: taskCreatorFilterId.value, status: taskStatusFilter.value, created_from: toUtcIso(taskCreatedFrom.value), created_to: toUtcIso(taskCreatedTo.value), sku_query: activeTaskType.value==='sku_image' ? taskSkuQuery.value : '', template_id: activeTaskType.value==='sku_image' ? taskTemplateFilterId.value : null, creative_task_id: activeTaskType.value==='sku_image' ? taskCreativeTaskFilterId.value : null }
  currentTaskPage.value = 1
  selectedTaskIds.value = []
  syncTaskUrl()
  await refreshTaskList()
}
const materialPageCount = computed(() => Math.max(1, Math.ceil(materialTotal.value / materialPageSize.value)))
const visibleMaterialPage = computed(() => Math.min(currentMaterialPage.value, materialPageCount.value))
function applyMaterialPage(data: any) { materialAssets.value = data.items || []; materialTotal.value = data.total || 0; currentMaterialPage.value = data.page || 1 }
async function changeMaterialPageSize() { if (materialListRefreshing.value) return; currentMaterialPage.value = 1; await refreshMaterialList() }
async function changeMaterialPage(targetPage: number) { if (materialListRefreshing.value) return; currentMaterialPage.value = Math.min(Math.max(1, targetPage), materialPageCount.value); await refreshMaterialList() }
function openStyleMaterials(style: MaterialStyle) {
  materialTemplateFilterId.value = style.template_id
  materialStyleFilterId.value = style.id
  materialCreatorFilterId.value = null
  materialSourceTypeFilter.value = ''
  materialCreatedFrom.value = materialCreatedTo.value = materialSkuQuery.value = ''
  activeMaterialUsageTab.value = 'unused'
  materialAssets.value = []
  materialTotal.value = 0
  page.value = 'materials'
  void searchMaterials()
}
async function searchMaterials() {
  if (materialCreatedFrom.value && materialCreatedTo.value && new Date(materialCreatedFrom.value) > new Date(materialCreatedTo.value)) { showToast('创建开始时间不能晚于结束时间'); return }
  appliedMaterialFilters.value = {template_id:materialTemplateFilterId.value, creator_id:materialCreatorFilterId.value, style_id:materialStyleFilterId.value, source_type:materialSourceTypeFilter.value, created_from:toUtcIso(materialCreatedFrom.value), created_to:toUtcIso(materialCreatedTo.value), sku_query:materialSkuQuery.value}
  currentMaterialPage.value = 1
  await refreshMaterialList()
}
async function changeMaterialUsageTab(tab: MaterialUsageTab) { if (activeMaterialUsageTab.value === tab || materialListRefreshing.value) return; activeMaterialUsageTab.value = tab; currentMaterialPage.value = 1; selectedMaterialAssetIds.value = []; await refreshMaterialList() }
let materialListRequestId = 0
async function refreshMaterialList() {
  const requestId = ++materialListRequestId
  try {
    materialListRefreshing.value = true
    selectedMaterialAssetIds.value = []
    const { data } = await api.get('/material-assets', { headers: headers.value, params: materialQueryParams() })
    if (requestId === materialListRequestId) applyMaterialPage(data)
  } catch (e:any) { if (requestId === materialListRequestId) showToast(e.response?.data?.detail || '刷新素材列表失败') }
  finally { if (requestId === materialListRequestId) materialListRefreshing.value = false }
}
const productLibraryPageCount = computed(() => Math.max(1, Math.ceil(productLibraryTotal.value / productLibraryPageSize.value)))
const productLibraryRankingPageCount = computed(() => Math.max(1, Math.ceil(productLibraryRankingTotal.value / productLibraryRankingPageSize.value)))
const stagnantPageCount = computed(() => Math.max(1, Math.ceil(stagnantTotal.value / stagnantPageSize.value)))
const newImagesPageCount = computed(() => Math.max(1, Math.ceil(newImagesTotal.value / newImagesPageSize.value)))
const productLibraryOrderPageCount = computed(() => Math.max(1, Math.ceil(productLibraryOrderTotal.value / productLibraryOrderPageSize.value)))
const selectableProductLibraryItems = computed(() => activeProductLibraryTab.value === 'products' ? productLibraryItems.value : activeProductLibraryTab.value === 'stagnant' ? stagnantMaterials.value : activeProductLibraryTab.value === 'new_images' ? newImages.value : productLibraryRankingItems.value)
const productLibrarySelectionLoading = computed(() => productLibraryLoading.value || productLibraryRankingLoading.value || stagnantLoading.value || newImagesLoading.value)
const draftSelectionAssets = computed(() => libraryDraftMode.value ? libraryDraftSelection.value : selectedMaterialAssets.value)
const draftSelectionTemplateId = computed(() => libraryDraftMode.value ? libraryDraftSelection.value[0]?.template_id : selectedMaterialTemplateId.value)
watch([libraryDraftMode, draftSelectionTemplateId, token], () => materialBatchTitleGenerator.reset(), { flush: 'sync' })
const allPagedProductsSelected = computed(() => selectableProductLibraryItems.value.length > 0 && selectableProductLibraryItems.value.every(item => selectedProductLibraryIds.value.includes(item.id)))
async function loadProductLibraryShops() {
  if (user.value?.role !== 'company_admin') return
  try {
    productLibraryShopsLoading.value = true
    const {data} = await api.get('/product-library/shops', {headers:headers.value})
    productLibraryShops.value = data || []
  } catch(e:any) { showProductLibraryErrorToast(e, '加载产品统计店铺失败') }
  finally { productLibraryShopsLoading.value = false }
}
async function assignProductLibraryShop(shop:any, event:Event) {
  const select = event.target as HTMLSelectElement
  const value = select.value
  const assigned_user_id = value ? Number(value) : null
  try {
    productLibraryAssigningId.value = shop.id
    await api.put(`/product-library/shops/${shop.id}/assignment`, {assigned_user_id}, {headers:headers.value})
    shop.assigned_user_id = assigned_user_id
    shop.assigned_user_name = members.value.find(member => member.id === assigned_user_id)?.name || null
    showToast('店铺负责人已更新')
  } catch(e:any) {
    select.value = shop.assigned_user_id == null ? '' : String(shop.assigned_user_id)
    showProductLibraryErrorToast(e, '分配店铺失败')
  } finally { productLibraryAssigningId.value = null }
}
async function loadProductLibraryRankingTab() {
  try {
    const {data} = await api.get('/product-library/filters', {headers:headers.value})
    productLibraryFilters.value = data
  } catch(e:any) { showProductLibraryErrorToast(e, '加载店铺筛选失败') }
  await loadProductLibraryRankings()
}
async function loadProductLibrary(withFilters = false) {
  try {
    productLibraryLoading.value = true
    const applied = appliedProductLibraryFilters.value
    const params = {page:productLibraryPage.value, page_size:productLibraryPageSize.value,
      source_ids:applied.sourceIds.length ? applied.sourceIds : undefined, sku:applied.sku || undefined,
      template_id:applied.template && applied.template !== 'unmatched' ? Number(applied.template) : undefined,
      unmatched:applied.template === 'unmatched' ? true : undefined, creator_id:applied.creatorId || undefined}
    const [list, filters] = await Promise.all([
      api.get('/product-library', {headers:headers.value, params, paramsSerializer:{indexes:null}}),
      withFilters ? api.get('/product-library/filters', {headers:headers.value}) : Promise.resolve(null),
    ])
    productLibraryItems.value = list.data.items || []
    productLibraryTotal.value = list.data.total || 0
    productLibraryBrokenImages.value = []
    if (filters) productLibraryFilters.value = filters.data
  } catch(e:any) { showProductLibraryErrorToast(e, '加载产品统计失败') }
  finally { productLibraryLoading.value = false }
}
function showProductLibraryErrorToast(error:any, fallback:string): string {
  const detail = error.response?.data?.detail
  const message = typeof detail === 'string' && detail.trim() ? detail : fallback
  showToast(message)
  return message
}
async function loadProductLibraryRankings() {
  selectedProductLibraryIds.value = []
  if (!productLibraryRankingTabKeys.has(activeProductLibraryTab.value)) return
  const requestId = ++productLibraryRankingRequestId
  const category = activeProductLibraryTab.value
  const isTop50 = productLibraryTopTabKeys.has(category)
  try {
    productLibraryRankingLoading.value = true
    productLibraryRankingError.value = ''
    const {data} = await api.get('/product-library/rankings', {headers:headers.value, params:{category, page:isTop50 ? 1 : productLibraryRankingPage.value, page_size:isTop50 ? 50 : productLibraryRankingPageSize.value,
      source_ids:rankingShopFilters.value[category]?.length ? rankingShopFilters.value[category] : undefined, creator_id:rankingCreatorFilters.value[category] || undefined}, paramsSerializer:{indexes:null}})
    if (requestId !== productLibraryRankingRequestId) return
    productLibraryRankingItems.value = data.items || []
    productLibraryRankingTotal.value = data.total || 0
    productLibraryRankingDate.value = data.snapshot_date || null
    productLibraryRankingThroughDate.value = data.through_date || null
    productLibraryBrokenImages.value = []
  } catch(e:any) {
    if (requestId === productLibraryRankingRequestId)
      productLibraryRankingError.value = showProductLibraryErrorToast(e, '加载榜单失败')
  } finally {
    if (requestId === productLibraryRankingRequestId) productLibraryRankingLoading.value = false
  }
}
async function loadStagnantMaterials() {
  selectedProductLibraryIds.value = []
  const requestId = ++stagnantRequestId
  try {
    stagnantLoading.value = true
    stagnantError.value = ''
    const {data} = await api.get('/product-library/stagnant', {headers:headers.value, params:{
      page:stagnantPage.value, page_size:stagnantPageSize.value,
      creator_id:user.value?.role === 'company_admin' ? stagnantCreatorId.value : undefined,
    }})
    if (requestId !== stagnantRequestId) return
    stagnantMaterials.value = data.items || []
    stagnantTotal.value = data.total || 0
    stagnantPage.value = data.page || 1
    productLibraryBrokenImages.value = []
  } catch(e:any) {
    if (requestId === stagnantRequestId)
      stagnantError.value = showProductLibraryErrorToast(e, '加载滞销素材失败')
  } finally {
    if (requestId === stagnantRequestId) stagnantLoading.value = false
  }
}
function changeStagnantCreator() { stagnantPage.value = 1; void loadStagnantMaterials() }
function changeStagnantPageSize() { stagnantPage.value = 1; void loadStagnantMaterials() }
function changeStagnantPage(next:number) {
  if (stagnantLoading.value || next < 1 || next > stagnantPageCount.value) return
  stagnantPage.value = next
  void loadStagnantMaterials()
}
async function loadNewImages() {
  selectedProductLibraryIds.value = []
  const requestId = ++newImagesRequestId
  try {
    newImagesLoading.value = true
    newImagesError.value = ''
    const {data} = await api.get('/product-library/new-images', {headers:headers.value, params:{
      page:newImagesPage.value, page_size:newImagesPageSize.value,
      creator_id:user.value?.role === 'company_admin' ? newImagesCreatorId.value : undefined,
      usage_status:newImagesUsageStatus.value,
    }})
    if (requestId !== newImagesRequestId) return
    newImages.value = data.items || []
    newImagesTotal.value = data.total || 0
    newImagesPage.value = data.page || 1
    productLibraryBrokenImages.value = []
  } catch(e:any) {
    if (requestId === newImagesRequestId)
      newImagesError.value = showProductLibraryErrorToast(e, '加载新图失败')
  } finally {
    if (requestId === newImagesRequestId) newImagesLoading.value = false
  }
}
function changeNewImagesFilters() { newImagesPage.value = 1; void loadNewImages() }
function changeNewImagesPageSize() { newImagesPage.value = 1; void loadNewImages() }
function changeNewImagesPage(next:number) {
  if (newImagesLoading.value || next < 1 || next > newImagesPageCount.value) return
  newImagesPage.value = next
  void loadNewImages()
}
function changeProductLibraryRankingPage(next:number) {
  if (productLibraryTopTabKeys.has(activeProductLibraryTab.value) || productLibraryRankingLoading.value || next < 1 || next > productLibraryRankingPageCount.value) return
  productLibraryRankingPage.value = next
  void loadProductLibraryRankings()
}
function changeProductLibraryRankingPageSize() {
  if (productLibraryTopTabKeys.has(activeProductLibraryTab.value)) return
  productLibraryRankingPage.value = 1
  void loadProductLibraryRankings()
}
function searchProductLibrary() {
  if (productLibraryLoading.value || productLibraryRankingLoading.value) return
  productLibraryShopFilterDetails.value?.removeAttribute('open')
  if (productLibraryRankingTabKeys.has(activeProductLibraryTab.value)) {
    rankingShopFilters.value[activeProductLibraryTab.value] = [...productLibrarySelectedShopIds.value]
    rankingCreatorFilters.value[activeProductLibraryTab.value] = productLibraryCreatorId.value
    productLibraryRankingPage.value = 1
    selectedProductLibraryIds.value = []
    void loadProductLibraryRankings()
    return
  }
  appliedProductLibraryFilters.value = {
    sourceIds:[...productLibrarySelectedShopIds.value], template:productLibraryTemplateFilter.value,
    sku:productLibrarySku.value.trim(), creatorId:productLibraryCreatorId.value,
  }
  productLibraryPage.value=1
  selectedProductLibraryIds.value=[]
  void loadProductLibrary()
}
function changeProductLibraryPageSize() { productLibraryPage.value=1; selectedProductLibraryIds.value=[]; void loadProductLibrary() }
function changeProductLibraryTab(tab: ProductLibraryTab) {
  if (user.value?.role !== 'company_admin' && tab === 'shops') {
    showToast('当前账号没有此操作权限')
    return
  }
  if (activeProductLibraryTab.value === tab) return
  activeProductLibraryTab.value = tab
  productLibraryCreatorId.value = tab === 'products' ? appliedProductLibraryFilters.value.creatorId : rankingCreatorFilters.value[tab] ?? null
  productLibrarySelectedShopIds.value = [...(tab === 'products' ? appliedProductLibraryFilters.value.sourceIds : rankingShopFilters.value[tab] || [])]
  productLibraryShopSearch.value = ''
  closeProductLibraryOrders()
  selectedProductLibraryIds.value = []
  productLibraryRankingRequestId++
  stagnantRequestId++
  newImagesRequestId++
  if (tab === 'shops') void loadProductLibraryShops()
  else if (tab === 'products') void loadProductLibrary(true)
  else if (tab === 'stagnant') { stagnantPage.value = 1; void loadStagnantMaterials() }
  else if (tab === 'new_images') { newImagesPage.value = 1; void loadNewImages() }
  else if (productLibraryRankingTabKeys.has(tab)) {
    productLibraryRankingPage.value = 1
    productLibraryRankingItems.value = []
    productLibraryRankingTotal.value = 0
    productLibraryRankingDate.value = null
    void loadProductLibraryRankingTab()
  }
}
function changeProductLibraryPage(next:number) {
  if (productLibraryLoading.value || next < 1 || next > productLibraryPageCount.value) return
  productLibraryPage.value=next; void loadProductLibrary()
}
function openProductLibraryOrders(item:any) {
  productLibraryOrderProduct.value = {...item,
    sourceIds:[...(activeProductLibraryTab.value === 'products' ? appliedProductLibraryFilters.value.sourceIds : rankingShopFilters.value[activeProductLibraryTab.value] || [])],
    category:productLibraryRankingTabKeys.has(activeProductLibraryTab.value) ? activeProductLibraryTab.value : undefined,
    snapshotDate:productLibraryRankingTabKeys.has(activeProductLibraryTab.value) ? productLibraryRankingDate.value : undefined,
  }
  productLibraryOrderPage.value = 1
  productLibraryOrders.value = []
  productLibraryOrderTotal.value = 0
  productLibraryOrderCount.value = 0
  void loadProductLibraryOrders()
}
function closeProductLibraryOrders() {
  productLibraryOrderRequestId++
  productLibraryOrderProduct.value = null
  productLibraryOrderLoading.value = false
}
async function loadProductLibraryOrders() {
  const product = productLibraryOrderProduct.value
  if (!product) return
  const requestId = ++productLibraryOrderRequestId
  try {
    productLibraryOrderLoading.value = true
    productLibraryOrders.value = []
    const {data} = await api.get(`/product-library/${product.id}/orders`, {headers:headers.value, params:{page:productLibraryOrderPage.value, page_size:productLibraryOrderPageSize.value,
      source_ids:product.sourceIds.length ? product.sourceIds : undefined,
      category:product.category, snapshot_date:product.snapshotDate}, paramsSerializer:{indexes:null}})
    if (requestId !== productLibraryOrderRequestId) return
    productLibraryOrders.value = data.items || []
    productLibraryOrderTotal.value = data.total || 0
    productLibraryOrderCount.value = data.order_count || 0
  } catch(e:any) {
    if (requestId === productLibraryOrderRequestId) {
      showProductLibraryErrorToast(e, '加载订单详情失败')
      closeProductLibraryOrders()
    }
  } finally {
    if (requestId === productLibraryOrderRequestId) productLibraryOrderLoading.value = false
  }
}
function changeProductLibraryOrderPageSize() { productLibraryOrderPage.value = 1; void loadProductLibraryOrders() }
function changeProductLibraryOrderPage(next:number) {
  if (productLibraryOrderLoading.value || next < 1 || next > productLibraryOrderPageCount.value) return
  productLibraryOrderPage.value = next
  void loadProductLibraryOrders()
}
function toggleProductLibrarySelection(item:any) {
  if (productLibrarySelectionLoading.value) return
  if (selectedProductLibraryIds.value.includes(item.id)) {
    selectedProductLibraryIds.value = selectedProductLibraryIds.value.filter(id => id !== item.id)
  } else if (selectedProductLibraryIds.value.length >= MAX_PRODUCT_LIBRARY_SELECTION) {
    showToast(`一次最多选择 ${MAX_PRODUCT_LIBRARY_SELECTION} 条产品`)
  } else {
    selectedProductLibraryIds.value = [...selectedProductLibraryIds.value, item.id]
  }
}
function togglePagedProducts() {
  if (productLibrarySelectionLoading.value) return
  const ids = selectableProductLibraryItems.value.map(item => item.id)
  if (allPagedProductsSelected.value) {
    selectedProductLibraryIds.value = selectedProductLibraryIds.value.filter(id => !ids.includes(id))
    return
  }
  const merged = [...new Set([...selectedProductLibraryIds.value, ...ids])]
  if (merged.length > MAX_PRODUCT_LIBRARY_SELECTION) { showToast(`一次最多选择 ${MAX_PRODUCT_LIBRARY_SELECTION} 条产品`); return }
  selectedProductLibraryIds.value = merged
}
function openProductLibraryTemplateDialog() {
  if (productLibrarySelectionLoading.value || !selectedProductLibraryIds.value.length || user.value?.role !== 'company_admin' || activeProductLibraryTab.value === 'shops') return
  productLibraryTargetTemplateId.value = null
  showProductLibraryTemplateDialog.value = true
}
async function saveProductLibraryTemplate() {
  if (productLibraryTemplateSaving.value || !productLibraryTargetTemplateId.value || !selectedProductLibraryIds.value.length) return
  try {
    productLibraryTemplateSaving.value = true
    const {data} = await api.post('/product-library/templates/batch', {
      ...(activeProductLibraryTab.value === 'new_images' || activeProductLibraryTab.value === 'stagnant'
        ? {material_asset_ids:selectedProductLibraryIds.value}
        : {product_ids:selectedProductLibraryIds.value}),
      template_id:productLibraryTargetTemplateId.value,
    }, {headers:headers.value})
    showProductLibraryTemplateDialog.value = false
    selectedProductLibraryIds.value = []
    await refreshLibraryDraftSource()
    showToast(`已为 ${data.updated} 条数据设置模版：${data.template}`)
  } catch(e:any) { showToast(e.response?.data?.detail || '批量设置模版失败') }
  finally { productLibraryTemplateSaving.value = false }
}
async function downloadProductLibraryTemplate() {
  try {
    productLibraryDownloading.value = true
    const response = await api.get('/product-library/import-template', {headers:headers.value, responseType:'blob'})
    const url = URL.createObjectURL(response.data)
    const link = document.createElement('a')
    link.href = url; link.download = '产品统计导入模版.xlsx'; document.body.appendChild(link); link.click(); link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch { showToast('下载导入模版失败') }
  finally { productLibraryDownloading.value = false }
}
async function importProductLibrary(event:Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  try {
    productLibraryImporting.value = true
    const form = new FormData(); form.append('file', file)
    const {data} = await api.post('/product-library/import', form, {headers:headers.value})
    productLibraryPage.value=1
    selectedProductLibraryIds.value=[]
    await loadProductLibrary(true)
    if (activeProductLibraryTab.value === 'shops') await loadProductLibraryShops()
    if (activeProductLibraryTab.value === 'stagnant') await loadStagnantMaterials()
    showToast(`导入完成：新增 ${data.created_shops} 个店铺、${data.created_products} 个产品、${data.created_orders} 个订单，更新 ${data.updated_products} 个产品`)
  } catch(e:any) { showToast(e.response?.data?.detail || '导入产品统计失败') }
  finally { productLibraryImporting.value = false; input.value = '' }
}
async function loadProductLibraryStatisticsStatus() {
  if (!token.value || user.value?.role !== 'company_admin') return
  const currentToken = token.value
  const currentTaskId = productLibraryStatisticsTask.value?.task_id
  try {
    const {data} = await api.get('/product-library/rankings/refresh/status', {headers:headers.value})
    if (currentToken !== token.value) return
    if (currentTaskId !== productLibraryStatisticsTask.value?.task_id) return
    const previous = productLibraryStatisticsTask.value
    productLibraryStatisticsTask.value = data.task
    if (previous?.task_id === data.task?.task_id && ['queued','running'].includes(previous.status) && data.task?.status === 'succeeded') {
      if (productLibraryRankingTabKeys.has(activeProductLibraryTab.value)) await loadProductLibraryRankings()
      showToast(`数据统计完成：截至 ${data.task.through_date}`)
    }
    if (previous?.task_id === data.task?.task_id && ['queued','running'].includes(previous.status) && data.task?.status === 'failed') showToast('数据统计失败，请重试')
  } catch { /* 轮询失败时保留当前状态，下次继续查询。 */ }
}
async function runProductLibraryStatistics() {
  if (user.value?.role !== 'company_admin' || productLibraryStatisticsSubmitting.value || productLibraryImporting.value) return
  try {
    productLibraryStatisticsSubmitting.value = true
    const {data} = await api.post('/product-library/rankings/refresh', null, {headers:headers.value})
    productLibraryStatisticsTask.value = data.task
    showToast(data.message || (data.existing ? '已有统计任务正在执行' : '统计任务已提交'))
    if (data.task?.status === 'succeeded' && productLibraryRankingTabKeys.has(activeProductLibraryTab.value)) await loadProductLibraryRankings()
  } catch(e:any) { showToast(e.response?.data?.detail || '数据统计失败，请重试') }
  finally { productLibraryStatisticsSubmitting.value = false }
}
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

async function refresh() {
  const h = { headers: headers.value }
  const me = await api.get('/me', h)
  user.value = me.data.user
  company.value = me.data.company
  matrixAuthorized.value=user.value.role==='company_admin'
  if(['company_admin','member','team_leader','supply_user'].includes(user.value.role)){
    try{matrixAuthorized.value=(await api.get('/hub-v5/access',h)).data.enabled}catch{matrixAuthorized.value=user.value.role==='company_admin'}
  }
  if (user.value.role === 'supply_user') {
    crossCompanyCollectionEnabled.value = false
    tasks.value=[]; materialAssets.value=[]; templates.value=[]; taskActiveCount.value=0
    if (page.value !== 'supply' && !(page.value === 'shops' && matrixAuthorized.value)) await router.replace({name:'supply'})
    return
  }
  if (isDesignRole.value) {
    crossCompanyCollectionEnabled.value=false
    if (!designPages.has(page.value)) await router.replace({name:'templates'})
    if (!creatorFiltersInitialized.value) {
      taskCreatorFilterId.value=null;appliedTaskFilters.value.creator_id=null;creatorFiltersInitialized.value=true
    }
    const [t,g,,providers]=await Promise.all([api.get('/templates',h),api.get('/template-groups',h),refreshTaskList(),api.get('/ai-providers',h)])
    templates.value=t.data;templateGroups.value=g.data;aiProviders.value=providers.data
    shops.value=[];drafts.value=[];materialAssets.value=[];managedShops.value=[];operatorGroups.value=[];designGroups.value=[];tiktokCatalogs.value=[]
    members.value=user.value.role==='design_leader' ? (await api.get('/design-team-members',h)).data : []
    if(!templates.value.some(item=>item.id===selectedTemplateId.value)) selectedTemplateId.value=templates.value[0]?.id ?? null
    if(!availableAiProviders.value.some(item=>item.provider===creativeProvider.value)) creativeProvider.value=availableAiProviders.value.find(item=>item.is_default)?.provider || availableAiProviders.value[0]?.provider || ''
    if(selectedTemplateId.value) await loadTemplateResources(false)
    await loadMaterialStyles()
    if(page.value==='creative-resources') await enterCreativeResources()
    return
  }
  tkCollectionEnabled.value = (await api.get('/tk-collection/capability',h)).data.enabled
  if (page.value==='tk-collection' && !tkCollectionEnabled.value) await router.replace({name:'templates'})
  crossCompanyCollectionEnabled.value = (await api.get('/cross-company-collection/capability',h)).data.enabled
  if (route.meta.requiresCompanyAdmin && user.value.role !== 'company_admin') {
    await router.replace({ name: 'templates' })
    showToast('当前账号没有访问该管理页面的权限')
  }
  if (!creatorFiltersInitialized.value) {
    if (!initialTaskParams.has('task_creator')) taskCreatorFilterId.value = isDesignRole.value ? null : user.value.id
    appliedTaskFilters.value.creator_id = taskCreatorFilterId.value
    materialCreatorFilterId.value = user.value.id
    appliedMaterialFilters.value.creator_id = user.value.id
    draftCreatorFilterId.value = user.value.id
    creatorFiltersInitialized.value = true
  }
  const initialMaterialRequestId = materialListRequestId
  const [s, t, g, , material, d, providers, catalogs] = await Promise.all([api.get('/shops',h), api.get('/templates',h), api.get('/template-groups',h), refreshTaskList(), api.get('/material-assets',{...h,params:materialQueryParams()}), api.get('/drafts',{...h,params: draftQueryParams()}), api.get('/ai-providers',h), api.get('/category-catalogs',h)])
  shops.value=s.data; templates.value=t.data; templateGroups.value=g.data; if (initialMaterialRequestId === materialListRequestId) applyMaterialPage(material.data); drafts.value=d.data.items; draftTotal.value=d.data.total; draftTabCounts.value=d.data.tab_counts; draftWorkStatusCounts.value=d.data.work_status_counts; aiProviders.value=providers.data; tiktokCatalogs.value=catalogs.data
  // 后台停用当前所选模型后，刷新时立即切换到仍启用的默认模型，避免提交已停用的值。
  if (!availableAiProviders.value.some(item => item.provider === creativeProvider.value)) {
    creativeProvider.value = availableAiProviders.value.find(item => item.is_default)?.provider || availableAiProviders.value[0]?.provider || ''
  }
  if (user.value.role === 'company_admin') {
    const [companyMembers, companyGroups, companyShops, companyDesignGroups] = await Promise.all([api.get('/members', h), api.get('/operator-groups', h), api.get('/shops/manage', h), api.get('/design-groups', h), loadMemberMatrixGrants()])
    members.value = companyMembers.data
    await loadGrsaiStorage()
    operatorGroups.value = companyGroups.data
    designGroups.value = companyDesignGroups.data
    managedShops.value = companyShops.data
  } else { members.value = []; operatorGroups.value = []; managedShops.value = [] }
  if (!templates.value.some(item => item.id === selectedTemplateId.value)) selectedTemplateId.value=templates.value[0]?.id ?? null
  if (selectedTemplateId.value) await loadTemplateResources(false)
  if (page.value === 'product-library' && canViewProductStatistics.value) {
    if (user.value.role !== 'company_admin' && activeProductLibraryTab.value === 'shops') activeProductLibraryTab.value = 'products'
    if (user.value.role === 'company_admin') void loadProductLibraryStatisticsStatus()
    if (activeProductLibraryTab.value === 'shops') await loadProductLibraryShops()
    else if (activeProductLibraryTab.value === 'products') await loadProductLibrary(true)
    else if (activeProductLibraryTab.value === 'stagnant') await loadStagnantMaterials()
    else if (activeProductLibraryTab.value === 'new_images') await loadNewImages()
    else if (productLibraryRankingTabKeys.has(activeProductLibraryTab.value)) await loadProductLibraryRankingTab()
  }
  await loadMaterialStyles()
  if (page.value === 'creative-resources') await enterCreativeResources()

}
async function login() {
  loading.value = true
  error.value = ''
  try {
    const { data } = await api.post('/auth/login', { email: email.value, password: password.value })
    token.value = data.access_token
    localStorage.setItem('haitoro_token', token.value)
    await refresh()
  } catch (e: any) {
    const detail = e.response?.data?.detail
    error.value = typeof detail === 'string' && detail.trim() ? detail : '登录失败，请检查账号密码'
  } finally {
    loading.value = false
  }
}
function onCreativeAssetChange(event: Event) {
  if (creativeUploading.value) { showToast('图片上传处理中，请等待本轮上传结束'); (event.target as HTMLInputElement).value = ''; return }
  const files = Array.from((event.target as HTMLInputElement).files || [])
  const available = maxCreativeAssets - creativeAssets.value.length
  const supported = files.filter(file => ALLOWED_IMAGE_TYPES.includes(file.type) && file.size > 0 && file.size <= MAX_IMAGE_BYTES)
  supported.slice(0, available).forEach(file => creativeAssets.value.push({ id: crypto.randomUUID(), name: file.name, file, preview: URL.createObjectURL(file) }))
  if (files.length <= available) creativeAssetError.value = ''
  if (supported.length !== files.length) creativeAssetError.value = '仅支持 JPG、PNG、WebP，且单张不能超过 3MB。'
  if (files.length > available) creativeAssetError.value = `单次印花贴合最多支持 ${maxCreativeAssets} 张图片。`
  ;(event.target as HTMLInputElement).value = ''
}
function createAiFromMaterials(images: CreativeMaterialImage[], folderId: number) {
  if (creativeUploading.value) { showToast('图片上传处理中，请等待本轮上传结束'); return }
  const seen = new Set<string>()
  const batch: CreativeAsset[] = []
  for (const image of images) {
    if (seen.has(image.image_url)) continue
    seen.add(image.image_url)
    batch.push({ id: `material-${image.id}`, name: image.name, preview: imageUrl(image.image_url), uploadedUrl: image.image_url, source: { folderId, imageId: image.id } })
  }
  if (!batch.length) return
  if (batch.length > maxCreativeAssets) {
    showToast(`单次印花贴合最多支持 ${maxCreativeAssets} 张图片，请减少勾选数量。`)
    return
  }
  resetCreativeAssets()
  creativeAssets.value = batch
  creativeAssetError.value = ''
  creativeSubmitError.value = ''
  creativeUploadNotice.value = null
  page.value = 'pod'
}
function removeCreativeAsset(id: string) {
  if (creativeUploading.value) { showToast('图片上传处理中，暂时不能删除素材'); return }
  const asset = creativeAssets.value.find(item => item.id === id)
  if (asset?.file) URL.revokeObjectURL(asset.preview)
  creativeAssets.value = creativeAssets.value.filter(item => item.id !== id)
}
function resetCreativeAssets() {
  creativeAssets.value.forEach(asset => { if (asset.file) URL.revokeObjectURL(asset.preview) })
  creativeAssets.value = []
  showCreativeAssetsDialog.value = false
}
function clearCreativeAssets() {
  if (creativeUploading.value) { showToast('图片上传处理中，暂时不能清空素材'); return }
  resetCreativeAssets()
}
async function uploadCreativeAssets(assets: CreativeAsset[]) {
  const uploadHeaders = headers.value
  const upload = deduplicatedImageUpload(async (file, sha256) => {
    const {data: target} = await api.post('/uploads/creative-asset/presign', {
      content_type: file.type, content_length: file.size, sha256,
    }, {headers: uploadHeaders})
    if (target.upload_url) {
      await axios.put(target.upload_url, file, {headers: {'Content-Type': file.type}})
    }
    return (await api.post('/uploads/complete', {
      category: 'creative', upload_token: target.upload_token, file_token: target.file_token,
    }, {headers: uploadHeaders})).data.url
  })
  return uploadCreativeImages(assets, upload)
}
function setCreativeUploadNotice(message: string, assets: CreativeAsset[]) {
  creativeUploadNotice.value = { message, skipped: assets.filter(asset => asset.skippedReason).map(asset => ({
    id: asset.id, name: asset.name, reason: asset.skippedReason!,
  })) }
}
function openCreativeConfirmation() {
  if (creativeUploading.value || pendingCreativeSubmission.value) return
  creativeSubmitError.value = ''
  if (!creativeAssets.value.length) { creativeAssetError.value = '请先上传至少一张印花图，再开始印花贴合。'; return }
  const whiteImage = selectedWhiteImage.value
  if (!whiteImage) { showToast(templateWhiteImages.value.length ? '请选择产品白底图' : '请先设置该模板的产品白底图'); return }
  const requirement = creativeRequirement.value.trim()
  if (!requirement) { showToast('请填写创作要求'); return }
  const secondStage = printFitSecondStage(creativeReferences.value, creativeSecondPrompt.value)
  if (secondStage && !secondStage.prompt) {
    creativeSecondPromptError.value = '已选择参考图，请填写第二段提示词。'
    void creativeSecondStagePanel.value?.focusPrompt()
    return
  }
  const templateId = selectedTemplateId.value
  if (!templateId) return
  const provider = selectedCreativeProvider.value
  if (!provider) { showToast('暂无可用的 AI 模型，请联系超级管理员在后台启用模型'); return }
  if (creativeCredentialError.value) { creativeSubmitError.value = creativeCredentialError.value; showToast(creativeCredentialError.value); return }
  const linkedTaskId = associatedCreativeTaskId.value
  if (linkedTaskId !== null && creativeTaskOptionsLoading.value) return
  const linkedTask = availableCreativeTasks.value.find(task => task.id === linkedTaskId)
  const assets = [...creativeAssets.value]
  const parameters: CreativeSubmission['parameters'] = {
    template_id: templateId,
    white_image_id: whiteImage.id,
    provider: provider.provider,
    ratio: provider.model === 'gpt-image-2' ? '1:1' : creativeRatio.value,
    quality: '1K',
    creative_requirement: requirement,
    ...(secondStage ? { second_stage: secondStage } : {}),
  }
  if (linkedTaskId !== null) {
    parameters.creative_task_id = linkedTaskId
    parameters.creative_material_image_ids = assets.flatMap(asset => asset.source ? [asset.source.imageId] : [])
  }
  pendingCreativeSubmission.value = {
    assets,
    parameters,
    fields: [
      { label: '创作素材', value: `${assets.length} 张` },
      { label: '产品模板', value: selectedTemplate.value?.name || `#${templateId}` },
      { label: '产品白底图', value: whiteImage.name },
      { label: 'AI 模型', value: [provider.display_name, provider.model].filter(Boolean).join(' · ') },
      { label: '关联任务', value: linkedTask ? creativeTaskLabel(linkedTask) : linkedTaskId === null ? '不关联' : `#${linkedTaskId}` },
      ...printFitReferenceLibraries.flatMap(({ library, label }) => {
        const reference = creativeReferences.value[library]
        return reference ? [{ label, value: reference.name }] : []
      }),
    ],
  }
}
function closeCreativeConfirmation() { pendingCreativeSubmission.value = null }
watch(page, value => { if (value !== 'pod') closeCreativeConfirmation() })

async function createTask() {
  const submission = pendingCreativeSubmission.value
  if (!submission || creativeUploading.value || page.value !== 'pod') return
  closeCreativeConfirmation()
  const { assets, parameters } = submission
  const session = token.value
  try {
    creativeAssetError.value = ''
    creativeUploadNotice.value = null
    creativeUploading.value = true
    const print_urls = await uploadCreativeAssets(assets)
    if (token.value !== session) return
    if (!print_urls.length) {
      const message = '全部图片均已损坏，未创建任务，请替换素材'
      creativeSubmitError.value = message
      setCreativeUploadNotice(message, assets)
      showToast(message)
      return
    }
    const {data} = await api.post('/tasks', {
      ...parameters, print_url: print_urls[0], print_urls,
    }, { headers: headers.value })
    if (token.value !== session) return
    const message = `已创建 ${data.total} 条任务，使用 ${print_urls.length} 张印花图，已跳过 ${creativeSkippedCount.value} 张损坏图片`
    const style = parameters.second_stage && data.material_style
    const classification = style ? `。${style.created ? '已创建' : '已复用'}效果图分类「${style.name}」` : ''
    setCreativeUploadNotice(message + classification, assets)
    associatedCreativeTaskId.value = null
    activeTaskType.value='sku_image'; currentTaskPage.value = 1
    const taskUrl=new URL(location.href); taskUrl.searchParams.set('task_type','sku_image'); history.replaceState({},'',taskUrl)
    page.value = 'tasks'
    try { await refresh(); showToast(message) }
    catch { showToast(`${message}；任务列表刷新失败，请刷新页面查看`) }
  } catch (e:any) {
    if (token.value !== session) return
    const detail = e.response?.data?.detail
    const reason = typeof detail === 'string' ? detail : '创建 AI 任务失败'
    if (parameters.creative_task_id !== undefined && [404, 409].includes(e.response?.status)) creativeTaskOptionsRetry.value++
    creativeSubmitError.value = reason
    if (creativeSkippedCount.value) setCreativeUploadNotice(`本次未创建任务，已跳过 ${creativeSkippedCount.value} 张损坏图片；${reason}`, assets)
    showToast(reason)
  } finally { creativeUploading.value = false }
}
async function createGroup() { if (!newGroupName.value.trim()) return; try { await api.post('/template-groups',{name:newGroupName.value.trim()},{headers:headers.value}); newGroupName.value=''; showGroupDialog.value=false; await refresh() } catch (e:any) { error.value=e.response?.data?.detail || '创建分类失败' } }
async function deleteTemplateGroup(group:any) { if (!templateGroupIsEmpty(group.id)) return; if (!confirm(`确定删除空模板分类「${group.name}」吗？`)) return; try { await api.delete(`/template-groups/${group.id}`,{headers:headers.value}); if (activeGroupId.value===group.id) activeGroupId.value=null; await refresh(); showToast('模板分类已删除') } catch (e:any) { showToast(e.response?.data?.detail || '删除模板分类失败') } }
function openTemplateDialog(template?: any) { editingTemplate.value=template || null; templateFormTab.value='basic'; newTemplateName.value=template?.name || ''; newTemplateDescription.value=template?.description || ''; newTemplateTitleTemplate.value=template?.title_template || ''; newTemplateProductDescription.value=template?.product_description || ''; newTemplateSizeChart.value=null; newTemplateSizeChartPreview.value=imageUrl(template?.size_chart_url); newTemplateGroupId.value=template?.group_id || null; newTemplateImage.value=null; newTemplateImagePreview.value=imageUrl(template?.cover_url); newPackageWeight.value=template?.package_weight ?? defaultPackageLogistics.weight; newPackageLength.value=template?.package_length ?? defaultPackageLogistics.length; newPackageWidth.value=template?.package_width ?? defaultPackageLogistics.width; newPackageHeight.value=template?.package_height ?? defaultPackageLogistics.height; newSkuSizeOptions.value=template?.sku_specifications?.size?.options || [...defaultSkuSizes]; newTemplateAiPrompts.value=(template?.ai_prompts || []).map((item:any) => ({name:item?.name || '', content:item?.content || ''})); showTemplateDialog.value=true }
function addSkuSize() { newSkuSizeOptions.value.push('') }
function addTemplateAiPrompt() { newTemplateAiPrompts.value.push({ name: '', content: '' }) }
function removeTemplateAiPrompt(index: number) { newTemplateAiPrompts.value.splice(index, 1) }
function applyTemplateAiPrompt() {
  if (!creativePromptIndex.value) return
  const [source, identifier] = creativePromptIndex.value.split(':')
  const prompt = source === 'template' ? templateCreativePrompts.value[Number(identifier)] : memberPrompts.value.find(item => item.id === Number(identifier))
  if (prompt) creativeRequirement.value=prompt.content
}
function canManageResource(item: { user_id: number }) {
  return user.value?.role === 'company_admin' || item.user_id === user.value?.id
}
async function copyResourcePrompt(content: string) {
  try {
    await navigator.clipboard.writeText(content)
    showToast('提示词已复制')
  } catch {
    showToast('复制失败，请选中提示词手动复制')
  }
}
watch([selectedTemplateId, token], () => {
  personalResourcesRequestId++
  personalResourcesLoading.value = false
  personalResourcesLoadError.value = false
  templateWhiteImages.value = []
  memberPrompts.value = []
  secondStagePrompts.value = []
  selectedWhiteImageId.value = null
  creativePromptIndex.value = ''
  creativeRequirement.value = ''
  creativeSecondPrompt.value = ''
}, { flush: 'sync' })

async function loadTemplateResources(preserveSelection = true) {
  const templateId = selectedTemplateId.value, session = token.value
  if (!templateId || !session || !user.value) return
  const requestId = ++personalResourcesRequestId
  personalResourcesLoading.value = true
  personalResourcesLoadError.value = false
  try {
    const {data}=await api.get('/user-template-resources',{headers:headers.value,params:{template_id:templateId,scope:'company'}})
    if (requestId !== personalResourcesRequestId) return
    templateWhiteImages.value = data.white_images || []
    memberPrompts.value = data.prompts || []
    secondStagePrompts.value = data.second_stage_prompts || []
    if (!preserveSelection || !templateWhiteImages.value.some(item=>item.id===selectedWhiteImageId.value)) selectedWhiteImageId.value=null
  } catch(e:any) {
    if (requestId !== personalResourcesRequestId) return
    personalResourcesLoadError.value = true
    showToast(e.response?.data?.detail || '加载模板资源失败')
  } finally {
    if (requestId === personalResourcesRequestId) personalResourcesLoading.value = false
  }
}

function onSecondStagePresetSaved(item: CreativePromptPreset) {
  if (item.template_id !== selectedTemplateId.value || item.user_id !== user.value?.id) return
  secondStagePrompts.value = [{ ...item, user_name: user.value.name }, ...secondStagePrompts.value.filter(preset => preset.id !== item.id)]
  showToast('已保存二段提示词预设')
  if (personalResourcesLoading.value) void loadTemplateResources()
}
let managedResourcesRequestId = 0
async function loadManagedTemplateResources() {
  if(!user.value || !token.value) return
  const requestId=++managedResourcesRequestId, ownerId=appliedResourceFilters.value.ownerId, session=token.value
  const params={...(ownerId===null || user.value.role!=='company_admin' ? {scope:'company'} : {user_id:ownerId}),white_image_status:appliedResourceFilters.value.whiteImageStatus}
  managedResourcesLoading.value=true
  try {
    const {data}=await api.get('/user-template-resources',{headers:headers.value,params})
    if (requestId !== managedResourcesRequestId || session !== token.value) return
    managedWhiteImages.value = data.white_images || []
    managedPrompts.value = data.prompts || []
    managedSecondStagePrompts.value = data.second_stage_prompts || []
  } catch(e:any) { if(requestId===managedResourcesRequestId) showToast(e.response?.data?.detail || '加载员工模板资源失败') }
  finally { if(requestId===managedResourcesRequestId) managedResourcesLoading.value=false }
}
async function refreshCreativeManagement() {
  const identity = user.value?.id
  if (!token.value || !creativeEmployeeRoles.includes(user.value?.role)) return
  const session = token.value
  try {
    const { data } = await api.get('/me', { headers: headers.value })
    if (token.value === session && user.value?.id === identity) user.value.creative_admin = data.user.creative_admin
  } catch { /* 保留当前显示，写操作由后端校验。 */ }
}
async function enterCreativeResources() {
  if (!user.value) return
  personalResourceTab.value=resourceTabs.find(tab => tab.id === route.query.tab)?.id ?? 'white-images'
  promptResourceStage.value='first'
  const templateId=Number(route.query.template)
  resourceTemplateFilterId.value=templates.value.some(item=>item.id===templateId) ? templateId : null
  managedResourceUserId.value=null
  resourceWhiteImageStatus.value='active'
  resourceStyleKind.value=''
  applyResourceFilters()
  resetWhiteImageForm(); resetPersonalPromptForm()
  await Promise.all([loadManagedTemplateResources(),loadMaterialStyles()])
}
function applyResourceFilters() {
  appliedResourceFilters.value = {
    ownerId: managedResourceUserId.value, templateId: resourceTemplateFilterId.value,
    query: resourceQuery.value.trim().toLowerCase(), whiteImageStatus: resourceWhiteImageStatus.value,
    styleKind: resourceStyleKind.value,
  }
  resourceCurrentPage.value=1
}
async function searchCreativeResources() {
  if(resourceSearchBusy.value) return
  applyResourceFilters()
  const query={...route.query}
  if(appliedResourceFilters.value.templateId) query.template=String(appliedResourceFilters.value.templateId)
  else delete query.template
  void router.replace({name:'creative-resources',query})
  await Promise.all([loadManagedTemplateResources(),loadMaterialStyles()])
}
async function openPersonalResourcesDialog(tab: 'white-images' | 'prompts' = 'white-images') {
  await router.push({name:'creative-resources',query:{tab,...(selectedTemplateId.value ? {template:String(selectedTemplateId.value)} : {})}})
}
watch(() => route.query.tab, tab => {
  if (page.value === 'creative-resources') personalResourceTab.value=resourceTabs.find(item => item.id === tab)?.id ?? 'white-images'
})
function setResourceTab(tab:ResourceTab) {
  personalResourceTab.value=tab
  const query = {...route.query}
  query.tab = tab
  if (tab !== 'creative-materials') delete query.folder
  void router.replace({name:'creative-resources',query})
}
const requestedCreativeMaterialFolderId = computed(() => {
  if (personalResourceTab.value !== 'creative-materials') return null
  const folderId = Number(route.query.folder)
  return typeof route.query.folder === 'string' && Number.isSafeInteger(folderId) && folderId > 0 ? folderId : null
})
function openCreativeTaskFolder(folderId: number) {
  void router.push({name:'creative-resources',query:{tab:'creative-materials',folder:String(folderId)}})
}
function resetWhiteImageForm() { editingWhiteImage.value=null; whiteImageForm.value={template_id:resourceTemplateFilterId.value,name:'',file:null} }
function openResourceEditor(type:'white-images'|'prompts', item:any=null) {
  if(personalResourceSaving.value || (type==='white-images' && item?.deleted_at!=null)) return
  resetWhiteImageForm(); resetPersonalPromptForm(); resourceEditorError.value=''
  resourceEditorUserId.value=item?.user_id || (user.value.role==='company_admin' ? managedResourceUserId.value : null) || user.value.id
  if(item && type==='white-images') { editingWhiteImage.value=item; whiteImageForm.value={template_id:item.template_id,name:item.name,file:null} }
  if(item && type==='prompts') {
    editingPersonalPrompt.value=item
    personalPromptForm.value={template_id:item.template_id,stage:item.stage ?? promptResourceStage.value,name:item.name,content:item.content}
  }
  resourceEditorType.value=type
}
function closeResourceEditor() {
  if(personalResourceSaving.value) return
  resourceEditorType.value=null; resourceEditorError.value=''; resourceEditorUserId.value=null; resetWhiteImageForm(); resetPersonalPromptForm()
}
async function saveResourceEditor() {
  if(resourceEditorType.value==='white-images') await saveWhiteImage()
  else if(resourceEditorType.value==='prompts') await savePersonalPrompt()
}
watch(personalResourceTab, closeResourceEditor)
watch(page, value => { if(value!=='creative-resources') closeResourceEditor() })
function validUploadImageFile(file: File) {
  if (ALLOWED_IMAGE_TYPES.includes(file.type) && file.size > 0 && file.size <= MAX_IMAGE_BYTES) return true
  showToast('仅支持 JPG、PNG、WebP，且单张不能超过 3MB')
  return false
}
function onWhiteImageFileChange(event:Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] || null
  if (file && !validUploadImageFile(file)) { input.value = ''; whiteImageForm.value.file=null; return }
  whiteImageForm.value.file = file
}
async function saveWhiteImage() {
  if(personalResourceSaving.value) return
  resourceEditorError.value=''
  if (!whiteImageForm.value.template_id) { resourceEditorError.value='请先选择产品模板'; return }
  if (!resourceEditorUserId.value || !whiteImageForm.value.name.trim()) { resourceEditorError.value='请填写白底图名称'; return }
  if (!editingWhiteImage.value && !whiteImageForm.value.file) { resourceEditorError.value='请上传白底图'; return }
  try {
    personalResourceSaving.value=true
    let image_url: string | undefined
    if (!editingWhiteImage.value && whiteImageForm.value.file) image_url = await presignAndUploadImage(whiteImageForm.value.file, 'template-white')
    if (editingWhiteImage.value) await api.put(`/user-template-white-images/${editingWhiteImage.value.id}`,{name:whiteImageForm.value.name.trim()},{headers:headers.value})
    else await api.post('/user-template-white-images',{template_id:whiteImageForm.value.template_id,user_id:resourceEditorUserId.value,name:whiteImageForm.value.name.trim(),image_url},{headers:headers.value})
    if(!editingWhiteImage.value) resourceCurrentPage.value=1
    resourceEditorType.value=null; resetWhiteImageForm(); await Promise.all([loadManagedTemplateResources(),loadMaterialStyles()]); await loadTemplateResources()
  } catch(e:any) { resourceEditorError.value=e.response?.data?.detail || '保存白底图失败' }
  finally { personalResourceSaving.value=false }
}
async function deleteWhiteImage(item:any) {
  if(personalResourceSaving.value || item.deleted_at!=null || !confirm(`确定将白底图「${item.name}」标记为已删除吗？白底图记录、图片、对应的效果图分类和已归类素材均会保留。`)) return
  personalResourceSaving.value=true
  try {
    await api.delete(`/user-template-white-images/${item.id}`,{headers:headers.value})
    if(editingWhiteImage.value?.id===item.id) resetWhiteImageForm()
    await Promise.all([loadManagedTemplateResources(),loadMaterialStyles()])
    await loadTemplateResources()
  } catch(e:any) { showToast(e.response?.data?.detail || '删除白底图失败') }
  finally { personalResourceSaving.value=false }
}
function resetPersonalPromptForm() {
  editingPersonalPrompt.value=null
  personalPromptForm.value={template_id:resourceTemplateFilterId.value,stage:promptResourceStage.value,name:'',content:''}
}
function resourceOwnerName(item:any) {
  return item.created_by_name || item.user_name || (item.user_id===user.value?.id ? user.value.name : members.value.find(member=>member.id===item.user_id)?.name) || '历史记录缺失'
}
function resourceCreatedAt(item:any) { return item.created_at!=null ? new Date(item.created_at).toLocaleString() : '—' }
function resourceTemplateName(item:any) { return templates.value.find(template=>template.id===item.template_id)?.name || '模板已删除' }
async function savePersonalPrompt() {
  if(personalResourceSaving.value) return
  resourceEditorError.value=''
  const {template_id, stage} = personalPromptForm.value
  const name=personalPromptForm.value.name.trim(), content=personalPromptForm.value.content.trim()
  const ownerId = resourceEditorUserId.value, session = token.value, editing = editingPersonalPrompt.value
  if(!template_id){resourceEditorError.value='请先选择产品模板';return}
  if(!ownerId || !name || !content){resourceEditorError.value=`请完整填写名称和${promptEditorLabel.value}`;return}
  try {
    personalResourceSaving.value=true
    if(editing) await api.put(`/user-template-prompts/${editing.id}`,{name,content},{headers:headers.value})
    else await api.post('/user-template-prompts',{template_id,user_id:ownerId,stage,name,content},{headers:headers.value})
    if (session !== token.value) return
    if(!editing) resourceCurrentPage.value=1
    resourceEditorType.value=null; resetPersonalPromptForm(); await loadManagedTemplateResources()
    if (session === token.value && template_id === selectedTemplateId.value) await loadTemplateResources()
  } catch(e:any) {
    if (session === token.value) resourceEditorError.value=e.response?.data?.detail || `保存${promptEditorLabel.value}失败`
  }
  finally { personalResourceSaving.value=false }
}
async function deletePersonalPrompt(item: CreativePromptPreset) {
  const label = promptResourceLabel.value, session = token.value
  if(personalResourceSaving.value || !confirm(`确定删除${label}「${item.name}」吗？`)) return
  personalResourceSaving.value=true
  try {
    await api.delete(`/user-template-prompts/${item.id}`,{headers:headers.value})
    if (session !== token.value) return
    await loadManagedTemplateResources()
    if (session === token.value && item.template_id === selectedTemplateId.value) await loadTemplateResources()
  } catch(e:any) {
    if (session === token.value) showToast(e.response?.data?.detail || `删除${label}失败`)
  }
  finally { personalResourceSaving.value=false }
}
function onCoverChange(event: Event) { const input=event.target as HTMLInputElement, file=input.files?.[0] || null; if(file && !validUploadImageFile(file)){input.value='';return} newTemplateImage.value=file; newTemplateImagePreview.value=file ? URL.createObjectURL(file) : imageUrl(editingTemplate.value?.cover_url) }
function onSizeChartChange(event: Event) { const input=event.target as HTMLInputElement, file=input.files?.[0] || null; if(file && !validUploadImageFile(file)){input.value='';return} newTemplateSizeChart.value=file; newTemplateSizeChartPreview.value=file ? URL.createObjectURL(file) : imageUrl(editingTemplate.value?.size_chart_url) }
function normalizeTemplateNameForSku() { const name=newTemplateName.value.trim().toUpperCase(); if(!/^[A-Z0-9]{1,5}$/.test(name)){templateFormTab.value='basic';showToast('模板名称同时作为 SKU 前缀，仅支持 1-5 位字母或数字');throw new Error('invalid template name')} newTemplateName.value=name }
async function presignAndUploadImage(file: File, category: string): Promise<string> {
  const sha256 = await imageSha256(file)
  const { data } = await api.post('/uploads/presign', {
    category, files: [{ content_type: file.type, content_length: file.size, sha256 }],
  }, { headers: headers.value })
  const target = data[0]
  if (target.upload_url) {
    await axios.put(target.upload_url, file, { headers: { 'Content-Type': file.type } })
  }
  return (await api.post('/uploads/complete', {
    category, upload_token: target.upload_token, file_token: target.file_token,
  }, { headers: headers.value })).data.url
}
async function uploadCover() { normalizeTemplateNameForSku(); if (!newTemplateImage.value) return undefined; return presignAndUploadImage(newTemplateImage.value, 'template') }
async function uploadSizeChart() { if (!newTemplateSizeChart.value) return undefined; return presignAndUploadImage(newTemplateSizeChart.value, 'template-size-chart') }
function validateNewTemplate() {
  const sizeOptions = newSkuSizeOptions.value.map(value => value.trim()).filter(Boolean)
  const validations = [
    { valid: /^[A-Z0-9]{1,5}$/.test(newTemplateName.value.trim().toUpperCase()), tab: 'basic' as const, message: '模板名称同时作为 SKU 前缀，仅支持 1-5 位字母或数字' },
    { valid: Boolean(newTemplateName.value.trim() && newTemplateImage.value && newTemplateDescription.value.trim() && newTemplateGroupId.value !== null), tab: 'basic' as const, message: '请完整填写模版信息，并上传模板图片和选择模板分类' },
    { valid: Boolean(newTemplateProductDescription.value.trim() && newTemplateSizeChart.value), tab: 'product' as const, message: '请完整填写商品信息，并上传尺码图' },
    { valid: sizeOptions.length > 0 && newSkuSizeOptions.value.every(value => value.trim()), tab: 'product' as const, message: '请完整填写 SKU 尺码' },
    { valid: [newPackageWeight.value, newPackageLength.value, newPackageWidth.value, newPackageHeight.value].every(value => value !== null && value > 0), tab: 'logistics' as const, message: '请完整填写物流信息' },
  ]
  const missing = validations.find(item => !item.valid)
  if (!missing) return true
  templateFormTab.value = missing.tab
  showToast(missing.message)
  return false
}
async function createTemplate() { if (!editingTemplate.value && !validateNewTemplate()) return; if (editingTemplate.value && !newTemplateName.value.trim()) { templateFormTab.value='basic'; showToast('请输入模板名称'); return } if (editingTemplate.value && [newPackageWeight.value,newPackageLength.value,newPackageWidth.value,newPackageHeight.value].some(value => value === null || value <= 0)) { templateFormTab.value='logistics'; showToast('请完整填写物流信息'); return } const ai_prompts=newTemplateAiPrompts.value.map(item=>({name:item.name.trim(),content:item.content.trim()})).filter(item=>item.name || item.content); if (ai_prompts.some(item=>!item.name || !item.content)) { templateFormTab.value='ai-prompts'; showToast('请完整填写 AI生成素材提示的名称和内容，或删除空白项'); return } try { templateSaving.value = true; const [uploadedCoverUrl, uploadedSizeChartUrl] = await Promise.all([uploadCover(), uploadSizeChart()]); const cover_url=uploadedCoverUrl ?? editingTemplate.value?.cover_url ?? null; const size_chart_url=uploadedSizeChartUrl ?? editingTemplate.value?.size_chart_url ?? null; const sizeOptions=newSkuSizeOptions.value.map(value=>value.trim()).filter(Boolean); const sku_specifications={size:{name:'尺码',options:sizeOptions}}; const payload={name:newTemplateName.value.trim(),description:newTemplateDescription.value.trim() || null,title_template:newTemplateTitleTemplate.value.trim() || null,product_description:newTemplateProductDescription.value.trim() || null,size_chart_url,group_id:newTemplateGroupId.value,cover_url,package_weight:newPackageWeight.value,package_length:newPackageLength.value,package_width:newPackageWidth.value,package_height:newPackageHeight.value,sku_specifications,ai_prompts,color_count:1,sku_count:Math.max(1,sizeOptions.length)}; if(editingTemplate.value) await api.put(`/templates/${editingTemplate.value.id}`,payload,{headers:headers.value}); else await api.post('/templates',payload,{headers:headers.value}); showTemplateDialog.value=false; await refresh() } catch (e:any) { error.value=e.response?.data?.detail || e?.message || '保存模板失败' } finally { templateSaving.value = false } }
async function deleteTemplate(template:any) { if (!confirm(`确定删除模板「${template.name}」吗？`)) return; try { await api.delete(`/templates/${template.id}`,{headers:headers.value}); if(selectedTemplateId.value===template.id) selectedTemplateId.value=templates.value.find(t=>t.id!==template.id)?.id || null; await refresh() } catch (e:any) { error.value=e.response?.data?.detail || '删除模板失败' } }
function imageUrl(url?: string) { const value=url ? aiCandidates.value[url]?.display_url || url : ''; return value.startsWith('/') ? `${api.defaults.baseURL}${value}` : value }
function taskStatusClass(status?: string) { return status === 'completed' ? 'chip-success' : status === 'failed' ? 'orange' : 'chip-accent' }
async function refreshTaskList(options: { throwOnError?: boolean } = {}) {
  try {
    taskListRefreshing.value = true
    await taskPageLoader.load(taskQueryParams())
  } catch (e: any) {
    if (options.throwOnError) throw e
    showToast(e.response?.data?.detail || (e.code === 'ECONNABORTED' ? '任务列表加载超时，请缩小筛选范围后重试' : '刷新任务列表失败'))
  }
  finally { taskListRefreshing.value = false }
  // 详情单独更新，避免列表已返回后仍被详情请求的耗时遮挡。
  if (showTaskDetailDialog.value && viewingTask.value) {
    const taskId = viewingTask.value.id
    try {
      const { data } = await api.get(`/tasks/${taskId}`, { headers: headers.value, params:taskDetailParams(), timeout:30000 })
      if (showTaskDetailDialog.value && viewingTask.value?.id === taskId) viewingTask.value = data
    } catch { /* 保留当前详情，下次打开时重新加载。 */ }
  }
}
async function copyProviderTaskId(id: string) {
  if (!id) return
  try {
    await navigator.clipboard.writeText(id)
    showToast('外部任务 ID 已复制')
  } catch {
    showToast('复制失败，请手动复制')
  }
}
async function openTaskDetail(task: any) { viewingTask.value = task; showTaskDetailDialog.value = true; taskDetailLoading.value = true; try { viewingTask.value = (await api.get(`/tasks/${task.id}`, { headers: headers.value, params:taskDetailParams() })).data } catch (e:any) { showToast(e.response?.data?.detail || '加载任务详情失败') } finally { taskDetailLoading.value = false } }
function templateCoverUrl(template?: any) { if (template?.cover_url) return imageUrl(template.cover_url); return template?.name === '白色 T恤正面' ? '/template-white-tshirt-front.png' : '/template-tshirt.svg' }
function hasTemplateCover(template?: any) { return Boolean(template?.cover_url || template?.name === '白色 T恤正面') }
function useTemplate(template:any) {
  if (selectedTemplateId.value !== template.id) {
    selectedTemplateId.value=template.id
    void loadTemplateResources(false)
  }
  page.value='pod'
}
function toggleMaterialAsset(assetId: number) { const asset=materialAssets.value.find(item=>item.id===assetId); if(!asset?.sku){showToast('历史素材没有 SKU，请重新上传或领取');return} selectedMaterialAssetIds.value = selectedMaterialAssetIds.value.includes(assetId) ? selectedMaterialAssetIds.value.filter(id => id !== assetId) : [...selectedMaterialAssetIds.value, assetId] }
function toggleAllCurrentMaterialAssets() { selectedMaterialAssetIds.value = allCurrentMaterialAssetsSelected.value ? [] : filteredMaterialAssets.value.filter(asset=>asset.sku).map(asset => asset.id) }
function materialTemplateName(asset: any) { return templates.value.find(template => template.id === asset.template_id)?.name || '未设置模板' }
function draftTemplateName(draft: any) { return templates.value.find(template => template.id === draft.template_id)?.name || '历史模板已删除' }
function onMaterialDraftTemplateChange() {
  const template = materialDraftTemplate.value
  materialDraftTitle.value = ''
  materialDraftProductDescription.value = template?.product_description || ''
  materialDraftSizeChartPreview.value = imageUrl(template?.size_chart_url)
}
async function generateMaterialDraftTitle(method:TitleMethod='prompt') {
  if (materialDraftTitleGenerating.value || !materialDraftTemplateId.value || !materialDraftAssets.value[0]) return
  const firstAsset = materialDraftAssets.value[0], fromLibrary = libraryDraftMode.value, templateId=materialDraftTemplateId.value, editRevision=materialDraftTitleManualRevision.value, generationRevision=materialDraftGenerationRevision
  try {
    materialDraftTitleGenerating.value = true
    materialDraftTitleMethod.value=method
    const { data } = await api.post(libraryDraftMode.value ? '/product-library/generate-draft-title' : `/templates/${materialDraftTemplateId.value}/generate-draft-title`, { ...(libraryDraftMode.value ? librarySource(materialDraftAssets.value[0]) : { image_url: materialDraftAssets.value[0].url }), method, ...(method==='prompt' ? {additional_requirements: materialDraftAdditionalRequirements.value.trim()} : {}), platform:materialTitlePlatform.value, ...titleMarketParams(materialDraftTitleSite.value), request_key:crypto.randomUUID() }, { headers: headers.value, timeout:360000 })
    if (generationRevision !== materialDraftGenerationRevision || !showMaterialDraftDialog.value || libraryDraftMode.value !== fromLibrary || materialDraftAssets.value[0]?.id !== firstAsset.id || materialDraftTemplateId.value!==templateId || materialDraftTitleManualRevision.value!==editRevision) return
    materialDraftTitle.value = data.title
    materialDraftTitleResult.value = data
    materialDraftTitleEdited.value = true
  } catch (e:any) {
    showToast(e.response?.data?.detail || 'AI 生成标题失败，请稍后重试')
  } finally {
    materialDraftTitleGenerating.value = false
  }
}
function openMaterialDraftDialog() { libraryDraftMode.value = false; if(!selectedMaterialTemplateId.value){showToast('请选择属于同一产品模板的素材');return} materialDraftAssets.value = [...selectedMaterialAssets.value]; draggedMaterialDraftAssetId.value = null; materialDraftTemplateId.value = selectedMaterialTemplateId.value; materialDraftTitle.value = ''; materialDraftProductDescription.value = ''; materialDraftSizeChartPreview.value = ''; onMaterialDraftTemplateChange(); showMaterialDraftDialog.value = true }
function librarySource(asset:any) { return {source_type:asset.source_type, id:asset.id} }
function openProductLibraryDraftDialog(batch = false) {
  if (productLibrarySelectionLoading.value) return
  const assets = selectableProductLibraryItems.value.filter(item => selectedProductLibraryIds.value.includes(item.id)).map(item => ({...item, url:item.image_url}))
  if (!assets.length) return
  if (assets.some(asset => !asset.url?.trim() || !asset.sku?.trim())) { showToast('所选数据缺少图片或 SKU，请修正后再创建'); return }
  const templateId = assets[0].template_id
  if (!templateId || !templates.value.some(template => template.id === templateId) || assets.some(asset => asset.template_id !== templateId)) { showToast('请先匹配同一有效产品模板，或调整选择'); return }
  if (!batch && new Set(assets.map(asset => asset.sku.trim())).size !== assets.length) { showToast('所选数据包含重复 SKU，请调整选择'); return }
  if (batch && assets.length < 5) { showToast('组合创建至少需要 5 张图片'); return }
  libraryDraftMode.value = true
  libraryDraftSelection.value = assets
  if (batch) {
    if (assets.length < materialBatchGroupSize.value) materialBatchGroupSize.value = 5
    buildMaterialBatchGroups(); draggedMaterialBatchAsset.value = null; showMaterialBatchDraftDialog.value = true
  } else {
    materialDraftAssets.value = [...assets]; draggedMaterialDraftAssetId.value = null
    materialDraftTemplateId.value = templateId; onMaterialDraftTemplateChange()
    materialDraftTitle.value = assets[0].title || ''; materialDraftTitleEdited.value = false
    showMaterialDraftDialog.value = true
  }
}
async function refreshLibraryDraftSource() {
  selectedProductLibraryIds.value = []
  if (activeProductLibraryTab.value === 'products') await loadProductLibrary()
  else if (activeProductLibraryTab.value === 'stagnant') await loadStagnantMaterials()
  else if (activeProductLibraryTab.value === 'new_images') await loadNewImages()
  else await loadProductLibraryRankings()
}
function startMaterialDraftDrag(event: DragEvent, assetId: number) {
  draggedMaterialDraftAssetId.value = assetId
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', String(assetId))
  }
}
function moveMaterialDraftAsset(assetId: number, targetId: number) {
  if (assetId === targetId) return
  const assets = [...materialDraftAssets.value]
  const from = assets.findIndex(asset => asset.id === assetId)
  const to = assets.findIndex(asset => asset.id === targetId)
  if (from < 0 || to < 0) return
  const [asset] = assets.splice(from, 1)
  assets.splice(to, 0, asset)
  materialDraftAssets.value = assets
  if (libraryDraftMode.value && !materialDraftTitleEdited.value) materialDraftTitle.value = assets[0]?.title || ''
}
function dropMaterialDraftAsset(targetId: number) {
  if (draggedMaterialDraftAssetId.value !== null) moveMaterialDraftAsset(draggedMaterialDraftAssetId.value, targetId)
  draggedMaterialDraftAssetId.value = null
}
async function createDraftFromMaterialAssets() {
  if (materialDraftSaving.value || !materialDraftAssets.value.length) return
  if (!materialDraftTemplateId.value) { showToast('请选择产品模板'); return }
  const title = materialDraftTitle.value.trim()
  if (title.length < 25 || title.length > 255) { showToast('商品标题长度须为 25-255 个字符'); return }
  try {
    materialDraftSaving.value = true
    await api.post(libraryDraftMode.value ? '/drafts/from-product-library' : '/drafts/from-material-assets', { ...(libraryDraftMode.value ? {sources:materialDraftAssets.value.map(librarySource)} : {material_asset_ids: materialDraftAssets.value.map(asset => asset.id)}), template_id: materialDraftTemplateId.value, title, title_platform:materialTitlePlatform.value, generation_id:materialDraftTitleResult.value?.generation_id, product_description: materialDraftProductDescription.value.trim() || null }, { headers: headers.value })
    selectedMaterialAssetIds.value = []
    showMaterialDraftDialog.value = false
    if (libraryDraftMode.value) await refreshLibraryDraftSource()
    await refresh()
    page.value = 'drafts'
    showToast('商品草稿已创建，请在列表中手动发布至妙手')
  } catch (e:any) {
    showToast(e.response?.data?.detail || '创建商品草稿失败，请稍后重试')
  } finally {
    materialDraftSaving.value = false
  }
}
function shuffleAssets(items: any[]) {
  const shuffled = [...items]
  for (let index = shuffled.length - 1; index > 0; index--) { const target = Math.floor(Math.random() * (index + 1)); [shuffled[index], shuffled[target]] = [shuffled[target], shuffled[index]] }
  return shuffled
}
function buildMaterialBatchGroups() {
  materialBatchTitleGenerator.reset()
  const assets = materialBatchMode.value === 'random' ? shuffleAssets(draftSelectionAssets.value) : [...draftSelectionAssets.value]
  const completeCount = Math.floor(assets.length / materialBatchGroupSize.value) * materialBatchGroupSize.value
  materialBatchGroups.value = Array.from({length: completeCount / materialBatchGroupSize.value}, (_, index) => ({ id: ++materialBatchGroupId, assets: assets.slice(index * materialBatchGroupSize.value, (index + 1) * materialBatchGroupSize.value), title: libraryDraftMode.value ? assets[index * materialBatchGroupSize.value]?.title || '' : '', titleStatus: 'idle', titleError: '', edited:false, additionalRequirements: '', showAdditionalRequirements: false, showTitleHelp: false }))
}
function openMaterialBatchDraftDialog() {
  libraryDraftMode.value = false
  if (!canCreateMaterialBatch.value) { showToast('请选择至少 5 张属于同一产品模板的素材'); return }
  buildMaterialBatchGroups(); draggedMaterialBatchAsset.value = null; showMaterialBatchDraftDialog.value = true
}
function rebuildMaterialBatchGroups() { if (materialBatchControlsLocked.value) return; materialBatchTitleGenerator.reset(); draggedMaterialBatchAsset.value = null; if (draftSelectionAssets.value.length >= materialBatchGroupSize.value) buildMaterialBatchGroups(); else materialBatchGroups.value = [] }
function startMaterialBatchDrag(event: DragEvent, groupIndex: number, assetId: number) {
  if (materialBatchControlsLocked.value) { event.preventDefault(); return }
  draggedMaterialBatchAsset.value = {groupIndex, assetId}
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', String(assetId))
  }
}
function moveMaterialBatchAsset(groupIndex: number, from: number, to: number) {
  if (materialBatchControlsLocked.value) return
  const group = materialBatchGroups.value[groupIndex]
  if (!group || from < 0 || to < 0 || from >= group.assets.length || to >= group.assets.length || from === to) return
  const assets = [...group.assets]
  const [asset] = assets.splice(from, 1)
  assets.splice(to, 0, asset)
  if (assets[0] !== group.assets[0]) { group.titleStatus = 'idle'; group.titleError = ''; group.generation_id=undefined;group.titleWarnings=[] }
  group.assets = assets
  if (libraryDraftMode.value && !group.edited) group.title = assets[0]?.title || ''
}
function dropMaterialBatchAsset(groupIndex: number, targetId: number) {
  const dragged = draggedMaterialBatchAsset.value
  draggedMaterialBatchAsset.value = null
  if (!dragged || dragged.groupIndex !== groupIndex) return
  const assets = materialBatchGroups.value[groupIndex]?.assets || []
  moveMaterialBatchAsset(groupIndex, assets.findIndex(asset => asset.id === dragged.assetId), assets.findIndex(asset => asset.id === targetId))
}
function editMaterialBatchTitle(group: MaterialBatchGroup) {
  group.edited = true
  group.manualTitle = true
  group.titleMarketStale = false
  group.titleStatus = 'idle'
  group.titleError = ''
}
async function generateMaterialBatchTitles(groups: MaterialBatchGroup[] = materialBatchGroups.value, method:TitleMethod='prompt') {
  if (materialBatchControlsLocked.value || !showMaterialBatchDraftDialog.value || !draftSelectionTemplateId.value || !groups.length) return
  draggedMaterialBatchAsset.value = null
  await materialBatchTitleGenerator.run(groups,method)
}
function generateMaterialBatchTitle(group: MaterialBatchGroup, method:TitleMethod='prompt') {
  return generateMaterialBatchTitles([group],method)
}
function stopMaterialBatchTitleGeneration() {
  materialBatchTitleGenerator.stop()
  draggedMaterialBatchAsset.value = null
}
async function createMaterialBatchDrafts() {
  if (materialBatchControlsLocked.value || !draftSelectionTemplateId.value || !materialBatchGroups.value.length) return
  if (libraryDraftMode.value && materialBatchGroups.value.some(group => new Set(group.assets.map(asset => asset.sku.trim())).size !== group.assets.length)) { showToast('同一草稿不能包含重复 SKU，请调整组合'); return }
  if (materialBatchGroups.value.some(group => group.titleMarketStale)) { showToast('站点已切换，请重新生成词库标题或手动编辑确认'); return }
  if (materialBatchGroups.value.some(group => group.title.trim().length < 25 || group.title.trim().length > 255)) { showToast('请为每个组合填写 25-255 个字符的商品标题'); return }
  try {
    materialBatchSaving.value = true
    const {data} = await api.post(libraryDraftMode.value ? '/drafts/from-product-library/batch' : '/drafts/from-material-assets/batch', { template_id: draftSelectionTemplateId.value, title_platform:materialTitlePlatform.value, groups: materialBatchGroups.value.map(group => ({...(libraryDraftMode.value ? {sources:group.assets.map(librarySource)} : {material_asset_ids:group.assets.map(asset => asset.id)}), title:group.title.trim(),generation_id:group.generation_id})) }, {headers:headers.value})
    selectedMaterialAssetIds.value = []; showMaterialBatchDraftDialog.value = false; if (libraryDraftMode.value) await refreshLibraryDraftSource(); await refresh(); page.value = 'drafts'; showToast(`已创建 ${data.total} 条商品草稿`)
  } catch (e:any) { showToast(e.response?.data?.detail || '批量创建商品草稿失败，请稍后重试') }
  finally { materialBatchSaving.value = false }
}
async function openCollectedDraft(id:number) {
  try {
    const {data}=await api.get('/drafts',{headers:headers.value,params:{draft_id:id}})
    if (!data.items.length) return showToast('关联草稿不存在或无权查看')
    page.value='drafts'
    openDraftEditDialog(data.items[0])
    await refreshDraftList()
  } catch { showToast('读取关联草稿失败') }
}
function openDraftEditDialog(draft: any) { editingDraft.value = draft; draftEditTitle.value = draft.title; draftEditProductDescription.value = draft.product_description || ''; draftEditError.value = ''; showDraftEditDialog.value = true }
// 商品图片已被 AI 生成图覆盖时，回退到轮播图记录里取来源 SKU。
function draftSkuForImage(draft: any, imageUrl: string) {
  return draft?.sku_items?.find((item: any) => item.image_url === imageUrl)?.sku
    || draft?.carousel_items?.find((item: any) => item.image_url === imageUrl)?.sku
    || '—'
}
// SKU 图＝草稿入库时的原始素材图，按 SKU 去重展示。
const draftEditSkus = computed(() => {
  const seen = new Set<string>()
  return (editingDraft.value?.sku_items || []).filter((item: any) => {
    if (!item?.sku || !item?.image_url || seen.has(item.sku)) return false
    seen.add(item.sku)
    return true
  })
})
function openImagePreview(url: string, alt: string) { previewImageUrl.value = imageUrl(url); previewImageAlt.value = alt }
function closeImagePreview() { previewImageUrl.value = '' }
function openTemplateCoverPreview(template: any) { previewImageUrl.value = templateCoverUrl(template); previewImageAlt.value = template.name }
const imageDraftSkus = computed(() => {
  const seen=new Set<string>()
  const adoptedSourceSkus=new Set((imageDraft.value?.carousel_items || [])
    .filter((item:any)=>item?.source_type==='carousel' && item?.sku)
    .map((item:any)=>item.sku))
  return (imageDraft.value?.sku_items || []).filter((item:any)=>{if(!item.sku || !item.image_url || seen.has(item.sku) || adoptedSourceSkus.has(item.sku))return false;seen.add(item.sku);return true})
})
function skuFallbackCarouselItems(draft:any) {
  const seenSkus=new Set<string>(),seenUrls=new Set<string>()
  return (draft?.sku_items || []).filter((item:any)=>{
    if(!item?.sku || !item?.image_url || seenSkus.has(item.sku) || seenUrls.has(item.image_url))return false
    seenSkus.add(item.sku);seenUrls.add(item.image_url);return true
  }).slice(0,9).map((item:any)=>({sku:item.sku,image_url:item.image_url,task_id:null,source_type:'sku'}))
}
const draftFinalImageItems = computed(() => {
  if (!imageDraft.value) return []
  if (stagedFinalImageItems.value !== null) return stagedFinalImageItems.value
  const seen = new Set<string>()
  return (imageDraft.value.carousel_items || []).filter((item:any)=>item?.image_url && !seen.has(item.image_url) && seen.add(item.image_url))
})
const draftImagePreviewUrls = computed(() => draftFinalImageItems.value.map((item:any)=>item.image_url))
const adoptedCarouselItems = computed(() => (imageDraft.value?.carousel_items || []).filter((item:any)=>item?.source_type==='carousel'))
const mainCarouselReferenceItems = computed(() => mainCarouselItems(imageDraft.value))
const mainSkuReferenceItems = computed(() => mainSkuItems(imageDraft.value))
const mainRandomReferenceItems = computed(() => mainReferenceMode.value==='random_sku' ? mainSkuReferenceItems.value : mainCarouselReferenceItems.value)
const currentGeneratedMainImage = computed(() => (imageDraft.value?.carousel_items || []).find((item:any)=>item.source_type==='main_image') || null)
function selectMainReferenceMode(mode:MainReferenceMode) { mainReferenceMode.value=mode==='random_carousel' && !mainCarouselReferenceItems.value.length ? 'random_sku' : mode }
function retainValidMainReferences() { const allowed=new Set([...mainCarouselReferenceItems.value,...mainSkuReferenceItems.value].map(item=>item.image_url));selectedMainReferences.value=selectedMainReferences.value.filter(url=>allowed.has(url)) }
function resetFinalImageOrder(){stagedFinalImageItems.value=null;draggedFinalImageUrl.value=''}
async function loadImageWorkspace(draftId:number, tasksOnly=false) {
  if(tasksOnly) imageTasksRefreshing.value=true
  else imageWorkspaceLoading.value=true
  try {
    const workspace=(await api.get(`/drafts/${draftId}/image-workspace`,{headers:headers.value})).data
    if(tasksOnly && imageDraft.value?.id===draftId){
      imageDraft.value.carousel_tasks=workspace.carousel_tasks
      imageDraft.value.main_image_tasks=workspace.main_image_tasks
    } else imageDraft.value=workspace
  } finally {
    if(tasksOnly) imageTasksRefreshing.value=false
    else imageWorkspaceLoading.value=false
  }
}
async function openImageWorkspace(draft:any, mode:ImageWorkspaceMode='full', focusMain=false) {
  imageWorkspaceMode.value=mode; showDraftImageDialog.value=true; imageDraft.value=null; selectedImageSkus.value=[]; selectedMainReferences.value=[]; mainReferenceMode.value='random_carousel'; carouselConfirmNextStage.value='main_image_pending';resetFinalImageOrder()
  const defaultImageProvider=availableAiProviders.value.find(item=>item.is_default)?.provider || availableAiProviders.value[0]?.provider || ''
  carouselParams.value={prompt:'保持服装款式、颜色和印花准确，生成自然真实、适合电商展示的商品场景图',provider:defaultImageProvider,ratio:'1:1',quality:'1K'}
  mainParams.value={prompt:'以参考图为基础生成突出商品主体的电商首图，背景简洁、光线自然，保持款式与颜色准确',provider:defaultImageProvider,ratio:'1:1',quality:'1K'}
  try {
    await loadImageWorkspace(draft.id)
    selectMainReferenceMode(mainReferenceMode.value)
    if (focusMain) {
      await nextTick()
      document.getElementById('main-image-workspace-section')?.scrollIntoView({behavior:'smooth',block:'start'})
    }
  } catch(e:any){showDraftImageDialog.value=false;showToast(e.response?.data?.detail || '加载图片制作台失败')}
}
function openCarouselImageWorkspace(draft:any) { return openImageWorkspace(draft, 'carousel') }
function openFullImageWorkspace(draft:any, focusMain=false) { return openImageWorkspace(draft, 'full', focusMain) }
function toggleImageSku(sku:string) {
  selectedImageSkus.value=selectedImageSkus.value.includes(sku) ? selectedImageSkus.value.filter(item=>item!==sku) : [...selectedImageSkus.value,sku].slice(0,9)
}
function toggleMainReference(url:string) { selectedMainReferences.value=selectedMainReferences.value.includes(url) ? selectedMainReferences.value.filter(item=>item!==url) : [...selectedMainReferences.value,url].slice(0,9) }
async function createDraftImageTasks(type:'carousel'|'main_image') {
  if(!imageDraft.value) return
  if(type==='carousel' && !selectedImageSkus.value.length){showToast('请至少选择一个 SKU');return}
  if(type==='main_image')selectMainReferenceMode(mainReferenceMode.value)
  if(type==='main_image' && mainReferenceMode.value!=='manual' && !mainRandomReferenceItems.value.length){showToast('缺少可用于制作首图的轮播图或 SKU 图');return}
  if(type==='main_image' && mainReferenceMode.value==='manual' && !selectedMainReferences.value.length){showToast('请手动选择首图参考图');return}
  const params = type==='carousel' ? carouselParams.value : mainParams.value
  if(!params.prompt.trim()){showToast(type==='carousel'?'请填写轮播图的创作要求':'请填写首图的创作要求');return}
  try {
    imageTaskCreatingType.value=type
    const mainReferenceUrls=mainReferenceMode.value==='manual' ? [...new Set(selectedMainReferences.value)] : []
    const {data}=await api.post(`/drafts/${imageDraft.value.id}/image-tasks`,{task_type:type,source_skus:type==='carousel'?selectedImageSkus.value:[],reference_mode:mainReferenceMode.value,reference_urls:type==='main_image'?mainReferenceUrls:[],provider:params.provider,ratio:params.ratio,quality:'1K',creative_requirement:params.prompt.trim()},{headers:headers.value})
    const taskKey=type==='carousel'?'carousel_tasks':'main_image_tasks'
    imageDraft.value[taskKey]=[...(data.items || []).reverse(),...(imageDraft.value[taskKey] || [])]
    if(type==='carousel'){ selectedImageSkus.value=[] }
    showToast(type==='carousel'?`已创建 ${data.total} 条轮播图任务`:'首图任务已创建')
  }catch(e:any){showToast(e.response?.data?.detail || '创建图片任务失败')}finally{imageTaskCreatingType.value=''}
}
function isWorkspaceTaskSelected(task:any,url:string) {
  if(!imageDraft.value) return false
  if(task.task_type==='main_image') return (imageDraft.value.carousel_items || []).some((item:any)=>item.task_id===task.id && originalCandidateUrl(item.image_url)===originalCandidateUrl(url))
  const sku=String(task.parameters?.source_sku || '')
  return imageDraft.value.carousel_items?.some((item:any)=>item.sku===sku && originalCandidateUrl(item.image_url)===originalCandidateUrl(url))
}
function isTaskResultSelected(task:any,url:string) {
  return showDraftImageDialog.value && imageDraft.value?.id===Number(task.parameters?.draft_id)
    ? isWorkspaceTaskSelected(task,url)
    : task.selected_result_url===url
}
function taskHasSuccessfulResult(task:any) { return ['awaiting_selection','completed'].includes(task?.status) && !!task?.result_urls?.[0] }
function stageCarouselTaskResult(task:any,url:string) {
  if(!candidateSelectable(url)) { showToast(candidateStatusText(url)); return }
  if(!imageDraft.value) return
  const sku=String(task.parameters?.source_sku || '')
  if(!sku){showToast('该任务缺少来源 SKU');return}
  const generated={sku,image_url:url,task_id:task.id,source_type:'carousel'}
  const existing=[...draftFinalImageItems.value]
  const fallbackIndex=existing.findIndex((item:any)=>item.source_type==='sku' && item.sku===sku)
  if(fallbackIndex >= 0) existing.splice(fallbackIndex,1,generated)
  else {
    if(existing.length >= 9){showToast('商品最终图片最多 9 张，请先移除一张轮播图');return}
    existing.push(generated)
  }
  resetFinalImageOrder()
  imageDraft.value.carousel_items=existing
  imageDraft.value.using_sku_fallback=false
  retainValidMainReferences()
  selectMainReferenceMode(mainReferenceMode.value)
  showToast('已暂存为轮播图，确认后保存到草稿')
}
function stageMainTaskResult(task:any,url:string,removeSku?:string) {
  if(!candidateSelectable(url)) { showToast(candidateStatusText(url)); return }
  if(!imageDraft.value) return
  const existing=draftFinalImageItems.value.filter((item:any)=>item.source_type!=='main_image')
  if(!removeSku && existing.length===9){
    pendingMainApply.value={task,url}
    mainRemoveSku.value=existing[8]?.image_url || ''
    showMainApplyDialog.value=true
    return
  }
  resetFinalImageOrder()
  const remaining=removeSku ? existing.filter((item:any)=>item.image_url!==removeSku) : existing
  imageDraft.value.carousel_items=[{sku:null,image_url:url,task_id:task.id,source_type:'main_image'},...remaining]
  imageDraft.value.using_sku_fallback=false
  showMainApplyDialog.value=false
  pendingMainApply.value=null
  showToast('已暂存为首图，确认后保存到草稿')
}
async function applyImageTaskResult(task:any,url:string,removeSku?:string) {
  const draftId=task.parameters?.draft_id
  if(!draftId) return
  if(!showDraftImageDialog.value || imageDraft.value?.id!==Number(draftId)){
    showTaskDetailDialog.value=false
    page.value='drafts'
    await openImageWorkspace({id:Number(draftId)}, task.task_type==='carousel' ? 'carousel' : 'full', task.task_type==='main_image')
    if(!imageDraft.value) return
  }
  if(task.task_type==='main_image') stageMainTaskResult(task,url,removeSku)
  else stageCarouselTaskResult(task,url)
}
function removeMainImage(){if(!imageDraft.value)return;resetFinalImageOrder();const remaining=(imageDraft.value.carousel_items || []).filter((item:any)=>item.source_type!=='main_image');imageDraft.value.carousel_items=remaining.length?remaining:skuFallbackCarouselItems(imageDraft.value);imageDraft.value.using_sku_fallback=!remaining.length}
function workspaceCarouselTasks():any[] { return (imageDraft.value?.carousel_tasks || []).filter((task:any)=>task && task.id) }
async function refreshWorkspaceTasks() { if(!imageDraft.value) return; try { await loadImageWorkspace(imageDraft.value.id,true) } catch(e:any){showToast(e.response?.data?.detail || '刷新任务失败')} }
function toggleWorkspaceCarouselTask(task:any) {
  if(!imageDraft.value) return
  const url = task?.result_urls?.[0]
  if(!taskHasSuccessfulResult(task) || !url) return
  if(isWorkspaceTaskSelected(task,url)){
    resetFinalImageOrder()
    const sourceSku=String(task.parameters?.source_sku || '')
    const remaining=(imageDraft.value.carousel_items || []).filter((item:any)=>!(item.task_id===task.id && originalCandidateUrl(item.image_url)===originalCandidateUrl(url)))
    const sourceImage=imageDraft.value.sku_items?.find((item:any)=>item.sku===sourceSku && item.image_url)
    if(sourceImage && !remaining.some((item:any)=>item.sku===sourceSku)) {
      remaining.push({sku:sourceSku,image_url:sourceImage.image_url,task_id:null,source_type:'sku'})
    }
    imageDraft.value.carousel_items=remaining.length?remaining:skuFallbackCarouselItems(imageDraft.value)
    imageDraft.value.using_sku_fallback=!remaining.length
    retainValidMainReferences()
    selectMainReferenceMode(mainReferenceMode.value)
    showToast('已取消采用该轮播图，确认后保存到草稿')
    return
  }
  stageCarouselTaskResult(task,url)
}
function workspaceMainTasks():any[] { return (imageDraft.value?.main_image_tasks || []).filter((task:any)=>task && task.id) }
function workspaceFailedTasks():any[] {
  const tasks = imageWorkspaceMode.value==='carousel' ? workspaceCarouselTasks() : workspaceCarouselTasks().concat(workspaceMainTasks())
  return tasks.filter((task:any)=>task.status==='failed' && !task.failure_ignored)
}
function toggleWorkspaceMainTask(task:any) {
  if(!imageDraft.value) return
  const url = task?.result_urls?.[0]
  if(!taskHasSuccessfulResult(task) || !url) return
  if(isWorkspaceTaskSelected(task,url)){
    removeMainImage()
    showToast('已取消采用该首图，确认后保存到草稿')
    return
  }
  stageMainTaskResult(task,url)
}
function dropFinalImage(targetUrl:string){if(!draggedFinalImageUrl.value || draggedFinalImageUrl.value===targetUrl)return;const items=[...draftFinalImageItems.value];const from=items.findIndex((item:any)=>item.image_url===draggedFinalImageUrl.value),to=items.findIndex((item:any)=>item.image_url===targetUrl);if(from<0 || to<0)return;const [moved]=items.splice(from,1);items.splice(to,0,moved);stagedFinalImageItems.value=items;draggedFinalImageUrl.value=''}
function removeFinalImage(imageUrl:string){const items=draftFinalImageItems.value.filter((item:any)=>item.image_url!==imageUrl);if(items.length===draftFinalImageItems.value.length)return;if(!items.length){showToast('请至少保留一张 SKU 图或轮播图');return}stagedFinalImageItems.value=items;draggedFinalImageUrl.value='';showToast('已从最终商品图片中移除，确认后保存到草稿')}
async function openImageWorkspaceFromTask(task:any){const draftId=task?.parameters?.draft_id;if(!draftId)return;showTaskDetailDialog.value=false;page.value='drafts';await openImageWorkspace({id:draftId},task.task_type==='carousel'?'carousel':'full',task.task_type==='main_image');if(task.task_type==='carousel' && task.parameters?.source_sku)selectedImageSkus.value=[task.parameters.source_sku];await nextTick();document.getElementById(task.task_type==='main_image'?'main-image-workspace-section':'carousel-workspace-section')?.scrollIntoView({behavior:'smooth',block:'start'})}
async function confirmDraftImages(){if(!imageDraft.value || imageConfirmSaving.value || aiPreparationRunning.value)return;if(!draftFinalImageItems.value.length){showToast('请至少保留一张 SKU 图或轮播图后再保存');return}try{imageConfirmSaving.value=true;aiReviewContext.value={kind:'workspace',draftId:imageDraft.value.id,mode:imageWorkspaceMode.value,items:JSON.parse(JSON.stringify(imageDraft.value.carousel_items || [])),nextStage:carouselConfirmNextStage.value};const isConfirmingCarousel=imageDraft.value.workflow_stage==='carousel_pending';const payload={image_items:draftFinalImageItems.value.map((item:any)=>({result_url:item.image_url,sku:item.sku || null,task_id:item.task_id || null})),...(isConfirmingCarousel?{next_stage:carouselConfirmNextStage.value}:{})};imageDraft.value=(await api.post(`/drafts/${imageDraft.value.id}/images/confirm`,payload,{headers:headers.value})).data;await refreshDraftList();showDraftImageDialog.value=false;showToast(isConfirmingCarousel?(carouselConfirmNextStage.value==='ready_to_publish'?'轮播图已确认，商品已进入待发布':'轮播图已确认，请继续首图创作'):'商品图片已保存到草稿')}catch(e:any){showToast(e.response?.data?.detail || '保存商品图片失败')}finally{imageConfirmSaving.value=false}}
async function saveDraftEdit() {
  const title = draftEditTitle.value.trim()
  if (!editingDraft.value || title.length < 25 || title.length > 255) { draftEditError.value = '商品标题长度须为 25-255 个字符'; return }
  try {
    draftEditSaving.value = true
    draftEditError.value = ''
    await api.put(`/drafts/${editingDraft.value.id}`, { title, product_description: draftEditProductDescription.value.trim() || null }, { headers: headers.value })
    showDraftEditDialog.value = false
    await refresh()
  } catch (e:any) {
    draftEditError.value = e.response?.data?.detail || '保存商品草稿失败，请稍后重试'
  } finally {
    draftEditSaving.value = false
  }
}
function openMiaoshouPublishDialog(draftsToPublish: any[]) {
  if (!draftsToPublish.length) return
  if (!miaoshouAssignableShops.value.length) { showToast('没有可分配的妙手店铺，请联系管理员同步并分配店铺权限'); return }
  miaoshouPublishDraftIds.value = draftsToPublish.map(draft => draft.id)
  miaoshouPublishShopId.value = null
  miaoshouPublishCompleted.value = 0
  miaoshouPublishFailed.value = 0
  showMiaoshouPublishDialog.value = true
}
function publishDraftToMiaoshou(draft: any) { openMiaoshouPublishDialog([draft]) }
function openBatchMiaoshouPublishDialog() {
  if (!batchMiaoshouPublishEligible.value) { showToast('仅可批量发布待发布状态的商品草稿'); return }
  openMiaoshouPublishDialog(selectedDrafts.value)
}
async function confirmMiaoshouPublish() {
  if (!miaoshouPublishShopId.value) { showToast('请先选择要分配的店铺'); return }
  try {
    miaoshouPublishing.value = true
    miaoshouPublishCompleted.value = 0
    miaoshouPublishFailed.value = 0
    for (const draftId of miaoshouPublishDraftIds.value) {
      publishingDraftId.value = draftId
      try { await api.post(`/drafts/${draftId}/claim-to-tiktok`, { shop_id: miaoshouPublishShopId.value }, { headers: headers.value }) }
      catch { miaoshouPublishFailed.value++ }
      finally { miaoshouPublishCompleted.value++ }
    }
    await refresh()
    if (!miaoshouPublishFailed.value) {
      showMiaoshouPublishDialog.value = false
      selectedDraftIds.value = []
      showToast(`已发布并分配 ${miaoshouPublishCompleted.value} 条商品到所选店铺`)
    } else showToast(`发布完成，${miaoshouPublishFailed.value} 条失败，可保留弹窗后重试`)
  } finally {
    publishingDraftId.value = null
    miaoshouPublishing.value = false
  }
}
async function openTiktokExportDialog() {
  if (!selectedDrafts.value.length) return
  const templateIds = new Set(selectedDrafts.value.map(draft => draft.template_id))
  if (templateIds.size !== 1 || templateIds.has(null)) { showToast('一次只能导出属于同一产品模板的商品草稿'); return }
  const titleGroups = new Map<string, any[]>()
  for (const draft of selectedDrafts.value) {
    const titleKey = String(draft.title || '').trim().replace(/\s+/g, ' ').toLocaleLowerCase()
    const group = titleGroups.get(titleKey) || []
    group.push(draft)
    titleGroups.set(titleKey, group)
  }
  const duplicateTitles = [...titleGroups.values()].filter(group => group.length > 1)
  if (duplicateTitles.length) {
    showToast(`同批导出的商品名称必须不同：${duplicateTitles.map(group => `#${group.map(draft => draft.id).join('、#')}`).join('；')}`)
    return
  }
  showTiktokExportDialog.value = true
  tiktokExportLoading.value = true
  tiktokExportError.value = ''
  tiktokExportCatalogId.value = tiktokExportCatalogs.value[0]?.id || null
  tiktokExportCategory.value = ''
  tiktokExportDefaultPrice.value = null
  tiktokExportDefaultQuantity.value = 999
  tiktokExportCod.value = 'Y'
  tiktokExportShippingInsurance.value = null
  tiktokExportAttributes.value = {}
  tiktokExportOptions.value = null
  tiktokExportOverrides.value = Object.fromEntries(selectedDrafts.value.map(draft => [draft.id, { price: null, quantity: null }]))
  try {
    if (!tiktokExportCatalogId.value) throw new Error('请先由管理员新增 TK 类目库')
    tiktokExportOptions.value = (await api.get('/category-export/options', { headers: headers.value, params: { category_catalog_id: tiktokExportCatalogId.value } })).data
    tiktokExportShippingInsurance.value = shippingInsuranceSelection(tiktokExportOptions.value)
  } catch (e:any) {
    tiktokExportError.value = e.response?.data?.detail || e.message || '加载 TikTok 模板选项失败'
  } finally {
    tiktokExportLoading.value = false
  }
}
async function openShopeeExportDialog() {
  if (!selectedDrafts.value.length) return
  const templateIds = new Set(selectedDrafts.value.map(draft => draft.template_id))
  if (templateIds.size !== 1 || templateIds.has(null)) { showToast('一次只能导出属于同一产品模板的商品草稿'); return }
  const titleGroups = new Map<string, any[]>()
  for (const draft of selectedDrafts.value) {
    const titleKey = String(draft.title || '').trim().replace(/\s+/g, ' ').toLocaleLowerCase()
    const group = titleGroups.get(titleKey) || []
    group.push(draft)
    titleGroups.set(titleKey, group)
  }
  const duplicateTitles = [...titleGroups.values()].filter(group => group.length > 1)
  if (duplicateTitles.length) {
    showToast(`同批导出的商品名称必须不同：${duplicateTitles.map(group => `#${group.map(draft => draft.id).join('、#')}`).join('；')}`)
    return
  }
  showShopeeExportDialog.value = true
  shopeeExportLoading.value = true
  shopeeExportError.value = ''
  shopeeExportCatalogId.value = shopeeCatalogs.value[0]?.id || null
  shopeeExportCategoryId.value = ''
  shopeeExportDefaultPrice.value = null
  shopeeExportDefaultQuantity.value = 999
  shopeeExportChannels.value = []
  shopeeExportOptions.value = null
  shopeeExportOverrides.value = Object.fromEntries(selectedDrafts.value.map(draft => [draft.id, { price: null, quantity: null }]))
  try {
    if (!shopeeExportCatalogId.value) throw new Error('请先由管理员新增 Shopee 类目库')
    shopeeExportOptions.value = (await api.get('/category-export/options', { headers: headers.value, params: { category_catalog_id: shopeeExportCatalogId.value } })).data
    shopeeExportChannels.value = shopeeExportOptions.value.shipping_channels?.[0]?.field ? [shopeeExportOptions.value.shipping_channels[0].field] : []
  } catch (e:any) {
    shopeeExportError.value = e.response?.data?.detail || e.message || '加载 Shopee 模板选项失败'
  } finally { shopeeExportLoading.value = false }
}
async function changeShopeeExportCatalog() {
  shopeeExportCategoryId.value = ''
  shopeeExportChannels.value = []
  shopeeExportOptions.value = null
  if (!shopeeExportCatalogId.value) return
  try {
    shopeeExportLoading.value = true
    shopeeExportError.value = ''
    shopeeExportOptions.value = (await api.get('/category-export/options', { headers: headers.value, params: { category_catalog_id: shopeeExportCatalogId.value } })).data
    shopeeExportChannels.value = shopeeExportOptions.value.shipping_channels?.[0]?.field ? [shopeeExportOptions.value.shipping_channels[0].field] : []
  } catch (e:any) { shopeeExportError.value = e.response?.data?.detail || '加载 Shopee 类目库失败' }
  finally { shopeeExportLoading.value = false }
}
async function exportSelectedDraftsToShopee() {
  const defaultPrice = Number(shopeeExportDefaultPrice.value)
  const defaultQuantity = Number(shopeeExportDefaultQuantity.value)
  if (!shopeeExportCatalogId.value) { shopeeExportError.value = '请选择 Shopee 类目库'; return }
  if (!shopeeExportCategoryId.value) { shopeeExportError.value = '请选择 Shopee 商品类目'; return }
  if (!Number.isFinite(defaultPrice) || defaultPrice < 0.10 || defaultPrice > 1000000000) { shopeeExportError.value = '默认售价须为 0.10–1000000000'; return }
  if (!Number.isInteger(defaultQuantity) || defaultQuantity < 0 || defaultQuantity > 10000000) { shopeeExportError.value = '默认库存须为 0–10000000 的整数'; return }
  if (!shopeeExportChannels.value.length) { shopeeExportError.value = '请至少选择一个物流渠道'; return }
  const productOverrides:any[] = []
  for (const draft of selectedDrafts.value) {
    const value:any = shopeeExportOverrides.value[draft.id] || {}
    const item:any = { draft_id: draft.id }
    if (value.price !== null && value.price !== '') {
      const price = Number(value.price)
      if (!Number.isFinite(price) || price < 0.10 || price > 1000000000) { shopeeExportError.value = `商品草稿 #${draft.id} 的售价覆盖值无效`; return }
      item.price = price
    }
    if (value.quantity !== null && value.quantity !== '') {
      const quantity = Number(value.quantity)
      if (!Number.isInteger(quantity) || quantity < 0 || quantity > 10000000) { shopeeExportError.value = `商品草稿 #${draft.id} 的库存覆盖值无效`; return }
      item.quantity = quantity
    }
    if (Object.keys(item).length > 1) productOverrides.push(item)
  }
  try {
    shopeeExportLoading.value = true
    shopeeExportError.value = ''
    const response = await api.post('/drafts/export-shopee', {
      draft_ids: selectedDraftIds.value,
      category_catalog_id: shopeeExportCatalogId.value,
      category_id: shopeeExportCategoryId.value,
      default_price: defaultPrice,
      default_quantity: defaultQuantity,
      shipping_channels: shopeeExportChannels.value,
      product_overrides: productOverrides,
    }, { headers: headers.value, responseType: 'blob' })
    const disposition = String(response.headers['content-disposition'] || '')
    const utf8Name = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
    const filename = utf8Name ? decodeURIComponent(utf8Name) : 'Shopee批量上传.xlsx'
    const url = URL.createObjectURL(response.data)
    const link = document.createElement('a')
    link.href = url; link.download = filename; document.body.appendChild(link); link.click(); link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    showShopeeExportDialog.value = false
    selectedDraftIds.value = []
    await refreshDraftList()
    showToast('Shopee 批量上传表格已生成，商品草稿已标记为已发布')
  } catch (e:any) {
    if (e.response?.data instanceof Blob) {
      try { shopeeExportError.value = JSON.parse(await e.response.data.text()).detail || '导出失败' }
      catch { shopeeExportError.value = '导出 Shopee 表格失败' }
    } else shopeeExportError.value = e.response?.data?.detail || '导出 Shopee 表格失败'
  } finally { shopeeExportLoading.value = false }
}
function tiktokExportAttributePresetsStorageKey() {
  return user.value?.id ? `haitoro_tiktok_export_attribute_presets_${TIKTOK_EXPORT_ATTRIBUTE_PRESETS_VERSION}:${user.value.id}` : ''
}
function isTiktokExportAttributePresetMap(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}
function readTiktokExportAttributePresets() {
  const storageKey = tiktokExportAttributePresetsStorageKey()
  if (!storageKey) return {} as Record<string, Record<string, Record<string, string>>>
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(storageKey) || '{}')
    if (!isTiktokExportAttributePresetMap(parsed)) return {}
    const presets: Record<string, Record<string, Record<string, string>>> = {}
    for (const [catalogId, categories] of Object.entries(parsed)) {
      if (!isTiktokExportAttributePresetMap(categories)) continue
      for (const [category, attributes] of Object.entries(categories)) {
        if (!isTiktokExportAttributePresetMap(attributes)) continue
        const validAttributes = Object.fromEntries(Object.entries(attributes).filter(([, value]) => typeof value === 'string')) as Record<string, string>
        if (Object.keys(validAttributes).length) (presets[catalogId] ||= {})[category] = validAttributes
      }
    }
    return presets
  } catch { return {} }
}
function saveTiktokExportAttributePresets() {
  const storageKey = tiktokExportAttributePresetsStorageKey()
  if (!storageKey || !tiktokExportCatalogId.value || !tiktokExportCategory.value) return
  const allowedFields = new Set(selectedTiktokCategoryAttributes.value.map((field:any) => field.field))
  const attributes = Object.fromEntries(Object.entries(tiktokExportAttributes.value).filter(([field, value]) => allowedFields.has(field) && typeof value === 'string' && value.trim()))
  const presets = readTiktokExportAttributePresets()
  const catalogKey = String(tiktokExportCatalogId.value)
  if (Object.keys(attributes).length) {
    presets[catalogKey] ||= {}
    presets[catalogKey][tiktokExportCategory.value] = attributes
  } else {
    delete presets[catalogKey]?.[tiktokExportCategory.value]
    if (presets[catalogKey] && !Object.keys(presets[catalogKey]).length) delete presets[catalogKey]
  }
  try {
    if (Object.keys(presets).length) localStorage.setItem(storageKey, JSON.stringify(presets))
    else localStorage.removeItem(storageKey)
  } catch { /* 浏览器存储不可用时不影响导出。 */ }
}
function restoreTiktokExportAttributePresets() {
  const catalogKey = tiktokExportCatalogId.value ? String(tiktokExportCatalogId.value) : ''
  const remembered = catalogKey && tiktokExportCategory.value ? readTiktokExportAttributePresets()[catalogKey]?.[tiktokExportCategory.value] : {}
  const allowedFields = new Set(selectedTiktokCategoryAttributes.value.map((field:any) => field.field))
  tiktokExportAttributes.value = Object.fromEntries(Object.entries(remembered || {}).filter(([field, value]) => allowedFields.has(field) && typeof value === 'string' && value.trim()))
}
watch(tiktokExportAttributes, saveTiktokExportAttributePresets, { deep: true })
function changeTiktokExportCategory() { restoreTiktokExportAttributePresets() }
async function changeTiktokExportCatalog() {
  tiktokExportShippingInsurance.value = null
  tiktokExportCategory.value = ''
  tiktokExportAttributes.value = {}
  tiktokExportOptions.value = null
  if (!tiktokExportCatalogId.value) return
  try {
    tiktokExportLoading.value = true
    tiktokExportError.value = ''
    tiktokExportOptions.value = (await api.get('/category-export/options', { headers: headers.value, params: { category_catalog_id: tiktokExportCatalogId.value } })).data
    tiktokExportShippingInsurance.value = shippingInsuranceSelection(tiktokExportOptions.value)
  } catch (e:any) { tiktokExportError.value = e.response?.data?.detail || '加载 TK 类目库失败' }
  finally { tiktokExportLoading.value = false }
}
function hasTiktokAttributeValue(value: string) { return Boolean(value?.trim()) }
function tiktokAttributeMode(field:any) {
  const mode = ['single', 'multiple'].includes(field.input_mode) ? 'select' : field.input_mode || (!field.options?.length ? 'text' : field.allow_custom ? 'select_or_text' : 'select')
  return ({ text: '手动填写', select: '选择', select_or_text: '选择或手动填写' } as Record<string,string>)[mode] || '手动填写'
}
function tiktokAttributePlaceholder(field:any) {
  if (field.input_type === 'url') return '请输入 http:// 或 https:// 开头的 URL'
  const mode = ['single', 'multiple'].includes(field.input_mode) ? 'select' : field.input_mode || (!field.options?.length ? 'text' : field.allow_custom ? 'select_or_text' : 'select')
  if (mode === 'select') return '输入模板支持的属性值；'
  if (mode === 'select_or_text') return '输入支持的属性值，或手动填写其他值'
  return '请输入属性值'
}
async function exportSelectedDrafts() {
  const insuranceError = shippingInsuranceError(tiktokExportShippingInsurance.value, tiktokExportOptions.value)
  if (insuranceError) { tiktokExportError.value = insuranceError; return }
  const defaultPrice = Number(tiktokExportDefaultPrice.value)
  const defaultQuantity = Number(tiktokExportDefaultQuantity.value)
  if (!tiktokExportCatalogId.value) { tiktokExportError.value = '请选择 TK 类目库'; return }
  if (!tiktokExportCategory.value) { tiktokExportError.value = '请选择 TikTok 商品类目'; return }
  if (!Number.isFinite(defaultPrice) || defaultPrice < 0.01 || defaultPrice > 999999) { tiktokExportError.value = '默认售价须为 0.01–999999'; return }
  if (!Number.isInteger(defaultQuantity) || defaultQuantity < 0 || defaultQuantity > 999999) { tiktokExportError.value = '默认库存须为 0–999999 的整数'; return }
  const productOverrides:any[] = []
  for (const draft of selectedDrafts.value) {
    const value:any = tiktokExportOverrides.value[draft.id] || {}
    const item:any = { draft_id: draft.id }
    if (value.price !== null && value.price !== '') {
      const price = Number(value.price)
      if (!Number.isFinite(price) || price < 0.01 || price > 999999) { tiktokExportError.value = `商品草稿 #${draft.id} 的售价覆盖值无效`; return }
      item.price = price
    }
    if (value.quantity !== null && value.quantity !== '') {
      const quantity = Number(value.quantity)
      if (!Number.isInteger(quantity) || quantity < 0 || quantity > 999999) { tiktokExportError.value = `商品草稿 #${draft.id} 的库存覆盖值无效`; return }
      item.quantity = quantity
    }
    if (Object.keys(item).length > 1) productOverrides.push(item)
  }
  try {
    tiktokExportLoading.value = true
    tiktokExportError.value = ''
    const response = await api.post('/drafts/export-tiktok', {
      draft_ids: selectedDraftIds.value,
      category_catalog_id: tiktokExportCatalogId.value,
      category: tiktokExportCategory.value,
      default_price: defaultPrice,
      default_quantity: defaultQuantity,
      cod: tiktokExportCod.value,
      shipping_insurance: tiktokExportShippingInsurance.value,
      attributes: Object.fromEntries(Object.entries(tiktokExportAttributes.value).filter(([, value]) => hasTiktokAttributeValue(value))),
      product_overrides: productOverrides,
    }, { headers: headers.value, responseType: 'blob' })
    const disposition = String(response.headers['content-disposition'] || '')
    const utf8Name = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
    const filename = utf8Name ? decodeURIComponent(utf8Name) : 'TikTok批量上传.xlsx'
    const url = URL.createObjectURL(response.data)
    const link = document.createElement('a')
    link.href = url; link.download = filename; document.body.appendChild(link); link.click(); link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    showTiktokExportDialog.value = false
    selectedDraftIds.value = []
    await refreshDraftList()
    showToast('TikTok 批量上传表格已生成，商品草稿已标记为已发布')
  } catch (e:any) {
    if (e.response?.data instanceof Blob) {
      try { tiktokExportError.value = JSON.parse(await e.response.data.text()).detail || '导出失败' }
      catch { tiktokExportError.value = '导出 TikTok 表格失败' }
    } else tiktokExportError.value = e.response?.data?.detail || '导出 TikTok 表格失败'
  } finally {
    tiktokExportLoading.value = false
  }
}
async function refreshTiktokCatalogList() {
  if (tiktokCatalogListRefreshing.value) return
  try {
    tiktokCatalogListRefreshing.value = true; tiktokCatalogError.value = ''
    tiktokCatalogs.value = (await api.get('/category-catalogs', { headers: headers.value })).data
  } catch(e:any) { tiktokCatalogError.value = e.response?.data?.detail || '刷新类目列表失败' }
  finally { tiktokCatalogListRefreshing.value = false }
}
function openTiktokCatalogCreateDialog() {
  tiktokCatalogName.value = ''
  tiktokCatalogSite.value = tiktokCatalogSiteFilter.value || 'MY'
  tiktokCatalogFile.value = null
  tiktokCatalogError.value = ''
  showTiktokCatalogDialog.value = true
}
function onTiktokCatalogFileChange(event: Event) {
  tiktokCatalogFile.value = (event.target as HTMLInputElement).files?.[0] || null
}
async function createTiktokCatalog() {
  const name = tiktokCatalogName.value.trim()
  if (!name || !tiktokCatalogFile.value) { tiktokCatalogError.value = '请填写类目库名称并选择平台 XLSX 模板'; return }
  const form = new FormData()
  form.append('name', name)
  form.append('template_type', tiktokCatalogTypeTab.value)
  form.append('site', tiktokCatalogSite.value)
  form.append('file', tiktokCatalogFile.value)
  try {
    tiktokCatalogLoading.value = true; tiktokCatalogError.value = ''
    await api.post('/category-catalogs', form, { headers: headers.value })
    showTiktokCatalogDialog.value = false
    tiktokCatalogs.value = (await api.get('/category-catalogs', { headers: headers.value })).data
    showToast('类目库已导入')
  } catch (e:any) { tiktokCatalogError.value = e.response?.data?.detail || '导入类目库失败' }
  finally { tiktokCatalogLoading.value = false }
}
async function changeTiktokCatalogSite(catalog:any, event:Event) {
  const select = event.target as HTMLSelectElement
  const site = select.value
  select.value = catalog.site
  try {
    tiktokCatalogLoading.value = true; tiktokCatalogError.value = ''
    const { data } = await api.patch(`/category-catalogs/${catalog.id}`, { site }, { headers: headers.value })
    Object.assign(catalog, data)
    tiktokExportOptions.value = null
    showToast('类目库站点已更新')
  } catch (e:any) { tiktokCatalogError.value = e.response?.data?.detail || '修改类目库站点失败' }
  finally { tiktokCatalogLoading.value = false }
}
async function openTiktokCatalogDetail(catalog:any) {
  try {
    tiktokCatalogLoading.value = true; tiktokCatalogError.value = ''
    const { data } = await api.get('/category-export/options', { headers: headers.value, params: { category_catalog_id: catalog.id } })
    managingTiktokCatalog.value = catalog
    managingTiktokCatalogOptions.value = data
    managingTiktokCategory.value = data.categories?.[0]?.name || ''
    showTiktokCatalogDetailDialog.value = true
  } catch (e:any) { tiktokCatalogError.value = e.response?.data?.detail || '读取 TK 类目库失败' }
  finally { tiktokCatalogLoading.value = false }
}
async function setTiktokAttributeInputMode(field:any, inputMode:string) {
  if (!managingTiktokCatalog.value) return
  try {
    tiktokCatalogLoading.value = true; tiktokCatalogError.value = ''
    const { data } = await api.patch(`/category-catalogs/${managingTiktokCatalog.value.id}`, {
      attribute_input_modes: [{ category: managingTiktokCategory.value, field: field.field, input_mode: inputMode }],
    }, { headers: headers.value })
    managingTiktokCatalogOptions.value = data.options || managingTiktokCatalogOptions.value
    tiktokExportOptions.value = null
    showToast(`${field.label} 已设置为${tiktokAttributeMode({...field, input_mode: inputMode})}`)
  } catch (e:any) { tiktokCatalogError.value = e.response?.data?.detail || '保存属性选择方式失败' }
  finally { tiktokCatalogLoading.value = false }
}
function onTiktokInputModeChange(field:any, event:Event) {
  setTiktokAttributeInputMode(field, (event.target as HTMLSelectElement).value)
}
async function deleteTiktokCatalog(catalog:any) {
  if (!confirm(`确定删除类目库“${catalog.name}”吗？`)) return
  try {
    tiktokCatalogLoading.value = true; tiktokCatalogError.value = ''
    await api.delete(`/category-catalogs/${catalog.id}`, { headers: headers.value })
    tiktokCatalogs.value = tiktokCatalogs.value.filter(item => item.id !== catalog.id)
    showToast('类目库已删除')
  } catch (e:any) { tiktokCatalogError.value = e.response?.data?.detail || '删除类目库失败' }
  finally { tiktokCatalogLoading.value = false }
}
function toggleTaskSelection(taskId: number) { selectedTaskIds.value = selectedTaskIds.value.includes(taskId) ? selectedTaskIds.value.filter(id => id !== taskId) : [...selectedTaskIds.value, taskId] }
function taskCanBeSelected(task:any) { return task.can_manage && task.status==='failed' || activeTaskType.value==='sku_image' && Boolean(task.adopted_images?.length || task.can_review && task.result_count || task.can_manage && ['awaiting_selection','completed'].includes(task.status) && task.result_count) }
function toggleAllSelectableTasks() { selectedTaskIds.value = allSelectableTasksSelected.value ? [] : selectablePagedTasks.value.map(task => task.id) }
async function openBatchClaimDialog(taskIds:number[]=selectedClaimableTaskIds.value) {
  if (!taskIds.length) { showToast('请至少选择一个可审核任务'); return }
  showBatchClaimDialog.value = true; batchClaimLoading.value = true; batchClaimItems.value = []; batchClaimInfringement.value = {}; selectedBatchClaimImages.value = new Set(); batchClaimCompleted.value = 0; batchClaimTotal.value = 0; batchClaimFailed.value = 0
  try {
    const details = await loadTaskDetails(taskIds)
    batchClaimItems.value = details.flatMap(task => (task.result_urls || []).map((url: string) => ({ taskId: task.id, taskLabel: `任务 #${task.id}`, url })))
    selectedBatchClaimImages.value = new Set(batchClaimItems.value.filter(item=>candidateSelectable(item.url)).map(item => batchClaimImageKey(item.taskId, item.url)))
    if (!batchClaimItems.value.length) showToast('所选任务没有可审核图片')
  } catch (e:any) { showBatchClaimDialog.value = false; showToast(e.response?.data?.detail || '加载批量审核内容失败') }
  finally { batchClaimLoading.value = false }
}
async function confirmBatchClaim() {
  if (batchClaimLoading.value || batchClaiming.value || aiPreparationRunning.value) return
  const groups=groupedBatchClaimItems.value.map(group=>({...group,urls:group.urls.filter(url=>selectedBatchClaimImages.value.has(batchClaimImageKey(group.taskId,url)))}))
  aiReviewContext.value={kind:'claim',taskIds:groups.map(group=>group.taskId),selected:[...selectedBatchClaimImages.value],infringement:{...batchClaimInfringement.value}}
  batchClaiming.value=true
  try {
    await prepareImageUrls(groups.flatMap(group=>group.urls))
    const requestHeaders={...headers.value}
    const items=groups.flatMap(group=>(group.urls.length ? group.urls : [null]).map(url=>{ const isInfringing=url ? Boolean(batchClaimInfringement.value[batchClaimImageKey(group.taskId,url)]) : false; return transferItem(`任务 #${group.taskId}${url ? '' : '（不采用图片）'}`,async(force,requestKey)=>{
      const {data}=await api.post(`/tasks/${group.taskId}/claim-materials`,{
        result_urls:url ? [url] : [],force_create:force,request_key:requestKey,is_infringing:isInfringing,
      },{headers:requestHeaders})
      return data.items[0] || {outcome:'created'}
    },url ? imageUrl(url) : undefined) }))
    showBatchClaimDialog.value=false
    selectedTaskIds.value=[]
    clearImagePreparation()
    openMaterialTransfers(items)
  } catch(e:any) { if(!preparationMessage(e).includes('停止等待')) showToast(preparationMessage(e)) }
  finally { batchClaiming.value=false }
}
function imageTaskRetryLabel(task: any) {
  return task.image_retry === 'regenerate' ? '重新作图' : '重试'
}
function printFitStageLabel(stage: string) {
  return stage === 'fit' ? '第一段 · 印花贴合' : stage === 'final' ? '第二段 · 效果图' : ''
}
async function postTaskRetry(task: any) {
  const regenerate = task.image_retry === 'regenerate'
  if (regenerate && !confirm('原图已无法使用，重新作图会消耗 Grsai 额度。确认继续？')) return false
  await api.post(`/tasks/${task.id}/retry`, {}, { headers: headers.value, params: { regenerate } })
  return true
}
async function retryTaskResult(task: any) {
  try {
    retryingTaskId.value = task.id
    if (!await postTaskRetry(task)) return
    await refreshTaskList()
    showToast('失败任务已重新入队')
  } catch (e: any) { showToast(e.response?.data?.detail || '重试任务失败') }
  finally { retryingTaskId.value = null }
}
const taskBatchRetrier = createTaskBatchRetrier({
  submit: async (taskIds, regenerate) => (await api.post('/tasks/batch-retry', { task_ids: taskIds, regenerate }, { headers: headers.value })).data,
  onSucceeded: taskIds => {
    const succeededIds = new Set(taskIds)
    selectedTaskIds.value = selectedTaskIds.value.filter(id => !succeededIds.has(id))
  },
  refresh: () => refreshTaskList({ throwOnError: true }),
  onMessage: showToast,
  onRunningChange: running => { batchRetryingTasks.value = running },
})
async function retrySelectedTasks() {
  if (taskListRefreshing.value || batchRetryingTasks.value) return
  const regenerateCount = retryablePagedTasks.value.filter(task => selectedRetryTaskIds.value.includes(task.id) && task.image_retry === 'regenerate').length
  if (regenerateCount && !confirm(`${regenerateCount} 个任务的原图已无法使用，重新作图会消耗 Grsai 额度。确认批量重试？`)) return
  await taskBatchRetrier.run(selectedRetryTaskIds.value, regenerateCount > 0)
}
async function retryWorkspaceTask(task: any) {
  try {
    retryingWorkspaceTaskId.value = task.id
    if (!await postTaskRetry(task)) return
    await refreshWorkspaceTasks()
    showToast('失败任务已重新入队')
  } catch (e: any) { showToast(e.response?.data?.detail || '重试任务失败') }
  finally { retryingWorkspaceTaskId.value = null }
}
async function ignoreWorkspaceTaskFailure(task:any) {
  if (!imageDraft.value) return
  try {
    await api.post(`/drafts/${imageDraft.value.id}/image-tasks/${task.id}/ignore-failure`, {}, {headers:headers.value})
    await refreshWorkspaceTasks(); await refreshDraftList()
    showToast('已忽略失败任务，可继续当前制作阶段')
  } catch (e:any) { showToast(e.response?.data?.detail || '忽略失败任务失败') }
}
async function downloadMaterialImportTemplate() {
  try {
    materialTemplateDownloading.value = true
    const { data } = await api.get('/material-assets/import-template', {headers:headers.value, responseType:'blob'})
    const url = URL.createObjectURL(data), link = document.createElement('a')
    link.href = url; link.download = '素材库导入模版.xlsx'
    document.body.appendChild(link); link.click(); link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch { showToast('下载素材导入模版失败') }
  finally { materialTemplateDownloading.value = false }
}
async function previewMaterialImport(event:Event) {
  const input = event.target as HTMLInputElement, file = input.files?.[0]
  input.value = ''
  if (!file || materialImportPreviewing.value || materialImportSaving.value) return
  if (!file.name.toLowerCase().endsWith('.xlsx')) { showToast('请上传 .xlsx 格式的素材表格'); return }
  if (file.size > 20 * 1024 * 1024) { showToast('Excel 文件不能超过 20MB'); return }
  try {
    materialImportPreviewing.value = true
    const form = new FormData(); form.append('file', file)
    const { data } = await api.post('/material-assets/import-preview', form, {headers:headers.value})
    materialImportItems.value = data.items.map((item:{url:string; exists:boolean}) => ({...item, selected:!item.exists, is_infringing:false, style_id:null}))
    materialImportTemplateId.value = null
    materialImportError.value = ''
    showMaterialImportDialog.value = true
  } catch(e:any) { showToast(e.response?.data?.detail || '解析素材表格失败') }
  finally { materialImportPreviewing.value = false }
}
const materialTransferItems = ref<MaterialTransferItem[]>([]), showMaterialTransferResults = ref(false)
function openMaterialTransfers(items: MaterialTransferItem[]) {
  materialTransferItems.value = items
  showMaterialTransferResults.value = true
}
async function refreshAfterMaterialTransfer() {
  try { await Promise.all([refreshMaterialList(), refreshTaskList(), loadMaterialStyles()]) }
  catch { showToast('处理结果已保存，列表刷新失败，请刷新页面') }
}
async function confirmMaterialImport() {
  if (!materialImportTemplateId.value) { materialImportError.value = '请选择产品模板'; return }
  const selected = materialImportItems.value.filter(item=>item.selected).map(item=>({...item}))
  if (!selected.length) { materialImportError.value = '请至少选择一张素材'; return }
  const templateId = materialImportTemplateId.value, requestHeaders = {...headers.value}
  const items = selected.map(source => {
    let fileToken: string | undefined
    return transferItem(source.url, async (force, requestKey) => {
      const {data} = await api.post('/material-assets/import-confirm', {
        is_infringing:source.is_infringing, style_id:source.style_id, template_id:templateId, urls:fileToken ? [] : [source.url], file_token:fileToken,
        force_create:force || source.exists, request_key:requestKey,
      }, {headers:requestHeaders})
      const result = data.items[0]
      if (result.file_token) fileToken = result.file_token
      if (result.outcome==='error' && /过期/.test(result.error || '')) fileToken=undefined
      return result
    }, source.url)
  })
  showMaterialImportDialog.value = false
  openMaterialTransfers(items)
}
function chooseMaterialUploadFiles(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  if (files.length > MATERIAL_UPLOAD_MAX_FILES) { showToast(`单次最多上传 ${MATERIAL_UPLOAD_MAX_FILES} 张图片`); return }
  if (files.some(file => !ALLOWED_IMAGE_TYPES.includes(file.type) || !file.size || file.size > MAX_IMAGE_BYTES)) { showToast('仅支持 JPG、PNG、WebP，且单张不能超过 3MB'); return }
  clearMaterialUploadPreviews()
  pendingMaterialUploadFiles.value = files.map(file=>({file, preview:URL.createObjectURL(file), selected:true, is_infringing:false, style_id:null}))
  materialUploadError.value = ''
  materialUploadTemplateId.value = null
  showMaterialUploadDialog.value = true
}
async function uploadMaterialAssets() {
  const files = pendingMaterialUploadFiles.value.filter(item=>item.selected).map(item=>({...item})), templateId = materialUploadTemplateId.value
  if (!files.length || !templateId) { materialUploadError.value='请选择产品模板和至少一张图片'; return }
  const requestHeaders = {...headers.value}
  const prepared = new Map<string, Promise<any>>()
  const items = files.map(({file,is_infringing,style_id}) => {
    let target: any, fileHash: string | undefined
    return transferItem(file.name, async (force, requestKey) => {
      if (!target) {
        const sha256 = fileHash || await imageSha256(file)
        fileHash=sha256
        if (!prepared.has(sha256)) {
          const promise = (async () => {
            const { data } = await api.post('/material-assets/presign', {
              template_id:templateId, files:[{content_type:file.type,content_length:file.size,sha256}],
            }, {headers:requestHeaders})
            const signed = data[0]
            if (signed.upload_url) {
              let lastError: unknown
              for (let attempt=0; attempt<=IMAGE_UPLOAD_RETRY; attempt++) {
                try { await axios.put(signed.upload_url,file,{headers:{'Content-Type':file.type}}); lastError=undefined; break }
                catch (error) { lastError=error }
              }
              if (lastError) throw lastError
            }
            return signed
          })()
          prepared.set(sha256,promise)
          void promise.catch(()=>prepared.delete(sha256))
        }
        target = await prepared.get(sha256)
      }
      const {data} = await api.post('/material-assets/commit', {
        template_id:templateId, items:[{upload_token:target.upload_token,file_token:target.file_token,
          name:file.name,request_key:requestKey,force_create:force,is_infringing,style_id}],
      }, {headers:requestHeaders})
      const result = data.items[0]
      if (result.file_token) { target.file_token=result.file_token; target.upload_token=undefined }
      if (result.outcome==='error' && /过期/.test(result.error || '')) { target=undefined; if(fileHash) prepared.delete(fileHash) }
      return result
    })
  })
  showMaterialUploadDialog.value=false
  pendingMaterialUploadFiles.value=[]
  openMaterialTransfers(items)
}
async function deleteSelectedMaterialAssets() {
  const assetIds = [...selectedMaterialAssetIds.value]
  if (!assetIds.length || !confirm(`确定从素材库删除选中的 ${assetIds.length} 张图片吗？`)) return
  try {
    await Promise.all(assetIds.map(assetId => api.delete(`/material-assets/${assetId}`, { headers: headers.value })))
    await refreshMaterialList()
    showToast(`已删除 ${assetIds.length} 张素材`)
  } catch (e: any) {
    await refreshMaterialList()
    showToast(e.response?.data?.detail || '删除素材失败，请稍后重试')
  }
}
async function refreshMemberList() {
  if (memberListRefreshing.value) return
  try {
    memberListRefreshing.value = true
    const [memberResponse, groupResponse, designResponse] = await Promise.all([api.get('/members', { headers: headers.value }), api.get('/operator-groups', { headers: headers.value }), api.get('/design-groups', { headers: headers.value }), loadMemberMatrixGrants()])
    members.value = memberResponse.data
    await loadGrsaiStorage()
    operatorGroups.value = groupResponse.data
    designGroups.value = designResponse.data
  } catch(e:any) { showToast(e.response?.data?.detail || '刷新成员列表失败') }
  finally { memberListRefreshing.value = false }
}
function operatorGroupName(groupId:number | null) { return operatorGroups.value.find(group => group.id === groupId)?.name || '未分组' }
function operatorGroupMembers(groupId:number) { return members.value.filter(member => member.group_id === groupId) }
function memberRoleLabel(member:any) { return ({company_admin:'公司管理员',team_leader:'运营组长',member:'普通运营',designer:'普通美工',design_leader:'美工组长',supply_user:'货盘用户'} as Record<string,string>)[member?.role] || '成员' }
function openOperatorGroupDialog(group?:any) { editingOperatorGroup.value=group || null; operatorGroupForm.value={name:group?.name || '',leader_user_id:null}; operatorGroupError.value=''; showOperatorGroupDialog.value=true }
async function saveOperatorGroup() {
  const name=operatorGroupForm.value.name.trim()
  if (!name) { operatorGroupError.value='请输入组名'; return }
  if (!editingOperatorGroup.value && !operatorGroupForm.value.leader_user_id) { operatorGroupError.value='请选择组长'; return }
  try {
    operatorGroupSaving.value=true; operatorGroupError.value=''
    if (editingOperatorGroup.value) await api.patch(`/operator-groups/${editingOperatorGroup.value.id}`,{name},{headers:headers.value})
    else await api.post('/operator-groups',{name,leader_user_id:operatorGroupForm.value.leader_user_id},{headers:headers.value})
    showOperatorGroupDialog.value=false; await refreshMemberList(); showToast('运营组已保存')
  } catch(e:any) { operatorGroupError.value=e.response?.data?.detail || '保存运营组失败' }
  finally { operatorGroupSaving.value=false }
}
async function deleteOperatorGroup(group:any) {
  const affected=operatorGroupMembers(group.id)
  const otherCount=affected.filter(member => member.id !== group.leader_user_id).length
  if (!confirm(`确定删除“${group.name}”吗？该组组长和 ${otherCount} 位组员（共 ${affected.length} 人）都将恢复为未分组普通运营。`)) return
  try { await api.delete(`/operator-groups/${group.id}`,{headers:headers.value}); await refreshMemberList(); showToast('运营组已删除') }
  catch(e:any) { showToast(e.response?.data?.detail || '删除运营组失败') }
}
function openMemberDialog(member?: any) { editingMember.value=member || null; memberForm.value={name:member?.name || '',user_code:member?.user_code || '',email:member?.email || '',password:'',is_active:member?.is_active ?? true,role:member?.role || 'member',group_id:member?.group_id ?? null,design_group_id:member?.design_group_id ?? null}; memberFormError.value=''; showMemberDialog.value=true }
function openMyAccountDialog() { if (!canEditMyAccount.value) return; myName.value=user.value?.name || ''; myUserCode.value=user.value?.user_code || ''; showMyAccountDialog.value=true }
async function saveMyUserCode() { if (!canEditMyAccount.value) return; const name=myName.value.trim(), userCode=myUserCode.value.trim(); if (!name) { showToast('请输入管理员名称'); return } if (userCode && [...userCode].length !== 2) { showToast('用户代码必须恰好为两个字符'); return } try { myAccountSaving.value=true; const {data}=await api.patch('/me',{name,user_code:userCode || null},{headers:headers.value}); user.value=data; showMyAccountDialog.value=false; showToast('账户设置已保存') } catch(e:any) { showToast(e.response?.data?.detail || '保存账户设置失败') } finally { myAccountSaving.value=false } }
async function saveMember() {
  const name=memberForm.value.name.trim(), userCode=memberForm.value.user_code.trim(), email=memberForm.value.email.trim()
  memberFormError.value=''
  const invalid=(message:string)=>{ memberFormError.value=message; showToast(message) }
  if (!name) { invalid('请输入姓名'); return }
  if (!userCode) { invalid('请输入用户代码'); return }
  if ([...userCode].length !== 2) { invalid('用户代码必须恰好为两个字符'); return }
  if (!email) { invalid('请输入邮箱'); return }
  if (!memberForm.value.password && !editingMember.value) { invalid('请设置登录密码'); return }
  if (memberForm.value.password && memberForm.value.password.length < 8) { invalid('登录密码至少 8 个字符'); return }
  if (memberForm.value.role === 'design_leader' && !memberForm.value.design_group_id) { invalid('请选择组长所属美工组'); return }
  if (memberForm.value.role === 'team_leader' && !memberForm.value.group_id) { invalid('请选择组长所属运营组'); return }
  try { memberSaving.value=true; error.value=''; const payload:any={name,user_code:userCode,email,role:memberForm.value.role,group_id:memberIsDesigner(memberForm.value) ? null : memberForm.value.group_id,design_group_id:memberIsDesigner(memberForm.value) ? memberForm.value.design_group_id : null}; if(memberForm.value.password) payload.password=memberForm.value.password; if(editingMember.value) await api.put(`/members/${editingMember.value.id}`,payload,{headers:headers.value}); else await api.post('/members',payload,{headers:headers.value}); showMemberDialog.value=false; await refresh(); showToast('成员已保存') } catch(e:any) { const message=e.response?.data?.detail || '保存成员失败'; memberFormError.value=message; error.value=message; showToast(message) } finally { memberSaving.value=false } }
async function toggleMember(member:any) { try { await api.put(`/members/${member.id}`,{is_active:!member.is_active},{headers:headers.value}); await refresh() } catch(e:any) { error.value=e.response?.data?.detail || '更新成员状态失败' } }
async function loadMemberMatrixGrants() {
  try {
    const {data}=await api.get('/hub-v5/admin/members',{headers:headers.value})
    memberMatrixGrants.value=Object.fromEntries(data.items.map((item:any)=>[item.id,{enabled:item.enabled,view_scope:item.view_scope,revision:item.revision}]))
  } catch(e:any) {
    memberMatrixGrants.value={}
    showToast(e.response?.data?.detail || '读取矩阵权限失败，请刷新成员列表重试')
  }
}
async function toggleMemberMatrixGrant(member:any) {
  const grant=memberMatrixGrants.value[member.id]
  if(memberMatrixGrantSaving.value || !grant || !['member','team_leader'].includes(member.role))return
  const enabled=!grant.enabled
  try {
    memberMatrixGrantSaving.value=true
    const {data}=await api.put(`/hub-v5/admin/members/${member.id}`,{enabled,view_scope:grant.view_scope,expected_revision:grant.revision},{headers:headers.value})
    memberMatrixGrants.value[member.id]={enabled:data.enabled,view_scope:data.view_scope,revision:data.revision}
    showToast(enabled?'已授予使用矩阵权限':'已撤销使用矩阵权限')
  } catch(e:any) {
    if(e.response?.status===409)await loadMemberMatrixGrants()
    showToast(e.response?.data?.detail || '更新矩阵权限失败')
  } finally {memberMatrixGrantSaving.value=false}
}
async function toggleMemberSupplyGrant(member:any) {
  if (memberSupplyGrantSaving.value || !['member', 'team_leader'].includes(member.role)) return
  const enabled = !member.supply_admin
  try {
    memberSupplyGrantSaving.value = true
    const { data } = await api.post(`/supply/grants/${member.id}`, { enabled }, { headers: headers.value })
    member.supply_admin = data.supply_admin
    showToast(enabled ? '已授予货盘管理权限' : '已撤销货盘管理权限')
  } catch(e:any) { showToast(e.response?.data?.detail || '更新货盘管理权限失败') }
  finally { memberSupplyGrantSaving.value = false }
}
async function toggleMemberCreativeGrant(member:any) {
  if (memberCreativeGrantSaving.value || !creativeEmployeeRoles.includes(member.role)) return
  const enabled = !member.creative_admin
  try {
    memberCreativeGrantSaving.value = true
    const { data } = await api.post(`/creative-materials/grants/${member.id}`, { enabled }, { headers: headers.value })
    member.creative_admin = data.creative_admin
    showToast(enabled ? '已授予创作管理权限' : '已撤销创作管理权限')
  } catch (e:any) { showToast(e.response?.data?.detail || '更新创作管理权限失败') }
  finally { memberCreativeGrantSaving.value = false }
}
async function toggleMemberTitleGrant(member:any) {
  if (memberTitleGrantSaving.value || !['member', 'team_leader'].includes(member.role)) return
  const enabled = !member.title_library_admin
  try {
    memberTitleGrantSaving.value = true
    const { data } = await api.post(`/title-library/grants/${member.id}`, { enabled }, { headers: headers.value })
    member.title_library_admin = data.title_library_admin
    showToast(enabled ? '已授予标题词库管理权限' : '已撤销标题词库管理权限')
  } catch(e:any) { showToast(e.response?.data?.detail || '更新标题词库管理权限失败') }
  finally { memberTitleGrantSaving.value = false }
}

async function loadMiaoshouShops() { try { shopLoading.value=true; shopError.value=''; await api.post('/miaoshou/shops',{}, {headers:headers.value}); await refresh(); return true } catch(e:any) { shopError.value=e.response?.data?.detail || '获取妙手店铺失败'; return false } finally { shopLoading.value=false } }
function openMiaoshouDialog() { miaoshouForm.value={app_id:'',app_secret:''}; shopError.value=''; showMiaoshouDialog.value=true }
async function saveMiaoshouAccount() {
  const appId=miaoshouForm.value.app_id.trim(), appSecret=miaoshouForm.value.app_secret.trim()
  if (!appId || !appSecret) { showToast('请输入 App ID 和 App Secret'); return }
  try {
    miaoshouSaving.value=true; shopError.value=''
    await api.put('/miaoshou/account',{app_id:appId,app_secret:appSecret},{headers:headers.value})
    if (company.value) company.value.miaoshou_configured=true
    showMiaoshouDialog.value=false
    const synced=await loadMiaoshouShops()
    showToast(synced ? '妙手 API Key 已保存，店铺同步完成' : '妙手 API Key 已保存，请检查同步错误后重试')
  } catch(e:any) { shopError.value=e.response?.data?.detail || '保存妙手 API Key 失败'; showToast(shopError.value) }
  finally { miaoshouSaving.value=false }
}
function openShopManagersDialog(shop:any) { managingShop.value=shop; selectedManagerIds.value=shop.manager_users.map((member:any)=>member.id); showShopManagersDialog.value=true }
async function saveShopManagers() { if (!managingShop.value) return; try { shopManagersSaving.value=true; await api.put(`/shops/${managingShop.value.id}/managers`, {member_ids:selectedManagerIds.value}, {headers:headers.value}); showShopManagersDialog.value=false; await refresh() } catch(e:any) { shopError.value=e.response?.data?.detail || '保存店铺管理人员失败' } finally { shopManagersSaving.value=false } }
let toastTimer: ReturnType<typeof setTimeout> | undefined
function showToast(message: string) { toast.value = message; if (toastTimer) clearTimeout(toastTimer); toastTimer = setTimeout(() => { toast.value = '' }, 3000) }
function logout(){ tkCollectionEnabled.value=false; editingTemplateNote.value=null; templateNoteText.value=''; templateNoteError.value=''; templates.value=[]; resourceEditorType.value=null; resourceEditorError.value=''; resourceEditorUserId.value=null; managedResourcesRequestId++; managedResourcesLoading.value=false; managedWhiteImages.value=[]; managedPrompts.value=[]; managedResourceUserId.value=null; showMaterialUploadDialog.value=false; showMaterialTransferResults.value=false; crossCompanyCollectionEnabled.value=false; materialCollectionDetail.value=null; localStorage.removeItem('haitoro_token'); token.value=''; user.value=null; taskCreatorFilterId.value=null; materialCreatorFilterId.value=null; materialTemplateFilterId.value=null; materialSourceTypeFilter.value=''; materialCreatedFrom.value=''; materialCreatedTo.value=''; materialSkuQuery.value=''; materialStylesRequestId++; materialStyles.value=[]; materialStylesLoading.value=false; materialStyleFilterId.value=null; appliedMaterialFilters.value={template_id:null,creator_id:null,style_id:null,source_type:'',created_from:'',created_to:'',sku_query:''}; draftCreatorFilterId.value=null; creatorFiltersInitialized.value=false; productLibraryItems.value=[]; productLibraryTotal.value=0; productLibraryPage.value=1; productLibraryRankingRequestId++; productLibraryRankingItems.value=[]; productLibraryRankingTotal.value=0; productLibraryRankingDate.value=null; productLibraryRankingThroughDate.value=null; productLibraryShops.value=[]; rankingShopFilters.value={}; rankingCreatorFilters.value={}; productLibraryCreatorId.value=null; stagnantRequestId++; stagnantMaterials.value=[]; stagnantTotal.value=0; stagnantPage.value=1; stagnantCreatorId.value=null; stagnantError.value=''; stagnantLoading.value=false; newImagesRequestId++; newImages.value=[]; newImagesTotal.value=0; newImagesPage.value=1; newImagesCreatorId.value=null; newImagesUsageStatus.value='all'; newImagesError.value=''; newImagesLoading.value=false; productLibraryStatisticsTask.value=null; activeProductLibraryTab.value='products'; productLibrarySelectedShopIds.value=[]; productLibraryShopSearch.value=''; productLibraryTemplateFilter.value=''; productLibrarySku.value=''; appliedProductLibraryFilters.value={sourceIds:[],template:'',sku:'',creatorId:null}; selectedProductLibraryIds.value=[]; productLibraryFilters.value={shops:[]} }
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
let taskResultPollingTimer: ReturnType<typeof setInterval> | undefined
async function refreshPendingTaskResults() {
  if (!token.value || user.value?.role === 'supply_user' || !taskActiveCount.value || taskListRefreshing.value || document.hidden || !['tasks','pod','drafts'].includes(page.value)) return
  try { await taskPageLoader.load(taskQueryParams(), { background:true }) } catch { /* 保留上一次任务状态，等待下次轮询。 */ }
}
onMounted(() => {
  if (token.value) refresh().catch(logout)
  document.addEventListener('pointerdown', closeProductLibraryShopFilterOnOutsideClick)
  window.addEventListener('resize', clearImageHoverPreviews)
  taskResultPollingTimer = setInterval(refreshPendingTaskResults, 5000)
  productLibraryStatisticsPollingTimer = setInterval(() => {
    if (page.value === 'product-library' && productLibraryStatisticsRunning.value) void loadProductLibraryStatisticsStatus()
  }, 5000)
})
let productLibraryStatisticsPollingTimer: ReturnType<typeof setInterval> | undefined
onUnmounted(() => {
  taskPageLoader.cancel()
  imagePreparer.cancel()
  showMaterialTransferResults.value=false
  materialBatchTitleGenerator.reset()
  document.removeEventListener('pointerdown', closeProductLibraryShopFilterOnOutsideClick)
  window.removeEventListener('resize', clearImageHoverPreviews)
  if (taskResultPollingTimer) clearInterval(taskResultPollingTimer)
  if (productLibraryStatisticsPollingTimer) clearInterval(productLibraryStatisticsPollingTimer)
})
</script>

<template>
  <main v-if="!token" class="login-shell">
    <section class="login-card"><img class="brand-mark" src="/brand-icon.png?v=mint-mark" alt="" width="44" height="44" /><h2>欢迎回到海拓 AI</h2><label>邮箱<input v-model="email" type="email" autocomplete="username" /></label><label>密码<input v-model="password" type="password" autocomplete="current-password" /></label><button class="primary full" :disabled="loading" @click="login">{{ loading ? '登录中…' : '登录' }}</button><p v-if="error" class="error">{{ error }}</p></section>
  </main>
  <div v-if="showTiktokCatalogDialog" class="modal-backdrop" @click.self="!tiktokCatalogLoading && (showTiktokCatalogDialog=false)"><section class="modal-card tiktok-catalog-create-dialog"><button class="modal-close" :disabled="tiktokCatalogLoading" @click="showTiktokCatalogDialog=false">×</button><h2>新增类目</h2><p>当前店铺类型：{{tiktokCatalogTypeLabel(tiktokCatalogTypeTab)}}。请上传对应平台下载的批量上传 XLSX 模板，系统会使用匹配的解析器校验。</p><label>类目库名称 <b class="required">*</b><input v-model="tiktokCatalogName" maxlength="120" placeholder="例如：女装"/></label><label>站点 <b class="required">*</b><select v-model="tiktokCatalogSite"><option v-for="site in categorySites" :key="site.code" :value="site.code">{{site.name}}</option></select></label><label>模板文件 <b class="required">*</b><input type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" @change="onTiktokCatalogFileChange"/><small>仅支持 .xlsx，最大 10MB。</small></label><p v-if="tiktokCatalogError" class="error material-draft-error">{{tiktokCatalogError}}</p><div class="modal-actions"><button class="ghost" :disabled="tiktokCatalogLoading" @click="showTiktokCatalogDialog=false">取消</button><button class="primary" :disabled="tiktokCatalogLoading" @click="createTiktokCatalog">{{tiktokCatalogLoading ? '解析中…' : '上传并解析'}}</button></div></section></div>
  <div v-if="showTiktokCatalogDetailDialog" class="modal-backdrop" @click.self="showTiktokCatalogDetailDialog=false"><section class="modal-card tiktok-catalog-detail-dialog"><button class="modal-close" @click="showTiktokCatalogDetailDialog=false">×</button><h2>{{managingTiktokCatalog?.name}} · 属性设置</h2><p>导入后仅支持修正属性的输入方式；属性名称、状态和候选值保持模板原始内容。</p><label>商品类目<select v-model="managingTiktokCategory"><option v-for="category in managingTiktokCatalogOptions?.categories || []" :key="category.name" :value="category.name">{{category.name}}</option></select></label><div class="tiktok-property-list"><div class="tiktok-property-head"><span>属性</span><span>状态</span><span>选项数</span><span>输入方式</span></div><div v-for="field in managingTiktokCategoryAttributes" :key="field.field" class="tiktok-property-row"><span><b>{{field.label}}</b><small>{{field.field}}</small></span><span>{{field.required ? '必填' : '可选'}}</span><span>{{field.options?.length || 0}}</span><select class="tiktok-input-mode-select" :value="['single','multiple'].includes(field.input_mode) ? 'select' : field.input_mode || (!field.options?.length ? 'text' : field.allow_custom ? 'select_or_text' : 'select')" :disabled="tiktokCatalogLoading" @change="onTiktokInputModeChange(field,$event)"><option value="text">手动填写</option><option value="select" :disabled="!field.options?.length">选择</option><option value="select_or_text" :disabled="!field.options?.length">选择或手动填写</option></select></div><p v-if="!managingTiktokCategoryAttributes.length" class="empty">该类目没有可填写属性。</p></div><div class="modal-actions"><button class="primary" @click="showTiktokCatalogDetailDialog=false">完成</button></div></section></div>
  <main v-if="token" class="app-shell">
    <aside>
      <div class="logo"><img src="/brand-icon.png?v=mint-mark" alt="" width="27" height="27" /><b>海拓 AI</b></div>
      <nav aria-label="主导航">
        <button v-for="item in primaryNav" :key="item.key" type="button" :title="item.label" :class="{active: page===item.key}" :aria-current="page===item.key ? 'page' : undefined" @click="page=item.key"><i aria-hidden="true">{{item.icon}}</i>{{item.label}}</button>
        <div v-for="group in visibleNavGroups" :key="group.key" class="sidebar-nav-group">
          <button type="button" class="nav-group-toggle" :class="{'has-active': group.pages.includes(page)}" :title="group.label" :aria-label="group.label" :aria-expanded="!!navGroupExpanded[group.key]" :aria-controls="`${group.key}-nav-items`" @click="navGroupExpanded[group.key]=!navGroupExpanded[group.key]">
            <i aria-hidden="true">{{group.icon}}</i><span>{{group.label}}</span><svg class="nav-group-chevron" :class="{expanded: navGroupExpanded[group.key]}" viewBox="0 0 16 16" aria-hidden="true"><path d="m6 4 4 4-4 4"/></svg>
          </button>
          <div v-show="navGroupExpanded[group.key]" :id="`${group.key}-nav-items`" class="nav-group-items" role="group" :aria-label="group.label">
            <button v-for="item in group.items" :key="item.key" type="button" :title="item.label" :class="{active: page===item.key}" :aria-current="page===item.key ? 'page' : undefined" @click="page=item.key"><i aria-hidden="true">{{item.icon}}</i>{{item.label}}</button>
          </div>
        </div>
      </nav>
    </aside>
    <section class="content">
      <header class="account-header">
        <div><h1>{{ pageTitle }}</h1></div>
        <AccountMenu
          v-if="user"
          :key="user.id"
          :name="user.name"
          :expires-at="user.supply_expires_at"
          :member="user.role === 'supply_user' ? undefined : {
            role: memberRoleLabel(user), group: user.group_name, code: user.user_code, canEdit: canEditMyAccount
          }"
          @edit="openMyAccountDialog"
          @logout="logout"
        />
      </header>
      <TitleLibrary v-if="page==='title-library'" :token="token" :user="user" />
      <template v-if="page === 'supply'">
        <SupplyCatalog v-if="user" :token="token" :user="user" :initial-tab="String(route.query.tab || '')"
          @unauthorized="logout" @expiry-loaded="user && (user.supply_expires_at = $event)" />
      </template>
      <OperationStatistics v-else-if="page==='operation-statistics' && user?.role==='company_admin'" :token="token" />
      <FinancePage v-else-if="page==='finance' && user?.role==='company_admin'" :token="token" :user="user" @unauthorized="logout" />
      <section v-else-if="page==='templates'" class="page"><div class="toolbar"><input v-model="templateQuery" placeholder="搜索模板名称"/><div v-if="user?.role==='company_admin'" class="toolbar-actions"><button class="primary" @click="openTemplateDialog()">新增模板</button></div></div><div class="template-layout"><section class="groups"><div class="groups-heading"><h3>模板分类</h3><button v-if="user?.role==='company_admin'" class="add-group" @click="showGroupDialog=true">新增</button></div><button :class="{selected:activeGroupId===null}" @click="activeGroupId=null">全部模板</button><div v-for="group in templateGroups" :key="group.id" class="template-group-item"><button :class="{selected:activeGroupId===group.id}" @click="activeGroupId=group.id">{{group.name}}</button><button v-if="user?.role==='company_admin' && !group.is_platform && templateGroupIsEmpty(group.id)" class="template-group-delete" :aria-label="`删除空模板分类 ${group.name}`" :title="`删除空模板分类 ${group.name}`" @click.stop="deleteTemplateGroup(group)">×</button></div></section><section><div class="section-heading"><h2>{{activeGroupId ? templateGroups.find(g=>g.id===activeGroupId)?.name : '全部模板'}}</h2><span>共 {{filteredTemplates.length}} 个模板</span></div><div class="template-grid"><article v-for="t in filteredTemplates" :key="t.id" class="template-card"><button v-if="hasTemplateCover(t)" type="button" class="template-image hasCover template-image-button" :aria-label="`查看 ${t.name} 大图`" title="查看大图" @click="openTemplateCoverPreview(t)"><img :src="templateCoverUrl(t)" :alt="t.name"/></button><div v-else class="template-image"><span>{{t.name.includes('T恤')?'♧':'♔'}}</span></div><h3>{{t.name}}</h3><p v-if="t.description" class="template-description">{{t.description}}</p><section v-if="isDesignRole && t.design_note" class="template-design-note" aria-label="美工备注"><strong>美工备注</strong><p>{{t.design_note}}</p></section><span v-if="['company_admin','design_leader'].includes(user?.role)" class="template-public-badge">{{t.design_public ? '已公开给美工部' : '未公开给美工部'}}</span><div class="template-actions"><button v-if="['company_admin','design_leader'].includes(user?.role)" :disabled="templateVisibilityBusy===t.id" @click="toggleTemplateVisibility(t)">{{t.design_public ? '取消公开' : '公开给美工部'}}</button><button v-if="user?.role==='design_leader'" @click="openTemplateNote(t)">{{t.design_note ? '编辑备注' : '添加备注'}}</button><button @click="useTemplate(t)">AI 创作 →</button><template v-if="!t.is_platform && user?.role==='company_admin'"><button @click="openTemplateDialog(t)">编辑</button><button class="danger" @click="deleteTemplate(t)">删除</button></template></div></article><p v-if="!filteredTemplates.length" class="empty">没有符合条件的模板。</p></div></section></div></section>
      <section v-else-if="page==='pod'" class="page">
        <CreativeUploadNotice :notice="creativeUploadNotice" @close="creativeUploadNotice=null" />
        <section class="pod-panel print-fit-panel">
          <div class="pod-heading print-fit-heading">
            <div>
              <h2>印花贴合</h2>
            </div>
            <button type="button" class="secondary" @click="openPersonalResourcesDialog()">管理白底图与创作要求</button>
          </div>

          <div class="print-fit-setup">
            <div class="print-fit-setup-fields">
              <div>
                <h3>印花图</h3>
                <div class="print-fit-asset-panel" :class="{ 'has-assets': creativeAssets.length, 'has-error': creativeAssetError }">
                  <label class="upload print-fit-upload">
                    <input type="file" multiple accept="image/png,image/jpeg,image/webp" aria-label="上传印花图" @change="onCreativeAssetChange"/>
                    <div v-if="creativeAssets.length > 1" class="print-fit-stack" aria-hidden="true">
                      <img v-for="asset in creativeAssets.slice(0, 3)" :key="asset.id" :src="asset.preview" alt=""/>
                    </div>
                    <img v-else-if="creativeAssets.length" :src="creativeAssets[0].preview" alt="印花素材预览"/>
                    <template v-else>
                      <b aria-hidden="true">✿</b><span>点击上传印花图</span><small>JPG、PNG、WebP，单张最大 3MB</small>
                    </template>
                  </label>
                  <div v-if="creativeAssetError || creativeAssets.length" class="print-fit-asset-tools">
                    <p v-if="creativeAssetError" class="creative-asset-error" role="alert">{{creativeAssetError}}</p>
                    <button v-if="creativeAssets.length" type="button" class="manage-assets" @click="showCreativeAssetsDialog=true">管理 {{creativeAssets.length}} 张印花图</button>
                  </div>
                </div>
              </div>

              <div class="white-image-picker">
                <h3>产品模板</h3>
                <TemplateSelect v-model="selectedTemplateId" :templates="templates" @change="loadTemplateResources(false)"/>
                <section v-if="isDesignRole && selectedTemplate?.design_note" class="template-design-note" aria-label="美工备注">
                  <strong>美工备注</strong><p>{{selectedTemplate.design_note}}</p>
                </section>
                <label class="white-image-label" for="print-fit-white-image">产品白底图 <b class="error" aria-hidden="true">*</b></label>
                <select id="print-fit-white-image" v-model="selectedWhiteImageId" required :disabled="personalResourcesLoading || !templateWhiteImages.length">
                  <option :value="null">{{templateWhiteImages.length ? '请选择白底图' : '尚未设置白底图'}}</option>
                  <CreativeResourceOptions :items="templateWhiteImages" :user-id="user.id" label="白底图" />
                </select>
                <div v-if="selectedWhiteImage" class="product-preview template-preview">
                  <img :src="imageUrl(selectedWhiteImage.image_url)" :alt="selectedWhiteImage.name"/>
                </div>
                <div v-else class="white-image-empty">
                  <span>{{templateWhiteImages.length ? '请从上方选择一张白底图' : '尚未设置该模板的白底图'}}</span>
                  <button v-if="!templateWhiteImages.length" type="button" @click="openPersonalResourcesDialog('white-images')">立即设置</button>
                </div>
              </div>

              <div class="print-fit-settings">
                <label class="print-fit-field-label" for="creative-requirement">创作要求 <b class="error" aria-hidden="true">*</b></label>
                <div class="creative-requirement-editor">
                  <textarea id="creative-requirement" v-model="creativeRequirement" maxlength="1000" required
                    placeholder="例如：保留花朵细节，色彩清晰自然，印花完整贴合布料"></textarea>
                  <div class="creative-requirement-tools">
                    <select v-model="creativePromptIndex" aria-label="选择创作要求" :disabled="!hasCreativePromptPresets"
                      :aria-describedby="hasCreativePromptPresets ? undefined : 'creative-prompt-preset-note'" @change="applyTemplateAiPrompt">
                      <option value="">选择创作要求</option>
                      <optgroup v-if="templateCreativePrompts.length" label="产品模板创作要求">
                        <option v-for="(prompt, index) in templateCreativePrompts" :key="`template-${index}`" :value="`template:${index}`">{{prompt.name}}</option>
                      </optgroup>
                      <CreativeResourceOptions :items="memberPrompts" :user-id="user.id" label="创作要求" prefix="personal:" />
                    </select>
                    <small v-if="!hasCreativePromptPresets" id="creative-prompt-preset-note">{{personalResourcesLoading ? '正在加载预设…' : '暂无预设'}}</small>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <PrintFitSecondStage ref="creativeSecondStagePanel" v-model:selection="creativeReferences" v-model:prompt="creativeSecondPrompt"
            :api="api" :token="token" :disabled="creativeUploading" :prompt-error="creativeSecondPromptError"
            :template-id="selectedTemplateId" :template-name="selectedTemplate?.name || ''"
            :presets="secondStagePrompts" :user-id="user.id"
            :presets-loading="personalResourcesLoading" :presets-load-error="personalResourcesLoadError"
            :image-url="imageUrl" @unauthorized="logout" @preset-saved="onSecondStagePresetSaved" @retry-presets="loadTemplateResources()" />

          <footer class="print-fit-footer" :class="{ 'has-task-selector': showCreativeTaskSelector }">
            <p v-if="!availableAiProviders.length" class="print-fit-parameter-note">请联系超级管理员在后台启用至少一个模型。</p>
            <div v-if="showCreativeTaskLink && !showCreativeTaskSelector" class="print-fit-task-status">
              <strong>关联任务</strong>
              <span v-if="creativeTaskOptionsLoading" role="status">正在加载关联任务…</span>
              <span v-else-if="creativeTaskOptionsError" role="alert">{{ creativeTaskOptionsError }}</span>
              <span v-else-if="creativeFolderId === null">整批印花素材须来自同一三级目录。</span>
              <span v-else>该目录暂无本人已认领的进行中任务。</span>
              <button v-if="creativeTaskOptionsError" type="button" class="secondary compact" @click="creativeTaskOptionsRetry++">重试</button>
            </div>
            <div v-if="creativeUploading || creativeCredentialError || creativeSubmitError" class="print-fit-footer-info">
              <div v-if="creativeUploading" class="upload-progress">
                <span>已处理 {{creativeProcessedCount}} / {{creativeAssets.length}}，已就绪 {{creativeUploadedCount}} 张，已跳过 {{creativeSkippedCount}} 张</span>
                <progress :max="creativeAssets.length" :value="creativeProcessedCount"></progress>
                <small>损坏图片会自动跳过。处理中断后可继续上传其余图片。</small>
              </div>
              <p v-if="creativeCredentialError || creativeSubmitError" class="creative-submit-error" role="alert">{{creativeCredentialError || creativeSubmitError}}</p>
            </div>
            <label v-if="showCreativeTaskSelector" class="print-fit-task-selector">
              <span>关联任务</span>
              <select v-model="associatedCreativeTaskId" :disabled="creativeUploading || creativeTaskOptionsLoading">
                <option :value="null">不关联</option>
                <option v-for="task in availableCreativeTasks" :key="task.id" :value="task.id">{{ creativeTaskLabel(task) }}</option>
              </select>
            </label>
            <div class="print-fit-parameters">
              <label>
                <span>AI 模型</span>
                <select v-model="creativeProvider" :disabled="!availableAiProviders.length">
                  <option v-if="!availableAiProviders.length" value="">暂无后台已启用的模型</option>
                  <option v-for="provider in availableAiProviders" :key="provider.provider" :value="provider.provider">{{provider.display_name}} · {{provider.model}}{{provider.credential_configured ? '' : ' · 未配置密钥'}}</option>
                </select>
              </label>
              <label><span>画面比例</span><select v-model="creativeRatio" :disabled="providerUsesFixedSquare(creativeProvider)"><option>1:1</option><option>3:4</option></select></label>
              <label><span>清晰度</span><select value="1K"><option>1K</option></select></label>
            </div>
            <button type="button" class="primary" :disabled="!availableAiProviders.length || creativeUploading || !selectedWhiteImageId || Boolean(creativeCredentialError) || (associatedCreativeTaskId !== null && creativeTaskOptionsLoading)"
              @click="openCreativeConfirmation">{{creativeUploading ? `处理中 ${creativeProcessedCount}/${creativeAssets.length}` : '开始印花贴合'}}</button>
          </footer>
        </section>
      </section>
      <section v-else-if="page==='tasks'" class="page">
        <CreativeUploadNotice :notice="creativeUploadNotice" @close="creativeUploadNotice=null" />
        <button v-if="aiPreparationJobId" class="image-preparation-entry" type="button" @click="openImagePreparation"><span><strong>{{aiPreparationProgress?.state==='ready' ? '图片已永久保存，待确认审核' : aiPreparationFailed ? '图片保存未完成' : '图片正在后台保存'}}</strong><small v-if="aiPreparationProgress">已保存 {{aiPreparationProgress.ready}} / {{aiPreparationProgress.total}} 张<span v-if="aiPreparationProgress.failed"> · {{aiPreparationProgress.failed}} 张未成功</span></small></span><b>查看进度</b></button>
        <nav class="task-type-tabs" aria-label="任务类型">
          <button v-for="(label,type) in taskTypeLabels" :key="type" :class="{active:activeTaskType===type}" :disabled="taskListRefreshing" @click="switchTaskType(type)">
            <i class="task-type-tabs-icon" aria-hidden="true">{{type==='sku_image'?'🖼':type==='carousel'?'🎞':'🏷'}}</i>
            <span class="task-type-tabs-label">{{label}}</span>
            <span class="task-type-tabs-badge">{{taskTypeTotals[type] || 0}}</span>
            <em v-if="taskTypeFilteredTotals[type]!==null" class="task-type-tabs-filter">筛选 {{taskTypeFilteredTotals[type]}}</em>
          </button>
        </nav>
        <div class="section-heading task-center-heading"><div><span>筛选条件设置后需点击搜索；可多选失败任务批量重试，SKU 图任务可批量审核、下载已审核图片；组长可标记不合格结果。</span><div class="task-filter-row"><label v-if="activeTaskType==='sku_image'" class="task-sku-search">SKU 批量查询<textarea v-model="taskSkuQuery" rows="3" placeholder="每行输入一个SKU"></textarea></label><label v-if="activeTaskType==='sku_image'">模版<TemplateSelect v-model="taskTemplateFilterId" :templates="templates" all-label="全部模版"/></label><label>状态<select v-model="taskStatusFilter"><option value="">全部状态</option><option v-for="(label,status) in taskStatusLabel" :key="status" :value="status">{{label}}</option></select></label><label v-if="['company_admin','design_leader'].includes(user?.role)">创作人<select v-model="taskCreatorFilterId"><option :value="null">全部创作人</option><option v-for="member in members" :key="member.id" :value="member.id">{{member.name}}</option></select></label>
          <label v-if="activeTaskType==='sku_image'" class="task-creative-filter">关联任务<SearchableSelect
            :model-value="taskCreativeTaskFilterId" :options="taskCreativeTaskFilterOptions" aria-label="关联任务"
            search-key="search" search-placeholder="搜索任务编号或任务名称" no-match-label="没有匹配的任务"
            @update:model-value="taskCreativeTaskFilterId = typeof $event === 'number' ? $event : null" /></label>
          <label>创建开始时间<DateTimePicker v-model="taskCreatedFrom" label="创建开始时间"/></label><label>创建结束时间<DateTimePicker v-model="taskCreatedTo" label="创建结束时间"/></label><button class="primary task-search-button" :disabled="taskListRefreshing" @click="searchTasks">{{taskListRefreshing ? '搜索中…' : '搜索'}}</button></div></div></div>
        <div v-if="selectedTaskIds.length" class="task-batch-bar"><strong>已选择 {{selectedTaskIds.length}} 个任务</strong><span class="task-batch-actions"><button v-if="pagedTasks.some(task=>selectedTaskIds.includes(task.id) && task.adopted_images?.length)" class="secondary" :disabled="downloadingTasks" @click="downloadSelectedTasks">{{downloadingTasks ? '打包中…' : '批量下载 SKU 图'}}</button><button v-if="pagedTasks.some(task=>selectedTaskIds.includes(task.id) && task.can_review && task.result_count)" class="secondary" :disabled="resultReviewLoading" @click="openResultReviewDialog">批量标记结果</button><button v-if="selectedRetryTaskIds.length" class="primary" :disabled="batchRetryingTasks || taskListRefreshing" @click="retrySelectedTasks">{{batchRetryingTasks ? '批量重试中…' : `批量重试（${selectedRetryTaskIds.length}）`}}</button><button v-if="activeTaskType==='sku_image' && selectedClaimableTaskIds.length" class="primary" :disabled="batchClaimLoading || batchClaiming || batchRetryingTasks" @click="openBatchClaimDialog()">批量审核（{{selectedClaimableTaskIds.length}}）</button></span></div>
        <section class="draft-table task-table refreshable-list" :class="{ 'sku-task-table': activeTaskType === 'sku_image' }" :aria-busy="taskListRefreshing">
          <div class="thead task-list-grid"><label class="material-checkbox material-select-all"><input type="checkbox" :checked="allSelectableTasksSelected" :indeterminate="someSelectableTasksSelected" :disabled="!selectablePagedTasks.length" aria-label="全选本页可批量操作任务" @change="toggleAllSelectableTasks"/><span>选择</span></label><span>任务编号</span><span>任务类型</span><span>创作素材</span><span>产品模版</span><span>AI模型</span><span>创建时间</span><span>创建人</span><span>关联任务</span><span v-if="activeTaskType!=='sku_image'">外部任务 ID</span><span>状态</span><span>结果</span><span>处理信息</span><span>操作</span></div>
          <div v-for="task in pagedTasks" :key="task.id" class="trow task-list-grid" :class="{selected:selectedTaskIds.includes(task.id)}"><label class="material-checkbox"><input v-if="taskCanBeSelected(task)" type="checkbox" :checked="selectedTaskIds.includes(task.id)" :aria-label="`选择任务 ${task.id}`" @change="toggleTaskSelection(task.id)"/></label><strong>#{{task.id}}</strong><span>{{taskTypeLabel(task)}}</span><button v-if="task.parameters?.print_url" type="button" class="task-material-thumbnail" title="查看创作素材" aria-label="查看创作素材大图" @click.stop.prevent="openImagePreview(task.parameters.print_url, '创作素材')"><img :src="imageUrl(task.parameters.print_url)" alt="创作素材"/></button><span v-else>—</span><span>{{task.template_name || '—'}}</span><span class="ai-model-cell"><b>{{task.provider === 'grsai' ? 'Grsai' : task.provider || '默认模型'}}</b><small v-if="task.provider_model">{{task.provider_model}}</small></span><span>{{new Date(task.created_at).toLocaleString()}}</span><span>{{task.created_by_name || '历史记录缺失'}}</span><span class="task-creative-cell">{{task.creative_task ? creativeTaskLabel(task.creative_task) : '—'}}</span><span v-if="activeTaskType!=='sku_image'" class="provider-task-id"><code>{{task.provider_task_id || '—'}}</code><button v-if="task.provider_task_id" class="copy-icon-button" title="复制外部任务 ID" aria-label="复制外部任务 ID" @click="copyProviderTaskId(task.provider_task_id)">⧉</button></span><span class="task-progress-cell"><span class="chip" :class="taskStatusClass(task.status)">{{taskStatusLabel[task.status] || task.status || '—'}}</span><small v-if="task.generation_stage">{{printFitStageLabel(task.generation_stage)}}</small><small>{{task.progress?.total_prints || 0}} 张参考图 · 已提交 {{task.submit_attempts || 0}} 次</small><small v-if="task.rejected_count" class="error">{{task.rejected_count}} 张不合格</small><small v-if="task.adopted_images?.length">已采用 {{task.adopted_images.length}} 张</small></span><button v-if="task.result_urls?.[0]" type="button" class="task-material-thumbnail" title="查看结果图" aria-label="查看首张结果图" @click.stop.prevent="openImagePreview(task.result_urls[0], `任务 #${task.id} 结果图`)"><img :src="imageUrl(task.result_urls[0])" :alt="`任务 #${task.id} 结果图`"/></button><span v-else>—</span><span class="task-processing-info" :class="{error: task.status==='failed'}">{{task.failure_reason || '—'}}</span><span class="task-actions"><button class="secondary" @click="openTaskDetail(task)">查看详情</button><button v-if="activeTaskType!=='sku_image'" class="secondary" @click="openImageWorkspaceFromTask(task)">打开草稿</button><button v-if="task.can_manage && task.status==='failed'" class="secondary" :disabled="retryingTaskId===task.id || batchRetryingTasks" @click="retryTaskResult(task)">{{retryingTaskId===task.id ? '重试中…' : imageTaskRetryLabel(task)}}</button></span></div>
          <p v-if="!tasks.length && !taskListRefreshing" class="empty">暂无 AI 创作任务。</p><footer v-if="taskTotal" class="draft-pagination"><span>共 {{taskTotal}} 条</span><label>每页 <select v-model.number="taskPageSize" :disabled="taskListRefreshing" @change="changeTaskPageSize"><option v-for="size in pageSizeOptions" :key="size" :value="size">{{size}}</option></select> 条</label><button :disabled="taskListRefreshing || visibleTaskPage===1" @click="changeTaskPage(visibleTaskPage-1)">上一页</button><span>第 {{visibleTaskPage}} / {{taskPageCount}} 页</span><button :disabled="taskListRefreshing || visibleTaskPage===taskPageCount" @click="changeTaskPage(visibleTaskPage+1)">下一页</button></footer>
          <div v-if="taskListRefreshing" class="list-refresh-overlay" role="status"><i></i><span>正在刷新列表…</span></div>
        </section>
      </section>
      <section v-else-if="page==='creative-resources'" class="page creative-resources-page">
      <div class="material-usage-tabs" role="tablist" aria-label="创作资源类型"><button v-for="tab in resourceTabs" :key="tab.id" type="button" role="tab" :aria-selected="personalResourceTab===tab.id" :class="{active:personalResourceTab===tab.id}" @click="setResourceTab(tab.id)">{{tab.label}}</button></div>
      <CreativeMaterials v-if="activeCreativeLibrary" :key="`${activeCreativeLibrary.library}-${user?.id}-${requestedCreativeMaterialFolderId}`" :library="activeCreativeLibrary.library" :label="activeCreativeLibrary.label" :api="api" :token="token" :can-manage-folders="canManageCreative" :image-url="imageUrl" :initial-folder-id="requestedCreativeMaterialFolderId" @preview="openImagePreview" @create-ai="createAiFromMaterials" @notice="showToast" @unauthorized="logout" />
      <CreativeTasks v-else-if="personalResourceTab==='creative-tasks'" :key="user?.id" :api="api" :token="token" :can-create="canManageCreative" @open-folder="openCreativeTaskFolder" @notice="showToast" @unauthorized="logout" />
      <template v-else>
      <div v-if="personalResourceTab==='prompts'" class="resource-tabs prompt-resource-stages" role="group" aria-label="生图阶段">
        <button v-for="stage in promptResourceStages" :key="stage.id" type="button"
          :class="{active:promptResourceStage===stage.id}" :aria-pressed="promptResourceStage===stage.id"
          :disabled="personalResourceSaving" @click="promptResourceStage=stage.id">{{stage.label}}</button>
      </div>
      <div class="creative-resource-filters" :class="{ 'style-resource-filters': personalResourceTab === 'styles' }">
        <label v-if="personalResourceTab!=='styles' || user?.role==='company_admin'">创建人<select v-model="managedResourceUserId" :disabled="personalResourceSaving"><option :value="null">全部成员</option><option v-for="owner in resourceFilterOwners" :key="owner.id" :value="owner.id">{{owner.name}}</option></select></label>
        <label>产品模板<TemplateSelect v-model="resourceTemplateFilterId" :disabled="personalResourceSaving" :templates="templates" all-label="全部模板"/></label>
        <label v-if="personalResourceTab==='white-images'">状态<select v-model="resourceWhiteImageStatus" :disabled="personalResourceSaving"><option value="active">有效</option><option value="deleted">已删除</option></select></label>
        <label v-if="personalResourceTab==='styles'">分类类型<select v-model="resourceStyleKind">
          <option value="">全部</option>
          <option v-for="(label, kind) in materialStyleKinds" :key="kind" :value="kind">{{ label }}</option>
        </select></label>
        <label>搜索<input v-model="resourceQuery" :placeholder="personalResourceTab==='styles' ? '搜索分类名称' : '搜索名称'"/></label>
        <div class="creative-resource-filter-actions">
          <button type="button" class="secondary" :disabled="resourceSearchBusy" @click="searchCreativeResources">搜索</button>
          <button v-if="personalResourceTab==='white-images' || personalResourceTab==='prompts'" type="button" class="primary" :aria-label="personalResourceTab==='white-images' ? '新增白底图' : `新增${promptResourceLabel}`" :disabled="resourceSearchBusy" @click="openResourceEditor(personalResourceTab)">新增</button>
        </div>
      </div>
      <p v-if="managedResourcesLoading && personalResourceTab!=='styles'" role="status">正在加载创作资源…</p>

      <section v-if="personalResourceTab==='white-images'" class="creative-resource-pane" aria-label="白底图列表">
        <div class="creative-resource-toolbar"><span>共 {{visibleManagedWhiteImages.length}} 张白底图</span></div>
        <div class="creative-resource-table-wrap" :aria-busy="managedResourcesLoading">
          <table class="creative-resource-table white-image-resource-table">
            <thead><tr><th scope="col">ID</th><th scope="col">图片</th><th scope="col">模板</th><th scope="col">名称</th><th scope="col">创建时间</th><th scope="col">创建人</th><th scope="col">操作</th></tr></thead>
            <tbody><tr v-for="item in pagedManagedWhiteImages" :key="item.id"><td>{{item.id}}</td><td><button type="button" class="resource-table-thumbnail" :aria-label="`查看白底图 ${item.name}`" @click="openImagePreview(item.image_url,item.name)"><img :src="imageUrl(item.image_url)" :alt="item.name"/></button></td><td>{{resourceTemplateName(item)}}</td><td class="resource-name-cell">{{item.name}}</td><td class="resource-time-cell">{{resourceCreatedAt(item)}}</td><td>{{resourceOwnerName(item)}}</td><td><div v-if="item.deleted_at==null && canManageResource(item)" class="creative-resource-row-actions"><button type="button" :disabled="personalResourceSaving" @click="openResourceEditor('white-images',item)">编辑</button><button type="button" class="danger" :disabled="personalResourceSaving" @click="deleteWhiteImage(item)">删除</button></div><span v-else class="resource-image-unavailable">{{item.deleted_at ? "已删除" : "只读"}}</span></td></tr>
              <tr v-if="!visibleManagedWhiteImages.length && !managedResourcesLoading"><td colspan="7" class="empty">暂无符合条件的白底图。</td></tr>
            </tbody>
          </table>
        </div>
      </section>
      <section v-else-if="personalResourceTab==='prompts'" class="creative-resource-pane" :aria-label="`${promptResourceLabel}列表`">
        <div class="creative-resource-toolbar"><span>共 {{visibleManagedPrompts.length}} 条{{promptResourceLabel}}</span></div>
        <div class="creative-resource-table-wrap" :aria-busy="managedResourcesLoading">
          <table class="creative-resource-table prompt-resource-table">
            <thead><tr><th scope="col">ID</th><th scope="col">名称</th><th scope="col">模板</th><th scope="col">提示词</th><th scope="col">创建时间</th><th scope="col">创建人</th><th scope="col">操作</th></tr></thead>
            <tbody><tr v-for="item in pagedManagedPrompts" :key="item.id"><td>{{item.id}}</td><td class="resource-name-cell">{{item.name}}</td><td>{{resourceTemplateName(item)}}</td><td><div class="resource-prompt-content">{{item.content}}</div></td><td class="resource-time-cell">{{resourceCreatedAt(item)}}</td><td>{{resourceOwnerName(item)}}</td><td><div class="creative-resource-row-actions">
              <button v-if="!canManageResource(item)" type="button" @click="copyResourcePrompt(item.content)">复制</button>
              <template v-else><button type="button" :disabled="personalResourceSaving" @click="openResourceEditor('prompts',item)">编辑</button><button type="button" class="danger" :disabled="personalResourceSaving" @click="deletePersonalPrompt(item)">删除</button></template></div></td></tr>
              <tr v-if="!visibleManagedPrompts.length && !managedResourcesLoading"><td colspan="7" class="empty">暂无符合条件的{{promptResourceLabel}}。</td></tr>
            </tbody>
          </table>
        </div>
      </section>
      <div v-else class="resource-styles-pane">
        <div class="creative-resource-toolbar"><span>共 {{visibleResourceStyles.length}} 个分类</span></div>
        <p>新增白底图或首次提交新的二段组合时，系统自动创建效果图分类。同一模板的分类在公司内共享。</p>
        <p v-if="materialStylesLoading" role="status">正在加载分类…</p>
        <div class="creative-resource-table-wrap" :aria-busy="materialStylesLoading">
          <table class="creative-resource-table style-resource-table" aria-label="效果图分类列表">
            <thead><tr><th scope="col">ID</th><th scope="col">分类名称</th><th scope="col">白底图</th><th scope="col">二段参考图</th><th scope="col">模板</th><th scope="col">创建人</th><th scope="col">素材数量</th><th scope="col">白底图状态</th></tr></thead>
            <tbody>
              <tr v-for="item in pagedResourceStyles" :key="item.id">
                <td>{{ item.id }}</td>
                <td class="resource-name-cell">
                  {{ item.name }}
                  <small class="style-resource-kind">{{ materialStyleKinds[item.kind || 'white_image'] }}</small>
                </td>
                <td>
                  <button v-if="item.white_image_url" type="button" class="resource-table-thumbnail" :aria-label="`查看分类白底图 ${item.name}`"
                    @click="openImagePreview(item.white_image_url,item.name)"><img :src="imageUrl(item.white_image_url)" :alt="item.name"/></button>
                  <span v-else class="resource-image-unavailable">{{ item.source_exists ? '无权查看' : '白底图已删除' }}</span>
                </td>
                <td>
                  <dl v-if="item.references?.length" class="style-resource-references">
                    <div v-for="reference in item.references" :key="reference.library">
                      <dt>{{ printFitReferenceLabels.get(reference.library) }}</dt>
                      <dd>{{ reference.name }}<small v-if="!reference.source_exists" class="resource-image-unavailable">（已删除）</small></dd>
                    </div>
                  </dl>
                  <span v-else>—</span>
                </td>
                <td>{{ resourceTemplateName(item) }}</td>
                <td>{{ item.created_by_name || '历史记录缺失' }}</td>
                <td>
                  <button v-if="visibleNav.some(entry => entry.key === 'materials')" type="button" class="style-material-count"
                    :aria-label="`${item.name}共 ${item.material_count} 张素材，查看未使用素材`"
                    @click="openStyleMaterials(item)">{{ item.material_count }} 张素材</button>
                  <span v-else>{{ item.material_count }} 张素材</span>
                </td>
                <td><span class="chip" :class="item.source_exists ? 'chip-accent' : 'blue'">{{ item.source_exists ? '来源白底图存在' : '来源白底图已删除' }}</span></td>
              </tr>
              <tr v-if="!visibleResourceStyles.length && !materialStylesLoading"><td colspan="8" class="empty">暂无符合条件的分类。</td></tr>
            </tbody>
          </table>
        </div>
      </div>
      <CreativeResourcePagination v-model:page-size="resourcePageSize" :total="resourceTotal" :page="resourceVisiblePage"
        :page-count="resourcePageCount" :busy="resourcePaginationBusy" aria-label="创作资源分页" @change-page="changeResourcePage" />
      </template>
      </section>
      <TkCollection v-else-if="page==='tk-collection' && tkCollectionEnabled" :token="token" :templates="templates" :admin="user.role==='company_admin'"
        @preview="openImagePreview" @draft="openCollectedDraft" @changed="refresh" @revoked="tkCollectionEnabled=false;page='templates'" @unauthorized="logout" />
      <CrossCompanyCollection v-else-if="page==='collection' || page==='collection-history'" :key="page" :token="token" :templates="templates" :user="user" :history-only="page==='collection-history'" @back="page='materials';refresh()" @revoked="crossCompanyCollectionEnabled=false" @unauthorized="logout" @account="openMyAccountDialog" />
      <section v-else-if="page==='materials'" class="page">
        <div class="section-heading material-heading"><div><span>素材入库后将永久绑定产品模板和 SKU；请选择同一模板的素材创建商品草稿。</span><div class="material-usage-tabs"><button v-for="tab in materialUsageTabs" :key="tab.key" :class="{active:activeMaterialUsageTab===tab.key}" @click="changeMaterialUsageTab(tab.key)">{{tab.label}}</button></div></div><div class="material-import-actions"><button v-if="crossCompanyCollectionEnabled && user?.role==='company_admin'" class="secondary" @click="page='collection'">采集</button><button class="secondary" :disabled="materialTemplateDownloading" @click="downloadMaterialImportTemplate">{{materialTemplateDownloading ? '下载中…' : '下载模版'}}</button><button class="secondary" :disabled="materialImportPreviewing || materialImportSaving" @click="materialImportFileInput?.click()">{{materialImportPreviewing ? '解析中…' : '导入模版'}}</button><input ref="materialImportFileInput" type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" hidden @change="previewMaterialImport"/><label class="secondary material-upload-button" :class="{disabled: materialUploading}"><input type="file" multiple accept="image/png,image/jpeg,image/webp" :disabled="materialUploading" @change="chooseMaterialUploadFiles"/>{{materialUploading ? '上传中…' : '上传本地素材'}}</label></div></div>
        <div class="material-filter-row material-search-filters"><label class="material-sku-search">SKU 批量查询<textarea v-model="materialSkuQuery" rows="3" maxlength="10000" placeholder="每行输入一个SKU"></textarea></label><label class="material-template-filter">产品模板<TemplateSelect v-model="materialTemplateFilterId" :templates="templates" all-label="全部模板"/></label><label class="material-template-filter material-style-filter">效果图分类<SearchableSelect v-model="materialStyleFilterId" :options="materialStyleFilterOptions" :disabled="materialStylesLoading" search-placeholder="搜索效果图分类或创建人"/></label><label v-if="user?.role==='company_admin'" class="material-template-filter">创作人<select v-model="materialCreatorFilterId"><option :value="null">全部创作人</option><option v-for="member in members" :key="member.id" :value="member.id">{{member.name}}</option></select></label><label class="material-template-filter">类型<select v-model="materialSourceTypeFilter"><option value="">全部类型</option><option value="ai_created">AI创作</option><option value="local_upload">本地上传</option><option value="imported">导入</option><option v-if="tkCollectionEnabled" value="tk_collection">TK 采集</option><option v-if="crossCompanyCollectionEnabled" value="cross_company">采集</option></select></label><label class="material-template-filter material-time-filter">创建开始时间<DateTimePicker v-model="materialCreatedFrom" label="创建开始时间"/></label><label class="material-template-filter material-time-filter">创建结束时间<DateTimePicker v-model="materialCreatedTo" label="创建结束时间"/></label><button class="primary material-search-button" :disabled="materialListRefreshing" @click="searchMaterials">{{materialListRefreshing ? '搜索中…' : '搜索'}}</button></div>
        <p v-if="!materialListRefreshing && appliedMaterialFilters.style_id" role="status">共 {{ materialTotal }} 张素材</p>
        <p v-if="materialUploadError" class="error material-upload-error">{{materialUploadError}}</p>
        <section v-if="selectedMaterialAssetIds.length" class="material-draft-bar"><strong>已选 {{selectedMaterialAssetIds.length}} 张素材</strong><button class="primary" @click="openMaterialDraftDialog">创建商品草稿</button><button class="primary" @click="openMaterialBatchDraftDialog">组合创建草稿</button><button class="secondary" :disabled="materialSettingSaving" @click="openMaterialSetting('infringement')">设置侵权状态</button><button class="secondary" :disabled="materialSettingSaving || materialStylesLoading" @click="openMaterialSetting('style')">设置效果图分类</button><button class="negative" :disabled="materialSettingSaving" @click="deleteSelectedMaterialAssets">删除选中素材</button><button class="ghost" @click="selectedMaterialAssetIds=[]">取消选择</button></section>
        <section class="draft-table material-list refreshable-list" :aria-busy="materialListRefreshing">
          <div class="thead material-thead"><label class="material-checkbox material-select-all"><input type="checkbox" :checked="allCurrentMaterialAssetsSelected" :indeterminate="someCurrentMaterialAssetsSelected" :disabled="!filteredMaterialAssets.some(asset=>asset.sku)" aria-label="全选本页可用素材" @change="toggleAllCurrentMaterialAssets"/><span>全选</span></label><span>缩略图</span><span>SKU</span><span>模板 / 效果图分类</span><span>类型</span><span>是否侵权</span><span>创建时间</span><span>创建人</span></div>
          <div v-for="asset in filteredMaterialAssets" :key="asset.id" class="trow material-trow" :class="{selected: selectedMaterialAssetIds.includes(asset.id)}"><label class="material-checkbox" :aria-label="`选择素材 ${asset.name}`"><input type="checkbox" :checked="selectedMaterialAssetIds.includes(asset.id)" :disabled="!asset.sku" @change="toggleMaterialAsset(asset.id)"/></label><button type="button" class="material-list-thumbnail" :title="asset.name" :aria-label="`预览素材 ${asset.name}`" @click="openImagePreview(asset.url, asset.name)"><img :src="imageUrl(asset.url)" :alt="asset.name"/></button><code :class="{error:!asset.sku}">{{asset.sku || '无 SKU，请重新上传或领取'}}</code><span class="material-template-style"><span>{{asset.template_name || materialTemplateName(asset)}}</span><small class="material-style-badge" :class="{ungrouped:!asset.style_id}" :title="asset.style_name || '未分组'">{{asset.style_name || '未分组'}}</small></span><span class="material-type-cell"><i class="chip" :class="asset.source_type === 'ai_created' ? 'chip-accent' : 'blue'">{{materialSourceLabel(asset.source_type)}}</i><button v-if="asset.collection_source" type="button" class="material-detail-icon" title="素材采集来源" aria-label="素材采集来源" @click.stop="materialCollectionDetail=asset"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v6"/><circle cx="12" cy="7.5" r=".8" fill="currentColor" stroke="none"/></svg></button><small v-if="asset.source_task_id" class="material-source-task">任务 #{{asset.source_task_id}}</small></span><span><InfringementBadge :is-infringing="!!asset.is_infringing"/></span><span>{{new Date(asset.created_at).toLocaleString()}}</span><span>{{asset.created_by_name || '历史记录缺失'}}</span></div>
          <div v-if="!filteredMaterialAssets.length && !materialListRefreshing" class="empty">{{materialTotal ? '没有符合筛选条件的素材。' : '暂无素材。可上传本地图片，或在任务中心领取生成图片。'}}</div><footer v-if="materialTotal" class="draft-pagination"><span>共 {{materialTotal}} 条</span><label>每页 <select v-model.number="materialPageSize" :disabled="materialListRefreshing" @change="changeMaterialPageSize"><option v-for="size in materialPageSizeOptions" :key="size" :value="size">{{size}}</option></select> 条</label><button :disabled="materialListRefreshing || visibleMaterialPage===1" @click="changeMaterialPage(visibleMaterialPage-1)">上一页</button><span>第 {{visibleMaterialPage}} / {{materialPageCount}} 页</span><button :disabled="materialListRefreshing || visibleMaterialPage===materialPageCount" @click="changeMaterialPage(visibleMaterialPage+1)">下一页</button></footer>
          <div v-if="materialListRefreshing" class="list-refresh-overlay" role="status"><i></i><span>正在刷新列表…</span></div>
        </section>
      </section>
      <section v-else-if="page==='drafts'" class="page">
        <div class="section-heading draft-heading"><div><span>本地草稿可批量导出 TikTok 或 Shopee 表格，也可手动发布至妙手后认领到 TikTok 采集箱。</span><div class="material-filter-row"><label class="draft-template-filter">产品模板<TemplateSelect v-model="draftTemplateFilterId" :disabled="draftListRefreshing" @change="changeDraftFilter" :templates="templates" all-label="全部模板"/></label><label v-if="user?.role==='company_admin'" class="draft-template-filter">创作人<select v-model="draftCreatorFilterId" :disabled="draftListRefreshing" @change="changeDraftFilter"><option :value="null">全部创作人</option><option v-for="member in members" :key="member.id" :value="member.id">{{member.name}}</option></select></label>
          <label v-if="tkCollectionEnabled" class="draft-template-filter">类型<select v-model="draftSourceFilter" :disabled="draftListRefreshing" @change="changeDraftFilter">
            <option value="">全部类型</option><option value="tk_collection">TK 采集</option><option value="other">非 TK 采集</option>
          </select></label>
        </div></div><div class="draft-heading-actions"><button class="primary" @click="page='materials'">新建商品草稿</button></div></div>
        <nav class="draft-tabs" aria-label="商品草稿流程"><button v-for="item in draftTabs" :key="item.key" :class="{active:activeDraftTab===item.key}" @click="changeDraftTab(item.key)">{{item.label}} <b>({{draftTabCounts[item.key] || 0}})</b></button></nav>
        <nav v-if="activeDraftTab==='carousel_pending' || activeDraftTab==='main_image_pending'" class="draft-work-status-tabs" aria-label="制作状态"><button v-for="item in draftWorkStatusTabs" :key="item.key" :class="{active:activeDraftWorkStatus===item.key}" @click="changeDraftWorkStatus(item.key)">{{item.label}} <b>({{draftWorkStatusCounts[item.key] || 0}})</b></button></nav>
        <section v-if="selectedDraftIds.length" class="draft-export-bar"><strong>已选择 {{selectedDraftIds.length}} / {{MAX_DRAFT_BATCH_SIZE}} 条商品草稿</strong><template v-if="batchDispatchEligible"><button class="primary" :disabled="!!dispatchingDraftStage" @click="dispatchSelectedDrafts('carousel_pending')">{{dispatchingDraftStage==='carousel_pending' ? '分发中…' : '去做轮播图'}}</button><button class="secondary" :disabled="!!dispatchingDraftStage" @click="dispatchSelectedDrafts('main_image_pending')">{{dispatchingDraftStage==='main_image_pending' ? '分发中…' : '去做主图'}}</button><button class="secondary" :disabled="!!dispatchingDraftStage" @click="dispatchSelectedDrafts('ready_to_publish')">{{dispatchingDraftStage==='ready_to_publish' ? '分发中…' : '直接到待发布'}}</button></template><button v-if="batchCarouselEligible" class="primary" @click="openBatchCarouselDialog">批量制作轮播图</button><button v-if="batchCarouselSkipEligible" class="secondary" :disabled="batchCarouselSkipping" @click="batchSkipDraftCarousel">{{batchCarouselSkipping ? '跳过中…' : '批量跳过轮播图制作'}}</button><button v-if="batchCarouselReviewEligible" class="primary" @click="openBatchImageReview('carousel')">批量审核轮播图</button><button v-if="batchMainImageEligible" class="primary" @click="openBatchMainImageDialog">批量制作主图</button><button v-if="batchMainImageSkipEligible" class="secondary" :disabled="batchMainImageSkipping" @click="batchSkipDraftMainImage">{{batchMainImageSkipping ? '跳过中…' : '批量跳过首图制作'}}</button><button v-if="batchMainImageReviewEligible" class="primary" @click="openBatchImageReview('main_image')">批量审核首图</button><button v-if="batchMiaoshouPublishEligible" class="primary" @click="openBatchMiaoshouPublishDialog">批量发布至妙手</button><button v-if="tiktokExportEligible" class="primary" @click="openTiktokExportDialog">导出 TikTok 表格</button><button v-if="tiktokExportEligible" class="primary" @click="openShopeeExportDialog">导出 Shopee 表格</button><button class="ghost" @click="selectedDraftIds=[]">取消选择</button></section>
        <div class="draft-table task-table refreshable-list" :aria-busy="draftListRefreshing">
          <div class="thead draft-thead">
            <label class="material-checkbox" aria-label="选择当前页商品草稿"><input type="checkbox" :checked="allPagedDraftsSelected" @change="togglePagedDrafts"/></label>
            <span>ID</span><span>商品</span><span>模板</span><span>商品标题</span><span>SKU 数量</span><span>创建时间</span><span>创作人</span><span>轮播图</span><span>导出次数</span><span>状态</span><span>操作</span>
          </div>
          <div v-for="draft in pagedDrafts" :key="draft.id" class="trow draft-trow" :class="{selected:selectedDraftIds.includes(draft.id)}">
            <label class="material-checkbox" :aria-label="`选择商品草稿 ${draft.id}`"><input type="checkbox" :checked="selectedDraftIds.includes(draft.id)" :disabled="selectedDraftIds.length >= MAX_DRAFT_BATCH_SIZE && !selectedDraftIds.includes(draft.id)" @change="toggleDraftSelection(draft.id)"/></label>
            <strong>{{draft.id}}</strong>
            <button v-if="draft.image_urls?.[0]" class="draft-thumbnail" title="查看大图" @click="openImagePreview(draft.image_urls[0], draft.title)"><img :src="imageUrl(draft.image_urls[0])" :alt="draft.title"/></button><span v-else></span>
            <span>{{draftTemplateName(draft)}}</span><b class="draft-product-title" :title="draft.title">{{draft.title}}</b><span>{{draft.sku_items?.length || 1}}</span><span>{{new Date(draft.created_at).toLocaleString()}}</span><span>{{draft.created_by_name || '历史记录缺失'}}</span>
            <span class="draft-carousel-flag" :class="draft.carousel_items?.length ? 'has' : 'none'">{{draft.carousel_items?.length ? '有' : '无'}}</span><span>{{draft.export_count || 0}}</span>
            <span class="draft-status-cell">
              <span class="chip" :class="draft.display_tab==='published' ? 'chip-success' : 'chip-accent'">{{draftStatusLabels[draft.display_tab] || draft.display_tab}}</span>
              <small v-if="draft.display_tab==='carousel_pending' || draft.display_tab==='main_image_pending'">{{({not_started:'未制作',in_progress:'制作中',awaiting_review:'待审核',failed:'制作失败'} as any)[draftWorkSummary(draft)?.work_status]}}<template v-if="draftWorkSummary(draft)?.work_status==='in_progress' && draftWorkSummary(draft)?.awaiting_selection">（含待审核结果）</template></small>
              <small v-if="draftWorkSummary(draft)?.failed" class="error">{{draftWorkSummary(draft)?.failure_reasons?.[0] || '存在失败任务'}}</small>
            </span>
            <span class="draft-trow-actions">
              <button @click="openDraftEditDialog(draft)">编辑</button>
              <template v-if="draft.display_tab==='carousel_pending'"><button class="primary compact-action" @click="openCarouselImageWorkspace(draft)">轮播图工作台</button><button class="secondary compact-action" :disabled="skippingCarouselDraftId===draft.id" @click="skipDraftCarousel(draft)">{{skippingCarouselDraftId===draft.id ? '跳过中…' : '跳过轮播图制作'}}</button></template>
              <template v-else-if="draft.display_tab==='main_image_pending'"><button class="primary compact-action" @click="openFullImageWorkspace(draft,true)">首图工作台</button><button class="secondary compact-action" :disabled="skippingMainImageDraftId===draft.id" @click="skipDraftMainImage(draft)">{{skippingMainImageDraftId===draft.id ? '跳过中…' : '跳过首图制作'}}</button></template>
              <button v-else-if="draft.display_tab!=='pending'" @click="openFullImageWorkspace(draft)">图片工作台</button>
              <button v-if="draft.display_tab==='ready_to_publish'" class="primary compact-action" :disabled="publishingDraftId===draft.id" @click="publishDraftToMiaoshou(draft)">{{publishingDraftId===draft.id ? '处理中…' : '发布至妙手'}}</button>
            </span>
          </div>
          <div v-if="!filteredDrafts.length && !draftListRefreshing" class="empty">{{draftTotal ? '没有符合筛选条件的商品草稿。' : '暂无商品草稿，请先在任务中心领取素材，或上传本地素材。'}}</div>
          <footer v-else-if="!draftListRefreshing || draftTotal" class="draft-pagination"><span>共 {{draftTotal}} 条</span><label>每页 <select v-model.number="draftPageSize" :disabled="draftListRefreshing" @change="changeDraftPageSize"><option v-for="size in pageSizeOptions" :key="size" :value="size">{{size}}</option></select> 条</label><button :disabled="draftListRefreshing || visibleDraftPage===1" @click="changeDraftPage(visibleDraftPage-1)">上一页</button><span>第 {{visibleDraftPage}} / {{draftPageCount}} 页</span><button :disabled="draftListRefreshing || visibleDraftPage===draftPageCount" @click="changeDraftPage(visibleDraftPage+1)">下一页</button></footer>
          <div v-if="draftListRefreshing" class="list-refresh-overlay" role="status"><i></i><span>正在刷新列表…</span></div>
        </div>
      </section>
      <section v-else-if="page==='product-library' && canViewProductStatistics" class="page">
        <div class="section-heading product-library-heading">
          <div><span>按基础 SKU 汇总：订单数按订单去重，销量为各尺码销售数量之和。</span></div>
          <div v-if="user?.role==='company_admin'" class="product-library-actions">
            <button class="secondary" :disabled="productLibraryDownloading" @click="downloadProductLibraryTemplate">{{productLibraryDownloading ? '下载中…' : '下载导入模版'}}</button>
            <button class="primary" :disabled="productLibraryImporting" @click="productLibraryFileInput?.click()">{{productLibraryImporting ? '导入中…' : '导入'}}</button>
            <button class="secondary" type="button" :disabled="productLibraryStatisticsSubmitting || productLibraryImporting" @click="runProductLibraryStatistics">{{productLibraryStatisticsSubmitting ? '提交中…' : '数据统计'}}</button>
            <input ref="productLibraryFileInput" type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" hidden @change="importProductLibrary"/>
          </div>
        </div>
        <p v-if="productLibraryStatisticsTask" class="product-library-category-description" role="status">
          <template v-if="productLibraryStatisticsTask.status==='queued'">统计任务排队中（{{productLibraryStatisticsTask.snapshot_date}} 榜单）</template>
          <template v-else-if="productLibraryStatisticsTask.status==='running'">正在后台统计（{{productLibraryStatisticsTask.snapshot_date}} 榜单）</template>
          <template v-else-if="productLibraryStatisticsTask.status==='succeeded'">最近一次统计已完成：截至 {{productLibraryStatisticsTask.through_date}}</template>
          <template v-else>最近一次统计失败，请点击“数据统计”重试。</template>
        </p>
        <div class="material-usage-tabs product-library-tabs" role="tablist" aria-label="产品统计分类"><button v-for="tab in productLibraryTabs.filter(item => item.key !== 'shops' || user?.role === 'company_admin')" :key="tab.key" type="button" role="tab" :aria-selected="activeProductLibraryTab===tab.key" :class="{active:activeProductLibraryTab===tab.key}" @click="changeProductLibraryTab(tab.key)">{{tab.label}}</button></div>
        <p v-if="productLibraryCategoryDescriptions[activeProductLibraryTab]" class="product-library-category-description">{{productLibraryCategoryDescriptions[activeProductLibraryTab]}}</p>
        <div v-if="activeProductLibraryTab==='products' || productLibraryRankingTabKeys.has(activeProductLibraryTab)" class="product-library-filters">
          <div class="product-library-shop-filter"><span>店铺名称</span><details ref="productLibraryShopFilterDetails"><summary><span :title="productLibraryShopSelectionLabel">{{productLibraryShopSelectionLabel}}</span><span aria-hidden="true">▾</span></summary><div class="product-library-shop-filter-panel"><input v-model="productLibraryShopSearch" type="search" placeholder="搜索平台、站点或店铺" aria-label="搜索店铺"/><div class="product-library-shop-filter-actions"><span>可选 {{productLibraryShopOptions.length }} 家</span><button type="button" :disabled="!productLibrarySelectedShopIds.length" @click="productLibrarySelectedShopIds=[]">清空选择</button></div><div class="product-library-shop-filter-options"><label v-for="shop in productLibraryShopOptions" :key="shop.id" class="product-library-shop-filter-option"><input v-model="productLibrarySelectedShopIds" type="checkbox" :value="shop.id"/><span>{{shop.label}}</span></label><p v-if="!productLibraryShopOptions.length" class="product-library-shop-filter-empty">没有匹配的店铺</p></div></div></details></div>
          <label v-if="activeProductLibraryTab==='products'">模版<TemplateSelect v-model="productLibraryTemplateFilter" :disabled="productLibraryLoading" :templates="templates" all-label="全部模版" string-value unmatched/></label>
          <label v-if="activeProductLibraryTab==='products'">SKU<input v-model="productLibrarySku" type="search" placeholder="输入 SKU" :disabled="productLibraryLoading"/></label>
          <label>创建人<select v-model="productLibraryCreatorId" :disabled="productLibraryLoading || productLibraryRankingLoading"><option :value="null">全部创建人</option><option v-for="creator in productLibraryCreatorOptions" :key="creator.id" :value="creator.id">{{creator.name}}</option></select></label>
          <button type="button" class="primary product-library-search-button" :disabled="productLibraryLoading || productLibraryRankingLoading" @click="searchProductLibrary">搜索</button>
        </div>
        <section v-if="activeProductLibraryTab!=='shops' && selectedProductLibraryIds.length" class="draft-export-bar product-library-selection-bar"><strong>已选 {{selectedProductLibraryIds.length}} / {{MAX_PRODUCT_LIBRARY_SELECTION}} 条</strong><button class="primary" :disabled="productLibrarySelectionLoading" @click="openProductLibraryDraftDialog()">创建商品草稿</button><button class="primary" :disabled="productLibrarySelectionLoading" @click="openProductLibraryDraftDialog(true)">组合创建草稿</button><button v-if="user?.role==='company_admin'" class="primary" :disabled="productLibrarySelectionLoading" @click="openProductLibraryTemplateDialog">批量设置模版</button><button class="ghost" @click="selectedProductLibraryIds=[]">取消选择</button></section>
        <div v-if="activeProductLibraryTab==='products'" class="draft-table product-library-table" :aria-busy="productLibraryLoading">
          <div class="thead product-library-head"><label class="product-library-select-heading"><input type="checkbox" :checked="allPagedProductsSelected" :disabled="!selectableProductLibraryItems.length || productLibraryLoading" aria-label="选择当前页产品" @change="togglePagedProducts"/>商品</label><span>SKU</span><span>模版</span><span>标题</span><ShopDataHeading/><span>创建人</span><span>创建时间</span><span>订单数</span><span>销量</span><span>操作</span></div>
          <div v-for="item in activeProductLibraryTab==='products' ? productLibraryItems : []" :key="item.id" class="trow product-library-row">
            <div class="product-library-product-cell"><input type="checkbox" :checked="selectedProductLibraryIds.includes(item.id)" :disabled="selectedProductLibraryIds.length >= MAX_PRODUCT_LIBRARY_SELECTION && !selectedProductLibraryIds.includes(item.id)" :aria-label="`选择产品 ${item.sku}`" @change="toggleProductLibrarySelection(item)"/><button v-if="item.image_url && !productLibraryBrokenImages.includes(item.id)" class="product-library-image" title="查看大图" :aria-label="`查看 ${item.sku} 商品大图`" @click="openImagePreview(item.image_url, item.title || item.sku)"><img :key="item.image_url" :src="imageUrl(item.image_url)" :alt="item.title || item.sku" @error="productLibraryBrokenImages.push(item.id)"/></button><span v-else class="product-library-image">暂无图片</span></div>
            <span class="product-library-code" :title="item.sku">{{item.sku}}</span><span>{{item.template}}</span>
            <span class="product-library-title" :title="item.title">{{item.title || '—'}}</span><span class="product-library-shop-data"><span v-for="shop in item.shop_data" :key="`${shop.source_id}-${shop.product_id}`">{{shop.shop_name}}-{{shop.product_id}}-{{shop.sales_quantity}}</span></span><span>{{item.material_created_by_name || ''}}</span><span>{{item.material_created_at != null ? new Date(item.material_created_at).toLocaleString() : ''}}</span><strong>{{item.order_count}}</strong><strong>{{item.sales_quantity}}</strong><button class="product-library-detail-button" type="button" title="查看详情" :aria-label="`查看 ${item.sku} 的订单详情`" @click="openProductLibraryOrders(item)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12Z"/><circle cx="12" cy="12" r="2.8"/></svg></button>
          </div>
          <div v-if="activeProductLibraryTab!=='products'" class="empty">暂无产品。</div>
          <div v-else-if="!productLibraryItems.length && !productLibraryLoading" class="empty">{{productLibraryTotal ? '没有符合筛选条件的产品。' : user?.role==='company_admin' ? '暂无产品，请先下载模版并导入历史订单。' : '暂无可查看的产品，请联系管理员分配店铺。'}}</div>
          <footer v-if="activeProductLibraryTab==='products'" class="draft-pagination product-library-pagination"><span>共 {{productLibraryTotal}} 条</span><label>每页 <select v-model.number="productLibraryPageSize" :disabled="productLibraryLoading" @change="changeProductLibraryPageSize"><option v-for="size in productLibraryPageSizeOptions" :key="size" :value="size">{{size}}</option></select> 条</label><button :disabled="productLibraryLoading || productLibraryPage===1" @click="changeProductLibraryPage(productLibraryPage-1)">上一页</button><span>第 {{productLibraryPage}} / {{productLibraryPageCount}} 页</span><button :disabled="productLibraryLoading || productLibraryPage===productLibraryPageCount" @click="changeProductLibraryPage(productLibraryPage+1)">下一页</button></footer>
          <footer v-else class="draft-pagination product-library-pagination"><span>共 0 条</span></footer>
          <div v-if="activeProductLibraryTab==='products' && productLibraryLoading" class="list-refresh-overlay" role="status"><i></i><span>正在加载产品统计…</span></div>
        </div>
        <div v-else-if="activeProductLibraryTab==='shops' && user?.role==='company_admin'" class="product-library-ranking-section">
          <p class="product-library-category-description">导入订单后自动保存平台、站点和店铺。每个店铺最多分配一位运营；组长可见组员数据；未分配店铺仅管理员可见。</p>
          <div class="draft-table product-library-table" :aria-busy="productLibraryShopsLoading">
            <div class="thead" style="grid-template-columns:1fr 1fr 2fr 2fr"><span>平台</span><span>站点</span><span>店铺名称</span><span>负责运营</span></div>
            <div v-for="shop in productLibraryShops" :key="shop.id" class="trow" style="grid-template-columns:1fr 1fr 2fr 2fr"><span>{{shop.platform}}</span><span>{{shop.site}}</span><strong>{{shop.shop_name}}</strong><select :value="shop.assigned_user_id ?? ''" :disabled="productLibraryAssigningId===shop.id" :aria-label="`分配 ${shop.shop_name} 的负责运营`" @change="assignProductLibraryShop(shop, $event)"><option value="">未分配</option><option v-for="member in members.filter(item => (item.role==='member' || item.role==='team_leader') && (item.is_active || item.id===shop.assigned_user_id))" :key="member.id" :value="member.id">{{member.name}} · {{operatorGroupName(member.group_id)}} · {{memberRoleLabel(member)}}</option></select></div>
            <p v-if="!productLibraryShops.length && !productLibraryShopsLoading" class="empty">暂无店铺，请先导入产品统计订单。</p>
            <div v-if="productLibraryShopsLoading" class="list-refresh-overlay" role="status"><i></i><span>正在加载店铺…</span></div>
          </div>
        </div>
        <div v-else-if="activeProductLibraryTab==='stagnant'" class="product-library-ranking-section">
          <div v-if="user?.role==='company_admin'" class="product-library-filters"><label>创建人<select v-model="stagnantCreatorId" :disabled="stagnantLoading" @change="changeStagnantCreator"><option :value="null">全部创建人</option><option v-for="member in members" :key="member.id" :value="member.id">{{member.name}}</option></select></label></div>
          <div class="draft-table product-library-table" :aria-busy="stagnantLoading">
            <div class="thead product-library-stagnant-grid"><label class="product-library-select-heading"><input type="checkbox" :checked="allPagedProductsSelected" :disabled="!selectableProductLibraryItems.length || productLibrarySelectionLoading" aria-label="选择当前页数据" @change="togglePagedProducts"/>商品</label><span>SKU</span><span>模版</span><span>创建人</span><span>创建时间</span></div>
            <div v-for="item in stagnantMaterials" :key="item.id" class="trow product-library-stagnant-grid">
              <div class="product-library-product-cell"><input type="checkbox" :checked="selectedProductLibraryIds.includes(item.id)" :disabled="productLibrarySelectionLoading || (selectedProductLibraryIds.length >= MAX_PRODUCT_LIBRARY_SELECTION && !selectedProductLibraryIds.includes(item.id))" :aria-label="`选择 ${item.sku || '素材'}`" @change="toggleProductLibrarySelection(item)"/><button v-if="item.image_url && !productLibraryBrokenImages.includes(item.id)" class="product-library-image" title="查看大图" :aria-label="`查看 ${item.sku} 素材大图`" @click="openImagePreview(item.image_url, item.sku)"><img :src="imageUrl(item.image_url)" :alt="item.sku" @error="productLibraryBrokenImages.push(item.id)"/></button><span v-else class="product-library-image">暂无图片</span></div>
              <span class="product-library-code" :title="item.sku">{{item.sku}}</span><span>{{item.template}}</span><span>{{item.created_by_name}}</span><span>{{new Date(item.created_at).toLocaleString()}}</span>
            </div>
            <div v-if="!stagnantMaterials.length && !stagnantLoading && !stagnantError" class="empty">暂无符合条件的素材。</div>
            <footer class="draft-pagination product-library-stagnant-pagination"><span>共 {{stagnantTotal}} 条</span><label>每页 <select v-model.number="stagnantPageSize" :disabled="stagnantLoading" @change="changeStagnantPageSize"><option v-for="size in pageSizeOptions" :key="size" :value="size">{{size}}</option></select> 条</label><button :disabled="stagnantLoading || stagnantPage===1" @click="changeStagnantPage(stagnantPage-1)">上一页</button><span>第 {{stagnantPage}} / {{stagnantPageCount}} 页</span><button :disabled="stagnantLoading || stagnantPage===stagnantPageCount" @click="changeStagnantPage(stagnantPage+1)">下一页</button></footer>
            <div v-if="stagnantLoading" class="list-refresh-overlay" role="status"><i></i><span>正在加载滞销素材…</span></div>
          </div>
        </div>
        <div v-else-if="activeProductLibraryTab==='new_images'" class="product-library-ranking-section">
          <div class="product-library-filters">
            <label v-if="user?.role==='company_admin'">创建人<select v-model="newImagesCreatorId" :disabled="newImagesLoading" @change="changeNewImagesFilters"><option :value="null">全部创建人</option><option v-for="member in members" :key="member.id" :value="member.id">{{member.name}}</option></select></label>
            <label>使用状态<select v-model="newImagesUsageStatus" :disabled="newImagesLoading" @change="changeNewImagesFilters"><option value="all">全部状态</option><option value="unused">未使用</option><option value="used">已使用</option></select></label>
          </div>
          <div class="draft-table product-library-table" :aria-busy="newImagesLoading">
            <div class="thead product-library-new-images-grid"><label class="product-library-select-heading"><input type="checkbox" :checked="allPagedProductsSelected" :disabled="!selectableProductLibraryItems.length || productLibrarySelectionLoading" aria-label="选择当前页数据" @change="togglePagedProducts"/>商品</label><span>SKU</span><span>模版</span><span>创建人</span><span>创建时间</span><span>使用状态</span></div>
            <div v-for="item in newImages" :key="item.id" class="trow product-library-new-images-grid">
              <div class="product-library-product-cell"><input type="checkbox" :checked="selectedProductLibraryIds.includes(item.id)" :disabled="productLibrarySelectionLoading || (selectedProductLibraryIds.length >= MAX_PRODUCT_LIBRARY_SELECTION && !selectedProductLibraryIds.includes(item.id))" :aria-label="`选择 ${item.sku || '素材'}`" @change="toggleProductLibrarySelection(item)"/><button v-if="item.image_url && !productLibraryBrokenImages.includes(item.id)" class="product-library-image" title="查看大图" :aria-label="`查看 ${item.sku || '素材'} 大图`" @click="openImagePreview(item.image_url, item.sku || '素材')"><img :src="imageUrl(item.image_url)" :alt="item.sku || '素材'" @error="productLibraryBrokenImages.push(item.id)"/></button><span v-else class="product-library-image">暂无图片</span></div>
              <span class="product-library-code" :title="item.sku || ''">{{item.sku || '—'}}</span><span>{{item.template}}</span><span>{{item.created_by_name}}</span><span>{{new Date(item.created_at).toLocaleString()}}</span><span>{{item.usage_status==='used'?'已使用':'未使用'}}</span>
            </div>
            <div v-if="!newImages.length && !newImagesLoading && !newImagesError" class="empty">暂无符合条件的素材。</div>
            <footer class="draft-pagination product-library-new-images-pagination"><span>共 {{newImagesTotal}} 条</span><label>每页 <select v-model.number="newImagesPageSize" :disabled="newImagesLoading" @change="changeNewImagesPageSize"><option v-for="size in pageSizeOptions" :key="size" :value="size">{{size}}</option></select> 条</label><button :disabled="newImagesLoading || newImagesPage===1" @click="changeNewImagesPage(newImagesPage-1)">上一页</button><span>第 {{newImagesPage}} / {{newImagesPageCount}} 页</span><button :disabled="newImagesLoading || newImagesPage===newImagesPageCount" @click="changeNewImagesPage(newImagesPage+1)">下一页</button></footer>
            <div v-if="newImagesLoading" class="list-refresh-overlay" role="status"><i></i><span>正在加载新图…</span></div>
          </div>
        </div>
        <div v-else-if="!productLibraryRankingTabKeys.has(activeProductLibraryTab)" class="draft-table product-library-table"><div class="empty">暂无产品。</div><footer class="draft-pagination product-library-pagination"><span>共 0 条</span></footer></div>
        <div v-else class="product-library-ranking-section">
          <p v-if="productLibraryRankingDate" class="product-library-ranking-date">{{productLibraryRankingDate}} 榜单 · 统计截至 {{productLibraryRankingThroughDate}}</p>
          <div class="draft-table product-library-table" :aria-busy="productLibraryRankingLoading">
            <div class="thead product-library-ranking-grid"><span>名次</span><label class="product-library-select-heading"><input type="checkbox" :checked="allPagedProductsSelected" :disabled="!selectableProductLibraryItems.length || productLibrarySelectionLoading" aria-label="选择当前页数据" @change="togglePagedProducts"/>商品</label><span>SKU</span><span>模版</span><span>标题</span><ShopDataHeading/><span>创建人</span><span>创建时间</span><span>订单数</span><span>销量</span><span>操作</span></div>
            <div v-for="item in productLibraryRankingItems" :key="item.id" class="trow product-library-ranking-grid">
              <strong class="product-library-ranking-rank">#{{item.rank}}</strong>
              <div class="product-library-product-cell"><input type="checkbox" :checked="selectedProductLibraryIds.includes(item.id)" :disabled="productLibrarySelectionLoading || (selectedProductLibraryIds.length >= MAX_PRODUCT_LIBRARY_SELECTION && !selectedProductLibraryIds.includes(item.id))" :aria-label="`选择 ${item.sku || '素材'}`" @change="toggleProductLibrarySelection(item)"/><button v-if="item.image_url && !productLibraryBrokenImages.includes(item.id)" class="product-library-image" title="查看大图" :aria-label="`查看 ${item.sku} 商品大图`" @click="openImagePreview(item.image_url, item.title || item.sku)"><img :src="imageUrl(item.image_url)" :alt="item.title || item.sku" @error="productLibraryBrokenImages.push(item.id)"/></button><span v-else class="product-library-image">暂无图片</span></div>
              <span class="product-library-code" :title="item.sku">{{item.sku}}</span><span>{{item.template}}</span><span class="product-library-title" :title="item.title">{{item.title || '—'}}</span><span class="product-library-shop-data"><span v-for="shop in item.shop_data" :key="`${shop.source_id}-${shop.product_id}`">{{shop.shop_name}}-{{shop.product_id}}-{{shop.sales_quantity}}</span></span><span>{{item.material_created_by_name || ''}}</span><span>{{item.material_created_at != null ? new Date(item.material_created_at).toLocaleString() : ''}}</span><strong>{{item.order_count}}</strong><strong>{{item.sales_quantity}}</strong><button class="product-library-detail-button" type="button" title="查看详情" :aria-label="`查看 ${item.sku} 的订单详情`" @click="openProductLibraryOrders(item)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12Z"/><circle cx="12" cy="12" r="2.8"/></svg></button>
            </div>
            <div v-if="!productLibraryRankingItems.length && !productLibraryRankingLoading && !productLibraryRankingError" class="empty">{{productLibraryRankingDate ? '该榜单暂无符合条件的产品。' : user?.role==='company_admin' ? '尚未生成榜单，点击“数据统计”开始后台统计。' : '尚未生成榜单，请联系管理员进行数据统计。'}}</div>
            <footer v-if="productLibraryRankingDate" class="draft-pagination product-library-ranking-pagination"><span>共 {{productLibraryRankingTotal}} 条</span><template v-if="!productLibraryTopTabKeys.has(activeProductLibraryTab)"><label>每页 <select v-model.number="productLibraryRankingPageSize" :disabled="productLibraryRankingLoading" @change="changeProductLibraryRankingPageSize"><option v-for="size in pageSizeOptions" :key="size" :value="size">{{size}}</option></select> 条</label><button :disabled="productLibraryRankingLoading || productLibraryRankingPage===1" @click="changeProductLibraryRankingPage(productLibraryRankingPage-1)">上一页</button><span>第 {{productLibraryRankingPage}} / {{productLibraryRankingPageCount}} 页</span><button :disabled="productLibraryRankingLoading || productLibraryRankingPage===productLibraryRankingPageCount" @click="changeProductLibraryRankingPage(productLibraryRankingPage+1)">下一页</button></template></footer>
            <div v-if="productLibraryRankingLoading" class="list-refresh-overlay" role="status"><i></i><span>正在加载榜单…</span></div>
          </div>
        </div>
      </section>
      <section v-else-if="page==='miaoshou' && user?.role==='company_admin'" class="page">
          <p v-if="shopError" class="error">{{shopError}}</p>
          <div class="shop-actions"><span class="miaoshou-status" :class="company?.miaoshou_configured?'configured':'missing'">{{company?.miaoshou_configured?'妙手 API Key 已配置':'请先配置妙手 API Key'}}</span><button class="secondary" :disabled="miaoshouSaving || shopLoading" @click="openMiaoshouDialog">{{company?.miaoshou_configured?'更新 API Key':'配置 API Key'}}</button><button class="primary" :disabled="shopLoading || miaoshouSaving || !company?.miaoshou_configured" @click="loadMiaoshouShops">{{shopLoading ? '同步中…' : '↻ 同步妙手店铺'}}</button></div><section class="draft-table"><div class="thead" style="grid-template-columns:.65fr 1.2fr 1fr .75fr .7fr .9fr .9fr 1.3fr .8fr"><span>店铺 ID</span><span>店铺名称</span><span>店铺昵称</span><span>平台</span><span>站点</span><span>授权状态</span><span>授权到期</span><span>管理人员</span><span>操作</span></div><div v-for="shop in crossBorderManagedShops" :key="shop.id" class="trow" style="grid-template-columns:.65fr 1.2fr 1fr .75fr .7fr .9fr .9fr 1.3fr .8fr"><span>#{{shop.external_shop_id || shop.id}}</span><span><b>{{shop.name || '—'}}</b></span><span>{{shop.nickname || '—'}}</span><span>{{shop.platform || '—'}}</span><span>{{shop.region || '—'}}</span><span class="chip" :class="shop.auth_status ? 'blue' : 'orange'">{{shop.auth_status || '未知'}}</span><span>{{shop.auth_expires_at || '—'}}</span><span>{{shop.manager_users.length ? shop.manager_users.map((member:any)=>member.name).join('、') : '暂未分配'}}</span><span><button @click="openShopManagersDialog(shop)">分配人员</button></span></div><p v-if="!crossBorderManagedShops.length && !shopLoading" class="empty">{{company?.miaoshou_configured?'暂无已同步店铺，点击“同步妙手店铺”开始获取。':'配置妙手 API Key 后即可同步店铺。'}}</p></section>
      </section>
      <section v-else-if="page==='members' && user?.role==='company_admin'" class="page">
        <div class="section-heading"><div><span>管理本公司运营组、成员账号和每位员工独立的模型平台密钥。</span></div><div class="section-heading-actions"><button class="ghost" :disabled="memberListRefreshing" @click="refreshMemberList">{{memberListRefreshing ? '刷新中…' : '↻ 刷新'}}</button></div></div>
        <div class="section-heading operator-groups-heading"><h2>运营组</h2><button class="primary" @click="openOperatorGroupDialog()">新增运营组</button></div>
        <div class="operator-group-list">
          <MemberGroupCard v-for="group in operatorGroups" :key="group.id" :group="group" :members="operatorGroupMembers(group.id)" :role-label="memberRoleLabel" rename-label="更名" @rename="openOperatorGroupDialog(group)" @remove="deleteOperatorGroup(group)" />
          <p v-if="!operatorGroups.length" class="operator-groups-empty">暂无运营组。新增组时请选择一位已启用的普通运营担任组长。</p>
        </div>
        <div class="section-heading operator-groups-heading"><h2>美工组</h2><button class="primary" @click="openDesignGroupDialog()">新增美工组</button></div>
        <div class="operator-group-list"><MemberGroupCard v-for="group in designGroups" :key="group.id" :group="group" :members="members.filter(member=>member.design_group_id===group.id)" :role-label="memberRoleLabel" rename-label="编辑" @rename="openDesignGroupDialog(group)" @remove="deleteDesignGroup(group)" /><p v-if="!designGroups.length" class="operator-groups-empty">暂无美工组；先新增普通美工，再指定组长创建美工组。</p></div>
        <div class="section-heading company-members-heading"><h2>公司成员 <small>共 {{members.length}} 人</small></h2><div class="section-heading-actions"><button class="ghost" @click="openCompanyStorage">AI 存储设置</button><button class="primary" @click="openMemberDialog()">新增成员</button></div></div>
        <div class="ai-storage-summary"><span class="ai-storage-badge" :class="{enabled:grsaiCompanyEnabled}">{{grsaiCompanyEnabled ? '直存已启用' : '直存未启用'}}</span><span>{{grsaiCompanyId ? '公司默认库已配置' : '公司默认库未配置'}}</span></div>
        <section class="draft-table refreshable-list member-list-scroll" :aria-busy="memberListRefreshing"><div class="thead member-grid"><span>成员</span><span>用户代码</span><span>角色</span><span>所属组</span><span>邮箱</span>
          <span v-for="permission in memberPermissionDetails" :key="permission.label" class="member-permission-heading">
            {{ permission.label }}
            <button type="button" class="member-permission-info" :aria-label="'查看' + permission.label + '权限详情'"
              aria-haspopup="dialog" @click="memberPermissionDetail = permission">
              <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><circle cx="10" cy="10" r="7.5" stroke="currentColor" stroke-width="1.5"/><path d="M10 9v5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/><circle cx="10" cy="6" r="1" fill="currentColor"/></svg>
            </button>
          </span><span>使用矩阵</span><span>状态</span><span>加入时间</span><span>操作</span></div><div v-for="member in members" :key="member.id" class="trow member-grid"><span><b>{{member.name}}</b></span><span>{{member.user_code || '—'}}</span><span>{{memberRoleLabel(member)}}</span><span>{{memberIsDesigner(member) ? designGroupName(member.design_group_id) : member.group_id ? operatorGroupName(member.group_id) : '—'}}</span><span>{{member.email}}</span><span class="member-stacked-cell"><template v-if="member.role === 'member' || member.role === 'team_leader'"><span class="member-permission-status" :class="member.supply_admin ? 'configured' : 'missing'">{{member.supply_admin ? '已授予' : '未授予'}}</span><button :class="member.supply_admin ? 'negative' : 'positive'" :disabled="memberSupplyGrantSaving" :aria-label="`${member.supply_admin ? '撤销' : '授予'} ${member.name} 的货盘管理权限`" @click="toggleMemberSupplyGrant(member)">{{member.supply_admin ? '撤销权限' : '授予权限'}}</button></template><span v-else class="member-permission-status">{{member.role==='company_admin' ? '默认拥有' : '—'}}</span></span><span class="member-stacked-cell">
          <template v-if="creativeEmployeeRoles.includes(member.role)">
            <span class="member-permission-status" :class="member.creative_admin ? 'configured' : 'missing'">{{ member.creative_admin ? '已授予' : '未授予' }}</span>
            <button type="button" :class="member.creative_admin ? 'negative' : 'positive'"
              :disabled="memberCreativeGrantSaving || memberListRefreshing"
              :aria-label="`${member.creative_admin ? '撤销' : '授予'} ${member.name} 的创作管理权限`"
              @click="toggleMemberCreativeGrant(member)">{{ member.creative_admin ? '撤销权限' : '授予权限' }}</button>
          </template>
          <span v-else class="member-permission-status">{{ member.role === 'company_admin' ? '默认拥有' : '—' }}</span>
        </span><span class="member-stacked-cell"><template v-if="member.role === 'member' || member.role === 'team_leader'"><span class="member-permission-status" :class="member.title_library_admin ? 'configured' : 'missing'">{{member.title_library_admin ? '已授予' : '未授予'}}</span><button :class="member.title_library_admin ? 'negative' : 'positive'" :disabled="memberTitleGrantSaving" :aria-label="`${member.title_library_admin ? '撤销' : '授予'} ${member.name} 的标题词库管理权限`" @click="toggleMemberTitleGrant(member)">{{member.title_library_admin ? '撤销权限' : '授予权限'}}</button></template><span v-else class="member-permission-status">{{member.role==='company_admin' ? '默认拥有' : '—'}}</span></span><span class="member-stacked-cell"><template v-if="member.role==='member'||member.role==='team_leader'"><span class="member-permission-status" :class="memberMatrixGrants[member.id]?.enabled?'configured':'missing'">{{!memberMatrixGrants[member.id]?'未读取':memberMatrixGrants[member.id].enabled?'已授予':'未授予'}}</span><button :class="memberMatrixGrants[member.id]?.enabled?'negative':'positive'" :disabled="memberMatrixGrantSaving||memberListRefreshing||!memberMatrixGrants[member.id]||(!member.is_active&&!memberMatrixGrants[member.id]?.enabled)" :aria-label="`${memberMatrixGrants[member.id]?.enabled?'撤销':'授予'} ${member.name} 的使用矩阵权限`" @click="toggleMemberMatrixGrant(member)">{{memberMatrixGrants[member.id]?.enabled?'撤销权限':'授予权限'}}</button></template><span v-else class="member-permission-status">{{member.role==='company_admin'?'默认拥有':'—'}}</span></span><span class="member-stacked-cell">
          <span class="member-permission-status" :class="member.is_active ? 'configured' : 'orange'">{{ member.is_active ? '启用中' : '已停用' }}</span>
          <button v-if="['member', 'designer'].includes(member.role)" type="button" :class="member.is_active ? 'negative' : 'positive'"
            :aria-label="`${member.is_active ? '停用' : '启用'} ${member.name}`"
            @click="toggleMember(member)">{{ member.is_active ? '停用' : '启用' }}</button>
        </span><span>{{new Date(member.created_at).toLocaleDateString()}}</span><span class="member-row-actions"><template v-if="['member','team_leader','designer','design_leader'].includes(member.role)"><button @click="openMemberDialog(member)">编辑</button></template><span class="member-ai-entry"><button type="button" class="member-ai-button" @click="openMemberStorage(member)">AI 配置</button></span></span></div><p v-if="!members.length && !memberListRefreshing" class="empty">暂无公司成员。</p><div v-if="memberListRefreshing" class="list-refresh-overlay" role="status"><i></i><span>正在刷新列表…</span></div></section>

        <Teleport to="body">
          <div v-if="memberPermissionDetail" class="modal-backdrop" @click.self="closeMemberPermissionDetail">
            <section v-dialog-focus="{ close: closeMemberPermissionDetail }" class="modal-card member-permission-dialog"
              role="dialog" aria-modal="true" aria-labelledby="member-permission-detail-title">
              <button type="button" class="modal-close" aria-label="关闭权限详情" @click="closeMemberPermissionDetail">×</button>
              <h2 id="member-permission-detail-title">{{ memberPermissionDetail.label }}权限</h2>
              <p>公司管理员默认拥有，可授予{{ memberPermissionDetail.eligible }}。</p>
              <ul>
                <li v-for="action in memberPermissionDetail.actions" :key="action">{{ action }}</li>
              </ul>
            </section>
          </div>
        </Teleport>
      </section>
      <TKMatrix v-else-if="page==='shops'" :token="token" :user="user" @unauthorized="logout" @access-change="matrixAuthorized=$event" />
      <section v-else-if="page==='tiktok-catalogs' && user?.role==='company_admin'" class="page category-catalog-page">
        <div class="section-heading"><div><span>按平台、店铺类型与站点管理批量上传模板；上传文件会由对应解析器验证。</span></div><div class="section-heading-actions"><button class="ghost" :disabled="tiktokCatalogListRefreshing" @click="refreshTiktokCatalogList">{{tiktokCatalogListRefreshing ? '刷新中…' : '↻ 刷新'}}</button><button class="primary" @click="openTiktokCatalogCreateDialog">新增类目</button></div></div>
        <div class="catalog-type-tabs"><button :class="{active:tiktokCatalogTypeTab==='tiktok_local'}" @click="tiktokCatalogTypeTab='tiktok_local'">tk本土店</button><button :class="{active:tiktokCatalogTypeTab==='tiktok_cross_border'}" @click="tiktokCatalogTypeTab='tiktok_cross_border'">tk跨境店</button><button :class="{active:tiktokCatalogTypeTab==='shopee_basic'}" @click="tiktokCatalogTypeTab='shopee_basic'">Shopee</button></div>
        <label class="catalog-site-filter">站点筛选 <select v-model="tiktokCatalogSiteFilter"><option value="">全部站点</option><option v-for="site in categorySites" :key="site.code" :value="site.code">{{site.name}}</option></select></label>
        <p v-if="tiktokCatalogError" class="error">{{tiktokCatalogError}}</p>
        <div class="draft-table refreshable-list" :aria-busy="tiktokCatalogListRefreshing"><div class="thead tiktok-catalog-grid"><span>类目库名称</span><span>店铺类型</span><span>站点</span><span>模板版本</span><span>来源文件</span><span>类目数</span><span>更新时间</span><span>操作</span></div><div v-for="catalog in activeTiktokCatalogs" :key="catalog.id" class="trow tiktok-catalog-grid"><span><b>{{catalog.name}}</b></span><span>{{tiktokCatalogTypeLabel(catalog.template_type)}}</span><span><select :value="catalog.site" :aria-label="`${catalog.name}站点`" :disabled="tiktokCatalogLoading" @change="changeTiktokCatalogSite(catalog,$event)"><option v-for="site in categorySites" :key="site.code" :value="site.code">{{site.name}}</option></select></span><span>{{catalog.template_version || '—'}}</span><span>{{catalog.source_filename}}</span><span>{{catalog.category_count}}</span><span>{{new Date(catalog.updated_at).toLocaleString()}}</span><span class="tiktok-catalog-actions"><button v-if="catalog.template_type!=='shopee_basic'" @click="openTiktokCatalogDetail(catalog)">属性设置</button><button class="negative" :disabled="tiktokCatalogLoading" @click="deleteTiktokCatalog(catalog)">删除</button></span></div><p v-if="!activeTiktokCatalogs.length && !tiktokCatalogListRefreshing" class="empty">暂无{{tiktokCatalogTypeLabel(tiktokCatalogTypeTab)}}类目库，请先点击“新增类目”导入平台模板。</p><div v-if="tiktokCatalogListRefreshing" class="list-refresh-overlay" role="status"><i></i><span>正在刷新列表…</span></div></div>
      </section>
    </section>
  </main>
  <div v-if="materialSettingKind" class="modal-backdrop" @click.self="closeMaterialSetting">
    <section v-dialog-focus="{close:closeMaterialSetting,busy:materialSettingSaving}" class="modal-card material-setting-dialog" role="dialog" aria-modal="true" aria-labelledby="material-setting-title">
      <button type="button" class="modal-close" :disabled="materialSettingSaving" aria-label="关闭批量设置弹窗" @click="closeMaterialSetting">×</button>
      <h2 id="material-setting-title">{{materialSettingTitle}}</h2>
      <p>将为已选的 {{materialSettingAssetIds.length}} 张素材{{materialSettingTitle}}。</p>
      <form @submit.prevent="confirmMaterialSetting">
        <label v-if="materialSettingKind==='infringement'">侵权状态<select v-model="materialInfringementTarget" aria-label="侵权状态" :disabled="materialSettingSaving" @change="materialSettingError=''"><option :value="null" disabled>请选择侵权状态</option><option :value="true">侵权</option><option :value="false">不侵权</option></select></label>
        <template v-else>
          <label>效果图分类<select v-model="materialStyleTargetId" aria-label="效果图分类" :disabled="materialSettingSaving || materialStylesLoading" @change="materialSettingError=''"><option v-for="option in materialSettingStyleOptions" :key="option.value ?? 'ungrouped'" :value="option.value">{{option.label}}</option></select></label>
          <p v-if="!materialSettingTemplateId" class="material-setting-hint">所选素材跨模板，仅支持设为未分组。</p>
        </template>
        <p v-if="materialSettingError" class="error modal-error" role="alert">{{materialSettingError}}</p>
        <div class="modal-actions"><button type="button" class="ghost" :disabled="materialSettingSaving" @click="closeMaterialSetting">取消</button><button type="submit" class="primary" :disabled="materialSettingSaving || (materialSettingKind==='infringement' ? materialInfringementTarget===null : materialStylesLoading)">{{materialSettingSaving ? '保存中…' : '确认保存'}}</button></div>
      </form>
    </section>
  </div>
  <div v-if="materialCollectionDetail" class="modal-backdrop" @click.self="materialCollectionDetail=null"><section v-dialog-focus="{close:()=>{materialCollectionDetail=null}}" class="modal-card" role="dialog" aria-modal="true" aria-labelledby="collection-detail-title"><h2 id="collection-detail-title">素材采集来源</h2><p>来源公司：{{materialCollectionDetail.collection_source.source_company_name}}</p><p>来源库：{{materialCollectionDetail.collection_source.source_library==='material'?'素材库':'产品库'}}</p><p>原 SKU：{{materialCollectionDetail.collection_source.source_sku || '无 SKU'}}</p><p>采集时间：{{new Date(materialCollectionDetail.collection_source.collected_at).toLocaleString()}}</p><p>本公司 SKU：{{materialCollectionDetail.sku}}</p></section></div>
  <div v-if="showMaterialImportDialog" class="modal-backdrop" @click.self="!materialImportSaving && (showMaterialImportDialog=false)"><section class="modal-card material-draft-dialog claim-materials-dialog material-import-dialog" @scroll.capture="materialHoverPreview=null" role="dialog" aria-modal="true" aria-labelledby="material-import-title"><button class="modal-close" :disabled="materialImportSaving" aria-label="关闭导入弹窗" @click="showMaterialImportDialog=false">×</button><h2 id="material-import-title">导入素材</h2><p>新链接默认选中；勾选已存在的链接表示仍创建新素材和新 SKU，图片共用已保存文件。</p><label>产品模板<TemplateSelect v-model="materialImportTemplateId" :disabled="materialImportSaving" @change="materialImportError=''" :templates="templates"/></label><div class="material-import-toolbar"><button class="secondary" :disabled="materialImportSaving" @click="materialImportItems.forEach(item => item.selected=true)">全选</button><button class="secondary" :disabled="materialImportSaving" @click="materialImportItems.forEach(item => item.selected=false)">取消全选</button><InfringementActions :disabled="!materialImportSelectedCount || materialImportSaving" @set="setImportInfringement"/></div><div class="material-style-actions"><StyleSelect v-model="importStyleTargetId" :styles="materialStyles" :template-id="materialImportTemplateId" :disabled="materialImportSaving || materialStylesLoading"/><button type="button" class="secondary" :disabled="!materialImportSelectedCount || !materialImportTemplateId || materialStylesLoading || materialImportSaving" @click="applySelectedStyle(materialImportItems,importStyleTargetId)">应用到选中图片</button></div><strong class="material-import-count">共 {{materialImportItems.length}} 张 · 已选 {{materialImportSelectedCount}} 张</strong><div class="material-pending-head" aria-hidden="true"><span></span><span>图片</span><span>图片链接</span><span>效果图分类</span><span>侵权状态</span></div><ul class="material-pending-list" aria-label="待导入图片">
    <li v-for="item in materialImportItems" :key="item.url" class="material-pending-row" :class="{selected:item.selected}">
      <input v-model="item.selected" type="checkbox" :disabled="materialImportSaving" :aria-label="`选择图片 ${item.url}`"/>
      <img v-if="!item.failed" :src="item.url" alt="待导入图片" loading="lazy" class="material-pending-thumbnail" tabindex="0" @pointerenter="showMaterialHoverPreview($event,item.url,'待导入图片')" @pointerleave="materialHoverPreview=null" @focus="showMaterialHoverPreview($event,item.url,'待导入图片')" @blur="materialHoverPreview=null" @error="item.failed=true;materialHoverPreview=null"/>
      <span v-else class="material-pending-image-error">图片预览失败<br/>仍可导入此链接</span>
      <div class="material-pending-info"><b>{{item.exists ? '已存在 · 勾选仍创建新 SKU' : '新素材'}}</b><small :title="item.url">{{item.url}}</small></div><span class="material-style-badge material-pending-style" :class="{ungrouped:!item.style_id}" :title="materialStyleLabels.get(item.style_id ?? 0) || '未分组'">{{materialStyleLabels.get(item.style_id ?? 0) || '未分组'}}</span>
      <InfringementToggle v-model="item.is_infringing" :disabled="materialImportSaving"/>
    </li>
  </ul><p v-if="materialImportError" class="error material-draft-error" role="alert">{{materialImportError}}</p><div class="modal-actions"><button class="ghost" :disabled="materialImportSaving" @click="showMaterialImportDialog=false">取消</button><button class="primary" :disabled="materialImportSaving" @click="confirmMaterialImport">{{materialImportSaving ? '导入中…' : `确认导入（${materialImportSelectedCount}）`}}</button></div></section></div>
  <div v-if="showBatchClaimDialog" class="modal-backdrop" @click.self="!batchClaiming && (showBatchClaimDialog=false)">
    <section class="modal-card batch-claim-dialog" @scroll="batchClaimHoverPreview=null">
      <button class="modal-close" :disabled="batchClaiming" @click="showBatchClaimDialog=false">×</button>
      <h2>批量审核</h2>
      <p>审核任务与图片；选中的图片表示采用，否则废弃。</p>
      <div v-if="batchClaimLoading" class="empty">正在加载任务结果…</div>
      <template v-else>
        <button type="button" class="ghost batch-claim-select-all" :disabled="batchClaiming || aiPreparationRunning || !batchClaimItems.length" @click="toggleAllBatchClaimImages">{{allBatchClaimImagesSelected ? '全部取消' : '全选'}}</button>
        <InfringementActions :disabled="!selectedBatchClaimImages.size || batchClaiming || aiPreparationRunning" @set="setBatchClaimInfringement"/><div class="batch-claim-table">
          <table aria-label="AI 图片批量审核">
            <colgroup><col class="batch-claim-task-column"/><col/><col class="batch-claim-infringement-column"/></colgroup>
            <thead><tr><th scope="col">任务</th><th scope="col">图</th><th scope="col">是否侵权</th></tr></thead>
            <tbody v-for="group in groupedBatchClaimItems" :key="group.taskId">
              <tr v-for="(url,index) in group.urls" :key="url" class="batch-claim-row">
                <th v-if="index===0" scope="rowgroup" :rowspan="group.urls.length">{{group.taskLabel}}</th>
                <td><button type="button" class="batch-claim-image" :class="{selected:selectedBatchClaimImages.has(batchClaimImageKey(group.taskId,url))}" :disabled="batchClaiming || aiPreparationRunning || !candidateSelectable(url)" :aria-pressed="selectedBatchClaimImages.has(batchClaimImageKey(group.taskId,url))" :aria-label="`采用${group.taskLabel}结果图 ${index+1}`" @click="toggleBatchClaimImage(group.taskId,url)" @pointerenter="showBatchClaimHoverPreview($event,url,`${group.taskLabel} 结果图 ${index+1}`)" @pointerleave="batchClaimHoverPreview=null" @focus="showBatchClaimHoverPreview($event,url,`${group.taskLabel} 结果图 ${index+1}`)" @blur="batchClaimHoverPreview=null">
                  <img :src="imageUrl(url)" :alt="`${group.taskLabel} 结果图 ${index+1}`"/>
                </button><small>{{candidateStatusText(url)}}</small></td>
                <td><InfringementToggle :model-value="!!batchClaimInfringement[batchClaimImageKey(group.taskId,url)]" :disabled="batchClaiming || aiPreparationRunning" @update:model-value="batchClaimInfringement[batchClaimImageKey(group.taskId,url)]=$event"/></td>
              </tr>
            </tbody>
          </table>
          <p v-if="!groupedBatchClaimItems.length" class="empty">没有待审核任务。</p>
        </div>
      </template>
      <footer class="image-review-footer">
        <AIImagePreparationPanel v-if="aiReviewContext?.kind==='claim' && (aiPreparationProgress || aiPreparationBusy || aiPreparationError)" :progress="aiPreparationProgress" :busy="aiPreparationRunning" :continue-review="batchClaiming" :error="aiPreparationError" @retry="retryImagePreparation" @adjust="adjustImagePreparation" @background="backgroundImagePreparation"/>
        <div class="modal-actions"><button class="ghost" :disabled="batchClaiming" @click="showBatchClaimDialog=false">取消</button><button class="primary" :disabled="batchClaimLoading || batchClaiming || aiPreparationRunning || (aiReviewContext?.kind==='claim' && aiPreparationFailed) || !groupedBatchClaimItems.length" @click="confirmBatchClaim">{{batchClaiming ? '正在保存图片…' : '确认审核'}}</button></div>
      </footer>
    </section>
  </div>
  <Teleport to="body">
    <div v-if="showBatchClaimDialog && batchClaimHoverPreview" class="batch-claim-hover-preview" :style="{left:`${batchClaimHoverPreview.left}px`,top:`${batchClaimHoverPreview.top}px`,width:`${batchClaimHoverPreview.width}px`,height:`${batchClaimHoverPreview.height}px`}">
      <img :src="batchClaimHoverPreview.url" :alt="batchClaimHoverPreview.alt"/>
    </div>
  </Teleport>
  <div v-if="showMiaoshouPublishDialog" class="modal-backdrop" @click.self="!miaoshouPublishing && (showMiaoshouPublishDialog=false)"><section class="modal-card"><button class="modal-close" :disabled="miaoshouPublishing" @click="showMiaoshouPublishDialog=false">×</button><h2>{{miaoshouPublishDraftIds.length > 1 ? '批量发布至妙手' : '发布至妙手'}}</h2><p>将 {{miaoshouPublishDraftIds.length}} 条商品发布到妙手公共采集箱、认领至 TikTok 采集箱，并分配给下方店铺。</p><label>分配店铺 <b class="required">*</b><select v-model="miaoshouPublishShopId" :disabled="miaoshouPublishing"><option :value="null" disabled>请选择店铺</option><option v-for="shop in miaoshouAssignableShops" :key="shop.id" :value="shop.id">{{shop.name}}（#{{shop.external_shop_id}}）</option></select><small>仅显示您有管理权限的妙手同步店铺。</small></label><div v-if="miaoshouPublishing || miaoshouPublishCompleted" class="batch-claim-progress"><span>发布进度 {{miaoshouPublishCompleted}} / {{miaoshouPublishDraftIds.length}}<b v-if="miaoshouPublishFailed"> · 失败 {{miaoshouPublishFailed}}</b></span><progress :max="miaoshouPublishDraftIds.length || 1" :value="miaoshouPublishCompleted"></progress></div><div class="modal-actions"><button class="ghost" :disabled="miaoshouPublishing" @click="showMiaoshouPublishDialog=false">取消</button><button class="primary" :disabled="miaoshouPublishing || !miaoshouPublishShopId" @click="confirmMiaoshouPublish">{{miaoshouPublishing ? `发布中 ${miaoshouPublishCompleted}/${miaoshouPublishDraftIds.length}` : miaoshouPublishFailed ? '重试发布' : '确认并发布'}}</button></div></section></div>
  <div v-if="showTaskDetailDialog && viewingTask?.task_type==='sku_image'" class="modal-backdrop" @click.self="showTaskDetailDialog=false">
    <section class="modal-card material-draft-dialog">
      <button class="modal-close" @click="showTaskDetailDialog=false">×</button>
      <h2>任务详情 #{{viewingTask.id}}</h2>
      <p>{{viewingTask.parameters?.task_type || 'SKU图'}} · {{viewingTask.template_name || '历史模板已删除'}}</p>
      <div class="task-detail-materials">
        <section class="draft-edit-section">
          <strong>印花图</strong>
          <div v-if="viewingTask.parameters?.print_urls?.length" class="material-draft-preview-images task-detail-thumbnails">
            <button v-for="url in viewingTask.parameters.print_urls" :key="url" type="button" @click="openImagePreview(url, '印花图')">
              <img :src="imageUrl(url)" alt="印花图"/>
            </button>
          </div>
          <p v-else>未保留印花图。</p>
        </section>
        <section v-if="viewingTask.parameters?.white_image_url" class="draft-edit-section">
          <strong>产品白底图</strong>
          <div class="material-draft-preview-images task-detail-thumbnails">
            <button type="button" @click="openImagePreview(viewingTask.parameters.white_image_url, viewingTask.parameters.white_image_name || '产品白底图')">
              <img :src="imageUrl(viewingTask.parameters.white_image_url)" :alt="viewingTask.parameters.white_image_name || '产品白底图'"/>
            </button>
          </div>
        </section>
      </div>
      <section class="draft-edit-section">
        <strong>模型</strong>
        <p>
          {{viewingTask.provider === 'grsai' ? 'Grsai' : viewingTask.provider || '默认模型'}} <span v-if="viewingTask.provider_model">· {{viewingTask.provider_model}}</span>
        </p>
      </section>
      <section class="draft-edit-section">
        <strong>创作参数</strong>
        <p>画面比例：{{viewingTask.parameters?.ratio || '—'}} · 清晰度：{{viewingTask.parameters?.quality || '—'}}</p>
      </section>
      <section v-if="viewingTask.material_style" class="draft-edit-section">
        <strong>效果图分类</strong>
        <p class="task-detail-text">{{ viewingTask.material_style.name }}</p>
      </section>
      <section class="draft-edit-section">
        <strong>创作要求</strong>
        <p class="task-detail-text">{{viewingTask.parameters?.private_creative_configuration ? '个人创作配置已隐藏' : viewingTask.parameters?.creative_requirement || '未填写'}}</p>
      </section>
      <section v-if="viewingTask.parameters?.second_stage" class="draft-edit-section">
        <strong>第一段生图</strong>
        <p class="provider-task-id task-detail-external-id">
          <span>外部任务 ID：</span>
          <code>{{viewingTask.first_stage_result?.provider_task_id || '—'}}</code>
          <button v-if="viewingTask.first_stage_result?.provider_task_id" type="button" class="copy-icon-button"
            title="复制外部任务 ID" aria-label="复制第一段外部任务 ID" @click="copyProviderTaskId(viewingTask.first_stage_result.provider_task_id)">⧉</button>
        </p>
        <div class="task-detail-subheading">结果图</div>
        <div v-if="viewingTask.first_stage_result?.image_url && !firstStagePreviewUnavailable" class="material-draft-preview-images task-detail-thumbnails">
          <button type="button" @click="openImagePreview(viewingTask.first_stage_result.image_url, '第一段结果图')">
            <img :src="imageUrl(viewingTask.first_stage_result.image_url)" alt="第一段结果图" @error="firstStagePreviewUnavailable=true"/>
          </button>
        </div>
        <p v-else>{{firstStagePreviewUnavailable ? '第一段结果图已不可用' : '暂无第一段结果图'}}</p>
      </section>
      <section v-if="viewingTask.parameters?.second_stage" class="draft-edit-section">
        <strong>二段生图</strong>
        <div class="task-detail-subheading">提示词</div>
        <p class="task-detail-text">{{viewingTask.parameters.second_stage.prompt}}</p>
        <div v-if="viewingTask.parameters.second_stage.references?.length" class="material-draft-preview-images task-detail-thumbnails">
          <figure v-for="reference in viewingTask.parameters.second_stage.references" :key="reference.library" class="task-detail-reference">
            <figcaption class="task-detail-subheading">{{printFitReferenceLibraries.find(item => item.library === reference.library)?.label ?? '参考图'}}</figcaption>
            <button type="button" @click="openImagePreview(reference.url, reference.name)">
              <img :src="imageUrl(reference.url)" :alt="reference.name"/>
            </button>
          </figure>
        </div>
      </section>
      <section class="draft-edit-section">
        <strong>任务信息</strong>
        <p>状态：<span class="chip" :class="taskStatusClass(viewingTask.status)">{{taskStatusLabel[viewingTask.status] || viewingTask.status || '—'}}</span> · {{viewingTask.parameters?.print_urls?.length || 0}} 张印花 · 已提交 {{viewingTask.submit_attempts || 0}} 次</p>
        <p v-if="viewingTask.generation_stage !== 'fit' || !viewingTask.parameters?.second_stage" class="provider-task-id task-detail-external-id">
          <span>{{viewingTask.generation_stage === 'final' ? '第二段外部任务 ID' : '外部任务 ID'}}：</span>
          <code>{{viewingTask.provider_task_id || '—'}}</code>
          <button v-if="viewingTask.provider_task_id" type="button" class="copy-icon-button" title="复制外部任务 ID"
            :aria-label="viewingTask.generation_stage === 'final' ? '复制第二段外部任务 ID' : '复制外部任务 ID'"
            @click="copyProviderTaskId(viewingTask.provider_task_id)">⧉</button>
        </p>
        <p v-if="viewingTask.failure_reason" :class="{error:viewingTask.status==='failed'}">{{viewingTask.failure_reason}}</p>
      </section>
      <section class="draft-edit-section">
        <strong>生成结果</strong>
        <TaskResultGallery :tasks="[viewingTask]" :token="token" :batch-review="false" show-print-source
          @preview="(url, label) => openImagePreview(url, label || '生成结果')" @changed="refreshReviewedTasks" />
      </section>
      <div class="modal-actions"><button class="primary" @click="showTaskDetailDialog=false">关闭</button></div>
    </section>
  </div>
  <div v-if="pendingCreativeSubmission" class="modal-backdrop" @click.self="closeCreativeConfirmation">
    <section v-dialog-focus="{ close: closeCreativeConfirmation }" class="modal-card creative-confirmation"
      role="dialog" aria-modal="true" aria-labelledby="creative-confirmation-title">
      <h2 id="creative-confirmation-title">确认印花贴合</h2>
      <dl class="creative-confirmation-fields">
        <div v-for="field in pendingCreativeSubmission.fields" :key="field.label">
          <dt>{{ field.label }}</dt>
          <dd>{{ field.value }}</dd>
        </div>
      </dl>
      <p v-if="pendingCreativeSubmission.parameters.second_stage">确认后将按白底图和二段参考图创建或复用效果图分类。每张印花创建一条任务，调用两次生图。</p>
      <div class="modal-actions">
        <button type="button" class="secondary" @click="closeCreativeConfirmation">返回修改</button>
        <button type="button" class="primary" @click="createTask">确认开始</button>
      </div>
    </section>
  </div>
  <div v-if="showCreativeAssetsDialog" class="modal-backdrop" @click.self="showCreativeAssetsDialog=false">
    <section class="modal-card asset-dialog">
      <button class="modal-close" @click="showCreativeAssetsDialog=false">×</button>
      <h2>印花图素材</h2>
      <div class="asset-summary">
        <span>共 {{creativeAssets.length}} 项，已就绪 {{creativeUploadedCount}} 项，已跳过 {{creativeSkippedCount}} 项</span>
        <label class="add-assets">＋ 继续上传<input type="file" multiple accept="image/png,image/jpeg,image/webp" @change="onCreativeAssetChange"/></label>
      </div>
      <div class="asset-dialog-heading">
        <div><h3>印花图</h3><span>{{creativeAssets.length}} / {{maxCreativeAssets}}</span></div>
        <button @click="clearCreativeAssets">清空</button>
      </div>
      <p class="asset-status">最多 {{maxCreativeAssets}} 张，损坏图片会自动跳过。直传中断后再次提交会继续未完成项；替换坏图请先删除，再重新添加。</p>
      <div class="asset-list">
        <article v-for="asset in creativeAssets" :key="asset.id" class="asset-row" :class="{'asset-skipped':asset.skippedReason}">
          <span v-if="asset.skippedReason" class="asset-broken-preview" aria-label="图片损坏">损坏</span>
          <img v-else :src="asset.preview" :alt="asset.name"/>
          <div>
            <strong>{{asset.name}}</strong>
            <p v-if="asset.file">
              <span>{{asset.skippedReason ? '已跳过：图片损坏' : asset.uploadedUrl ? '已直传' : '待上传'}}</span>{{(asset.file.size / 1024).toFixed(1)}}KB
            </p>
            <p v-else>来自创作素材</p>
            <p v-if="asset.skippedReason" class="asset-skip-reason">{{asset.skippedReason}}</p>
          </div>
          <button class="asset-delete" title="删除" @click="removeCreativeAsset(asset.id)">×</button>
        </article>
        <p v-if="!creativeAssets.length" class="asset-empty">暂未添加印花图。</p>
      </div>
    </section>
  </div>
  <div v-if="resourceEditorType" v-dialog-focus="{close:closeResourceEditor,busy:personalResourceSaving}" class="modal-backdrop" @click.self="closeResourceEditor">
    <section class="modal-card creative-resource-dialog" role="dialog" aria-modal="true" aria-labelledby="creative-resource-editor-title">
      <button type="button" class="modal-close" aria-label="关闭资源编辑" :disabled="personalResourceSaving" @click="closeResourceEditor">×</button>
      <h2 id="creative-resource-editor-title">{{resourceEditorTitle}}</h2>
      <form @submit.prevent="saveResourceEditor">
        <fieldset :disabled="personalResourceSaving">
          <label v-if="user?.role==='company_admin' && !editingWhiteImage && !editingPersonalPrompt">所属成员 <b>*</b><select v-model="resourceEditorUserId"><option v-for="owner in resourceOwners" :key="owner.id" :value="owner.id">{{owner.name}}</option></select></label>
          <template v-if="resourceEditorType==='white-images'">
            <label>产品模板 <b>*</b><TemplateSelect v-model="whiteImageForm.template_id" :disabled="Boolean(editingWhiteImage)" :templates="templates"/></label>
            <label>名称 <b>*</b><input v-model="whiteImageForm.name" maxlength="80" placeholder="例如：正面白底图"/></label>
            <label v-if="!editingWhiteImage">图片 <b>*</b><input type="file" accept="image/png,image/jpeg,image/webp" @change="onWhiteImageFileChange"/><small>JPG、PNG、WebP，最大 3MB</small></label>
            <div v-else class="resource-readonly-image"><span>图片（仅预览）</span><img class="resource-image-preview" :src="imageUrl(editingWhiteImage.image_url)" :alt="editingWhiteImage.name"/><small>编辑时仅支持修改名称，效果图分类名称同步更新。</small></div>
          </template>
          <template v-else>
            <label>产品模板 <b>*</b><TemplateSelect v-model="personalPromptForm.template_id" :disabled="Boolean(editingPersonalPrompt)" :templates="templates"/></label>
            <label>名称 <b>*</b><input v-model="personalPromptForm.name" maxlength="80" :placeholder="personalPromptForm.stage==='second' ? '例如：街景自然光' : '例如：自然布料贴合'"/></label>
            <label>{{promptEditorLabel}} <b>*</b><textarea v-model="personalPromptForm.content" maxlength="1000" rows="6" :placeholder="personalPromptForm.stage==='second' ? '描述场景、光线及需要保留的商品细节' : '描述印花贴合方式、细节和光影'"></textarea></label>
          </template>
          <p v-if="resourceEditorError" class="error" role="alert">{{resourceEditorError}}</p>
          <div class="modal-actions"><button type="button" class="ghost" @click="closeResourceEditor">取消</button><button type="submit" class="primary">{{personalResourceSaving ? '保存中…' : '保存'}}</button></div>
        </fieldset>
      </form>
    </section>
  </div>
  <div v-if="showBatchMainImageDialog" class="modal-backdrop" @click.self="!batchMainImageSaving && (showBatchMainImageDialog=false)">
    <section class="modal-card batch-carousel-dialog">
      <button class="modal-close" :disabled="batchMainImageSaving" @click="showBatchMainImageDialog=false">×</button>
      <h2>批量制作主图</h2>
      <p>已选择 {{selectedDrafts.length}} 条草稿；随机参考最多 3 张，手动选择每条最多 9 张。</p>
      <div class="reference-mode-tabs" role="tablist">
        <button type="button" role="tab" :class="{active:batchMainImageReferenceMode==='random_carousel'}" :aria-selected="batchMainImageReferenceMode==='random_carousel'" @click="batchMainImageReferenceMode='random_carousel'"><i class="reference-mode-icon">🎲</i><b>随机选择最多 3 张轮播图</b><small>无轮播图的草稿自动使用 SKU 图</small></button>
        <button type="button" role="tab" :class="{active:batchMainImageReferenceMode==='random_sku'}" :aria-selected="batchMainImageReferenceMode==='random_sku'" @click="batchMainImageReferenceMode='random_sku'"><i class="reference-mode-icon">🎲</i><b>随机选择最多 3 张 SKU 图</b><small>从每条草稿的原始 SKU 图中随机挑选</small></button>
        <button type="button" role="tab" :class="{active:batchMainImageReferenceMode==='manual'}" :aria-selected="batchMainImageReferenceMode==='manual'" @click="batchMainImageReferenceMode='manual'"><i class="reference-mode-icon">👆</i><b>手动选择参考图</b><small>轮播图和 SKU 图可混选，每条最多 9 张</small></button>
      </div>
      <section class="batch-carousel-list">
        <article v-for="draft in selectedDrafts" :key="draft.id" class="batch-carousel-draft">
          <header><b>#{{draft.id}}</b><span :title="draft.title">{{draft.title}}</span><small>{{batchMainImageReferenceMode==='manual' ? `${(batchMainImageSelections[draft.id] || []).length} / 9 已选` : `${Math.min(3,batchMainImageReferenceItems(draft).length)} 张随机参考图`}}</small></header>
          <template v-if="batchMainImageReferenceMode==='manual'">
            <div class="main-reference-row"><strong>轮播图</strong><div class="batch-carousel-skus"><button v-for="item in mainCarouselItems(draft)" :key="item.image_url" type="button" :disabled="(batchMainImageSelections[draft.id] || []).length>=9 && !(batchMainImageSelections[draft.id] || []).includes(item.image_url)" :class="{selected:(batchMainImageSelections[draft.id] || []).includes(item.image_url)}" @click="toggleBatchMainImageReference(draft.id,item.image_url)"><img :src="imageUrl(item.image_url)" :alt="item.sku || '轮播图'"/><i>{{item.sku || '轮播图'}}</i></button><p v-if="!mainCarouselItems(draft).length" class="empty">暂无轮播图</p></div></div>
            <div class="main-reference-row"><strong>SKU 图</strong><div class="batch-carousel-skus"><button v-for="item in mainSkuItems(draft)" :key="item.image_url" type="button" :disabled="(batchMainImageSelections[draft.id] || []).length>=9 && !(batchMainImageSelections[draft.id] || []).includes(item.image_url)" :class="{selected:(batchMainImageSelections[draft.id] || []).includes(item.image_url)}" @click="toggleBatchMainImageReference(draft.id,item.image_url)"><img :src="imageUrl(item.image_url)" :alt="item.sku || 'SKU 图'"/><i>{{item.sku || 'SKU 图'}}</i></button><p v-if="!mainSkuItems(draft).length" class="empty">暂无 SKU 图</p></div></div>
          </template>
          <div v-else class="main-reference-row"><strong>{{batchMainImageEffectiveMode(draft)==='random_sku' ? 'SKU 图' : '轮播图'}}</strong><small v-if="batchMainImageReferenceMode==='random_carousel' && batchMainImageEffectiveMode(draft)==='random_sku'">无轮播图，已自动切换到随机 SKU 图</small><div class="batch-carousel-skus"><button v-for="item in batchMainImageReferenceItems(draft)" :key="item.image_url" type="button" disabled><img :src="imageUrl(item.image_url)" :alt="item.sku || '参考图'"/><i>{{item.sku || '参考图'}}</i></button><p v-if="!batchMainImageReferenceItems(draft).length" class="empty">暂无可用参考图</p></div></div>
        </article>
      </section>
      <section class="batch-carousel-params"><label>创作要求<textarea v-model="batchMainImageParams.prompt" rows="2" maxlength="1000" placeholder="请输入首图创作要求"/></label><div><label>AI 模型<select v-model="batchMainImageParams.provider"><option v-for="provider in availableAiProviders" :key="provider.provider" :value="provider.provider">{{provider.display_name}} · {{provider.model}}</option></select></label><label>比例<select v-model="batchMainImageParams.ratio" :disabled="providerUsesFixedSquare(batchMainImageParams.provider)"><option>1:1</option><option>3:4</option></select></label><label>清晰度<select v-model="batchMainImageParams.quality"><option>1K</option></select></label></div></section>
      <div class="modal-actions"><button class="ghost" :disabled="batchMainImageSaving" @click="showBatchMainImageDialog=false">取消</button><button class="primary" :disabled="batchMainImageSaving" @click="createBatchMainImageTasks">{{batchMainImageSaving?'创建中…':'开始创作主图'}}</button></div>
    </section>
  </div>
  <div v-if="showBatchImageReviewDialog" class="modal-backdrop" @click.self="!batchImageReviewSaving && (showBatchImageReviewDialog=false)"><section class="modal-card batch-image-review-dialog"><button class="modal-close" :disabled="batchImageReviewSaving" @click="showBatchImageReviewDialog=false">×</button><h2>批量审核{{batchImageReviewType==='carousel' ? '轮播图' : '首图'}}</h2><p>每条草稿至少选择一张候选图即可确认并进入下一阶段。</p><div v-if="batchImageReviewLoading" class="empty">正在加载候选图…</div><template v-else><div class="batch-review-toolbar"><strong>已选 {{batchReviewChosenTasks()}} / {{batchReviewTotalTasks()}} 个任务</strong><button class="secondary" @click="selectAllBatchReviewTasks()">{{batchImageReviewType==='carousel' ? '所有任务选全部' : '所有任务选首张'}}</button></div><section class="batch-review-list"><article v-for="draft in batchImageReviewDrafts" :key="draft.id" class="batch-review-draft"><header><div><b>#{{draft.id}}</b><span :title="draft.title">{{draft.title}}</span><small>{{batchReviewSelectedCount(draft)}} / {{batchReviewTasks(draft).length}} 已选</small></div><span><button class="ghost" @click="selectAllBatchReviewTasks(draft)">{{batchImageReviewType==='carousel' ? '本草稿选全部' : '本草稿选首张'}}</button><button class="ghost" @click="clearBatchReviewDraft(draft)">清除</button></span></header><div v-for="task in batchReviewTasks(draft)" :key="task.id" class="batch-review-task"><strong>{{batchImageReviewType==='carousel' ? `SKU：${task.parameters?.source_sku || '—'}` : `首图任务 #${task.id}`}}</strong><div><button v-for="url in task.result_urls" :key="url" type="button" :class="{selected:(batchImageReviewSelections[task.id] || []).includes(url)}" :disabled="batchImageReviewSaving || aiPreparationRunning || !candidateSelectable(url)" @click="toggleBatchReviewResult(task,url)"><img :src="imageUrl(url)" alt="候选图"/><small>{{candidateStatusText(url)}}</small><i v-if="(batchImageReviewSelections[task.id] || []).includes(url)">✓</i></button></div></div><p v-if="!batchReviewTasks(draft).length" class="empty">该草稿暂无可审核的候选图。</p></article></section><div class="batch-review-footer image-review-footer"><AIImagePreparationPanel v-if="aiReviewContext?.kind==='review' && (aiPreparationProgress || aiPreparationBusy || aiPreparationError)" :progress="aiPreparationProgress" :busy="aiPreparationRunning" :continue-review="aiPreparationBusy" :submitting="aiPreparationSubmitting" :error="aiPreparationError" @retry="retryImagePreparation" @adjust="adjustImagePreparation" @background="backgroundImagePreparation"/><div v-if="batchImageReviewType==='carousel'" class="carousel-confirm-next-step"><small>已选择图片的草稿下一步</small><label><input v-model="batchCarouselReviewNextStage" type="radio" value="main_image_pending"/>进入首图创作</label><label><input v-model="batchCarouselReviewNextStage" type="radio" value="ready_to_publish"/>直接到待发布</label></div><small v-else>已选择图片的草稿将进入待发布。</small><div class="modal-actions"><button class="ghost" :disabled="batchImageReviewSaving" @click="showBatchImageReviewDialog=false">取消</button><button class="primary" :disabled="batchImageReviewSaving || aiPreparationRunning || (aiReviewContext?.kind==='review' && aiPreparationFailed)" @click="confirmBatchImageReview">{{batchImageReviewSaving?(aiPreparationSubmitting ? '正在提交审核…' : '正在保存图片…'):`确认审核 ${batchReviewChosenTasks()} 个任务`}}</button></div></div></template></section></div>
  <div v-if="canEditMyAccount && showMyAccountDialog" class="modal-backdrop" @click.self="showMyAccountDialog=false"><section class="modal-card"><h2>账号设置</h2><p>可修改当前管理员名称和用户代码；用户代码留空可清除，且在本公司内不可重复。</p><label>管理员名称<input v-model="myName" maxlength="80" placeholder="请输入管理员名称" /></label><label>用户代码 <small>（两个字符）</small><input v-model="myUserCode" maxlength="2" placeholder="例如：CN" /></label><div class="modal-actions"><button class="ghost" @click="showMyAccountDialog=false">取消</button><button class="primary" :disabled="myAccountSaving" @click="saveMyUserCode">{{myAccountSaving ? '保存中…' : '保存'}}</button></div></section></div>
  <div v-if="showMaterialDraftDialog" class="modal-backdrop" @click.self="showMaterialDraftDialog=false">
    <section class="modal-card material-draft-dialog">
      <button class="modal-close" @click="showMaterialDraftDialog=false">×</button>
      <h2>创建商品草稿</h2>
      <p>将使用已选的 {{materialDraftAssets.length}} 张素材创建商品草稿。</p>
      <label>产品模板<input :value="materialDraftTemplate?.name || '—'" readonly/></label><p class="title-note">AI 生成使用模板提示词；词库生成使用{{titleMarket(materialDraftTitleSite).languageName}}词库</p>
      <section class="material-draft-preview">
        <div class="material-draft-preview-heading"><strong>图片预览</strong><span>{{materialDraftAssets.length}} 张</span></div>
        <p v-if="materialDraftAssets.length > 1" class="material-draft-sort-hint">拖动图片调整顺序，首张图片将用于 AI 生成标题。</p>
        <div class="material-draft-preview-images">
          <button type="button" v-for="(asset, index) in materialDraftAssets" :key="asset.id" class="material-draft-sort-item material-batch-sort-item" :class="{dragging: draggedMaterialDraftAssetId === asset.id}" draggable="true" @dragstart="startMaterialDraftDrag($event, asset.id)" @dragover.prevent @drop.prevent="dropMaterialDraftAsset(asset.id)" @dragend="draggedMaterialDraftAssetId=null" :aria-label="`查看 ${asset.name || asset.sku} 大图`" @click="openImagePreview(asset.url, asset.name || asset.sku)">
            <img :src="imageUrl(asset.url)" :alt="asset.name || asset.sku" draggable="false"/>
            <span :class="{'is-first': index === 0}">{{index === 0 ? '首' : index + 1}}</span>
          </button>
        </div>
      </section>
      <section v-if="materialDraftTemplate" class="material-draft-details">
        <label>商品标题<input v-model="materialDraftTitle" @input="materialDraftTitleEdited=true" minlength="25" maxlength="255" placeholder="请输入 25-255 个字符，或使用 AI 生成"/><div class="material-draft-counter" :class="{invalid: materialDraftTitle.length > 0 && materialDraftTitle.length < 25}"><span>{{ materialDraftTitle.length }} / 255 字符</span></div></label>
        <div class="title-additional-requirements draft-title-generation-controls">
          <label v-if="!libraryDraftMode">词库站点<select v-model="materialDraftTitleSite" aria-label="单条标题词库站点" :disabled="materialDraftTitleGenerating||materialDraftSaving"><option v-for="market in titleMarkets" :key="market.site" :value="market.site">{{market.siteName}} · {{market.languageName}}</option></select></label>
          <div class="draft-title-generation-actions"><button v-if="materialDraftTitleMethod==='prompt'" type="button" class="ghost" :aria-expanded="showDraftAdditionalRequirements" aria-controls="draft-title-additional-requirements" @click="showDraftAdditionalRequirements=!showDraftAdditionalRequirements">{{showDraftAdditionalRequirements ? '收起' : '展开'}}补充要求（选填）</button><div class="draft-title-generate-group"><button type="button" class="secondary" :disabled="materialDraftTitleGenerating" @click="generateMaterialDraftTitle('prompt')">{{materialDraftTitleGenerating&&materialDraftTitleMethod==='prompt' ? '生成中…' : 'AI 生成标题'}}</button><button v-if="!libraryDraftMode" type="button" class="secondary" :disabled="materialDraftTitleGenerating" @click="generateMaterialDraftTitle('library')">{{materialDraftTitleGenerating&&materialDraftTitleMethod==='library'?'生成中…':'词库生成标题'}}</button><button type="button" class="draft-title-help-button" aria-label="标题生成说明" :aria-expanded="showDraftTitleHelp" aria-controls="draft-title-generation-help" @click="showDraftTitleHelp=!showDraftTitleHelp">ⓘ</button></div></div>
          <p v-if="showDraftTitleHelp" id="draft-title-generation-help" class="draft-title-generation-help">AI 生成标题使用模板 AI生成标题要求、首图和本次补充要求。词库生成标题使用已确认属性与{{titleMarket(materialDraftTitleSite).languageName}}词库，识图提示在“标题词库 → 模板配置”中维护；多 SKU 请核对首图描述。</p>
          <label v-if="materialDraftTitleMethod==='prompt' && showDraftAdditionalRequirements" id="draft-title-additional-requirements">本次标题补充要求<textarea v-model="materialDraftAdditionalRequirements" maxlength="1000" placeholder="例如：重点突出蓝色花卉图案"/><small>仅用于当前商品的“AI 生成标题”，词库生成不使用此要求；关闭后清空。</small></label>
        </div>
        <section v-if="materialDraftTitleResult?.generation_id" class="title-result-details"><p v-for="message in materialDraftTitleResult.warnings" :key="message">{{message}}</p><details><summary>查看选词与商品事实</summary><p v-for="word in materialDraftTitleResult.keywords" :key="word.id">{{word.code}} · {{word.phrase}} · {{word.translation}}</p><p v-for="fact in materialDraftTitleResult.facts?.attributes" :key="fact.tag">{{fact.tag}}：{{fact.value}} · {{fact.evidence}}</p></details></section><label>产品描述<textarea v-model="materialDraftProductDescription" maxlength="5000" placeholder="默认使用产品模版描述，可按商品修改"></textarea><div class="material-draft-counter"><span>{{ materialDraftProductDescription.length }} / 5000 字符</span></div></label>
      </section>
      <section v-if="materialDraftTemplate" class="material-draft-sku-summary"><strong>基础 SKU 列表</strong><p>{{libraryDraftMode ? '直接使用所选数据的基础 SKU；' : '直接使用素材入库时生成的永久 SKU；'}}发布妙手时会拼接模板尺码：{{materialDraftSizes.length ? materialDraftSizes.join('、') : '默认规格'}}。</p><b>共 {{materialDraftSkuCount}} 个基础 SKU</b><small v-if="!libraryDraftMode">格式：模板名称 + 用户代码 + 6 位随机字符串</small><div class="material-draft-sku-list"><div v-for="asset in materialDraftAssets" :key="asset.id"><span>图片 SKU</span><code>{{asset.sku}}</code></div></div><label class="material-draft-size-chart">尺码图<small>直接使用产品模版的尺码图；如需更换，请到产品模版中修改。</small><img v-if="materialDraftSizeChartPreview" :src="materialDraftSizeChartPreview" alt="尺码图预览"/><small v-else>该产品模版尚未上传尺码图</small></label></section>
      <div class="modal-actions"><button class="ghost" @click="showMaterialDraftDialog=false">取消</button><button class="primary" :disabled="materialDraftSaving" @click="createDraftFromMaterialAssets">{{materialDraftSaving ? '创建中…' : '确认创建'}}</button></div>
    </section>
  </div>
  <div v-if="showMaterialBatchDraftDialog" class="modal-backdrop" @click.self="!materialBatchControlsLocked && (showMaterialBatchDraftDialog=false)">
    <section class="modal-card material-batch-draft-dialog" role="dialog" aria-modal="true" aria-labelledby="material-batch-draft-title">
      <button class="modal-close" :disabled="materialBatchControlsLocked" aria-label="关闭组合创建弹窗" @click="showMaterialBatchDraftDialog=false">×</button>
      <h2 id="material-batch-draft-title">组合创建商品草稿</h2>
      <p>可复用已使用素材或数据；每个完整组合会创建一条草稿，产品描述固定采用模板描述。</p>
      <div class="material-batch-options">
        <label>每组图片<select v-model.number="materialBatchGroupSize" :disabled="materialBatchControlsLocked" @change="rebuildMaterialBatchGroups"><option :value="5">5 张</option><option :value="6">6 张</option><option :value="7">7 张</option><option :value="8">8 张</option></select></label>
        <label>组合方式<select v-model="materialBatchMode" :disabled="materialBatchControlsLocked" @change="rebuildMaterialBatchGroups"><option value="sequential">按列表顺序</option><option value="random">随机组合</option></select></label>
      </div>
      <p v-if="draftSelectionAssets.length % materialBatchGroupSize" class="material-batch-remainder">最后 {{draftSelectionAssets.length % materialBatchGroupSize}} 张不足一组，不参与创建，使用状态保持不变。</p>
      <section class="material-batch-title-toolbar" aria-label="批量生成标题">
        <label v-if="!libraryDraftMode">词库站点<select v-model="materialBatchTitleSite" aria-label="批量标题词库站点" :disabled="materialBatchControlsLocked"><option v-for="market in titleMarkets" :key="market.site" :value="market.site">{{market.siteName}} · {{market.languageName}}</option></select></label>
        <p v-if="materialBatchGroups.some(group=>group.titleMarketStale)" class="material-batch-title-warning" role="alert">站点已切换，请重新生成词库标题或手动编辑确认后创建草稿。</p>
        <div class="material-batch-title-actions">
          <button type="button" class="secondary" :disabled="materialBatchControlsLocked || !materialBatchGroups.length" @click="generateMaterialBatchTitles()">一键 AI 生成所有标题</button><button v-if="!libraryDraftMode" type="button" class="secondary" :disabled="materialBatchControlsLocked || !materialBatchGroups.length" @click="generateMaterialBatchTitles(materialBatchGroups,'library')">词库生成所有标题</button>
          <button v-if="materialBatchUnfinishedTitles.length" type="button" class="ghost" :disabled="materialBatchControlsLocked" @click="generateMaterialBatchTitles(materialBatchUnfinishedTitles,materialBatchTitleMethod)">{{materialBatchTitleMethod==='library'?'词库':'AI'}}重试未完成（{{materialBatchUnfinishedTitles.length}}）</button>
          <button v-if="materialBatchTitleProgress.running" type="button" class="ghost" @click="stopMaterialBatchTitleGeneration">停止生成</button>
        </div>
        <p class="material-batch-title-warning">仅更新允许 AI 重写的组合。AI 生成使用模板提示词；词库生成使用{{titleMarket(materialBatchTitleSite).languageName}}词库和确认属性。</p>
        <div v-if="materialBatchTitleProgress.total" class="material-batch-title-progress" role="status" aria-live="polite">
          <progress :value="materialBatchTitleProgress.completed" :max="materialBatchTitleProgress.total" aria-label="标题生成进度"></progress>
          <span>已完成 {{materialBatchTitleProgress.completed}} / {{materialBatchTitleProgress.total}}，成功 {{materialBatchTitleProgress.succeeded}}，失败 {{materialBatchTitleProgress.failed}}<template v-if="materialBatchTitleProgress.stopped">，已停止 {{materialBatchTitleProgress.stopped}}</template></span>
        </div>
        <p v-if="materialBatchTitleProgress.error" class="material-batch-title-error" role="alert">{{materialBatchTitleProgress.error}}</p>
      </section>
      <section class="material-batch-groups">
        <article v-for="(group,index) in materialBatchGroups" :key="group.id">
          <header><strong>草稿 {{index + 1}}</strong><div class="material-batch-group-meta"><span class="material-batch-title-status" :class="group.titleStatus">{{titleGenerationStatusLabels[group.titleStatus]}}</span><span>{{group.assets.length}} 张素材</span></div></header>
          <p class="material-batch-sort-hint">拖动图片调整本草稿顺序；点击图片查看大图。</p>
          <div class="material-draft-preview-images material-batch-preview-images">
            <button v-for="(asset, assetIndex) in group.assets" :key="asset.id" type="button" class="material-draft-sort-item material-batch-sort-item" :class="{dragging: draggedMaterialBatchAsset?.groupIndex === index && draggedMaterialBatchAsset?.assetId === asset.id}" :draggable="!materialBatchControlsLocked" :aria-label="'草稿 ' + (index + 1) + ' 第 ' + (assetIndex + 1) + ' 张图片：' + (asset.name || asset.sku) + (materialBatchControlsLocked ? '，点击查看大图' : '，点击查看大图或拖动调整顺序')" @dragstart="startMaterialBatchDrag($event, index, asset.id)" @dragover.prevent @drop.prevent="dropMaterialBatchAsset(index, asset.id)" @dragend="draggedMaterialBatchAsset=null" @click="openImagePreview(asset.url, (asset.name || asset.sku) + ' · 草稿 ' + (index + 1))">
              <img :src="imageUrl(asset.url)" :alt="asset.name || asset.sku" draggable="false"/>
              <span :class="{'is-first': assetIndex === 0}">{{assetIndex === 0 ? '首' : assetIndex + 1}}</span>
            </button>
          </div>
          <div class="material-draft-title-row"><input v-model="group.title" :disabled="materialBatchControlsLocked" :aria-label="'草稿 ' + (index + 1) + ' 商品标题'" @input="editMaterialBatchTitle(group)" minlength="25" maxlength="255" placeholder="请输入 25-255 个字符的商品标题"/></div>
          <small :class="{error:group.title.length>0 && group.title.trim().length<25}">{{group.title.length}} / 255 字符</small>
          <p v-if="group.titleError" class="material-batch-title-error" role="alert">{{group.titleError}}</p>
          <div class="title-additional-requirements draft-title-generation-controls">
            <div class="draft-title-generation-actions">
              <button v-if="materialBatchTitleMethod==='prompt'" type="button" class="ghost" :aria-expanded="group.showAdditionalRequirements" :aria-controls="'batch-title-additional-requirements-' + index" @click="group.showAdditionalRequirements=!group.showAdditionalRequirements">{{group.showAdditionalRequirements ? '收起' : '展开'}}补充要求（选填）</button>
              <button v-if="group.manualTitle" type="button" class="ghost" :disabled="materialBatchControlsLocked" @click="group.manualTitle=false">允许 AI 重写</button><div class="draft-title-generate-group"><button type="button" class="secondary" :disabled="materialBatchControlsLocked" @click="generateMaterialBatchTitle(group)">{{group.titleStatus === 'running'&&materialBatchTitleMethod==='prompt' ? '生成中…' : 'AI 生成标题'}}</button><button v-if="!libraryDraftMode" type="button" class="secondary" :disabled="materialBatchControlsLocked" @click="generateMaterialBatchTitle(group,'library')">{{group.titleStatus==='running'&&materialBatchTitleMethod==='library'?'生成中…':'词库生成标题'}}</button><button type="button" class="draft-title-help-button" :aria-label="'草稿 ' + (index + 1) + ' 标题生成说明'" :aria-expanded="group.showTitleHelp" :aria-controls="'batch-title-generation-help-' + index" @click="group.showTitleHelp=!group.showTitleHelp">ⓘ</button></div>
            </div>
            <p v-if="group.showTitleHelp" :id="'batch-title-generation-help-' + index" class="draft-title-generation-help">AI 生成标题使用模板 AI生成标题要求、首图和本次补充要求。词库生成标题使用已确认属性与{{titleMarket(materialBatchTitleSite).languageName}}词库，识图提示在“标题词库 → 模板配置”中维护；多 SKU 请核对首图描述。</p>
            <p v-for="message in group.titleWarnings" :key="message" class="title-result-warning">{{message}}</p><details v-if="group.titleKeywords?.length"><summary>本条词源</summary><p v-for="word in group.titleKeywords" :key="word.id">{{word.code}} · {{word.phrase}} · {{word.translation}}</p></details><label v-if="materialBatchTitleMethod==='prompt' && group.showAdditionalRequirements" :id="'batch-title-additional-requirements-' + index">本草稿标题补充要求<textarea v-model="group.additionalRequirements" :disabled="materialBatchControlsLocked" maxlength="1000" placeholder="例如：重点突出蓝色花卉图案"/><small>仅用于本草稿的“AI 生成标题”，词库生成不使用此要求；关闭弹窗或重新分组后清空。</small></label>
          </div>
        </article>
      </section>
      <div class="modal-actions"><button class="ghost" :disabled="materialBatchControlsLocked" @click="showMaterialBatchDraftDialog=false">取消</button><button class="primary" :disabled="materialBatchControlsLocked || !materialBatchTitlesValid" @click="createMaterialBatchDrafts">{{materialBatchSaving ? '创建中…' : '确认创建 ' + materialBatchGroups.length + ' 条草稿'}}</button></div>
    </section>
  </div>
  <div v-if="showBatchCarouselDialog" class="modal-backdrop" @click.self="!batchCarouselSaving && (showBatchCarouselDialog=false)"><section class="modal-card batch-carousel-dialog"><button class="modal-close" :disabled="batchCarouselSaving" @click="showBatchCarouselDialog=false">×</button><h2>批量制作轮播图</h2><p>已选择 {{selectedDrafts.length}} 条草稿；每个草稿至少保留一张 SKU 图。</p><section class="batch-carousel-list"><article v-for="draft in selectedDrafts" :key="draft.id" class="batch-carousel-draft"><header><b>#{{draft.id}}</b><span :title="draft.title">{{draft.title}}</span><small>{{(batchCarouselSelections[draft.id] || []).length}} / {{draft.sku_items?.length || 0}} 已选</small></header><div class="batch-carousel-skus"><button v-for="item in draft.sku_items || []" :key="item.sku" type="button" :class="{selected:(batchCarouselSelections[draft.id] || []).includes(item.sku)}" @click="toggleBatchCarouselSku(draft.id,item.sku)"><img :src="imageUrl(item.image_url)" :alt="item.sku"/><i>{{item.sku}}</i><span class="batch-carousel-hover"><img :src="imageUrl(item.image_url)" :alt="`${item.sku} 放大图`"/></span></button></div></article></section><section class="batch-carousel-params"><label>创作要求<textarea v-model="batchCarouselParams.prompt" rows="2" maxlength="1000" placeholder="请输入轮播图创作要求"/></label><div><label>AI 模型<select v-model="batchCarouselParams.provider"><option v-for="provider in availableAiProviders" :key="provider.provider" :value="provider.provider">{{provider.display_name}} · {{provider.model}}</option></select></label><label>比例<select v-model="batchCarouselParams.ratio" :disabled="providerUsesFixedSquare(batchCarouselParams.provider)"><option>1:1</option><option>3:4</option></select></label><label>清晰度<select v-model="batchCarouselParams.quality"><option>1K</option></select></label></div></section><div class="modal-actions"><button class="ghost" :disabled="batchCarouselSaving" @click="showBatchCarouselDialog=false">取消</button><button class="primary" :disabled="batchCarouselSaving" @click="createBatchCarouselTasks">{{batchCarouselSaving?'创建中…':'开始创作轮播图'}}</button></div></section></div>
  <div v-if="showTiktokExportDialog" class="modal-backdrop" @click.self="!tiktokExportLoading && (showTiktokExportDialog=false)"><section class="modal-card tiktok-export-dialog"><button class="modal-close" :disabled="tiktokExportLoading" @click="showTiktokExportDialog=false">×</button><h2>导出 TikTok 批量上传表格</h2><p>已选择 {{selectedDrafts.length}} 条同一产品模板的商品草稿。下列设置仅用于本次导出。</p><div v-if="tiktokExportLoading && !tiktokExportOptions" class="empty">正在读取 TikTok 模板选项…</div><template v-else><section class="tiktok-export-grid"><label>类目库 / 店铺类型 <b class="required">*</b><select v-model="tiktokExportCatalogId" @change="changeTiktokExportCatalog"><option :value="null" disabled>请选择类目库</option><option v-for="catalog in tiktokExportCatalogs" :key="catalog.id" :value="catalog.id">{{catalog.name}}（{{tiktokCatalogTypeLabel(catalog.template_type)}} · {{categorySiteLabel(catalog.site)}}）</option></select></label><div class="export-field">商品类目 <b class="required">*</b><SearchableSelect v-model="tiktokExportCategory" :options="tiktokExportOptions?.categories || []" value-key="name" label-key="name" placeholder="请选择商品类目" search-placeholder="搜索类目名称，空格分隔多个关键词" @change="changeTiktokExportCategory"/></div><label>默认售价 <b class="required">*</b><input v-model.number="tiktokExportDefaultPrice" type="number" min="0.01" max="999999" step="0.01" placeholder="请输入售价"/></label><label>默认库存 <b class="required">*</b><input v-model.number="tiktokExportDefaultQuantity" type="number" min="0" max="999999" step="1"/></label><label v-if="tiktokExportOptions?.capabilities?.supports_cod !== false">货到付款（COD） <b class="required">*</b><select v-model="tiktokExportCod"><option value="Y">Y</option><option value="N">N</option></select></label><label v-if="tiktokExportOptions?.capabilities?.supports_shipping_insurance">运输保险（Shipping insurance） <b class="required">*</b><select v-model="tiktokExportShippingInsurance"><option v-for="value in tiktokExportOptions.shipping_insurance_options" :key="value" :value="value">{{value}}</option></select><small>仅适用于 Tokopedia，默认 Optional。</small></label></section><section v-if="selectedTiktokCategoryAttributes.length" class="tiktok-attribute-section"><h3>类目属性</h3><p>所有属性统一直接输入。“选择”仅校验模板支持值；</p><div class="tiktok-export-grid"><label v-for="field in selectedTiktokCategoryAttributes" :key="field.field"><span class="tiktok-attribute-label">{{field.label}} <b v-if="field.required" class="required">*</b><small class="multi-value-hint">{{tiktokAttributeMode(field)}}</small></span><input v-model="tiktokExportAttributes[field.field]" type="text" maxlength="500" :placeholder="tiktokAttributePlaceholder(field)"/><small v-if="field.options?.length" class="tiktok-supported-values">支持值：{{field.options.join('、')}}</small><small v-else class="tiktok-supported-values">请根据商品实际信息手动填写。</small></label></div></section><section class="tiktok-product-overrides"><h3>单品售价与库存</h3><p>留空时使用上方默认值。</p><div class="tiktok-override-head"><span>商品</span><span>售价覆盖</span><span>库存覆盖</span></div><div v-for="draft in selectedDrafts" :key="draft.id" class="tiktok-override-row"><strong>#{{draft.id}} {{draft.title}}</strong><input v-model.number="tiktokExportOverrides[draft.id].price" type="number" min="0.01" max="999999" step="0.01" placeholder="使用默认售价"/><input v-model.number="tiktokExportOverrides[draft.id].quantity" type="number" min="0" max="999999" step="1" placeholder="使用默认库存"/></div></section></template><p v-if="tiktokExportError" class="error material-draft-error">{{tiktokExportError}}</p><div class="modal-actions"><button class="ghost" :disabled="tiktokExportLoading" @click="showTiktokExportDialog=false">取消</button><button class="primary" :disabled="tiktokExportLoading || !tiktokExportOptions" @click="exportSelectedDrafts">{{tiktokExportLoading ? '生成中…' : '生成并下载'}}</button></div></section></div>
  <div v-if="showShopeeExportDialog" class="modal-backdrop" @click.self="!shopeeExportLoading && (showShopeeExportDialog=false)"><section class="modal-card tiktok-export-dialog"><button class="modal-close" :disabled="shopeeExportLoading" @click="showShopeeExportDialog=false">×</button><h2>导出 Shopee 批量上传表格</h2><p>已选择 {{selectedDrafts.length}} 条同一产品模板的商品草稿。变体名称固定使用 Color 和 Size。</p><div v-if="shopeeExportLoading && !shopeeExportOptions" class="empty">正在读取 Shopee 模板选项…</div><template v-else><section class="tiktok-export-grid"><label>Shopee 类目库 <b class="required">*</b><select v-model="shopeeExportCatalogId" @change="changeShopeeExportCatalog"><option :value="null" disabled>请选择类目库</option><option v-for="catalog in shopeeCatalogs" :key="catalog.id" :value="catalog.id">{{catalog.name}}</option></select></label><div class="export-field">商品类目 <b class="required">*</b><SearchableSelect v-model="shopeeExportCategoryId" :options="shopeeExportOptions?.categories || []" value-key="id" label-key="name" placeholder="请选择商品类目" search-placeholder="搜索类目名称，空格分隔多个关键词"/></div><label>默认售价 <b class="required">*</b><input v-model.number="shopeeExportDefaultPrice" type="number" min="0.10" max="1000000000" step="0.01" placeholder="请输入售价"/></label><label>默认库存 <b class="required">*</b><input v-model.number="shopeeExportDefaultQuantity" type="number" min="0" max="10000000" step="1"/></label></section><section class="tiktok-attribute-section"><h3>物流渠道 <b class="required">*</b></h3><p>至少选择一个渠道，导出时所选渠道写为 {{shopeeExportOptions?.shipping_channels?.[0]?.on_value || 'On'}}，其余写为 {{shopeeExportOptions?.shipping_channels?.[0]?.off_value || 'Off'}}。</p><div class="shopee-channel-options"><label v-for="channel in shopeeExportOptions?.shipping_channels || []" :key="channel.field"><input v-model="shopeeExportChannels" type="checkbox" :value="channel.field"/>{{channel.name}}</label></div></section><section class="tiktok-product-overrides"><h3>单品售价与库存</h3><p>主商品货号和整合规格编号使用草稿 ID；危险物品留空。售价与库存留空时使用默认值。</p><div class="tiktok-override-head"><span>商品</span><span>售价覆盖</span><span>库存覆盖</span></div><div v-for="draft in selectedDrafts" :key="draft.id" class="tiktok-override-row"><strong>#{{draft.id}} {{draft.title}}</strong><input v-model.number="shopeeExportOverrides[draft.id].price" type="number" min="0.10" max="1000000000" step="0.01" placeholder="使用默认售价"/><input v-model.number="shopeeExportOverrides[draft.id].quantity" type="number" min="0" max="10000000" step="1" placeholder="使用默认库存"/></div></section></template><p v-if="shopeeExportError" class="error material-draft-error">{{shopeeExportError}}</p><div class="modal-actions"><button class="ghost" :disabled="shopeeExportLoading" @click="showShopeeExportDialog=false">取消</button><button class="primary" :disabled="shopeeExportLoading || !shopeeExportOptions" @click="exportSelectedDraftsToShopee">{{shopeeExportLoading ? '生成中…' : '生成并下载'}}</button></div></section></div>
  <div v-if="showDraftEditDialog" class="modal-backdrop" @click.self="showDraftEditDialog=false"><section class="modal-card material-draft-dialog"><button class="modal-close" @click="showDraftEditDialog=false">×</button><h2>编辑商品草稿</h2><p>可修改商品标题和产品描述。</p><label>产品标题<input v-model="draftEditTitle" minlength="25" maxlength="255" placeholder="请输入 25-255 个字符"/></label><label>产品描述<textarea v-model="draftEditProductDescription" class="draft-edit-description" maxlength="5000" placeholder="请输入产品描述"></textarea></label><section class="draft-edit-section"><strong>SKU 图 <small class="draft-edit-hint">共 {{draftEditSkus.length}} 个</small></strong><div class="draft-edit-preview"><div v-for="item in draftEditSkus" :key="item.sku" class="draft-edit-image-item"><code :title="item.sku">{{item.sku}}</code><button title="放大查看" @click="openImagePreview(item.image_url, item.sku)"><img :src="imageUrl(item.image_url)" :alt="item.sku"/></button></div></div><p v-if="!draftEditSkus.length" class="draft-edit-empty">该草稿暂无 SKU 图。</p></section><section class="draft-edit-section"><strong>产品图片 <small class="draft-edit-hint">首图 + 其余轮播图</small></strong><div class="draft-edit-preview"><div v-for="(url,index) in editingDraft?.image_urls" :key="url" class="draft-edit-image-item"><code>{{index===0 ? '首图' : draftSkuForImage(editingDraft, url)}}</code><button title="放大查看" @click="openImagePreview(url, editingDraft?.title || '商品素材')"><img :src="imageUrl(url)" :alt="editingDraft?.title || '商品素材'"/></button></div></div></section><section v-if="editingDraft?.size_chart_url" class="draft-edit-section"><strong>尺码图</strong><button class="draft-edit-size-chart-button" title="放大查看" @click="openImagePreview(editingDraft.size_chart_url, '尺码图')"><img class="draft-edit-size-chart" :src="imageUrl(editingDraft.size_chart_url)" alt="尺码图"/></button></section><p v-if="draftEditError" class="error material-draft-error">{{draftEditError}}</p><div class="modal-actions"><button class="ghost" @click="showDraftEditDialog=false">取消</button><button class="primary" :disabled="draftEditSaving" @click="saveDraftEdit">{{draftEditSaving ? '保存中…' : '保存修改'}}</button></div></section></div>
  <div v-if="showTaskDetailDialog && viewingTask?.task_type!=='sku_image'" class="modal-backdrop image-result-backdrop" @click.self="showTaskDetailDialog=false"><section class="modal-card image-result-dialog"><button class="modal-close" @click="showTaskDetailDialog=false">×</button><h2>{{taskTypeLabel(viewingTask)}}任务 #{{viewingTask?.id}}</h2><p>{{viewingTask?.parameters?.source_sku ? `来源 SKU：${viewingTask.parameters.source_sku}` : `参考 ${viewingTask?.parameters?.reference_urls?.length || 0} 张${viewingTask?.parameters?.reference_mode==='random_sku' ? 'SKU 图' : viewingTask?.parameters?.reference_mode==='random_carousel' ? '轮播图' : '图片'}`}}</p><div class="modal-actions"><button class="secondary" @click="openImageWorkspaceFromTask(viewingTask)">打开对应商品草稿</button></div><div class="image-task-candidates"><article v-for="url in viewingTask?.result_urls || []" :key="url"><button class="candidate-preview" @click="openImagePreview(url,'生成结果')"><img :src="imageUrl(url)" alt="生成结果"/></button><button class="primary" :disabled="isTaskResultSelected(viewingTask,url)" @click="applyImageTaskResult(viewingTask,url)">{{isTaskResultSelected(viewingTask,url)?'已采用':viewingTask?.task_type==='carousel'?'采用为轮播图':'采用为首图'}}</button></article><p v-if="!(viewingTask?.result_urls?.length)" class="empty">任务完成后可在这里选择采用结果。</p></div></section></div>
  <div v-if="showDraftImageDialog" class="modal-backdrop image-workspace-backdrop" @click.self="closeImageWorkspace">
    <section class="modal-card image-workspace" :class="{'carousel-image-workspace':imageWorkspaceMode==='carousel'}">
      <button class="modal-close" @click="closeImageWorkspace">×</button>
      <header class="image-workspace-header">
        <div class="image-workspace-header-text">
          <small>商品草稿 #{{imageDraft?.id}}</small>
          <h2>{{imageWorkspaceMode==='carousel' ? '轮播图工作台' : '图片工作台'}}</h2>
          <p>{{imageDraft?.title}}</p>
        </div>
        <span class="chip chip-highlight">{{draftImagePreviewUrls.length}} / 9 张</span>
      </header>
      <nav v-if="imageWorkspaceMode==='full'" class="workspace-steps" aria-label="制作流程">
        <span class="workspace-step" :class="{active: true, done: imageDraft?.carousel_items?.length}">
          <i>1</i><span>生成轮播图</span>
        </span>
        <span class="workspace-step-divider"></span>
        <span class="workspace-step" :class="{active: imageDraft?.carousel_items?.length, done: currentGeneratedMainImage}">
          <i>2</i><span>制作首图</span>
        </span>
        <span class="workspace-step-divider"></span>
        <span class="workspace-step" :class="{active: draftImagePreviewUrls.length}">
          <i>3</i><span>预览确认</span>
        </span>
      </nav>
      <div v-if="imageWorkspaceLoading" class="empty">正在加载图片…</div>
      <template v-else-if="imageDraft">
        <section v-if="imageDraft.published" class="image-lock-notice">
          <strong>该草稿已经发布，仍可继续编辑图片</strong>
          <span>保存只更新本地草稿，不会自动同步到妙手或 TikTok。</span>
        </section>
        <div class="image-workspace-grid">
          <main class="image-workspace-main">
            <section id="carousel-workspace-section" class="workspace-card">
              <div class="workspace-card-header">
                <span class="workspace-step-badge">1</span>
                <div>
                  <h3>生成轮播图</h3>
                  <p>勾选 SKU 图并填写生成参数后开始创作</p>
                </div>
                <span class="workspace-card-action-hint">{{imageDraft.using_sku_fallback?'当前使用 SKU 图回退':`当前 ${imageDraft.carousel_items?.length || 0} 张`}}</span>
              </div>
              <div class="workspace-subsection">
                <div class="workspace-subsection-head">
                  <b>选择 SKU 图</b>
                  <span class="workspace-subsection-count">{{selectedImageSkus.length}} / 9 已选</span>
                </div>
                <div class="workspace-sku-scroll">
                  <label v-for="item in imageDraftSkus" :key="item.sku" class="workspace-sku-card" :class="{selected:selectedImageSkus.includes(item.sku)}">
                    <span class="workspace-sku-check"><input type="checkbox" :disabled="!selectedImageSkus.includes(item.sku) && selectedImageSkus.length>=9" :checked="selectedImageSkus.includes(item.sku)" @change="toggleImageSku(item.sku)"/></span>
                    <span class="workspace-sku-image"><img :src="imageUrl(item.image_url)" :alt="item.sku"/></span>
                    <span class="workspace-sku-info">
                      <b>{{item.sku}}</b>
                    </span>
                  </label>
                  <p v-if="!imageDraftSkus.length" class="workspace-sku-empty">该草稿暂无 SKU 素材。</p>
                </div>
              </div>
              <div class="workspace-params">
                <div class="workspace-settings-grid">
                  <label class="workspace-prompt-field">
                    <span>创作要求</span>
                    <textarea v-model="carouselParams.prompt" rows="2" maxlength="1000" placeholder="例如：保持服装款式、颜色和印花准确，生成自然真实、适合电商展示的商品场景图"></textarea>
                  </label>
                  <div class="workspace-settings-row">
                    <label>AI 模型<select v-model="carouselParams.provider"><option v-for="provider in availableAiProviders" :key="provider.provider" :value="provider.provider">{{provider.display_name}} · {{provider.model}}</option></select></label>
                    <label>比例<select v-model="carouselParams.ratio" :disabled="providerUsesFixedSquare(carouselParams.provider)"><option>1:1</option><option>3:4</option></select></label>
                    <label>清晰度<select v-model="carouselParams.quality"><option>1K</option></select></label>
                    <button class="primary workspace-create-button" :disabled="!!imageTaskCreatingType || !selectedImageSkus.length" @click="createDraftImageTasks('carousel')">{{imageTaskCreatingType==='carousel' ? '创建中…' : '开始创作轮播图'}}</button>
                  </div>
                </div>
              </div>
              <div v-if="workspaceCarouselTasks().length" class="workspace-task-panel">
                <div class="workspace-task-panel-head">
                  <b>相关轮播图任务</b>
                  <button class="ghost workspace-task-refresh" :disabled="imageTasksRefreshing" @click="refreshWorkspaceTasks">{{imageTasksRefreshing ? '刷新中…' : '刷新'}}</button>
                </div>
                <div class="workspace-task-list">
                  <div class="workspace-task-row workspace-task-row-head carousel-task-row"><span>素材</span><span>提示词</span><span>状态</span><span>结果</span><span>操作</span></div>
                  <div v-for="task in workspaceCarouselTasks()" :key="task.id" class="workspace-task-row carousel-task-row">
                    <button v-if="task.parameters?.print_url" type="button" class="workspace-task-thumb" title="查看创作素材" @click.stop.prevent="openImagePreview(task.parameters.print_url, '创作素材')"><img :src="imageUrl(task.parameters.print_url)" alt="创作素材"/></button>
                    <span v-else class="workspace-task-dash">—</span>
                    <span class="workspace-task-prompt" :title="task.parameters?.creative_requirement || ''">{{task.parameters?.creative_requirement || '—'}}</span>
                    <span class="workspace-task-status">
                      <span class="chip" :class="taskStatusClass(task.status)">{{taskStatusLabel[task.status] || task.status || '—'}}</span>
                      <small>#{{task.id}} · 已提交 {{task.submit_attempts || 0}} 次</small>
                    </span>
                    <button v-if="task.result_urls?.[0]" type="button" class="workspace-task-thumb" title="查看结果图" @click.stop.prevent="openImagePreview(task.result_urls[0], `任务 #${task.id} 结果图`)"><img :src="imageUrl(task.result_urls[0])" :alt="`任务 #${task.id} 结果图`"/></button>
                    <span v-else class="workspace-task-dash">—</span>
                    <span class="workspace-task-actions">
                      <button v-if="taskHasSuccessfulResult(task)" :class="isWorkspaceTaskSelected(task,task.result_urls[0]) ? 'secondary' : 'primary'" :title="isWorkspaceTaskSelected(task,task.result_urls[0]) ? '点击取消采用' : '点击采用'" @click="toggleWorkspaceCarouselTask(task)">{{isWorkspaceTaskSelected(task,task.result_urls[0]) ? '已采用' : '采用'}}</button>
                      <button v-if="task.status==='failed'" class="secondary" :disabled="retryingWorkspaceTaskId===task.id" @click="retryWorkspaceTask(task)">{{retryingWorkspaceTaskId===task.id ? '重试中…' : imageTaskRetryLabel(task)}}</button>
                    </span>
                  </div>
                </div>
              </div>
              <div class="workspace-subsection">
                <div class="workspace-subsection-head">
                  <b>生成的轮播图</b>
                  <small>通过上方任务的采用按钮控制图片是否保留</small>
                </div>
                <div class="carousel-strip generated-carousel-strip">
                  <article v-for="(item,index) in adoptedCarouselItems" :key="item.image_url">
                    <span class="carousel-strip-index">{{index + 1}}</span>
                    <img :src="imageUrl(item.image_url)" :alt="item.sku || 'AI 首图'"/>
                    <b>{{item.sku || 'AI 首图'}}</b>
                  </article>
                  <div v-if="!adoptedCarouselItems.length" class="carousel-empty">
                    <span class="carousel-empty-icon" aria-hidden="true">🖼</span>
                    <strong>还没有轮播图</strong>
                    <small>在上方勾选 SKU 图并填写生成参数，然后点击「开始创作轮播图」。</small>
                  </div>
                </div>
              </div>
            </section>
            <section v-if="imageWorkspaceMode==='full'" id="main-image-workspace-section" class="workspace-card">
              <div class="workspace-card-header">
                <span class="workspace-step-badge">2</span>
                <div>
                  <h3>制作首图</h3>
                  <p>首图就是最终轮播图第 1 张；不重新生成时使用当前轮播图第 1 张。</p>
                </div>
              </div>
              <div class="reference-mode-tabs" role="tablist">
                <button type="button" role="tab" :class="{active: mainReferenceMode==='random_carousel'}" :aria-selected="mainReferenceMode==='random_carousel'" @click="selectMainReferenceMode('random_carousel')">
                  <i class="reference-mode-icon">🎲</i>
                  <b>随机选择最多 3 张轮播图</b>
                  <small>无轮播图时自动切换到 SKU 图</small>
                </button>
                <button type="button" role="tab" :class="{active: mainReferenceMode==='random_sku'}" :aria-selected="mainReferenceMode==='random_sku'" @click="selectMainReferenceMode('random_sku')">
                  <i class="reference-mode-icon">🎲</i>
                  <b>随机选择最多 3 张 SKU 图</b>
                  <small>从原始 SKU 图中随机挑选</small>
                </button>
                <button type="button" role="tab" :class="{active: mainReferenceMode==='manual'}" :aria-selected="mainReferenceMode==='manual'" @click="mainReferenceMode='manual'">
                  <i class="reference-mode-icon">👆</i>
                  <b>手动选择参考图</b>
                  <small>轮播图和 SKU 图可混选，最多 9 张</small>
                </button>
              </div>
              <div v-if="mainReferenceMode==='manual'" class="main-reference-groups">
                <div class="main-reference-row"><strong>轮播图</strong><div class="reference-picker"><label v-for="item in mainCarouselReferenceItems" :key="item.image_url" :class="{selected:selectedMainReferences.includes(item.image_url)}"><input type="checkbox" :checked="selectedMainReferences.includes(item.image_url)" :disabled="selectedMainReferences.length>=9 && !selectedMainReferences.includes(item.image_url)" @change="toggleMainReference(item.image_url)"/><img :src="imageUrl(item.image_url)" :alt="item.sku || '轮播图'"/><span>{{item.sku || '轮播图'}}</span></label><p v-if="!mainCarouselReferenceItems.length" class="empty">暂无轮播图</p></div></div>
                <div class="main-reference-row"><strong>SKU 图</strong><div class="reference-picker"><label v-for="item in mainSkuReferenceItems" :key="item.image_url" :class="{selected:selectedMainReferences.includes(item.image_url)}"><input type="checkbox" :checked="selectedMainReferences.includes(item.image_url)" :disabled="selectedMainReferences.length>=9 && !selectedMainReferences.includes(item.image_url)" @change="toggleMainReference(item.image_url)"/><img :src="imageUrl(item.image_url)" :alt="item.sku || 'SKU 图'"/><span>{{item.sku || 'SKU 图'}}</span></label><p v-if="!mainSkuReferenceItems.length" class="empty">暂无 SKU 图</p></div></div>
              </div>
              <div class="workspace-params">
                <div class="workspace-settings-grid">
                  <label class="workspace-prompt-field">
                    <span>创作要求</span>
                    <textarea v-model="mainParams.prompt" rows="2" maxlength="1000" placeholder="例如：以参考图为基础生成突出商品主体的电商首图，背景简洁、光线自然"></textarea>
                  </label>
                  <div class="workspace-settings-row">
                    <label>AI 模型<select v-model="mainParams.provider"><option v-for="provider in availableAiProviders" :key="provider.provider" :value="provider.provider">{{provider.display_name}} · {{provider.model}}</option></select></label>
                    <label>比例<select v-model="mainParams.ratio" :disabled="providerUsesFixedSquare(mainParams.provider)"><option>1:1</option><option>3:4</option></select></label>
                    <label>清晰度<select v-model="mainParams.quality"><option>1K</option></select></label>
                    <button class="primary workspace-create-button" :disabled="!!imageTaskCreatingType || (!mainCarouselReferenceItems.length && !mainSkuReferenceItems.length)" @click="createDraftImageTasks('main_image')">{{imageTaskCreatingType==='main_image' ? '创建中…' : '开始创作首图'}}</button>
                  </div>
                </div>
              </div>
              <div v-if="workspaceMainTasks().length" class="workspace-task-panel">
                <div class="workspace-task-panel-head">
                  <b>相关首图任务</b>
                  <button class="ghost workspace-task-refresh" :disabled="imageTasksRefreshing" @click="refreshWorkspaceTasks">{{imageTasksRefreshing ? '刷新中…' : '刷新'}}</button>
                </div>
                <div class="workspace-task-list">
                  <div class="workspace-task-row workspace-task-row-head carousel-task-row"><span>素材</span><span>提示词</span><span>状态</span><span>结果</span><span>操作</span></div>
                  <div v-for="task in workspaceMainTasks()" :key="task.id" class="workspace-task-row carousel-task-row">
                    <button v-if="task.parameters?.print_url" type="button" class="workspace-task-thumb" title="查看创作素材" @click.stop.prevent="openImagePreview(task.parameters.print_url, '创作素材')"><img :src="imageUrl(task.parameters.print_url)" alt="创作素材"/></button>
                    <span v-else class="workspace-task-dash">—</span>
                    <span class="workspace-task-prompt" :title="task.parameters?.creative_requirement || ''">{{task.parameters?.creative_requirement || '—'}}</span>
                    <span class="workspace-task-status">
                      <span class="chip" :class="taskStatusClass(task.status)">{{taskStatusLabel[task.status] || task.status || '—'}}</span>
                      <small>#{{task.id}} · 已提交 {{task.submit_attempts || 0}} 次</small>
                    </span>
                    <button v-if="task.result_urls?.[0]" type="button" class="workspace-task-thumb" title="查看结果图" @click.stop.prevent="openImagePreview(task.result_urls[0], `任务 #${task.id} 结果图`)"><img :src="imageUrl(task.result_urls[0])" :alt="`任务 #${task.id} 结果图`"/></button>
                    <span v-else class="workspace-task-dash">—</span>
                    <span class="workspace-task-actions">
                      <button v-if="taskHasSuccessfulResult(task)" :class="isWorkspaceTaskSelected(task,task.result_urls[0]) ? 'secondary' : 'primary'" :title="isWorkspaceTaskSelected(task,task.result_urls[0]) ? '点击取消采用' : '点击采用'" @click="toggleWorkspaceMainTask(task)">{{isWorkspaceTaskSelected(task,task.result_urls[0]) ? '已采用' : '采用'}}</button>
                      <button v-if="task.status==='failed'" class="secondary" :disabled="retryingWorkspaceTaskId===task.id" @click="retryWorkspaceTask(task)">{{retryingWorkspaceTaskId===task.id ? '重试中…' : imageTaskRetryLabel(task)}}</button>
                    </span>
                  </div>
                </div>
              </div>
              <div v-if="currentGeneratedMainImage" class="main-image-preview adopted-main-image-preview">
                <img :src="imageUrl(currentGeneratedMainImage.image_url)" alt="AI 生成图片"/>
                <span>已采用图片</span>
              </div>
            </section>
            <section v-if="workspaceFailedTasks().length" class="workspace-card">
              <div class="workspace-card-header"><span class="workspace-step-badge">!</span><div><h3>存在失败的作图任务</h3><p>失败任务会显示在当前制作阶段的“制作失败”筛选中；重试或忽略后会按当前任务状态重新归类。</p></div></div>
              <div class="workspace-task-actions"><template v-for="task in workspaceFailedTasks()" :key="task.id"><button class="secondary" :disabled="retryingWorkspaceTaskId===task.id" @click="retryWorkspaceTask(task)">{{retryingWorkspaceTaskId===task.id?'重试中…':`${imageTaskRetryLabel(task)} #${task.id}`}}</button><button class="ghost" @click="ignoreWorkspaceTaskFailure(task)">忽略并继续</button></template></div>
            </section>
            <section v-if="imageWorkspaceMode==='full'" class="workspace-card final-image-preview-card">
              <div class="workspace-card-header">
                <span class="workspace-step-badge">3</span>
                <div>
                  <h3>最终商品图片预览</h3>
                  <p>拖动图片调整最终顺序；第 1 张就是首图，合计不超过 9 张。</p>
                </div>
                <span class="preview-count">{{draftImagePreviewUrls.length}} 张</span>
              </div>
              <div class="carousel-strip">
                <article v-for="(item,index) in draftFinalImageItems" :key="item.image_url" draggable="true" style="cursor:grab" @dragstart="draggedFinalImageUrl=item.image_url" @dragend="draggedFinalImageUrl=''" @dragover.prevent @drop="dropFinalImage(item.image_url)">
                  <span class="carousel-strip-index" :class="{'is-main': index===0}">{{index===0 ? '首' : index + 1}}</span>
                  <button type="button" class="carousel-strip-remove" title="从最终商品图片中移除" @click.stop="removeFinalImage(item.image_url)">×</button>
                  <img :src="imageUrl(item.image_url)" :alt="`商品图片 ${index+1}`"/>
                  <b>{{index===0 ? '1 · 首图' : `${index+1} · 轮播图`}}</b>
                </article>
                <div v-if="!draftImagePreviewUrls.length" class="carousel-empty">
                  <span class="carousel-empty-icon" aria-hidden="true">📦</span>
                  <strong>暂无最终图片</strong>
                  <small>没有自定义轮播图时，系统会自动使用 SKU 图。</small>
                </div>
              </div>
            </section>
          </main>
        </div>
        <div v-if="aiReviewContext?.kind==='workspace' && (aiPreparationProgress || aiPreparationBusy || aiPreparationError)" class="image-workspace-preparation"><AIImagePreparationPanel :progress="aiPreparationProgress" :busy="aiPreparationRunning" :continue-review="aiPreparationBusy" :submitting="aiPreparationSubmitting" :error="aiPreparationError" @retry="retryImagePreparation" @adjust="adjustImagePreparation" @background="backgroundImagePreparation"/></div>
        <div class="modal-actions image-workspace-actions">
          <div v-if="imageDraft?.workflow_stage==='carousel_pending'" class="carousel-confirm-next-step">
            <small>确认轮播图后</small>
            <label><input v-model="carouselConfirmNextStage" type="radio" value="main_image_pending"/>进入首图创作</label>
            <label><input v-model="carouselConfirmNextStage" type="radio" value="ready_to_publish"/>直接到待发布</label>
          </div>
          <small v-else>{{imageWorkspaceMode==='carousel' ? '采用轮播图后点击确认，将保存轮播图。' : '采用、移除和拖动排序仅在当前弹窗暂存；确认后一次保存到草稿。'}}</small>
          <button class="primary" :disabled="imageConfirmSaving || aiPreparationRunning || (aiReviewContext?.kind==='workspace' && aiPreparationFailed) || !!imageTaskCreatingType" @click="confirmDraftImages">{{imageConfirmSaving ? '保存中…' : imageDraft?.workflow_stage==='carousel_pending' ? (carouselConfirmNextStage==='ready_to_publish' ? '确认轮播图并到待发布' : '确认轮播图并进入首图创作') : imageDraft?.workflow_stage==='main_image_pending' ? '确认主图并进入待发布' : '保存到草稿'}}</button>
        </div>
      </template>
    </section>
  </div>
  <div v-if="showMainApplyDialog && pendingMainApply" class="modal-backdrop"><section class="modal-card"><button class="modal-close" @click="showMainApplyDialog=false">×</button><h2>选择要移除的轮播图</h2><p>当前已有 9 张轮播图，新首图会成为第 1 张并占用一个位置。</p><label>移除轮播图<select v-model="mainRemoveSku"><option v-for="item in imageDraft?.carousel_items || []" :key="item.image_url" :value="item.image_url">{{item.sku || 'AI 首图'}}</option></select></label><div class="modal-actions"><button class="ghost" @click="showMainApplyDialog=false">取消</button><button class="primary" @click="applyImageTaskResult(pendingMainApply.task,pendingMainApply.url,mainRemoveSku)">移除并采用首图</button></div></section></div>
  <div v-if="showGroupDialog" class="modal-backdrop" @click.self="showGroupDialog=false">
    <section v-if="showGroupDialog" class="modal-card"><h2>新增模板分类</h2><label>分类名称<input v-model="newGroupName" placeholder="例如：夏季服装" @keyup.enter="createGroup" /></label><div class="modal-actions"><button class="ghost" @click="showGroupDialog=false">取消</button><button class="primary" @click="createGroup">确认新增</button></div></section>
  </div>
  <div v-if="showOperatorGroupDialog" class="modal-backdrop" @click.self="showOperatorGroupDialog=false"><section class="modal-card"><h2>{{editingOperatorGroup ? '运营组更名' : '新增运营组'}}</h2><p>{{editingOperatorGroup ? '更改组名不会影响成员归属。' : '每组必须有一位组长；可以选择本公司已启用的普通运营。'}}</p><label>组名 <b class="required">*</b><input v-model="operatorGroupForm.name" maxlength="80" placeholder="请输入组名" /></label><label v-if="!editingOperatorGroup">组长 <b class="required">*</b><select v-model="operatorGroupForm.leader_user_id"><option :value="null">请选择组长</option><option v-for="member in members.filter(item => item.role === 'member' && item.is_active)" :key="member.id" :value="member.id">{{member.name}} · {{operatorGroupName(member.group_id)}}</option></select></label><p v-if="!editingOperatorGroup && !members.some(item => item.role === 'member' && item.is_active)" class="operator-group-hint">请先新增或启用一位普通运营。</p><p v-if="operatorGroupError" class="error modal-error">{{operatorGroupError}}</p><div class="modal-actions"><button class="ghost" @click="showOperatorGroupDialog=false">取消</button><button class="primary" :disabled="operatorGroupSaving" @click="saveOperatorGroup">{{operatorGroupSaving ? '保存中…' : '保存'}}</button></div></section></div>
  <div v-if="showMemberDialog" class="modal-backdrop" @click.self="showMemberDialog=false"><section class="modal-card"><h2>{{editingMember ? '编辑成员' : '新增成员'}}</h2><p>{{editingMember ? '留空密码即可保持原密码不变。' : '姓名、用户代码、邮箱和密码为必填项。'}}</p><label>姓名 <b class="required">*</b><input v-model="memberForm.name" maxlength="80" placeholder="请输入姓名" /></label><label>用户代码 <b class="required">*</b><input v-model="memberForm.user_code" maxlength="2" placeholder="例如：CN（两个字符）" /></label><label>邮箱 <b class="required">*</b><input v-model="memberForm.email" type="email" placeholder="name@example.com" /></label><label>登录密码<input v-model="memberForm.password" type="password" minlength="8" :placeholder="editingMember ? '留空则不修改' : '至少 8 个字符'" /></label><label>角色<select v-model="memberForm.role" @change="resetMemberGroup" :disabled="['team_leader','design_leader'].includes(editingMember?.role)"><option value="member">普通运营／组员</option><option value="team_leader">运营组长</option><option value="designer">普通美工</option><option value="design_leader">美工组长</option></select></label><label>{{memberIsDesigner(memberForm) ? '美工组' : '运营组'}}<select v-if="memberIsDesigner(memberForm)" v-model="memberForm.design_group_id" :disabled="editingMember?.role==='design_leader'"><option :value="null">未分组</option><option v-for="group in designGroups" :key="group.id" :value="group.id">{{group.name}}</option></select><select v-else v-model="memberForm.group_id" :disabled="editingMember?.role==='team_leader'"><option :value="null">未分组</option><option v-for="group in operatorGroups" :key="group.id" :value="group.id">{{group.name}}</option></select></label><p v-if="['team_leader','design_leader'].includes(memberForm.role) && !['team_leader','design_leader'].includes(editingMember?.role)" class="operator-group-hint">保存后，该组原组长将自动转为组员。</p><p v-if="['team_leader','design_leader'].includes(editingMember?.role)" class="operator-group-hint">要调整当前组长的角色、分组或状态，请先为本组任命新组长。</p><p v-if="memberFormError" class="error modal-error">{{memberFormError}}</p><div class="modal-actions"><button class="ghost" @click="showMemberDialog=false">取消</button><button class="primary" :disabled="memberSaving" @click="saveMember">{{memberSaving ? '保存中…' : '保存'}}</button></div></section></div>
  <div v-if="showDesignGroupDialog" class="modal-backdrop" @click.self="!designGroupBusy && (showDesignGroupDialog=false)"><section class="modal-card"><h2>{{editingDesignGroup ? '编辑美工组' : '新增美工组'}}</h2><label>组名<input v-model="designGroupForm.name" maxlength="80"/></label><label v-if="!editingDesignGroup">组长<select v-model="designGroupForm.leader_user_id"><option :value="null">请选择普通美工</option><option v-for="member in members.filter(item=>item.role==='designer' && item.is_active)" :key="member.id" :value="member.id">{{member.name}}</option></select></label><p class="operator-group-hint">每组一名组长；在成员编辑中任命新组长时，原组长自动转为普通美工。</p><p v-if="designGroupError" class="error">{{designGroupError}}</p><div class="modal-actions"><button class="ghost" :disabled="designGroupBusy" @click="showDesignGroupDialog=false">取消</button><button class="primary" :disabled="designGroupBusy" @click="saveDesignGroup">{{designGroupBusy ? '保存中…' : '保存'}}</button></div></section></div>
  <div v-if="showResultReviewDialog" class="modal-backdrop" @click.self="showResultReviewDialog=false"><section v-dialog-focus="{close:()=>{showResultReviewDialog=false}}" class="modal-card batch-claim-dialog result-review-dialog" role="dialog" aria-modal="true" aria-labelledby="result-review-heading"><button class="modal-close" aria-label="关闭结果审核" @click="showResultReviewDialog=false">×</button><h2 id="result-review-heading">结果图质量标记</h2><p>标记可取消，不影响采用、下载和统计。</p><p v-if="resultReviewLoading">正在加载结果图…</p><TaskResultGallery v-else :tasks="resultReviewTasks" :token="token" @preview="openImagePreview($event,'生成结果')" @changed="refreshReviewedTasks"/></section></div>
  <div v-if="showImagePreparationDialog && !aiPreparationInline" class="modal-backdrop image-preparation-backdrop" @click.self="backgroundImagePreparation">
    <section v-dialog-focus="{close:backgroundImagePreparation,busy:aiPreparationSubmitting}" class="modal-card image-preparation-dialog" role="dialog" aria-modal="true" aria-labelledby="image-preparation-title"><header class="ai-settings-header"><div><span class="ai-settings-eyebrow">审核前保存</span><h2 id="image-preparation-title">图片永久保存</h2></div><button class="ai-dialog-close" :disabled="aiPreparationSubmitting" @click="backgroundImagePreparation">关闭</button></header><AIImagePreparationPanel :progress="aiPreparationProgress" :busy="aiPreparationRunning" :continue-review="aiPreparationBusy" :submitting="aiPreparationSubmitting" :error="aiPreparationError" @retry="retryImagePreparation" @adjust="adjustImagePreparation" @background="backgroundImagePreparation"/><p class="ai-settings-help">后台保存不代表已完成审核；返回原页面确认后才会采用。</p></section>
  </div>
  <div v-if="showCompanyStorage" class="modal-backdrop" @click.self="!grsaiStorageSaving && (showCompanyStorage=false)">
    <section v-dialog-focus="{close:()=>{showCompanyStorage=false},busy:grsaiStorageSaving}" class="modal-card ai-settings-dialog" role="dialog" aria-modal="true" aria-labelledby="company-storage-title">
      <header class="ai-settings-header"><div><span class="ai-settings-eyebrow">公司默认设置</span><h2 id="company-storage-title">AI 存储设置</h2><p>统一设置成员生成图片时使用的存储库。</p></div><button class="ai-dialog-close" :disabled="grsaiStorageSaving" aria-label="关闭存储设置" @click="showCompanyStorage=false">关闭</button></header>
      <form @submit.prevent="saveGrsaiStorage"><div class="ai-settings-body"><div class="ai-key-status"><strong>Grsai 图片直存</strong><span class="ai-storage-badge" :class="{enabled:grsaiCompanyEnabled}">{{grsaiCompanyEnabled ? '已启用' : '未启用'}}</span></div><p v-if="!grsaiCompanyEnabled" class="ai-settings-note">直存开关尚未启用，当前新任务使用原转存流程。启用需修改部署配置。</p><label class="ai-settings-field">公司默认存储库 ID<input v-model="companyStorageDraft" maxlength="120" :disabled="grsaiStorageSaving" placeholder="填写 Grsai 存储库 ID"/><small>新成员自动继承。留空时，继承公司默认的成员使用原转存流程。</small></label><p class="ai-settings-help">候选图保留 30 天；采用后永久保存。设置变更仅影响后续新任务。</p><div v-if="grsaiOverrideCount" class="ai-storage-reset"><div><strong>{{grsaiOverrideCount}} 位成员使用单独设置</strong><p>恢复后统一继承公司默认，平台密钥保持不变。</p></div><button type="button" class="ghost" :disabled="grsaiStorageSaving" @click="resetGrsaiStorage">恢复公司默认</button></div><p v-else class="ai-settings-inheritance">当前全员使用公司默认</p><p v-if="companyStorageError" class="ai-settings-feedback error" role="alert">{{companyStorageError}}</p></div><footer class="ai-settings-footer"><span></span><button type="button" class="ghost" :disabled="grsaiStorageSaving" @click="showCompanyStorage=false">取消</button><button type="submit" class="primary" :disabled="grsaiStorageSaving">{{grsaiStorageSaving ? '保存中…' : '保存设置'}}</button></footer></form>
    </section>
  </div>
  <MemberAISettings v-if="storageMember" :key="storageMember.id" :member="members.find(member=>member.id===storageMember.id) || storageMember" :providers="memberCredentialProviders" :company-storage-id="grsaiCompanyId" :direct-enabled="grsaiCompanyEnabled" :client="api" :authorization="headers" @close="storageMember=null" @changed="refreshMemberList"/>
  <div v-if="showMiaoshouDialog" class="modal-backdrop" @click.self="showMiaoshouDialog=false"><section class="modal-card"><h2>{{company?.miaoshou_configured?'更新':'配置'}}妙手 API Key</h2><p>App ID 和 App Secret 会加密保存，仅用于本公司的店铺同步与商品上架。保存后将立即重新同步店铺。</p><label>App ID<input v-model="miaoshouForm.app_id" maxlength="255" autocomplete="off" placeholder="请输入 App ID" /></label><label>App Secret<input v-model="miaoshouForm.app_secret" type="password" maxlength="500" autocomplete="new-password" placeholder="请输入 App Secret" @keyup.enter="saveMiaoshouAccount" /></label><div class="modal-actions"><button class="ghost" :disabled="miaoshouSaving" @click="showMiaoshouDialog=false">取消</button><button class="primary" :disabled="miaoshouSaving || !miaoshouForm.app_id.trim() || !miaoshouForm.app_secret.trim()" @click="saveMiaoshouAccount">{{miaoshouSaving?'保存中…':'保存并同步'}}</button></div></section></div>
  <div v-if="showShopManagersDialog" class="modal-backdrop" @click.self="showShopManagersDialog=false"><section class="modal-card"><h2>分配店铺管理人员</h2><p>{{managingShop?.name}}。被选中的运营成员可在该店铺创建、管理并上架商品。</p><label v-for="member in members.filter(item => item.role === 'member' || item.role === 'team_leader')" :key="member.id" class="manager-option"><input v-model="selectedManagerIds" :value="member.id" type="checkbox" />{{member.name}} <small>{{member.email}}</small></label><p v-if="!members.some(item => item.role === 'member' || item.role === 'team_leader')" class="empty">请先在成员管理中新增运营成员。</p><div class="modal-actions"><button class="ghost" @click="showShopManagersDialog=false">取消</button><button class="primary" :disabled="shopManagersSaving" @click="saveShopManagers">{{shopManagersSaving ? '保存中…' : '保存分配'}}</button></div></section></div>
  <div v-if="editingTemplateNote && user?.role==='design_leader'" class="modal-backdrop" @click.self="!templateNoteSaving && (editingTemplateNote=null)">
    <form class="modal-card template-note-dialog" role="dialog" aria-modal="true" aria-labelledby="template-note-title" @submit.prevent="saveTemplateNote" @keydown.esc="!templateNoteSaving && (editingTemplateNote=null)">
      <h2 id="template-note-title">{{editingTemplateNote.name}} · 美工备注</h2>
      <p>仅本公司的普通美工和美工组长可见。</p>
      <label for="template-note-text">备注内容</label>
      <textarea id="template-note-text" v-model="templateNoteText" maxlength="2000" rows="6" :disabled="templateNoteSaving" placeholder="填写版型要点、印花注意事项等"></textarea>
      <small>{{templateNoteText.length}} / 2000 · 留空保存可清除备注。</small>
      <p v-if="templateNoteError" class="error" role="alert">{{templateNoteError}}</p>
      <div class="modal-actions"><button type="button" class="ghost" :disabled="templateNoteSaving" @click="editingTemplateNote=null">取消</button><button type="submit" class="primary" :disabled="templateNoteSaving">{{templateNoteSaving ? '保存中…' : '保存备注'}}</button></div>
    </form>
  </div>
  <div v-if="showTemplateDialog" class="drawer-backdrop"><section class="template-drawer"><header><div><h2>{{editingTemplate ? '编辑产品模板' : '新增产品模板'}}</h2><p>完善模板信息后可直接用于 AI 创作。</p></div><button class="drawer-close" aria-label="关闭" :disabled="templateSaving" @click="showTemplateDialog=false">×</button></header><nav class="drawer-tabs"><button :class="{active:templateFormTab==='basic'}" @click="templateFormTab='basic'">模版信息</button><button :class="{active:templateFormTab==='product'}" @click="templateFormTab='product'">商品信息</button><button :class="{active:templateFormTab==='logistics'}" @click="templateFormTab='logistics'">物流信息</button><button :class="{active:templateFormTab==='ai-prompts'}" @click="templateFormTab='ai-prompts'">AI提示词</button></nav><div class="drawer-content"><div v-if="templateFormTab==='basic'" class="drawer-form"><label>模板名称<span>*</span><input v-model="newTemplateName" placeholder="例如：宽松短袖上衣" /></label><label>模板图片<span>*</span><input accept="image/png,image/jpeg,image/webp" type="file" @change="onCoverChange" /><small>{{newTemplateImage ? newTemplateImage.name : editingTemplate?.cover_url ? '保留当前图片' : '支持 JPG、PNG、WebP，最大 3MB'}}</small><div v-if="newTemplateImagePreview" class="template-upload-preview"><img :src="newTemplateImagePreview" alt="模板图片预览" /></div></label><label>模板描述<span>*</span><textarea v-model="newTemplateDescription" maxlength="500" placeholder="描述产品材质、版型和适用的印花区域"></textarea></label><label>模板分类<span>*</span><select v-model="newTemplateGroupId"><option :value="null" disabled>请选择模板分类</option><option v-for="group in templateGroups" :key="group.id" :value="group.id">{{group.name}}</option></select></label></div><div v-else-if="templateFormTab==='product'" class="drawer-form product-info-form"><label>产品描述<span>*</span><textarea v-model="newTemplateProductDescription" rows="4" maxlength="5000" placeholder="填写商品详情页的产品描述"></textarea></label><div class="sku-form"><section><strong><b>*</b> 尺码</strong><div class="sku-size-grid"><div v-for="(_, index) in newSkuSizeOptions" :key="index" class="sku-size-row"><input v-model="newSkuSizeOptions[index]" maxlength="50" placeholder="例如：M"/><small>{{newSkuSizeOptions[index].length}} / 50</small><button title="删除尺码" @click="newSkuSizeOptions.splice(index,1)">×</button></div></div><button class="sku-add-option" @click="addSkuSize">＋ 添加选项</button></section><small class="sku-total">预计生成 {{Math.max(1,newSkuSizeOptions.filter(value=>value.trim()).length)}} 个 SKU</small></div><label>尺码图<span>*</span><input accept="image/png,image/jpeg,image/webp" type="file" @change="onSizeChartChange" /><small>{{newTemplateSizeChart ? newTemplateSizeChart.name : editingTemplate?.size_chart_url ? '保留当前尺码图' : '支持 JPG、PNG、WebP，最多上传 1 张，最大 3MB'}}</small><div v-if="newTemplateSizeChartPreview" class="template-upload-preview"><img :src="newTemplateSizeChartPreview" alt="尺码图预览" /></div></label></div><div v-else-if="templateFormTab==='ai-prompts'" class="drawer-form ai-prompts-form"><label>AI生成标题要求（选填）<textarea v-model="newTemplateTitleTemplate" rows="4" maxlength="500" placeholder="例如：品类放在开头，突出已确认的长袖与花卉图案，避免促销词"></textarea><small>仅用于“AI 生成标题”，可在生成时补充。词库生成不使用此要求；商品确认属性、补充 AI 识图提示词及站点兜底标题在“标题词库 → 模板配置”中维护。</small></label><div><h3>AI生成素材提示</h3><p>为印花贴合保存可复用的创作要求；在 AI 创作页选择模板后可一键填充并继续修改。</p></div><section v-for="(prompt, index) in newTemplateAiPrompts" :key="index" class="ai-prompt-editor"><div><b>提示词 {{index + 1}}</b><button type="button" class="danger" @click="removeTemplateAiPrompt(index)">删除</button></div><label>名称<input v-model="prompt.name" maxlength="80" placeholder="例如：自然布料贴合" /></label><label>提示词内容<textarea v-model="prompt.content" maxlength="1000" placeholder="描述印花贴合方式、细节、光影等创作要求"></textarea></label></section><button type="button" class="secondary ai-prompt-add" @click="addTemplateAiPrompt">＋ 新增提示词</button></div><div v-else class="drawer-form logistics-form"><h3>物流信息 <span title="用于运费及配送计算">?</span></h3><label><b>*</b> 包裹重量<div class="unit-input"><input v-model.number="newPackageWeight" type="number" min="0.001" step="0.001" placeholder="请输入重量" /><span>KG</span></div></label><label><b>*</b> 包裹尺寸<div class="dimension-inputs"><label><input v-model.number="newPackageLength" type="number" min="0.1" step="0.1" placeholder="长" /><span>cm</span></label><label><input v-model.number="newPackageWidth" type="number" min="0.1" step="0.1" placeholder="宽" /><span>cm</span></label><label><input v-model.number="newPackageHeight" type="number" min="0.1" step="0.1" placeholder="高" /><span>cm</span></label></div></label></div></div><footer><button class="ghost" :disabled="templateSaving" @click="showTemplateDialog=false">取消</button><button class="primary" :disabled="templateSaving" @click="createTemplate">{{templateSaving ? '上传中…' : (editingTemplate ? '保存修改' : '确认新增')}}</button></footer></section></div>
  <div v-if="previewImageUrl" class="image-preview-backdrop" @click.self="closeImagePreview">
    <section v-dialog-focus="{ close: closeImagePreview }" class="image-preview-modal" role="dialog" aria-modal="true" aria-label="图片预览">
      <button type="button" class="modal-close" aria-label="关闭大图" @click="closeImagePreview">×</button>
      <img :src="previewImageUrl" :alt="previewImageAlt" />
    </section>
  </div>
  <div v-if="productLibraryOrderProduct" class="modal-backdrop" @click.self="closeProductLibraryOrders"><section class="modal-card product-library-orders-dialog" role="dialog" aria-modal="true" aria-labelledby="product-library-orders-heading"><button class="modal-close" aria-label="关闭订单详情" @click="closeProductLibraryOrders">×</button><h2 id="product-library-orders-heading">订单详情</h2><p>{{productLibraryOrderProduct.sku}}</p><div class="product-library-orders-table" :aria-busy="productLibraryOrderLoading"><div class="product-library-orders-head"><span>下单时间</span><span>订单编号</span><span>店铺</span><span>产品 ID</span><span>数量</span></div><div v-for="(order, index) in productLibraryOrders" :key="index" class="product-library-orders-row"><span>{{new Date(order.ordered_at).toLocaleString()}}</span><span :title="order.order_number">{{order.order_number}}</span><span :title="order.shop_name">{{order.shop_name}}</span><span :title="order.product_id">{{order.product_id}}</span><strong>{{order.quantity}}</strong></div><div v-if="!productLibraryOrders.length && !productLibraryOrderLoading" class="empty">暂无订单</div><div v-if="productLibraryOrderLoading" class="product-library-orders-loading" role="status">正在加载订单…</div></div><footer class="draft-pagination product-library-orders-pagination"><span>共 {{productLibraryOrderCount}} 单 · {{productLibraryOrderTotal}} 条明细</span><label>每页 <select v-model.number="productLibraryOrderPageSize" :disabled="productLibraryOrderLoading" @change="changeProductLibraryOrderPageSize"><option v-for="size in pageSizeOptions" :key="size" :value="size">{{size}}</option></select> 条</label><button :disabled="productLibraryOrderLoading || productLibraryOrderPage===1" @click="changeProductLibraryOrderPage(productLibraryOrderPage-1)">上一页</button><span>第 {{productLibraryOrderPage}} / {{productLibraryOrderPageCount}} 页</span><button :disabled="productLibraryOrderLoading || productLibraryOrderPage===productLibraryOrderPageCount" @click="changeProductLibraryOrderPage(productLibraryOrderPage+1)">下一页</button></footer></section></div>
  <div v-if="showProductLibraryTemplateDialog" class="modal-backdrop" @click.self="!productLibraryTemplateSaving && (showProductLibraryTemplateDialog=false)"><section class="modal-card product-library-template-dialog"><button class="modal-close" :disabled="productLibraryTemplateSaving" aria-label="关闭批量设置模版" @click="showProductLibraryTemplateDialog=false">×</button><h2>批量设置模版</h2><p>将为 {{selectedProductLibraryIds.length}} 条数据设置同一模版，原模版将被替换，SKU 和使用状态保持不变。</p><label>目标模版<TemplateSelect v-model="productLibraryTargetTemplateId" :disabled="productLibraryTemplateSaving" :templates="templates"/></label><div class="modal-actions"><button class="ghost" :disabled="productLibraryTemplateSaving" @click="showProductLibraryTemplateDialog=false">取消</button><button class="primary" :disabled="productLibraryTemplateSaving || !productLibraryTargetTemplateId" @click="saveProductLibraryTemplate">{{productLibraryTemplateSaving ? '保存中…' : '确认设置'}}</button></div></section></div>
  <div v-if="toast" class="toast" role="alert" style="position:fixed;top:24px;left:50%;z-index:1000;transform:translateX(-50%);padding:12px 18px;border-radius:10px;background:var(--erp-text);color:#fff;box-shadow:0 10px 28px rgb(var(--erp-shadow-rgb) / 25%);font-size:14px">{{ toast }}</div>
  <div v-if="showMaterialUploadDialog" class="modal-backdrop" @click.self="showMaterialUploadDialog=false">
    <section class="modal-card material-draft-dialog claim-materials-dialog material-upload-dialog" @scroll.capture="materialHoverPreview=null" role="dialog" aria-modal="true" aria-labelledby="material-upload-title">
      <button class="modal-close" @click="showMaterialUploadDialog=false">×</button><h2 id="material-upload-title">上传本地素材</h2>
      <p>共 {{pendingMaterialUploadFiles.length}} 张图片，默认不侵权，可逐张或批量修改。</p>
      <p>效果图分类按模板共享，勾选图片后可批量应用；没有效果图分类时请先在创作资源中新增白底图。</p><label>产品模板<TemplateSelect v-model="materialUploadTemplateId" :templates="templates"/></label>
      <div class="material-import-toolbar"><button type="button" class="secondary" @click="pendingMaterialUploadFiles.forEach(item=>item.selected=true)">全选</button><button type="button" class="secondary" @click="pendingMaterialUploadFiles.forEach(item=>item.selected=false)">取消全选</button><InfringementActions :disabled="!pendingMaterialUploadFiles.some(item=>item.selected)" @set="setUploadInfringement"/></div>
      <div class="material-style-actions"><StyleSelect v-model="uploadStyleTargetId" :styles="materialStyles" :template-id="materialUploadTemplateId" :disabled="materialStylesLoading"/><button type="button" class="secondary" :disabled="!pendingMaterialUploadFiles.some(item=>item.selected) || !materialUploadTemplateId || materialStylesLoading" @click="applySelectedStyle(pendingMaterialUploadFiles,uploadStyleTargetId)">应用到选中图片</button></div>
      <div class="material-pending-head" aria-hidden="true"><span></span><span>图片</span><span>文件名</span><span>效果图分类</span><span>侵权状态</span></div><ul class="material-pending-list" aria-label="待上传图片">
        <li v-for="(item,index) in pendingMaterialUploadFiles" :key="index" class="material-pending-row" :class="{selected:item.selected}">
          <input v-model="item.selected" type="checkbox" :aria-label="`选择图片 ${item.file.name}`"/>
          <img :src="item.preview" :alt="item.file.name" class="material-pending-thumbnail" tabindex="0" @pointerenter="showMaterialHoverPreview($event,item.preview,item.file.name)" @pointerleave="materialHoverPreview=null" @focus="showMaterialHoverPreview($event,item.preview,item.file.name)" @blur="materialHoverPreview=null"/>
          <div class="material-pending-info"><b :title="item.file.name">{{item.file.name}}</b></div><span class="material-style-badge material-pending-style" :class="{ungrouped:!item.style_id}" :title="materialStyleLabels.get(item.style_id ?? 0) || '未分组'">{{materialStyleLabels.get(item.style_id ?? 0) || '未分组'}}</span>
          <InfringementToggle v-model="item.is_infringing"/>
        </li>
      </ul>
      <p v-if="materialUploadError" class="error">{{materialUploadError}}</p><div class="modal-actions"><button class="ghost" @click="showMaterialUploadDialog=false">取消</button><button class="primary" @click="uploadMaterialAssets">确认上传</button></div>
    </section>
  </div>
  <footer class="site-footer">
    <a href="https://beian.miit.gov.cn/" target="_blank" rel="noopener noreferrer">粤ICP备2026142752号-1</a>
  </footer>
  <Teleport to="body">
    <div v-if="(showMaterialUploadDialog || showMaterialImportDialog) && materialHoverPreview" class="batch-claim-hover-preview material-hover-preview" :style="{left:`${materialHoverPreview.left}px`,top:`${materialHoverPreview.top}px`,width:`${materialHoverPreview.width}px`,height:`${materialHoverPreview.height}px`}">
      <img :src="materialHoverPreview.url" :alt="materialHoverPreview.alt"/>
    </div>
  </Teleport>
  <MaterialTransferDialog :visible="showMaterialTransferResults" :items="materialTransferItems" @close="showMaterialTransferResults=false" @changed="refreshAfterMaterialTransfer"/>
</template>

<style scoped>
.account-header { gap:12px; }
.account-header h1 { white-space:nowrap; }
@media (max-width:560px) {
  .content header.account-header { gap:8px; padding-inline:12px; }
  .account-header h1 { font-size:18px; }
}
.sku-task-table .task-list-grid {
  grid-template-columns:.42fr .55fr .75fr .8fr .95fr 1.2fr 1.1fr .75fr minmax(0,1.35fr) 1.05fr .75fr minmax(0,1.3fr) 1.65fr;
  min-width:1420px;
}
.task-detail-materials { display:flex; align-items:flex-start; gap:18px; }
.task-detail-materials > section { min-width:0; }
.task-detail-materials > section + section { flex:none; }
.task-detail-materials .task-detail-thumbnails { margin-top:4px; }
.task-detail-thumbnails button { display:block; flex:none; padding:0; }
.task-detail-thumbnails img { display:block; object-fit:contain; }
.task-detail-text { white-space:pre-wrap; overflow-wrap:anywhere; }
.task-detail-external-id code { min-width:0; overflow-wrap:anywhere; }
.task-detail-external-id > :not(code) { flex:none; }
.task-detail-subheading { color:var(--erp-text-secondary); font-size:13px; font-weight:600; }
.task-detail-reference { flex:none; display:grid; gap:4px; margin:0; }
.print-fit-panel { display:grid; gap:16px; container:print-fit-form / inline-size; }
.print-fit-heading { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:flex-start; gap:10px 16px; }
.print-fit-heading p { margin:6px 0 0; font-size:13px; }
.print-fit-setup { border-top:1px solid var(--erp-border); padding-top:14px; }
.print-fit-setup-fields { display:grid; gap:16px; grid-template-columns:minmax(0,1fr); }
.print-fit-setup-fields > div { display:flex; flex-direction:column; min-width:0; }
.print-fit-setup-fields h3,.print-fit-field-label,.white-image-picker .white-image-label { font-size:13px; font-weight:600; }
.print-fit-setup-fields h3,.print-fit-field-label { display:block; margin:0 0 6px; }
.print-fit-asset-panel {
  display:flex;
  flex:1;
  flex-direction:column;
  border:1px dashed var(--erp-primary-border);
  border-radius:10px;
  background:var(--erp-surface-subtle);
}
.print-fit-asset-panel.has-assets { border-style:solid; border-color:var(--erp-control-border); }
.print-fit-asset-panel.has-error { border-color:#d24662; }
.print-fit-asset-panel:focus-within { box-shadow:var(--erp-focus-shadow); }
.print-fit-upload { flex:1; height:auto; min-height:150px; margin:0; border:0; border-radius:inherit; background:transparent; }
.print-fit-upload:focus-within { outline:none; }
.print-fit-upload > img { position:absolute; inset:0; width:100%; height:100%; object-fit:contain; }
.print-fit-stack { position:absolute; inset:0; container-type:size; pointer-events:none; }
.print-fit-stack img {
  position:absolute;
  top:50%;
  left:50%;
  width:min(70%,64cqh);
  aspect-ratio:4/5;
  object-fit:cover;
  border-radius:3px;
  box-shadow:0 3px 9px rgb(var(--erp-shadow-rgb) / 18%);
}
.print-fit-stack img:first-child { z-index:3; transform:translate(-50%,-50%) rotate(-3deg) scale(.94); }
.print-fit-stack img:nth-child(2) { z-index:2; transform:translate(-43%,-51%) rotate(8deg); }
.print-fit-stack img:nth-child(3) { z-index:1; transform:translate(-58%,-49%) rotate(-9deg); }
.print-fit-asset-tools { padding:5px 8px; border-top:1px solid var(--erp-border); }
.print-fit-asset-tools .creative-asset-error { margin:2px 4px; overflow-wrap:anywhere; }
.print-fit-asset-tools .manage-assets { display:block; min-height:28px; margin:0; padding:0 4px; }
.white-image-picker .template-select { margin-top:0; }
.white-image-picker > select,.print-fit-parameters select {
  width:100%;
  min-width:0;
  height:36px;
  padding:0 8px;
  border:1px solid var(--erp-control-border);
  border-radius:7px;
  background:var(--erp-surface);
  color:var(--erp-text);
  font-size:13px;
}
.white-image-picker > select { margin-top:6px; }
.white-image-picker .template-preview,.white-image-picker .white-image-empty { flex:1; height:auto; min-height:116px; }
.white-image-picker .template-preview img { position:absolute; inset:0; }
.print-fit-parameters { display:grid; grid-template-columns:minmax(0,1fr) minmax(84px,18%) minmax(76px,16%); gap:8px; }
.print-fit-parameters label,.print-fit-task-selector { display:grid; min-width:0; gap:4px; color:var(--erp-text-secondary); font-size:12px; font-weight:600; }
.print-fit-parameters select,.print-fit-task-selector select { min-width:0; height:40px; font-size:12px; text-overflow:ellipsis; }
.print-fit-task-selector { grid-column:1/-1; }
.print-fit-parameter-note { margin:0; color:var(--erp-muted); font-size:12px; }
.print-fit-footer {
  display:grid;
  grid-template-columns:minmax(0,1fr) minmax(214px,42%);
  align-items:end;
  gap:10px 12px;
  padding:10px 12px;
  border:1px solid var(--erp-border);
  border-radius:10px;
  background:var(--erp-surface-subtle);
}
.print-fit-footer .primary { min-height:40px; padding:6px 16px; }
.print-fit-footer .primary:disabled { cursor:not-allowed; opacity:.55; box-shadow:none; }
.print-fit-footer-info,.print-fit-parameter-note,.print-fit-task-status { grid-column:1/-1; min-width:0; }
.print-fit-footer-info .upload-progress { max-width:420px; margin:0; }
.print-fit-task-status { display:flex; flex-wrap:wrap; align-items:center; gap:4px 8px; color:var(--erp-muted); font-size:12px; }
.print-fit-task-status strong { color:var(--erp-text-secondary); }
@container print-fit-form (min-width:580px) {
  .print-fit-setup-fields { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .print-fit-settings { grid-column:1/-1; }
}
@container print-fit-form (min-width:850px) {
  .print-fit-footer { grid-template-columns:minmax(0,1fr) 54%; }
  .print-fit-parameters { grid-template-columns:minmax(0,1fr) minmax(84px,23%) minmax(76px,20.5%); }
}
@container print-fit-form (min-width:900px) {
  .print-fit-setup-fields { grid-template-columns:repeat(2,minmax(208px,.68fr)) minmax(0,1.84fr); }
  .print-fit-settings { grid-column:auto; }
}
@container print-fit-form (min-width:960px) {
  .print-fit-footer.has-task-selector { grid-template-columns:27% minmax(0,1fr) 29%; }
  .print-fit-task-selector { grid-column:auto; }
}
@container print-fit-form (max-width:580px) {
  .print-fit-footer { grid-template-columns:minmax(0,1fr); }
}
@container print-fit-form (max-width:360px) {
  .print-fit-parameters { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .print-fit-parameters label:first-child { grid-column:1/-1; }
}
.member-permission-heading { display:flex; align-items:center; gap:4px; }
.member-permission-info { display:grid; place-items:center; flex:none; width:24px; height:24px; padding:2px; border-radius:50%; color:var(--erp-muted); }
.member-permission-info:hover { background:var(--erp-primary-soft); color:var(--erp-primary); }
.member-permission-info:focus-visible { outline:2px solid var(--erp-primary); outline-offset:2px; }
.member-permission-info svg { width:18px; height:18px; }
.member-permission-dialog { position:relative; width:min(460px,calc(100vw - 32px)); }
.member-permission-dialog h2 { padding-right:24px; }
.member-permission-dialog ul { margin:0; padding-left:20px; color:var(--erp-text-secondary); font-size:14px; line-height:1.6; }
.member-permission-dialog li + li { margin-top:8px; }
.creative-confirmation { width:min(560px,calc(100vw - 32px)); max-height:calc(100dvh - 32px); overflow:auto; }
.creative-confirmation-fields { display:grid; gap:10px; margin:16px 0; font-size:13px; }
.creative-confirmation-fields > div { display:grid; grid-template-columns:90px minmax(0,1fr); gap:12px; }
.creative-confirmation-fields dt { color:var(--erp-text-secondary); font-weight:600; }
.creative-confirmation-fields dd { margin:0; overflow-wrap:anywhere; }
.carousel-image-workspace {
  width: min(960px, calc(100vw - 40px));
  height: min(820px, calc(100vh - 40px));
}

/* SKU 选择卡使用固定分区，避免长图挤出卡片并遮住下方信息。 */
.workspace-sku-scroll {
  align-items: flex-start;
  min-height: 184px;
  padding: 2px 2px 8px;
}

.workspace-sku-card {
  box-sizing: border-box;
  flex: 0 0 100px;
  width: 100px;
  height: 174px;
  grid-template-rows: 16px 110px 32px;
  gap: 4px;
  padding: 5px;
  overflow: hidden;
}

.workspace-sku-card .workspace-sku-check {
  width: 100%;
  height: 16px;
  justify-content: flex-start;
}

.workspace-sku-card .workspace-sku-image {
  box-sizing: border-box;
  width: 100%;
  height: 110px;
  min-height: 0;
  overflow: hidden;
  background: #fff;
}

.workspace-sku-card .workspace-sku-image img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.workspace-sku-card .workspace-sku-info {
  box-sizing: border-box;
  height: 32px;
  min-height: 0;
  align-content: center;
  overflow: hidden;
}

.workspace-sku-card .workspace-sku-info b {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.generated-carousel-strip article {
  cursor: default;
}

.workspace-params .workspace-settings-row {
  grid-template-columns: minmax(180px, 320px) 104px 104px auto;
  align-items: end;
  justify-content: start;
}

.workspace-create-button {
  align-self: end;
  min-height: 36px;
  margin: 0;
  white-space: nowrap;
}

.workspace-task-list {
  max-height: 264px;
  overflow-x: hidden;
  overflow-y: auto;
}

.workspace-task-row-head {
  position: sticky;
  top: 0;
  z-index: 2;
}

.adopted-main-image-preview {
  margin-top: 13px;
  margin-bottom: 0;
}

@media (max-width: 700px) {
  .workspace-params .workspace-settings-row {
    grid-template-columns: 1fr 1fr;
  }

  .workspace-create-button {
    width: 100%;
  }
}
</style>
