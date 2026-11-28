<script setup lang="ts">
withDefaults(defineProps<{ total: number; page: number; pageCount: number; busy?: boolean; pageSizes?: number[] }>(), {
  pageSizes: () => [20, 50, 100, 500, 1000],
})
const pageSize = defineModel<number>('pageSize', { required: true })
const emit = defineEmits<{ changePage: [page: number] }>()
</script>

<template>
  <footer class="draft-pagination creative-resource-pagination">
    <span>共 {{ total }} 条</span>
    <label>每页 <select v-model.number="pageSize" :disabled="busy">
      <option v-for="size in pageSizes" :key="size" :value="size">{{ size }}</option>
    </select> 条</label>
    <button type="button" :disabled="busy || page <= 1" @click="emit('changePage', page - 1)">上一页</button>
    <span>第 {{ page }} / {{ pageCount }} 页</span>
    <button type="button" :disabled="busy || page >= pageCount" @click="emit('changePage', page + 1)">下一页</button>
  </footer>
</template>
