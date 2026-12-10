<template>
  <section class="diagnosis-view view">
    <div class="page-heading"><div><p class="eyebrow">智能诊断</p><h1>诊断工作台<span class="title-period">.</span></h1><p>描述现场现象，系统将按步骤检索证据、形成假设并核验。</p></div></div>
    <header class="graph-toolbar">
      <select v-model="mode">
        <option value="FAULT">故障诊断</option>
        <option value="DEFECT">缺陷诊断</option>
      </select>
      <input v-model="deviceSubdomain" class="narrow" placeholder="设备子域（可空）" />
      <input v-model="query" placeholder="描述现象：电压等级、设备、跳闸/异常、天气、现场发现、试验数据…" @keyup.enter="run" />
      <input ref="fileInput" type="file" accept="image/*" hidden @change="onImage" />
      <button class="text" :disabled="busy" @click="fileInput?.click()">{{ images.length ? `已附 ${images.length} 张图` : '附现场图片' }}</button>
      <button class="primary" :disabled="busy || !query.trim()" @click="run">{{ busy ? '诊断中…' : '开始诊断' }}</button>
    </header>

    <p v-if="error" class="alert error" role="alert">{{ error }}</p>

    <div class="graph-body">
      <div class="diagnosis-main">
        <p v-if="!task && !busy" class="empty-state">输入现象后开始诊断。每一步执行都会显示在这里。</p>
        <template v-if="task">
          <h3>{{ task.mode === 'DEFECT' ? '缺陷诊断' : '故障诊断' }} · {{ statusLabel(task.status) }}
            <button v-if="task.status === 'RUNNING'" class="text small" :disabled="busy" @click="cancel">停止</button>
          </h3>
          <ol class="trace-list">
            <li v-for="(step, index) in task.steps" :key="index" :class="{ denied: step.reason }">
              <strong>{{ stepLabel(step.step) }}</strong> {{ step.summary }}
              <small v-if="step.reason">{{ step.reason }}</small>
            </li>
          </ol>
          <h4>工具调用</h4>
          <ul class="edge-list">
            <li v-for="(call, index) in task.tool_trace" :key="index">
              <span class="mono">{{ call.tool }}</span>
              <span :class="call.outcome === 'denied' ? 'danger' : 'ok'">{{ call.outcome === 'denied' ? '已拒绝' : '成功' }}</span>
              <small v-if="call.reason">{{ call.reason }}</small>
            </li>
          </ul>
          <h4>结论</h4>
          <div class="conclusion">
            <p>{{ task.conclusion?.summary }}</p>
            <p v-if="task.conclusion?.evidence_level_note" class="muted">{{ task.conclusion.evidence_level_note }}</p>
            <p v-if="task.conclusion?.budget_reason" class="muted">预算：{{ task.conclusion.budget_reason }}</p>
            <template v-if="task.mode === 'DEFECT'">
              <p>等级建议：<strong>{{ task.conclusion?.grade || '未给出等级' }}</strong>
                <span v-if="!task.conclusion?.grade" class="muted">（{{ task.conclusion?.grade_unavailable_reason }}）</span></p>
              <p v-if="task.conclusion?.grade_basis?.length">等级依据：{{ task.conclusion.grade_basis.join('；') }}</p>
            </template>
            <ul v-if="(task.conclusion?.candidates || task.conclusion?.candidate_defect_types || []).length">
              <li v-for="item in task.conclusion?.candidates || task.conclusion?.candidate_defect_types" :key="item.name">
                {{ item.rank }}. {{ item.name }}（支持证据 {{ item.supporting?.length || 0 }} 条<span v-if="item.refuting?.length">，反证 {{ item.refuting.length }} 条</span>）
              </li>
            </ul>
            <p v-if="task.conclusion?.conflicts?.length">冲突：{{ task.conclusion.conflicts.join('；') }}</p>
            <p v-if="task.conclusion?.missing_information?.length">缺失信息：{{ task.conclusion.missing_information.join('；') }}</p>
          </div>
          <div v-if="canExport" class="row">
            <button class="text small" :disabled="busy" @click="download('md')">导出 Markdown</button>
            <button class="text small" :disabled="busy" @click="download('pdf')">导出 PDF</button>
          </div>
        </template>

        <h4>检修决策辅助</h4>
        <form @submit.prevent="runMaintenance">
          <label>设备类别<input v-model="maintenance.device_category" required placeholder="断路器 / 变压器" /></label>
          <label>缺陷或异常描述<input v-model="maintenance.description" required /></label>
          <button class="primary" :disabled="busy">获取建议</button>
        </form>
        <div v-if="maintenanceResult" class="conclusion">
          <p>建议处置：<strong>{{ maintenanceResult.recommended_disposal || '依据不足，未给出处置建议' }}</strong></p>
          <p class="muted">{{ maintenanceResult.disclaimer }}</p>
          <ul v-if="maintenanceResult.basis?.length"><li v-for="item in maintenanceResult.basis" :key="item">{{ item }}</li></ul>
          <p v-if="maintenanceResult.insufficient_reason" class="muted">{{ maintenanceResult.insufficient_reason }}</p>
        </div>

        <h4>巡视指导</h4>
        <form @submit.prevent="runInspection">
          <label>设备类别<input v-model="inspection.device_category" required /></label>
          <select v-model="inspection.scenario"><option>例行巡视</option><option>特殊巡视</option><option>季节性巡视</option></select>
          <button class="primary" :disabled="busy">获取指导</button>
        </form>
        <div v-if="inspectionResult" class="conclusion">
          <p v-if="!inspectionResult.standard_available" class="muted">{{ inspectionResult.unavailable_reason }}（不给出推测的数值标准）</p>
          <ul v-else><li v-for="(item, index) in inspectionResult.items" :key="index"><strong>{{ item.item }}</strong>：{{ item.criterion }}<br /><small>异常处置：{{ item.abnormal_handling }}</small></li></ul>
        </div>
      </div>

      <aside class="graph-detail">
        <h4>我的诊断报告</h4>
        <p v-if="!reports.length" class="muted">还没有诊断报告。</p>
        <ul class="report-list">
          <li v-for="report in reports" :key="report.report_id">
            <button class="text small" :disabled="busy" @click="loadReport(report.report_id)">
              {{ report.mode === 'DEFECT' ? '缺陷' : '故障' }} · {{ report.title || report.report_id }}
            </button>
            <small>{{ statusLabel(report.status) }}</small>
          </li>
        </ul>
      </aside>
    </div>
  </section>
</template>
<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { diagnosisApi, type DiagnosisTask } from '../api';

const mode = ref<'FAULT' | 'DEFECT'>('FAULT');
const query = ref(''), deviceSubdomain = ref(''), error = ref(''), busy = ref(false);
const images = ref<string[]>([]);
const fileInput = ref<HTMLInputElement | null>(null);
const task = ref<DiagnosisTask | null>(null);
const reports = ref<any[]>([]);
const maintenance = reactive({ device_category: '', description: '' });
const inspection = reactive({ device_category: '', scenario: '例行巡视' });
const maintenanceResult = ref<any>(null), inspectionResult = ref<any>(null);

const statusLabels: Record<string, string> = { RUNNING: '执行中', COMPLETE: '已完成', FAILED: '失败', CANCELLED: '已取消' };
const stepLabels: Record<string, string> = { intent: '意图解析', retrieve: '证据检索', hypothesize: '形成假设', verify: '假设核验', conflict: '冲突检测', grade: '等级评估', conclude: '结论生成' };
function statusLabel(value: string) { return statusLabels[value] || value; }
function stepLabel(value: string) { return stepLabels[value] || value; }

async function onImage(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0];
  if (!file) return;
  const buffer = await file.arrayBuffer();
  let binary = '';
  new Uint8Array(buffer).forEach(byte => { binary += String.fromCharCode(byte); });
  images.value = [btoa(binary)];
}
async function run() {
  busy.value = true; error.value = '';
  try {
    const created = await diagnosisApi.create({ mode: mode.value, query: query.value, attachments: images.value, device_subdomain: deviceSubdomain.value || undefined });
    task.value = await diagnosisApi.task(created.report_id);
    await loadReports();
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function cancel() {
  if (!task.value) return;
  busy.value = true;
  try { await diagnosisApi.cancel(task.value.report_id); task.value = await diagnosisApi.task(task.value.report_id); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function loadReport(reportId: string) {
  busy.value = true; error.value = '';
  try { task.value = await diagnosisApi.task(reportId); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function loadReports() { try { reports.value = (await diagnosisApi.reports()).reports; } catch { /* 列表失败不打断诊断 */ } }
const canExport = computed(() => !!task.value && task.value.status !== 'RUNNING');
async function download(fmt: 'md' | 'pdf') {
  if (!task.value) return;
  busy.value = true; error.value = '';
  try {
    const blob = await diagnosisApi.exportFile(task.value.report_id, fmt);
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${task.value.report_id.replace(/[:\/]/g, '-')}.${fmt}`;
    link.click();
    URL.revokeObjectURL(url);
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function runMaintenance() {
  busy.value = true; error.value = '';
  try { maintenanceResult.value = await diagnosisApi.maintenance({ ...maintenance }); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function runInspection() {
  busy.value = true; error.value = '';
  try { inspectionResult.value = await diagnosisApi.inspection({ ...inspection }); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
onMounted(loadReports);
</script>
