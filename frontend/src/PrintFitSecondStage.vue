<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import axios, { type AxiosInstance } from 'axios'
import CreativeResourceOptions from './CreativeResourceOptions.vue'
import CreativeFolderPicker from './CreativeFolderPicker.vue'
import CreativeResourcePagination from './CreativeResourcePagination.vue'
import { dialogFocus as vDialogFocus } from './dialog-focus'
import {
  folderPath, printFitReferenceLibraries, secondStagePromptLimit, type CreativeFolder, type CreativeMaterialImage, type CreativePromptPreset,
  type PrintFitLibrary, type PrintFitSelection,
} from './creative-materials'

const props = defineProps<{
  api: AxiosInstance
  token: string
  disabled: boolean
  promptError: string
  templateId: number | null
  templateName: string
  presets: CreativePromptPreset[]
  userId: number
  presetsLoading: boolean
  presetsLoadError: boolean
  imageUrl: (path: string) => string
}>()
const selection = defineModel<PrintFitSelection>('selection', { required: true })
const prompt = defineModel<string>('prompt', { required: true })
const emit = defineEmits<{ unauthorized: []; presetSaved: [CreativePromptPreset]; retryPresets: [] }>()

const options = ref<HTMLElement | null>(null)
const expanded = ref(false)
const promptField = ref<HTMLTextAreaElement | null>(null)
const library = ref<PrintFitLibrary | null>(null)
const rows = computed(() => printFitReferenceLibraries.map(item => ({ ...item, image: selection.value[item.library] })))
const libraryLabel = computed(() => rows.value.find(item => item.library === library.value)?.label ?? '')
const referenceCount = computed(() => rows.value.filter(item => item.image).length)
const folders = ref<CreativeFolder[]>([])
const path = ref<number[]>([])
const folderId = computed(() => path.value[1] ?? null)
const images = ref<CreativeMaterialImage[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(24)
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))
const foldersLoading = ref(false), imagesLoading = ref(false)
const foldersError = ref(''), imagesError = ref('')
const foldersRetry = ref(0), imagesRetry = ref(0)
const preview = ref<CreativeMaterialImage | null>(null)
const pendingPreset = ref<CreativePromptPreset | null>(null)
const presetDraftContent = ref<string | null>(null)
const presetName = ref(''), presetSaveError = ref(''), presetSaving = ref(false)
let presetSaveController: AbortController | null = null
const canSavePreset = computed(() => !!props.templateId && !!prompt.value.trim() && referenceCount.value > 0 && !props.disabled)

async function focusPrompt() {
  expanded.value = true
  await nextTick()
  promptField.value?.focus()
}

defineExpose({ focusPrompt })

function message(error: unknown, fallback: string) {
  if (!axios.isAxiosError(error)) return fallback
  if (error.response?.status === 401) emit('unauthorized')
  const detail = error.response?.data?.detail
  return typeof detail === 'string' ? detail : fallback
}

function selectPreset(event: Event) {
  const select = event.target as HTMLSelectElement
  const preset = props.presets.find(item => item.id === Number(select.value))
  select.value = ''
  if (!preset) return
  if (prompt.value.trim() && prompt.value !== preset.content) {
    pendingPreset.value = preset
    return
  }
  void applyPreset(preset)
}

function closePresetReplacement() {
  pendingPreset.value = null
}

async function applyPreset(preset: CreativePromptPreset) {
  closePresetReplacement()
  prompt.value = preset.content
  await nextTick()
  promptField.value?.focus()
}

function openPresetSave() {
  if (!canSavePreset.value) return
  presetName.value = ''
  presetSaveError.value = ''
  presetDraftContent.value = prompt.value.trim()
}

function closePresetSave() {
  if (!presetSaving.value) presetDraftContent.value = null
}

function resetPresetDialogs() {
  closePresetReplacement()
  presetSaveController?.abort()
  presetSaveController = null
  presetSaving.value = false
  presetDraftContent.value = null
}

watch([() => props.templateId, () => props.token], resetPresetDialogs, { flush: 'sync' })
onBeforeUnmount(() => presetSaveController?.abort())

async function savePreset() {
  const template_id = props.templateId, content = presetDraftContent.value
  if (presetSaving.value || !template_id || !content || props.disabled) return
  const name = presetName.value.trim()
  if (!name) {
    presetSaveError.value = '请填写预设名称'
    return
  }
  const controller = new AbortController()
  presetSaveController = controller
  presetSaving.value = true
  presetSaveError.value = ''
  try {
    const { data } = await props.api.post<CreativePromptPreset>('/user-template-prompts',
      { template_id, stage: 'second', name, content },
      { headers: { Authorization: `Bearer ${props.token}` }, signal: controller.signal })
    if (controller.signal.aborted) return
    presetDraftContent.value = null
    emit('presetSaved', data)
  } catch (error) {
    if (!controller.signal.aborted) presetSaveError.value = message(error, '保存二段提示词失败')
  } finally {
    if (!controller.signal.aborted) {
      presetSaving.value = false
      presetSaveController = null
    }
  }
}

function openPicker(value: PrintFitLibrary) {
  library.value = value
}

function closePicker() {
  library.value = null
}

function closePreview() {
  preview.value = null
}

async function focusPickerTrigger(value: PrintFitLibrary) {
  await nextTick()
  options.value?.querySelector<HTMLButtonElement>(`[data-reference-picker="${value}"]`)?.focus()
}

function clearReference(value: PrintFitLibrary) {
  const next = { ...selection.value }
  delete next[value]
  selection.value = next
  void focusPickerTrigger(value)
}

function selectImage(image: CreativeMaterialImage) {
  if (library.value === null || folderId.value === null) return
  const selectedLibrary = library.value
  selection.value = { ...selection.value, [selectedLibrary]: { ...image, folderId: folderId.value } }
  closePicker()
  void focusPickerTrigger(selectedLibrary)
}

watch([library, () => props.token, foldersRetry], async ([value, token], _, onCleanup) => {
  path.value = []
  folders.value = []
  foldersError.value = ''
  foldersLoading.value = value !== null
  if (!value) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const { data } = await props.api.get<{ items: CreativeFolder[] }>('/creative-materials/folders', {
      headers: { Authorization: `Bearer ${token}` }, params: { library: value }, signal: controller.signal,
    })
    if (controller.signal.aborted) return
    folders.value = data.items
    const selected = selection.value[value]
    if (selected) {
      path.value = folderPath(new Map(data.items.map(folder => [folder.id, folder])), selected.folderId).map(folder => folder.id)
    }
  } catch (error) {
    if (!controller.signal.aborted) foldersError.value = message(error, '加载目录失败')
  } finally {
    if (!controller.signal.aborted) foldersLoading.value = false
  }
})

watch([folderId, pageSize], () => { page.value = 1 }, { flush: 'sync' })
watch([library, () => props.token, folderId, page, pageSize, imagesRetry], async ([value, token, id, currentPage, size], _, onCleanup) => {
  images.value = []
  imagesError.value = ''
  imagesLoading.value = value !== null && id !== null
  if (!value || id === null) { total.value = 0; return }
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const { data } = await props.api.get<{ items: CreativeMaterialImage[]; total: number }>('/creative-materials/images', {
      headers: { Authorization: `Bearer ${token}` }, signal: controller.signal,
      params: { library: value, folder_id: id, page: currentPage, page_size: size },
    })
    if (controller.signal.aborted) return
    total.value = data.total
    if (currentPage > pageCount.value) {
      page.value = pageCount.value
      return
    }
    images.value = data.items
  } catch (error) {
    if (!controller.signal.aborted) imagesError.value = message(error, '加载图片失败')
  } finally {
    if (!controller.signal.aborted) imagesLoading.value = false
  }
})
</script>

<template>
  <section ref="options" class="print-fit-options" aria-labelledby="print-fit-options-title">
    <h3>
      <button type="button" class="print-fit-disclosure" :aria-expanded="expanded" aria-controls="print-fit-options-content"
        @click="expanded = !expanded">
        <span id="print-fit-options-title" class="print-fit-disclosure-title">二段生图 <small>（选填）</small></span>
        <span class="print-fit-chevron" aria-hidden="true"></span>
      </button>
    </h3>
    <div v-show="expanded" id="print-fit-options-content" class="print-fit-content" :class="{ 'has-references': referenceCount }">
      <div class="print-fit-references">
        <div v-for="item in rows" :key="item.library" class="print-fit-field">
          <span>{{ item.referenceLabel }}</span>
          <article v-if="item.image" class="print-fit-reference">
            <button type="button" class="print-fit-thumb" :aria-label="`预览 ${item.image.name}`" @click="preview=item.image">
              <img :src="imageUrl(item.image.image_url)" :alt="item.image.name" />
            </button>
            <div class="print-fit-reference-info">
              <span class="print-fit-file-name" :title="item.image.name">{{ item.image.name }}</span>
              <div class="print-fit-actions">
                <button type="button" :data-reference-picker="item.library" :aria-label="`更换${item.referenceLabel}`" :disabled="disabled"
                  @click="openPicker(item.library)">更换</button>
                <button type="button" :aria-label="`清除${item.referenceLabel}`" :disabled="disabled"
                  @click="clearReference(item.library)">清除</button>
              </div>
            </div>
          </article>
          <button v-else type="button" class="print-fit-reference print-fit-add" :data-reference-picker="item.library" :aria-label="`选择${item.referenceLabel}`"
            :disabled="disabled" @click="openPicker(item.library)">
            <span class="print-fit-add-icon" aria-hidden="true">+</span>
            <span class="print-fit-reference-info">选择图片</span>
          </button>
        </div>
      </div>
      <div v-if="referenceCount" class="print-fit-field print-fit-prompt">
        <label for="print-fit-second-prompt">第二段提示词 <b class="error" aria-hidden="true">*</b></label>
        <div class="creative-requirement-editor print-fit-prompt-editor" :class="{ 'has-error': promptError }">
          <textarea id="print-fit-second-prompt" ref="promptField" v-model="prompt" rows="5" :maxlength="secondStagePromptLimit" required :disabled="disabled" :aria-invalid="!!promptError"
            :aria-describedby="promptError ? 'print-fit-prompt-error' : undefined"
            placeholder="「商品图」指第一段生成的印花贴合图。请结合已选参考图描述想要的效果。&#10;例如：让人模参考图中的模特穿上商品图中的衣服，在背景参考图的场景中摆出姿势参考图中的动作，保持胸前印花清晰可见。"></textarea>
          <div class="creative-requirement-tools">
            <div class="print-fit-preset-controls">
              <select aria-label="选择二段提示词预设" :aria-describedby="!presets.length ? 'print-fit-preset-note' : undefined"
                :disabled="disabled || presetsLoading || !presets.length" @change="selectPreset">
                <option value="">选择预设</option>
                <CreativeResourceOptions :items="presets" :user-id="userId" label="二段提示词" />
              </select>
              <button type="button" class="secondary" :disabled="!canSavePreset" @click="openPresetSave">保存为预设</button>
            </div>
            <small v-if="!presets.length" id="print-fit-preset-note">{{ presetsLoading ? '正在加载预设…' : presetsLoadError ? '预设加载失败' : '暂无预设' }}</small>
            <button v-if="presetsLoadError" type="button" class="secondary" :disabled="disabled || presetsLoading" @click="emit('retryPresets')">重试加载</button>
          </div>
        </div>
        <small v-if="promptError" id="print-fit-prompt-error" class="error" role="alert">{{ promptError }}</small>
      </div>
    </div>
  </section>

  <Teleport to="body">
    <div v-if="pendingPreset" class="modal-backdrop" @click.self="closePresetReplacement">
      <section v-dialog-focus="{ close: closePresetReplacement }" class="modal-card creative-resource-dialog print-fit-replace-dialog"
        role="dialog" aria-modal="true" aria-labelledby="print-fit-replace-title" aria-describedby="print-fit-replace-description">
        <h2 id="print-fit-replace-title">替换二段提示词</h2>
        <p id="print-fit-replace-description">使用「{{ pendingPreset.name }}」替换当前的二段提示词？</p>
        <div class="modal-actions">
          <button type="button" class="ghost" @click="closePresetReplacement">取消</button>
          <button type="button" class="primary" @click="applyPreset(pendingPreset)">确认替换</button>
        </div>
      </section>
    </div>
    <div v-if="presetDraftContent !== null" class="modal-backdrop" @click.self="closePresetSave">
      <section v-dialog-focus="{ close: closePresetSave, busy: presetSaving }" class="modal-card creative-resource-dialog"
        role="dialog" aria-modal="true" aria-labelledby="print-fit-save-preset-title">
        <h2 id="print-fit-save-preset-title">保存二段提示词预设</h2>
        <form @submit.prevent="savePreset">
          <fieldset :disabled="presetSaving">
            <dl class="print-fit-preset-template">
              <dt>关联产品模板</dt>
              <dd>{{ templateName || `#${templateId}` }}</dd>
            </dl>
            <label>预设名称 <b>*</b><input v-model="presetName" required maxlength="80" placeholder="例如：街景自然光" @input="presetSaveError = ''" /></label>
            <p v-if="presetSaveError" class="error" role="alert">{{ presetSaveError }}</p>
            <div class="modal-actions">
              <button type="button" class="ghost" @click="closePresetSave">取消</button>
              <button type="submit" class="primary">{{ presetSaving ? '保存中…' : '保存' }}</button>
            </div>
          </fieldset>
        </form>
      </section>
    </div>
    <div v-if="library" class="modal-backdrop" @click.self="closePicker">
      <section v-dialog-focus="{ close: closePicker }" class="modal-card print-fit-picker" role="dialog"
        aria-modal="true" aria-labelledby="print-fit-picker-title">
        <button class="modal-close" type="button" aria-label="关闭" @click="closePicker">×</button>
        <h2 id="print-fit-picker-title">选择{{ libraryLabel }}图片</h2>
        <CreativeFolderPicker v-model="path" :folders="folders" :depth="2" :disabled="foldersLoading" />
        <p v-if="foldersLoading || imagesLoading" class="empty" role="status">{{ foldersLoading ? '正在加载目录…' : '正在加载图片…' }}</p>
        <p v-else-if="foldersError || imagesError" class="error" role="alert">
          {{ foldersError || imagesError }}
          <button type="button" class="secondary" @click="foldersError ? foldersRetry++ : imagesRetry++">重试</button>
        </p>
        <p v-else-if="!folders.some(folder => folder.depth === 2)" class="empty">{{ libraryLabel }}暂无可选目录。</p>
        <p v-else-if="folderId === null" class="empty">选择二级目录后查看图片。</p>
        <p v-else-if="!images.length" class="empty">此目录暂无图片。</p>
        <ul v-else class="print-fit-gallery">
          <li v-for="image in images" :key="image.id">
            <button type="button" class="print-fit-card-preview" :aria-label="`预览 ${image.name}`" @click="preview=image">
              <img :src="imageUrl(image.image_url)" :alt="image.name" loading="lazy" />
            </button>
            <span :title="image.name">{{ image.name }}</span>
            <button type="button" class="secondary" :disabled="selection[library]?.id === image.id"
              :aria-label="`选择 ${image.name}`" @click="selectImage(image)">{{ selection[library]?.id === image.id ? '已选择' : '使用' }}</button>
          </li>
        </ul>
        <CreativeResourcePagination v-if="folderId !== null && total" v-model:page-size="pageSize" class="print-fit-pagination" :page-sizes="[24, 48, 96]"
          :page="page" :page-count="pageCount" :total="total" :busy="imagesLoading" @change-page="page=$event" />
      </section>
    </div>
    <div v-if="preview" class="image-preview-backdrop" @click.self="closePreview">
      <section v-dialog-focus="{ close: closePreview }" class="image-preview-modal" role="dialog" aria-modal="true" :aria-label="preview.name">
        <button type="button" class="modal-close" aria-label="关闭预览" @click="closePreview">×</button>
        <img :src="imageUrl(preview.image_url)" :alt="preview.name" />
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.print-fit-options {
  --print-fit-card-height:198px;
  min-width:0;
  border:1px solid var(--erp-border);
  border-radius:10px;
  container:print-fit / inline-size;
}
.print-fit-options h3 { margin:0; font-size:15px; }
.print-fit-disclosure {
  display:flex;
  align-items:center;
  width:100%;
  min-height:46px;
  gap:8px 12px;
  padding:8px 12px;
  border-radius:9px;
  background:var(--erp-surface-subtle);
  color:var(--erp-text);
  font:inherit;
  text-align:left;
}
.print-fit-disclosure:hover { background:var(--erp-fill); }
.print-fit-disclosure:focus-visible { outline-offset:-2px; }
.print-fit-disclosure[aria-expanded="true"] { border-radius:9px 9px 0 0; }
.print-fit-disclosure-title { flex:none; }
.print-fit-disclosure-title small,.print-fit-disclosure-summary { color:var(--erp-muted); font-size:12px; font-weight:400; }
.print-fit-disclosure-summary { margin-left:auto; text-align:right; }
.print-fit-chevron {
  flex:none;
  width:7px;
  height:7px;
  margin:0 2px 3px;
  border-right:1.5px solid var(--erp-muted);
  border-bottom:1.5px solid var(--erp-muted);
  transform:rotate(45deg);
}
.print-fit-disclosure[aria-expanded="true"] .print-fit-chevron { transform:rotate(225deg); margin-bottom:0; }
.print-fit-content { padding:10px; border-top:1px solid var(--erp-border); }
.print-fit-content,.print-fit-references { min-width:0; display:grid; gap:8px; }
.print-fit-reference {
  min-width:0;
  display:grid;
  grid-template-columns:minmax(0,1fr);
  align-content:start;
  gap:6px;
  min-height:var(--print-fit-card-height);
  padding:8px;
  border:1px solid var(--erp-border);
  border-radius:10px;
  background:var(--erp-surface);
}
.print-fit-add { align-content:center; justify-items:center; text-align:center; font-weight:400; background:var(--erp-surface-subtle); }
.print-fit-add:hover:not(:disabled) { border-color:var(--erp-primary-border); background:var(--erp-primary-tint); }
.print-fit-add-icon {
  color:var(--erp-primary);
  font-size:22px;
  line-height:1;
}
.print-fit-thumb {
  width:100%;
  height:130px;
  padding:0;
  border-radius:7px;
  overflow:hidden;
  cursor:zoom-in;
  background:var(--erp-fill);
}
.print-fit-thumb img,.print-fit-card-preview img { display:block; width:100%; height:100%; object-fit:contain; }
.print-fit-reference-info { min-width:0; display:grid; gap:2px; color:var(--erp-muted); font-size:12px; line-height:1.5; }
.print-fit-file-name,.print-fit-gallery span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.print-fit-actions { display:flex; flex-wrap:wrap; gap:2px; margin-left:-4px; }
.print-fit-actions button { padding:2px 4px; min-height:24px; border-radius:4px; color:var(--erp-primary); font-size:12px; }
.print-fit-actions button + button { color:var(--erp-text-secondary); }
.print-fit-actions button:hover:not(:disabled) { background:var(--erp-primary-tint); }
.print-fit-field { min-width:0; display:grid; align-content:start; gap:4px; font-size:13px; font-weight:600; }
.print-fit-prompt { grid-template-columns:minmax(0,1fr); }
.print-fit-prompt-editor textarea {
  height:auto;
  min-height:128px;
  max-height:320px;
  font-weight:400;
  field-sizing:content;
}
.print-fit-prompt-editor textarea::placeholder { color:var(--erp-muted); }
.print-fit-prompt-editor.has-error { border-color:#d34453; }
.print-fit-prompt-editor.has-error:focus-within { box-shadow:0 0 0 3px rgb(211 68 83 / 15%); }
.print-fit-prompt small { font-size:12px; font-weight:400; }
.print-fit-preset-controls { display:flex; align-items:center; gap:8px; min-width:0; max-width:100%; }
.print-fit-preset-controls select { min-width:0; }
.print-fit-preset-controls button { flex:none; }
.print-fit-replace-dialog p { font-size:14px; overflow-wrap:anywhere; }
.print-fit-preset-template {
  display:grid;
  grid-template-columns:auto minmax(0,1fr);
  align-items:baseline;
  gap:8px 12px;
  margin:0;
  padding:10px 12px;
  border:1px solid var(--erp-border);
  border-radius:8px;
  background:var(--erp-surface-subtle);
  font-size:13px;
}
.print-fit-preset-template dt { color:var(--erp-text-secondary); }
.print-fit-preset-template dd { margin:0; color:var(--erp-text); font-weight:600; overflow-wrap:anywhere; }
@container print-fit (min-width:540px) {
  .print-fit-references { grid-template-columns:repeat(3,minmax(0,1fr)); }
}
@container print-fit (min-width:760px) {
  .print-fit-references { width:calc(66.667% + 5.33px); }
}
@container print-fit (min-width:1060px) {
  .print-fit-content.has-references { grid-template-columns:calc(41.51% + 2px) minmax(0,1fr); align-items:start; }
  .print-fit-content.has-references .print-fit-references { width:100%; }
  .print-fit-prompt-editor { min-height:var(--print-fit-card-height); }
}
.print-fit-picker { width:min(840px,calc(100vw - 32px)); max-height:calc(100dvh - 32px); overflow:auto; }
.print-fit-gallery { display:grid; grid-template-columns:repeat(auto-fill,minmax(116px,1fr)); gap:12px; padding:0; list-style:none; }
.print-fit-gallery li { min-width:0; display:grid; gap:6px; padding:8px; border:1px solid var(--erp-border); border-radius:8px; }
.print-fit-card-preview { width:100%; aspect-ratio:1; background:var(--erp-surface-subtle); padding:0; }
.print-fit-pagination { gap:8px; padding:12px 0 0; }
.print-fit-pagination :deep(label) { display:flex; align-items:center; gap:6px; margin:0; white-space:nowrap; }
.print-fit-pagination :deep(select),.print-fit-pagination :deep(button) { height:32px; padding:0 8px; border-radius:7px; }
.print-fit-pagination :deep(select) { width:auto; margin:0; font:inherit; }
.print-fit-pagination :deep(button) { white-space:nowrap; }
</style>
