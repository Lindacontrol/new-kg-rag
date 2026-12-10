<template>
  <div>
    <h2>故障数据管理</h2>
    <input type="file" accept="application/pdf" @change="onFile" />
    <button @click="upload" :disabled="!file">上传</button>
    <p v-if="err" style="color:red">{{ err }}</p>
    <div v-if="task">
      <h3>任务 {{ task.task_id }} 状态: {{ task.status }}</h3>
      <p>阶段: {{ task.stage }}</p>
      <div v-if="task.status === 'awaiting_publish'">
        <h4>候选节点</h4>
        <label v-for="n in task.candidates?.nodes" :key="n.id"><input type="checkbox" v-model="selectedNodes" :value="n.id" /> {{ n.name }}</label>
        <h4>候选关系</h4>
        <label v-for="r in task.candidates?.relations" :key="r.id"><input type="checkbox" v-model="selectedRels" :value="r.id" /> {{ r.type }}</label>
        <button @click="publishAll">全选发布</button>
        <button @click="publishPartial">部分发布</button>
        <button @click="retry">退回重试</button>
      </div>
    </div>
    <h3>任务列表</h3>
    <ul><li v-for="t in tasks" :key="t.task_id" @click="loadTask(t.task_id)">{{ t.task_id }} - {{ t.status }}</li></ul>
  </div>
</template>
<script setup lang="ts">
import { ref, onMounted } from 'vue';
import { docsApi } from '../api';
const file = ref<File | null>(null);
const task = ref<any>(null);
const tasks = ref<any[]>([]);
const err = ref('');
const selectedNodes = ref<string[]>([]);
const selectedRels = ref<string[]>([]);

function onFile(e: any) { file.value = e.target.files?.[0] || null; }
async function upload() {
  if (!file.value) return;
  try { const t = await docsApi.upload(file.value); task.value = t; await loadTasks(); }
  catch (e: any) { err.value = e.message; }
}
async function loadTasks() { tasks.value = await docsApi.list(); }
async function loadTask(id: string) { task.value = await docsApi.status(id); selectedNodes.value = (task.value.candidates?.nodes || []).map((n: any) => n.id); selectedRels.value = (task.value.candidates?.relations || []).map((r: any) => r.id); }
async function publishAll() {
  selectedNodes.value = (task.value.candidates?.nodes || []).map((n: any) => n.id);
  selectedRels.value = (task.value.candidates?.relations || []).map((r: any) => r.id);
  await publishPartial();
}
async function publishPartial() {
  try { await docsApi.publish(task.value.task_id, { nodes: selectedNodes.value, relations: selectedRels.value }); task.value = await docsApi.status(task.value.task_id); }
  catch (e: any) { err.value = e.message; }
}
async function retry() { try { await docsApi.retry(task.value.task_id); task.value = await docsApi.status(task.value.task_id); } catch (e: any) { err.value = e.message; } }
onMounted(loadTasks);
</script>
EOF
