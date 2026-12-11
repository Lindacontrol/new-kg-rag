<script setup lang="ts">
import { computed } from 'vue';

const props = defineProps<{ report: any }>();
const output = computed(() => props.report?.output || {});
const toolTrace = computed<any[]>(() => output.value.tool_trace || []);
const usage = computed(() => props.report?.model_usage || {});
const releaseId = computed(() => output.value.release_id || '');
const evidence = computed<any[]>(() => output.value.evidence || []);
const inapplicable = computed<any[]>(() => output.value.inapplicable_evidence || []);
const hypotheses = computed<any[]>(() => output.value.hypotheses || []);
const stateLabels: Record<string, string> = { denied: '已拒绝', ok: '成功', success: '成功', error: '失败' };
</script>

<template>
  <article class="report-evidence" aria-labelledby="report-section-evidence">
    <header><h2 id="report-section-evidence" tabindex="-1">证据与附件</h2><p>按来源查阅本次诊断使用的证据、假设与工具调用记录。</p></header>

    <section class="report-evidence-summary">
      <dl>
        <dt>适用证据</dt><dd>{{ evidence.filter((item: any) => item?.applicable !== false).length }} 条</dd>
        <dt>不适用证据</dt><dd>{{ inapplicable.length }} 条</dd>
        <dt>候选假设</dt><dd>{{ hypotheses.length }} 个</dd>
        <dt>工具调用</dt><dd>{{ toolTrace.length }} 次</dd>
        <template v-if="usage.rounds !== undefined"><dt>模型轮次</dt><dd>{{ usage.rounds }} 轮</dd></template>
        <template v-if="releaseId"><dt>知识快照</dt><dd class="mono">{{ releaseId }}</dd></template>
      </dl>
    </section>

    <section v-if="hypotheses.length" class="report-evidence-sources">
      <h3>候选假设与核验</h3>
      <details v-for="(item, i) in hypotheses" :key="item.name || i">
        <summary>{{ item.name }}<span class="muted"> · 支持 {{ item.supporting?.length || 0 }} / 反证 {{ item.refuting?.length || 0 }}</span></summary>
        <div class="source-record">
          <dl>
            <dt>支持证据</dt><dd>{{ item.supporting?.length ? item.supporting.join('；') : '无' }}</dd>
            <dt>反证</dt><dd>{{ item.refuting?.length ? item.refuting.join('；') : '无' }}</dd>
            <dt>核验状态</dt><dd>{{ item.unverified ? '无可用证据' : '已核验' }}</dd>
          </dl>
        </div>
      </details>
    </section>

    <section v-if="evidence.length" class="report-evidence-sources">
      <h3>证据索引（{{ evidence.length }}）</h3>
      <details v-for="(item, i) in evidence" :key="item.unit_id || i">
        <summary>{{ i + 1 }} · {{ item.evidence_level || '知识记录' }}<span v-if="item.subdomain"> · {{ item.subdomain }}</span></summary>
        <div class="source-record">
          <dl>
            <dt>适用性</dt><dd>{{ item.applicable === false ? '不适用' : '适用' }}</dd>
            <template v-if="item.unit_id"><dt>检索单元</dt><dd class="mono">{{ item.unit_id }}</dd></template>
            <template v-if="item.note"><dt>说明</dt><dd>{{ item.note }}</dd></template>
          </dl>
          <blockquote v-if="item.text">{{ item.text }}</blockquote>
        </div>
      </details>
    </section>

    <section v-if="inapplicable.length" class="report-evidence-index">
      <h3>不适用证据（{{ inapplicable.length }}）</h3>
      <dl><template v-for="(item, i) in inapplicable" :key="i"><dt>{{ item.unit_id || ('证据 ' + (i + 1)) }}</dt><dd>{{ item.note || item.text }}</dd></template></dl>
    </section>

    <section v-if="toolTrace.length" class="report-evidence-index">
      <h3>工具调用记录</h3>
      <table class="evidence-table">
        <thead><tr><th scope="col">工具</th><th scope="col">结果</th><th scope="col">说明</th></tr></thead>
        <tbody><tr v-for="(call, i) in toolTrace" :key="i"><td class="mono">{{ call.tool }}</td><td>{{ stateLabels[call.outcome] || call.outcome }}</td><td>{{ call.reason || call.detail || '—' }}</td></tr></tbody>
      </table>
    </section>

    <p v-if="!evidence.length && !inapplicable.length && !hypotheses.length && !toolTrace.length" class="report-evidence-empty">本报告没有可定位的证据或附件。</p>
  </article>
</template>
