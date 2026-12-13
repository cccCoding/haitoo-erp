<script setup lang="ts">
import { computed } from 'vue'

type Resource = { id: number; user_id: number; user_name?: string; name: string }
const props = defineProps<{
  items: Resource[]
  userId: number
  label: string
  prefix?: string
}>()

const groups = computed(() => [
  { title: '我的', items: props.items.filter(item => item.user_id === props.userId) },
  { title: '其他成员的', items: props.items.filter(item => item.user_id !== props.userId) },
].filter(group => group.items.length))
</script>

<template>
  <optgroup v-for="group in groups" :key="group.title" :label="group.title + label">
    <option v-for="item in group.items" :key="item.id" :value="prefix ? prefix + item.id : item.id">
      {{ item.name }}<template v-if="item.user_id !== userId"> · {{ item.user_name || '历史成员' }} · #{{ item.id }}</template>
    </option>
  </optgroup>
</template>
