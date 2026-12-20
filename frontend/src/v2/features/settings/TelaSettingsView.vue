<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { http } from '@/api/client'
import GlassCard from '@/v2/components/GlassCard.vue'
import V2Button from '@/v2/components/V2Button.vue'
import { confirmDialog, toast } from '@/v2/composables/useFeedback'

interface Connection { id: number; name: string; endpoint: string; enabled: boolean }
interface Capabilities { version: string; gpu: string; ready: string[] }
const api = { baseURL: '/api/v2' }
const rows = ref<Connection[]>([])
const draft = ref<Connection>({ id: 0, name: '', endpoint: '', enabled: true })
const token = ref('')
const busy = ref('')
const error = ref('')
const results = ref<Record<number, string>>({})
const needsToken = computed(() => !draft.value.id ||
  rows.value.find(row => row.id === draft.value.id)?.endpoint !== draft.value.endpoint.trim())

function edit(row?: Connection) {
  draft.value = row ? { ...row } : { id: 0, name: '', endpoint: '', enabled: true }
  token.value = ''
  error.value = ''
}
async function run(action: string, job: () => Promise<void>) {
  if (busy.value) return
  busy.value = action
  error.value = ''
  try { await job() }
  catch (e: any) {
    const detail = e.response?.data?.message ?? e.response?.data?.detail
    error.value = typeof detail === 'string' ? detail : '操作失败，请检查 Console 服务和管理员权限。'
  } finally { busy.value = '' }
}
function load() {
  return run('load', async () => { rows.value = (await http.get<Connection[]>('/tela', api)).data })
}
function save() {
  return run('save', async () => {
    const { id, name, endpoint, enabled } = draft.value
    const body = { name, endpoint, enabled, token: token.value.trim() || undefined }
    const { data } = id ? await http.put<Connection>('/tela/' + id, body, api)
      : await http.post<Connection>('/tela', body, api)
    rows.value = [...rows.value.filter(row => row.id !== data.id), data].sort((a,b) => a.id - b.id)
    delete results.value[data.id]
    edit()
    toast.success('Tela 连接已保存')
  })
}
function test(id: number) {
  return run('test' + id, async () => {
    delete results.value[id]
    const { data } = await http.post<Capabilities>('/tela/' + id + '/test', null, api)
    results.value[id] = ['连接成功', 'Studio ' + data.version, data.gpu,
      data.ready.length ? data.ready.join('、') + '就绪' : '未检测到就绪模型'].join(' · ')
  })
}
async function remove(row: Connection) {
  if (!await confirmDialog({ title: '删除 Tela 连接', message: '删除“' + row.name + '”及其保存的密钥？', confirmText: '删除', tone: 'danger' })) return
  await run('delete', async () => {
    await http.delete('/tela/' + row.id, api)
    rows.value = rows.value.filter(item => item.id !== row.id)
    if (draft.value.id === row.id) edit()
    delete results.value[row.id]
  })
}
onMounted(load)
</script>

<template>
  <section class="tela">
    <h1>Tela MCP</h1>
    <p>管理远程 Tela Studio 工作站。连接测试由 Console 后端发起，只读取设备与模型状态。</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div class="layout">
      <div class="list">
        <GlassCard v-if="!rows.length">
          {{ busy === 'load' ? '正在加载…' : error ? '没有可显示的连接' : '尚未添加连接。请在 Tela Studio 启用局域网 MCP，复制服务地址和密钥。' }}
          <V2Button v-if="error" :disabled="!!busy" @click="load">重新加载</V2Button>
        </GlassCard>
        <GlassCard v-for="row in rows" :key="row.id">
          <header><h2>{{ row.name }}</h2><span :class="{ok:row.enabled}">{{ row.enabled ? '已启用' : '已停用' }}</span></header>
          <p>{{ row.endpoint }}</p>
          <p>密钥已配置</p>
          <p v-if="results[row.id]" class="ok" role="status">{{ results[row.id] }}</p>
          <footer>
            <V2Button :disabled="!!busy" @click="test(row.id)">{{ busy === 'test'+row.id ? '检测中…' : '测试连接' }}</V2Button>
            <V2Button :disabled="!!busy" @click="edit(row)">编辑</V2Button>
            <V2Button variant="ghost" :disabled="!!busy" @click="remove(row)">删除</V2Button>
          </footer>
        </GlassCard>
      </div>
      <GlassCard class="editor">
        <form @submit.prevent="save">
          <h2>{{ draft.id ? '编辑连接' : '添加 Tela MCP' }}</h2>
          <label>工作站名称<input v-model.trim="draft.name" required maxlength="128" placeholder="例如 Tela 工作站 01" /></label>
          <label>MCP 地址<input v-model.trim="draft.endpoint" required type="url" maxlength="512" placeholder="http://192.168.x.x:17890/mcp" /></label>
          <label>Bearer Token<input v-model="token" type="password" autocomplete="new-password" :required="needsToken" maxlength="2048"
            :placeholder="needsToken ? '粘贴密钥，不含 Bearer 前缀' : '留空保留已保存的密钥'" /></label>
          <small v-if="draft.id && needsToken">地址已变更，请填写新地址对应的密钥。</small>
          <small>密钥在后端加密保存。HTTP 连接仅建议用于可信局域网。</small>
          <label class="check"><input v-model="draft.enabled" type="checkbox" />启用此连接</label>
          <footer>
            <V2Button :disabled="!!busy" @click="edit()">{{ draft.id ? '取消' : '清空' }}</V2Button>
            <V2Button type="submit" variant="primary" :disabled="!!busy || !draft.name || !draft.endpoint || (needsToken && !token.trim())">
              {{ busy === 'save' ? '保存中…' : '保存连接' }}
            </V2Button>
          </footer>
        </form>
      </GlassCard>
    </div>
  </section>
</template>

<style scoped>
.tela,.list,form { display:grid; gap:16px; align-content:start; min-width:0 }
.layout { display:grid; grid-template-columns:minmax(0,1fr) minmax(320px,400px); gap:16px; align-items:start }
h1,h2,p { margin:0; overflow-wrap:anywhere }
h2 { font-size:17px }
p,small,label,span { color:var(--v2-text-muted); line-height:1.6 }
header,footer,.check { display:flex; align-items:center; gap:8px; flex-wrap:wrap }
header { justify-content:space-between; margin-bottom:8px }
footer { margin-top:12px; justify-content:flex-end }
label { display:grid; gap:5px; font-size:13px }
input:not([type=checkbox]) { box-sizing:border-box; width:100%; min-width:0; padding:11px; color:var(--v2-text); background:var(--v2-surface-soft); border:1px solid var(--v2-border); border-radius:9px }
.error { color:var(--ws-danger) }
.ok { color:var(--v2-success) }
@media(max-width:850px){.layout{grid-template-columns:minmax(0,1fr)}.editor{order:-1}}
</style>
