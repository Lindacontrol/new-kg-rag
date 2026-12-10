<template>
  <section class="graph-view view">
    <div class="page-heading"><div><p class="eyebrow">知识网络</p><h1>知识图谱<span class="title-period">.</span></h1><p>当前活动知识代的节点与关系，点击节点查看详情。</p></div><span class="muted" v-if="overview.node_count">{{ overview.node_count }} 个节点 · {{ overview.relation_count }} 条关系</span></div>
    <header class="graph-toolbar">
      <input v-model="query" placeholder="按名称、别名或业务键搜索" @keyup.enter="search" />
      <select v-model="typeFilter" @change="search">
        <option value="">全部类型</option>
        <option v-for="(count, name) in overview.node_types" :key="name" :value="name">{{ name }}（{{ count }}）</option>
      </select>
      <button class="primary" :disabled="busy" @click="search">搜索</button>
      <button class="text" :disabled="busy" @click="loadOverview">刷新概览</button>
    </header>

    <p v-if="error" class="alert error" role="alert">{{ error }}</p>
    <p v-if="overview.truncated" class="muted" role="status">图谱较大，画布只展示前 {{ overview.nodes.length }} 个节点（共 {{ overview.node_count }} 个），搜索可定位其余节点。</p>
    <p v-if="!overview.node_count && !busy" class="empty-state">当前知识代没有可展示的图谱节点。</p>

    <div class="graph-body">
      <div class="graph-canvas" ref="canvas" @click="selected = ''">
        <svg :viewBox="`0 0 ${width} ${height}`" role="img" aria-label="知识图谱画布">
          <line v-for="edge in layout.edges" :key="edge.key" :x1="edge.x1" :y1="edge.y1" :x2="edge.x2" :y2="edge.y2" class="graph-edge" />
          <g v-for="node in layout.nodes" :key="node.node_id" :transform="`translate(${node.x} ${node.y})`" class="graph-node" :class="{ selected: selected === node.node_id }" @click.stop="select(node.node_id)">
            <circle :r="node.radius" :fill="colorOf(node.node_type)" />
            <text :y="node.radius + 14" text-anchor="middle">{{ truncate(node.name, 14) }}</text>
          </g>
        </svg>
        <ul class="graph-legend" aria-label="图例">
          <li v-for="(count, name) in overview.node_types" :key="name"><span class="legend-dot" :style="{ background: colorOf(String(name)) }"></span>{{ name }} {{ count }}</li>
        </ul>
      </div>

      <aside class="graph-detail">
        <p v-if="!detail" class="muted">点击节点查看详情。</p>
        <template v-else>
          <h3>{{ detail.node.name }}</h3>
          <dl>
            <dt>类型</dt><dd>{{ detail.node.node_type }}</dd>
            <dt>业务键</dt><dd class="mono">{{ detail.node.business_key }}</dd>
            <dt>节点 ID</dt><dd class="mono">{{ detail.node.node_id }}</dd>
          </dl>
          <h4>业务属性</h4>
          <dl><template v-for="(value, key) in detail.node.properties" :key="String(key)"><dt>{{ key }}</dt><dd>{{ formatValue(value) }}</dd></template></dl>
          <h4>关联（{{ detail.neighbors.edges.length }} 条边，{{ detail.neighbors.total_nodes }} 个邻居）</h4>
          <p v-if="detail.neighbors.truncated" class="muted">关联过多，仅展示前 {{ detail.neighbors.nodes.length }} 个。</p>
          <ul class="edge-list">
            <li v-for="edge in detail.neighbors.edges" :key="edge.relation_id">
              <span class="mono">{{ edge.from_id }}</span> -{{ edge.relation_type }}→ <span class="mono">{{ edge.to_id }}</span>
              <button v-if="isAdmin" class="text small" :disabled="busy" @click="removeRelation(edge.relation_id)">移除</button>
            </li>
          </ul>
          <template v-if="detail.can_edit">
            <p class="guard" v-if="detail.guard">人工保护：{{ detail.guard.decision }}</p>
            <p v-if="detail.blocking?.blocking?.length" class="alert error">存在阻断依赖，先修复再删除：{{ detail.blocking.blocking.join('，') }}</p>
            <div class="row">
              <button class="text small" :disabled="busy" @click="pin(detail.node.node_id)">人工锁定</button>
              <button class="text small danger" :disabled="busy" @click="previewDeletion(detail.node.node_id)">删除…</button>
            </div>
          </template>
        </template>

        <hr />
        <h4>新增节点</h4>
        <form @submit.prevent="createNode">
          <label>类型<input v-model="form.node_type" required placeholder="Asset / Event / Observation" /></label>
          <label>业务键<input v-model="form.business_key" required placeholder="asset:A-100" /></label>
          <label>名称<input v-model="form.name" required /></label>
          <label>属性 JSON<textarea v-model="form.properties" rows="3"></textarea></label>
          <button class="primary" :disabled="busy">新增</button>
        </form>
      </aside>
    </div>

    <dialog v-if="deletion" class="confirm" open>
      <h3>确认删除 {{ deletion.node.name }}</h3>
      <p>类型 {{ deletion.node.node_type }}，将同时移除 {{ deletion.affected_relations }} 条关联边。</p>
      <p>随节点移除：关系 {{ deletion.removed_with_node.relations }}、事件归属 {{ deletion.removed_with_node.memberships }}、检索单元 {{ deletion.removed_with_node.units }}。</p>
      <p v-if="deletion.blocked" class="alert error">{{ deletion.message }}</p>
      <div class="row">
        <button class="primary danger" :disabled="busy || deletion.blocked" @click="confirmDeletion">确认删除</button>
        <button class="text" @click="deletion = null">取消</button>
      </div>
    </dialog>
  </section>
</template>
<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { graphApi, type GraphDetail, type GraphEdge, type GraphNode, type GraphOverview } from '../api';

const props = defineProps<{ isAdmin: boolean }>();
const query = ref(''), typeFilter = ref(''), selected = ref(''), error = ref(''), busy = ref(false);
const overview = ref<GraphOverview>({ release_id: '', node_count: 0, relation_count: 0, node_types: {}, relation_types: {}, nodes: [], truncated: false });
const detail = ref<GraphDetail | null>(null);
const deletion = ref<any>(null);
const form = reactive({ node_type: '', business_key: '', name: '', properties: '{}' });
const width = 900, height = 620;

const palette = ['#3b6fd4', '#2f9e7a', '#b0642c', '#8a4fbf', '#b03a5b', '#4a7d9e', '#6d8b3a'];
function colorOf(type: string) { const names = Object.keys(overview.value.node_types).sort(); const index = Math.max(0, names.indexOf(type)); return palette[index % palette.length]; }
function truncate(value: string, size: number) { return value.length > size ? value.slice(0, size - 1) + '…' : value; }
function formatValue(value: unknown) { return value === null || value === undefined ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value); }

const detailEdges = ref<GraphEdge[]>([]);

const layout = computed(() => {
  const nodes: (GraphNode & { x: number; y: number; radius: number })[] = [];
  const byId = new Map<string, { x: number; y: number; radius: number }>();
  const list = overview.value.nodes;
  const types = [...new Set(list.map(n => n.node_type))];
  const radius = 18;
  types.forEach((type, ring) => {
    const group = list.filter(n => n.node_type === type);
    const ringRadius = 120 + ring * 90;
    group.forEach((node, i) => {
      const angle = (i / Math.max(1, group.length)) * Math.PI * 2 + ring * 0.5;
      const x = width / 2 + Math.cos(angle) * ringRadius * (group.length > 1 ? 1 : 0.3);
      const y = height / 2 + Math.sin(angle) * ringRadius * 0.8 * (group.length > 1 ? 1 : 0.3);
      const placed = { ...node, x, y, radius };
      nodes.push(placed);
      byId.set(node.node_id, placed);
    });
  });
  const edges: (GraphEdge & { key: string; x1: number; y1: number; x2: number; y2: number })[] = [];
  const seen = new Set<string>();
  // 画布上的连线来自选中节点的邻接边：概览只给节点，连线随选择出现。
  for (const edge of detailEdges.value) {
    const from = byId.get(edge.from_id), to = byId.get(edge.to_id);
    if (!from || !to || seen.has(edge.relation_id)) continue;
    seen.add(edge.relation_id);
    edges.push({ ...edge, key: edge.relation_id, x1: from.x, y1: from.y, x2: to.x, y2: to.y });
  }
  return { nodes, edges };
});

async function loadOverview() {
  busy.value = true; error.value = '';
  try { overview.value = await graphApi.overview(); detailEdges.value = []; }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function search() {
  busy.value = true; error.value = '';
  try {
    const result = await graphApi.search(query.value, typeFilter.value || undefined);
    overview.value = { ...overview.value, nodes: result.nodes, truncated: result.truncated };
    detailEdges.value = [];
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function select(nodeId: string) {
  selected.value = nodeId; busy.value = true; error.value = '';
  try {
    detail.value = await graphApi.node(nodeId);
    detailEdges.value = detail.value.neighbors.edges;
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function createNode() {
  busy.value = true; error.value = '';
  try {
    let properties: unknown;
    try { properties = JSON.parse(form.properties || '{}'); } catch { throw new Error('属性必须是合法 JSON'); }
    await graphApi.create({ node_type: form.node_type, business_key: form.business_key, name: form.name, properties });
    form.node_type = ''; form.business_key = ''; form.name = ''; form.properties = '{}';
    await loadOverview();
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function previewDeletion(nodeId: string) {
  busy.value = true; error.value = '';
  try { deletion.value = await graphApi.deletionPreview(nodeId); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function confirmDeletion() {
  busy.value = true; error.value = '';
  try {
    await graphApi.remove(deletion.value.node.node_id, { preview_token: deletion.value.token, expected_revision: deletion.value.node.entity_revision });
    deletion.value = null; detail.value = null; await loadOverview();
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function removeRelation(relationId: string) {
  busy.value = true; error.value = '';
  try { await graphApi.removeRelation(relationId); if (detail.value) await select(detail.value.node.node_id); await loadOverview(); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function pin(nodeId: string) {
  busy.value = true; error.value = '';
  try { await graphApi.pin(nodeId); if (detail.value) await select(nodeId); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
onMounted(loadOverview);
</script>
