<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch, nextTick } from 'vue'
import axios from 'axios'
import { dialogFocus as vDialogFocus } from './dialog-focus'

const props = defineProps<{token: string; companies: {id:number; name:string}[]}>()
const labels = {uploading: '上传未完成', draft: '草稿', test: '测试中', stable: '稳定版', withdrawn: '已撤回'}
type Stage = keyof typeof labels
type Target = {version:string; platform:string; arch:string; distribution?:string}
type Release = Target & {
  id:number; stage:Stage; revision:number; test_agent_ids:number[]
  manifest:{distribution?:string; installer:{filename:string; size:number}; sha256:string; size:number}
  history:{actor_id:number; action:string; at:string; test_agent_ids?:number[]}[]
}
type Device = {id:number; name:string; version:string; online:boolean; is_active:boolean}
const titles = {upload:'上传新版本', detail:'版本详情', stable:'发布稳定版', withdrawn:'撤回版本', test:'选择测试设备'}
type Mode = keyof typeof titles
const mode = ref<Mode | null>(null), current = ref<Release>()
const percent = ref(0), replacing = ref<File>()

const emit = defineEmits<{unauthorized: []}>()
const api = axios.create({baseURL: import.meta.env.VITE_API_URL || 'http://localhost:8001'})
const rows = ref<Release[]>([]), manifest = ref(''), artifact = ref<File | null>(null), installer = ref<File | null>(null)
const busy = ref(false), loaded = ref(false), error = ref(''), notice = ref('')
const uploadProgress = ref('')
const selectedFiles = ref<File[]>([]), manifestFile = ref<File | null>(null)
const releaseInfo = ref<Target | null>(null)
const fileInput = ref<HTMLInputElement | null>(null), dragDepth = ref(0)
const ready = computed(() => !!manifest.value && !!artifact.value && !!installer.value)
const fileSummary = computed(() => [
  {label: '签名清单', file: manifestFile.value},
  {label: '完整更新包', file: artifact.value},
  {label: '首次安装包', file: installer.value},
])
function clearFiles() {
  replacing.value = undefined
  selectedFiles.value = []; manifestFile.value = null; manifest.value = ''
  artifact.value = null; installer.value = null; releaseInfo.value = null
  error.value = ''; notice.value = ''; dragDepth.value = 0
  if (fileInput.value) fileInput.value.value = ''
}
async function selectFiles(files: File[], previous?: File) {
  if (busy.value || !files.length) return
  await perform(async () => {
    // 同名文件可重新选择；缺少的文件可继续补入。
    const combined = new Map(selectedFiles.value.filter(file => file !== previous).map(file => [file.name, file]))
    if (previous && files.some(file => combined.has(file.name))) throw new Error('该文件已在其他位置，请重新选择。')
    if (previous && previous === manifestFile.value && !/\.json$/i.test(files[0].name)) throw new Error('请使用 JSON 签名清单替换。')
    for (const file of files) combined.set(file.name, file)
    const all = [...combined.values()]
    if (all.length > 3) throw new Error('每次只上传一个系统和架构的三个文件。请重新选择。')
    if (all.some(file => !/\.(json|zip|exe|dmg)$/i.test(file.name))) throw new Error('仅支持 JSON 清单、ZIP 更新包及 EXE / DMG / ZIP 安装包。请重新选择。')
    const manifests = all.filter(file => /\.json$/i.test(file.name))
    if (manifests.length > 1) throw new Error('只能选择一份签名清单。请重新选择。')
    if (!manifests.length && all.length === 3) throw new Error('三个文件中必须包含一份 JSON 签名清单。')
    if (!manifests.length) { selectedFiles.value = all; notice.value = '已选择文件，请补入对应的 manifest.json 签名清单。'; return }
    const jsonFile = manifests[0]!
    if (jsonFile.size > 3 * 1024 * 1024) throw new Error('签名清单超过 3 MB，请检查文件是否正确。')
    const content = await jsonFile.text()
    let parsed: any
    try { parsed = JSON.parse(content.replace(/^\uFEFF/, '')) } catch { throw new Error('签名清单不是有效的 JSON，请重新选择构建生成的 manifest.json。') }
    if (!parsed || parsed.kind !== 'agent' || !/^\d+\.\d+\.\d+$/.test(parsed.version) ||
        !['windows/x64', 'macos/arm64', 'macos/x64'].includes(`${parsed.platform}/${parsed.arch}`) ||
        typeof parsed.installer?.filename !== 'string' || !Number.isSafeInteger(parsed.size) || parsed.size <= 0 ||
        !Number.isSafeInteger(parsed.installer.size) || parsed.installer.size <= 0) {
      throw new Error('清单缺少有效的连接器版本、系统、架构或安装包信息，请使用构建生成的签名清单。')
    }
    const binaries = all.filter(file => file !== jsonFile)
    const installFile = binaries.find(file => file.name === parsed.installer.filename)
    const updateFiles = binaries.filter(file => file !== installFile)
    if (updateFiles.length > 1) throw new Error(`未找到清单对应的首次安装包：${parsed.installer.filename}。请重新选择。`)
    const updateFile = updateFiles[0]
    if (updateFile && !/\.zip$/i.test(updateFile.name)) throw new Error('完整更新包必须是 ZIP 文件，请重新选择。')
    if (installFile && installFile.size !== parsed.installer.size) throw new Error('首次安装包大小与清单不一致，请选择同一次构建生成的文件。')
    if (updateFile && updateFile.size !== parsed.size) throw new Error('完整更新包大小与清单不一致，请选择同一次构建生成的文件。')
    if (current.value && ['version','platform','arch'].some(key => parsed[key] !== current.value![key as keyof Target]))
      throw new Error('请使用该版本原来的签名清单和文件。')
    selectedFiles.value = all
    manifestFile.value = jsonFile; manifest.value = content.replace(/^\uFEFF/, '')
    installer.value = installFile || null; artifact.value = updateFile || null
    releaseInfo.value = parsed
  })
}
async function chooseFiles(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  await selectFiles(files, replacing.value)
}
async function dropFiles(event: DragEvent) {
  dragDepth.value = 0
  await selectFiles(Array.from(event.dataTransfer?.files || []))
}
const auth = () => ({headers: {Authorization: `Bearer ${props.token}`}})
async function perform(fn: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await fn() } catch (e: any) {
    if (e.response?.status === 401) emit('unauthorized')
    error.value = typeof e.response?.data?.detail === 'string' ? e.response.data.detail : (e.message === 'Network Error' ? '网络请求失败，请检查连接后重试。' : e.message || '请求失败，请重试')
  } finally {busy.value = false; uploadProgress.value = ''}
}
async function load() {
  rows.value = (await api.get('/admin/connector-releases', auth())).data

  loaded.value = true
}
async function refresh() { await perform(load) }
async function upload() {
  await perform(async () => {
    if (!ready.value || !artifact.value || !installer.value) throw new Error('请先选择同一次构建生成的三个文件。')
    const parsed = JSON.parse(manifest.value)
    if (installer.value.name !== parsed.installer?.filename) throw new Error('请选择与清单一致的首次安装包')
    percent.value = 0; uploadProgress.value = '正在准备上传'
    const {data: pending} = await api.post('/admin/connector-releases/uploads', parsed, auth())
    if (pending.uploads) {
      const total = artifact.value.size + installer.value.size
      let sent = 0
      for (const [kind, file] of [['update', artifact.value], ['installer', installer.value]] as const) {
        uploadProgress.value = kind === 'update' ? '正在上传更新包' : '正在上传安装包'
        await axios.put(pending.uploads[kind], file, {headers: {'Content-Type':'application/octet-stream'},
          onUploadProgress: event => {percent.value = Math.min(100, Math.round((sent + event.loaded) * 100 / total))}})
        sent += file.size
      }
      uploadProgress.value = '正在校验并归档'
      await api.post(`/admin/connector-releases/${pending.id}/complete`, {}, auth())
    }
    reset()
    await finish(pending.id, pending.uploads ? '上传成功，已保存为草稿' : '该版本已存在，发布状态未变')
  })
}

const platform = ref(''), arch = ref(''), stage = ref(''), query = ref('')
const matches = computed(() => rows.value.filter(r =>
  (!platform.value || r.platform === platform.value) && (!arch.value || r.arch === arch.value)
  && (!stage.value || r.stage === stage.value) && r.version.includes(query.value.trim())))
function reset() { platform.value = arch.value = stage.value = query.value = '' }
const systems = {windows:'Windows', macos:'macOS'}
const architecture = (r:Target) => r.arch === 'arm64' ? 'Apple 芯片' : r.platform === 'macos' ? 'Intel' : 'x64'
const edition = (distribution?:string) => distribution === 'internal' ? '内部 ZIP' : '正式签名版'
const target = (r:Target) => [r.platform === 'windows' ? 'Windows' : 'macOS', architecture(r)].join(' · ')
const size = (bytes:number) => (bytes / 1048576).toFixed(2) + ' MB'
const date = (at?:string) => at ? new Date(at+'Z').toLocaleString('zh-CN',{hour12:false}) : '—'
const actions:Record<string,string> = {...labels, prepare_upload:'开始上传', upload_verified:'校验通过', upload:'上传草稿', stable:'发布稳定版', test:'设置测试设备'}
const stable = computed(() => {
  const groups = new Map<string,Release>()
  for (const r of rows.value) {
    if (r.stage !== 'stable') continue
    const key = target(r) + edition(r.manifest.distribution)
    const old = groups.get(key)
    if (!old || r.version.localeCompare(old.version,'en',{numeric:true}) > 0) groups.set(key,r)
  }
  return [...groups.values()]
})

const selected = ref<number[]>([]), company = ref<number>(), keyword = ref('')
const devices = ref<Device[]>([]), fetching = ref(false), deviceError = ref('')
const visibleDevices = computed(() => devices.value.filter(d =>
  (d.name+' #'+d.id).toLowerCase().includes(keyword.value.trim().toLowerCase())))
async function fetchDevices() {
  const id = company.value
  devices.value = []; deviceError.value = ''
  if (!id) return
  fetching.value = true
  try {
    const {data} = await api.get('/admin/matrix/companies/'+id+'/devices',auth())
    if (company.value === id) devices.value = data.items.filter((d:Device) => d.is_active && d.version !== '协议4')
  } catch (e:any) {
    if (e.response?.status === 401) emit('unauthorized')
    if (company.value === id) deviceError.value = '无法加载设备'
  } finally { if (company.value === id) fetching.value = false }
}
watch(company,fetchDevices)
const highlighted = ref<number>()
let timer:ReturnType<typeof setTimeout>
onUnmounted(() => clearTimeout(timer))
function open(type:Mode, row?:Release) {
  clearTimeout(timer)
  highlighted.value = undefined
  clearFiles()
  mode.value = type; current.value = row
  if (type === 'test') {
    selected.value = [...(row?.test_agent_ids || [])]
    keyword.value = ''
    company.value = props.companies[0]?.id
  }
}
function close() {
  if (busy.value) return
  mode.value = null; company.value = undefined
  clearFiles()
}
async function finish(id:number, message:string) {
  mode.value = null; company.value = undefined
  clearFiles()
  highlighted.value = id; notice.value = message
  timer = setTimeout(() => { notice.value = ''; highlighted.value = undefined },4500)
  loaded.value = false
  await load()
  await nextTick()
  document.getElementById('release-'+id)?.scrollIntoView({block:'nearest'})
}
async function submit() {
  if (mode.value === 'upload') return upload()
  const row = current.value, next = mode.value
  if (!row || !next || next === 'detail') return
  await perform(async () => {
    await api.put('/admin/connector-releases/'+row.id+'/stage', {
      stage: next, revision: row.revision, test_agent_ids: next === 'test' ? selected.value : []
    },auth())
    await finish(row.id, row.version + ' · ' + ({test:'测试设备已保存',stable:'已发布稳定版',withdrawn:'已撤回'})[next])
  })
}
function pick(file?:File) {
  replacing.value = file
  if (fileInput.value) {
    fileInput.value.multiple = !file
    fileInput.value.click()
  }
}
const copied = ref('')
async function copyHash() {
  try { await navigator.clipboard.writeText(current.value!.manifest.sha256); copied.value = '已复制' }
  catch { copied.value = '请手动复制' }
}
watch(mode, async (next, previous) => {
  copied.value = ''
  if (previous === 'detail' && next) {
    await nextTick()
    document.querySelector<HTMLButtonElement>('.release-mask footer .secondary')?.focus()
  }
})
onMounted(refresh)
defineExpose({refresh})
</script>

<template>
  <div class="releases">
    <header class="line">
      <div class="group"><h2>连接器版本</h2><span class="badge test">全平台</span></div>
      <div class="group">
        <button class="primary" :disabled="busy" @click="open('upload')">＋ 上传新版本</button>
      </div>
    </header>
    <p v-if="error && !mode" role="alert">{{error}} <button class="link" :disabled="busy" @click="refresh">重新加载</button></p>
    <div v-if="notice && !mode" class="feedback" role="status">{{notice}}</div>
    <p v-if="!loaded" class="panel empty">{{busy ? '正在加载版本…' : '未能加载版本，请刷新重试。'}}</p>
    <template v-else>
      <p v-if="rows.length >= 200">仅展示最近 200 条记录，稳定版概览也限于这些记录。</p>
      <div class="overview">
        <section v-for="(name,key) in systems" :key="key" class="panel summary">
          <div class="group">
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
              <path v-if="key==='windows'" d="M3 5L21 2V22L3 19Z M11 4V20 M3 12H21"/>
              <path v-else d="M4 17V5Q4 4 5 4H19Q20 4 20 5V17 M1 17H23L21 20H3Z"/>
            </svg>
            <h3>{{name}}</h3><span class="muted">最新稳定版</span>
          </div>
          <button :disabled="busy" v-for="r in stable.filter(item=>item.platform===key)" :key="r.id" class="version line" @click="open('detail',r)">
            <strong>{{r.version}}</strong><span>{{architecture(r)}} · {{edition(r.manifest.distribution)}}　›</span>
          </button>
          <p v-if="!stable.some(item=>item.platform===key)">暂无稳定版</p>
        </section>
      </div>
      <section class="panel records">
        <div class="line">
          <h3>发布记录 <small>{{matches.length}}</small></h3>
          <div class="group filters">
            <select v-model="platform" aria-label="操作系统"><option value="">全部系统</option><option v-for="(name,key) in systems" :key="key" :value="key">{{name}}</option></select>
            <select v-model="arch" aria-label="架构"><option value="">全部架构</option><option value="x64">Intel / x64</option><option value="arm64">Apple 芯片</option></select>
            <select v-model="stage" aria-label="发布状态"><option value="">全部状态</option><option v-for="(name,key) in labels" :key="key" :value="key">{{name}}</option></select>
            <input v-model="query" type="search" placeholder="搜索版本号" aria-label="搜索版本号">
            <button class="link" @click="reset">重置</button>
          </div>
        </div>
        <div v-if="matches.length" class="scroll">
          <table>
            <thead><tr><th>版本号</th><th>系统 / 架构</th><th>分发类型</th><th>状态</th><th>最近操作时间</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="r in matches" :id="'release-'+r.id" :key="r.id" :class="{highlight:r.id===highlighted}">
                <td><b>{{r.version}}</b></td><td>{{target(r)}}</td><td>{{edition(r.manifest.distribution)}}</td>
                <td><span class="badge" :class="r.stage">{{labels[r.stage]}}</span></td>
                <td>{{date(r.history[r.history.length-1]?.at)}}</td>
                <td>
                  <button v-if="r.stage==='uploading'" class="link" :disabled="busy" @click="open('upload',r)">继续上传</button>
                  <button v-if="r.stage==='draft'||r.stage==='test'" class="link" :disabled="busy" @click="open('test',r)">{{r.stage==='test'?'管理测试设备':'开放测试'}}</button>
                  <button class="link" :disabled="busy" @click="open('detail',r)">详情</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="empty">{{rows.length?'没有符合条件的版本，请调整筛选条件。':'暂无发布记录，上传新版本后可保存为草稿。'}}</p>
      </section>
    </template>
  </div>
  <Teleport to="body">
    <div v-if="mode" class="release-mask" :class="{drawer:mode==='upload'}" @click.self="close" @dragover.prevent @drop.prevent>
          <input ref="fileInput" type="file" hidden tabindex="-1" aria-hidden="true" multiple accept=".json,.zip,.exe,.dmg" @change="chooseFiles">
      <form v-dialog-focus="{close,busy}" role="dialog" aria-modal="true" aria-labelledby="release-title" @submit.prevent="submit">
        <header class="line">
          <h2 id="release-title">{{mode==='upload' && current?'继续上传':titles[mode]}}</h2>
          <button type="button" aria-label="关闭" class="close" :disabled="busy" @click="close">×</button>
        </header>
        <main>
          <div v-if="current" class="line product">
            <div><strong>{{current.version}}</strong><p>{{target(current)}} · {{edition(current.manifest.distribution)}}</p></div>
            <span class="badge" :class="current.stage">{{labels[current.stage]}}</span>
          </div>
          <template v-if="mode==='upload'">
            <p v-if="current">请重新选择原构建的三个文件，完成上传后保存为草稿。</p>
            <button type="button" class="drop" :class="{drag:dragDepth>0}" :disabled="busy" @click="pick()"
              @dragenter.prevent="dragDepth++" @dragleave.prevent="dragDepth=Math.max(0,dragDepth-1)" @drop.prevent.stop="dropFiles">
              <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M12 16V3 M6 9L12 3L18 9 M3 14V20H21V14"/></svg>
              <b>拖入同一次构建的文件，或<span>点击选择</span></b>
              <small>支持多选，也可分次补齐 · JSON、ZIP、EXE、DMG</small>
            </button>
            <strong v-if="releaseInfo">{{releaseInfo.version}} · {{target(releaseInfo)}} · {{edition(releaseInfo.distribution)}}</strong>
            <div class="line"><b>已选择 {{selectedFiles.length}} / 3 个文件</b><button type="button" class="link" :disabled="busy||!selectedFiles.length" @click="clearFiles">清空重选</button></div>
            <div v-if="!releaseInfo && selectedFiles.length">
              <div v-for="f in selectedFiles" :key="f.name" class="file">{{f.name}}<button type="button" class="link" :disabled="busy" @click="pick(f)">替换</button></div>
            </div>
            <div v-else>
              <div v-for="item in fileSummary" :key="item.label" class="file">
                <div><b>{{item.label}}</b><p v-if="item.file">{{item.file.name}} · {{size(item.file.size)}}</p></div>
                <button v-if="item.file" type="button" class="link" :disabled="busy" :aria-label="'替换'+item.label" @click="pick(item.file)">替换</button>
                <span v-else class="muted">待补入</span>
              </div>
            </div>
            <p>每次上传一个系统和架构的签名清单、完整更新包和首次安装包。正式版须完成代码签名，macOS 还须公证。内部 ZIP 请用内部发布模式构建。</p>
            <p>上传后保存为草稿，不会自动发布。同版本内容不可替换。</p>
            <p v-if="notice" role="status">{{notice}}</p>
            <div v-if="uploadProgress" role="status">{{uploadProgress}} · {{percent}}%<progress :value="percent" max="100"/></div>
          </template>
          <template v-else-if="current && mode==='detail'">
            <div><b>首次安装包 · {{size(current.manifest.installer.size)}}</b><p>{{current.manifest.installer.filename}}</p></div>
            <div><div class="line"><b>完整更新包 · {{size(current.manifest.size)}}</b><button class="link" type="button" @click="copyHash">{{copied||'复制 SHA256'}}</button></div>
              <code>{{current.manifest.sha256}}</code></div>
            <b>操作历史</b>
            <div>
              <div v-for="(event,i) in [...current.history].reverse()" :key="i" class="event">
                {{actions[event.action]||event.action}} · 管理员 #{{event.actor_id}}
                <p>{{date(event.at)}} <span v-if="event.test_agent_ids?.length"> · 设备 {{event.test_agent_ids.join('、')}}</span></p>
              </div>
            </div>
          </template>
          <template v-else-if="mode==='test'">
            <select v-model="company" aria-label="测试设备所属公司"><option v-for="c in companies" :value="c.id" :key="c.id">{{c.name}}</option></select>
            <input v-model="keyword" type="search" placeholder="搜索设备名称或 ID" aria-label="搜索设备名称或 ID">
            <b>已选 {{selected.length}} / 200 台 · 切换公司保留选择</b>
            <div v-if="selected.length" class="group"><button v-for="id in selected" :key="id" type="button" class="badge test" :disabled="busy" :aria-label="'移除设备 '+id" @click="selected=selected.filter(n=>n!==id)">#{{id}} ×</button></div>
            <p v-if="!company">暂无已开通矩阵的公司</p>
            <p v-else-if="fetching">正在加载设备…</p>
            <p v-else-if="deviceError" role="alert">{{deviceError}} <button type="button" class="link" @click="fetchDevices">重试</button></p>
            <p v-else-if="!visibleDevices.length">没有匹配的可用设备</p>
            <div v-else>
              <label v-for="d in visibleDevices" :key="d.id" class="file">
                <span>{{d.name}} · #{{d.id}}<small>{{d.online?'在线':'离线'}} · {{d.version||'版本未知'}}</small></span>
                <input v-model="selected" type="checkbox" :value="d.id" :disabled="busy || (selected.length>=200&&!selected.includes(d.id))">
              </label>
            </div>
          </template>
          <template v-else-if="mode==='stable'">
            <b>确认向所有公司开放此版本？</b>
            <p>系统、架构和分发类型匹配的设备将可获取此版本。请确认已在测试设备上验证。</p>
          </template>
          <template v-else>
            <b>确认停止此版本的新下载与更新？</b>
            <p>已安装的设备不会自动回退。撤回后此版本无法重新开放。</p>
          </template>
        </main>
        <p v-if="error" class="failure" role="alert">{{error}}</p>
        <footer class="group">
          <template v-if="mode==='detail' && current">
            <button v-if="!['uploading','withdrawn'].includes(current.stage)" type="button" class="link danger" @click="mode='withdrawn'">撤回版本</button>
            <button type="button" class="secondary" @click="close">关闭</button>
            <button v-if="['draft','test'].includes(current.stage)" type="button" class="primary" @click="mode='stable'">发布稳定版</button>
          </template>
          <template v-else>
            <button type="button" class="secondary" :disabled="busy" @click="close">取消</button>
            <button class="primary" :class="{warn:mode==='withdrawn'}" :disabled="busy || (mode==='upload'&&!ready) || (mode==='test'&&!selected.length)">
              {{busy?'处理中…':mode==='upload'?'上传并保存草稿':mode==='test'?'保存测试设备':mode==='stable'?'确认发布':'确认撤回'}}
            </button>
          </template>
        </footer>
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.releases,.release-mask{font-size:13px;color:var(--admin-text)}
.releases,.overview,main,.summary{display:grid;gap:16px;min-width:0;grid-template-columns:minmax(0,1fr)}
.line,.group,.file{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.line,.file{justify-content:space-between}
h2,h3,p{margin:0}
h2{font-size:18px}
h3{font-size:16px}
p,small,.muted,code{font-size:12px;line-height:1.7;color:var(--admin-muted)}
small{font-weight:400;margin-left:6px}
.badge{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;background:var(--erp-fill);color:var(--admin-muted);border-radius:6px;padding:4px 9px;font-size:12px}
td .badge::before,.product .badge::before{content:'';width:6px;height:6px;border-radius:50%;background:currentColor}
.stable{background:#e6f7ee;color:#117745}
.test,.highlight{background:var(--admin-primary-soft);color:var(--admin-primary)}
.uploading{background:#fff5dd;color:#965408}
.withdrawn{background:var(--admin-canvas)}
.overview{grid-template-columns:repeat(2,minmax(0,1fr))}
.summary,.records>.line{padding:18px 20px}
.summary{align-content:start;gap:10px}
svg,.link,.drop span{color:var(--admin-primary)}
.version,.link,.close{background:transparent;padding:0}
.version{color:var(--admin-muted);text-align:left;gap:4px}
.version strong{font-size:22px;color:var(--admin-text);font-variant-numeric:tabular-nums}
.version:hover strong,.close:hover{color:var(--admin-primary)}
.link{min-height:32px;white-space:nowrap;font-weight:500}
.link:hover{text-decoration:underline}
.link+.link{margin-left:14px}
input:not([type=checkbox]),select{padding:0 10px;min-width:0}
.filters input{width:150px}
.scroll{overflow:auto}
table{width:100%;border-collapse:collapse;text-align:left;white-space:nowrap}
th,td{padding:11px 16px;border-top:1px solid var(--admin-border)}
th{background:var(--erp-surface-subtle);font-weight:500;color:var(--admin-muted);font-size:12px}
td:last-child,th:last-child{text-align:right;padding-right:20px}
tr:hover{background:var(--erp-primary-tint)}
.empty{text-align:center;padding:48px 16px}
.feedback{position:fixed;top:24px;left:50%;transform:translateX(-50%);z-index:120;background:var(--admin-text);color:white;padding:12px 18px;border-radius:8px}
.release-mask{position:fixed;inset:0;z-index:150;display:flex;align-items:center;justify-content:center;padding:16px;background:rgb(var(--erp-shadow-rgb) / .42)}
form{display:flex;flex-direction:column;width:min(520px,100%);max-height:100%;border-radius:var(--admin-radius);background:var(--admin-surface);box-shadow:0 16px 60px rgb(var(--erp-shadow-rgb) / .15);overflow-wrap:anywhere}
.drawer{padding:0;justify-content:flex-end}
.drawer form{height:100%;width:min(560px,100%);border-radius:0}
form header,footer{padding:14px 22px}
form header{border-bottom:1px solid var(--admin-border)}
.close{font-size:22px;width:36px;height:36px;color:var(--admin-muted)}
main{overflow:auto;padding:20px 22px;align-content:start}
footer{justify-content:flex-end;border-top:1px solid var(--admin-border);margin-top:auto}
.product,.drop{padding:16px;background:var(--admin-canvas);border-radius:8px}
.product strong{font-size:18px}
.drop{display:grid;justify-items:center;padding:24px 12px;gap:8px;border:1px dashed var(--erp-control-border);color:var(--admin-text)}
.drop:hover,.drag{border-color:var(--admin-primary);background:var(--erp-primary-tint)}
.file,.event{padding:10px 0;border-bottom:1px solid var(--admin-border);flex-wrap:nowrap}
.file>div{min-width:0}
.file .muted{white-space:nowrap}
.file small{display:block;margin:0}
progress{width:100%;accent-color:var(--admin-primary)}
[role=alert],.danger{color:#b42318}
.failure{padding:8px 22px}
.danger{margin-right:auto}
.warn{background:#b42318;border-color:#b42318}
@media(min-width:721px) and (max-width:1100px){
  th,td,th:last-child,td:last-child{padding:10px 8px;font-size:12px}
  .link+.link{margin-left:8px}
}
@media(max-width:720px){
  table,tbody{display:block}
  thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
  tr{display:grid;grid-template-columns:1fr auto;align-items:center;gap:5px 8px;padding:12px 14px;border-top:1px solid var(--admin-border)}
  td,td:last-child{border:0;padding:0;white-space:normal;overflow-wrap:anywhere}
  td:nth-child(4){grid-area:1 / 2;text-align:right}
  td:nth-child(3){text-align:right}
  td:nth-child(5){font-size:11px;color:var(--admin-muted)}
  td:first-child{font-size:15px}
  .overview{grid-template-columns:1fr;gap:10px}
  .summary,.records>.line{padding:14px}
  .filters{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));width:100%}
  .filters input{width:100%}
  .filters .link{justify-self:start}
  main,form header,footer{padding:14px}
  .feedback{width:max-content;max-width:90%}
}
</style>
