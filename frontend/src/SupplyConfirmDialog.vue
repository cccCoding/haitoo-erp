<script setup lang="ts">
import { useId } from 'vue'
import { dialogFocus as vDialogFocus } from './dialog-focus'

const props = defineProps<{
  title: string
  summary: string
  effect?: string
  confirmLabel: string
  busy: boolean
  danger?: boolean
}>()
const emit = defineEmits<{ cancel: []; confirm: [] }>()
const id = useId()
function close() {
  if (!props.busy) emit('cancel')
}
</script>

<template>
  <div class="modal-backdrop" @click.self="close">
    <section v-dialog-focus="{ close, busy }" class="modal-card supply-confirm" role="alertdialog"
      aria-modal="true" :aria-labelledby="id" :aria-describedby="id + '-details'">
      <button type="button" class="modal-close" :disabled="busy" aria-label="关闭弹窗" @click="close">×</button>
      <h2 :id="id">{{ title }}</h2>
      <div :id="id + '-details'">
        <p>{{ summary }}</p>
        <p v-if="effect" class="effect">{{ effect }}</p>
      </div>
      <div class="modal-actions">
        <button type="button" class="secondary" :disabled="busy" @click="close">取消</button>
        <button type="button" :class="danger ? 'confirm-danger' : 'primary'" :disabled="busy" @click="emit('confirm')">
          {{ busy ? '提交中…' : confirmLabel }}
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.supply-confirm{position:relative;width:min(420px,calc(100vw - 32px));padding:24px;border-radius:16px;overflow-wrap:anywhere}
.supply-confirm h2{margin:0 36px 18px 0;font-size:19px}
.supply-confirm p{margin:8px 0;font-size:14px;line-height:1.65}
.effect{color:var(--erp-muted)}
.modal-actions{display:flex;justify-content:flex-end;gap:10px;margin-top:22px}
.supply-confirm button.confirm-danger{background:#b42318;color:white;border-color:transparent;border-radius:10px}
.supply-confirm button.confirm-danger:hover:not(:disabled){background:#912018}
</style>
