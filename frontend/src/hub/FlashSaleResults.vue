<script setup lang="ts">
import { computed, ref } from 'vue'
import { label } from './matrix'
import './matrix-shop-detail.css'

const categories = {
 succeeded: '成功', failed: '失败', awaiting_attention: '待核对', skipped: '跳过', cancelled: '已取消', pending: '待处理',
}
type Category = keyof typeof categories
type Result = {
 activity_id: number
 name?: string | null
 status: Category | 'already_renewed'
 stage: string
 new_activity_name?: string | null
 new_activity_id?: string | null
 starts_at?: string | null
 ends_at?: string | null
 reason?: string | null
 terminated?: boolean
 run_id?: number
 continued_run_id?: number
}

const props = defineProps<{
 results?: Result[]
 summary?: { complete?: boolean; succeeded?: number; failed?: number; awaiting_attention?: number; skipped?: number }
}>()
const filter = ref<Category | 'all'>('all')
const categoryOf = (result: Result) => result.status === 'already_renewed' ? 'skipped' : result.status
const counts = computed(() => {
 const total: Record<Category, number> = { succeeded: 0, failed: 0, awaiting_attention: 0, skipped: 0, cancelled: 0, pending: 0 }
 for (const row of props.results || []) total[categoryOf(row)]++
 return total
})
const totals = computed(() => ({
 ...counts.value,
 succeeded: Math.max(counts.value.succeeded, props.summary?.succeeded ?? 0),
 failed: Math.max(counts.value.failed, (props.summary?.failed ?? 0) - counts.value.cancelled),
 awaiting_attention: Math.max(counts.value.awaiting_attention, (props.summary?.awaiting_attention ?? 0) - counts.value.pending),
 skipped: Math.max(counts.value.skipped, props.summary?.skipped ?? 0),
}))
const active = computed(() => {
 const selected = filter.value
 return selected !== 'all' && !counts.value[selected] ? 'all' : selected
})
const visible = computed(() => (props.results || []).filter(row => active.value === 'all' || categoryOf(row) === active.value))
const choices = Object.keys(categories) as Category[]
const hasMissingRows = computed(() => choices.some(status => totals.value[status] > counts.value[status]))
const formatter = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Hong_Kong', month:'2-digit', day:'2-digit', year:'numeric', hour:'2-digit', minute:'2-digit', hourCycle:'h23'})
const time = (value: string) => formatter.format(new Date(value))

function reason(row: Result) {
 if (row.reason) return row.reason
 if (row.status === 'failed') return '未记录失败原因'
 if (row.status === 'succeeded') return row.terminated ? '' : '—'
 return label(`flash_${row.stage}`)
}

const hasNewActivity = (row: Result) => !!row.new_activity_id || row.status === 'succeeded' || row.status === 'already_renewed'
</script>

<template>
 <section class="flash-results" aria-label="秒杀续期结果">
  <h4>秒杀续期结果</h4>
  <div v-if="results?.length || summary?.complete || hasMissingRows" class="flash-result-filters" aria-label="按续期结果筛选" role="group">
   <button v-if="results?.length" type="button" :aria-pressed="active==='all'" @click="filter='all'">全部 {{results.length}}</button>
   <template v-for="status in choices" :key="status">
    <button v-if="counts[status]" type="button" :class="status" :aria-pressed="active===status" @click="filter=status">{{categories[status]}} {{totals[status]}}</button>
    <span v-else-if="totals[status] || status==='succeeded' || status==='failed'" :class="status">{{categories[status]}} {{totals[status]}}</span>
   </template>
  </div>
  <p v-if="hasMissingRows" class="flash-result-note">部分历史活动仅保留汇总数量。</p>
  <div v-if="visible.length" class="mx-shop-table flash-result-table" tabindex="0" role="region" aria-label="逐条续期结果">
   <table role="table">
    <thead role="rowgroup"><tr role="row"><th scope="col">原活动</th><th scope="col">续期结果</th><th scope="col">新活动</th><th scope="col">原因 / 说明</th></tr></thead>
    <tbody role="rowgroup">
     <tr v-for="row in visible" :key="row.activity_id" role="row">
      <td role="cell"><strong>{{row.name || '未记录原活动名称'}}</strong></td>
      <td role="cell"><span class="flash-result-status" :class="categoryOf(row)">{{row.status==='already_renewed' ? '已有续期' : categories[row.status]}}</span></td>
      <td role="cell" :class="{'flash-result-empty':!hasNewActivity(row)}">
       <template v-if="hasNewActivity(row)">
        <span class="flash-result-mobile-label" aria-hidden="true">新活动</span>
        <strong>{{row.new_activity_name || '未记录新活动名称'}}</strong>
        <small v-if="row.starts_at">{{time(row.starts_at)}} 开始</small>
        <small v-if="row.ends_at">{{time(row.ends_at)}} 结束</small>
       </template>
       <template v-else>—</template>
      </td>
      <td role="cell" class="flash-result-reason" :class="{'flash-result-empty':row.status==='succeeded'&&!row.terminated&&!row.reason}">
       <span class="flash-result-mobile-label" aria-hidden="true">说明</span>
       {{reason(row)}}
       <small v-if="row.terminated" class="flash-result-ended">原活动已终止</small>
       <small v-if="row.run_id">原运行 #{{row.run_id}}</small>
       <small v-if="row.continued_run_id">由运行 #{{row.continued_run_id}} 接续</small>
      </td>
     </tr>
    </tbody>
   </table>
  </div>
  <p v-else-if="!hasMissingRows" class="flash-result-note">{{summary?.complete ? '本次没有需要续期的活动。' : '暂无逐条续期结果。'}}</p>
 </section>
</template>

<style scoped>
.flash-results{margin:12px 0;color:var(--erp-text-secondary)}
.flash-results h4{margin:0 0 8px;color:var(--erp-text);font-size:13px}
.flash-result-filters{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px}
.flash-result-filters button,.flash-result-filters span,.flash-result-status{display:inline-flex;align-items:center;padding:2px 8px;border:1px solid transparent;border-radius:5px;background:var(--erp-fill);color:var(--erp-text-secondary);font:inherit;font-size:11px;white-space:nowrap}
.flash-result-filters button{min-height:28px;width:auto;margin:0;box-shadow:none;cursor:pointer}
.flash-result-filters button[aria-pressed=true]{border-color:var(--erp-primary);background:var(--erp-primary-soft);color:var(--erp-primary)}
.flash-result-filters button:focus-visible,.flash-result-table:focus-visible{outline:2px solid var(--erp-primary);outline-offset:2px}
.flash-results .succeeded{background:#eaf7f0;color:#216b4d}
.flash-results .failed{background:#fff0f0;color:#a53547}
.flash-results .awaiting_attention{background:#fff5df;color:#795709}
.flash-result-table{max-height:350px;background:var(--erp-surface)}
.flash-result-table table{min-width:530px;white-space:normal}
.flash-result-table td{overflow-wrap:anywhere}
.flash-result-table th:nth-child(2){width:85px}
.flash-result-table td:first-child,.flash-result-table td:nth-child(3){width:27%}
.flash-result-table strong{color:var(--erp-text);font-weight:600}
.flash-result-table small{display:block;color:var(--erp-muted);font-size:11px}
.flash-result-table .flash-result-ended{color:#a53547}
.flash-result-mobile-label{display:none}
.flash-result-reason{white-space:pre-wrap}
.flash-results p.flash-result-note{margin:0 0 8px;color:var(--erp-muted);font-size:12px}
@media(max-width:560px){
 .flash-result-table table,.flash-result-table tbody{display:block;min-width:0}
 .flash-result-table thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
 .flash-result-table tbody tr{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px 10px;padding:10px;border-bottom:1px solid var(--erp-border)}
 .flash-result-table tbody tr:last-child{border:0}
 .flash-result-table td,.flash-result-table td:first-child,.flash-result-table td:nth-child(3){display:block;width:auto;padding:0;border:0}
 .flash-result-table td:nth-child(n+3){grid-column:1/-1}
 .flash-result-table td.flash-result-empty{display:none}
 .flash-result-table .flash-result-mobile-label{display:block;color:var(--erp-muted);font-size:11px}
 .flash-result-reason{white-space:normal}
}
</style>
