<script setup lang="ts">
import TkTitleInput from './TkTitleInput.vue'
import {computed,reactive,ref} from 'vue'
import {batchLimit,createDraft,movePicture,selectedEdit,
  type DragSource,type EditResult,type Field,type Product} from './tkBatchEdit'

const props=defineProps<{items:Product[]}>()
const emit=defineEmits<{save:[rows:EditResult[]],close:[],preview:[url:string,label:string]}>()
const names={title:'标题',gallery:'轮播图',sku:'SKU 图'}
const field=ref<Field>('title')
const groups=computed(()=>field.value==='title'?[]:[field.value])
const rows=props.items.map(item=>{
  const draft=reactive(createDraft(item))
  const result=computed(()=>selectedEdit(item,draft,field.value))
  return {item,draft,result}
})
const changes=computed(()=>rows.map(row=>row.result.value).filter(row=>row.changed))
const warning=computed(()=>rows.some(row=>row.result.value.error)?'请修正标红的商品':changes.value.length?'':'暂无修改')

const drag=ref<DragSource>()
const target=ref<number>()
function start(event:DragEvent,source:DragSource){
  if(!event.dataTransfer)return
  event.dataTransfer.effectAllowed='move'
  event.dataTransfer.setData('text/plain',String(source.index))
  drag.value=source
}
function over(event:DragEvent,to:DragSource,picId:number){
  if(drag.value?.id!==to.id||drag.value.key!==to.key)return
  event.preventDefault()
  target.value=picId
}
function end(){
  drag.value=undefined
  target.value=undefined
}
</script>

<template>
  <div class="editor">
    <header><h2>批量修改</h2><span>已选 {{rows.length}} / {{batchLimit}} 件商品</span></header>
    <div class="choices">
      <label v-for="(name,key) in names" :key="key" :class="{active:field===key}">
        <input type="radio" name="tk-edit-field" v-model="field" :value="key">{{name}}
      </label>
    </div>
    <div :key="field" class="list">
      <div class="grid heading"><span>商品 ID</span><span>{{field==='title'?'商品标题':names[field]}}<small v-if="field!=='title'">同一商品内可跨行拖动排序，每组至少保留一张{{field==='sku'?'，移除 SKU 图会移除对应规格':''}}</small></span></div>
      <article class="grid" v-for="({item,draft,result},i) in rows" :key="item.id" :class="{invalid:result.value.error}">
        <div class="identity"><span>{{i+1}}</span>{{item.product_id}}
          <button v-if="result.value.changed||result.value.error" class="text-btn" @click="Object.assign(draft,{[field]:createDraft(item)[field]})">还原本行</button>
        </div>
        <div class="content">
          <TkTitleInput v-if="field==='title'" v-model="draft.title" :label="item.product_id+' 标题'"/>
          <span v-if="result.value.error" role="alert">{{result.value.error}}</span>
          <template v-for="key in groups" :key="key">
            <div class="strip">
              <strong>{{names[key]}}<small>{{draft[key].length}} 张</small></strong>
              <div class="pictures">
                <div v-for="(pic,index) in draft[key]" :key="pic.id" class="pic"
                  :class="{target:target===pic.id,dragging:drag?.id===item.id&&drag.key===key&&drag.index===index}"
                  :draggable="draft[key].length>1" @dragstart="start($event,{id:item.id,key,index})" @dragend="end"
                  @dragover="over($event,{id:item.id,key,index},pic.id)" @dragleave="target=undefined"
                  @drop.prevent="drag&&movePicture(draft,drag,{id:item.id,key,index});end()">
                  <button class="thumb" title="查看大图" @click="emit('preview',pic.url,names[key]+(index+1))">
                    <img draggable="false" loading="lazy" referrerpolicy="no-referrer" :src="pic.url" :alt="names[key]+(index+1)">
                    <span>{{key==='gallery'&&!index?'主图':index+1}}</span>
                  </button>
                  <button class="remove" :disabled="draft[key].length===1" :aria-label="'移除'+names[key]+(index+1)" @click="draft[key].splice(index,1)">移除</button>
                </div>
              </div>
            </div>
          </template>
        </div>
      </article>
    </div>
    <footer>
      <span role="status">{{warning||'仅保存当前选项，关联草稿保持不变'}}</span>
      <button class="secondary" @click="emit('close')">取消</button>
      <button class="primary" :disabled="!!warning" @click="emit('save',changes)">确认修改 {{changes.length}} 件</button>
    </footer>
  </div>
</template>

<style scoped>
.editor{display:flex;flex-direction:column;min-height:0;max-height:90vh;color:#283850}
header,.choices,footer,.identity,.strip,.pictures{display:flex;align-items:center;gap:10px}
header,.choices,footer{flex:none;padding:14px 24px;flex-wrap:wrap}
header{padding-top:20px;padding-bottom:4px}
header h2{margin:0;font-size:18px;color:#19263b}
header span,footer span,.heading,.strip strong{color:#63758e}
.choices label{display:inline-flex;align-items:center;gap:7px;padding:8px 14px;border:1px solid #dce3ed;border-radius:8px;margin:0;cursor:pointer}
.choices label.active{border-color:#99b5f8;background:var(--erp-primary-soft);color:var(--erp-primary)}
.choices label input[type=radio]{margin:0;width:15px;height:15px;padding:0;accent-color:var(--erp-primary);cursor:pointer}
.editor .text-btn{background:none;border:0;padding:3px;margin:0;font:inherit;color:var(--erp-primary);cursor:pointer}
.text-btn:hover{text-decoration:underline}
[role=alert]{color:#b33434}
.list{overflow:auto;min-height:0;overscroll-behavior:contain;border-top:1px solid #e5eaf1}
.grid{display:grid;grid-template-columns:190px minmax(0,1fr);align-items:center;gap:16px;padding:11px 24px}
.heading{background:#f5f7fb;position:sticky;top:0;z-index:2;font-weight:600}
.heading small{margin-left:16px;font-weight:400;font-size:12px}
article{border-top:1px solid #edf0f5;content-visibility:auto;contain-intrinsic-height:auto 60px}
article:hover{background:#fafbff}
.identity{font-size:12px;flex-wrap:wrap;gap:5px 8px;font-variant-numeric:tabular-nums}
.identity span{color:#78879b;min-width:24px;text-align:center;background:#edf2fa;border-radius:5px;padding:3px}
.identity .text-btn{margin-left:30px;font-size:12px}
.content{display:grid;grid-template-columns:minmax(0,1fr);gap:6px}
.strip{align-items:flex-start}
.strip strong{flex:none;font-size:12px;width:44px;margin-top:7px}
.strip small{display:block;font-weight:400;margin-top:4px;font-size:12px}
.pictures{flex:1;flex-wrap:wrap;min-width:0;padding:7px 3px;gap:10px 14px}
.pic{position:relative;flex:none;border-radius:8px}
.editor .thumb{position:relative;display:block;padding:0;margin:0;border:1px solid #e1e7f0;border-radius:8px;overflow:hidden;background:white;cursor:zoom-in}
.pic[draggable=true] .thumb{cursor:grab}
.thumb img{display:block;width:72px;height:72px;object-fit:contain;pointer-events:none}
.thumb span{position:absolute;bottom:0;left:0;padding:2px 5px;border-radius:0 5px 0 0;background:#22324ac9;color:white;font-size:11px;pointer-events:none}
.editor .remove{display:block;width:100%;border:0;padding:5px 0;margin:3px 0 0;background:none;color:#b33434;font:inherit;font-size:12px;cursor:pointer}
.remove:enabled:hover{text-decoration:underline}
.remove:disabled{color:#8997aa;cursor:default}
.target{outline:2px solid var(--erp-primary)}
.dragging{opacity:.45}
footer{justify-content:flex-end;border-top:1px solid #e5eaf1}
footer span{margin-right:auto}
@media(max-width:760px){
  .grid{grid-template-columns:minmax(0,1fr);gap:6px;padding:10px 14px}
  .heading span:first-child{display:none}
  header,.choices,footer{padding:10px 14px}
}
</style>
