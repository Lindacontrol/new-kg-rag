<template>
  <section class="reports-view view report-workspace">
    <!-- ============ 列表页 ============ -->
    <template v-if="!openedId">
      <header class="report-list-header">
        <div><p class="eyebrow">诊断档案</p><h1 id="report-heading" ref="listHeading" tabindex="-1">诊断报告中心</h1><p>查阅故障分析、证据依据和后续核查事项。</p></div>
        <span class="report-count muted" v-if="total">{{ total }} 份报告</span>
      </header>

      <section class="report-panel report-catalogue" aria-label="诊断报告管理">
        <div class="report-catalogue-heading"><h2>报告列表</h2><span v-if="reports.length">{{ reports.length }} 份已加载</span></div>
        <form class="report-filters" @submit.prevent="reload(0)">
          <label class="report-search"><Icon name="search" :size="16" /><input v-model="keyword" placeholder="搜索报告标题或输入摘要" aria-label="搜索报告标题或输入摘要" @keyup.enter="reload(0)" /></label>
          <label>状态<select v-model="status" @change="reload(0)"><option value="">全部状态</option><option value="COMPLETE">已完成</option><option value="RUNNING">执行中</option><option value="FAILED">失败</option><option value="CANCELLED">已取消</option></select></label>
          <label>模式<select v-model="mode" @change="reload(0)"><option value="">全部模式</option><option value="FAULT">故障诊断</option><option value="DEFECT">缺陷诊断</option></select></label>
          <button class="report-primary primary" type="submit" :disabled="busy">筛选</button>
          <button class="report-secondary text" type="button" @click="resetFilters">重置</button>
        </form>

        <p v-if="error" class="report-notice report-error" role="alert">{{ error }} <button type="button" @click="reload(offset)">重试</button></p>

        <div class="report-table-wrap" :aria-busy="busy">
          <table v-if="reports.length" class="report-table" aria-label="诊断报告列表">
            <thead><tr><th scope="col">报告名称</th><th scope="col">模式</th><th scope="col">状态</th><th scope="col">诊断结论摘要</th><th scope="col">生成时间</th><th scope="col">操作</th></tr></thead>
            <tbody>
              <tr v-for="report in reports" :key="report.report_id">
                <td><a class="report-title-link" href="#" @click.prevent="open(report.report_id)">{{ report.title || report.report_id }}</a><small class="muted">{{ report.report_id }}</small></td>
                <td>{{ report.mode === 'DEFECT' ? '缺陷' : '故障' }}</td>
                <td><span class="report-state" :data-state="report.status">{{ statusLabel(report.status) }}</span></td>
                <td><p class="report-conclusion-cell">{{ report.conclusion_summary || report.summary || '未记录结论' }}</p></td>
                <td><time :datetime="report.created_at">{{ formatTime(report.created_at) }}</time></td>
                <td><a class="report-table-action" href="#" @click.prevent="open(report.report_id)">查看报告<Icon name="chevron" :size="13" /></a></td>
              </tr>
            </tbody>
          </table>
          <div v-else-if="busy" class="report-empty" role="status">正在读取报告…</div>
          <div v-else-if="!error" class="report-empty"><Icon name="report" :size="26" /><h3>{{ keyword || status || mode ? '没有符合条件的报告' : '暂无诊断报告' }}</h3></div>
        </div>
        <div class="report-table-footer pager">
          <button class="report-secondary text" type="button" :disabled="busy || offset === 0" @click="reload(offset - pageSize)">上一页</button>
          <span class="muted">{{ reports.length ? offset + 1 : 0 }}–{{ Math.min(offset + pageSize, total) }} / {{ total }}</span>
          <button class="report-secondary text" type="button" :disabled="busy || offset + pageSize >= total" @click="reload(offset + pageSize)">下一页</button>
        </div>
      </section>
    </template>

    <!-- ============ 详情页 ============ -->
    <main v-else class="report-reader" aria-labelledby="report-detail-heading">
      <header class="report-reader-header">
        <a class="report-back-link" href="#" @click.prevent="closeDetail"><Icon name="arrow" :size="16" />返回报告列表</a>
        <div class="report-reader-title">
          <div>
            <h1 id="report-detail-heading" ref="detailHeading" tabindex="-1">{{ viewed?.title || '报告详情' }}</h1>
            <div v-if="viewed" class="report-reader-meta">
              <time :datetime="viewed.created_at">{{ formatTime(viewed.created_at) }}</time>
              <span class="report-state" :data-state="viewed.status">{{ statusLabel(viewed.status) }}</span>
              <span>{{ viewed.mode === 'DEFECT' ? '缺陷诊断' : '故障诊断' }}</span>
            </div>
          </div>
          <div v-if="viewed" class="report-reader-actions">
            <button class="report-primary primary" :disabled="busy" @click="download('md')">下载 Markdown</button>
            <button class="report-secondary text" :disabled="busy" @click="download('pdf')">下载 PDF</button>
          </div>
        </div>
        <div v-if="viewed" class="report-reader-tabs" role="tablist" aria-label="报告详情视图" @keydown="navigateTabs">
          <button v-for="tab in tabs" :id="'report-tab-' + tab.key" :key="tab.key" type="button" role="tab" :aria-selected="tabKey === tab.key" :tabindex="tabKey === tab.key ? 0 : -1" :aria-controls="'report-panel-' + tab.key" @click="activateTab(tab.key)">{{ tab.label }}</button>
        </div>
      </header>

      <p v-if="detailLoading" class="report-detail-status muted" role="status">正在读取报告…</p>
      <div v-else-if="detailError" class="report-detail-status alert error" role="alert"><p>{{ detailError }}</p><button class="report-secondary text" type="button" @click="open(openedId)">重试</button></div>
      <div v-else-if="viewed" class="report-reader-layout" :class="{ 'report-reader-with-toc': tabKey === 'paper' && contents.length }">
        <nav v-if="tabKey === 'paper' && contents.length" class="report-toc" aria-label="报告目录">
          <h2 class="report-toc-heading"><Icon name="book" :size="16" />报告目录</h2>
          <ol class="report-toc-list"><li v-for="(chapter, index) in contents" :key="chapter.anchor"><button type="button" @click="jumpTo(chapter.anchor)"><span class="report-toc-number" aria-hidden="true">{{ index + 1 }}</span><span>{{ chapter.title }}</span></button></li></ol>
        </nav>
        <section v-if="tabKey === 'paper'" id="report-panel-paper" ref="paperPanel" role="tabpanel" aria-labelledby="report-tab-paper"><BusinessReport :report="viewed" /></section>
        <section v-else-if="tabKey === 'evidence'" id="report-panel-evidence" role="tabpanel" aria-labelledby="report-tab-evidence"><ReportEvidence :report="viewed" /></section>
        <section v-else-if="tabKey === 'technical'" id="report-panel-technical" class="report-technical" role="tabpanel" aria-labelledby="report-tab-technical">
          <h2>技术执行详情</h2>
          <dl>
            <dt>报告编号</dt><dd class="mono">{{ viewed.report_id }}</dd>
            <dt>归属用户</dt><dd class="mono">{{ viewed.owner_id }}</dd>
            <dt>诊断状态</dt><dd>{{ statusLabel(viewed.status) }}</dd>
            <template v-if="viewed.output?.release_id"><dt>知识快照</dt><dd class="mono">{{ viewed.output.release_id }}</dd></template>
            <template v-if="viewed.model_usage?.rounds !== undefined"><dt>模型轮次 / 工具调用</dt><dd>{{ viewed.model_usage.rounds }} 轮 / {{ viewed.model_usage.tool_calls }} 次</dd></template>
            <template v-if="viewed.output?.error"><dt>错误</dt><dd class="danger">{{ viewed.output.error }}</dd></template>
          </dl>
          <h3>执行轨迹</h3>
          <ol class="trace-list"><li v-for="(step, index) in viewed.output?.steps || []" :key="index"><strong>{{ step.step }}</strong> {{ step.summary }}<small v-if="step.reason">{{ step.reason }}</small></li></ol>
          <h3>工具调用</h3>
          <ul class="edge-list"><li v-for="(call, index) in viewed.output?.tool_trace || []" :key="index"><span class="mono">{{ call.tool }}</span><span :class="call.outcome === 'denied' ? 'danger' : 'ok'">{{ call.outcome === 'denied' ? '已拒绝' : '成功' }}</span><small v-if="call.reason">{{ call.reason }}</small></li></ul>
        </section>
      </div>
    </main>
  </section>
</template>
<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue';
import Icon from './Icon.vue';
import BusinessReport from './BusinessReport.vue';
import ReportEvidence from './ReportEvidence.vue';
import { diagnosisApi } from '../api';

const keyword = ref(''), status = ref(''), mode = ref(''), error = ref(''), busy = ref(false);
const reports = ref<any[]>([]), total = ref(0), offset = ref(0);
const pageSize = 20;
const openedId = ref(''), viewed = ref<any>(null), detailLoading = ref(false), detailError = ref('');
const tabKey = ref<'paper' | 'evidence' | 'technical'>('paper');
const paperPanel = ref<HTMLElement | null>(null);
const listHeading = ref<HTMLElement | null>(null);
const detailHeading = ref<HTMLElement | null>(null);

const statusLabels: Record<string, string> = { RUNNING: '执行中', COMPLETE: '已完成', FAILED: '失败', CANCELLED: '已取消' };
function statusLabel(value: string) { return statusLabels[value] || value || '未知'; }
function formatTime(value?: string) { return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '未提供'; }

const tabs = computed(() => [
  { key: 'paper' as const, label: '报告正文' },
  { key: 'evidence' as const, label: '证据与附件' },
  { key: 'technical' as const, label: '技术详情' },
]);
const contents = computed(() => {
  const report = viewed.value;
  if (!report) return [];
  const items = [
    { anchor: 'report-section-1', title: '输入摘要' },
    { anchor: 'report-section-2', title: '诊断结论' },
    { anchor: 'report-section-3', title: '适用证据' },
    { anchor: 'report-section-4', title: '执行轨迹' },
  ];
  return items;
});

async function reload(nextOffset: number) {
  busy.value = true; error.value = '';
  try {
    const page = await diagnosisApi.reports({ limit: pageSize, offset: Math.max(0, nextOffset), status: status.value || undefined, object_keyword: keyword.value.trim() || undefined, mode: mode.value || undefined });
    reports.value = page.reports; total.value = page.total; offset.value = page.offset;
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
function resetFilters() { keyword.value = ''; status.value = ''; mode.value = ''; reload(0); }

async function open(reportId: string) {
  openedId.value = reportId; tabKey.value = 'paper'; viewed.value = null; detailError.value = '';
  detailLoading.value = true;
  try {
    viewed.value = await diagnosisApi.report(reportId);
    await nextTick(); detailHeading.value?.focus({ preventScroll: true });
  } catch (e) { detailError.value = (e as Error).message; }
  finally { detailLoading.value = false; }
}
async function closeDetail() {
  openedId.value = ''; viewed.value = null; detailError.value = '';
  await nextTick(); listHeading.value?.focus({ preventScroll: true });
}
function activateTab(tab: 'paper' | 'evidence' | 'technical') { tabKey.value = tab; }
async function navigateTabs(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  event.preventDefault();
  const list = tabs.value, current = list.findIndex(t => t.key === tabKey.value);
  const step = event.key === 'ArrowLeft' ? -1 : 1;
  const index = event.key === 'Home' ? 0 : event.key === 'End' ? list.length - 1 : (current + step + list.length) % list.length;
  tabKey.value = list[index].key;
  await nextTick(); document.getElementById('report-tab-' + list[index].key)?.focus();
}
async function jumpTo(anchor: string) {
  await nextTick();
  const target = paperPanel.value?.querySelector<HTMLElement>('#' + anchor);
  if (!target) return;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: 'start', behavior: 'instant' as ScrollBehavior });
}
async function download(fmt: 'md' | 'pdf') {
  if (!viewed.value) return;
  busy.value = true; error.value = '';
  try {
    const blob = await diagnosisApi.exportFile(viewed.value.report_id, fmt);
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a'); link.href = url; link.download = `${viewed.value.report_id.replace(/[:/]/g, '-')}.${fmt}`; link.click(); URL.revokeObjectURL(url);
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
onMounted(() => reload(0));
</script>
