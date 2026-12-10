<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { docsApi } from '../api';

const file = ref<File | null>(null);
const busy = ref(false);
const err = ref(''), notice = ref('');
const jobId = ref(localStorage.getItem('docJobId') || '');
const status = ref<any>(null);
const candidate = ref<any>(null);
const revision = ref(0);
const selectedEvents = ref<string[]>([]);

const events = computed<any[]>(() => candidate.value?.events || []);
const statusLabel: Record<string, string> = { QUEUED: '排队中', RUNNING: '处理中', WAITING_REVIEW: '待审核', SUCCEEDED: '已发布', FAILED: '失败' };
function label(s: string) { return statusLabel[s] || s || '—'; }
function pillClass(s: string) { return s === 'SUCCEEDED' ? '' : s === 'FAILED' ? 'bad' : s === 'WAITING_REVIEW' ? 'warn' : ''; }
function eventTitle(e: any, i: number) { return e.title || e.name || e.event_id || e.id || `事件 ${i + 1}`; }
function asCandidate(v: any) { if (typeof v === 'string') { try { return JSON.parse(v); } catch { return null; } } return v; }

async function act(fn: () => Promise<void>) {
  busy.value = true; err.value = ''; notice.value = '';
  try { await fn(); } catch (e) { err.value = (e as Error).message; } finally { busy.value = false; }
}
function remember(id: string) { jobId.value = id; localStorage.setItem('docJobId', id); }
function onFile(e: Event) { file.value = (e.target as HTMLInputElement).files?.[0] || null; }
async function upload() {
  if (!file.value) return;
  await act(async () => {
    const r = await docsApi.upload(file.value!);
    remember(r.job_id);
    notice.value = r.duplicate ? '该文档内容已导入过，已定位到已有任务。' : '文档已接收，正在解析…';
    await refreshAll();
  });
}
async function refreshStatus() { status.value = await docsApi.status(jobId.value.trim()); }
async function loadPreview() {
  const p = await docsApi.preview(jobId.value.trim());
  candidate.value = asCandidate(p.candidate);
  revision.value = Number(p.revision) || 0;
  selectedEvents.value = events.value.map(e => e.event_id).filter(Boolean);
}
async function refreshAll() { await refreshStatus(); if (status.value?.status === 'WAITING_REVIEW' || candidate.value) await loadPreview().catch(() => {}); }
async function extract() { await act(async () => { const r = await docsApi.extract(jobId.value.trim()); revision.value = r.revision; candidate.value = r.candidate; selectedEvents.value = (r.candidate?.events || []).map((e: any) => e.event_id).filter(Boolean); await refreshStatus(); notice.value = '抽取完成，请核对候选事件后发布。'; }); }
async function publish() {
  if (!selectedEvents.value.length) { err.value = '请至少选择一个事件。'; return; }
  await act(async () => {
    const r = await docsApi.publish(jobId.value.trim(), {
      revision: revision.value,
      selected_events: selectedEvents.value,
      excluded_events: events.value.map(e => e.event_id).filter((id: string) => id && !selectedEvents.value.includes(id)),
      idempotency_key: `ui-${jobId.value}-${revision.value}-${Date.now()}`,
    });
    notice.value = `发布完成，知识代：${r.release_id}`;
    await refreshStatus();
  });
}
onMounted(async () => { if (jobId.value) await act(refreshAll); });
</script>

<template>
  <section class="view">
    <div class="page-heading">
      <div><p class="eyebrow">知识入库</p><h1>故障数据管理<span class="title-period">.</span></h1><p>上传报告 → 自动抽取 → 核对候选 → 发布为活动知识代。</p></div>
    </div>
    <p v-if="err" class="alert error" role="alert">{{ err }}</p>
    <p v-if="notice" class="alert success" role="status">{{ notice }}</p>

    <div class="doc-panel">
      <h3>上传文档提取 PDF</h3>
      <p class="muted">仅管理员可操作。相同内容不会重复导入，会定位到已有任务继续处理。</p>
      <div class="doc-upload">
        <label class="doc-file-label"><input type="file" accept="application/pdf" class="file-input" @change="onFile" />{{ file ? file.name : '选择 PDF 文件' }}</label>
        <button class="primary" :disabled="!file || busy" @click="upload">上传并解析</button>
      </div>
      <form class="row" style="margin-top:14px" @submit.prevent="refreshAll">
        <input v-model="jobId" class="doc-input" style="flex:1;min-width:220px" placeholder="已有任务编号（job:...）" :disabled="busy" />
        <button class="text" type="submit" :disabled="!jobId.trim() || busy">查看任务</button>
      </form>
    </div>

    <div v-if="status" class="doc-panel">
      <h3>任务状态 <span class="mono muted">{{ status.job_id }}</span></h3>
      <p>状态：<span class="status-pill" :class="pillClass(status.status)">{{ label(status.status) }}</span>
        <span class="muted">阶段 {{ status.phase || '—' }}<span v-if="status.attempt"> · 尝试 {{ status.attempt }} 次</span></span></p>
      <p v-if="status.error_message" class="alert error">{{ status.error_message }}</p>
      <div class="review-actions">
        <button class="primary" :disabled="busy" @click="extract">重新抽取</button>
        <button class="text" :disabled="busy" @click="refreshAll">刷新状态</button>
      </div>
    </div>

    <div v-if="events.length" class="doc-panel">
      <h3>候选事件核对</h3>
      <p class="muted">勾选要发布的事件，其余将被排除且不会在重试时自动重新纳入。草稿修订：{{ revision }}</p>
      <div class="candidate-list">
        <label v-for="(e, i) in events" :key="e.event_id || i">
          <input type="checkbox" :value="e.event_id" v-model="selectedEvents" :disabled="!e.event_id || busy" />
          <span><strong>{{ eventTitle(e, i) }}</strong><small class="muted" v-if="e.event_id"> · {{ e.event_id }}</small>
          <small class="muted" v-if="Array.isArray(e.facts)"> · {{ e.facts.length }} 条事实</small></span>
        </label>
      </div>
      <div class="review-actions">
        <button class="primary" :disabled="busy || !selectedEvents.length" @click="publish">发布选中事件（{{ selectedEvents.length }}）</button>
        <button class="text" :disabled="busy" @click="selectedEvents = events.map(e => e.event_id).filter(Boolean)">全选</button>
        <button class="text" :disabled="busy" @click="selectedEvents = []">清空</button>
      </div>
      <details style="margin-top:14px"><summary class="muted">查看候选原始数据</summary><pre class="token-box" style="white-space:pre-wrap">{{ JSON.stringify(candidate, null, 2) }}</pre></details>
    </div>
    <p v-else-if="status && status.status === 'WAITING_REVIEW'" class="empty-state">已进入待审核，但暂无基于预览加载的候选事件，点击上方「刷新状态」重试。</p>
  </section>
</template>
