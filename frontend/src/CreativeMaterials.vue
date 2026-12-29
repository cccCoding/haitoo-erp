<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import axios, { type AxiosInstance } from 'axios'
import CreativeActionMenu from './CreativeActionMenu.vue'
import CreativeFolderPicker from './CreativeFolderPicker.vue'
import CreativeFolderMultiPicker from './CreativeFolderMultiPicker.vue'
import CreativeResourcePagination from './CreativeResourcePagination.vue'
import { folderPath, type CreativeFolder, type CreativeLibrary, type CreativeMaterialImage } from './creative-materials'
import { dialogFocus as vDialogFocus } from './dialog-focus'
import { imageSha256, runMaterialTransfers, transferItem, type MaterialTransferItem, type TransferResult } from './material-transfer'

interface LibraryFolder extends CreativeFolder {
  image_count: number
}

interface ImagePlacement extends CreativeMaterialImage {
  created_by_name?: string | null
  can_manage: boolean
}

interface ImageCreator {
  id: number
  name: string
}

interface CreativeImportItem extends MaterialTransferItem {
  sha256: string | null
  destinations: Record<number, TransferResult>
}

type Dialog = { kind: 'import' } | { kind: 'create'; parent: CreativeFolder | null }
  | { kind: 'rename' | 'move-folder' | 'delete-folder'; folder: CreativeFolder }
  | { kind: 'move-images' | 'copy-images'; images: ImagePlacement[]; sourceId: number }
  | { kind: 'delete-images'; ids: number[] }

type ImageMoveStatus = 'movable' | 'duplicate' | 'already-there'

const props = defineProps<{ api: AxiosInstance; token: string; library: CreativeLibrary; label: string; canManageFolders: boolean; imageUrl: (url: string) => string; initialFolderId: number | null }>()
const emit = defineEmits<{ preview: [url: string, name: string]; unauthorized: []; notice: [message: string]; createAi: [images: CreativeMaterialImage[], folderId: number] }>()
const headers = computed(() => ({ Authorization: `Bearer ${props.token}` }))
const requestConfig = computed(() => ({ headers: headers.value, params: { library: props.library } }))
const isCreativeMaterials = computed(() => props.library === 'materials')
const leafDepth = computed(() => isCreativeMaterials.value ? 3 : 2)
const leafParentDepth = computed(() => leafDepth.value - 1)
const leafDirectoryName = computed(() => isCreativeMaterials.value ? '三级目录' : '二级目录')
const folders = ref<LibraryFolder[]>([])
const libraryTotal = ref<number | null>(null)
const foldersById = computed(() => new Map(folders.value.map(folder => [folder.id, folder])))
const folderGroups = computed(() => {
  const groups = new Map<number | null, LibraryFolder[]>()
  for (const folder of folders.value) {
    const siblings = groups.get(folder.parent_id)
    if (siblings) siblings.push(folder)
    else groups.set(folder.parent_id, [folder])
  }
  return groups
})
const expanded = ref(new Set<number>())
const currentId = ref<number | null>(null)
const selectedChildId = ref<number | null>(null)
const path = computed(() => folderPath(foldersById.value, currentId.value))
const currentFolder = computed(() => foldersById.value.get(currentId.value ?? 0))
const renameFolder = { id: 'rename', label: '重命名目录' } as const
const moveFolder = { id: 'move-folder', label: '移动目录' } as const
const deleteFolder = { id: 'delete-folder', label: '删除目录', danger: true } as const
const subfolderActions = [renameFolder, moveFolder, deleteFolder]
const folderActions = computed(() => currentFolder.value && currentFolder.value.depth > 1
  ? subfolderActions : [renameFolder, deleteFolder])
const children = computed(() => folderGroups.value.get(currentId.value) ?? [])
const leafFolders = computed(() => {
  const folder = currentFolder.value
  if (folder?.depth === leafParentDepth.value) return children.value
  return folder?.depth === leafDepth.value ? folderGroups.value.get(folder.parent_id) ?? [] : []
})
const galleryFolder = computed(() => {
  if (currentFolder.value?.depth === leafDepth.value) return currentFolder.value
  return leafFolders.value.find(folder => folder.id === selectedChildId.value) ?? leafFolders.value[0]
})
const galleryFolderId = computed(() => galleryFolder.value?.id ?? null)
const selectedTreeFolderId = computed(() => galleryFolderId.value ?? currentId.value)
const hasLeaf = computed(() => folders.value.some(folder => folder.depth === leafDepth.value))
const treeRows = computed(() => {
  const rows: LibraryFolder[] = []
  function visit(parentId: number | null) {
    for (const folder of folderGroups.value.get(parentId) ?? []) {
      rows.push(folder)
      if (expanded.value.has(folder.id)) visit(folder.id)
    }
  }
  visit(null)
  return rows
})

const images = ref<ImagePlacement[]>([])
const creators = ref<ImageCreator[]>([])
const creatorId = ref<number | null>(null)
const total = ref(0)
const page = ref(1)
const galleryPageSizes = [50, 100, 500, 1000]
const pageSize = ref(galleryPageSizes[0])
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))
const selected = ref(new Set<number>())
const selectedImages = computed(() => images.value.filter(image => selected.value.has(image.id)))
const canManageSelection = computed(() => selectedImages.value.length > 0 && selectedImages.value.every(image => image.can_manage))
const allSelected = computed(() => images.value.length > 0 && selected.value.size === images.value.length)
const foldersLoading = ref(true)
const galleryLoading = ref(false)
const folderError = ref('')
const galleryError = ref('')
const notice = ref('')
let foldersRequest = 0
let initialFolderId = props.initialFolderId
let galleryRequest = 0
let disposed = false
const collator = new Intl.Collator('zh-CN', { numeric: true })
const imageCountFormat = new Intl.NumberFormat('zh-CN')

function imageCountText(count: number | null | undefined) {
  return count == null || folderError.value ? '—' : imageCountFormat.format(count)
}

function countedDirectoryLabel(name: string, count: number | null | undefined) {
  const text = imageCountText(count)
  return text === '—' ? undefined : `${name}，${text} 张图片`
}

function failure(error: unknown, fallback: string) {
  if (!axios.isAxiosError(error)) return fallback
  if (!disposed && error.response?.status === 401) emit('unauthorized')
  const detail = error.response?.data?.detail
  return typeof detail === 'string' ? detail : fallback
}

async function loadFolders() {
  const request = ++foldersRequest
  foldersLoading.value = true
  folderError.value = ''
  try {
    const { data } = await props.api.get<{ items: LibraryFolder[]; total_images: number }>('/creative-materials/folders', requestConfig.value)
    if (disposed || request !== foldersRequest) return
    const previousPath = path.value
    folders.value = data.items.sort((a, b) => collator.compare(a.name, b.name) || a.id - b.id)
    libraryTotal.value = data.total_images ?? null
    if (initialFolderId !== null) {
      if (foldersById.value.get(initialFolderId)?.depth === leafDepth.value) browse(initialFolderId)
      else emit('notice', '任务关联的三级目录已不可用')
      initialFolderId = null
    }
    if (currentId.value !== null && !foldersById.value.has(currentId.value)) {
      browse(previousPath.reverse().find(folder => foldersById.value.has(folder.id))?.id ?? null)
    }
    if (targetId.value !== null) dialogPath.value = folderPath(foldersById.value, targetId.value).map(folder => folder.id)
  } catch (error) {
    if (!disposed && request === foldersRequest) folderError.value = failure(error, '加载目录失败，请重试')
  } finally {
    if (request === foldersRequest) foldersLoading.value = false
  }
}

async function loadGallery() {
  const request = ++galleryRequest
  const folderId = galleryFolderId.value
  galleryError.value = ''
  selected.value.clear()
  if (folderId === null) {
    images.value = []
    total.value = 0
    galleryLoading.value = false
    return
  }
  galleryLoading.value = true
  try {
    const { data } = await props.api.get<{ items: ImagePlacement[]; total: number; creators?: ImageCreator[] }>('/creative-materials/images', {
      ...requestConfig.value,
      params: { ...requestConfig.value.params, folder_id: folderId, page: page.value, page_size: pageSize.value, creator_id: creatorId.value },
    })
    if (disposed || request !== galleryRequest) return
    creators.value = data.creators ?? []
    if (creatorId.value !== null && !creators.value.some(creator => creator.id === creatorId.value)) {
      creatorId.value = null
      return
    }
    total.value = data.total
    images.value = data.items
    if (page.value > pageCount.value) page.value = pageCount.value
  } catch (error) {
    if (disposed || request !== galleryRequest) return
    images.value = []
    galleryError.value = failure(error, '加载图片失败，请重试')
    if (axios.isAxiosError(error) && error.response?.status === 404) await loadFolders()
  } finally {
    if (request === galleryRequest) galleryLoading.value = false
  }
}

function expandFolderPath(id: number | null) {
  for (const folder of folderPath(foldersById.value, id)) {
    if (folder.depth < leafDepth.value) expanded.value.add(folder.id)
  }
}

function browse(id: number | null, resetChild = false) {
  if (currentId.value !== id || (resetChild && selectedChildId.value !== null)) {
    page.value = 1
    notice.value = ''
    selected.value.clear()
    selectedChildId.value = null
    currentId.value = id
  }
  expandFolderPath(id)
}

function selectFolder(id: number) {
  if (currentFolder.value?.depth !== leafParentDepth.value || foldersById.value.get(id)?.parent_id !== currentId.value) {
    browse(id)
    return
  }
  if (galleryFolderId.value !== id) {
    page.value = 1
    notice.value = ''
  }
  selectedChildId.value = id
  expandFolderPath(id)
}

function changePageSize(size: number) {
  page.value = 1
  pageSize.value = size
}

function toggleBranch(id: number) {
  if (expanded.value.has(id)) expanded.value.delete(id)
  else expanded.value.add(id)
}

function toggleImageSelection(id: number) {
  if (selected.value.has(id)) selected.value.delete(id)
  else selected.value.add(id)
}

function selectPage(event: Event) {
  selected.value = (event.target as HTMLInputElement).checked ? new Set(images.value.map(image => image.id)) : new Set()
}

const dialog = ref<Dialog | null>(null)
const dialogPath = ref<number[]>([])
const destinationIds = ref<number[]>([])
const name = ref('')
const busy = ref(false)
const dialogError = ref('')
const transfers = ref<CreativeImportItem[]>([])
const showingImportResults = ref(false)
const importResultHeading = ref<HTMLElement | null>(null)
const readingFiles = ref(false)
const checkingDuplicates = ref(false)
const duplicateCheckFailed = ref(false)
const folderDuplicates = ref<Record<number, Set<string>>>({})
const copyChecks = ref<Record<number, { available: number; duplicate: number }>>({})
const copyResults = ref<Record<number, { created: number; duplicate: number; error?: string }>>({})
const checkingCopy = ref(false)
const copyCheckFailed = ref(false)
let importRunTargets: number[] = []
const transferLabels = { pending: '待导入', running: '导入中', created: '成功', duplicate: '目录中已存在', error: '失败' }
const dialogTitles = { import: '导入图片', create: '新建目录', rename: '重命名目录', 'move-folder': '移动目录',
  'delete-folder': '删除目录', 'move-images': '移动图片', 'copy-images': '批量复制图片', 'delete-images': '删除图片' }
const targetId = computed(() => dialogPath.value[dialogPath.value.length - 1] ?? null)
const pickerDepth = computed(() => dialog.value?.kind === 'move-folder' ? dialog.value.folder.depth - 1 : leafDepth.value)
const hasTarget = computed(() => dialogPath.value.length === pickerDepth.value && targetId.value !== null
  && foldersById.value.get(targetId.value)?.depth === pickerDepth.value)
const destinations = computed(() => destinationIds.value.filter(id => foldersById.value.get(id)?.depth === leafDepth.value))
const importTargets = computed(() => dialog.value?.kind === 'import' && !showingImportResults.value ? destinations.value : [])
const copyAction = computed(() => dialog.value?.kind === 'copy-images' ? dialog.value : null)
const copyTargets = computed(() => copyAction.value ? destinations.value.filter(id => id !== copyAction.value?.sourceId) : [])
const showingCopyResults = computed(() => Object.keys(copyResults.value).length > 0)
const pendingCopyTargets = computed(() => copyTargets.value.filter(id => copyChecks.value[id]?.available !== 0))
const failedCopyTargets = computed(() => copyTargets.value.filter(id => copyResults.value[id]?.error))
const checkingImport = computed(() => readingFiles.value || checkingDuplicates.value)
const pendingImports = computed(() => transfers.value.filter(item => item.outcome === 'pending'
  && importTargets.value.some(id => !existsInFolder(item, id))))
const plannedImportCount = computed(() => pendingImports.value.reduce((total, item) =>
  total + importTargets.value.filter(id => !existsInFolder(item, id)).length, 0))
const existingImportCount = computed(() => transfers.value.reduce((total, item) => total + (showingImportResults.value
  ? Object.values(item.destinations).filter(result => result.outcome === 'duplicate').length
  : importTargets.value.filter(id => existsInFolder(item, id)).length), 0))
const successfulImportCount = computed(() => transfers.value.reduce((total, item) =>
  total + Object.values(item.destinations).filter(result => result.outcome === 'created').length, 0))
const failedImportCount = computed(() => transfers.value.reduce((total, item) => total + (item.sha256
  ? Object.values(item.destinations).filter(result => result.outcome === 'error').length
  : destinationIds.value.length), 0))
const retryableImports = computed(() => transfers.value.filter(item => item.outcome === 'error' && item.sha256
  && destinations.value.some(id => item.destinations[id]?.outcome === 'error')))
const moveAction = computed(() => dialog.value?.kind === 'move-images' ? dialog.value : null)
const pickerFolders = computed(() => {
  const sourceId = moveAction.value?.sourceId
  return sourceId === undefined ? folders.value : folders.value.filter(folder => folder.id !== sourceId)
})
const moveTarget = computed(() => moveAction.value && hasTarget.value && targetId.value !== moveAction.value.sourceId
  ? targetId.value : null)
const moveCheck = ref<{ folderId: number; statuses: Record<number, ImageMoveStatus> } | null>(null)
const moveCheckError = ref('')
const moveCheckVersion = ref(0)
const hasMoveCheck = computed(() => moveCheck.value !== null && moveCheck.value.folderId === moveTarget.value)
const checkingMove = computed(() => moveTarget.value !== null && !hasMoveCheck.value && !moveCheckError.value)
const moveRows = computed(() => moveAction.value?.images.map(image => ({
  image,
  status: hasMoveCheck.value ? moveCheck.value?.statuses[image.id] : undefined,
})) ?? [])
const movableImages = computed(() => moveRows.value.filter(row => row.status === 'movable'))
const duplicateMoveCount = computed(() => moveRows.value.filter(row => row.status === 'duplicate').length)
const alreadyInTargetCount = computed(() => moveRows.value.filter(row => row.status === 'already-there').length)
const moveLabels = { movable: '可移动', duplicate: '目录中已存在', 'already-there': '已在目标目录' }

watch(copyTargets, async (folderIds, _, onCleanup) => {
  copyChecks.value = {}
  copyCheckFailed.value = false
  checkingCopy.value = false
  if (!copyAction.value || !folderIds.length || showingCopyResults.value) return
  const imageIds = copyAction.value.images.map(image => image.id)
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  checkingCopy.value = true
  try {
    for (const folderId of folderIds) {
      try {
        const { data } = await props.api.post<{ statuses: Record<number, ImageMoveStatus> }>('/creative-materials/images/check-move', {
          folder_id: folderId, image_ids: imageIds,
        }, { ...requestConfig.value, signal: controller.signal })
        if (controller.signal.aborted) return
        const available = Object.values(data.statuses).filter(status => status === 'movable').length
        copyChecks.value[folderId] = { available, duplicate: imageIds.length - available }
      } catch (error) {
        if (controller.signal.aborted) return
        if (axios.isAxiosError(error) && error.response?.status === 401) emit('unauthorized')
        copyCheckFailed.value = true
      }
    }
  } finally {
    if (!controller.signal.aborted) checkingCopy.value = false
  }
})

watch([moveTarget, moveCheckVersion], async ([folderId], [previousFolderId], onCleanup) => {
  moveCheck.value = null
  moveCheckError.value = ''
  if (!moveAction.value || folderId === null) {
    if (moveAction.value) dialogError.value = ''
    return
  }
  if (folderId !== previousFolderId) dialogError.value = ''

  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const { data } = await props.api.post<{ statuses: Record<number, ImageMoveStatus> }>('/creative-materials/images/check-move', {
      folder_id: folderId, image_ids: moveAction.value.images.map(image => image.id),
    }, { ...requestConfig.value, signal: controller.signal })
    if (!controller.signal.aborted) moveCheck.value = { folderId, statuses: data.statuses }
  } catch (error) {
    if (!controller.signal.aborted) moveCheckError.value = failure(error, '检查移动状态失败，请重试')
  }
})

function existsInFolder(item: CreativeImportItem, folderId: number) {
  return item.sha256 !== null && folderDuplicates.value[folderId]?.has(item.sha256)
}

function folderLabel(id: number) {
  return folderPath(foldersById.value, id).map(folder => folder.name).join(' / ') || '目标目录已不可用'
}

function importRowLabel(item: CreativeImportItem) {
  if (!showingImportResults.value && item.outcome === 'pending' && importTargets.value.length) {
    return importTargets.value.some(id => !existsInFolder(item, id)) ? '待导入' : transferLabels.duplicate
  }
  return transferLabels[item.outcome]
}

function releasePreview(item: CreativeImportItem) {
  if (!item.preview) return
  URL.revokeObjectURL(item.preview)
  item.preview = undefined
}

function clearTransfers() {
  transfers.value.forEach(releasePreview)
  transfers.value = []
}

function removeTransfer(item: CreativeImportItem) {
  releasePreview(item)
  transfers.value = transfers.value.filter(entry => entry.id !== item.id)
}

function openDialog(action: Dialog) {
  name.value = action.kind === 'rename' ? action.folder.name : ''
  dialogPath.value = []
  destinationIds.value = action.kind === 'import' && galleryFolder.value ? [galleryFolder.value.id] : []
  dialogError.value = ''
  clearTransfers()
  copyResults.value = {}
  showingImportResults.value = false
  readingFiles.value = false
  dialog.value = action
}

function openImageAction(kind: 'move-images' | 'copy-images', items: ImagePlacement[]) {
  if (galleryFolderId.value === null || !items.length) return
  openDialog({ kind, images: items, sourceId: galleryFolderId.value })
}

function closeDialog() {
  if (busy.value) return
  if (dialog.value?.kind === 'import' && destinations.value.length && !destinations.value.includes(galleryFolderId.value ?? 0)
    && (successfulImportCount.value || (showingImportResults.value && existingImportCount.value))) {
    selectFolder(destinations.value[0])
  }
  dialog.value = null
  clearTransfers()
  readingFiles.value = false
}

async function addFiles(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = ''
  if (!files.length || readingFiles.value || busy.value) return

  const activeDialog = dialog.value
  const checkedFiles: { file: File; sha256: string | null; error?: string }[] = []
  readingFiles.value = true
  for (const file of files) {
    if (disposed || dialog.value !== activeDialog) return
    let sha256: string | null = null
    let error: string | undefined
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type) || file.size < 1 || file.size > 3 * 1024 * 1024) {
      error = '请选择 3 MB 以内的 JPG、PNG 或 WebP 图片'
    } else {
      try {
        sha256 = await imageSha256(file)
      } catch {
        error = '无法读取图片，请重新选择文件'
      }
    }
    checkedFiles.push({ file, sha256, error })
  }
  if (disposed || dialog.value !== activeDialog) return
  const queuedDigests = new Set(transfers.value.filter(item => item.outcome === 'pending' || item.outcome === 'error').map(item => item.sha256))
  const newItems: CreativeImportItem[] = []
  for (const { file, sha256, error } of checkedFiles) {
    if (sha256 && queuedDigests.has(sha256)) continue
    queuedDigests.add(sha256)
    const destinations = reactive<Record<number, TransferResult>>({})
    const item = transferItem(file.name, () => sha256 ? uploadCreativeImage(file, sha256, destinations) : Promise.resolve({ outcome: 'error', error }),
      sha256 ? URL.createObjectURL(file) : undefined)
    newItems.push({ ...item, sha256, destinations, outcome: error ? 'error' : 'pending', error })
  }
  if (newItems.length) transfers.value = [...transfers.value, ...newItems]
  readingFiles.value = false
}

watch([importTargets, transfers], async ([folderIds, items], _, onCleanup) => {
  folderDuplicates.value = {}
  duplicateCheckFailed.value = false
  checkingDuplicates.value = false
  const sha256s = [...new Set(items.flatMap(item =>
    item.sha256 && (item.outcome === 'pending' || item.outcome === 'error') ? [item.sha256] : []))]
  if (!folderIds.length || !sha256s.length) return

  const controller = new AbortController()
  onCleanup(() => controller.abort())
  checkingDuplicates.value = true
  try {
    // 匹配接口的单批上限，避免限制一次可选的图片总数。
    const batchSize = 200
    for (const folderId of folderIds) {
      const duplicates = new Set<string>()
      try {
        for (let offset = 0; offset < sha256s.length; offset += batchSize) {
          const { data } = await props.api.post<{ duplicate_sha256s: string[] }>('/creative-materials/images/check-duplicates', {
            folder_id: folderId, sha256s: sha256s.slice(offset, offset + batchSize),
          }, { ...requestConfig.value, signal: controller.signal })
          if (controller.signal.aborted) return
          for (const sha256 of data.duplicate_sha256s) duplicates.add(sha256)
        }
      } catch (error) {
        if (controller.signal.aborted) return
        duplicateCheckFailed.value = true
        if (axios.isAxiosError(error) && error.response?.status === 401) emit('unauthorized')
      }
      folderDuplicates.value[folderId] = duplicates
    }
  } finally {
    if (!controller.signal.aborted) checkingDuplicates.value = false
  }
})

async function uploadCreativeImage(file: File, sha256: string, results: Record<number, TransferResult>): Promise<TransferResult> {
  const folderIds = importRunTargets.filter(id => !results[id] || results[id].outcome === 'error')
  try {
    const { data } = await props.api.post('/uploads/creative-asset/presign', {
      content_type: file.type, content_length: file.size, sha256,
    }, { headers: headers.value })
    if (data.upload_url) await axios.put(data.upload_url, file, { headers: { 'Content-Type': file.type } })
    const { data: result } = await props.api.post<{ results: Record<number, TransferResult> }>('/creative-materials/images/import-to-folders', {
      folder_ids: folderIds, name: file.name, upload_token: data.upload_token, file_token: data.file_token,
    }, requestConfig.value)
    Object.assign(results, result.results)
  } catch (error) {
    const message = failure(error, '导入失败，请重试')
    for (const id of folderIds) results[id] = { outcome: 'error', error: message }
  }
  const outcomes = Object.values(results)
  return outcomes.find(result => result.outcome === 'error') ??
    { outcome: outcomes.some(result => result.outcome === 'created') ? 'created' : 'duplicate' }
}

async function importFiles(items = pendingImports.value) {
  if (busy.value || checkingImport.value || !destinations.value.length || !items.length) return
  importRunTargets = destinations.value
  notice.value = ''
  busy.value = true
  try {
    if (!showingImportResults.value) {
      for (const item of transfers.value) {
        if (!item.sha256) continue
        for (const id of importRunTargets) {
          if (existsInFolder(item, id)) item.destinations[id] = { outcome: 'duplicate' }
        }
        if (importRunTargets.every(id => item.destinations[id])) item.outcome = 'duplicate'
      }
    }
    for (const item of items) {
      item.outcome = 'pending'
      item.error = undefined
    }
    await runMaterialTransfers(items, () => !disposed)
    if (disposed) return
    await loadFolders()
    if (galleryFolderId.value !== null && importRunTargets.includes(galleryFolderId.value)) await loadGallery()
  } finally {
    busy.value = false
  }
  if (disposed) return
  const count = successfulImportCount.value
  if (count > 0 && count === transfers.value.length * destinationIds.value.length) {
    const directoryCount = destinationIds.value.length
    const pictureCount = transfers.value.length
    closeDialog()
    notice.value = `已导入 ${pictureCount} 张图片${directoryCount > 1 ? `到 ${directoryCount} 个目录` : ''}`
  } else {
    showingImportResults.value = true
    await nextTick()
    importResultHeading.value?.focus()
  }
}

async function copyFiles() {
  const action = copyAction.value
  const retrying = showingCopyResults.value
  const activeTargets = retrying ? failedCopyTargets.value : pendingCopyTargets.value
  if (!action || busy.value || checkingCopy.value || !activeTargets.length) return
  busy.value = true
  notice.value = ''
  const imageIds = action.images.map(image => image.id)
  if (!retrying) {
    for (const id of copyTargets.value) {
      if (!activeTargets.includes(id)) copyResults.value[id] = { created: 0, duplicate: imageIds.length }
    }
  }
  try {
    for (const folderId of activeTargets) {
      if (disposed) return
      try {
        const { data } = await props.api.post<{ created: number; duplicate: number }>('/creative-materials/images/copy', {
          source_folder_id: action.sourceId, folder_id: folderId, image_ids: imageIds,
        }, requestConfig.value)
        copyResults.value[folderId] = data
      } catch (error) {
        copyResults.value[folderId] = { created: 0, duplicate: 0, error: failure(error, '复制失败，请重试') }
      }
    }
    if (!disposed) await loadFolders()
  } finally {
    busy.value = false
  }
  if (disposed) return
  const results = Object.values(copyResults.value)
  if (results.every(result => !result.error && !result.duplicate)) {
    closeDialog()
    notice.value = `已复制 ${imageIds.length} 张图片到 ${results.length} 个目录`
  } else {
    await nextTick()
    importResultHeading.value?.focus()
  }
}

async function saveAction() {
  const action = dialog.value
  if (!action || busy.value || action.kind === 'import') return
  if (action.kind === 'copy-images') return copyFiles()
  if (action.kind === 'move-images' && (!hasMoveCheck.value || !movableImages.value.length)) return
  busy.value = true
  dialogError.value = ''
  const config = requestConfig.value
  const endpoint = '/creative-materials/folders'
  try {
    if (action.kind === 'create') {
      const { data } = await props.api.post<CreativeFolder>(endpoint, { name: name.value, parent_id: action.parent?.id ?? null }, config)
      await loadFolders()
      if (foldersById.value.has(data.id)) selectFolder(data.id)
    } else if (action.kind === 'rename' || action.kind === 'move-folder') {
      const changes = action.kind === 'rename' ? { name: name.value } : { parent_id: targetId.value }
      await props.api.patch(`${endpoint}/${action.folder.id}`, changes, config)
      await loadFolders()
      selectFolder(action.folder.id)
    } else if (action.kind === 'delete-folder') {
      await props.api.delete(`${endpoint}/${action.folder.id}`, config)
      await loadFolders()
    } else if (action.kind === 'move-images') {
      const skipped = duplicateMoveCount.value + alreadyInTargetCount.value
      const { data } = await props.api.patch<{ count: number }>('/creative-materials/images', {
        image_ids: movableImages.value.map(row => row.image.id), folder_id: targetId.value,
      }, config)
      notice.value = `已移动 ${data.count} 张图片${skipped ? `，跳过 ${skipped} 张` : ''}`
      await loadFolders()
      await loadGallery()
    } else if (action.kind === 'delete-images') {
      await props.api.post('/creative-materials/images/batch-delete', { image_ids: action.ids }, config)
      notice.value = `已删除 ${action.ids.length} 张图片`
      await loadFolders()
      await loadGallery()
    }
    dialog.value = null
  } catch (error) {
    dialogError.value = failure(error, '操作失败，请重试')
    if (axios.isAxiosError(error) && error.response?.status === 404) {
      await loadFolders()
      if (action.kind === 'delete-images' || action.kind === 'move-images') await loadGallery()
      if (action.kind === 'move-images') moveCheckVersion.value++
    }
    if (action.kind === 'move-images' && axios.isAxiosError(error) && error.response?.status === 409) {
      dialogError.value = '目标目录中的图片已变更，请核对最新结果后再确认。'
      moveCheckVersion.value++
    }
  } finally {
    busy.value = false
  }
}

onMounted(loadFolders)
onUnmounted(() => {
  disposed = true
  clearTransfers()
})
watch([galleryFolderId, creatorId, page, pageSize], ([folderId, creator], [previousFolderId, previousCreator]) => {
  if (folderId !== previousFolderId) {
    creators.value = []
    creatorId.value = null
  }
  if (folderId !== previousFolderId || creator !== previousCreator) {
    images.value = []
    total.value = 0
    if (page.value !== 1 || creator !== creatorId.value) {
      page.value = 1
      return
    }
  }
  void loadGallery()
})
</script>

<template>
  <section class="creative-library" :aria-label="label">
    <div class="library-sidebar" role="region" aria-label="目录导航">
      <div class="sidebar-heading"><strong>目录</strong><button v-if="canManageFolders && currentFolder" type="button" class="secondary compact" @click="openDialog({ kind: 'create', parent: null })">新建一级</button></div>
      <ul class="folder-tree">
        <li class="folder-tree-root">
          <button type="button" class="tree-root" :aria-current="currentId === null ? 'location' : undefined"
            :aria-label="countedDirectoryLabel('全部目录', libraryTotal)" @click="browse(null)">
            <span class="tree-name">全部目录</span>
            <span class="tree-count" aria-hidden="true">{{ imageCountText(libraryTotal) }}</span>
          </button>
        </li>
        <li v-for="folder in treeRows" :key="folder.id" :style="{ paddingInlineStart: `${(folder.depth - 1) * 15}px` }">
          <button v-if="folderGroups.get(folder.id)?.length" type="button" class="branch-toggle" :aria-expanded="expanded.has(folder.id)"
            :aria-label="`${expanded.has(folder.id) ? '折叠' : '展开'}${folder.name}`" @click="toggleBranch(folder.id)">{{ expanded.has(folder.id) ? '▾' : '▸' }}</button>
          <span v-else class="branch-spacer"></span>
          <button type="button" class="tree-folder" :title="folder.name"
            :class="{ 'tree-folder-context': currentId === folder.id && selectedTreeFolderId !== folder.id, 'tree-folder-leaf': folder.depth === leafDepth }"
            :aria-label="countedDirectoryLabel(folder.name, folder.image_count)"
            :aria-current="selectedTreeFolderId === folder.id ? 'location' : undefined"
            @click="folder.depth === leafDepth ? selectFolder(folder.id) : browse(folder.id, true)">
            <span class="tree-name">{{ folder.name }}</span>
            <span class="tree-count" aria-hidden="true">{{ imageCountText(folder.image_count) }}</span>
          </button>
        </li>
      </ul>
    </div>

    <div class="library-content">
      <div class="library-toolbar">
        <div class="library-path" role="navigation" aria-label="当前位置">
          <button type="button" :aria-current="currentId === null ? 'location' : undefined" @click="browse(null)">全部目录</button>
          <div v-for="folder in path" :key="folder.id" class="path-step">
            <span aria-hidden="true">/</span>
            <button type="button" :aria-current="folder.id === currentId ? 'location' : undefined" @click="browse(folder.id, true)">{{ folder.name }}</button>
          </div>
        </div>
        <div class="library-actions">
          <button v-if="canManageFolders && (!currentFolder || currentFolder.depth < leafDepth)" type="button" class="secondary erp-add"
            @click="openDialog({ kind: 'create', parent: currentFolder ?? null })">{{ currentFolder ? '新建子目录' : '新建一级目录' }}</button>
          <CreativeActionMenu v-if="canManageFolders && currentFolder" :key="currentFolder.id" label="目录操作" :actions="folderActions"
            @select="openDialog({ kind: $event, folder: currentFolder })" />
          <button type="button" class="primary" :disabled="!hasLeaf" @click="openDialog({ kind: 'import' })">导入图片</button>
        </div>
      </div>

      <div v-if="folderError" class="library-feedback" role="alert">{{ folderError }} <button type="button" class="secondary" @click="loadFolders">重试</button></div>
      <p v-else-if="foldersLoading && !folders.length" class="library-empty" role="status">正在加载目录…</p>
      <template v-else-if="galleryFolder">
        <ul v-if="leafFolders.length" class="library-folders leaf-folder-tabs" role="list" :aria-label="leafDirectoryName">
          <li v-for="folder in leafFolders" :key="folder.id">
            <button type="button" :aria-pressed="folder.id === galleryFolder.id" @click="selectFolder(folder.id)">
              {{ folder.name }}
            </button>
          </li>
        </ul>
        <div class="gallery-toolbar">
          <label v-if="!galleryLoading && !galleryError && images.length" class="material-checkbox image-selection">
            <input type="checkbox" aria-label="全选本页图片" :checked="allSelected"
              :indeterminate="selected.size > 0 && !allSelected" @change="selectPage" /> 全选
          </label>
          <span v-if="!galleryLoading && !galleryError">{{ creatorId === null ? `共 ${total} 张图片` : `筛选结果 ${total} 张` }}</span>
          <template v-if="selected.size">
            <span>已选 {{ selected.size }} 张</span>
            <button v-if="isCreativeMaterials" type="button" class="primary compact" @click="emit('createAi', selectedImages, galleryFolder.id)">AI 创作</button>
            <template v-if="canManageSelection">
              <button type="button" class="secondary compact" @click="openImageAction('move-images', selectedImages)">批量移动</button>
              <button type="button" class="secondary compact" @click="openImageAction('copy-images', selectedImages)">批量复制</button>
              <button type="button" class="secondary compact danger" @click="openDialog({ kind: 'delete-images', ids: [...selected] })">批量删除</button>
            </template>
          </template>
          <div class="gallery-controls">
            <label>创建人
              <select v-model="creatorId" :disabled="galleryLoading">
                <option :value="null">全部</option>
                <option v-for="creator in creators" :key="creator.id" :value="creator.id">{{ creator.name }}</option>
              </select>
            </label>
            <CreativeActionMenu v-if="canManageFolders && currentFolder?.depth === leafParentDepth" :key="galleryFolder.id"
              :label="`${leafDirectoryName}操作`" :actions="subfolderActions"
              @select="openDialog({ kind: $event, folder: galleryFolder })" />
          </div>
        </div>
        <p v-if="notice" class="library-notice" role="status">{{ notice }}</p>
        <div v-if="galleryError" class="library-feedback" role="alert">{{ galleryError }} <button type="button" class="secondary" @click="loadGallery">重试</button></div>
        <p v-else-if="galleryLoading" class="library-empty" role="status">正在加载图片…</p>
        <p v-else-if="!images.length" class="library-empty">{{ creatorId === null ? '当前目录暂无图片。' : '当前创建人暂无图片。' }}</p>
        <ul v-else class="gallery-grid" role="list" :aria-label="`${label}图片`">
          <li v-for="image in images" :key="image.id" class="gallery-card" :class="{ 'image-selected': selected.has(image.id) }">
            <button type="button" class="card-select" :aria-label="`选择 ${image.name}`" :aria-pressed="selected.has(image.id)"
              @click="toggleImageSelection(image.id)">
              <span class="card-image">
                <img :src="imageUrl(image.image_url)" alt="" loading="lazy" decoding="async" />
              </span>
              <span class="card-info">
                <strong :title="image.name">{{ image.name }}</strong>
                <small :title="image.created_by_name || undefined">{{ image.created_by_name || '历史记录缺失' }}</small>
              </span>
            </button>
            <button type="button" class="card-preview" title="查看大图" :aria-label="`查看 ${image.name} 大图`"
              @click="emit('preview', image.image_url, image.name)">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
                stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M8 4H4v4m12-4h4v4M4 16v4h4m8 0h4v-4" />
              </svg>
            </button>
          </li>
        </ul>
        <CreativeResourcePagination :page-size="pageSize" :page-sizes="galleryPageSizes" :total="total" :page="page" :page-count="pageCount"
          :busy="galleryLoading || !!galleryError" aria-label="图片分页" @change-page="page = $event" @update:page-size="changePageSize" />
      </template>
      <template v-else>
        <p v-if="!hasLeaf" class="library-notice">{{ canManageFolders ? `请创建到${leafDirectoryName}，即可导入图片。` : `还没有${leafDirectoryName}，请联系创作管理人员创建。` }}</p>
        <ul v-if="children.length" class="library-folders">
          <li v-for="folder in children" :key="folder.id">
            <button type="button" @click="browse(folder.id)">
              <span class="folder-icon" aria-hidden="true"></span>
              <span>{{ folder.name }}</span><span aria-hidden="true">›</span>
            </button>
          </li>
        </ul>
        <p v-else class="library-empty">{{ currentFolder ? '当前目录暂无子目录。' : '暂无目录。' }}</p>
      </template>
    </div>
  </section>

  <Teleport to="body">
    <div v-if="dialog" class="modal-backdrop" @click.self="closeDialog">
      <form v-dialog-focus="{ close: closeDialog, busy }" class="modal-card library-dialog" role="dialog" aria-modal="true" aria-labelledby="creative-library-dialog-title" @submit.prevent="dialog.kind === 'import' ? importFiles() : saveAction()">
        <h2 v-if="dialog.kind === 'import' && showingImportResults" id="creative-library-dialog-title" ref="importResultHeading" tabindex="-1">导入结果</h2>
        <h2 v-else-if="dialog.kind === 'copy-images' && showingCopyResults" id="creative-library-dialog-title" ref="importResultHeading" tabindex="-1">复制结果</h2>
        <h2 v-else id="creative-library-dialog-title">{{ dialogTitles[dialog.kind] }}</h2>
        <template v-if="dialog.kind === 'create' || dialog.kind === 'rename'">
          <p v-if="dialog.kind === 'create' && dialog.parent">上级目录 {{ folderPath(foldersById, dialog.parent.id).map(folder => folder.name).join(' / ') }}</p>
          <label>目录名称<input v-model="name" required maxlength="100" :disabled="busy" /></label>
        </template>
        <template v-if="dialog.kind === 'move-folder' || dialog.kind === 'move-images'">
          <p v-if="dialog.kind === 'move-folder'">为「{{ dialog.folder.name }}」选择新的上级目录。</p>
          <p v-if="dialog.kind === 'move-images'">为选中的 {{ dialog.images.length }} 张图片选择目标目录。</p>
          <CreativeFolderPicker v-model="dialogPath" :folders="pickerFolders" :depth="pickerDepth" :disabled="busy" />
        </template>
        <template v-if="dialog.kind === 'copy-images'">
          <p>已选择 {{ dialog.images.length }} 张图片</p>
          <CreativeFolderMultiPicker v-if="!showingCopyResults" v-model="destinationIds" :folders="folders" :current-id="dialog.sourceId"
            :exclude-id="dialog.sourceId" :leaf-depth="leafDepth" :disabled="busy" />
          <p v-if="checkingCopy" class="move-check-feedback" role="status">正在检查目标目录中的重复图片…</p>
          <p v-else-if="copyCheckFailed && !showingCopyResults" class="move-check-feedback" role="status">部分目录暂未完成查重，复制时会自动跳过重复图片。</p>
          <ul v-if="destinationIds.length" class="library-transfers" aria-label="复制目录及结果">
            <li v-for="id in destinationIds" :key="id">
              <div class="transfer-file-name"><strong>{{ folderLabel(id) }}</strong><small v-if="copyResults[id]?.error">{{ copyResults[id].error }}</small></div>
              <span v-if="copyResults[id]?.error" class="transfer-error">失败</span>
              <span v-else-if="copyResults[id]">已复制 {{ copyResults[id].created }} 张 · 已存在 {{ copyResults[id].duplicate }} 张</span>
              <span v-else-if="busy">正在复制…</span>
              <span v-else-if="copyChecks[id]">可复制 {{ copyChecks[id].available }} 张 · 已存在 {{ copyChecks[id].duplicate }} 张</span>
              <span v-else>{{ checkingCopy ? '待检查' : '待复制' }}</span>
            </li>
          </ul>
        </template>
        <template v-if="dialog.kind === 'move-images'">
          <p v-if="checkingMove" class="move-check-feedback" role="status">正在检查目标目录中的重复图片…</p>
          <div v-else-if="moveCheckError" class="library-feedback move-check-feedback" role="alert">
            {{ moveCheckError }} <button type="button" class="secondary compact" :disabled="busy" @click="moveCheckVersion++">重试检查</button>
          </div>
          <ul class="library-transfers" aria-label="待移动图片">
            <li v-for="{ image, status } in moveRows" :key="image.id">
              <div class="transfer-file">
                <button type="button" class="transfer-thumbnail" :disabled="busy" :aria-label="`查看 ${image.name} 大图`"
                  @click="emit('preview', image.image_url, image.name)">
                  <img :src="imageUrl(image.image_url)" alt="" width="40" height="40" loading="lazy" decoding="async" />
                </button>
                <div class="transfer-file-name"><strong>{{ image.name }}</strong></div>
              </div>
              <span :class="{ 'transfer-created': status === 'movable', 'transfer-duplicate': status === 'duplicate' }">
                {{ status ? moveLabels[status] : '待检查' }}
              </span>
            </li>
          </ul>
        </template>
        <template v-if="dialog.kind === 'import'">
          <CreativeFolderMultiPicker v-if="!showingImportResults" v-model="destinationIds" :folders="folders" :current-id="galleryFolderId ?? currentId" :leaf-depth="leafDepth" :disabled="busy" />
          <p v-else-if="destinationIds.length === 1">目标目录 {{ folderLabel(destinationIds[0]) }}</p>
          <label v-if="!showingImportResults" class="library-file-field">选择图片 <small>JPG、PNG、WebP，单张最大 3 MB</small>
            <input type="file" accept="image/jpeg,image/png,image/webp" multiple :disabled="busy || readingFiles" @change="addFiles" />
          </label>
          <p v-if="checkingImport" class="library-notice" role="status">正在检查重复图片…</p>
          <p v-else-if="duplicateCheckFailed && !showingImportResults" class="library-notice" role="status">暂时无法确认目录内的重复图片，导入时会再次检查。</p>
          <ul v-if="transfers.length" class="library-transfers" aria-label="待导入图片及结果">
            <li v-for="item in transfers" :key="item.id">
              <div class="transfer-file">
                <button v-if="item.preview" type="button" class="transfer-thumbnail" :disabled="busy" :aria-label="`查看 ${item.label} 大图`"
                  @click="item.preview && emit('preview', item.preview, item.label)">
                  <img :src="item.preview" alt="" width="40" height="40" loading="lazy" decoding="async" @error="releasePreview(item)" />
                </button>
                <span v-else class="transfer-thumbnail" aria-hidden="true"></span>
                <div class="transfer-file-name">
                  <strong>{{ item.label }}</strong><small v-if="item.error">{{ item.error }}</small>
                  <details v-if="item.sha256 && destinationIds.length > 1">
                    <summary>目录明细</summary>
                    <small v-for="id in destinationIds" :key="id">{{ folderLabel(id) }} · {{ item.destinations[id]
                      ? transferLabels[item.destinations[id].outcome] : existsInFolder(item, id) ? transferLabels.duplicate : '待导入' }}</small>
                  </details>
                </div>
              </div>
              <span :class="importRowLabel(item) === transferLabels.duplicate ? 'transfer-duplicate' : `transfer-${item.outcome}`" role="status">{{ importRowLabel(item) }}</span>
              <button v-if="retryableImports.includes(item)" type="button" class="secondary compact" :disabled="busy || checkingImport" :aria-label="`重试 ${item.label}`" @click="importFiles([item])">重试</button>
              <button v-if="!showingImportResults && (item.outcome === 'pending' || item.outcome === 'error')" type="button" class="secondary compact" :disabled="busy" :aria-label="`移除 ${item.label}`" @click="removeTransfer(item)">移除</button>
            </li>
          </ul>
        </template>
        <p v-if="dialog.kind === 'delete-folder'">确认删除目录「{{ dialog.folder.name }}」？仅空目录可删除。</p>
        <p v-if="dialog.kind === 'delete-images'">确认从{{ label }}移除选中的 {{ dialog.ids.length }} 张图片？</p>
        <p v-if="dialogError" class="library-feedback" role="alert">{{ dialogError }}</p>
        <footer class="library-dialog-footer">
          <div v-if="dialog.kind === 'import' && showingImportResults" class="import-counts" role="status">
            <span>成功 <strong>{{ successfulImportCount }}</strong> {{ destinationIds.length > 1 ? '项' : '张' }}</span>
            <span>已存在 <strong>{{ existingImportCount }}</strong> {{ destinationIds.length > 1 ? '项' : '张' }}</span>
            <span>失败 <strong>{{ failedImportCount }}</strong> {{ destinationIds.length > 1 ? '项' : '张' }}</span>
          </div>
          <div v-else-if="dialog.kind === 'import' && destinations.length && !checkingImport" class="import-counts" role="status">
            <span>可导入 <strong>{{ plannedImportCount }}</strong> {{ destinationIds.length > 1 ? '项' : '张' }}</span>
            <span>已存在 <strong>{{ existingImportCount }}</strong> {{ destinationIds.length > 1 ? '项' : '张' }}</span>
            <small v-if="destinationIds.length > 1">每张图片在每个目录计 1 项</small>
          </div>
          <div v-else-if="dialog.kind === 'move-images' && hasMoveCheck" class="import-counts" role="status">
            <span>可移动 <strong>{{ movableImages.length }}</strong> 张</span>
            <span>已重复 <strong>{{ duplicateMoveCount }}</strong> 张</span>
            <span v-if="alreadyInTargetCount">已在目标目录 <strong>{{ alreadyInTargetCount }}</strong> 张</span>
          </div>
          <div class="modal-actions">
            <template v-if="dialog.kind === 'copy-images' && showingCopyResults">
              <button type="button" :class="failedCopyTargets.length ? 'secondary' : 'primary'" :disabled="busy" @click="closeDialog">完成</button>
              <button v-if="failedCopyTargets.length || busy" type="button" class="primary import-submit" :disabled="busy" @click="copyFiles">
                {{ busy ? '复制中…' : '重试失败目录' }}
              </button>
            </template>
            <template v-else-if="dialog.kind === 'import' && showingImportResults">
              <button type="button" :class="retryableImports.length || busy ? 'secondary' : 'primary'" :disabled="busy" @click="closeDialog">完成</button>
              <button v-if="retryableImports.length || busy" type="button" class="primary import-submit" :disabled="busy || checkingImport"
                @click="importFiles(retryableImports)">{{ busy ? '重试中…' : '重试失败项' }}</button>
            </template>
            <template v-else>
              <button type="button" class="secondary" :disabled="busy" @click="closeDialog">取消</button>
              <button v-if="dialog.kind === 'import'" type="submit" class="primary import-submit" :disabled="busy || checkingImport || !pendingImports.length">{{ busy ? '导入中…' : '开始导入' }}</button>
              <button v-else-if="dialog.kind === 'copy-images'" type="submit" class="primary import-submit"
                :disabled="busy || checkingCopy || !pendingCopyTargets.length">{{ busy ? '复制中…' : '确认复制' }}</button>
              <button v-else-if="dialog.kind === 'move-images'" type="submit" class="primary import-submit"
                :disabled="busy || !hasMoveCheck || !movableImages.length">{{ busy ? '移动中…' : '确认移动' }}</button>
              <button v-else type="submit" class="primary" :disabled="busy
                || ((dialog.kind === 'create' || dialog.kind === 'rename') && !name.trim())
                || (dialog.kind === 'move-folder' && (!hasTarget || targetId === dialog.folder.parent_id))">{{ busy ? '处理中…' : '确认' }}</button>
            </template>
          </div>
        </footer>
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.creative-library { display:grid; grid-template-columns:minmax(175px,210px) minmax(0,1fr); gap:18px; min-width:0; }
.library-sidebar,.library-content { min-width:0; background:#fff; border:1px solid var(--erp-border); border-radius:12px; }
.library-sidebar { align-self:start; padding:14px 10px; }
.sidebar-heading { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:0 4px 10px; }
.compact { padding:5px 9px; font-size:12px; }
.tree-root,.tree-folder,.branch-toggle,.library-path button { border:0; background:transparent; color:var(--erp-text-secondary); cursor:pointer; text-align:left; }
.tree-root,.tree-folder { display:flex; align-items:baseline; justify-content:space-between; gap:6px; width:100%; min-width:0; padding:8px; border-radius:6px; }
.tree-name { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.tree-count { flex:none; color:var(--erp-muted); font-size:12px; font-weight:400; font-variant-numeric:tabular-nums; }
.tree-root:hover,.tree-folder:hover,.library-path button:hover { background:var(--erp-surface-subtle); }
.tree-root[aria-current],.tree-folder[aria-current],.tree-folder-context { background:var(--erp-surface-subtle); color:var(--erp-text); font-weight:700; }
.tree-folder-leaf[aria-current] { background:var(--erp-primary-soft); color:var(--erp-primary-hover); }
.folder-tree,.library-folders,.gallery-grid,.library-transfers { list-style:none; padding:0; margin:0; }
.folder-tree { max-height:calc(65vh + 36px); overflow:auto; }
.folder-tree li { display:flex; align-items:center; gap:2px; }
.folder-tree-root { position:sticky; top:0; z-index:1; background:var(--erp-surface); }
.branch-toggle,.branch-spacer { flex:0 0 22px; padding:5px; text-align:center; }
.library-content { min-height:260px; padding:16px; }
.library-toolbar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; padding-bottom:14px; border-bottom:1px solid var(--erp-border); }
.library-path,.library-actions,.gallery-toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:7px; min-width:0; }
.library-actions > button,.library-actions > :deep(.action-menu > .action-trigger) {
  display:inline-flex; align-items:center; justify-content:center; min-width:112px; min-height:40px;
  padding:0 12px; border-radius:10px; font-size:14px; font-weight:700; line-height:20px; white-space:nowrap;
}
.path-step { display:flex; align-items:center; gap:4px; min-width:0; max-width:100%; }
.library-path button { min-width:0; max-width:100%; padding:6px; border-radius:6px; overflow-wrap:anywhere; }
.library-path button[aria-current] { color:var(--erp-text); font-weight:700; }
.library-path span,.gallery-toolbar,.library-notice { color:var(--erp-muted); font-size:13px; }
.library-folders { display:grid; grid-template-columns:repeat(auto-fill,minmax(min(100%,175px),1fr)); gap:10px; margin-top:14px; }
.library-folders button { display:flex; align-items:center; gap:9px; width:100%; min-height:49px; padding:10px; text-align:left; border:1px solid var(--erp-border); border-radius:9px; background:#fff; color:var(--erp-text); cursor:pointer; }
.library-folders button:hover { background:var(--erp-surface-subtle); border-color:var(--erp-control-border); }
.library-folders button span:nth-child(2) { flex:1; overflow-wrap:anywhere; }
.leaf-folder-tabs { display:flex; flex-wrap:wrap; gap:8px; padding-bottom:14px; border-bottom:1px solid var(--erp-border); }
.leaf-folder-tabs li { min-width:0; max-width:100%; }
.leaf-folder-tabs button { display:block; min-height:36px; padding:7px 12px; overflow-wrap:anywhere; }
.leaf-folder-tabs button[aria-pressed='true'] { border-color:var(--erp-primary); background:var(--erp-primary-soft); color:var(--erp-primary-hover); font-weight:700; }
.folder-icon { position:relative; flex:0 0 20px; height:14px; margin-top:4px; border:1.5px solid var(--erp-primary); border-radius:3px; }
.folder-icon::before { content:''; position:absolute; top:-5px; left:-1.5px; width:9px; height:4px; border:1.5px solid var(--erp-primary); border-bottom:0; border-radius:3px 3px 0 0; }
.gallery-toolbar { gap:12px; margin:14px 0 10px; }
.gallery-controls { display:flex; flex-wrap:wrap; align-items:center; justify-content:flex-end; gap:8px; margin-inline-start:auto; }
.gallery-controls label { display:flex; align-items:center; gap:6px; min-width:0; white-space:nowrap; }
.gallery-controls select { width:auto; min-width:0; max-width:170px; min-height:40px; margin:0; padding:0 8px; font-size:13px; }
.library-empty { margin:20px 0; padding:20px 12px; text-align:center; color:var(--erp-muted); background:var(--erp-surface-subtle); border-radius:9px; }
.library-feedback,.danger,.transfer-error { color:var(--erp-danger,#ae262d); }
.image-selection { justify-content:flex-start; gap:6px; }
.gallery-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(min(100%,88px),1fr)); gap:8px; }
.gallery-card { position:relative; min-width:0; border:1px solid var(--erp-border); border-radius:10px; background:var(--erp-surface); }
.gallery-card:hover { border-color:var(--erp-primary-border); }
.gallery-card.image-selected { border-color:var(--erp-primary); background:var(--erp-primary-soft); }
.card-select {
  display:flex; flex-direction:column; width:100%; height:100%; padding:0; border:0; border-radius:9px;
  background:transparent; color:inherit; text-align:start; cursor:pointer;
}
.card-image { display:block; width:100%; aspect-ratio:1; border-radius:9px 9px 0 0; overflow:hidden; background:var(--erp-surface-subtle); }
.card-image img { display:block; width:100%; height:100%; object-fit:contain; }
.card-preview {
  position:absolute; inset:6px 6px auto auto; display:grid; place-items:center; width:28px; height:28px; padding:0;
  border:1px solid var(--erp-control-border); border-radius:6px; background:var(--erp-surface); color:var(--erp-text-secondary); cursor:zoom-in;
}
.card-preview:hover { background:var(--erp-primary-soft); color:var(--erp-primary-hover); }
.card-info { display:grid; gap:2px; width:100%; padding:6px 8px; font-size:13px; }
.card-info > strong,.card-info > small { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.card-info > small { color:var(--erp-muted); font-size:12px; }
.card-preview:focus-visible,.leaf-folder-tabs button:focus-visible,.card-select:focus-visible {
  outline:2px solid var(--erp-primary); outline-offset:2px;
}
.library-dialog { width:min(640px,calc(100vw - 24px)); max-height:calc(100dvh - 24px); overflow:auto; }
.library-file-field { margin-top:16px; }
.library-dialog .move-check-feedback { margin:10px 0 0; }
.library-file-field small,.library-transfers small { display:block; margin-top:4px; color:var(--erp-muted); font-weight:400; }
.library-transfers { margin-top:12px; max-height:220px; overflow:auto; }
.library-transfers li { display:flex; flex-wrap:wrap; align-items:center; gap:8px; padding:8px 0; border-bottom:1px solid var(--erp-border); font-size:13px; }
.transfer-file { display:flex; flex:1 1 130px; align-items:center; gap:8px; min-width:0; }
.transfer-thumbnail { flex:0 0 40px; height:40px; overflow:hidden; border-radius:6px; background:var(--erp-surface-subtle); }
button.transfer-thumbnail { padding:0; }
button.transfer-thumbnail:enabled { cursor:zoom-in; }
button.transfer-thumbnail:focus-visible { outline:2px solid var(--erp-primary); outline-offset:2px; }
.transfer-thumbnail img { display:block; width:100%; height:100%; object-fit:contain; }
.transfer-file-name { min-width:0; overflow-wrap:anywhere; }
.transfer-created { color:#207244; }
.transfer-duplicate { color:#795500; }
.library-dialog-footer { display:flex; flex-wrap:wrap; align-items:center; justify-content:flex-end; gap:10px 16px; margin-top:25px; }
.library-dialog-footer .modal-actions { margin:0; }
.import-submit:disabled { cursor:not-allowed; opacity:.55; box-shadow:none; }
.import-counts { display:flex; flex-wrap:wrap; gap:4px 12px; margin-inline-end:auto; color:var(--erp-text-secondary); font-size:13px; }
.import-counts strong { color:var(--erp-text); }
.import-counts small { flex-basis:100%; color:var(--erp-muted); }
.transfer-file-name summary { margin-top:4px; color:var(--erp-muted); cursor:pointer; }
@media (max-width:780px) {
  .creative-library { grid-template-columns:minmax(0,1fr); }
  .library-sidebar { display:none; }
  .library-content { padding:12px; }
  .library-toolbar { align-items:flex-start; gap:7px; }
  .library-path { gap:3px; }
  .library-path button { min-height:32px; padding:4px; font-size:13px; }
}
</style>
