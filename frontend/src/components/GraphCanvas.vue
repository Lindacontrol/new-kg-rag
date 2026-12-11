<template>
  <div ref="root" class="graph-canvas-root" role="img" :aria-label="`知识图谱，${nodes.length}个节点，${edges.length}条关系。可通过节点列表用键盘选择节点。`"></div>
</template>
<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'
import type { GraphEdge, GraphNode } from '../api'

const props = withDefaults(defineProps<{
  nodes: GraphNode[]; edges?: GraphEdge[]; selectedId?: string; selectedRelationId?: string
  layoutMode?: string; showNodeLabels?: boolean; showRelationLabels?: boolean
  typeLabels?: Record<string,string>; relationLabels?: Record<string,string>; nodeColors?: Record<string,string>
}>(), { edges: () => [], selectedId: '', selectedRelationId: '', layoutMode: 'force', showNodeLabels: true, showRelationLabels: false, typeLabels: () => ({}), relationLabels: () => ({}), nodeColors: () => ({}) })
const emit = defineEmits<{ (e:'select-node', n:GraphNode):void; (e:'select-relation', id:string):void; (e:'expand-node', n:GraphNode):void }>()
const root = ref<HTMLElement|null>(null)
let chart: echarts.ECharts|null = null
let observer: ResizeObserver|null = null
let pendingFocus = ''
let needsRender = true
let pendingReset = false

const FACT_ZH:Record<string,string>={present:'有记录',absent:'明确否定',unknown:'未知',conflict:'存在冲突',not_observed:'本轮未观察到'}
const CERT_ZH:Record<string,string>={asserted:'材料明确陈述',tentative:'暂定/推测',unresolved:'尚未裁定'}
function lighten(hex:string,amt:number){const h=/^#[0-9a-f]{6}$/i.test(hex)?hex.slice(1):'8296bc';return '#'+[0,2,4].map(o=>{const c=parseInt(h.slice(o,o+2),16);return Math.round(c+(255-c)*amt).toString(16).padStart(2,'0')}).join('')}
function visible(){return !!root.value && root.value.clientWidth>0 && root.value.clientHeight>0}
function ensureChart(){
  if(chart||!root.value) return
  chart = echarts.init(root.value)
  chart.on('click',(p:any)=>{
    if(p.dataType==='edge') emit('select-relation', String(p.data.id))
    else if(p.dataType==='node'){ const n=props.nodes.find(x=>x.node_id===p.data.id); if(n) emit('select-node', n) }
  })
  chart.on('dblclick',(p:any)=>{ if(p.dataType==='node'){ const n=props.nodes.find(x=>x.node_id===p.data.id); if(n) emit('expand-node', n) } })
  chart.on('finished', ()=>moveFocus())
}
function render(reset=false){
  needsRender=true; pendingReset ||= reset
  if(!visible()||!root.value) return
  ensureChart(); if(!chart) return
  const doReset=pendingReset; needsRender=false; pendingReset=false
  const nodes=props.nodes, edges=props.edges||[]
  if(!nodes.length){ chart.clear(); return }
  const density=nodes.length>45?'dense':nodes.length>10?'medium':'open'
  const nameById=new Map(nodes.map(n=>[n.node_id,n.name]))
  const selRel=edges.find(e=>e.relation_id===props.selectedRelationId)
  const highlighted=new Set<string>(props.selectedId?[props.selectedId]:[])
  for(const e of edges){ if(e.from_id===props.selectedId||e.to_id===props.selectedId||e===selRel){highlighted.add(e.from_id);highlighted.add(e.to_id)} }
  const hasSel=highlighted.size>0
  const colorFor=(t:string)=>props.nodeColors[t]||'#8296bc'
  const cats=[...new Set(nodes.map(n=>n.node_type))].map(t=>({name:t,itemStyle:{color:colorFor(t)}}))
  const data=nodes.map(n=>{
    const isSel=n.node_id===props.selectedId; const relevant=!hasSel||highlighted.has(n.node_id)
    const endpoint=!!selRel&&[selRel.from_id,selRel.to_id].includes(n.node_id)
    const core=['Event','FaultEvent','Line'].includes(n.node_type)
    const base=density==='open'?(core?60:46):density==='medium'?(core?38:29):(core?33:25)
    const col=colorFor(n.node_type)
    return {id:n.node_id,name:n.name,category:n.node_type,nodeType:n.node_type,symbolSize:isSel?base+(density==='open'?24:15):base+(endpoint?9:hasSel&&relevant?5:0),
      itemStyle:{color:{type:'radial',x:0.35,y:0.3,r:0.9,colorStops:[{offset:0,color:lighten(col,0.55)},{offset:0.65,color:lighten(col,0.12)},{offset:1,color:col}]},borderColor:isSel?lighten(col,0.67):lighten(col,0.79),borderWidth:isSel?9:endpoint?6:4,shadowBlur:isSel?27:relevant?13:2,shadowColor:lighten(col,0.55),opacity:relevant?1:0.4},
      label:{show:props.showNodeLabels&&(density==='open'||isSel||endpoint||hasSel&&relevant||core),position:'bottom',color:relevant?'#40577f':'#9aa9c2',fontSize:isSel?13:11,fontWeight:isSel||endpoint?700:500,distance:9,width:isSel?154:density==='open'?124:108,overflow:'truncate',padding:[4,7],backgroundColor:'#ffffffed',borderColor:'#eef2fb',borderWidth:1,borderRadius:6,formatter:(p:any)=>p.name}}
  })
  const idSet=new Set(data.map(d=>d.id))
  const links=edges.filter(e=>idSet.has(e.from_id)&&idSet.has(e.to_id)).map(e=>{
    const isSel=e.relation_id===props.selectedRelationId; const touches=e.from_id===props.selectedId||e.to_id===props.selectedId; const relevant=!hasSel||isSel||touches
    const st=e.assertion?.fact_state, cert=e.assertion?.certainty
    return {id:e.relation_id,source:e.from_id,target:e.to_id,name:props.relationLabels[e.relation_type]||e.relation_type,relationType:e.relation_type,symbolSize:[0,isSel?9:7],
      lineStyle:{color:st==='absent'?'#d78fa5':st==='conflict'?'#ceb369':isSel?'#7f82e8':'#b3c2e2',opacity:isSel?1:relevant?0.78:0.2,width:isSel?2.8:touches?1.9:1.4,curveness:0.07,type:st==='present'&&cert==='asserted'?'solid':'dashed'},
      label:{show:props.showRelationLabels,color:isSel?'#6c72cf':'#7b8db2',backgroundColor:isSel?'#f1f2ff':'#ffffffef',opacity:relevant?1:0.45,formatter:props.relationLabels[e.relation_type]||e.relation_type}}
  })
  const reduced=typeof window!=='undefined'&&window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  const resetZoom=density==='open'?0.88:density==='medium'?0.84:0.68
  chart.setOption({
    animationDurationUpdate:reduced?0:260,
    aria:{enabled:true,description:`当前图谱有${nodes.length}个节点、${edges.length}条关系。可通过节点列表用键盘选择节点，在右侧查看属性和关联。`},
    tooltip:{renderMode:'richText',confine:true,backgroundColor:'#fff',borderWidth:1,borderColor:'#e5ebf8',borderRadius:10,shadowBlur:22,shadowColor:'#496ab51a',textStyle:{color:'#354b73',fontSize:12,lineHeight:22},padding:[11,15],
      formatter:(p:any)=>{if(p.dataType==='edge'){const e=edges.find(x=>x.relation_id===p.data.id);if(!e)return'';const a=e.assertion||{};return `${nameById.get(e.from_id)||'节点'} → ${nameById.get(e.to_id)||'节点'}\n${props.relationLabels[e.relation_type]||e.relation_type}\n${FACT_ZH[a.fact_state||'']||'未知'} · ${CERT_ZH[a.certainty||'']||'尚未裁定'}`}return `${p.data.name}\n${props.typeLabels[p.data.nodeType||p.data.category]||p.data.nodeType||p.data.category}`}},
    legend:[{data:cats.map(c=>c.name)}],
    series:[{type:'graph',layout:props.layoutMode,roam:true,draggable:true,circular:{rotateLabel:false},
      force:{initLayout:'circular',repulsion:density==='open'?430:density==='medium'?360:155,gravity:0.055,edgeLength:density==='open'?[125,190]:density==='medium'?[145,195]:[85,145],friction:0.65,layoutAnimation:!reduced&&density==='dense'},
      scaleLimit:{min:0.15,max:5},edgeSymbol:['none','arrow'],edgeSymbolSize:[0,7],categories:cats,data,links,
      emphasis:{focus:'adjacency',scale:1.1,itemStyle:{opacity:1,shadowBlur:23},lineStyle:{width:2.5,opacity:1},label:{show:props.showNodeLabels,color:'#2c426b'},edgeLabel:{show:props.showRelationLabels}},
      labelLayout:{hideOverlap:true},lineStyle:{curveness:0.07},
      ...(doReset?{zoom:resetZoom,center:['50%','50%'] as any}:{})}]}, {notMerge:doReset})
}
function moveFocus(){
  if(!pendingFocus||!chart||!visible()) return
  const fid=pendingFocus; pendingFocus=''
  const idx=props.nodes.findIndex(n=>n.node_id===fid); if(idx<0) return
  try{ const c:any=chart as any; const pos=c.getModel().getSeriesByIndex(0).getData().getItemLayout(idx); const pt:any=c.convertToPixel({seriesIndex:0},pos); if(pt&&Number.isFinite(pt[0])&&Number.isFinite(pt[1])) chart.dispatchAction({type:'graphRoam',seriesIndex:0,dx:chart.getWidth()/2-pt[0],dy:chart.getHeight()/2-pt[1]}); }catch{}
}
function focus(nodeId:string){ pendingFocus=nodeId; const idx=props.nodes.findIndex(n=>n.node_id===nodeId); if(chart&&idx>=0&&visible()&&!needsRender){ try{chart.dispatchAction({type:'highlight',seriesIndex:0,dataIndex:idx})}catch{} chart.on('finished',()=>moveFocus()) } }
function zoom(factor:number){ if(!chart||!props.nodes.length||!visible()) return; chart.dispatchAction({type:'graphRoam',seriesIndex:0,zoom:factor,originX:chart.getWidth()/2,originY:chart.getHeight()/2}) }
function reset(){ pendingFocus=''; render(true) }
onMounted(()=>{
  observer=new ResizeObserver(()=>{ if(!visible()) return; if(!chart||needsRender) render(); chart?.resize() })
  if(root.value) observer.observe(root.value)
  render(true)
})
watch(()=>[props.nodes,props.edges,props.selectedId,props.selectedRelationId,props.showNodeLabels,props.showRelationLabels,props.layoutMode,props.nodeColors], async (values:any, previous:any)=>{ await nextTick(); render(values[6]!==previous?.[6]) }, {deep:true})
onBeforeUnmount(()=>{ observer?.disconnect(); chart?.dispose(); chart=null })
defineExpose({zoom,reset,focus,render})
</script>
<style scoped>.graph-canvas-root{width:100%;height:620px}</style>
