<script setup lang="ts">
import { ref, watch } from 'vue'

type Issue = {
  id: number
  task_id: number
  position: number
  outcome: 'original' | 'unavailable'
  finished_at: number
  reason: string
  model: string | null
  storage_mode: string | null
  company: string | null
}

const props = defineProps<{
  loadPage: (page: number) => Promise<{ items: Issue[]; has_next: boolean }>
  refreshKey: number
}>()
const page = ref(1)
const hasNext = ref(false)
const issues = ref<Issue[]>([])
const busy = ref(false)
const error = ref(false)
const dateTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium', timeZone: 'Asia/Shanghai' })

let latestRequest = 0
async function load(target: number) {
  const request = ++latestRequest
  busy.value = true
  error.value = false
  try {
    const result = await props.loadPage(target)
    if (request !== latestRequest) return
    issues.value = result.items
    hasNext.value = result.has_next
    page.value = target
  } catch {
    if (request === latestRequest) error.value = true
  } finally {
    if (request === latestRequest) busy.value = false
  }
}

watch(() => props.refreshKey, () => void load(1), { immediate: true })
</script>

<template>
  <section class="panel issues-panel" aria-labelledby="image-conversion-heading">
    <div class="heading"><h2 id="image-conversion-heading">图片转换异常</h2></div>
    <p v-if="error" class="queue-empty" role="alert">异常记录加载失败 <button type="button" class="secondary" @click="load(page)">重试加载</button></p>
    <p v-else-if="busy && !issues.length" class="queue-empty" role="status">正在加载异常记录…</p>
    <p v-else-if="!issues.length" class="queue-empty">暂无图片转换异常。</p>
    <div v-if="issues.length" class="issues-scroll" tabindex="0" role="region" aria-label="图片转换异常记录" :aria-busy="busy">
      <table class="issues-table">
        <thead><tr><th scope="col">任务</th><th scope="col">公司</th><th scope="col">模型与来源</th><th scope="col">结果</th><th scope="col">原因</th><th scope="col">发生时间</th></tr></thead>
        <tbody>
          <tr v-for="issue in issues" :key="issue.id">
            <td><strong>#{{ issue.task_id }}</strong><small>第 {{ issue.position }} 张</small></td>
            <td>{{ issue.company || '—' }}</td>
            <td>{{ issue.model || '—' }}<small v-if="issue.storage_mode">{{ issue.storage_mode === 'direct' ? '直存' : '非直存' }}</small></td>
            <td><span :class="issue.outcome === 'unavailable' ? 'bad' : ''">{{ issue.outcome === 'original' ? '已回退原图' : '原图不可用' }}</span></td>
            <td>{{ issue.reason }}</td>
            <td>{{ dateTime.format(issue.finished_at) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="hasNext || page > 1" class="issues-pagination" aria-label="异常记录分页">
      <button type="button" class="secondary" :disabled="busy || page <= 1" @click="load(page - 1)">上一页</button>
      <span>第 {{ page }} 页</span>
      <button type="button" class="secondary" :disabled="busy || !hasNext" @click="load(page + 1)">下一页</button>
    </div>
  </section>
</template>

<style scoped>
.issues-panel { margin-top: 20px; }
.issues-scroll { overflow-x: auto; }
.issues-table { width: 100%; min-width: 680px; border-collapse: collapse; text-align: left; font-size: 13px; }
.issues-table th, .issues-table td { padding: 12px 16px; vertical-align: top; }
.issues-table th { color: var(--admin-muted); font-size: 11px; background: var(--admin-canvas); }
.issues-table td { border-top: 1px solid var(--admin-border); overflow-wrap: anywhere; }
.issues-table td:first-child, .issues-table td:nth-child(4), .issues-table td:last-child { white-space: nowrap; }
.issues-table small { display: block; margin-top: 4px; color: var(--admin-muted); }
.issues-pagination { display: flex; align-items: center; justify-content: flex-end; gap: 12px; padding: 12px 16px; border-top: 1px solid var(--admin-border); }
</style>
