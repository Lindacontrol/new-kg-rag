<template>
  <section class="reports-view view">
    <div class="page-heading"><div><p class="eyebrow">诊断档案</p><h1>报告中心<span class="title-period">.</span></h1><p>历史诊断报告、结论与执行轨迹，可导出 Markdown / PDF。</p></div></div>
    <header class="graph-toolbar">
      <input v-model="keyword" placeholder="按故障对象筛选（标题或输入摘要）" @keyup.enter="reload(0)" />
      <select v-model="status" @change="reload(0)">
        <option value="">全部状态</option>
        <option value="COMPLETE">已完成</option>
        <option value="RUNNING">执行中</option>
        <option value="FAILED">失败</option>
        <option value="CANCELLED">已取消</option>
      </select>
      <select v-model="mode" @change="reload(0)">
        <option value="">全部模式</option>
        <option value="FAULT">故障诊断</option>
        <option value="DEFECT">缺陷诊断</option>
      </select>
      <button class="primary" :disabled="busy" @click="reload(0)">筛选</button>
    </header>

    <p v-if="error" class="alert error" role="alert">{{ error }}</p>

    <div class="graph-body">
      <div class="reports-list">
        <p v-if="!busy && !reports.length" class="empty-state">没有符合条件的报告。</p>
        <table v-else class="reports-table">
          <thead><tr><th>标题</th><th>模式</th><th>状态</th><th>创建时间</th></tr></thead>
          <tbody>
            <tr v-for="report in reports" :key="report.report_id" :class="{ selected: selected?.report_id === report.report_id }" @click="open(report.report_id)">
              <td>{{ report.title || report.report_id }}</td>
              <td>{{ report.mode === 'DEFECT' ? '缺陷' : '故障' }}</td>
              <td>{{ statusLabel(report.status) }}</td>
              <td>{{ formatTime(report.created_at) }}</td>
            </tr>
          </tbody>
        </table>
        <div class="pager">
          <button class="text" :disabled="busy || offset === 0" @click="reload(offset - pageSize)">上一页</button>
          <span class="muted">{{ offset + 1 }}–{{ Math.min(offset + pageSize, total) }} / {{ total }}</span>
          <button class="text" :disabled="busy || offset + pageSize >= total" @click="reload(offset + pageSize)">下一页</button>
        </div>
      </div>

      <aside class="graph-detail">
        <p v-if="!selected" class="muted">选择一条报告查看详情。</p>
        <template v-else>
          <h3>{{ selected.title || selected.report_id }}</h3>
          <dl>
            <dt>模式</dt><dd>{{ selected.mode === 'DEFECT' ? '缺陷诊断' : '故障诊断' }}</dd>
            <dt>状态</dt><dd>{{ statusLabel(selected.status) }}</dd>
            <dt>创建时间</dt><dd>{{ formatTime(selected.created_at) }}</dd>
            <dt>报告编号</dt><dd class="mono">{{ selected.report_id }}</dd>
          </dl>
          <div class="row">
            <button class="text small" :disabled="busy" @click="download('md')">导出 Markdown</button>
            <button class="text small" :disabled="busy" @click="download('pdf')">导出 PDF</button>
          </div>
          <h4>输入摘要</h4>
          <p>{{ selected.input_summary }}</p>
          <h4>结论</h4>
          <p>{{ selected.output?.conclusion?.summary || '（无结论）' }}</p>
          <p v-if="selected.output?.conclusion?.evidence_level_note" class="muted">{{ selected.output.conclusion.evidence_level_note }}</p>
          <p v-if="selected.output?.conclusion?.grade">等级建议：<strong>{{ selected.output.conclusion.grade }}</strong></p>
          <p v-else-if="selected.output?.conclusion?.grade_unavailable_reason" class="muted">未给出等级：{{ selected.output.conclusion.grade_unavailable_reason }}</p>
          <ul v-if="selected.output?.conclusion?.candidates?.length">
            <li v-for="item in selected.output.conclusion.candidates" :key="item.name">{{ item.rank }}. {{ item.name }}</li>
          </ul>
          <p v-if="selected.output?.conclusion?.conflicts?.length">冲突：{{ selected.output.conclusion.conflicts.join('；') }}</p>
          <h4>执行轨迹</h4>
          <ol class="trace-list">
            <li v-for="(step, index) in selected.output?.steps || []" :key="index"><strong>{{ step.step }}</strong> {{ step.summary }}</li>
          </ol>
        </template>
      </aside>
    </div>
  </section>
</template>
<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { diagnosisApi } from '../api';

const keyword = ref(''), status = ref(''), mode = ref(''), error = ref(''), busy = ref(false);
const reports = ref<any[]>([]), total = ref(0), offset = ref(0), selected = ref<any>(null);
const pageSize = 20;
const statusLabels: Record<string, string> = { RUNNING: '执行中', COMPLETE: '已完成', FAILED: '失败', CANCELLED: '已取消' };
function statusLabel(value: string) { return statusLabels[value] || value; }
function formatTime(value?: string) { return value ? new Date(value).toLocaleString() : '—'; }

async function reload(nextOffset: number) {
  busy.value = true; error.value = '';
  try {
    const page = await diagnosisApi.reports({ limit: pageSize, offset: Math.max(0, nextOffset), status: status.value || undefined, object_keyword: keyword.value.trim() || undefined, mode: mode.value || undefined });
    reports.value = page.reports; total.value = page.total; offset.value = page.offset;
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function open(reportId: string) {
  busy.value = true; error.value = '';
  try { selected.value = await diagnosisApi.report(reportId); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function download(fmt: 'md' | 'pdf') {
  if (!selected.value) return;
  busy.value = true; error.value = '';
  try {
    const blob = await diagnosisApi.exportFile(selected.value.report_id, fmt);
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${selected.value.report_id.replace(/[:/]/g, '-')}.${fmt}`;
    link.click();
    URL.revokeObjectURL(url);
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
onMounted(() => reload(0));
</script>
