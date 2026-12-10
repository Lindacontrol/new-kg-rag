<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { adminApi, type RegistrationRequest } from '../api';

const props = defineProps<{ currentUserId: string }>();
const emit = defineEmits<{ notice: [string]; error: [string] }>();
const busy = ref(false);
const users = ref<any[]>([]);
const registrations = ref<RegistrationRequest[]>([]);
const tab = ref<'users' | 'registrations'>('users');
const newUser = reactive({ username: '', password: '', display_name: '', role: 'user' });
const review = reactive<Record<string, { role: string; note: string }>>({});
const resetPwd = reactive<Record<string, string>>({});
const issuedToken = ref('');

const pendingCount = computed(() => registrations.value.filter(r => r.status === 'PENDING').length);
function reviewOf(r: RegistrationRequest) { return review[r.request_id] ?? (review[r.request_id] = { role: r.requested_role || 'user', note: '' }); }
async function act(fn: () => Promise<void>) {
  busy.value = true; emit('error', ''); emit('notice', '');
  try { await fn(); } catch (e) { emit('error', (e as Error).message); } finally { busy.value = false; }
}
async function refresh() {
  const [u, r] = await Promise.all([adminApi.users(), adminApi.registrations()]);
  users.value = u; registrations.value = r.items || [];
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
async function reviewRegistration(r: RegistrationRequest, decision: string) {
  const item = reviewOf(r);
  if (item.note.trim().length < 10) { emit('error', '请填写至少 10 个字符的审核记录。'); return; }
  await act(async () => {
    await adminApi.reviewRegistration(r.request_id, { decision, role: item.role, note: item.note.trim() });
    emit('notice', decision === 'approve' ? `已批准 ${r.username} 的注册申请。` : `已拒绝 ${r.username} 的注册申请。`);
    await refresh();
  });
}
onMounted(() => act(refresh));
</script>

<template>
  <section class="view">
    <div class="page-heading">
      <div><p class="eyebrow">账号治理</p><h1>用户管理<span class="title-period">.</span></h1><p>创建账号、停用启用、重置口令，以及审核公开注册申请。</p></div>
      <div class="row"><button class="text" :disabled="busy" @click="tab = 'users'">用户列表（{{ users.length }}）</button><button class="text" :disabled="busy" @click="tab = 'registrations'">注册审核<span v-if="pendingCount" class="status-pill warn"> 待处理 {{ pendingCount }}</span></button></div>
    </div>
    <p v-if="issuedToken" class="token-box" role="status">{{ issuedToken }}<br><small>请立即转交本人，用后即失效。</small></p>

    <template v-if="tab === 'users'">
      <div class="doc-panel">
        <h3>创建用户</h3><p class="muted">API 创建的账号首次登录必须改密；公开注册走下方「注册审核」。</p>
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
    </template>

    <template v-else>
      <div class="doc-panel">
        <h3>注册申请审核</h3>
        <p class="muted">申请身份不代表授权。请核验申请人身份与业务权限，填写审核记录（至少 10 字），再选择实际授予角色。批准后将按所选口令直接建号。</p>
        <p v-if="!registrations.length" class="empty-state">暂无注册申请。</p>
        <table v-else class="doc-table"><thead><tr><th>申请人</th><th>申请身份</th><th>状态</th><th>审核</th></tr></thead>
          <tbody><tr v-for="r in registrations" :key="r.request_id">
            <td><strong>{{ r.username }}</strong><br><small class="muted">{{ r.email || '未留邮箱' }} · {{ r.created_at?.slice(0, 10) }}</small></td>
            <td>{{ r.requested_role === 'admin' ? '管理员' : '普通用户' }}</td>
            <td><span class="status-pill" :class="r.status === 'PENDING' ? 'warn' : r.status === 'REJECTED' ? 'bad' : ''">{{ r.status === 'PENDING' ? '待审核' : r.status === 'APPROVED' ? '已通过' : '已拒绝' }}</span><br><small v-if="r.review_note" class="muted">{{ r.review_note }}</small></td>
            <td v-if="r.status === 'PENDING'"><div class="row">
              <select v-model="reviewOf(r).role" class="doc-input" style="width:120px" :disabled="busy"><option value="user">普通用户</option><option value="admin">管理员</option></select>
              <input v-model="reviewOf(r).note" class="doc-input" style="width:220px" placeholder="审核记录（至少10字）" :disabled="busy" />
              <button class="primary" :disabled="busy" @click="reviewRegistration(r, 'approve')">批准</button>
              <button class="text danger" :disabled="busy" @click="reviewRegistration(r, 'reject')">拒绝</button>
            </div></td>
            <td v-else class="muted">已处理</td>
          </tr></tbody>
        </table>
      </div>
    </template>
  </section>
</template>
