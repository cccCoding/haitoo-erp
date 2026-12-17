<script setup lang="ts">
import { computed } from 'vue'
import SearchableSelect from './SearchableSelect.vue'
import { categorySiteLabel } from './category-sites'
import { tiktokAttributeMode, tiktokAttributePlaceholder, tiktokCatalogTypeLabel } from './exportOptions'
import type { ShippingInsurance } from './tiktok-export'

const props = defineProps<{platform:'tiktok'|'shopee', options:any, catalogs:any[]}>()
const emit = defineEmits<{catalog:[],category:[]}>()
const catalogId = defineModel<number|null>('catalogId',{required:true})
const category = defineModel<string>('category',{required:true})
const price = defineModel<number|null>('price',{required:true})
const quantity = defineModel<number>('quantity',{required:true})
const cod = defineModel<'Y'|'N'>('cod')
const insurance = defineModel<ShippingInsurance|null>('insurance')
const attributes = defineModel<Record<string,string>>('attributes',{default:()=>({})})
const channels = defineModel<string[]>('channels',{default:()=>[]})
const tk = computed(()=>props.platform==='tiktok')
const fields = computed(()=>props.options?.attributes_by_category?.[category.value] || [])
function changeCategory(value:string|number|null){
  const next=String(value??'')
  if(next===category.value)return
  category.value=next
  emit('category')
}
</script>

<template>
  <section class="tiktok-export-grid">
    <label>{{tk?'类目库 / 店铺类型':'Shopee 类目库'}} <b class="required">*</b>
      <select v-model="catalogId" @change="emit('catalog')">
        <option :value="null" disabled>请选择类目库</option>
        <option v-for="c in catalogs" :key="c.id" :value="c.id">{{c.name}}{{tk?'（'+tiktokCatalogTypeLabel(c.template_type)+' · '+categorySiteLabel(c.site)+'）':''}}</option>
      </select>
    </label>
    <div class="export-field">商品类目 <b class="required">*</b>
      <SearchableSelect :model-value="category" :options="options?.categories || []" :value-key="tk?'name':'id'" label-key="name"
        placeholder="请选择商品类目" search-placeholder="搜索类目名称，空格分隔多个关键词" @change="changeCategory"/>
    </div>
    <label>默认售价 <b class="required">*</b>
      <input v-model.number="price" type="number" :min="tk?0.01:0.10" :max="tk?999999:1000000000" step="0.01" placeholder="请输入售价"/>
    </label>
    <label>默认库存 <b class="required">*</b>
      <input v-model.number="quantity" type="number" min="0" :max="tk?999999:10000000" step="1"/>
    </label>
    <label v-if="tk && options?.capabilities?.supports_cod !== false">货到付款（COD） <b class="required">*</b>
      <select v-model="cod"><option value="Y">Y</option><option value="N">N</option></select>
    </label>
    <label v-if="tk && options?.capabilities?.supports_shipping_insurance">运输保险（Shipping insurance） <b class="required">*</b>
      <select v-model="insurance"><option v-for="v in options.shipping_insurance_options" :key="v" :value="v">{{v}}</option></select>
      <small>仅适用于 Tokopedia，默认 Optional。</small>
    </label>
  </section>
  <section v-if="tk && fields.length" class="tiktok-attribute-section">
    <h3>类目属性</h3>
    <p>直接输入属性值。选择型属性仅支持模板中的选项。</p>
    <div class="tiktok-export-grid">
      <label v-for="field in fields" :key="field.field">
        <span class="tiktok-attribute-label">{{field.label}} <b v-if="field.required" class="required">*</b><small class="multi-value-hint">{{tiktokAttributeMode(field)}}</small></span>
        <input v-model="attributes[field.field]" type="text" maxlength="500" :placeholder="tiktokAttributePlaceholder(field)"/>
        <small v-if="field.options?.length" class="tiktok-supported-values">支持值：{{field.options.join('、')}}</small>
        <small v-else class="tiktok-supported-values">请根据商品实际信息手动填写。</small>
      </label>
    </div>
  </section>
  <section v-if="!tk" class="tiktok-attribute-section">
    <h3>物流渠道 <b class="required">*</b></h3>
    <p>至少选择一个渠道，导出时所选渠道写为 {{options?.shipping_channels?.[0]?.on_value || 'On'}}，其余写为 {{options?.shipping_channels?.[0]?.off_value || 'Off'}}。</p>
    <div class="shopee-channel-options">
      <label v-for="channel in options?.shipping_channels || []" :key="channel.field"><input v-model="channels" type="checkbox" :value="channel.field"/>{{channel.name}}</label>
    </div>
  </section>
</template>
