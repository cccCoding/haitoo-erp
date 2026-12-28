<script setup lang="ts">
import {useId} from 'vue'
import {adRanges, adRangeLabel, type AdRange} from './matrix'

const selection = defineModel<AdRange>({default:30})
const name = useId()
</script>

<template>
  <div class="settlement-range" role="radiogroup" aria-label="广告采集范围">
    <strong>广告采集范围</strong>
    <div class="ranges">
      <label v-for="range in adRanges" :key="range">
        <input v-model="selection" :name="name" type="radio" :value="range">
        {{adRangeLabel(range)}}
      </label>
    </div>
    <small>与 TikTok 广告概览一致，含起始日和今天，共 {{selection+1}} 天。今天的数据可能变化。</small>
  </div>
</template>

<style scoped src="./range-picker.css"></style>
