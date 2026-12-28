<script setup lang="ts">
import AdRangePicker from './AdRangePicker.vue'
import SettlementRangePicker from './SettlementRangePicker.vue'
import type {SettlementRange, AdRange} from './matrix'
import {computed} from 'vue'
import {collectionStepOptions, shopTypeLabel, type CollectionStep} from './matrix'

type Profile = {key:string;shopType:string}
type Strategy = {id:number;name:string;link_count:number;sku_count:number;price:string}

const config = defineModel<{
  tasks:string[]
  settlement_range?:SettlementRange
  ad_range?:AdRange
  collection_steps?:CollectionStep[]|null
  strategies:Record<string,number|undefined>
  flash_sale:{threshold_hours:number}
}>({required:true})
defineProps<{
  legend:string
  busy:boolean
  listingDisabled:boolean
  collectDisabled:boolean
  profiles:readonly Profile[]
  strategies:Record<string,Strategy[]>
  requiresStrategy?:(profile:Profile)=>boolean
  manageStrategies?:boolean
}>()

const selectedSteps = computed({
  get:()=>config.value.collection_steps ?? collectionStepOptions.filter(step=>step.id!=='ads').map(step=>step.id),
  set:(steps:CollectionStep[])=>{config.value.collection_steps=steps},
})
</script>

<template>
  <fieldset class="matrix-task-options" :disabled="busy">
    <legend>{{legend}}</legend>
    <div class="matrix-task-option">
      <label class="matrix-task-toggle">
        <input v-model="config.tasks" type="checkbox" value="listing.catalog" :disabled="listingDisabled">
        <span>1. 自动上品</span>
      </label>
      <div v-if="config.tasks.includes('listing.catalog')" class="matrix-task-settings">
        <label v-for="profile in profiles" :key="profile.key" class="matrix-task-field">
          马来西亚{{shopTypeLabel(profile.shopType)}}货盘策略（MYR）
          <select v-model="config.strategies[profile.key]" :required="requiresStrategy?.(profile)">
            <option :value="undefined">请选择货盘策略</option>
            <option v-for="strategy in strategies[profile.key]" :key="strategy.id" :value="strategy.id">
              {{strategy.name}} · {{strategy.link_count}} 链接 · {{strategy.sku_count}} SKU · {{strategy.price}}
            </option>
          </select>
        </label>
        <a v-if="manageStrategies" href="/supply?tab=strategies">管理货盘策略 ↗</a>
        <p v-else>执行后将使用所选货盘策略向 TikTok 提交商品。</p>
      </div>
    </div>
    <div class="matrix-task-option">
      <label class="matrix-task-toggle">
        <input v-model="config.tasks" type="checkbox" value="shop.collect" :disabled="collectDisabled">
        <span>2. 店铺采集</span>
      </label>
      <fieldset v-if="config.tasks.includes('shop.collect')" class="matrix-task-settings matrix-capture-settings">
        <legend class="matrix-task-sublegend">采集内容</legend>
        <label v-for="step in collectionStepOptions" :key="step.id" class="matrix-capture-toggle">
          <input v-model="selectedSteps" type="checkbox" :value="step.id">
          <span>{{step.label}}</span>
        </label>
        <SettlementRangePicker v-if="selectedSteps.includes('settlements')" v-model="config.settlement_range" />
        <AdRangePicker v-if="selectedSteps.includes('ads')" v-model="config.ad_range" />
        <p v-if="!selectedSteps.length" class="matrix-task-error" role="alert">请至少选择一项采集内容。</p>
      </fieldset>
    </div>
    <div class="matrix-task-option">
      <label class="matrix-task-toggle">
        <input v-model="config.tasks" type="checkbox" value="promotion.flash_sale.renew">
        <span>3. 秒杀续期</span>
      </label>
      <div v-if="config.tasks.includes('promotion.flash_sale.renew')" class="matrix-task-settings">
        <label class="matrix-task-field">
          临期阈值（小时）
          <input v-model.number="config.flash_sale.threshold_hours" type="number" min="6" max="36" required>
        </label>
        <p>可设置 6～36 小时。临期活动会先终止再重新创建，新活动持续 72 小时。</p>
      </div>
    </div>
  </fieldset>
</template>

<style scoped>
.matrix-task-options { display:grid; gap:8px; min-width:0; margin:0; padding:0; border:0 }
.matrix-task-options > legend { margin-bottom:8px; font-size:13px; font-weight:600 }
.matrix-task-option { min-width:0; border:1px solid var(--erp-border); border-radius:8px; background:#fff }
.matrix-task-option:has(.matrix-task-toggle > input:checked) { border-color:var(--erp-primary-border); background:var(--erp-surface-subtle) }
.matrix-task-toggle { display:flex; align-items:center; gap:9px; min-height:44px; padding:8px 12px; font-size:13px; font-weight:600; cursor:pointer }
.matrix-task-toggle:has(input:disabled) { opacity:.55; cursor:not-allowed }
.matrix-task-option input[type=checkbox] { flex:none; width:16px; height:16px; margin:0; accent-color:var(--erp-primary) }
.matrix-task-settings { display:grid; gap:10px; min-width:0; margin:0 12px 12px; padding:12px 0 0; border:0; border-top:1px solid var(--erp-border); font-size:12px }
.matrix-task-field { display:grid; gap:5px; min-width:0 }
.matrix-task-settings select, .matrix-task-settings input[type=number] { width:100%; min-width:0 }
.matrix-task-settings input[type=number] { max-width:128px }
.matrix-task-settings p { margin:0; color:#68758a; line-height:1.6 }
.matrix-capture-settings { display:flex; flex-wrap:wrap; gap:10px 18px; padding-top:0 }
.matrix-task-sublegend { padding:0 6px 0 0; margin-bottom:6px; color:#68758a }
.matrix-capture-toggle { display:inline-flex; align-items:center; gap:6px; min-height:28px; cursor:pointer }
.matrix-task-settings .matrix-task-error { flex-basis:100%; color:#ad343d }
</style>
