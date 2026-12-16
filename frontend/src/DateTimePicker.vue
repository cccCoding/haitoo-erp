<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { financeMonth, financeMonthGrid, shiftFinanceDate } from './finance'
import { dateTimeInstant, hongKongDateTime } from './date-time'

const props = defineProps<{ modelValue: string; label: string; disabled?: boolean; dateOnly?: boolean; hideShortcuts?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [string] }>()
const trigger = ref<HTMLButtonElement | null>(null), panel = ref<HTMLElement | null>(null)
const open = ref(false), day = ref(''), hour = ref('00'), minute = ref('00'), focusedDay = ref('')
const today = ref(hongKongDateTime().slice(0, 10))
const month = ref(financeMonth(today.value))
const position = ref<Record<string, string>>({})
const weeks = computed(() => financeMonthGrid(month.value))
const monthLabel = computed(() => `${month.value.slice(0, 4)} 年 ${Number(month.value.slice(5, 7))} 月`)
const valid = computed(() => { try { dateTimeInstant(`${day.value}T${hour.value}:${minute.value}`); return true } catch { return false } })
const pad = (value: number) => String(value).padStart(2, '0')
const timeParts = [{key:'hour',label:'小时',count:24},{key:'minute',label:'分钟',count:60}] as const
type TimePart = typeof timeParts[number]['key']
const activeTime = ref<TimePart | null>(null)
function reposition() {
  if (!open.value || !trigger.value || !panel.value) return
  const rect = trigger.value.getBoundingClientRect(), width = Math.min(304, window.innerWidth - 24)
  const height = Math.min(panel.value.scrollHeight, window.innerHeight - 24)
  const left = props.dateOnly ? rect.right - width : rect.left
  const top = rect.bottom + height + 8 <= window.innerHeight - 12 ? rect.bottom + 8 : Math.max(12, rect.top - height - 8)
  position.value = { width: `${width}px`, left: `${Math.max(12, Math.min(left, window.innerWidth - width - 12))}px`, top: `${top}px`, maxHeight: `${window.innerHeight - top - 12}px` }
}
async function show() {
  if (props.disabled) return
  if (open.value) { close(); return }
  today.value = hongKongDateTime().slice(0, 10)
  const initial = props.modelValue || today.value + 'T00:00'
  day.value = initial.slice(0, 10); hour.value = initial.slice(11, 13); minute.value = initial.slice(14, 16)
  focusedDay.value = day.value; month.value = financeMonth(day.value)
  position.value = { visibility: 'hidden' }; open.value = true
  await nextTick(); reposition(); await nextTick(); focusDay()
}
function focusDay() { panel.value?.querySelector<HTMLButtonElement>(`[data-date="${focusedDay.value}"]`)?.focus() }
function close() { activeTime.value = null; open.value = false; trigger.value?.focus() }
function chooseDay(value: string) {
  day.value = focusedDay.value = value
  if (props.dateOnly) {
    emit('update:modelValue', value)
    close()
  }
}
function confirm() { if (valid.value) { emit('update:modelValue', `${day.value}T${hour.value}:${minute.value}`); close() } }
function clear() { emit('update:modelValue', ''); close() }
function currentTime() {
  activeTime.value = null
  const now = hongKongDateTime()
  day.value = now.slice(0, 10); hour.value = now.slice(11, 13); minute.value = now.slice(14, 16)
  month.value = financeMonth(day.value); focusedDay.value = day.value
}
function moveMonth(delta: number) { month.value = financeMonth(month.value, delta); focusedDay.value = month.value }
async function dayKey(event: KeyboardEvent, date: string) {
  const steps: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }
  if (!(event.key in steps)) return
  event.preventDefault(); focusedDay.value = shiftFinanceDate(date, steps[event.key]); month.value = financeMonth(focusedDay.value)
  await nextTick(); focusDay()
}
async function openTime(part: TimePart) {
  if (activeTime.value === part) { closeTime(); return }
  activeTime.value = part
  await nextTick()
  const list = panel.value?.querySelector<HTMLElement>('[role="listbox"]')
  const selected = list?.querySelector<HTMLElement>('[aria-selected="true"]')
  if (list && selected) {
    list.scrollTop = selected.offsetTop - list.clientHeight / 2 + selected.clientHeight / 2
    selected.focus({preventScroll:true})
  }
}
function closeTime() {
  const part = activeTime.value; activeTime.value = null
  if (part) panel.value?.querySelector<HTMLButtonElement>(`[data-time-trigger="${part}"]`)?.focus()
}
function chooseTime(part: TimePart, value: string) { if (part === 'hour') hour.value = value; else minute.value = value; closeTime() }
function timeKey(event: KeyboardEvent, index: number, count: number) {
  if (event.key === 'Escape' || event.key === 'Tab') {
    event.preventDefault(); event.stopPropagation(); closeTime(); return
  }
  const offsets: Record<string, number> = { ArrowUp: -1, ArrowDown: 1, Home: -index, End: count - 1 - index }
  if (!(event.key in offsets)) return
  event.preventDefault()
  const next = (index + offsets[event.key] + count) % count
  const option = panel.value?.querySelector<HTMLElement>(`[role="option"][data-value="${pad(next)}"]`)
  option?.focus({preventScroll:true}); option?.scrollIntoView({block:'nearest'})
}
function panelKey(event: KeyboardEvent) {
  // 日历可嵌套在秒杀抽屉中，键盘事件只操作当前日历。
  event.stopPropagation()
  if (event.key === 'Escape') { event.preventDefault(); if (activeTime.value) closeTime(); else close() }
  if (event.key === 'Tab' && activeTime.value) { event.preventDefault(); closeTime(); return }
  if (event.key !== 'Tab') return
  const items = Array.from(panel.value?.querySelectorAll<HTMLElement>('button:not(:disabled):not([tabindex="-1"]),select') || [])
  const first = items[0], last = items[items.length - 1]
  if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
  else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
}
function outside(event: PointerEvent) {
  if (!(event.target instanceof Node)) return
  if (open.value && !trigger.value?.contains(event.target) && !panel.value?.contains(event.target)) { open.value = false; activeTime.value = null }
  else if (event.target instanceof Element && !event.target.closest('.datetime-time-picker')) activeTime.value = null
}
onMounted(() => { document.addEventListener('pointerdown', outside); window.addEventListener('resize', reposition); window.addEventListener('scroll', reposition, true) })
onBeforeUnmount(() => { document.removeEventListener('pointerdown', outside); window.removeEventListener('resize', reposition); window.removeEventListener('scroll', reposition, true) })
</script>

<template>
  <button ref="trigger" class="datetime-trigger" :class="{'date-only':dateOnly}" type="button" :aria-label="label" aria-haspopup="dialog" :aria-expanded="open" :disabled="disabled" @click="show" @keydown.esc="open && close()">
    <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 11h18"/></svg>
    <span :class="{placeholder:!modelValue}">{{ modelValue ? modelValue.replace('T', ' ') : dateOnly ? '选择日期' : '选择日期和时间' }}</span><span aria-hidden="true">⌄</span>
  </button>
  <Teleport to="body">
    <section v-if="open" ref="panel" class="datetime-panel" :class="{'date-only':dateOnly}" :style="position" role="dialog" :aria-label="`选择${label}`" @keydown="panelKey">
      <header class="datetime-month"><div><button type="button" aria-label="上一年" @click="moveMonth(-12)">«</button><button type="button" aria-label="上个月" @click="moveMonth(-1)">‹</button></div><strong aria-live="polite">{{monthLabel}}</strong><div><button type="button" aria-label="下个月" @click="moveMonth(1)">›</button><button type="button" aria-label="下一年" @click="moveMonth(12)">»</button></div></header>
      <div class="datetime-calendar" role="grid" :aria-label="monthLabel">
        <div class="datetime-week" role="row"><span v-for="weekday in ['日','一','二','三','四','五','六']" :key="weekday" role="columnheader">{{weekday}}</span></div>
        <div v-for="(week,index) in weeks" :key="index" class="datetime-week" role="row"><div v-for="cell in week" :key="cell.date" role="gridcell" :aria-selected="cell.date===day"><button type="button" :data-date="cell.date" :aria-label="cell.date" :tabindex="cell.date===focusedDay?0:-1" :class="{selected:cell.date===day,muted:!cell.inMonth}" :aria-current="cell.date===today?'date':undefined" @click="chooseDay(cell.date)" @keydown="dayKey($event,cell.date)">{{cell.day}}</button></div></div>
      </div>
      <div v-if="!dateOnly" class="datetime-clock"><span>{{day}}</span><template v-for="part in timeParts" :key="part.key"><b v-if="part.key==='minute'">:</b><div class="datetime-time-picker"><button type="button" class="datetime-time-trigger" :data-time-trigger="part.key" :aria-label="part.label" aria-haspopup="listbox" :aria-expanded="activeTime===part.key" @click="openTime(part.key)" @keydown.down.prevent="openTime(part.key)">{{part.key==='hour'?hour:minute}} <span aria-hidden="true">⌄</span></button><div v-if="activeTime===part.key" class="datetime-time-options" role="listbox" :aria-label="part.label"><button v-for="n in part.count" :key="n" type="button" role="option" tabindex="-1" :data-value="pad(n-1)" :aria-selected="pad(n-1)===(part.key==='hour'?hour:minute)" @click="chooseTime(part.key,pad(n-1))" @keydown="timeKey($event,n-1,part.count)">{{pad(n-1)}}</button></div></div></template></div>
      <footer v-if="dateOnly" class="datetime-footer">
        <template v-if="!hideShortcuts">
          <button type="button" @click="chooseDay(shiftFinanceDate(today,-1))">昨天</button>
          <button type="button" @click="chooseDay(today)">今天</button>
        </template>
        <span></span>
        <button type="button" @click="close">取消</button>
      </footer>
      <footer v-else class="datetime-footer"><button type="button" @click="currentTime">当前时间</button><button type="button" @click="clear">清空</button><span></span><button type="button" @click="close">取消</button><button type="button" class="confirm" :disabled="!valid" @click="confirm">确定</button></footer>
    </section>
  </Teleport>
</template>

<style scoped>
.datetime-trigger{display:flex;align-items:center;gap:8px;box-sizing:border-box;width:220px;max-width:100%;min-width:0;height:40px;min-height:40px;margin:0;padding:8px 10px;border:1px solid var(--admin-border,var(--erp-control-border));border-radius:8px;background:#fff;color:var(--admin-text,#334155);font:inherit;font-size:13px;font-weight:400;line-height:20px;text-align:left;cursor:pointer;box-shadow:none}.datetime-trigger svg{width:16px;height:16px;flex-shrink:0;color:#94a3b8}.datetime-trigger>span:first-of-type{flex:1;white-space:nowrap}.datetime-trigger>span:last-child,.datetime-trigger .placeholder{color:#94a3b8}.datetime-trigger[aria-expanded=true],.datetime-trigger:focus-visible{outline:2px solid var(--admin-primary,var(--erp-primary));outline-offset:2px}.datetime-trigger:disabled{opacity:.5;cursor:not-allowed}
.datetime-panel{position:fixed;z-index:120;overflow:auto;box-sizing:border-box;border:1px solid var(--admin-border,var(--erp-control-border));border-radius:12px;background:#fff;color:var(--admin-text,#334155);box-shadow:0 14px 44px #17243b26;font-family:inherit;font-size:13px;font-weight:400}.datetime-panel *{box-sizing:border-box}.datetime-panel button{width:auto;min-width:0;min-height:0;margin:0;border:0;border-radius:6px;padding:6px 10px;background:transparent;color:var(--admin-muted,#64748b);font:inherit;line-height:20px;cursor:pointer;box-shadow:none}.datetime-panel button:hover{background:var(--admin-primary-soft,var(--erp-primary-soft))}.datetime-panel button:focus-visible,.datetime-panel select:focus-visible{outline:2px solid var(--admin-primary,var(--erp-primary));outline-offset:-2px}.datetime-month{display:flex;align-items:center;justify-content:space-between;padding:10px 8px}.datetime-month strong{font-size:13px;font-weight:600}.datetime-month>div{display:flex}.datetime-month button{padding:3px 7px;font-size:18px}.datetime-calendar{padding:0 12px 10px}.datetime-week{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));text-align:center;align-items:center}.datetime-week>[role=columnheader]{padding:6px 0;color:#94a3b8;font-size:11px}.datetime-week>[role=gridcell]{display:flex;justify-content:center;padding:2px 0}.datetime-week button{width:32px;height:32px;padding:0;border-radius:50%;font-size:12px;color:inherit}.datetime-week button.muted{color:#b8c0ce}.datetime-week button.selected{background:var(--admin-primary,var(--erp-primary));color:#fff;font-weight:600}.datetime-clock{display:flex;align-items:center;gap:8px;padding:12px 14px;border-top:1px solid var(--admin-border,var(--erp-border))}.datetime-clock>span{flex:1;font-size:12px}.datetime-clock b{font-weight:400;color:#94a3b8}.datetime-footer{display:flex;align-items:center;gap:6px;padding:10px;border-top:1px solid var(--admin-border,var(--erp-border))}.datetime-footer>span{flex:1}.datetime-footer button.confirm{background:var(--admin-primary,var(--erp-primary));color:#fff}.datetime-footer button:disabled{opacity:.5;cursor:not-allowed}
.datetime-time-picker{position:relative;flex:none}.datetime-time-picker button.datetime-time-trigger{display:flex;align-items:center;justify-content:space-between;gap:6px;width:54px;height:34px;padding:4px 6px;border:1px solid var(--admin-border,var(--erp-control-border));border-radius:6px;color:inherit}.datetime-time-trigger span{color:#94a3b8}.datetime-time-options{position:absolute;bottom:calc(100% + 6px);right:0;z-index:1;width:64px;max-height:160px;overflow-y:auto;overscroll-behavior:contain;padding:4px;border:1px solid var(--admin-border,var(--erp-control-border));border-radius:8px;background:#fff;box-shadow:0 6px 18px #17243b26;scrollbar-width:thin}.datetime-time-options button{display:block;width:100%;height:28px;padding:4px;text-align:center}.datetime-time-options button[aria-selected=true]{background:var(--admin-primary,var(--erp-primary));color:#fff}
.datetime-trigger.date-only{width:100%;height:42px;margin-top:7px;border-radius:10px;padding:10px 12px;font-weight:500}
.datetime-trigger.date-only svg{color:var(--erp-primary)}
.datetime-trigger.date-only:hover,.datetime-trigger.date-only[aria-expanded=true]{border-color:var(--erp-primary)}
.datetime-panel.date-only{border-radius:16px;box-shadow:0 12px 36px #17243b24,0 2px 6px #17243b0d;overscroll-behavior:contain}
.date-only .datetime-month{padding:12px}
.date-only .datetime-month strong{font-size:15px;color:var(--erp-text)}
.date-only .datetime-month button{width:30px;height:30px}
.date-only .datetime-week button{font-size:13px;font-variant-numeric:tabular-nums}
.date-only .datetime-week button[aria-current=date]:not(.selected){box-shadow:inset 0 0 0 1px var(--erp-primary);color:var(--erp-primary)}
.date-only .datetime-footer button:not(:last-child){background:var(--erp-primary-soft);color:var(--erp-primary);font-weight:500;padding-inline:16px}
.date-only .datetime-footer button:not(:last-child):hover{background:var(--erp-primary);color:white}
</style>
