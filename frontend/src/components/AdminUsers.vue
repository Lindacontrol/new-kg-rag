<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { adminApi } from '../api';

const props = defineProps<{ currentUserId: string }>();
const emit = defineEmits<{ notice: [string]; error: [string] }>();
const busy = ref(false);
const users = ref<any[]>([]);
const newUser = reactive({ username: '', password: '', display_name: '', role: 'user' });
const resetPwd = reactive<Record<string, string>>({});
const issuedToken = ref('');

async function act(fn: () => Promise<void>) {
  busy.value = true; emit('error', ''); emit('notice', '');
  try { await fn(); } catch (e) { emit('error', (e as Error).message); } finally { busy.value = false; }
}
async function refresh() {
  users.value = await adminApi.users();
}
async function createUser() {
  if (newUser.password.length < 12) { emit('error', '口令至少需要 12 个字符。'); return; }
  await act(async () => {
    await adminApi.createUser({ username: newUser.username.trim(), password: newUser.password, display_name: newUser.display_name.trim(), role: newUser.role });
    newUser.username = ''; newUser.password = ''; newUser.display_name = '';
    emit('notice', '用户已创建，首次登录须修改初始密码。');
    await refresh();
  });
}
async function toggle(u: any) { await act(async () => { u.enabled ? await adminApi.disableUser(u.user_id) : await adminApi.enableUser(u.user_id); await refresh(); }); }
async function resetPassword(u: any) {
  const pwd = resetPwd[u.user_id] || '';
  if (pwd.length < 12) { emit('error', '重置口令至少需要 12 个字符。'); return; }
  await act(async () => { await adminApi.resetPassword(u.user_id, pwd); resetPwd[u.user_id] = ''; emit('notice', `已重置 ${u.username} 的口令，其现有会话已撤销。`); });
}
async function issueToken(u: any) {
  await act(async () => { const r = await adminApi.recoveryToken(u.user_id); issuedToken.value = `账号 ${u.username} 的一次性恢复令牌（至 ${r.expires_at}）：\n${r.token}`; });
}
onMounted(() => act(refresh));
</script>

<template>
  <section class="view">
    <div class="page-heading">
      <div><p class="eyebrow">账号治理</p><h1>用户管理<span class="title-period">.</span></h1><p>公开注册即时建号；这里可由管理员创建账号、停用启用与重置口令。</p></div>
    </div>
    <p v-if="issuedToken" class="token-box" role="status">{{ issuedToken }}<br><small>请立即转交本人，用后即失效。</small></p>

    <div class="doc-panel">
      <h3>创建用户</h3><p class="muted">管理员创建的账号首次登录须改密；公开注册即建号并可直接登录。</p>
      <form class="doc-form-grid" @submit.prevent="createUser">
        <label>用户名<input v-model="newUser.username" required maxlength="64" placeholder="登录账号" :disabled="busy" /></label>
        <label>显示名<input v-model="newUser.display_name" maxlength="128" placeholder="可选" :disabled="busy" /></label>
        <label>初始口令<input v-model="newUser.password" type="password" required minlength="12" maxlength="1024" placeholder="至少 12 个字符" :disabled="busy" /></label>
        <label>角色<select v-model="newUser.role" :disabled="busy"><option value="user">普通用户</option><option value="admin">管理员</option></select></label>
        <button class="primary" type="submit" :disabled="busy">创建用户</button>
      </form>
    </div>
    <div class="doc-panel">
      <h3>用户列表</h3>
      <p v-if="!users.length" class="empty-state">暂无用户。</p>
      <table v-else class="doc-table"><thead><tr><th>账号</th><th>角色</th><th>状态</th><th>操作</th></tr></thead>
        <tbody><tr v-for="u in users" :key="u.user_id">
          <td><strong>{{ u.display_name || u.username }}</strong><br><small class="muted">{{ u.username }}</small></td>
          <td>{{ u.role === 'admin' ? '管理员' : '普通用户' }}</td>
          <td><span class="status-pill" :class="!u.enabled ? 'bad' : u.must_reset ? 'warn' : ''">{{ !u.enabled ? '已停用' : u.must_reset ? '待改密' : '正常' }}</span></td>
          <td><div class="row">
            <input v-model="resetPwd[u.user_id]" type="password" class="doc-input" style="width:150px" placeholder="新口令（≥12）" :disabled="busy" />
            <button class="text small" :disabled="busy" @click="resetPassword(u)">重置口令</button>
            <button class="text small" :disabled="busy" @click="issueToken(u)">签发恢复令牌</button>
            <button v-if="u.user_id !== props.currentUserId" class="text small danger" :disabled="busy" @click="toggle(u)">{{ u.enabled ? '停用' : '启用' }}</button>
          </div></td>
        </tr></tbody>
      </table>
    </div>
  </section>
</template>
