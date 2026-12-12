<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { docsApi, type DocJobItem } from '../api';
import Icon from './Icon.vue';

const file = ref<File | null>(null);
const busy = ref(false);
const err = ref(''), notice = ref('');
const jobs = ref<DocJobItem[]>([]);
const nextCursor = ref<string | null>(null);
const jobId = ref(localStorage.getItem('docJobId') || '');
const status = ref<any>(null);
const candidate = ref<any>(null);
const revision = ref(0);
const selectedEvents = ref<string[]>([]);

const events = computed<any[]>(() => candidate.value?.events || []);
const statusLabel: Record<string, string> = { QUEUED: '排队中', RUNNING: '处理中', WAITING_REVIEW: '待审核', SUCCEEDED: '已发布', FAILED: '失败', CANCELLED: '已取消' };
const phaseLabel: Record<string, string> = { PARSE: '文档解析', EXTRACT: '知识抽取', REVIEW: '人工审核', PUBLISH: '知识发布' };
function label(s: string) { return statusLabel[s] || s || '—'; }
function phase(p: string) { return phaseLabel[p] || p || '—'; }
function pillClass(s: string) { return s === 'SUCCEEDED' ? '' : s === 'FAILED' ? 'bad' : s === 'WAITING_REVIEW' ? 'warn' : ''; }
function eventTitle(e: any, i: number) { return e.title || e.name || e.event_id || e.id || `事件 ${i + 1}`; }
function asCandidate(v: any) { if (typeof v === 'string') { try { return JSON.parse(v); } catch { return null; } } return v; }
function kb(size?: number | null) { return size ? `${(size / 1024).toFixed(0)} KB` : ''; }
function when(iso?: string | null) { if (!iso) return ''; const d = new Date(iso); return Number.isNaN(d.valueOf()) ? '' : d.toLocaleString('zh-CN', { hour12: false }); }
function isActive(item: DocJobItem) { return item.job_id === jobId.value; }

async function act(fn: () => Promise<void>) {
  busy.value = true; err.value = ''; notice.value = '';
  try { await fn(); } catch (e) { err.value = (e as Error).message; } finally { busy.value = false; }
}
function remember(id: string) { jobId.value = id; localStorage.setItem('docJobId', id); }
function onFile(e: Event) {
  file.value = (e.target as HTMLInputElement).files?.[0] || null;
  if (file.value) err.value = '';
}

async function loadJobs(append = false) {
  const r = await docsApi.list(20, append ? nextCursor.value : null);
  const merged = append ? [...jobs.value, ...r.items] : r.items;
  const seen = new Set<string>(); jobs.value = merged.filter(j => !seen.has(j.job_id) && seen.add(j.job_id));
  nextCursor.value = r.next_cursor;
}

async function upload() {
  if (!file.value) return;
  await act(async () => {
    const r = await docsApi.upload(file.value!);
    remember(r.job_id);
    notice.value = r.duplicate ? '该文档内容已导入过，已定位到已有任务。' : '文档已接收，正在解析与抽取…';
    file.value = null;
    await loadJobs();
    // 本部署没有独立后台 worker：上传后立即处理，让任务推进到「待审核」。
    await processJob(true);
  });
}

async function processJob(silent = false) {
  if (!jobId.value.trim()) return;
  if (!silent) busy.value = true;
  err.value = ''; if (!silent) notice.value = '';
  try {
    await docsApi.process(jobId.value.trim());
    notice.value = '解析与抽取完成，请核对候选事件后发布。';
    await refreshAll();
  } catch (e) {
    err.value = (e as Error).message;
    await refreshStatus().catch(() => {});
  } finally {
    if (!silent) busy.value = false;
    await loadJobs().catch(() => {});
  }
}

async function refreshStatus() { if (jobId.value.trim()) status.value = await docsApi.status(jobId.value.trim()); }

async function loadPreview() {
  const p = await docsApi.preview(jobId.value.trim());
  candidate.value = asCandidate(p.candidate);
  revision.value = Number(p.revision) || 0;
  selectedEvents.value = events.value.map(e => e.event_id).filter(Boolean);
}

async function refreshAll() { await refreshStatus(); if (status.value?.status === 'WAITING_REVIEW' || candidate.value) await loadPreview().catch(() => {}); }

async function pick(item: DocJobItem) {
  remember(item.job_id);
  status.value = null; candidate.value = null; selectedEvents.value = [];
  await act(refreshAll);
}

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
    await loadJobs();
  });
}

onMounted(async () => {
  await act(async () => { await loadJobs(); if (jobId.value) await refreshAll(); });
});
</script>

<template>
  <section class="view doc-admin">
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
    </div>

    <div class="doc-panel">
      <div class="doc-list-head">
        <h3>已上传的任务</h3>
        <button class="text" :disabled="busy" @click="act(() => loadJobs())">刷新列表</button>
      </div>
      <p v-if="!jobs.length" class="muted">还没有上传过文档。选择一份 PDF 上传后会出现在这里。</p>
      <ul v-else class="doc-job-list">
        <li v-for="item in jobs" :key="item.job_id" :class="{ active: isActive(item) }" tabindex="0"
            @click="pick(item)" @keydown.enter.prevent="pick(item)">
          <span class="doc-job-main">
            <strong>{{ item.filename }}</strong>
            <small class="muted">{{ when(item.uploaded_at) }}<template v-if="item.page_count"> · {{ item.page_count }} 页</template><template v-if="kb(item.byte_size)"> · {{ kb(item.byte_size) }}</template></small>
          </span>
          <span class="status-pill" :class="pillClass(item.status)">{{ item.status_label || label(item.status) }}</span>
          <span class="muted doc-job-phase">{{ item.phase_label || phase(item.phase) }}</span>
          <Icon name="chevron" :size="13" />
        </li>
      </ul>
      <button v-if="nextCursor" class="text" :disabled="busy" @click="act(() => loadJobs(true))">加载更多任务</button>
    </div>

    <div v-if="status" class="doc-panel">
      <h3>任务进度<span class="muted doc-job-sub" v-if="status.filename"> · {{ status.filename }}</span></h3>
      <p class="doc-job-meta">
        状态：<span class="status-pill" :class="pillClass(status.status)">{{ status.status_label || label(status.status) }}</span>
        <span class="muted">阶段 {{ status.phase_label || phase(status.phase) }}<span v-if="status.attempt"> · 尝试 {{ status.attempt }} 次</span><span v-if="status.uploaded_at"> · 上传于 {{ when(status.uploaded_at) }}</span></span>
      </p>
      <p class="muted doc-job-id">任务编号（可复制给管理员排查）：<code>{{ status.job_id }}</code></p>
      <p v-if="status.error_message" class="alert error">{{ status.error_message }}</p>
      <div class="review-actions">
        <button class="primary" :disabled="busy" @click="processJob()">{{ status.status === 'FAILED' ? '重新处理' : '重新解析抽取' }}</button>
        <button class="text" :disabled="busy" @click="act(refreshAll)">刷新状态</button>
      </div>
    </div>

    <div v-if="candidate" class="doc-panel">
      <h3>候选事件核对</h3>
      <template v-if="events.length">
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
      </template>
      <p v-else class="muted">抽取结果里没有可发布的事件（可能模型未返回事件，或全部被过滤）。请查看下方原始数据，确认后点「重新解析抽取」。</p>
      <details style="margin-top:14px"><summary class="muted">查看候选原始数据</summary><pre class="token-box" style="white-space:pre-wrap">{{ JSON.stringify(candidate, null, 2) }}</pre></details>
    </div>
    <p v-else-if="status && status.status === 'WAITING_REVIEW'" class="empty-state">已进入待审核，但暂无候选事件，点击上方「刷新状态」重试。</p>
  </section>
</template>
