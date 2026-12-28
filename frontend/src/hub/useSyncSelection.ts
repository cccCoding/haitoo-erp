import {computed, ref, watch} from 'vue'

export function useSyncSelection(visible:()=>number[]) {
  const ids = computed(visible)
  const checked = ref<number[]>([])
  const all = computed(() => ids.value.length > 0 && checked.value.length === ids.value.length)
  // 筛选后只保留仍可见的店铺，避免提交隐藏行。
  watch(ids, list => {
    const allowed = new Set(list)
    checked.value = checked.value.filter(id => allowed.has(id))
  })
  function toggleAll() {
    checked.value = all.value ? [] : [...ids.value]
  }
  return {checked, all, toggleAll}
}
