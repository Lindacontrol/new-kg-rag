<template>
  <section class="graph-view graph-workspace kg-workspace view">
    <header class="kg-page-header">
      <div>
        <p class="kg-eyebrow">KNOWLEDGE GRAPH <span>连接领域知识</span></p>
        <h1>知识图谱</h1>
        <p class="kg-page-subtitle">探索输电线路故障知识，查看实体属性与关联关系</p>
      </div>
      <form class="kg-top-search" @submit.prevent="sidebarPanel = 'directory'; search()">
        <Icon name="search" :size="19" />
        <input v-model="query" aria-label="搜索节点名称或别名" placeholder="搜索实体名称、别名或关键词…" maxlength="256" />
        <button v-if="query" type="button" aria-label="清空搜索" @click="query = ''"><Icon name="close" :size="15" /></button>
        <button type="submit" aria-label="执行搜索"><Icon name="arrow" :size="17" /></button>
      </form>
    </header>

    <div class="kg-page-tabs" role="group" aria-label="图谱功能">
      <button class="kg-tab-active" aria-pressed="true"><Icon name="graph" :size="17" />图谱探索</button>
      <button v-if="isAdmin" @click="sidebarPanel = 'directory'; typeFilter = ''">实体管理<Icon name="chevron" :size="13" /></button>
      <button v-if="isAdmin" @click="sidebarPanel = 'filters'">关系管理<Icon name="chevron" :size="13" /></button>
      <span class="kg-view-summary" aria-label="当前图谱显示数量"><strong>{{ allNodes().length }}</strong> 实体<i /><strong>{{ allEdges().length }}</strong> 关系<span>当前已加载</span></span>
    </div>

    <p v-if="error" class="notice kg-notice error" role="alert"><span>{{ error }}</span><button class="text-button" @click="mode === 'search' ? search() : loadOverview()">重新加载</button><button class="icon-button" aria-label="关闭提示" @click="error = ''"><Icon name="close" :size="15" /></button></p>

    <div class="explorer-layout kg-layout">
      <section class="search-panel panel kg-sidebar" aria-labelledby="search-heading">
        <div class="panel-heading"><h2 id="search-heading">图谱探索</h2><span class="kg-panel-symbol"><Icon name="filter" :size="18" /></span></div>
        <div class="kg-side-switch" role="group" aria-label="左侧面板">
          <button :aria-pressed="sidebarPanel === 'filters'" @click="sidebarPanel = 'filters'">筛选设置</button>
          <button :aria-pressed="sidebarPanel === 'directory'" @click="sidebarPanel = 'directory'">实体目录<span>{{ allNodes().length }}{{ nextCursor ? '+' : '' }}</span></button>
        </div>

        <div v-show="sidebarPanel === 'filters'" class="kg-filter-controls">
          <div class="kg-filter-heading"><h3>实体类型</h3><button class="kg-reset-filter" aria-label="清除实体类型筛选" @click="typeFilter = ''"><Icon name="reset" :size="14" /></button></div>
          <p class="kg-filter-caption">单选筛选 · 数量为当前图中实体</p>
          <fieldset class="kg-type-list">
            <legend class="kg-sr-only">实体类型筛选，单选</legend>
            <label class="kg-type-option" :class="{ 'kg-type-selected': !typeFilter }"><input v-model="typeFilter" type="radio" name="graph-node-type" value="" /><span class="kg-type-dot" style="background:#a2b6d7" /><span>全部实体</span><small>{{ allNodes().length }}</small></label>
            <label v-for="(count, name) in overview.node_types" :key="name" class="kg-type-option" :class="{ 'kg-type-selected': typeFilter === String(name) }"><input v-model="typeFilter" type="radio" name="graph-node-type" :value="String(name)" /><span class="kg-type-dot" :style="{ background: colorOf(String(name)) }" /><span>{{ typeLabel(String(name)) }}</span><small>{{ count }}</small></label>
          </fieldset>
          <div class="kg-filter-section kg-relation-filter">
            <h3>关系类型</h3>
            <label class="kg-relation-select"><select v-model="relationType" aria-label="当前图中的关系类型"><option value="">全部关系</option><option v-for="item in relationOptions" :key="item.code" :value="item.code">{{ item.label }}</option></select><Icon name="chevron" :size="13" /></label>
            <p class="kg-filter-caption">仅筛选当前已加载的关系</p>
          </div>
          <div class="kg-filter-section kg-display-settings">
            <h3>显示设置</h3>
            <label><span>显示实体标签</span><input v-model="showNodeLabels" type="checkbox" role="switch" /></label>
            <label><span>显示关系名称</span><input v-model="showRelationLabels" type="checkbox" role="switch" /></label>
          </div>
        </div>

        <div v-show="sidebarPanel === 'directory'" class="kg-directory">
          <div class="results-heading"><span>{{ query.trim() ? '搜索结果' : '已加载实体' }}<small>{{ activeTypeLabel }}</small></span><span v-if="!busy">{{ directoryNodes.length }} 个{{ nextCursor ? '+' : '' }}</span><span v-else>搜索中…</span></div>
          <ul ref="listEl" class="results-list" role="listbox" tabindex="0" aria-label="实体目录，可用方向键浏览" :aria-busy="busy" @keydown="onListKeydown">
            <li v-if="busy && !directoryNodes.length" class="result-skeleton" aria-label="正在加载实体"><i v-for="index in 5" :key="index" /></li>
            <li v-else-if="!directoryNodes.length" class="empty-results"><Icon name="search" :size="28" /><strong>没有找到匹配实体</strong><p>试试其他关键词，或调整实体类型。</p></li>
            <li v-for="(node, index) in directoryNodes" :key="node.node_id" class="result-item" role="option" :aria-selected="selected === node.node_id" :aria-pressed="selected === node.node_id" :class="{ active: selected === node.node_id, keyboard: index === activeIndex }" :data-index="index" @click="activateIndex(index, true)" @dblclick="activateIndex(index, true); expandSelected()">
              <span class="node-dot" :style="{ background: colorOf(node.node_type) }" />
              <span class="result-copy"><strong>{{ node.name }}</strong><span>{{ typeLabel(node.node_type) }}</span></span>
              <Icon name="chevron" :size="13" />
            </li>
            <li v-if="nextCursor" class="load-more-wrap"><button class="load-more" :disabled="busy" @click="loadMore">{{ busy ? '正在加载…' : '加载更多实体' }}<Icon name="chevron" :size="13" /></button></li>
          </ul>
          <p v-if="overview.truncated && !nextCursor" class="limit-caption">已达到本次检索范围，请缩小条件。</p>
        </div>
        <div class="search-footer"><Icon name="eye" :size="14" /><span>从实体目录定位知识，点击关系查看记录状态</span></div>
      </section>

      <section class="graph-panel panel kg-graph-panel" aria-labelledby="graph-heading">
        <div class="graph-toolbar">
          <div class="kg-canvas-actions">
            <button class="icon-button" title="重新加载图谱" aria-label="重新加载图谱" :disabled="busy" @click="loadOverview"><Icon name="reset" :size="18" /></button>
            <button class="icon-button" title="复位视图" aria-label="复位图谱视图" @click="resetChart"><Icon name="expand" :size="18" /></button>
            <span />
          </div>
          <div class="graph-heading"><h2 id="graph-heading">{{ graphContext }}</h2><span class="scope-badge">{{ graphScopeLabel }}</span></div>
          <label class="kg-layout-select"><span class="kg-sr-only">图谱布局</span><select v-model="layoutMode" aria-label="图谱布局"><option value="force">力导向布局</option><option value="circular">环形布局</option></select><Icon name="chevron" :size="12" /></label>
        </div>
        <div class="canvas-wrap" :aria-busy="busy">
          <GraphCanvas ref="canvasRef" :nodes="canvasNodes" :edges="visibleEdges" :selected-id="selected" :selected-relation-id="selectedRelation || ''" :type-labels="TYPE_ZH" :node-colors="colorsByType" :show-node-labels="showNodeLabels" :show-relation-labels="showRelationLabels" :layout-mode="layoutMode" @select-node="onCanvasSelect" @select-relation="onCanvasRelation" @expand-node="onCanvasExpand" />
          <div class="canvas-caption"><span>拖动实体，探索知识联系</span><span>滚轮缩放 · 拖动空白平移</span></div>
          <div v-if="busy" class="canvas-loading" role="status"><span class="spinner" /> 正在加载图谱</div>
          <div v-else-if="!canvasNodes.length" class="empty-graph"><div class="empty-graph-icon"><Icon name="graph" :size="32" /></div><h3>当前范围暂无实体</h3><p>调整实体类型，或搜索感兴趣的知识。</p><button class="button subtle" @click="loadOverview">重新加载</button></div>
          <div class="canvas-controls" aria-label="图谱画布控制">
            <button class="icon-button" title="放大" aria-label="放大图谱" @click="canvasRef?.zoom(1.25)"><Icon name="plus" /></button>
            <button class="icon-button" title="缩小" aria-label="缩小图谱" @click="canvasRef?.zoom(0.8)"><Icon name="minus" /></button>
            <span />
            <button class="icon-button" title="复位视图" aria-label="居中并复位图谱" @click="resetChart"><Icon name="expand" :size="17" /></button>
          </div>
          <button v-if="nextCursor" class="button more-graph" :disabled="busy" @click="loadMore">{{ busy ? '加载中…' : '查看更多关联' }}<Icon name="plus" :size="15" /></button>
        </div>
        <div class="graph-legend" aria-label="按图例筛选实体">
          <button v-for="name in Object.keys(overview.node_types)" :key="name" :class="{ selected: typeFilter === String(name), faded: typeFilter && typeFilter !== String(name) }" :aria-pressed="typeFilter === String(name)" @click="chooseType(String(name))"><span :style="{ background: colorOf(String(name)) }" />{{ typeLabel(String(name)) }}</button>
        </div>
        <div class="graph-footnote"><span><i class="line-key" />明确记录<i class="line-key dashed" />否定、未知或待确认</span><span v-if="overview.truncated">当前显示部分关联{{ nextCursor ? '，可继续加载' : '，可选择实体展开' }}</span><span v-else-if="relationType">已筛选当前图中关系</span><span v-else>当前已加载的知识范围</span></div>
      </section>

      <aside class="detail-panel panel kg-detail-panel" aria-labelledby="detail-heading">
        <div class="panel-heading"><h2 id="detail-heading">{{ selectedRelation ? '关系详情' : '实体详情' }}</h2><button v-if="selected || selectedRelation" class="icon-button" aria-label="关闭详情" @click="closeDetails"><Icon name="close" :size="17" /></button><span v-else class="kg-panel-symbol"><Icon name="info" :size="17" /></span></div>
        <div v-if="!selected && !selectedRelation" class="empty-detail">
          <div class="detail-orbit"><span /><span /><span /><Icon name="graph" :size="30" /></div>
          <h3>发现知识之间的联系</h3>
          <p>选中一个实体或一条关系，<br />查看详细属性与关联信息。</p>
          <div class="detail-tip"><span>01</span>搜索或筛选感兴趣的实体</div>
          <div class="detail-tip"><span>02</span>点击实体，查看基本信息</div>
          <div class="detail-tip"><span>03</span>展开关联子图，继续探索</div>
          <template v-if="isAdmin">
            <hr class="detail-divider" />
            <form class="inspector-form" @submit.prevent="createNode">
              <h4>新增节点</h4>
              <label>类型<input v-model="form.node_type" required placeholder="Asset / Event / Observation" /></label>
              <label>业务键<input v-model="form.business_key" required placeholder="asset:A-100" /></label>
              <label>名称<input v-model="form.name" required /></label>
              <label>属性 JSON<textarea v-model="form.properties" rows="3" /></label>
              <button class="primary" :disabled="busy">新增</button>
            </form>
          </template>
        </div>
        <div v-else class="detail-scroll">
          <template v-if="detailNode">
            <div class="kg-detail-identity">
              <span class="kg-entity-icon" :style="{ color: colorOf(detailNode.node_type), background: `${colorOf(detailNode.node_type)}14` }"><Icon :name="iconForType(detailNode.node_type)" :size="27" /></span>
              <div><h3 class="detail-name">{{ detailNode.name }}</h3><div class="node-type-badge" :style="{ color: colorOf(detailNode.node_type) }">{{ typeLabel(detailNode.node_type) }}</div></div>
            </div>
            <p v-if="detailNode.aliases?.length" class="aliases">别名：{{ detailNode.aliases.join('、') }}</p>
            <p v-if="detailLoading" class="detail-loading" role="status">正在读取实体详情…</p>
          </template>
          <template v-else-if="selectedRelationEdge">
            <div class="kg-detail-identity">
              <span class="kg-entity-icon"><Icon name="link" :size="26" /></span>
              <div><h3 class="detail-name">{{ relLabel(selectedRelationEdge.relation_type) }}</h3><span class="node-type-badge">知识关联</span></div>
            </div>
            <div class="relation-endpoints"><button @click="select(selectedRelationEdge.from_id)">{{ nameOf(selectedRelationEdge.from_id) }}</button><Icon name="arrow" :size="16" /><button @click="select(selectedRelationEdge.to_id)">{{ nameOf(selectedRelationEdge.to_id) }}</button></div>
            <div class="assertion-card" :class="factTone(selectedRelationEdge.assertion?.fact_state)">
              <span>记录状态</span>
              <strong>{{ FACT_STATES[selectedRelationEdge.assertion?.fact_state || '']?.label || '未知' }}</strong>
              <p>{{ CERTAINTY_LABELS[selectedRelationEdge.assertion?.certainty || ''] || '尚未裁定' }}</p>
              <small v-if="selectedRelationEdge.assertion?.fact_state === 'not_observed'">本轮未观察到，不等于明确不存在。</small>
              <small v-else-if="selectedRelationEdge.assertion?.fact_state === 'unknown'">信息未提供或尚未确定，请勿视为肯定事实。</small>
              <small v-else-if="selectedRelationEdge.assertion?.fact_state === 'conflict'">候选信息存在冲突，尚未裁定。</small>
            </div>
          </template>
          <section class="property-section">
            <div class="section-title"><h4>基本信息</h4><span>{{ properties.length }} 项</span></div>
            <dl v-if="properties.length" class="property-list"><div v-for="[key, value] in properties" :key="key"><dt>{{ propLabel(key) }}</dt><dd :class="{ 'unknown-value': value === null }">{{ formatValue(value) }}</dd></div></dl>
            <p v-else class="muted compact">暂无补充属性。</p>
          </section>
          <section v-if="detailNode" class="related-section">
            <div class="section-title"><h4>关联信息</h4><span>当前图中 {{ nodeRelations.length }} 条</span></div>
            <button v-for="edge in nodeRelations" :key="edge.relation_id" class="related-item" @click="onCanvasRelation(edge.relation_id)">
              <span class="related-copy"><strong>{{ relLabel(edge.relation_type) }}</strong><span>{{ nameOf(edge.from_id === selected ? edge.to_id : edge.from_id) }}</span></span>
              <span class="fact-chip" :class="factTone(edge.assertion?.fact_state)">{{ FACT_STATES[edge.assertion?.fact_state || '']?.label || '未知' }}</span>
              <Icon name="chevron" :size="12" />
            </button>
            <p v-if="!nodeRelations.length" class="muted compact">可展开关联子图，或调整关系类型。</p>
          </section>
          <textarea v-if="detailError" class="detail-error" readonly :value="detailError" aria-label="详情读取错误" />
          <template v-if="isAdmin && detailNode">
            <p v-if="detail?.guard" class="guard">人工保护：{{ detail.guard.decision }}</p>
            <p v-if="detail?.blocking?.blocking?.length" class="alert error">存在阻断依赖，先修复再删除：{{ detail.blocking.blocking.join('，') }}</p>
            <div class="row admin-actions">
              <button class="text small" :disabled="busy" @click="pin(detailNode.node_id)">人工锁定</button>
              <button v-if="detail?.can_edit" class="text small danger" :disabled="busy" @click="previewDeletion(detailNode.node_id)">删除…</button>
            </div>
            <button v-for="edge in nodeRelations" :key="'rm-' + edge.relation_id" class="text small danger relation-remove" :disabled="busy" @click="removeRelation(edge.relation_id)">移除关系：{{ relLabel(edge.relation_type) }}</button>
          </template>
        </div>
        <div class="detail-footer">
          <button v-if="detailNode" class="button primary kg-expand-button" :disabled="busy || detailLoading" @click="expandSelected"><Icon name="graph" :size="18" />{{ busy ? '正在展开…' : '查看关联子图' }}<Icon name="arrow" :size="15" /></button>
          <span v-else><Icon name="shield" :size="14" />知识关系用于辅助理解与分析</span>
        </div>
      </aside>
    </div>
    <footer class="workspace-footer kg-workspace-footer"><span>知线 · 输电线路故障知识图谱</span><span>类型数量与关系数量均为当前加载范围</span></footer>

    <dialog v-if="deletion" class="confirm" open>
      <h3>确认删除 {{ deletion.node.name }}</h3>
      <p>类型 {{ typeLabel(deletion.node.node_type) }}，将同时移除 {{ deletion.affected_relations }} 条关联边。</p>
      <p>随节点移除：关系 {{ deletion.removed_with_node.relations }}、事件归属 {{ deletion.removed_with_node.memberships }}、检索单元 {{ deletion.removed_with_node.units }}。</p>
      <p v-if="deletion.blocked" class="alert error">{{ deletion.message }}</p>
      <div class="row"><button class="primary danger" :disabled="busy || deletion.blocked" @click="confirmDeletion">确认删除</button><button class="text" @click="deletion = null">取消</button></div>
    </dialog>
  </section>
</template>
<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue';
import GraphCanvas from './GraphCanvas.vue';
import Icon from './Icon.vue';
import { graphApi, type GraphDetail, type GraphEdge, type GraphNode, type GraphOverview } from '../api';

const props = defineProps<{ isAdmin: boolean }>();

const TYPE_ZH: Record<string,string>={Event:'事件',FaultEvent:'故障事件',Asset:'设备',Observation:'观测',Environment:'环境',Defect:'缺陷',TestRecord:'试验记录',InspectionRecord:'巡检记录',MaintenanceAction:'维护措施',Line:'线路',Tower:'杆塔',Equipment:'设备',Cause:'原因',TriggerObject:'触发物',Mechanism:'机理',FaultType:'故障类型',Measure:'措施',DeviceName:'装置名称写法',ProcedureClause:'规程条款'};
const REL_ZH: Record<string,string>={HAS_OBSERVATION:'具有观测',HAS_ENVIRONMENT:'具有环境条件',HAS_DEFECT:'有缺陷',HAS_TEST:'有试验',HAS_INSPECTION:'有巡检',HAD_MAINTENANCE:'有维护',INVOLVES_ASSET:'涉及设备',ON_LINE:'所属线路',INVOLVES_TOWER:'涉及杆塔',LOCATED_ON_TOWER:'位于杆塔',HAS_MEASURE:'采取措施',HAS_CAUSE:'关联原因',HAS_TRIGGER:'关联触发物',HAS_MECHANISM:'关联机理',HAS_FAULT_TYPE:'具有故障类型',REPORTED_DEVICE_NAME_VARIANT:'本案装置名称写法',PART_OF:'属于',LOCATED_IN_STATION:'位于站点',LOCATED_IN_BAY:'位于间隔',CONNECTED_TO_BUS:'连接母线',INSTALLED_ON:'安装于',PROTECTS:'保护',FED_BY:'由…供电',CONNECTED_TO_RING:'连接环网',APPLIES_TO:'适用于'};
const PROP_ZH: Record<string,string>={event_kind:'事件类型',event_date:'事件日期',asset_class:'设备类别',asset_id:'所属设备',feature_code:'观测特征',fact_state:'事实状态',certainty:'确定性',value:'取值',unit:'单位',name:'名称',line_id:'所属线路',tower_id:'所属杆塔',phase:'相别',voltage_level:'电压等级'};
const TYPE_COLORS: Record<string,string>={Event:'#cb7957',FaultEvent:'#cb7957',Line:'#567a98',Tower:'#7d8b9f',Asset:'#749eaa',Equipment:'#749eaa',Observation:'#21958b',Environment:'#83a878',Cause:'#b79b60',TriggerObject:'#9b87ad',Mechanism:'#668a9d',FaultType:'#b67e91',Measure:'#6d9c83',DeviceName:'#a07bcc',Defect:'#b03a5b',TestRecord:'#4a7d9e',InspectionRecord:'#6d8b3a',MaintenanceAction:'#c49002'};
const FACT_STATES: Record<string,{label:string; tone:string}>={present:{label:'有记录',tone:'positive'},absent:{label:'明确否定',tone:'negative'},unknown:{label:'未知',tone:'uncertain'},conflict:{label:'存在冲突',tone:'uncertain'},not_observed:{label:'本轮未观察到',tone:'uncertain'}};
const CERTAINTY_LABELS: Record<string,string>={asserted:'材料明确陈述',tentative:'暂定/推测',unresolved:'尚未裁定'};
const palette=['#3b6fd4','#2f9e7a','#b0642c','#8a4fbf','#b03a5b','#4a7d9e','#6d8b3a','#c49002'];

const query = ref(''), typeFilter = ref(''), relationType = ref('');
const selected = ref(''), selectedRelation = ref('');
const layoutMode = ref('force'), showNodeLabels = ref(true), showRelationLabels = ref(false);
const sidebarPanel = ref<'filters' | 'directory'>('filters');
const busy = ref(false), error = ref('');
const overview = ref<GraphOverview>({ release_id: '', node_count: 0, relation_count: 0, node_types: {}, relation_types: {}, nodes: [], edges: [], truncated: false });
const detail = ref<GraphDetail | null>(null), detailLoading = ref(false), detailError = ref('');
const deletion = ref<any>(null);
const form = reactive({ node_type: '', business_key: '', name: '', properties: '{}' });
const canvasRef = ref<InstanceType<typeof GraphCanvas> | null>(null);
const listEl = ref<HTMLElement | null>(null);
const activeIndex = ref(-1);
const extraNodes = ref<GraphNode[]>([]), extraEdges = ref<GraphEdge[]>([]);
const mode = ref<'overview' | 'search'>('overview');
const nextCursor = ref<string | null>(null);
const PAGE = 200;

const typeLabel = (t: string) => TYPE_ZH[t] || t;
const relLabel = (t: string) => REL_ZH[t] || t;
const propLabel = (k: string) => PROP_ZH[k] || k;
function colorOf(type: string) { if (TYPE_COLORS[type]) return TYPE_COLORS[type]; const names = Object.keys(overview.value.node_types).sort(); return palette[Math.max(0, names.indexOf(type)) % palette.length] || '#8296bc'; }
function iconForType(type: string) { return type === 'Measure' ? 'shield' : type === 'Observation' ? 'eye' : type === 'Equipment' || type === 'Asset' ? 'settings' : type === 'Cause' ? 'search' : 'graph'; }
function factTone(state?: string) { return FACT_STATES[state || '']?.tone || ''; }
function formatValue(v: unknown) { return v === null || v === undefined ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v); }

function allNodes(): GraphNode[] { const m = new Map<string, GraphNode>(); for (const n of [...overview.value.nodes, ...extraNodes.value]) m.set(n.node_id, n); return [...m.values()]; }
function allEdges(): GraphEdge[] { const m = new Map<string, GraphEdge>(); for (const e of [...(overview.value.edges || []), ...extraEdges.value]) m.set(e.relation_id, e); return [...m.values()]; }
function nameOf(id: string) { return allNodes().find(n => n.node_id === id)?.name || id; }

const directoryNodes = computed(() => {
  let nodes = allNodes();
  if (typeFilter.value) nodes = nodes.filter(n => n.node_type === typeFilter.value);
  return nodes;
});
const activeTypeLabel = computed(() => typeFilter.value ? typeLabel(typeFilter.value) : '全部实体类型');
const colorsByType = computed(() => { const out: Record<string, string> = {}; for (const name of Object.keys(overview.value.node_types)) out[name] = colorOf(name); return out; });
const relationOptions = computed(() => { const seen = new Set<string>(); return allEdges().filter(e => !seen.has(e.relation_type) && seen.add(e.relation_type)).map(e => ({ code: e.relation_type, label: relLabel(e.relation_type) })); });
const visibleEdges = computed(() => { const ids = new Set(canvasNodes.value.map(n => n.node_id)); return allEdges().filter(e => ids.has(e.from_id) && ids.has(e.to_id) && (!relationType.value || e.relation_type === relationType.value)); });
const canvasNodes = computed(() => typeFilter.value ? allNodes().filter(n => n.node_type === typeFilter.value) : allNodes());
const graphContext = computed(() => detailNode.value?.name || selectedRelationEdge.value ? (detailNode.value?.name || relLabel(selectedRelationEdge.value!.relation_type)) : query.value.trim() ? `“${query.value.trim()}” 搜索结果` : '全部知识');
const graphScopeLabel = computed(() => mode.value === 'search' ? '搜索范围' : '已加载范围');
const detailNode = computed(() => selected.value ? allNodes().find(n => n.node_id === selected.value) || null : null);
const selectedRelationEdge = computed<GraphEdge | null>(() => selectedRelation.value ? allEdges().find(e => e.relation_id === selectedRelation.value) || null : null);
const nodeRelations = computed(() => selected.value ? visibleEdges.value.filter(e => e.from_id === selected.value || e.to_id === selected.value) : []);
const properties = computed<[string, unknown][]>(() => {
  if (detailNode.value) return Object.entries(detailNode.value.properties || {});
  const edge = selectedRelationEdge.value;
  if (!edge) return [];
  const rows: [string, unknown][] = [['relation_type', edge.relation_type]];
  if (edge.assertion) for (const [k, v] of Object.entries(edge.assertion)) if (v !== undefined && v !== null) rows.push([k, v]);
  return rows;
});

function mergeInto(nodes: GraphNode[], edges: GraphEdge[]) {
  const nm = new Map(allNodes().map(n => [n.node_id, n])); for (const n of nodes) nm.set(n.node_id, n);
  const em = new Map(allEdges().map(e => [e.relation_id, e])); for (const e of edges) em.set(e.relation_id, e);
  overview.value = { ...overview.value, nodes: [...nm.values()], edges: [...em.values()] };
}
async function scrollActiveIntoView() {
  await nextTick();
  const el = listEl.value?.querySelector<HTMLElement>(`[data-index="${activeIndex.value}"]`);
  el?.scrollIntoView({ block: 'nearest' });
}
async function activateIndex(i: number, open: boolean) {
  const nodes = directoryNodes.value; if (i < 0 || i >= nodes.length) return;
  activeIndex.value = i; await scrollActiveIntoView();
  if (open) await select(nodes[i].node_id);
  else canvasRef.value?.focus(nodes[i].node_id);
}
async function onListKeydown(e: KeyboardEvent) {
  const len = directoryNodes.value.length; if (!len) return;
  if (e.key === 'ArrowDown') { e.preventDefault(); await activateIndex(Math.min(len - 1, activeIndex.value + 1), false); }
  else if (e.key === 'ArrowUp') { e.preventDefault(); await activateIndex(Math.max(0, activeIndex.value - 1), false); }
  else if (e.key === 'Home') { e.preventDefault(); await activateIndex(0, false); }
  else if (e.key === 'End') { e.preventDefault(); await activateIndex(len - 1, false); }
  else if (e.key === 'PageDown') { e.preventDefault(); await activateIndex(Math.min(len - 1, activeIndex.value + 10), false); }
  else if (e.key === 'PageUp') { e.preventDefault(); await activateIndex(Math.max(0, activeIndex.value - 10), false); }
  else if (e.key === 'Enter') { e.preventDefault(); if (activeIndex.value >= 0) await activateIndex(activeIndex.value, true); }
  else if (e.key === 'Escape') { e.preventDefault(); closeDetails(); activeIndex.value = -1; }
}
function chooseType(name: string) { typeFilter.value = typeFilter.value === name ? '' : name; }
function resetChart() { selected.value = ''; selectedRelation.value = ''; activeIndex.value = -1; canvasRef.value?.reset(); }
function closeDetails() { selected.value = ''; selectedRelation.value = ''; detail.value = null; detailError.value = ''; }

async function loadOverview() {
  busy.value = true; error.value = '';
  try {
    mode.value = 'overview';
    const r = await graphApi.overview(PAGE);
    overview.value = r; nextCursor.value = r.next_cursor || null; extraNodes.value = []; extraEdges.value = [];
    closeDetails(); activeIndex.value = r.nodes.length ? 0 : -1;
  } catch (e) { error.value = (e as Error).message; } finally { busy.value = false; }
}
async function search() {
  busy.value = true; error.value = '';
  try {
    mode.value = 'search';
    const r = await graphApi.search(query.value, typeFilter.value || undefined, PAGE);
    overview.value = { ...overview.value, nodes: r.nodes, edges: r.edges || [], truncated: r.truncated };
    nextCursor.value = r.next_cursor || null; extraNodes.value = []; extraEdges.value = [];
    closeDetails(); activeIndex.value = r.nodes.length ? 0 : -1;
  } catch (e) { error.value = (e as Error).message; } finally { busy.value = false; }
}
async function loadMore() {
  if (!nextCursor.value || busy.value) return;
  busy.value = true; error.value = '';
  try {
    if (mode.value === 'search') {
      const r = await graphApi.search(query.value, typeFilter.value || undefined, PAGE, 0, nextCursor.value);
      mergeInto(r.nodes, r.edges || []); nextCursor.value = r.next_cursor || null; overview.value.truncated = r.truncated;
    } else {
      const r = await graphApi.overview(PAGE, nextCursor.value);
      mergeInto(r.nodes, r.edges || []); nextCursor.value = r.next_cursor || null;
      overview.value = { ...overview.value, node_count: r.node_count, relation_count: r.relation_count, node_types: r.node_types, relation_types: r.relation_types, truncated: r.truncated };
    }
  } catch (e) {
    const msg = (e as Error).message;
    error.value = /409|已更新|stale/i.test(msg) ? '图谱已更新，游标失效，已刷新到第一页。' : msg;
    if (/409|已更新|stale/i.test(msg)) { if (mode.value === 'search') await search(); else await loadOverview(); }
  } finally { busy.value = false; }
}
async function select(nodeId: string) {
  selected.value = nodeId; selectedRelation.value = '';
  const idx = directoryNodes.value.findIndex(n => n.node_id === nodeId); if (idx >= 0) activeIndex.value = idx;
  canvasRef.value?.focus(nodeId);
  detailLoading.value = true; detailError.value = '';
  try { detail.value = await graphApi.node(nodeId); }
  catch (e) { detailError.value = (e as Error).message; detail.value = null; }
  finally { detailLoading.value = false; await scrollActiveIntoView(); }
}
function onCanvasSelect(n: GraphNode) { select(n.node_id); }
function onCanvasRelation(id: string) { selectedRelation.value = id; selected.value = ''; detail.value = null; }
function onCanvasExpand(n: GraphNode) { selected.value = n.node_id; expandSelected(); }
async function expandSelected() {
  if (!selected.value) return;
  busy.value = true; error.value = '';
  try {
    const sg = await graphApi.subgraph(selected.value, 2, 120);
    const nm = new Map(extraNodes.value.map(n => [n.node_id, n])); for (const n of sg.nodes) nm.set(n.node_id, n); extraNodes.value = [...nm.values()];
    const em = new Map(extraEdges.value.map(e => [e.relation_id, e])); for (const e of sg.edges) em.set(e.relation_id, e); extraEdges.value = [...em.values()];
    canvasRef.value?.focus(selected.value);
  } catch (e) { error.value = (e as Error).message; } finally { busy.value = false; }
}
async function createNode() {
  busy.value = true; error.value = '';
  try {
    let p: unknown; try { p = JSON.parse(form.properties || '{}'); } catch { throw new Error('属性必须是合法 JSON'); }
    await graphApi.create({ node_type: form.node_type, business_key: form.business_key, name: form.name, properties: p });
    form.node_type = ''; form.business_key = ''; form.name = ''; form.properties = '{}';
    await loadOverview();
  } catch (e) { error.value = (e as Error).message; } finally { busy.value = false; }
}
async function previewDeletion(id: string) { busy.value = true; error.value = ''; try { deletion.value = await graphApi.deletionPreview(id); } catch (e) { error.value = (e as Error).message; } finally { busy.value = false; } }
async function confirmDeletion() { busy.value = true; error.value = ''; try { await graphApi.remove(deletion.value.node.node_id, { preview_token: deletion.value.token, expected_revision: deletion.value.node.entity_revision }); deletion.value = null; closeDetails(); await loadOverview(); } catch (e) { error.value = (e as Error).message; } finally { busy.value = false; } }
async function removeRelation(id: string) { busy.value = true; error.value = ''; try { await graphApi.removeRelation(id); if (selectedRelation.value === id) selectedRelation.value = ''; if (selected.value) await select(selected.value); await loadOverview(); } catch (e) { error.value = (e as Error).message; } finally { busy.value = false; } }
async function pin(id: string) { busy.value = true; error.value = ''; try { await graphApi.pin(id); if (selected.value) await select(id); } catch (e) { error.value = (e as Error).message; } finally { busy.value = false; } }

watch(selected, () => { const idx = directoryNodes.value.findIndex(n => n.node_id === selected.value); activeIndex.value = idx; scrollActiveIntoView(); });
watch(typeFilter, () => { if (mode.value === 'search') search(); });
onMounted(loadOverview);
</script>
