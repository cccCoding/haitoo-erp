<script setup lang="ts">
import {computed} from 'vue'
import {dialogFocus as vDialogFocus} from '../dialog-focus'
import {display, percent} from './matrix'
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
const totals = computed(() => {
  const result = {effective:0, total:0}
  for (const row of props.sales.templates) {
    result.effective += row.effective
    result.total += row.total
  }
  return result
})
function share(value:number, total:number) {
  return percent(total ? value / total : null, 1)
}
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
        <div v-if="sales.templates.length" class="mx-shop-table trend-sales-table">
          <table>
            <thead><tr>
              <th scope="col">产品模板</th>
              <th v-for="(name,key) in metrics" :key="key" scope="col">{{name}}（件）/占比</th>
            </tr></thead>
            <tbody>
              <tr v-for="row in sales.templates" :key="row.id ?? ''">
                <td>{{row.name}}</td>
                <td v-for="(_,key) in metrics" :key="key">
                  {{display(row[key])}}（{{share(row[key], totals[key])}}）
                </td>
              </tr>
            </tbody>
            <tfoot><tr>
              <td>合计</td>
              <td v-for="(_,key) in metrics" :key="key">
                {{sales[key]}}（{{share(totals[key], totals[key])}}）
              </td>
            </tr></tfoot>
          </table>
        </div>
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
.trend-sales-table{max-height:45vh}
.trend-sales-table table{font-variant-numeric:tabular-nums}
.trend-sales-table td:first-child{white-space:normal;overflow-wrap:anywhere}
.trend-sales-table :is(th,td):not(:first-child){text-align:right}
.trend-sales-table tfoot td{background:var(--erp-surface-subtle);font-weight:650}
.trend-sales-dialog .trend-sales-empty{margin:0;padding:14px;border-radius:7px;background:var(--erp-surface-subtle);text-align:center}
@media(max-width:520px){
  .trend-sales-table :is(th,td){padding-inline:8px}
}
</style>
