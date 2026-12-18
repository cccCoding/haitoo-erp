<script setup lang="ts">
import {computed} from 'vue'

defineProps<{label:string,disabled?:boolean}>()
const title=defineModel<string>({required:true})
const count=computed(()=>Array.from(title.value).length)
</script>

<template>
  <div class="title-field">
    <div class="grow" :data-text="title">
      <textarea v-model="title" class="title-input" :aria-label="label" :disabled="disabled" rows="2" maxlength="5000"></textarea>
    </div>
    <span class="count" :class="{warning:count>230}">{{count}} 个字符</span>
  </div>
</template>

<style scoped>
.title-field{min-width:0}
.grow{display:grid;grid-template-columns:minmax(0,1fr)}
.grow::after,.grow textarea{
  grid-area:1/1;box-sizing:border-box;width:100%;min-width:0;margin:0;padding:9px 10px;
  font:inherit;line-height:1.55;white-space:pre-wrap;overflow-wrap:anywhere;
  border:1px solid #dbe2ed;border-radius:8px;color:inherit;background:white
}
.grow::after{content:attr(data-text) " ";visibility:hidden;pointer-events:none}
.grow textarea{resize:none;overflow:hidden}
.grow textarea:focus{outline:2px solid #b8ccff;border-color:var(--erp-primary)}
.invalid .grow textarea{border-color:#d34b5f}
.count{display:block;text-align:right;color:#65758c;font-size:12px;font-variant-numeric:tabular-nums;margin-top:4px}
.count.warning{color:#b78500;font-weight:600}
</style>
