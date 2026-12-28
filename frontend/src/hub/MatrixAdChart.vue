<script setup lang="ts">
import {computed,ref,onMounted,onUnmounted,watch} from 'vue'
import {metrics,formatMetric,unit,type Metric,type Point} from './ad-analysis'
const props=defineProps<{points:Point[];currency:string}>()
const first=ref<Metric>('cost'),second=ref<Metric|''>('revenue')
watch(first, (next,previous)=>{if(next===second.value)second.value=previous})
const colors=['#295def','#0f9983']
const series=computed(()=>{
  const key=first.value,other=second.value
  return [key,...(other&&other!==key?[other]:[])].map((k,i)=>({
    label:metrics[k],color:colors[i],key:k,values:props.points.map(p=>p[k])
  }))
})
const plot=ref<HTMLElement>(),width=ref(840),hover=ref<number|null>(null)
let observer:ResizeObserver
onMounted(()=>{
  observer=new ResizeObserver(([e])=>width.value=Math.max(280,e.contentRect.width))
  observer.observe(plot.value!)
})
onUnmounted(()=>observer.disconnect())
watch([series,()=>props.points],()=>hover.value=null)
const dual=computed(()=>series.value.length===2)
const left=78,top=20,bottom=220
const right=computed(()=>width.value-(dual.value?78:20))
const step=computed(()=>(right.value-left)/Math.max(1,props.points.length))
const x=(i:number)=>left+(i+.5)*step.value
const axes=computed(()=>series.value.map((s,i)=>{
  const max=Math.max(0,...s.values.map(v=>v??0))
  const base=10**Math.floor(Math.log10((max||1)/4))
  const gap=Math.max(s.key==='orders'?1:0.01,Math.ceil(max/4/base)*base)
  return {gap,color:s.color,key:s.key,x:i?right.value+9:left-9}
}))
function y(v:number,i:number){return bottom-v/(axes.value[i].gap*4)*(bottom-top)}
const lines=computed(()=>series.value.map((s,i)=>{
  let pen=false,path=''
  s.values.forEach((v,j)=>{
    if(v!=null)path+=(pen?'L':'M')+x(j)+' '+y(v,i)
    pen=v!=null
  })
  return {...s,path}
}))
const tick=(n:number)=>n>=1000000?+(n/1000000).toFixed(1)+'M':n>=10000?+(n/1000).toFixed(1)+'k':String(+n.toFixed(2))
const interval=computed(()=>Math.ceil(74/step.value))
function move(e:PointerEvent){
  hover.value=Math.max(0,Math.min(props.points.length-1,Math.floor((e.clientX-plot.value!.getBoundingClientRect().left-left)/step.value)))
}
function arrow(delta:number){hover.value=Math.max(0,Math.min(props.points.length-1,(hover.value??0)+delta))}
const current=computed(()=>hover.value==null?null:props.points[hover.value])
</script>

<template>
  <div class="ad-series">
    <select v-model="first" aria-label="主指标">
      <option v-for="(title,key) in metrics" :key="key" :value="key">{{title}}</option>
    </select>
    <select v-model="second" aria-label="对照指标">
      <option value="">不对照</option>
      <option v-for="(title,key) in metrics" :key="key" :disabled="first===key" :value="key">{{title}}</option>
    </select>
    <span v-for="(s,i) in series" :key="i"><i :style="{background:s.color}"/>{{s.label}}</span>
  </div>
  <div ref="plot" class="ad-plot" tabindex="0" aria-label="广告趋势，左右方向键查看各期数值"
       @pointermove="move" @pointerleave="hover=null" @focus="hover=0" @blur="hover=null"
       @keydown.left.prevent="arrow(-1)" @keydown.right.prevent="arrow(1)">
    <p v-if="!series.length">请在下方勾选要对比的店铺，最多 10 家。</p>
    <p v-else-if="!series.some(s=>s.values.some(v=>v!=null))">所选指标暂无可用数据</p>
    <svg v-else :viewBox="'0 0 '+width+' 252'" width="100%" height="252" aria-hidden="true">
      <line v-for="j in [0,1,2,3,4]" :key="j" :x1="left" :x2="right" :y1="bottom-j*50" :y2="bottom-j*50" stroke="#e9edf5"/>
      <g v-for="(axis,i) in axes" :key="axis.key" :text-anchor="i?'start':'end'" :fill="axis.color">
        <text v-for="j in [0,1,2,3,4]" :key="j" :x="axis.x" :y="bottom+4-j*50">{{tick(j*axis.gap)}} {{unit(axis.key,currency)}}</text>
      </g>
      <template v-for="(point,j) in points" :key="point.start">
        <text v-if="j%interval===0" :x="x(j)" y="242" text-anchor="middle" fill="#788397">{{point.start.slice(5)}}</text>
      </template>
      <g v-for="(s,i) in lines" :key="i" :fill="s.color">
        <path v-if="i>0" :d="s.path" :stroke="s.color" stroke-width="2.2" stroke-linejoin="round" fill="none"/>
        <template v-for="(v,j) in s.values" :key="j">
          <template v-if="v!=null">
            <rect v-if="i===0" :x="x(j)-Math.min(16,step*.31)" :y="y(v,i)" :width="Math.min(32,step*.62)" :height="Math.max(1,bottom-y(v,i))" rx="2" opacity=".85"/>
            <circle v-else :cx="x(j)" :cy="y(v,i)" :r="hover===j?4:step>12?2.6:1.4"/>
          </template>
        </template>
      </g>
      <line v-if="hover!=null" :x1="x(hover)" :x2="x(hover)" :y1="top" :y2="bottom" stroke="#8291b2" stroke-dasharray="4 3"/>
    </svg>
    <div v-if="current&&hover!=null&&series.length" class="ad-tip" role="status"
      :style="{left:Math.max(0, Math.min(width-242,x(hover)+(x(hover)>width/2?-250:10)))+'px'}">
      <b>{{current.start}}<template v-if="current.end!==current.start"> 至 {{current.end}}</template></b>
      <div v-for="(s,i) in series" :key="i"><span><i :style="{background:s.color}"/>{{s.label}}</span>{{formatMetric(s.key,s.values[hover],currency)}}</div>
      <small>全部所选店铺采集覆盖 {{current.covered}} / {{current.expected}} 店日</small>
    </div>
  </div>
</template>

<style scoped>
.ad-series{display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px;margin:14px 0 8px;font-size:12px}
.ad-series select{width:auto;min-height:32px;padding:4px 8px;font:inherit;background:white;border:1px solid var(--erp-border);border-radius:6px}
.ad-plot{position:relative;min-height:252px;font-size:11px;font-variant-numeric:tabular-nums}
.ad-plot p{text-align:center;padding:100px 0;color:var(--erp-text-secondary)}
.ad-tip{position:absolute;top:18px;width:236px;max-width:100%;padding:12px;background:white;border:1px solid var(--erp-border);border-radius:8px;box-shadow:0 6px 20px #172a5321;pointer-events:none;font-size:12px;z-index:2}
.ad-tip div{display:flex;justify-content:space-between;gap:6px;margin:6px 0;white-space:nowrap}
.ad-tip span,.ad-series span{max-width:190px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
i{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:6px}
</style>
