<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import { folderPath, type CreativeFolder } from './creative-materials'

const props = defineProps<{ folders: CreativeFolder[]; leafDepth: 2 | 3; currentId?: number | null; excludeId?: number; disabled?: boolean }>()
const selected = defineModel<number[]>({ required: true })
const search = ref('')
const byId = computed(() => new Map(props.folders.map(folder => [folder.id, folder])))
const query = computed(() => normalizeSearch(search.value))
const showingSelected = ref(false)
const selectedToggle = ref<HTMLButtonElement | null>(null)
const selectedList = ref<HTMLUListElement | null>(null)
const pickerId = useId()
const leafDirectoryName = computed(() => props.leafDepth === 3 ? '三级目录' : '二级目录')
const expanded = ref(new Set(folderPath(byId.value, props.currentId ?? null)
  .filter(folder => folder.depth < props.leafDepth).map(folder => folder.id)))
const collapsedSearch = ref(new Set<number>())
watch(query, () => { collapsedSearch.value.clear() })

function normalizeSearch(value: string) {
  return value.trim().toLowerCase().replace(/\s*\/\s*/g, '/')
}

const childrenByParent = computed(() => {
  const children = new Map<number | null, CreativeFolder[]>()
  for (const folder of props.folders) {
    if (folder.id === props.excludeId) continue
    const siblings = children.get(folder.parent_id)
    if (siblings) siblings.push(folder)
    else children.set(folder.parent_id, [folder])
  }
  return children
})

const tree = computed(() => {
  const checked = new Set(selected.value)
  const children = childrenByParent.value
  return (children.get(null) ?? []).map(root => {
    const parents = props.leafDepth === 2 ? [root] : children.get(root.id) ?? []
    const groups = parents.map(group => {
      const leaves = (children.get(group.id) ?? []).filter(folder => folder.depth === props.leafDepth)
      const prefix = group.id === root.id ? root.name : `${root.name}/${group.name}`
      const matching = leaves.filter(leaf => normalizeSearch(`${prefix}/${leaf.name}`).includes(query.value))
      return {
        folder: group,
        leaves: matching,
        ids: matching.map(leaf => leaf.id),
        count: leaves.filter(leaf => checked.has(leaf.id)).length,
        matchingSelected: matching.filter(leaf => checked.has(leaf.id)).length,
      }
    })
    return {
      folder: root,
      groups: groups.filter(group => group.leaves.length),
      ids: groups.flatMap(group => group.ids),
      count: groups.reduce((total, group) => total + group.count, 0),
      matchingSelected: groups.reduce((total, group) => total + group.matchingSelected, 0),
    }
  }).filter(root => root.groups.length)
})

const selectedFolders = computed(() => selected.value.map(id => ({
  id, label: folderPath(byId.value, id).map(folder => folder.name).join(' / ') || '目录已不可用',
})))
const selectLabel = computed(() => query.value ? '全选匹配' : '全选')
const clearLabel = computed(() => query.value ? '取消匹配' : '全部取消')

function isExpanded(id: number) {
  return query.value ? !collapsedSearch.value.has(id) : expanded.value.has(id)
}

function toggleBranch(id: number) {
  const state = query.value ? collapsedSearch.value : expanded.value
  if (state.has(id)) state.delete(id)
  else state.add(id)
}

function selectBranch(ids: number[]) {
  selected.value = [...new Set([...selected.value, ...ids])]
}

function clearBranch(ids: number[]) {
  const cleared = new Set(ids)
  selected.value = selected.value.filter(id => !cleared.has(id))
}

async function removeSelection(id: number) {
  const index = selected.value.indexOf(id)
  selected.value = selected.value.filter(folderId => folderId !== id)
  await nextTick()
  const buttons = selectedList.value?.querySelectorAll('button')
  const next = buttons?.[Math.min(index, buttons.length - 1)] ?? selectedToggle.value
  next?.focus()
}
</script>

<template>
  <fieldset class="folder-multi-picker" :disabled="disabled">
    <legend>
      目标{{ leafDirectoryName }}
      <button ref="selectedToggle" type="button" class="selected-toggle" :disabled="disabled" :aria-expanded="showingSelected"
        :aria-controls="`${pickerId}-selected`" @click="showingSelected = !showingSelected">
        已选 {{ selected.length }} 个 <span class="folder-chevron" aria-hidden="true"></span>
      </button>
    </legend>
    <input v-model="search" class="folder-search" type="search" aria-label="搜索目录" placeholder="搜索目录名称或路径" @keydown.enter.prevent />
    <div v-show="showingSelected" :id="`${pickerId}-selected`" class="folder-selected">
      <ul v-if="selectedFolders.length" ref="selectedList" aria-label="已选目录">
        <li v-for="folder in selectedFolders" :key="folder.id">
          <span>{{ folder.label }}</span>
          <button type="button" :aria-label="`移除 ${folder.label}`" @click="removeSelection(folder.id)">移除</button>
        </li>
      </ul>
      <span v-else>尚未选择目录</span>
    </div>
    <div class="folder-options">
      <div v-for="root in tree" :key="root.folder.id" class="folder-root">
        <div class="folder-branch-row">
          <button type="button" class="folder-branch" :aria-expanded="isExpanded(root.folder.id)"
            :aria-controls="isExpanded(root.folder.id) ? `${pickerId}-${root.folder.id}` : undefined" @click="toggleBranch(root.folder.id)">
            <span class="folder-chevron" aria-hidden="true"></span>
            <span>{{ root.folder.name }}</span>
            <small v-if="root.count">已选 {{ root.count }} 个</small>
          </button>
          <div class="folder-branch-actions">
            <button type="button" :disabled="root.matchingSelected === root.ids.length" :aria-label="`${selectLabel} ${root.folder.name}`"
              @click="selectBranch(root.ids)">{{ selectLabel }}</button>
            <button type="button" :disabled="!root.matchingSelected" :aria-label="`${clearLabel} ${root.folder.name}`"
              @click="clearBranch(root.ids)">{{ clearLabel }}</button>
          </div>
        </div>
        <div v-if="isExpanded(root.folder.id)" :id="`${pickerId}-${root.folder.id}`" class="folder-groups">
          <div v-for="group in root.groups" :key="group.folder.id" class="folder-group">
            <div v-if="group.folder.id !== root.folder.id" class="folder-branch-row">
              <button type="button" class="folder-branch" :aria-expanded="isExpanded(group.folder.id)"
                :aria-controls="isExpanded(group.folder.id) ? `${pickerId}-${group.folder.id}` : undefined" @click="toggleBranch(group.folder.id)">
                <span class="folder-chevron" aria-hidden="true"></span>
                <span>{{ group.folder.name }}</span>
                <small v-if="group.count">已选 {{ group.count }} 个</small>
              </button>
              <div class="folder-branch-actions">
                <button type="button" :disabled="group.matchingSelected === group.ids.length"
                  :aria-label="`${selectLabel} ${root.folder.name} / ${group.folder.name}`" @click="selectBranch(group.ids)">{{ selectLabel }}</button>
                <button type="button" :disabled="!group.matchingSelected"
                  :aria-label="`${clearLabel} ${root.folder.name} / ${group.folder.name}`" @click="clearBranch(group.ids)">{{ clearLabel }}</button>
              </div>
            </div>
            <div v-if="group.folder.id === root.folder.id || isExpanded(group.folder.id)"
              :id="group.folder.id !== root.folder.id ? `${pickerId}-${group.folder.id}` : undefined"
              class="folder-leaves" role="group" :aria-label="group.folder.name">
              <label v-for="folder in group.leaves" :key="folder.id">
                <input v-model="selected" type="checkbox" :value="folder.id" /> {{ folder.name }}
              </label>
            </div>
          </div>
        </div>
      </div>
      <p v-if="!tree.length" class="folder-empty" role="status">{{ query ? '未找到匹配的目录' : `暂无可选的${leafDirectoryName}` }}</p>
    </div>
  </fieldset>
</template>

<style scoped>
.folder-multi-picker { min-width:0; margin:16px 0 0; padding:0; border:0; }
.folder-multi-picker legend { padding:0; font-size:13px; font-weight:600; }
.selected-toggle { display:inline-flex; align-items:center; gap:7px; margin-inline-start:6px; padding:3px 8px; border-radius:6px; color:var(--erp-primary); font-size:12px; font-weight:500; }
.selected-toggle:hover,.selected-toggle[aria-expanded='true'] { background:var(--erp-primary-soft); }
.folder-search {
  appearance:none;
  display:block;
  width:100%;
  min-height:42px;
  margin:8px 0 10px;
  padding:10px 12px;
  border:1px solid var(--erp-control-border);
  border-radius:10px;
  background:var(--erp-surface);
  color:var(--erp-text);
  font-size:13px;
  line-height:20px;
}
.folder-search::placeholder { color:var(--erp-muted); opacity:1; }
.folder-search:focus {
  border-color:var(--erp-primary);
  outline:2px solid transparent;
  outline-offset:1px;
  box-shadow:0 0 0 3px var(--erp-primary-soft);
}
.folder-search:disabled { background:var(--erp-surface-subtle); color:var(--erp-muted); cursor:not-allowed; }
.folder-options,.folder-selected { overflow:auto; border:1px solid var(--erp-border); border-radius:9px; color:var(--erp-text-secondary); font-size:13px; }
.folder-options { max-height:220px; padding:4px 8px; }
.folder-root + .folder-root { border-top:1px solid var(--erp-border); }
.folder-branch-row { display:flex; flex-wrap:wrap; align-items:center; justify-content:flex-end; gap:0 4px; }
.folder-branch { display:flex; flex:1 1 125px; align-items:center; gap:8px; min-width:0; min-height:34px; padding:6px 8px; border-radius:6px; text-align:start; font-weight:600; }
.folder-branch:hover { background:var(--erp-surface-subtle); }
.folder-branch span:nth-child(2) { overflow-wrap:anywhere; }
.folder-branch small { margin-inline-start:auto; color:var(--erp-muted); font-size:12px; font-weight:400; white-space:nowrap; }
.folder-branch-actions { display:flex; align-items:center; gap:2px; margin-inline-end:4px; }
.folder-branch-actions button { min-height:30px; padding:4px 6px; border-radius:5px; color:var(--erp-primary); font-size:12px; white-space:nowrap; }
.folder-branch-actions button:enabled:hover { background:var(--erp-primary-soft); }
.folder-branch-actions button:disabled { color:var(--erp-muted); opacity:.55; cursor:default; }
.folder-chevron { flex:0 0 6px; width:6px; height:6px; border:solid currentColor; border-width:0 1.5px 1.5px 0; transform:rotate(-45deg); }
[aria-expanded='true'] > .folder-chevron { transform:rotate(45deg); }
.folder-groups { margin:0 0 5px 14px; padding-inline-start:5px; border-inline-start:1px solid var(--erp-border); }
.folder-leaves { display:flex; flex-wrap:wrap; gap:4px 15px; padding:0 8px 6px 22px; }
.folder-leaves label { display:inline-flex; align-items:center; gap:6px; min-height:28px; margin:0; font-weight:400; overflow-wrap:anywhere; }
.folder-leaves input[type='checkbox'] { flex:none; width:16px; height:16px; margin:0; accent-color:var(--erp-primary); }
.folder-options .folder-empty { margin:0; padding:9px 8px; }
.folder-selected { max-height:132px; margin-bottom:10px; padding:6px 12px; background:var(--erp-surface-subtle); }
.folder-selected ul { margin:0; padding:0; list-style:none; }
.folder-selected li { display:flex; align-items:center; justify-content:space-between; gap:8px; overflow-wrap:anywhere; }
.folder-selected li + li { border-top:1px solid var(--erp-border); }
.folder-selected button { flex:none; min-height:30px; padding:3px 5px; color:var(--erp-primary); font-size:12px; }
</style>
