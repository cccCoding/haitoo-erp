<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import axios, { type AxiosInstance } from 'axios'
import CreativeFolderPicker from './CreativeFolderPicker.vue'
import CreativeResourcePagination from './CreativeResourcePagination.vue'
import type { CreativeFolder } from './creative-materials'
import type { CreativeTask } from './creative-tasks'
import { dialogFocus as vDialogFocus } from './dialog-focus'

const props = defineProps<{ api: AxiosInstance; token: string; canCreate: boolean }>()
const emit = defineEmits<{ unauthorized: []; notice: [message: string]; openFolder: [folderId: number] }>()
const tasks = ref<CreativeTask[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const claimantId = ref<number | null>(null)
const status = ref<CreativeTask['status'] | ''>('')
const claimants = ref<{ id: number; name: string }[]>([])
const hasFilters = computed(() => claimantId.value !== null || status.value !== '')
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))
const loading = ref(false)
const listError = ref('')
const claimError = ref('')
const claimingId = ref<number | null>(null)

const creating = ref(false)
const loadingFolders = ref(false)
const saving = ref(false)
const folders = ref<CreativeFolder[]>([])
const folderPath = ref<number[]>([])
const taskName = ref('')
const targetCount = ref<number | string>('')
const formError = ref('')
const validTarget = computed(() => typeof targetCount.value === 'number' && Number.isInteger(targetCount.value)
  && targetCount.value >= 1 && targetCount.value <= 2_147_483_647)
const canSaveTask = computed(() => !saving.value && !loadingFolders.value && folderPath.value.length === 3
  && taskName.value.trim().length > 0 && validTarget.value)
const statusLabels = { unclaimed: '待认领', in_progress: '进行中', completed: '已完成' }

let session = new AbortController()
function config() {
  return { headers: { Authorization: `Bearer ${props.token}` }, signal: session.signal, timeout: 30000 }
}
function message(error: unknown, fallback: string) {
  if (axios.isAxiosError(error)) {
    if (error.response?.status === 401) emit('unauthorized')
    if (typeof error.response?.data?.detail === 'string') return error.response.data.detail
  }
  return fallback
}

async function loadTasks(nextPage = page.value) {
  const request = config()
  loading.value = true
  listError.value = ''
  try {
    const { data } = await props.api.get<{
      items: CreativeTask[]; total: number; page: number; claimants: { id: number; name: string }[]
    }>('/creative-tasks', {
      ...request, params: {
        page: nextPage, page_size: pageSize.value, claimant_id: claimantId.value ?? undefined,
        status: status.value || undefined,
      },
    })
    if (request.signal.aborted) return
    tasks.value = data.items
    total.value = data.total
    page.value = data.page
    claimants.value = data.claimants ?? []
  } catch (error) {
    if (!request.signal.aborted) listError.value = message(error, '加载创作任务失败，请重试')
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}

async function openCreate() {
  if (!props.canCreate || creating.value) return
  creating.value = true
  folderPath.value = []
  taskName.value = ''
  targetCount.value = ''
  await loadFolders()
}

async function loadFolders() {
  const request = config()
  loadingFolders.value = true
  formError.value = ''
  folders.value = []
  try {
    const { data } = await props.api.get<{ items: CreativeFolder[] }>('/creative-materials/folders', request)
    if (!request.signal.aborted) folders.value = data.items
  } catch (error) {
    if (!request.signal.aborted) formError.value = message(error, '加载目录失败，请重试')
  } finally {
    if (!request.signal.aborted) loadingFolders.value = false
  }
}

function closeCreate() {
  if (!saving.value && !loadingFolders.value) creating.value = false
}

async function saveTask() {
  if (!canSaveTask.value) return
  const request = config()
  saving.value = true
  formError.value = ''
  try {
    await props.api.post('/creative-tasks', {
      folder_id: folderPath.value[2], name: taskName.value.trim(), target_count: targetCount.value,
    }, request)
    if (request.signal.aborted) return
    creating.value = false
    claimError.value = ''
    emit('notice', '创作任务已创建')
    await loadTasks(1)
  } catch (error) {
    if (!request.signal.aborted) formError.value = message(error, '创建任务失败，请重试')
  } finally {
    if (!request.signal.aborted) saving.value = false
  }
}

async function claimTask(id: number) {
  if (claimingId.value !== null) return
  const request = config()
  claimingId.value = id
  claimError.value = ''
  try {
    const { data } = await props.api.post<CreativeTask>(`/creative-tasks/${id}/claim`, null, request)
    if (request.signal.aborted) return
    tasks.value = tasks.value.map(task => task.id === id ? data : task)
    emit('notice', '创作任务已认领')
    await loadTasks()
  } catch (error) {
    if (request.signal.aborted) return
    claimError.value = message(error, '认领任务失败，请重试')
    if (axios.isAxiosError(error) && error.response?.status === 409) await loadTasks()
  } finally {
    if (!request.signal.aborted) claimingId.value = null
  }
}

watch([pageSize, claimantId, status], () => { if (props.token && !loading.value) void loadTasks(1) })
watch(() => props.token, value => {
  session.abort()
  session = new AbortController()
  tasks.value = []
  claimants.value = []
  claimantId.value = null
  status.value = ''
  total.value = 0
  page.value = 1
  creating.value = loading.value = loadingFolders.value = saving.value = false
  claimError.value = listError.value = ''
  claimingId.value = null
  if (value) void loadTasks()
}, { immediate: true })
onUnmounted(() => session.abort())
</script>

<template>
  <section aria-label="创作任务">
    <div class="creative-resource-filters creative-task-toolbar">
      <label>认领人
        <select v-model="claimantId" :disabled="loading || claimingId !== null">
          <option :value="null">全部认领人</option>
          <option v-for="claimant in claimants" :key="claimant.id" :value="claimant.id">{{ claimant.name }}</option>
        </select>
      </label>
      <label>状态
        <select v-model="status" :disabled="loading || claimingId !== null">
          <option value="">全部状态</option>
          <option v-for="(label, value) in statusLabels" :key="value" :value="value">{{ label }}</option>
        </select>
      </label>
      <button v-if="canCreate" type="button" class="primary erp-add" :disabled="loading || claimingId !== null" @click="openCreate">创建任务</button>
    </div>
    <p v-if="claimError" class="error" role="alert">{{ claimError }}</p>
    <p v-if="listError" class="error" role="alert">{{ listError }} <button type="button" class="secondary compact" @click="loadTasks()">重试</button></p>
    <p v-if="loading" role="status">正在加载创作任务…</p>
    <div class="creative-resource-table-wrap" role="region" aria-label="创作任务列表" tabindex="0" :aria-busy="loading">
      <table class="creative-resource-table creative-task-table">
        <thead><tr><th>编号</th><th>任务名称</th><th>素材目录</th><th>已采用／目标</th><th>状态</th><th>创建人</th><th>认领人</th><th>创建时间</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="task in tasks" :key="task.id">
            <td>#{{ task.id }}</td>
            <td>{{ task.name }}</td>
            <td>{{ task.folder_path }}</td>
            <td>{{ task.adopted_count }} / {{ task.target_count }} 张</td>
            <td><span class="chip" :class="{ 'chip-success': task.status === 'completed', 'chip-accent': task.status === 'in_progress' }">{{ statusLabels[task.status] }}</span></td>
            <td>{{ task.created_by_name }}</td>
            <td>{{ task.claimed_by_name || '—' }}</td>
            <td class="resource-time-cell">{{ new Date(task.created_at).toLocaleString() }}</td>
            <td>
              <button v-if="task.status === 'unclaimed'" type="button" class="secondary compact"
                :disabled="loading || claimingId !== null" :aria-label="`认领任务 ${task.id}`" @click="claimTask(task.id)">{{ claimingId === task.id ? '认领中…' : '认领' }}</button>
              <button v-else-if="task.can_continue && task.folder_id !== null" type="button" class="secondary compact"
                :aria-label="`去完成任务 ${task.id}`" @click="emit('openFolder', task.folder_id)">去完成</button>
              <span v-else>—</span>
            </td>
          </tr>
          <tr v-if="!tasks.length && !loading && !listError"><td colspan="9" class="empty">{{ hasFilters ? '没有符合筛选条件的创作任务。' : '暂无创作任务。' }}</td></tr>
        </tbody>
      </table>
    </div>
    <CreativeResourcePagination v-if="total" v-model:page-size="pageSize" :page="page" :page-count="pageCount"
      :total="total" :busy="loading || claimingId !== null" @change-page="loadTasks" />
  </section>

  <Teleport to="body">
    <div v-if="creating" class="modal-backdrop" @click.self="closeCreate">
      <form v-dialog-focus="{ close: closeCreate, busy: saving || loadingFolders }" class="modal-card creative-task-dialog"
        role="dialog" aria-modal="true" aria-labelledby="creative-task-create-title" @submit.prevent="saveTask">
        <h2 id="creative-task-create-title">创建任务</h2>
        <CreativeFolderPicker v-model="folderPath" :folders="folders" :depth="3" :disabled="saving || loadingFolders" />
        <label>任务名称<input v-model="taskName" type="text" maxlength="100" required :disabled="saving" /></label>
        <label>目标 SKU 图张数<input v-model.number="targetCount" type="number" min="1" max="2147483647" step="1" required :disabled="saving" /></label>
        <p v-if="loadingFolders" role="status">正在加载目录…</p>
        <p v-if="formError" class="error" role="alert">{{ formError }} <button v-if="!folders.length" type="button" class="secondary compact" @click="loadFolders">重试</button></p>
        <div class="modal-actions">
          <button type="button" class="secondary" :disabled="saving || loadingFolders" @click="closeCreate">取消</button>
          <button type="submit" class="primary" :disabled="!canSaveTask">{{ saving ? '创建中…' : '创建' }}</button>
        </div>
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.creative-task-toolbar { margin:0 0 14px; }
.creative-task-toolbar > button { margin-left:auto; }
.creative-task-table { min-width:1040px; }
.creative-task-table th:nth-last-child(3) { width:110px; }
.creative-task-table th:nth-last-child(2) { width:165px; }
.creative-task-table th:last-child { width:100px; }
.creative-task-dialog { width:min(580px,calc(100vw - 32px)); max-height:calc(100vh - 32px); overflow:auto; }
.creative-task-dialog p { margin:12px 0 0; }
</style>
