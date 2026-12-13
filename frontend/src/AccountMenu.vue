<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, useId, watch } from 'vue'
import { supplyExpiryInput } from './supply-catalog'

const props = defineProps<{
  name: string
  expiresAt?: number | null
  member?: { role: string; group?: string | null; code?: string | null; canEdit: boolean }
}>()
const emit = defineEmits<{ edit: []; logout: [] }>()

const root = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const panelId = useId()
const open = ref(false)
const now = ref(Date.now())
const dayMs = 24 * 60 * 60 * 1000
const accountName = computed(() => props.name.trim() || '我的账号')
const initial = computed(() => Array.from(accountName.value)[0]?.toLocaleUpperCase())
const expiry = computed(() => supplyExpiryInput(props.expiresAt))
const expiryDate = computed(() => expiry.value.split('T')[0].replace(/-/g, '/'))
const expiryTime = computed(() => expiry.value.split('T')[1] || '')
const remainingMs = computed(() => props.expiresAt == null ? null : props.expiresAt - now.value)
const nearExpiry = computed(() => remainingMs.value != null && remainingMs.value <= 7 * dayMs)
const remainingDays = computed(() => remainingMs.value == null ? null : Math.max(0, Math.ceil(remainingMs.value / dayMs)))
const tone = computed(() => {
  if (!expiry.value || remainingMs.value == null) return 'muted'
  if (remainingMs.value <= 0) return 'danger'
  if (nearExpiry.value) return 'warning'
  return 'success'
})
const expirySummary = computed(() => {
  const remaining = remainingMs.value
  if (!expiry.value || remaining == null) return '有效期暂不可用'
  if (remaining <= 0) return '货盘权限已到期'
  if (remaining < dayMs) return '货盘权限 24 小时内到期'
  if (nearExpiry.value) return `货盘权限 ${Math.ceil(remaining / dayMs)} 天后到期`
  return `有效期至 ${expiryDate.value}`
})
const statusLabel = computed(() => {
  if (tone.value === 'danger') return '已到期'
  if (tone.value === 'warning') return '即将到期'
  if (tone.value === 'muted') return '待确认'
  return '生效中'
})
const remainingHint = computed(() => {
  if (!expiry.value || remainingMs.value == null) return '请联系管理员确认权限'
  if (remainingMs.value <= 0) return '已到期，请联系管理员续期'
  const days = remainingDays.value ?? 0
  return days < 1 ? '剩余不足 1 天' : `剩余 ${days} 天`
})

function updateClock() { now.value = Date.now() }

function openSettings() {
  open.value = false
  trigger.value?.focus()
  emit('edit')
}

function toggle() {
  open.value = !open.value
  if (open.value) trigger.value?.focus()
}

function closeOutside(event: PointerEvent) {
  if (root.value && !event.composedPath().includes(root.value)) open.value = false
}

function closeOnFocusLeave(event: FocusEvent) {
  if (event.relatedTarget instanceof Node && !root.value?.contains(event.relatedTarget)) open.value = false
}

function closeOnEscape(event: KeyboardEvent) {
  if (!open.value) return
  event.preventDefault()
  event.stopPropagation()
  open.value = false
  trigger.value?.focus()
}

watch(open, (visible, _, onCleanup) => {
  if (!visible) return
  document.addEventListener('pointerdown', closeOutside, true)
  onCleanup(() => document.removeEventListener('pointerdown', closeOutside, true))
}, { flush: 'post' })

let clockTimer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  if (props.member) return
  clockTimer = setInterval(updateClock, 60_000)
  window.addEventListener('focus', updateClock)
})
onUnmounted(() => {
  clearInterval(clockTimer)
  window.removeEventListener('focus', updateClock)
})
</script>

<template>
  <div ref="root" class="account-menu" @focusout="closeOnFocusLeave" @keydown.esc="closeOnEscape">
    <button
      ref="trigger"
      type="button"
      class="account-trigger"
      :aria-expanded="open"
      :aria-controls="panelId"
      @click="toggle"
    >
      <span class="account-avatar" aria-hidden="true">{{ initial }}</span>
      <span class="account-copy">
        <strong class="account-name" :title="accountName">{{ accountName }}</strong>
        <span v-if="member" class="account-meta">
          <i class="account-dot member-dot" aria-hidden="true"></i>
          <span class="account-summary">{{ member.role.replace(/^普通/, '') }}</span>
        </span>
        <span v-else class="account-meta">
          <i class="account-dot" :class="`is-${tone}`" aria-hidden="true"></i>
          <span class="account-summary" :class="`is-${tone}`">{{ expirySummary }}</span>
        </span>
      </span>
      <span class="account-chevron" aria-hidden="true">
        <svg viewBox="0 0 16 16" width="16" height="16" fill="none">
          <path d="m4.5 6.25 3.5 3.5 3.5-3.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </span>
    </button>

    <Transition name="account-pop">
      <div v-show="open" :id="panelId" class="account-panel">
        <dl v-if="member && (member.group || member.code)" class="account-card member-details">
          <template v-if="member.group"><dt>所属组别</dt><dd>{{ member.group }}</dd></template>
          <template v-if="member.code"><dt>用户代码</dt><dd>{{ member.code }}</dd></template>
        </dl>
        <div v-else-if="!member" class="account-card">
          <span class="account-card-label">
            <svg viewBox="0 0 16 16" width="13" height="13" fill="none" aria-hidden="true">
              <rect x="2.15" y="3.35" width="11.7" height="10.5" rx="2.2" stroke="currentColor" stroke-width="1.25" />
              <path d="M5.4 2.15v2.4M10.6 2.15v2.4M2.4 6.6h11.2" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" />
            </svg>
            到期时间
          </span>
          <time v-if="expiry" class="account-card-value" :datetime="`${expiry}+08:00`">
            {{ expiryDate }}<small>{{ expiryTime }}</small>
          </time>
          <span v-else class="account-card-value">—</span>
          <span class="account-card-foot">
            <span class="account-pill" :class="`is-${tone}`"><i aria-hidden="true"></i>{{ statusLabel }}</span>
            <span class="account-remaining">{{ remainingHint }}</span>
          </span>
        </div>
        <button v-if="member?.canEdit" type="button" class="account-action edit-button" @click="openSettings">
          <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
            <circle cx="10" cy="6" r="3.25" />
            <path d="M3.5 17a6.5 6.5 0 0 1 13 0" stroke-linecap="round" />
          </svg>
          <span>账号设置</span>
        </button>
        <button type="button" class="account-action logout-button" @click="emit('logout')">
          <svg viewBox="0 0 20 20" width="16" height="16" fill="none" aria-hidden="true">
            <path d="M12.4 6.6V5.1c0-1-.8-1.85-1.8-1.85H6c-1 0-1.8.84-1.8 1.85v9.8c0 1 .8 1.85 1.8 1.85h4.6c1 0 1.8-.84 1.8-1.85v-1.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
            <path d="M9.1 10h7.6m0 0-2.5-2.5M16.7 10l-2.5 2.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          <span>退出登录</span>
        </button>
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.account-menu { position:relative; flex:0 1 auto; min-width:0; max-width:100%; }
.account-trigger {
  display:flex; align-items:center; gap:10px; width:260px; max-width:100%; min-height:56px; padding:7px 10px 7px 8px;
  border:1px solid var(--erp-border); border-radius:14px; background:var(--erp-surface); text-align:start;
  box-shadow:0 1px 2px rgb(var(--erp-shadow-rgb) / 4%);
  transition:border-color .16s ease, box-shadow .16s ease, background-color .16s ease;
}
.account-trigger:hover {
  border-color:var(--erp-primary-border); background:#fff;
  box-shadow:0 6px 18px -8px rgb(var(--erp-shadow-rgb) / 26%);
}
.account-trigger[aria-expanded='true'] {
  border-color:var(--erp-primary-border);
  box-shadow:0 0 0 3px color-mix(in srgb, var(--erp-primary) 8%, transparent), 0 6px 18px -8px rgb(var(--erp-shadow-rgb) / 22%);
}
.account-trigger:focus-visible,.account-action:focus-visible { outline:2px solid var(--erp-primary); outline-offset:2px; }
.account-avatar {
  display:grid; place-items:center; width:36px; height:36px; flex:none; border-radius:50%;
  background:linear-gradient(135deg, #dbe8ff, #eef4ff); color:var(--erp-primary-hover);
  box-shadow:inset 0 0 0 1px rgb(36 86 232 / 10%);
  font-size:14px; font-weight:700; line-height:1;
}
.account-copy { display:grid; gap:3px; flex:1; min-width:0; }
.account-name {
  max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
  color:var(--erp-text); font-size:14px; font-weight:600; line-height:1.3;
}
.account-meta { display:flex; align-items:center; gap:6px; min-width:0; }
.account-dot { width:6px; height:6px; flex:none; border-radius:50%; background:#28895d; }
.account-dot.is-warning { background:#d97706; }
.account-dot.is-danger { background:#d24662; }
.account-dot.is-muted { background:#94a3b8; }
.account-summary {
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
  color:var(--erp-muted); font-size:12px; line-height:1.4; font-variant-numeric:tabular-nums;
}
.account-summary.is-warning { color:#805009; }
.account-summary.is-danger { color:#b7475d; }
.account-chevron {
  display:grid; place-items:center; width:24px; height:24px; flex:none; border-radius:50%;
  color:#8a97ab; transition:transform .18s ease, color .16s ease, background-color .16s ease;
}
.account-trigger:hover .account-chevron { background:var(--erp-surface-subtle); color:var(--erp-text-secondary); }
.account-trigger[aria-expanded='true'] .account-chevron { transform:rotate(180deg); }
.account-panel {
  position:absolute; z-index:30; top:calc(100% + 10px); inset-inline:0;
  padding:8px; border:1px solid var(--erp-border); border-radius:14px; background:var(--erp-surface);
  box-shadow:0 18px 36px -14px rgb(var(--erp-shadow-rgb) / 24%), 0 2px 8px rgb(var(--erp-shadow-rgb) / 5%);
  transform-origin:top right;
}
.account-pop-enter-active,.account-pop-leave-active { transition:opacity .15s ease, transform .15s ease; }
.account-pop-enter-from,.account-pop-leave-to { opacity:0; transform:translateY(-4px) scale(.985); }
.account-card {
  display:grid; gap:7px; padding:12px 13px 11px; border-radius:10px;
  background:var(--erp-surface-subtle); box-shadow:inset 0 0 0 1px rgb(var(--erp-shadow-rgb) / 4%);
}
.account-card-label {
  display:flex; align-items:center; gap:6px;
  color:var(--erp-muted); font-size:11px; font-weight:500; line-height:1.4;
}
.account-card-label svg { flex:none; opacity:.75; }
.account-card-value {
  display:flex; align-items:baseline; flex-wrap:wrap; gap:6px;
  color:var(--erp-text); font-size:17px; font-weight:650; line-height:1.25; letter-spacing:-.01em;
  font-variant-numeric:tabular-nums;
}
.account-card-value small { color:var(--erp-muted); font-size:11px; font-weight:500; letter-spacing:0; }
.account-card-foot { display:flex; align-items:center; flex-wrap:wrap; gap:6px 8px; margin-top:1px; }
.account-pill {
  display:inline-flex; align-items:center; gap:5px; padding:2px 7px 2px 6px; border-radius:999px;
  background:#eaf7f0; color:#16734d; font-size:11px; font-weight:600; line-height:1.4;
}
.account-pill i { width:5px; height:5px; border-radius:50%; background:currentColor; }
.account-pill.is-warning { background:#fff2df; color:#805009; }
.account-pill.is-danger { background:#fff0f2; color:#b7475d; }
.account-pill.is-muted { background:var(--erp-fill); color:var(--erp-muted); }
.account-remaining { color:var(--erp-muted); font-size:11px; line-height:1.4; }
.member-dot { background:var(--erp-primary); }
.edit-button:hover { background:#eaf1ff; color:var(--erp-primary-hover); }
.member-details {
  grid-template-columns:auto minmax(0,1fr); gap:10px 12px; margin:0; line-height:1.5;
  font-size:12px; color:var(--erp-muted);
}
.member-details dd { margin:0; text-align:end; font-weight:600; color:var(--erp-text); overflow-wrap:anywhere; }
.account-action {
  display:flex; align-items:center; gap:8px; width:100%; min-height:40px; margin-top:4px; padding:8px 10px;
  border-radius:8px; color:var(--erp-text-secondary); font-size:13px; font-weight:500; text-align:start;
  transition:background-color .14s ease, color .14s ease;
}
.account-action svg { flex:none; color:var(--erp-muted); transition:color .14s ease; }
.logout-button:hover { background:#fff0f2; color:#b7475d; }
.logout-button:hover svg { color:#b7475d; }
@media (max-width:560px) {
  .account-trigger { width:auto; min-height:50px; gap:8px; padding:6px 8px 6px 6px; border-radius:12px; }
  .account-avatar { width:32px; height:32px; font-size:13px; }
  .account-name { font-size:13px; }
  .account-summary { font-size:11px; }
  .account-panel { inset-inline:auto 0; width:min(280px, calc(100vw - 24px)); }
}
@media (prefers-reduced-motion: reduce) {
  .account-trigger,.account-chevron,.account-pop-enter-active,.account-pop-leave-active,.account-action,.account-action svg { transition:none; }
}
</style>
