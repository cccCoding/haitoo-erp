<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import type { AxiosInstance } from 'axios'
import TitlePagination from './TitlePagination.vue'
import { dialogFocus as vDialogFocus } from './dialog-focus'
import type { PersonalTitleDialogMode } from './supply-catalog'
import { SUPPLY_TITLE_MAXIMUM } from './supply-title-rules'
import { titleMarket, type TitleSite } from './title-markets'

type Title = { id: number; title: string; owned?: boolean; version: string }
type InputRow = { row: number; title: string }
type ReportRow = InputRow & { status: 'valid' | 'duplicate' | 'invalid' | 'added'; reason: string | null }

const props = defineProps<{
  api: AxiosInstance; headers: Record<string, string>; template: { id: number; name: string };
  shared?: boolean; pick?: boolean; site: TitleSite; mode: PersonalTitleDialogMode; failure: (error: unknown) => string;
}>()
const emit = defineEmits<{ close: []; changed: [] }>()
const base = `/supply/templates/${props.template.id}`
const path = computed(() => `${base}/${props.shared || props.pick ? 'template-titles' : 'my-titles'}`)
const library = computed(() => props.shared || props.pick ? '模板标题库' : '个人标题')
const search = ref(''), applied = ref('')
const hideOwned = ref(!!props.pick)
const selection = ref(new Map<number,string>())
const libraryStats = ref({ template_count: 0, personal_count: 0, personal_limit: 0, overlap: 0, version: 0 })
const remaining = computed(() => Math.max(0, libraryStats.value.personal_limit - libraryStats.value.personal_count))
const allNew = computed(() => libraryStats.value.template_count - libraryStats.value.overlap)
const capacity = ref<{ used: number; limit: number; remaining: number } | null>(null)
const selectable = computed(() => titles.value.filter(t => !props.pick || !t.owned))
const pageSelected = computed(() => selectable.value.length > 0 && selectable.value.every(t => selection.value.has(t.id)))
const partiallySelected = computed(() => !pageSelected.value && selectable.value.some(t => selection.value.has(t.id)))
function toggleSelected(items: Title[], checked: boolean) {
  error.value = ''
  for (const item of items) {
    if (checked) selection.value.set(item.id, item.version)
    else selection.value.delete(item.id)
  }
}
const selectingAll = ref(false)
async function selectAllTitles() {
  if (busy.value || loading.value) return
  if (total.value === titles.value.length) {
    toggleSelected(selectable.value, true)
    return
  }
  selectingAll.value = true
  await act(async () => {
    // 全部分页读取成功再更新勾选，仅保留 ID 和版本。
    const matches = new Map<number, string>()
    const size = 500
    for (let current = 1; ; current++) {
      const { data } = await props.api.get(path.value, {
        ...config.value, params: { ...config.value.params, search: applied.value || undefined,
          hide_owned: true, page: current, page_size: size },
      })
      if (data.version !== libraryStats.value.version || data.overlap !== libraryStats.value.overlap) {
        await loadTitles()
        error.value = '标题库已更新，请重新选择。'
        return
      }
      for (const item of data.items) {
        if (!item.owned) matches.set(item.id, item.version)
      }
      if (current * size >= data.total) break
    }
    if (!matches.size) {
      notice.value = '搜索结果中的标题已全部存在于个人库。'
      return
    }
    const next = applied.value ? new Map(selection.value) : new Map<number, string>()
    for (const [id, version] of matches) next.set(id, version)
    selection.value = next
  })
  selectingAll.value = false
  if (error.value || notice.value) listBody.value?.scrollTo({ top: 0 })
}

async function copyTitles() {
  if (!selection.value.size || selection.value.size > remaining.value) return
  await act(async () => {
    const payload = { selected: Array.from(selection.value, ([id, version]) => ({ id, version })) }
    const { data } = await props.api.post(`${base}/my-titles/import-template-titles`, payload, config.value)
    selection.value.clear()
    notice.value = `已导入 ${data.added} 条，跳过重复 ${data.duplicate} 条，已变更或删除 ${data.invalid} 条`
    emit('changed')
    await loadTitles()
  })
  listBody.value?.scrollTo({ top: 0 })
}
const market = computed(() => titleMarket(props.site))
const modeLabel = { list: '查看标题', manual: '手动添加', import: 'Excel 导入' }
const titles = ref<Title[]>([])
const pageSizes = [20, 50, 100, 200, 500]
const page = ref(1), total = ref(0), pageSize = ref(pageSizes[0])
const listBody = ref<HTMLElement | null>(null)
const loading = ref(true), busy = ref(false), error = ref(''), notice = ref('')
const manualText = ref(''), file = ref<File | null>(null), fileVersion = ref(0)
const submissionCompleted = ref(false)
const manualInput = ref<HTMLTextAreaElement | null>(null)
const finishButton = ref<HTMLButtonElement | null>(null)
const report = ref<ReportRow[]>([]), reportPage = ref(1), reportSize = 30
const previewReady = ref(false)
const validRows = computed(() => report.value.filter(row => row.status === 'valid'))
const reportPages = computed(() => Math.ceil(report.value.length / reportSize))
const reportItems = computed(() => report.value.slice((reportPage.value - 1) * reportSize, reportPage.value * reportSize))
const editing = ref<number | null>(null), editedTitle = ref('')
const editTitleText = computed(() => editedTitle.value.replace(/[\r\n]+/g, ' ').trim())
const editTitleLength = computed(() => Array.from(editTitleText.value).length)
const config = computed(() => ({ headers: props.headers, params: { site: props.site } }))
const statusLabel = { valid: '可添加', duplicate: '重复', invalid: '格式错误', added: '已添加' }
let listRequest = 0

async function loadTitles() {
  const request = ++listRequest
  loading.value = true
  try {
    const { data } = await props.api.get(path.value, {
      ...config.value, params: { ...config.value.params, page: page.value, page_size: pageSize.value,
        search: applied.value || undefined, hide_owned: hideOwned.value || undefined },
    })
    if (request !== listRequest) return
    total.value = data.total
    if (props.pick) libraryStats.value = data
    for (const item of data.items) {
      if ((props.pick && item.owned) || selection.value.get(item.id) !== item.version) {
        selection.value.delete(item.id)
      }
    }
    const lastPage = Math.max(1, Math.ceil(total.value / pageSize.value))
    if (page.value > lastPage) {
      page.value = lastPage
      await loadTitles()
    } else {
      titles.value = data.items
    }
  } catch (e) {
    if (request === listRequest) error.value = props.failure(e)
  } finally {
    if (request === listRequest) loading.value = false
  }
}

function showReport(rows: ReportRow[]) {
  report.value = rows
  reportPage.value = 1
}

onMounted(async () => {
  if (props.mode === 'list') return loadTitles()
  try {
    const { data } = await props.api.get(`${base}/title-availability`, config.value)
    const used = props.shared ? data.template_count : data.personal_count
    const limit = props.shared ? data.template_limit : data.personal_limit
    capacity.value ??= { used, limit, remaining: Math.max(0, limit - used) }
  } catch (e) { error.value = props.failure(e) }
})

async function act(work: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try { await work() }
  catch (e) { error.value = props.failure(e) }
  finally { busy.value = false }
}

function setPage(value: number) {
  editing.value = null
  error.value = ''
  notice.value = ''
  page.value = value
  listBody.value?.scrollTo({ top: 0 })
  void loadTitles()
}

function setPageSize(value: number) {
  pageSize.value = value
  setPage(1)
}

function selectFile(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0] || null
  previewReady.value = false
  error.value = ''
  notice.value = ''
  showReport([])
}

async function downloadTemplate() {
  await act(async () => {
    const { data } = await props.api.get(`${path.value}/import-template`, { headers: props.headers, responseType: 'blob' })
    const url = URL.createObjectURL(data)
    const link = document.createElement('a')
    link.href = url
    link.download = 'supply-personal-titles.xlsx'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 0)
  })
}

async function previewImport() {
  if (!file.value) return
  const body = new FormData()
  body.append('file', file.value)
  await act(async () => {
    const { data } = await props.api.post(`${path.value}/import-preview`, body, config.value)
    capacity.value = data.capacity
    showReport(data.rows)
    previewReady.value = true
  })
}

async function addRows(rows: InputRow[]) {
  if (!rows.length) { error.value = '请填写至少一条标题'; return }
  if (rows.length > 10000) { error.value = '单次最多添加 10,000 条标题'; return }
  await act(async () => {
    const { data } = await props.api.post(path.value, { rows }, config.value)
    const results = (data.rows as ReportRow[]).map(row => row.status === 'valid' ? { ...row, status: 'added' as const } : row)
    if (props.mode === 'import') {
      const byRow = new Map(results.map(row => [row.row, row]))
      showReport(report.value.map(row => byRow.get(row.row) || row))
      previewReady.value = false
      file.value = null
      fileVersion.value++
    } else {
      showReport(results)
      if (data.added) {
        const pending = new Set(results.filter(row => row.status !== 'added').map(row => row.row))
        manualText.value = rows.filter(row => pending.has(row.row)).map(row => row.title).join('\n')
      }
    }
    if (capacity.value) {
      capacity.value.used += data.added
      capacity.value.remaining = Math.max(0, capacity.value.limit - capacity.value.used)
    }
    submissionCompleted.value = props.mode === 'import' || data.added > 0
    notice.value = `已添加 ${data.added} 条标题`
    if (data.added) emit('changed')
  })
  if (submissionCompleted.value) void nextTick(() => finishButton.value?.focus())
}

function addManual() {
  void addRows(manualText.value.split(/\r?\n/).map((title, index) => ({ title: title.trim(), row: index + 1 }))
    .filter(row => row.title))
}

function reviseManualTitles() {
  submissionCompleted.value = false
  void nextTick(() => manualInput.value?.focus())
}

function edit(row: Title) {
  editing.value = row.id
  editedTitle.value = row.title
  error.value = ''
  notice.value = ''
}

function submitEditOnEnter(event: KeyboardEvent) {
  if (event.isComposing) return
  event.preventDefault()
  const textarea = event.currentTarget as HTMLTextAreaElement
  textarea.form?.requestSubmit()
}

async function saveEdit(row: Title) {
  await act(async () => {
    const { data } = await props.api.patch(`${path.value}/${row.id}`, { title: editTitleText.value }, config.value)
    titles.value = titles.value.map(item => item.id === row.id ? data : item)
    selection.value.delete(row.id)
    editing.value = null
    notice.value = '标题已保存'
    emit('changed')
  })
}

function applySearch() {
  const term = search.value.trim()
  if (!props.pick && term !== applied.value) selection.value.clear()
  applied.value = term
  setPage(1)
}

const pendingDelete = ref<{ id: number; version: string }[] | null>(null)

function requestDelete(row?: Title) {
  if (props.pick || busy.value || loading.value || editing.value !== null) return
  pendingDelete.value = row ? [{ id: row.id, version: row.version }]
    : Array.from(selection.value, ([id, version]) => ({ id, version }))
}

function cancelDelete() {
  if (!busy.value) pendingDelete.value = null
}

async function confirmDelete() {
  const selected = pendingDelete.value
  if (!selected?.length) return
  await act(async () => {
    try {
      const { data } = await props.api.post(`${path.value}/batch-delete`, { selected }, config.value)
      for (const item of selected) selection.value.delete(item.id)
      emit('changed')
      await loadTitles()
      notice.value = `已删除 ${data.deleted} 条标题`
    } catch (e: any) {
      if (e.response?.status === 409) {
        selection.value.clear()
        await loadTitles()
      }
      throw e
    } finally {
      pendingDelete.value = null
      listBody.value?.scrollTo({ top: 0 })
    }
  })
}
</script>


<template>
  <div class="modal-backdrop personal-titles-backdrop" @click.self="!busy && emit('close')">
    <section v-dialog-focus="{ close: () => emit('close'), busy }" class="modal-card personal-titles"
      role="dialog" aria-modal="true" aria-labelledby="supply-personal-title-heading">
      <header class="title-dialog-header">
        <div>
          <h2 id="supply-personal-title-heading">{{template.name}} · {{pick ? '从模板库导入' : library + ' · ' + modeLabel[mode]}}</h2>
          <p>{{market.siteName}}<span aria-hidden="true"> · </span>{{market.languageName}}</p>
        </div>
        <button type="button" class="title-close" :disabled="busy" aria-label="关闭标题窗口" @click="emit('close')">×</button>
      </header>

      <form v-if="mode==='list'" class="library-options" @submit.prevent="applySearch">
        <input type="search" v-model="search" aria-label="搜索标题" placeholder="搜索标题关键词" :disabled="busy" />
        <button class="secondary" :disabled="busy">搜索</button>
        <template v-if="!pick">
          <span>已选 {{selection.size}} 条</span>
          <button type="button" class="secondary" :disabled="busy || !selection.size" @click="selection.clear()">清空已选</button>
          <button type="button" class="delete-titles" :disabled="busy || loading || !selection.size || editing !== null"
            @click="requestDelete()">批量删除</button>
        </template>
        <div v-if="pick" class="pick-stats">
          <span>模板库 <b>{{libraryStats.template_count}}</b> 条</span>
          <span>个人库已有 <b>{{libraryStats.overlap}}</b> 条</span>
          <span>未导入 <b>{{allNew}}</b> 条</span>
          <span>个人库剩余额度 <b>{{remaining}}</b> 条</span>
        </div>
        <small v-if="pick && allNew > remaining" class="title-feedback-error">未导入标题数超过个人库剩余额度，请按需勾选或使用整库同步。</small>
      </form>
      <div ref="listBody" class="title-dialog-body">
        <p v-if="error" class="title-feedback title-feedback-error" role="alert">{{error}}</p>
        <p v-if="notice" class="title-feedback title-feedback-success" role="status">{{notice}}</p>

        <p v-if="mode!=='list' && capacity && !submissionCompleted" class="title-help">
          {{library}}已用 {{capacity.used}} / {{capacity.limit}} 条，去重后还可添加 {{capacity.remaining}} 条。
        </p>
        <p v-if="previewReady && capacity && validRows.length > capacity.remaining" class="title-feedback title-feedback-error" role="alert">
          有效标题超出剩余额度 {{validRows.length - capacity.remaining}} 条，请减少后重新上传。
        </p>
        <template v-if="mode==='list'">
          <div v-if="loading" class="title-empty" role="status">正在加载标题…</div>
          <div v-else-if="!titles.length && !error" class="title-empty">
            <strong>{{pick || applied ? '没有符合条件的标题' : '还没有标题'}}</strong>
            <p v-if="!pick && !applied">可在模板列表的操作列添加标题。</p>
          </div>
          <div v-else-if="titles.length" class="title-table" :class="{ 'pick-table': pick }">
            <table :aria-label="library + '列表'">
              <thead><tr>
                <th class="title-select" scope="col">
                  <input type="checkbox" aria-label="全选本页" title="全选本页" :checked="pageSelected"
                    :indeterminate="partiallySelected" :disabled="busy || editing !== null || !selectable.length" @change="toggleSelected(selectable,!pageSelected)" />
                </th>
                <th scope="col">商品标题</th>
                <th v-if="pick" scope="col" class="import-status">状态</th>
                <th v-else scope="col">操作</th>
              </tr></thead>
              <tbody>
                <tr v-for="row in titles" :key="row.id" :class="{ owned: pick && row.owned, selected: pick && selection.has(row.id) }">
                  <td v-if="editing===row.id" colspan="3">
                    <form class="title-edit" @submit.prevent="saveEdit(row)">
                      <div class="title-edit-field">
                        <textarea v-model="editedTitle" class="title-textarea" aria-label="商品标题"
                          aria-describedby="personal-title-character-count" :disabled="busy" rows="3" required
                          @keydown.enter="submitEditOnEnter"></textarea>
                        <small id="personal-title-character-count" class="title-character-count"
                          :class="{ 'title-character-count-over': editTitleLength > SUPPLY_TITLE_MAXIMUM }">
                          {{editTitleLength}} / {{SUPPLY_TITLE_MAXIMUM}} 字符
                        </small>
                      </div>
                      <div class="title-actions">
                        <button class="secondary" type="button" :disabled="busy" @click="editing=null;error=''">取消</button>
                        <button class="primary" type="submit" :disabled="busy">保存</button>
                      </div>
                    </form>
                  </td>
                  <template v-else>
                    <td class="title-select">
                      <input type="checkbox" :aria-label="'选择标题 ' + row.title" :checked="selection.has(row.id)"
                        :disabled="busy || (pick && row.owned)" @change="toggleSelected([row],!selection.has(row.id))" />
                    </td>
                    <td class="title-list-text">{{row.title}}</td>
                    <td v-if="pick" class="import-status">
                      <span :class="row.owned ? 'owned-badge' : 'available-badge'">{{row.owned ? '已有' : '可导入'}}</span>
                    </td>
                    <td v-else><div class="title-row-actions">
                      <button class="title-action-link" type="button" :disabled="busy" @click="edit(row)">编辑</button>
                      <button class="title-action-link title-delete" type="button" :disabled="busy || editing !== null" @click="requestDelete(row)">删除</button>
                    </div></td>
                  </template>
                </tr>
              </tbody>
            </table>
          </div>
        </template>

        <template v-else-if="mode==='manual'">
          <form v-if="!submissionCompleted" class="title-entry" @submit.prevent="addManual">
            <label>商品标题
              <textarea ref="manualInput" v-model="manualText" class="title-textarea" :disabled="busy" rows="5"
                required placeholder="一行一个标题"></textarea>
            </label>
            <p class="title-help">每条 25–230 个字符。请使用{{market.languageName}}，并核对商品描述是否属实。</p>
            <div class="title-form-actions"><button class="primary" :disabled="busy || !manualText.trim()">添加标题</button></div>
          </form>
        </template>

        <div v-else-if="!submissionCompleted" class="title-entry">
          <div class="title-import-file">
            <label>Excel 文件
              <input :key="fileVersion" type="file" accept=".xlsx" :disabled="busy" @change="selectFile" />
            </label>
            <button class="secondary" type="button" :disabled="busy" @click="downloadTemplate">下载模板</button>
          </div>
          <p class="title-help">在「商品标题」列填写{{market.languageName}}标题，一行一条。支持 .xlsx 文件。</p>
          <div class="title-form-actions">
            <button v-if="previewReady" class="primary" type="button" :disabled="busy || !validRows.length || (!!capacity && validRows.length > capacity.remaining)"
              @click="addRows(validRows.map(({row,title})=>({row,title})))">添加 {{validRows.length}} 条有效标题</button>
            <button v-else class="primary" type="button" :disabled="busy || !file" @click="previewImport">预览导入</button>
          </div>
        </div>

        <div v-if="report.length" class="title-report">
          <div class="title-table">
            <table aria-label="标题添加结果">
              <thead><tr><th scope="col">行号</th><th scope="col">商品标题</th><th scope="col">结果</th></tr></thead>
              <tbody><tr v-for="row in reportItems" :key="row.row">
                <td>{{row.row}}</td><td class="title-list-text">{{row.title || '—'}}</td>
                <td><span :class="['title-result', row.status]">{{statusLabel[row.status]}}</span>
                  <small v-if="row.reason && row.reason!=='标题重复'">{{row.reason}}</small>
                </td>
              </tr></tbody>
            </table>
          </div>
          <div v-if="reportPages>1" class="title-pages">
            <button class="secondary" type="button" :disabled="reportPage===1" @click="reportPage--">上一页</button>
            <span>{{reportPage}} / {{reportPages}}</span>
            <button class="secondary" type="button" :disabled="reportPage>=reportPages" @click="reportPage++">下一页</button>
          </div>
        </div>
      </div>
      <TitlePagination v-if="mode==='list'" class="title-list-pagination" :label="library"
        :page="page" :page-size="pageSize" :sizes="pageSizes" :total="total" :disabled="busy || loading"
        @page="setPage" @page-size="setPageSize" />
      <footer v-if="pick" class="title-complete-actions">
        <small v-if="selection.size > remaining" role="alert" class="title-feedback-error">请少选 {{selection.size - remaining}} 条</small>
        <button class="select-all" :disabled="busy || loading || !allNew || !total || (titles.length === total && !selectable.length)"
          :title="applied ? '选中所有页符合搜索条件的未导入标题' : '选中所有页的未导入标题'" @click="selectAllTitles">
          {{selectingAll ? '选择中…' : '选中全部'}}
        </button>
        <button class="clear-picked" :disabled="busy || !selection.size" @click="selection.clear()">清空已选</button>
        <button type="button" class="toggle-owned" :disabled="busy || loading" @click="hideOwned = !hideOwned; setPage(1)">
          {{hideOwned ? '显示已有' : '隐藏已有'}}
        </button>
        <button class="primary" :disabled="busy || loading || !selection.size || selection.size > remaining" @click="copyTitles()">导入选中（{{selection.size}}）</button>
      </footer>
      <footer v-if="submissionCompleted" class="title-complete-actions">
        <button v-if="mode==='manual' && manualText" class="secondary" type="button" :disabled="busy" @click="reviseManualTitles">修改未添加的标题</button>
        <button ref="finishButton" class="primary" type="button" :disabled="busy" @click="emit('close')">完成</button>
      </footer>
    </section>
    <div v-if="pendingDelete" class="modal-backdrop" @click.self="cancelDelete">
      <section v-dialog-focus="{ close: cancelDelete, busy }" class="modal-card title-delete-confirm"
        role="alertdialog" aria-modal="true" aria-labelledby="delete-heading" aria-describedby="delete-details">
        <h2 id="delete-heading">确认删除 {{pendingDelete.length}} 条标题？</h2>
        <div id="delete-details">
          <strong>{{market.siteName}} · {{template.name}} · {{library}}</strong>
          <p>{{shared ? '所有开启同步的用户将不再从模板库使用这些标题，已导入的个人副本会保留。' : '仅删除你的个人标题，模板标题库不受影响。'}}此操作无法撤销。</p>
        </div>
        <footer class="title-actions">
          <button class="secondary" :disabled="busy" @click="cancelDelete">取消</button>
          <button class="delete-titles" :disabled="busy" @click="confirmDelete">{{busy ? '删除中…' : '确认删除'}}</button>
        </footer>
      </section>
    </div>
  </div>
</template>

<style scoped>
.title-table .title-select{width:36px;padding-right:0}
.library-options,.title-delete-confirm{font-size:14px}
.title-delete-confirm{width:min(440px,calc(100vw - 32px));padding:24px;overflow-wrap:anywhere}
.title-delete-confirm h2{margin:0 0 16px;font-size:19px}
.title-delete-confirm p{color:var(--erp-muted);line-height:1.65;margin:8px 0 22px}
.title-delete-confirm .title-actions{justify-content:flex-end}
button.delete-titles{background:#b42318;color:white;border:1px solid transparent;border-radius:8px;padding:8px 14px}
button.delete-titles:hover:not(:disabled){background:#912018}
button.delete-titles:disabled{opacity:.45;cursor:not-allowed}
.library-options{display:flex;flex-wrap:wrap;align-items:center;gap:10px;padding:12px 24px 0}
.library-options input[type=search]{flex:1;min-width:130px;height:42px;margin:0;padding:0 12px;border:1px solid var(--erp-control-border);border-radius:10px;font:inherit;color:var(--erp-text)}
.library-options input[type=search]:focus{border-color:var(--erp-primary);outline:2px solid var(--erp-primary-soft)}
.library-options small{width:100%;color:var(--erp-muted)}
.personal-titles label:has(input[type=checkbox]){display:inline-flex;gap:6px;align-items:center;white-space:nowrap;margin:0}
.personal-titles input[type=checkbox]{width:16px;height:16px;margin:0}
.pick-stats{display:flex;flex-wrap:wrap;gap:6px 20px;width:100%;color:var(--erp-muted);font-size:13px}
.pick-stats b{color:var(--erp-text);font-variant-numeric:tabular-nums}
.pick-table tr.owned{color:var(--erp-muted);background:var(--erp-surface-subtle)}
.pick-table tr.selected{background:var(--erp-primary-soft)}
.pick-table input[type=checkbox]{vertical-align:middle;accent-color:var(--erp-primary);cursor:pointer}
.pick-table input:disabled{cursor:not-allowed}
.pick-table .import-status{width:84px;text-align:center;white-space:nowrap}
.import-status span{display:inline-block;min-width:50px;border-radius:5px;padding:2px 6px;font-size:12px}
.owned-badge{color:var(--erp-muted);background:#e9edf3}
.available-badge{color:#166534;background:#dcfce7}
.title-complete-actions button:disabled{opacity:.5;cursor:not-allowed}
.title-complete-actions :is(.select-all,.clear-picked,.toggle-owned){color:var(--erp-primary)}
.title-complete-actions .toggle-owned{margin-right:auto}
.personal-titles-backdrop{background:rgba(20,32,53,.36)}
.personal-titles{width:min(740px,calc(100vw - 32px));max-height:90dvh;padding:0;display:flex;flex-direction:column;overflow:hidden;border:1px solid var(--erp-border);border-radius:16px;box-shadow:0 20px 64px #0f1f3a30}
.title-dialog-header{display:flex;flex:none;align-items:flex-start;justify-content:space-between;gap:16px;padding:20px 24px 16px;border-bottom:1px solid var(--erp-border)}
.title-dialog-header h2{margin:0;font-size:21px;line-height:1.4;overflow-wrap:anywhere}
.title-dialog-header p{margin:5px 0 0;color:var(--erp-muted);font-size:13px}
.title-close{flex:none;display:grid;place-items:center;width:36px;height:36px;padding:0;border-radius:9px;background:var(--erp-surface-subtle);color:var(--erp-muted);font-size:23px;line-height:1}
.title-close:hover:not(:disabled){background:var(--erp-primary-soft);color:var(--erp-primary)}
.title-dialog-body{padding:20px 24px 24px;overflow:auto;min-height:0}
.personal-titles .title-list-pagination,.title-complete-actions{flex:none;border-top:1px solid var(--erp-border);padding:12px 24px;font-size:13px}
.title-complete-actions{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:8px}
.title-actions,.title-edit,.title-pages,.title-import-file,.title-form-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
:is(.title-dialog-body,.title-complete-actions) button:is(.primary,.secondary){min-height:34px;padding:6px 12px;white-space:nowrap;font-size:13px}
.title-empty{display:grid;justify-items:center;align-content:center;gap:4px;min-height:152px;padding:16px;text-align:center;background:var(--erp-surface-subtle);border:1px solid var(--erp-border);border-radius:10px;color:var(--erp-muted);font-size:13px}
.title-empty strong{color:var(--erp-ink, #17243a);font-size:15px}
.title-empty p{margin:0}
.title-table{border:1px solid var(--erp-border);border-radius:10px;overflow:hidden}
.title-table table{width:100%;border-collapse:collapse;text-align:left;font-size:13px;line-height:1.55}
.title-table th,.title-table td{padding:10px 14px}
.title-table th{background:var(--erp-surface-subtle);color:var(--erp-muted);white-space:nowrap;font-weight:600}
.title-table td{border-top:1px solid var(--erp-border)}
.title-list-text{white-space:pre-wrap;overflow-wrap:anywhere}
.title-table:not(.pick-table) :is(th,td):last-child:not([colspan]){width:112px}
.title-row-actions{display:flex;align-items:center;gap:3px;justify-content:flex-start}
.title-action-link{padding:4px 7px;font-size:13px;color:var(--erp-primary);white-space:nowrap}
.title-action-link:hover:not(:disabled){background:var(--erp-primary-soft)}
.title-action-link.title-delete{color:#b42318}
.title-action-link.title-delete:hover:not(:disabled){background:#fef2f2}
.title-edit{gap:12px}
.title-edit-field{flex:1;min-width:140px;background:var(--erp-surface,#fff)}
.title-pages,.title-form-actions{justify-content:flex-end;margin-top:14px}
.title-pages{color:var(--erp-muted);font-size:13px;font-variant-numeric:tabular-nums}
.title-entry{border:1px solid var(--erp-border);border-radius:10px;padding:16px;background:var(--erp-surface-subtle)}
.title-entry label{display:grid;gap:7px;margin:0;font-size:13px;font-weight:600}
.title-textarea,.title-entry input{box-sizing:border-box;width:100%;margin:0;background:var(--erp-surface,#fff);font-size:14px}
.title-textarea,.title-edit-field{padding:9px 11px;border:1px solid var(--erp-control-border);border-radius:10px}
.title-textarea{color:var(--erp-text);font-family:inherit;line-height:1.5;overflow-wrap:anywhere}
.title-textarea:focus-visible,.title-edit-field:focus-within{outline:2px solid var(--erp-primary);outline-offset:2px}
.title-edit-field .title-textarea{display:block;padding:0;border:0;border-radius:0;resize:none;overflow-y:auto;outline:none}
.title-character-count{display:block;margin-top:5px;text-align:right;color:var(--erp-muted);font-size:12px;font-variant-numeric:tabular-nums}
.title-character-count-over{color:#b42318}
.title-entry .title-textarea{min-height:112px;resize:vertical}
.title-import-file{align-items:flex-end;gap:10px}
.title-import-file label{flex:1;min-width:0}
.title-import-file input{min-width:0}
.title-import-file input::file-selector-button{margin-right:10px;padding:4px 8px;border:0;border-radius:6px;background:var(--erp-primary-soft);color:var(--erp-primary);font:inherit;font-size:13px;cursor:pointer}
.title-help,.title-report small{margin:8px 0 0;color:var(--erp-muted);font-size:12px;font-weight:400;line-height:1.55}
.title-feedback{margin:0 0 14px;padding:9px 12px;border-radius:8px;font-size:13px;line-height:1.5;overflow-wrap:anywhere}
.title-feedback-error{background:#fef2f2;color:#991b1b}
.title-feedback-success{background:#f0fdf4;color:#166534}
.title-report{margin-top:16px}
.title-report th:first-child{width:54px}
.title-report .title-table :is(th,td):last-child{width:172px}
.title-report td{vertical-align:top}
.title-report small{display:block;margin-top:4px}
.title-result{display:inline-block;border-radius:5px;padding:2px 6px;white-space:nowrap;font-size:12px}
.title-result.valid,.title-result.added{color:#166534;background:#ecfdf3}
.title-result.duplicate{color:#854d0e;background:#fef9e7}
.title-result.invalid{color:#991b1b;background:#fef2f2}
@media(max-width:560px){
  .library-options{padding:12px 16px 0}
  .title-dialog-header,.title-dialog-body{padding:16px}
  .personal-titles .title-list-pagination,.title-complete-actions{padding:10px 16px}
  .title-dialog-header h2{font-size:18px}
  .title-entry{padding:12px}
  .title-table th,.title-table td{padding:8px}
  .title-table:not(.pick-table) :is(th,td):last-child:not([colspan]){width:88px}
  .title-report .title-table :is(th,td):last-child{width:108px}
  .title-action-link{padding:4px 5px}
}
</style>
