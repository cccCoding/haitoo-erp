<script setup lang="ts">
import {useId} from 'vue'
import {settlementRanges, type SettlementRange} from './matrix'

const selection = defineModel<SettlementRange>({default:90})
const name = useId()
</script>

<template>
  <div class="settlement-range" role="radiogroup" aria-label="结算单采集范围">
    <strong>结算单采集范围</strong>
    <div class="ranges">
      <label v-for="range in settlementRanges" :key="range">
        <input v-model="selection" :name="name" type="radio" :value="range">
        {{range === 'incremental' ? '增量采集' : '近' + range + '天'}}
      </label>
    </div>
    <small v-if="selection==='incremental'">从最晚结算日期前 6 天采集至今天。暂无结算明细时采集近 90 天。</small>
    <small v-else>含今天，按结算日期采集。每店分 {{Math.ceil(selection / 90)}} 批导出。</small>
  </div>
</template>

<style scoped src="./range-picker.css"></style>
