<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { beijingInput } from '../../frontend/src/finance'
import { dialogFocus as vDialogFocus } from './dialog-focus'
import { financeDatePresets, financeMonth, financeMonthGrid, financeRangePreset, financeRangeSpan, shiftFinanceDate } from '../../frontend/src/finance'
import type { FinanceDatePreset } from '../../frontend/src/finance'

const rangePresets=financeDatePresets.slice(0,5)
const rangeWindowDays=366
function validateRange(start:string,end:string) {
  if (!start || !end) return '请选择开始和结束日期'
  try {
    if (start>end) return '开始日期不能晚于结束日期'
    if (financeRangeSpan(start,end)>rangeWindowDays) return `查询范围最多 ${rangeWindowDays} 天（含首尾当天）`
  } catch { return '请选择有效日期' }
  return ''
}

const props=defineProps<{start:string;end:string;disabled?:boolean;caption?:string}>()
const emit=defineEmits<{'update:start':[string];'update:end':[string]}>()
const root=ref<HTMLElement|null>(null),trigger=ref<HTMLButtonElement|null>(null),panel=ref<HTMLElement|null>(null)
const open=ref(false),draftStart=ref(''),draftEnd=ref(''),hoverDate=ref(''),pickingEnd=ref(false)
const chosenPreset=ref<FinanceDatePreset|null>(null),openedAt=ref(new Date())
const leftMonth=ref(financeMonth(beijingInput(new Date()))),focusDate=ref(''),today=ref('')
const panelStyle=ref<Record<string,string>>({})
const months=computed(()=>[leftMonth.value,financeMonth(leftMonth.value,1)])
const calendars=computed(()=>months.value.map(month=>({month,weeks:financeMonthGrid(month)})))
const draftError=computed(()=>validateRange(draftStart.value,draftEnd.value))
const previewRange=computed(()=>{
  const start=draftStart.value,end=draftEnd.value || (pickingEnd.value ? hoverDate.value : '')
  return start && end ? [start,end].sort() : [start,start]
})
const display=computed(()=>props.start && props.end ? `${props.start}  至  ${props.end}` : `请选择${props.caption||'运行日期'}范围`)
function monthLabel(month:string) { const [year,value]=month.split('-'); return `${year} 年 ${Number(value)} 月` }
function reposition() {
  if (!open.value || !trigger.value || !panel.value) return
  const rect=trigger.value.getBoundingClientRect(),width=Math.min(720,window.innerWidth-24)
  const height=Math.min(panel.value.scrollHeight,window.innerHeight-24)
  let top=rect.bottom+8
  if (top+height>window.innerHeight-12) top=Math.max(12,rect.top-height-8)
  if (window.innerWidth<=700) top=12
  panelStyle.value={width:`${width}px`,left:`${Math.max(12,Math.min(rect.left,window.innerWidth-width-12))}px`,
    top:`${top}px`,maxHeight:`${Math.max(0,window.innerHeight-top-12)}px`}
}
async function show() {
  if (props.disabled) return
  if (open.value) { close(); return }
  openedAt.value=new Date(); today.value=beijingInput(openedAt.value); draftStart.value=props.start; draftEnd.value=props.end
  chosenPreset.value=rangePresets.find(item=>{
    const range=financeRangePreset(item.key,openedAt.value)
    return range.start===props.start && range.end===props.end
  })?.key ?? null
  hoverDate.value=''; pickingEnd.value=false
  leftMonth.value=financeMonth(props.start || today.value); focusDate.value=props.start || today.value
  panelStyle.value={visibility:'hidden'}; open.value=true
  await nextTick(); reposition(); panel.value?.querySelector<HTMLInputElement>('input')?.focus()
}
function close(restoreFocus=true) { open.value=false; if (restoreFocus) trigger.value?.focus() }
function confirm() {
  if (draftError.value) return
  emit('update:start',draftStart.value); emit('update:end',draftEnd.value); close()
}
function clear() { draftStart.value=''; draftEnd.value=''; chosenPreset.value=null; pickingEnd.value=false; hoverDate.value='' }
function choose(date:string) {
  if (unavailable(date)) return
  chosenPreset.value=null
  focusDate.value=date
  if (!pickingEnd.value) { draftStart.value=date; draftEnd.value=''; pickingEnd.value=true }
  else {
    const dates=[draftStart.value,date].sort(); draftStart.value=dates[0]; draftEnd.value=dates[1]; pickingEnd.value=false
  }
  hoverDate.value=''
}
function unavailable(date:string) { return pickingEnd.value && !!draftStart.value && financeRangeSpan(draftStart.value,date)>rangeWindowDays }
function inRange(date:string) { return previewRange.value[0] && date>=previewRange.value[0] && date<=previewRange.value[1] }
function endpoint(date:string) { return date===draftStart.value || date===draftEnd.value }
function presetActive(key:FinanceDatePreset) { return chosenPreset.value===key }
function preset(key:FinanceDatePreset) {
  chosenPreset.value=key
  const range=financeRangePreset(key,openedAt.value); draftStart.value=range.start; draftEnd.value=range.end
  leftMonth.value=financeMonth(range.start); focusDate.value=range.start; pickingEnd.value=false; hoverDate.value=''
}
function moveMonth(delta:number) {
  leftMonth.value=financeMonth(leftMonth.value,delta)
  if (focusDate.value<leftMonth.value || focusDate.value>=financeMonth(leftMonth.value,2)) focusDate.value=leftMonth.value
}
function edited(which:'start'|'end') {
  chosenPreset.value=null
  pickingEnd.value=false; hoverDate.value=''
  const value=which==='start' ? draftStart.value : draftEnd.value
  try { leftMonth.value=financeMonth(value,which==='end' ? -1 : 0); focusDate.value=value } catch {}
}
async function dayKey(event:KeyboardEvent,date:string) {
  const steps:Record<string,number>={ArrowLeft:-1,ArrowRight:1,ArrowUp:-7,ArrowDown:7}
  if (!(event.key in steps)) return
  event.preventDefault()
  const next=shiftFinanceDate(date,steps[event.key])
  if (unavailable(next)) return
  focusDate.value=next
  if (next<months.value[0]) moveMonth(-1)
  if (next>=financeMonth(months.value[1],1)) moveMonth(1)
  await nextTick(); panel.value?.querySelector<HTMLButtonElement>(`button[data-date="${next}"]`)?.focus()
}
function outside(event:PointerEvent) {
  if (open.value && event.target instanceof Node && !root.value?.contains(event.target) && !panel.value?.contains(event.target)) close(false)
}
onMounted(()=>{document.addEventListener('pointerdown',outside);window.addEventListener('resize',reposition);window.addEventListener('scroll',reposition,true)})
onBeforeUnmount(()=>{document.removeEventListener('pointerdown',outside);window.removeEventListener('resize',reposition);window.removeEventListener('scroll',reposition,true)})
</script>

<template>
  <div ref="root" class="matrix-range-field">
    <span class="matrix-range-label">{{caption||'运行日期'}}</span>
    <button ref="trigger" class="matrix-range-trigger" type="button" :aria-label="`${caption||'运行日期'}范围`" aria-haspopup="dialog" :aria-expanded="open" :disabled="disabled" @click="show" @keydown.esc.prevent="close()"><span aria-hidden="true">▦</span><span :class="{'is-placeholder':!start || !end}">{{display}}</span><span aria-hidden="true">⌄</span></button>
  </div>
  <Teleport to="body">
    <div v-if="open" ref="panel" v-dialog-focus="{close}" class="matrix-range-panel" :style="panelStyle" role="dialog" aria-modal="true" :aria-label="`选择${caption||'运行日期'}范围`" @keydown.esc.stop.prevent="close()">
      <aside class="matrix-range-presets" aria-label="快捷日期范围"><button v-for="item in rangePresets" :key="item.key" type="button" :class="{active:presetActive(item.key)}" :aria-pressed="presetActive(item.key)" @click="preset(item.key)">{{item.label}}</button></aside>
      <div class="matrix-range-main">
        <div class="matrix-range-inputs"><label>开始日期<input v-model="draftStart" type="date" aria-label="开始日期" @change="edited('start')"/></label><span aria-hidden="true">→</span><label>结束日期<input v-model="draftEnd" type="date" aria-label="结束日期" @change="edited('end')"/></label></div>
        <div class="matrix-range-calendars" @mouseleave="hoverDate=''">
          <section v-for="(calendar,index) in calendars" :key="calendar.month" class="matrix-range-calendar">
            <header><div v-if="index===0" class="matrix-range-month-actions"><button type="button" aria-label="上一年" @click="moveMonth(-12)">«</button><button type="button" aria-label="上个月" @click="moveMonth(-1)">‹</button></div><span v-else class="matrix-range-month-spacer"></span><h3>{{monthLabel(calendar.month)}}</h3><div v-if="index===1" class="matrix-range-month-actions"><button type="button" aria-label="下个月" @click="moveMonth(1)">›</button><button type="button" aria-label="下一年" @click="moveMonth(12)">»</button></div><span v-else class="matrix-range-month-spacer"></span></header>
            <div role="grid" :aria-label="monthLabel(calendar.month)">
              <div class="matrix-range-week" role="row"><span v-for="day in ['日','一','二','三','四','五','六']" :key="day" role="columnheader">{{day}}</span></div>
              <div v-for="(week,weekIndex) in calendar.weeks" :key="weekIndex" class="matrix-range-week" role="row">
                <div v-for="day in week" :key="day.date" role="gridcell" :aria-selected="day.inMonth && !!inRange(day.date)" :class="{'is-range':day.inMonth && inRange(day.date),'range-start':day.date===previewRange[0],'range-end':day.date===previewRange[1]}">
                  <button v-if="day.inMonth" type="button" :data-date="day.date" :aria-label="day.date" :aria-pressed="endpoint(day.date)" :aria-current="day.date===today ? 'date' : undefined" :tabindex="day.date===focusDate ? 0 : -1" :disabled="unavailable(day.date)" :class="{'is-endpoint':endpoint(day.date),'is-today':day.date===today}" @click="choose(day.date)" @mouseenter="hoverDate=day.date" @focus="focusDate=day.date" @keydown="dayKey($event,day.date)">{{day.day}}</button><span v-else class="is-other-month">{{day.day}}</span>
                </div>
              </div>
            </div>
          </section>
        </div>
        <footer><div class="matrix-range-help" aria-live="polite"><span v-if="draftError && draftStart && draftEnd" class="matrix-range-error">{{draftError}}</span><span v-else-if="pickingEnd">请选择结束日期</span><span v-else>香港时间 · 含首尾当天 · 最多 {{rangeWindowDays}} 天</span></div><div class="matrix-range-footer-actions"><button type="button" @click="clear">清空</button><button type="button" @click="close()">取消</button><button type="button" class="matrix-range-confirm" :disabled="!!draftError" @click="confirm">确定</button></div></footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.matrix-range-field{flex:0 1 300px;min-width:0}.matrix-range-label{display:block;margin-bottom:6px;font-size:11px;color:var(--admin-muted)}.matrix-range-trigger{display:flex;align-items:center;gap:10px;width:100%;min-height:40px;padding:9px 12px;border:1px solid var(--admin-border);border-radius:10px;background:#fff;color:var(--admin-text);font:inherit;font-size:13px;box-shadow:none;text-align:left}.matrix-range-trigger>span:nth-child(2){flex:1;min-width:0}.matrix-range-trigger>span:first-child,.matrix-range-trigger>span:last-child,.is-placeholder{color:#94a3b8}.matrix-range-trigger:focus-visible,.matrix-range-trigger[aria-expanded=true]{border-color:var(--admin-primary);outline:none;box-shadow:0 0 0 3px #2563eb1f}.matrix-range-trigger:disabled{opacity:.5;cursor:not-allowed}
.matrix-range-panel{position:fixed;z-index:40;display:flex;box-sizing:border-box;overflow:auto;border:1px solid var(--admin-border);border-radius:14px;background:#fff;box-shadow:0 18px 50px #17243b26;font-family:inherit;color:var(--admin-text)}.matrix-range-panel *{box-sizing:border-box}.matrix-range-panel button{font:inherit;cursor:pointer;box-shadow:none}.matrix-range-panel button:focus-visible{outline:2px solid var(--admin-primary);outline-offset:-2px}.matrix-range-presets{flex:0 0 96px;padding:14px 8px;border-right:1px solid var(--admin-border);display:flex;flex-direction:column;gap:3px;background:var(--admin-canvas)}.matrix-range-presets button{border:0;background:transparent;border-radius:7px;text-align:left;font-size:13px;color:var(--admin-muted);padding:10px 14px;white-space:nowrap}.matrix-range-presets button:hover,.matrix-range-presets button.active{background:var(--admin-primary-soft);color:var(--admin-primary-hover)}.matrix-range-main{flex:1;min-width:0}.matrix-range-inputs{display:flex;align-items:center;gap:12px;padding:16px 20px;border-bottom:1px solid var(--admin-border)}.matrix-range-inputs label{flex:1;min-width:0;font-size:11px;color:var(--admin-muted)}.matrix-range-inputs input{display:block;width:100%;min-width:0;margin-top:6px;border:1px solid var(--admin-border);border-radius:8px;padding:9px 10px;font:inherit;font-size:13px;background:#fff;color:var(--admin-text)}.matrix-range-inputs input:focus{outline:none;border-color:var(--admin-primary);box-shadow:0 0 0 2px color-mix(in srgb, var(--admin-primary) 10%, transparent)}.matrix-range-inputs>span{color:#94a3b8;margin-top:16px}.matrix-range-calendars{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.matrix-range-calendar{padding:14px 12px 16px;min-width:0}.matrix-range-calendar+.matrix-range-calendar{border-left:1px solid var(--admin-border)}.matrix-range-calendar header{display:flex;align-items:center;justify-content:space-between;gap:4px;margin-bottom:12px}.matrix-range-calendar h3{font-size:14px;white-space:nowrap;margin:0;font-weight:600}.matrix-range-month-actions{display:flex;width:48px;flex-shrink:0}.matrix-range-month-actions button{border:0;background:transparent;color:var(--admin-muted);font-size:19px;padding:4px;width:24px;height:30px;border-radius:5px}.matrix-range-month-actions button:hover{background:var(--admin-primary-soft);color:var(--admin-primary-hover)}.matrix-range-month-spacer{width:12px}.matrix-range-week{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));align-items:center;text-align:center;font-size:12px}.matrix-range-week[role=row]:first-child{color:#94a3b8;margin-bottom:8px}.matrix-range-week>[role=columnheader]{padding:5px 0}.matrix-range-week>[role=gridcell]{height:34px;margin:2px 0;display:flex;justify-content:center;align-items:center}.matrix-range-week button{border:0;background:transparent;border-radius:50%;width:30px;height:30px;padding:0;font-size:12px;color:var(--admin-text)}.matrix-range-week button:hover{background:var(--admin-primary-soft)}.matrix-range-week button.is-today{font-weight:700;color:var(--admin-primary-hover)}.matrix-range-week button.is-endpoint{background:var(--admin-primary);color:white;font-weight:600}.matrix-range-week button:disabled{color:#cbd5e1;cursor:not-allowed}.matrix-range-week .is-range{background:var(--admin-primary-soft)}.matrix-range-week .range-start{border-radius:18px 0 0 18px}.matrix-range-week .range-end{border-radius:0 18px 18px 0}.matrix-range-week .range-start.range-end{border-radius:18px}.is-other-month{color:#c0c4cf}.matrix-range-panel footer{display:flex;justify-content:space-between;align-items:center;gap:10px;border-top:1px solid var(--admin-border);padding:12px 16px}.matrix-range-help{font-size:11px;color:#94a3b8;line-height:1.6}.matrix-range-error{color:#b91c1c}.matrix-range-footer-actions{display:flex;gap:8px;flex-shrink:0}.matrix-range-footer-actions button{border:1px solid transparent;border-radius:8px;padding:8px 12px;font-size:12px;background:#fff;color:var(--admin-muted)}.matrix-range-footer-actions .matrix-range-confirm{background:var(--admin-primary);color:#fff;border-color:var(--admin-primary)}.matrix-range-confirm:disabled{opacity:.45;cursor:not-allowed}
@media(max-width:700px){.matrix-range-field{flex:1 1 100%}.matrix-range-panel{display:block}.matrix-range-presets{padding:10px;flex-direction:row;flex-wrap:wrap;gap:4px;border-right:0;border-bottom:1px solid var(--admin-border)}.matrix-range-presets button{padding:7px 10px;font-size:12px}.matrix-range-inputs{padding:12px;gap:8px}.matrix-range-inputs input{padding:9px 6px}.matrix-range-calendars{grid-template-columns:1fr}.matrix-range-calendar+.matrix-range-calendar{border-left:0;border-top:1px solid var(--admin-border)}.matrix-range-week button{width:32px;height:32px}.matrix-range-calendar{padding:14px 16px}.matrix-range-panel footer{position:sticky;bottom:0;flex-wrap:wrap;background:#fff;padding:12px}.matrix-range-help{flex:1 1 100%}.matrix-range-footer-actions{margin-left:auto}}
</style>
