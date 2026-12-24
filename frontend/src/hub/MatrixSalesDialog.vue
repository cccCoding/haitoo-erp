<script setup lang="ts">
import {computed, ref} from 'vue'
import {dialogFocus as vDialogFocus} from '../dialog-focus'
import MatrixShopShare from './MatrixShopShare.vue'
import './matrix-shop-detail.css'

const props = defineProps<{
  label:string
  note:string
  sales:{
    effective:string; total:string; missing:string
    templates:{id:number|string|null; name:string; effective:number; total:number}[]
  }
}>()
const metrics = {effective:'有效销量', total:'总销量'} as const
// 两种销量分别排序，但同一模板始终使用相同的颜色。
const metric = ref<keyof typeof metrics>('effective')
const chart = computed(() => {
  const rows = [...props.sales.templates].sort((a,b)=>b.effective-a.effective || b.total-a.total)
  const key = metric.value
  return {
    total:rows.reduce((sum,row)=>sum+row[key],0),
    items:rows.map((row,index)=>({id:index, colorIndex:index, name:row.name, value:row[key]})),
  }
})
const emit = defineEmits<{close:[]}>()
function closeDetails() { emit('close') }
</script>

<template>
  <Teleport to="body">
    <div class="modal-backdrop mx-template-backdrop" @click.self="closeDetails">
      <section v-dialog-focus="{close:closeDetails}" class="modal-card mx-template-dialog trend-sales-dialog" role="dialog" aria-modal="true" aria-labelledby="matrix-trend-sales-title">
        <h2 id="matrix-trend-sales-title">{{label}}销量详情</h2>
        <p class="trend-dialog-note">{{note}} · 按当前产品模板归类</p>
        <p v-if="sales.missing" class="trend-stat-missing">{{sales.missing}}</p>
        <section v-if="sales.templates.length" class="sales-chart">
          <div class="sales-heading">
            <h3>产品模板占比</h3>
            <div class="sales-switch" role="group" aria-label="销量口径">
              <button v-for="(title,key) in metrics" :key="key" type="button"
                :aria-pressed="metric===key" @click="metric=key">{{title}}</button>
            </div>
          </div>
          <MatrixShopShare :key="metric" :shops="chart.items" :total="chart.total" unit="件"
            :legend-label="'各产品模板'+metrics[metric]+'与占比'"/>
        </section>
        <p v-else class="trend-sales-empty">{{sales.total === '—' ? '这个周期暂无可用销量数据。' : '这个周期暂无销量。'}}</p>
        <div class="modal-actions"><button class="mx-shop-button primary" type="button" @click="closeDetails">关闭</button></div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.trend-sales-dialog .trend-stat-missing{display:block;margin-top:2px;color:#9a550e}
.modal-card.trend-sales-dialog{width:min(600px,100%)}
.trend-sales-dialog h2{font-size:18px}
.trend-sales-dialog .trend-dialog-note{margin-bottom:10px}
.sales-heading{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:12px}
.sales-switch{display:flex;padding:3px;background:var(--erp-surface-subtle);border:1px solid var(--erp-border);border-radius:18px}
.sales-switch button{padding:5px 12px;border:0;border-radius:16px;background:transparent;color:var(--erp-text-secondary);font-size:12px;font-weight:600}
.sales-switch button[aria-pressed=true]{background:var(--erp-primary);color:#fff}
.sales-chart{margin-top:16px;font-variant-numeric:tabular-nums;min-width:0;padding:14px;border:1px solid var(--erp-border);border-radius:10px}
.sales-chart h3{font-size:14px;color:var(--erp-text);margin:0}
.sales-chart :deep(ul){max-height:256px}
.trend-sales-dialog .trend-sales-empty{margin:0;padding:14px;border-radius:7px;background:var(--erp-surface-subtle);text-align:center}
@media(max-width:440px){
  .sales-chart{padding:10px}
  .sales-chart :deep(.distribution){flex-direction:column;gap:8px}
  .sales-chart :deep(ul){width:100%;flex:auto}
}
</style>
