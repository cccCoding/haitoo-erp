<script setup lang="ts">
import type { CreativeFolder } from './creative-materials'

const props = defineProps<{ folders: CreativeFolder[]; depth: number; disabled?: boolean }>()
const path = defineModel<number[]>({ required: true })
const labels = ['一级目录', '二级目录', '三级目录']

function options(index: number) {
  const parent = index === 0 ? null : path.value[index - 1]
  return props.folders.filter(folder => folder.parent_id === parent)
}

function select(index: number, event: Event) {
  const id = Number((event.target as HTMLSelectElement).value)
  path.value = id ? [...path.value.slice(0, index), id] : path.value.slice(0, index)
}
</script>

<template>
  <div class="folder-picker">
    <label v-for="index in depth" :key="index">
      {{ labels[index - 1] }}
      <select :value="path[index - 1] ?? ''" :disabled="disabled || !options(index - 1).length" @change="select(index - 1, $event)">
        <option value="">{{ index > 1 && !path[index - 2] ? '请先选择上一级' : options(index - 1).length ? '请选择' : '暂无目录' }}</option>
        <option v-for="folder in options(index - 1)" :key="folder.id" :value="folder.id">{{ folder.name }}</option>
      </select>
    </label>
  </div>
</template>

<style scoped>
.folder-picker { display:grid; grid-template-columns:repeat(auto-fit,minmax(120px,1fr)); gap:12px; }
.folder-picker label { display:grid; min-width:0; gap:6px; }
.folder-picker select { width:100%; min-width:0; }
</style>
