<script setup lang="ts">
import { computed } from 'vue';

const props = defineProps<{ report: any }>();
const output = computed(() => props.report?.output || {});
const conclusion = computed(() => output.value.conclusion || {});
const candidates = computed<any[]>(() => conclusion.value.candidates || conclusion.value.candidate_defect_types || []);
const evidence = computed<any[]>(() => (output.value.evidence || []).filter((item: any) => item?.applicable !== false));
const inapplicable = computed<any[]>(() => output.value.inapplicable_evidence || []);
const steps = computed<any[]>(() => output.value.steps || []);
const localTime = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
const generatedAt = computed(() => { const stamp = props.report?.created_at ? Date.parse(props.report.created_at) : NaN; return Number.isFinite(stamp) ? localTime.format(stamp) + '（北京时间）' : '未提供'; });
const modeLabel = computed(() => props.report?.mode === 'DEFECT' ? '缺陷诊断' : '故障诊断');
const levelLabel: Record<string, string> = { procedure: '规程', standard: '标准', knowledge: '知识记录', case: '历史案例', input: '当前输入' };

function chapterId(index: number) { return 'report-section-' + (index + 1); }
defineExpose({ chapterId });
</script>

<template>
  <article class="business-paper" :aria-label="report?.title || '诊断报告'">
    <header class="paper-head">
      <p class="paper-kind">{{ modeLabel }} · 诊断报告</p>
      <h2>{{ report?.title || '未命名报告' }}</h2>
      <dl>
        <dt>生成时间</dt><dd>{{ generatedAt }}</dd>
        <dt>报告编号</dt><dd class="mono">{{ report?.report_id }}</dd>
        <dt>诊断状态</dt><dd>{{ report?.status }}</dd>
      </dl>
    </header>

    <section id="report-section-1" tabindex="-1">
      <h3>1. 输入摘要</h3>
      <p>{{ report?.input_summary || '未提供。' }}</p>
    </section>

    <section id="report-section-2" tabindex="-1">
      <h3>2. 诊断结论</h3>
      <p>{{ conclusion.summary || '（无结论）' }}</p>
      <p v-if="conclusion.evidence_level_note" class="muted">{{ conclusion.evidence_level_note }}</p>
      <dl v-if="conclusion.grade || conclusion.grade_unavailable_reason">
        <dt>等级建议</dt>
        <dd><strong v-if="conclusion.grade">{{ conclusion.grade }}</strong><span v-else class="muted">未给出等级：{{ conclusion.grade_unavailable_reason }}</span></dd>
        <template v-if="conclusion.grade_basis?.length"><dt>等级依据</dt><dd>{{ conclusion.grade_basis.join('；') }}</dd></template>
      </dl>
      <div v-if="candidates.length" class="paper-table">
        <table>
          <thead><tr><th scope="col">排序</th><th scope="col">候选原因</th><th scope="col">支持</th><th scope="col">反证</th></tr></thead>
          <tbody><tr v-for="item in candidates" :key="item.name"><td>{{ item.rank }}</td><td>{{ item.name }}</td><td>{{ item.supporting?.length || 0 }}</td><td>{{ item.refuting?.length || 0 }}</td></tr></tbody>
        </table>
      </div>
      <template v-if="conclusion.conflicts?.length"><h4>冲突</h4><ul><li v-for="item in conclusion.conflicts" :key="item">{{ item }}</li></ul></template>
      <template v-if="conclusion.missing_information?.length"><h4>缺失信息</h4><ul><li v-for="item in conclusion.missing_information" :key="item">{{ item }}</li></ul></template>
      <p v-if="conclusion.budget_reason" class="muted">预算：{{ conclusion.budget_reason }}</p>
    </section>

    <section id="report-section-3" tabindex="-1">
      <h3>3. 适用证据（{{ evidence.length }}）</h3>
      <p v-if="!evidence.length" class="muted">未检索到适用证据。</p>
      <div v-else class="paper-table">
        <table>
          <thead><tr><th scope="col">序号</th><th scope="col">证据来源</th><th scope="col">摘要</th></tr></thead>
          <tbody><tr v-for="(item, i) in evidence" :key="item.unit_id || i"><td>{{ i + 1 }}</td><td>{{ levelLabel[item.evidence_level] || item.evidence_level || '知识记录' }}</td><td>{{ item.text }}</td></tr></tbody>
        </table>
      </div>
      <details v-if="inapplicable.length" class="paper-details">
        <summary>不适用证据（{{ inapplicable.length }}）</summary>
        <ul><li v-for="(item, i) in inapplicable" :key="i">{{ item.text }}<span v-if="item.note" class="muted">（{{ item.note }}）</span></li></ul>
      </details>
    </section>

    <section id="report-section-4" tabindex="-1">
      <h3>4. 执行轨迹</h3>
      <ol class="paper-trace">
        <li v-for="(step, index) in steps" :key="index"><strong>{{ step.step }}</strong> {{ step.summary }}<span v-if="step.reason" class="muted">（{{ step.reason }}）</span></li>
      </ol>
      <p v-if="!steps.length" class="muted">未记录执行轨迹。</p>
    </section>
  </article>
</template>
