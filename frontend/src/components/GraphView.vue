<template>
  <section class="graph-view graph-workspace view">
    <header class="graph-list-header">
      <div><p class="eyebrow">知识网络</p><h1>知识图谱</h1><p>力导向布局：拖动、缩放、点击节点看中文详情，双击展开邻居子图；节点列表支持键盘上下选择。</p></div>
      <span class="graph-header-count" v-if="overview.node_count">{{ overview.node_count }} 个节点 · {{ overview.relation_count }} 条关系</span>
    </header>
    <form class="graph-toolbar graph-controls" @submit.prevent="search">
      <label class="graph-search"><Icon name="search" :size="16" /><input v-model="query" placeholder="按名称、别名或业务键搜索" aria-label="按名称、别名或业务键搜索" @keydown.down.prevent="focusList" /></label>
      <label>类型<select v-model="typeFilter" @change="search"><option value="">全部类型</option><option v-for="(count, name) in overview.node_types" :key="name" :value="name">{{ name }}（{{ count }}）</option></select></label>
      <label>布局<select v-model="layoutMode"><option value="force">力导向</option><option value="circular">环形</option></select></label>
      <label class="graph-check"><input type="checkbox" v-model="showNodeLabels" /> 节点名</label>
      <label class="graph-check"><input type="checkbox" v-model="showRelationLabels" /> 关系名</label>
      <button class="primary" type="submit" :disabled="busy">搜索</button>
      <button class="text" type="button" :disabled="busy" @click="loadOverview">刷新概览</button>
      <button class="text" type="button" @click="expandSelected" :disabled="!selected || busy">展开邻居</button>
      <button class="text" type="button" @click="canvasRef?.zoom(1.25)" :disabled="!allNodes().length">放大</button>
      <button class="text" type="button" @click="canvasRef?.zoom(0.8)" :disabled="!allNodes().length">缩小</button>
      <button class="text" type="button" @click="resetChart">重置视图</button>
      <button v-if="nextCursor" class="text" type="button" :disabled="busy" @click="loadMore">加载更多（已显示 {{ allNodes().length }} 个）</button>
    </form>
    <p v-if="error" class="alert error" role="alert">{{ error }}</p>
    <p v-if="nextCursor" class="muted" role="status">图谱较大，已增量加载 {{ allNodes().length }} 个节点，可点“加载更多”继续分页拉取，或搜索/双击节点展开子图。</p>
    <p v-else-if="overview.truncated" class="muted" role="status">已展示全部样本节点。</p>
    <p v-if="!overview.node_count && !busy" class="empty-state">当前知识代没有可展示的图谱节点。</p>
    <div class="graph-body has-list">
      <aside class="graph-node-panel" aria-label="节点列表">
        <div class="node-panel-head"><h4>节点列表（{{ allNodes().length }}）</h4><span class="muted">↑↓ 选择 · Enter 打开 · Esc 清除</span></div>
        <ul ref="listEl" class="node-list" role="listbox" tabindex="0" aria-label="图谱节点，可用方向键浏览" @keydown="onListKeydown">
          <li v-for="(n, i) in allNodes()" :key="n.node_id" role="option" :aria-selected="n.node_id === selected" :class="{ active: i === activeIndex, selected: n.node_id === selected }" :data-index="i" @click="activateIndex(i, true)" @dblclick="activateIndex(i, true); expandSelected()">
            <span class="legend-dot" :style="{ background: colorOf(n.node_type) }"></span>
            <span class="node-list-name">{{ n.name }}</span>
            <span class="muted">{{ typeLabel(n.node_type) }}</span>
          </li>
          <li v-if="!allNodes().length" class="muted pad">暂无节点</li>
        </ul>
        <button v-if="nextCursor" class="text small" :disabled="busy" @click="loadMore">加载更多节点</button>
      </aside>
      <div class="graph-canvas">
        <GraphCanvas ref="canvasRef" :nodes="allNodes()" :edges="allEdges()" :selected-id="selected" :selected-relation-id="selectedRelation" :layout-mode="layoutMode" :show-node-labels="showNodeLabels" :show-relation-labels="showRelationLabels" :type-labels="TYPE_ZH" :relation-labels="REL_ZH" :node-colors="TYPE_COLORS" @select-node="onCanvasSelect" @select-relation="onCanvasRelation" @expand-node="onCanvasExpand" />
        <ul class="graph-legend" aria-label="图例"><li v-for="(count, name) in overview.node_types" :key="name"><span class="legend-dot" :style="{ background: colorOf(String(name)) }"></span>{{ typeLabel(String(name)) }} {{ count }}</li></ul>
      </div>
      <aside class="graph-detail graph-inspector">
        <header class="inspector-head"><h2>{{ detail ? '节点详情' : '节点检查器' }}</h2></header>
        <p v-if="!detail" class="muted">点击节点或在左侧列表按 ↑↓ + Enter 查看详情。</p>
        <template v-else>
          <h3>{{ detail.node.name }}</h3>
          <dl><dt>类型</dt><dd>{{ typeLabel(detail.node.node_type) }}（{{ detail.node.node_type }}）</dd><dt>业务键</dt><dd class="mono">{{ detail.node.business_key }}</dd><dt>节点 ID</dt><dd class="mono">{{ detail.node.node_id }}</dd><template v-if="detail.node.aliases?.length"><dt>别名</dt><dd>{{ detail.node.aliases.join('、') }}</dd></template></dl>
          <h4>业务属性</h4>
          <dl><template v-for="(value, key) in detail.node.properties" :key="String(key)"><dt>{{ propLabel(String(key)) }}</dt><dd>{{ formatValue(value) }}</dd></template></dl>
          <h4>关联（{{ detail.neighbors.edges.length }} 条边，{{ detail.neighbors.total_nodes }} 个邻居）</h4>
          <p v-if="detail.neighbors.truncated" class="muted">关联过多，仅展示前 {{ detail.neighbors.nodes.length }} 个。</p>
          <ul class="edge-list"><li v-for="edge in detail.neighbors.edges" :key="edge.relation_id"><button class="text small" @click="select(edge.from_id)">{{ nameOf(edge.from_id) }}</button> -{{ relLabel(edge.relation_type) }}→ <button class="text small" @click="select(edge.to_id)">{{ nameOf(edge.to_id) }}</button><span class="mono">（{{ edge.relation_type }}）</span><button v-if="isAdmin" class="text small" :disabled="busy" @click="removeRelation(edge.relation_id)">移除</button></li></ul>
          <template v-if="detail.can_edit"><p class="guard" v-if="detail.guard">人工保护：{{ detail.guard.decision }}</p><p v-if="detail.blocking?.blocking?.length" class="alert error">存在阻断依赖，先修复再删除：{{ detail.blocking.blocking.join('，') }}</p><div class="row"><button class="text small" :disabled="busy" @click="pin(detail.node.node_id)">人工锁定</button><button class="text small danger" :disabled="busy" @click="previewDeletion(detail.node.node_id)">删除…</button></div></template>
        </template>
        <hr /><h4>新增节点</h4>
        <form class="inspector-form" @submit.prevent="createNode"><label>类型<input v-model="form.node_type" required placeholder="Asset / Event / Observation" /></label><label>业务键<input v-model="form.business_key" required placeholder="asset:A-100" /></label><label>名称<input v-model="form.name" required /></label><label>属性 JSON<textarea v-model="form.properties" rows="3"></textarea></label><button class="primary" :disabled="busy">新增</button></form>
      </aside>
    </div>
    <dialog v-if="deletion" class="confirm" open><h3>确认删除 {{ deletion.node.name }}</h3><p>类型 {{ deletion.node.node_type }}，将同时移除 {{ deletion.affected_relations }} 条关联边。</p><p>随节点移除：关系 {{ deletion.removed_with_node.relations }}、事件归属 {{ deletion.removed_with_node.memberships }}、检索单元 {{ deletion.removed_with_node.units }}。</p><p v-if="deletion.blocked" class="alert error">{{ deletion.message }}</p><div class="row"><button class="primary danger" :disabled="busy || deletion.blocked" @click="confirmDeletion">确认删除</button><button class="text" @click="deletion = null">取消</button></div></dialog>
  </section>
</template>
<script setup lang="ts">
import { nextTick, onMounted, reactive, ref, watch } from 'vue';
import GraphCanvas from './GraphCanvas.vue';
import Icon from './Icon.vue';
import { graphApi, type GraphDetail, type GraphEdge, type GraphNode, type GraphOverview } from '../api';
const props = defineProps<{ isAdmin: boolean }>();
const query = ref(''), typeFilter = ref(''), selected = ref(''), selectedRelation = ref(''), error = ref(''), busy = ref(false), layoutMode = ref('force');
const showNodeLabels = ref(true), showRelationLabels = ref(false);
const overview = ref<GraphOverview>({ release_id: '', node_count: 0, relation_count: 0, node_types: {}, relation_types: {}, nodes: [], edges: [], truncated: false });
const detail = ref<GraphDetail | null>(null); const deletion = ref<any>(null);
const form = reactive({ node_type: '', business_key: '', name: '', properties: '{}' });
const canvasRef = ref<InstanceType<typeof GraphCanvas> | null>(null);
const listEl = ref<HTMLElement | null>(null);
const activeIndex = ref(-1);
const extraNodes = ref<GraphNode[]>([]); const extraEdges = ref<GraphEdge[]>([]);
const mode = ref<'overview' | 'search'>('overview');
const nextCursor = ref<string | null>(null);
const PAGE = 200;

const TYPE_ZH: Record<string,string>={Event:'事件',FaultEvent:'故障事件',Asset:'设备',Observation:'观测',Environment:'环境',Defect:'缺陷',TestRecord:'试验记录',InspectionRecord:'巡检记录',MaintenanceAction:'维护措施',Line:'线路',Tower:'杆塔',Equipment:'设备',Cause:'原因',TriggerObject:'触发物',Mechanism:'机理',FaultType:'故障类型',Measure:'措施',DeviceName:'装置名称写法',ProcedureClause:'规程条款'};
const REL_ZH: Record<string,string>={HAS_OBSERVATION:'具有观测',HAS_ENVIRONMENT:'具有环境条件',HAS_DEFECT:'有缺陷',HAS_TEST:'有试验',HAS_INSPECTION:'有巡检',HAD_MAINTENANCE:'有维护',INVOLVES_ASSET:'涉及设备',ON_LINE:'所属线路',INVOLVES_TOWER:'涉及杆塔',LOCATED_ON_TOWER:'位于杆塔',HAS_MEASURE:'采取措施',HAS_CAUSE:'关联原因',HAS_TRIGGER:'关联触发物',HAS_MECHANISM:'关联机理',HAS_FAULT_TYPE:'具有故障类型',REPORTED_DEVICE_NAME_VARIANT:'本案装置名称写法',PART_OF:'属于',LOCATED_IN_STATION:'位于站点',LOCATED_IN_BAY:'位于间隔',CONNECTED_TO_BUS:'连接母线',INSTALLED_ON:'安装于',PROTECTS:'保护',FED_BY:'由…供电',CONNECTED_TO_RING:'连接环网',APPLIES_TO:'适用于'};
const PROP_ZH: Record<string,string>={event_kind:'事件类型',event_date:'事件日期',asset_class:'设备类别',asset_id:'所属设备',feature_code:'观测特征',fact_state:'事实状态',certainty:'确定性',value:'取值',unit:'单位',name:'名称',line_id:'所属线路',tower_id:'所属杆塔',phase:'相别',voltage_level:'电压等级'};
const TYPE_COLORS: Record<string,string>={Event:'#cb7957',FaultEvent:'#cb7957',Line:'#567a98',Tower:'#7d8b9f',Asset:'#749eaa',Equipment:'#749eaa',Observation:'#21958b',Environment:'#83a878',Cause:'#b79b60',TriggerObject:'#9b87ad',Mechanism:'#668a9d',FaultType:'#b67e91',Measure:'#6d9c83',DeviceName:'#a07bcc',Defect:'#b03a5b',TestRecord:'#4a7d9e',InspectionRecord:'#6d8b3a',MaintenanceAction:'#c49002'};
const typeLabel=(t:string)=>TYPE_ZH[t]||t; const relLabel=(t:string)=>REL_ZH[t]||t; const propLabel=(k:string)=>PROP_ZH[k]||k;
const palette=['#3b6fd4','#2f9e7a','#b0642c','#8a4fbf','#b03a5b','#4a7d9e','#6d8b3a','#c49002'];
function colorOf(type:string){ if(TYPE_COLORS[type]) return TYPE_COLORS[type]; const names=Object.keys(overview.value.node_types).sort(); return palette[Math.max(0,names.indexOf(type))%palette.length]||'#8296bc'; }
function formatValue(v:unknown){return v===null||v===undefined?'—':typeof v==='object'?JSON.stringify(v):String(v);}
function allNodes():GraphNode[]{const m=new Map<string,GraphNode>(); for(const n of [...overview.value.nodes,...extraNodes.value]) m.set(n.node_id,n); return [...m.values()];}
function allEdges():GraphEdge[]{const m=new Map<string,GraphEdge>(); for(const e of [...(overview.value.edges||[]),...extraEdges.value]) m.set(e.relation_id,e); return [...m.values()];}
function nameOf(id:string){return allNodes().find(n=>n.node_id===id)?.name||id;}
function mergeInto(nodes: GraphNode[], edges: GraphEdge[]) {
  const nm = new Map(overview.value.nodes.map(n=>[n.node_id,n]));
  for(const n of nodes) nm.set(n.node_id,n);
  overview.value = { ...overview.value, nodes: [...nm.values()] };
  const em = new Map((overview.value.edges||[]).map(e=>[e.relation_id,e]));
  for(const e of edges) em.set(e.relation_id,e);
  overview.value.edges = [...em.values()];
}
function syncActiveToSelected() {
  const idx = allNodes().findIndex(n=>n.node_id===selected.value);
  activeIndex.value = idx;
  scrollActiveIntoView();
}
async function scrollActiveIntoView() {
  await nextTick();
  const el = listEl.value?.querySelector<HTMLElement>(`[data-index="${activeIndex.value}"]`);
  el?.scrollIntoView({ block: 'nearest' });
}
function focusList() { listEl.value?.focus(); if(activeIndex.value < 0 && allNodes().length) { activeIndex.value = 0; scrollActiveIntoView(); } }
async function activateIndex(i: number, open: boolean) {
  const nodes = allNodes(); if(i < 0 || i >= nodes.length) return;
  activeIndex.value = i; await scrollActiveIntoView();
  if(open) await select(nodes[i].node_id);
  else canvasRef.value?.focus(nodes[i].node_id);
}
async function onListKeydown(e: KeyboardEvent) {
  const len = allNodes().length; if(!len) return;
  if(e.key === 'ArrowDown') { e.preventDefault(); await activateIndex(Math.min(len-1, activeIndex.value+1), false); }
  else if(e.key === 'ArrowUp') { e.preventDefault(); await activateIndex(Math.max(0, activeIndex.value-1), false); }
  else if(e.key === 'Home') { e.preventDefault(); await activateIndex(0, false); }
  else if(e.key === 'End') { e.preventDefault(); await activateIndex(len-1, false); }
  else if(e.key === 'PageDown') { e.preventDefault(); await activateIndex(Math.min(len-1, activeIndex.value+10), false); }
  else if(e.key === 'PageUp') { e.preventDefault(); await activateIndex(Math.max(0, activeIndex.value-10), false); }
  else if(e.key === 'Enter') { e.preventDefault(); if(activeIndex.value>=0) await activateIndex(activeIndex.value, true); }
  else if(e.key === 'Escape') { e.preventDefault(); selected.value=''; selectedRelation.value=''; detail.value=null; activeIndex.value=-1; }
}
function resetChart(){ selected.value=''; selectedRelation.value=''; activeIndex.value=-1; canvasRef.value?.reset(); }
async function loadOverview() {
  busy.value=true; error.value='';
  try { mode.value='overview'; const r=await graphApi.overview(PAGE); overview.value=r; nextCursor.value=r.next_cursor||null; extraNodes.value=[]; extraEdges.value=[]; selectedRelation.value=''; activeIndex.value = r.nodes.length ? 0 : -1; }
  catch(e){ error.value=(e as Error).message; } finally{ busy.value=false; }
}
async function search() {
  busy.value=true; error.value='';
  try { mode.value='search'; const r=await graphApi.search(query.value, typeFilter.value||undefined, PAGE); overview.value={...overview.value, nodes:r.nodes, edges:r.edges||[], truncated:r.truncated}; nextCursor.value=r.next_cursor||null; extraNodes.value=[]; extraEdges.value=[]; selectedRelation.value=''; activeIndex.value = r.nodes.length ? 0 : -1; }
  catch(e){ error.value=(e as Error).message; } finally{ busy.value=false; }
}
async function loadMore() {
  if(!nextCursor.value || busy.value) return;
  busy.value=true; error.value='';
  try {
    if(mode.value==='search') {
      const r = await graphApi.search(query.value, typeFilter.value||undefined, PAGE, 0, nextCursor.value);
      mergeInto(r.nodes, r.edges||[]); nextCursor.value = r.next_cursor||null; overview.value.truncated = r.truncated;
    } else {
      const r = await graphApi.overview(PAGE, nextCursor.value);
      mergeInto(r.nodes, r.edges||[]); nextCursor.value = r.next_cursor||null; overview.value = { ...overview.value, node_count: r.node_count, relation_count: r.relation_count, node_types: r.node_types, relation_types: r.relation_types, truncated: r.truncated };
    }
  } catch(e){
    const msg=(e as Error).message;
    error.value = /409|已更新|stale/i.test(msg) ? '图谱已更新，游标失效，已刷新到第一页。' : msg;
    if(/409|已更新|stale/i.test(msg)) { if(mode.value==='search') await search(); else await loadOverview(); }
  } finally{ busy.value=false; }
}
async function select(nodeId:string){
  selected.value=nodeId;
  const idx=allNodes().findIndex(n=>n.node_id===nodeId); if(idx>=0) activeIndex.value=idx;
  canvasRef.value?.focus(nodeId);
  busy.value=true; error.value='';
  try{ detail.value=await graphApi.node(nodeId); }catch(e){ error.value=(e as Error).message; }finally{ busy.value=false; await scrollActiveIntoView(); }
}
function onCanvasSelect(n: GraphNode){ select(n.node_id); }
function onCanvasRelation(id: string){ selectedRelation.value=id; }
function onCanvasExpand(n: GraphNode){ selected.value=n.node_id; expandSelected(); }
async function expandSelected(){
  if(!selected.value) return; busy.value=true; error.value='';
  try{ const sg=await graphApi.subgraph(selected.value,2,120); const nm=new Map(extraNodes.value.map(n=>[n.node_id,n])); for(const n of sg.nodes) nm.set(n.node_id,n); extraNodes.value=[...nm.values()]; const em=new Map(extraEdges.value.map(e=>[e.relation_id,e])); for(const e of sg.edges) em.set(e.relation_id,e); extraEdges.value=[...em.values()]; canvasRef.value?.focus(selected.value); }
  catch(e){ error.value=(e as Error).message; }finally{ busy.value=false; }
}
async function createNode(){busy.value=true;error.value='';try{let p:unknown;try{p=JSON.parse(form.properties||'{}');}catch{throw new Error('属性必须是合法 JSON');}await graphApi.create({node_type:form.node_type,business_key:form.business_key,name:form.name,properties:p});form.node_type='';form.business_key='';form.name='';form.properties='{}';await loadOverview();}catch(e){error.value=(e as Error).message;}finally{busy.value=false;}}
async function previewDeletion(id:string){busy.value=true;error.value='';try{deletion.value=await graphApi.deletionPreview(id);}catch(e){error.value=(e as Error).message;}finally{busy.value=false;}}
async function confirmDeletion(){busy.value=true;error.value='';try{await graphApi.remove(deletion.value.node.node_id,{preview_token:deletion.value.token,expected_revision:deletion.value.node.entity_revision});deletion.value=null;detail.value=null;await loadOverview();}catch(e){error.value=(e as Error).message;}finally{busy.value=false;}}
async function removeRelation(id:string){busy.value=true;error.value='';try{await graphApi.removeRelation(id);if(detail.value)await select(detail.value.node.node_id);await loadOverview();}catch(e){error.value=(e as Error).message;}finally{busy.value=false;}}
async function pin(id:string){busy.value=true;error.value='';try{await graphApi.pin(id);if(detail.value)await select(id);}catch(e){error.value=(e as Error).message;}finally{busy.value=false;}}
watch(selected, syncActiveToSelected);
onMounted(loadOverview);
</script>
