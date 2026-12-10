<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { authApi, setCsrf, type User, ApiError } from './api';
import ChatView from './components/ChatView.vue';
import DocAdmin from './components/DocAdmin.vue';
import GraphView from './components/GraphView.vue';
import DiagnosisView from './components/DiagnosisView.vue';
import ReportsView from './components/ReportsView.vue';
import AdminUsers from './components/AdminUsers.vue';
import Icon from './components/Icon.vue';
import BrandLogo from './components/BrandLogo.vue';
import BrandMark from './components/BrandMark.vue';
import landscape from './assets/login-landscape.svg';

type ViewKey = 'chat' | 'diagnosis' | 'graph' | 'reports' | 'docs' | 'admin';
const user = ref<User | null>(null);
const view = ref<ViewKey>('chat');
const ready = ref(false), busy = ref(false), error = ref(''), notice = ref('');
const mode = ref<'login' | 'register' | 'recover'>('login');
const username = ref(''), password = ref(''), newPassword = ref('');
const showPassword = ref(false);
const reg = ref({ username: '', email: '', password: '', confirm: '', role: 'user' });
const recoverForm = ref({ token: '', password: '', confirm: '' });

const navItems = computed(() => {
  const items: { key: ViewKey; label: string; icon: string; hint: string }[] = [
    { key: 'chat', label: '智能问答', icon: 'chat', hint: '多轮交流与图文分析' },
    { key: 'diagnosis', label: '诊断工作台', icon: 'activity', hint: '故障与缺陷诊断' },
    { key: 'graph', label: '知识图谱', icon: 'graph', hint: '节点与关系浏览' },
    { key: 'reports', label: '报告中心', icon: 'report', hint: '诊断报告管理' },
  ];
  if (user.value?.role === 'admin') {
    items.push({ key: 'docs', label: '故障数据', icon: 'upload', hint: '文档入库与发布' });
    items.push({ key: 'admin', label: '用户管理', icon: 'settings', hint: '账号管理' });
  }
  return items;
});
const currentNav = computed(() => navItems.value.find(i => i.key === view.value));
const isAdmin = computed(() => user.value?.role === 'admin');
const initial = computed(() => ((user.value?.display_name || user.value?.username || '?').trim().charAt(0) || '?').toUpperCase());

function expire() { user.value = null; setCsrf(''); error.value = '登录已失效，请重新登录。'; }
async function recheck() {
  busy.value = true; error.value = '';
  try { const u = await authApi.me(); setCsrf(u.csrf_token || ''); user.value = u; }
  catch (e) { if (!(e instanceof ApiError && e.status === 401)) error.value = (e as Error).message; }
  finally { busy.value = false; }
}
onMounted(async () => {
  window.addEventListener('session-expired', expire);
  await recheck();
  ready.value = true;
});
onUnmounted(() => window.removeEventListener('session-expired', expire));

function resetFeedback() { error.value = ''; notice.value = ''; showPassword.value = false; }
function switchMode(next: 'login' | 'register' | 'recover') { mode.value = next; resetFeedback(); password.value = ''; newPassword.value = ''; }

async function submitLogin() {
  busy.value = true; resetFeedback();
  try {
    const r = await authApi.login(username.value.trim(), password.value);
    setCsrf(r.csrf_token); user.value = r.user; password.value = '';
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function submitRegister() {
  resetFeedback();
  const name = reg.value.username.trim();
  if (name.length < 3) { error.value = '用户名至少 3 个字符。'; return; }
  if (reg.value.email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(reg.value.email.trim())) { error.value = '邮箱格式不正确。'; return; }
  if (reg.value.password.length < 12 || reg.value.password.length > 128) { error.value = '密码须为 12–128 个字符。'; return; }
  if (reg.value.password !== reg.value.confirm) { error.value = '两次输入的密码不一致。'; return; }
  busy.value = true;
  try {
    await authApi.register({ username: name, email: reg.value.email.trim(), password: reg.value.password, role: reg.value.role });
    const r = await authApi.login(name, reg.value.password);
    setCsrf(r.csrf_token); user.value = r.user;
    reg.value.password = ''; reg.value.confirm = '';
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function submitRecover() {
  resetFeedback();
  if (recoverForm.value.password.length < 12) { error.value = '新密码至少 12 个字符。'; return; }
  if (recoverForm.value.password !== recoverForm.value.confirm) { error.value = '两次输入的密码不一致。'; return; }
  busy.value = true;
  try {
    await authApi.recover(recoverForm.value.token.trim(), recoverForm.value.password);
    notice.value = '密码已重置，请使用新密码登录。';
    mode.value = 'login'; recoverForm.value = { token: '', password: '', confirm: '' };
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function logout() {
  busy.value = true; error.value = '';
  try { await authApi.logout(); user.value = null; setCsrf(''); view.value = 'chat'; }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function changePassword() {
  busy.value = true; error.value = ''; notice.value = '';
  try {
    await authApi.password(password.value, newPassword.value);
    user.value = null; setCsrf(''); password.value = ''; newPassword.value = '';
    notice.value = '密码已修改，请重新登录。'; mode.value = 'login';
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
const featureCards = [
  { icon: 'graph', title: '知识图谱', desc: '构建电力故障知识网络' },
  { icon: 'spark', title: '智能诊断', desc: '多维分析故障原因', tone: 'violet' },
  { icon: 'chat', title: '智能问答', desc: '专业知识交互查询', tone: 'sky' },
];
</script>

<template>
  <div v-if="!ready" class="boot" role="status"><span class="spinner"></span>正在验证登录状态…</div>

  <!-- 登录 / 注册 / 找回密码 -->
  <div v-else-if="!user" class="auth-page">
    <section class="auth-intro" aria-label="产品介绍">
      <BrandLogo />
      <div class="auth-intro-copy">
        <p class="auth-kicker">连接电力知识 · 洞察故障线索</p>
        <h1>输电线路<br>智能诊断系统</h1>
        <p class="auth-subtitle">融合知识图谱与大模型的<br class="auth-mobile-break">电力故障分析平台</p>
      </div>
      <img class="auth-landscape" :src="landscape" alt="青绿山坡上的蓝色输电塔与架空线路插画" />
      <div class="auth-features">
        <div v-for="card in featureCards" :key="card.title">
          <span class="auth-feature-icon" :class="card.tone"><Icon :name="card.icon" :size="25" /></span>
          <span><strong>{{ card.title }}</strong><small>{{ card.desc }}</small></span>
        </div>
      </div>
      <p class="auth-intro-caption"><i></i>从现象出发，让知识形成清晰联系</p>
    </section>

    <main class="auth-main">
      <section class="auth-card" :class="{ 'auth-card-expanded': mode !== 'login' }" aria-label="账号入口">
        <div v-if="mode !== 'recover'" class="auth-tabs" role="tablist" aria-label="账号入口切换">
          <button role="tab" :aria-selected="mode === 'login'" :disabled="busy" @click="switchMode('login')">用户登录</button>
          <button role="tab" :aria-selected="mode === 'register'" :disabled="busy" @click="switchMode('register')">用户注册</button>
        </div>
        <button v-else class="auth-back" @click="switchMode('login')"><Icon name="chevron" :size="14" /> 返回登录</button>

        <div v-if="mode === 'login'">
          <div class="auth-card-heading"><h2>欢迎回到知线</h2><p>登录账号，开启你的电力知识工作台</p></div>
          <form class="auth-form" @submit.prevent="submitLogin">
            <label for="login-username">账号</label>
            <div class="auth-input"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2z"/></svg><input id="login-username" v-model="username" autocomplete="username" placeholder="请输入用户名" required maxlength="64" :disabled="busy" /></div>
            <label for="login-password">密码</label>
            <div class="auth-input"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="10" width="16" height="12" rx="3"/><path d="M8 10V6a4 4 0 0 1 8 0v4M12 15v3"/></svg><input id="login-password" v-model="password" :type="showPassword ? 'text' : 'password'" autocomplete="current-password" placeholder="请输入密码" required maxlength="1024" :disabled="busy" /><button type="button" class="auth-password-toggle" :aria-label="showPassword ? '隐藏密码' : '显示密码'" :aria-pressed="showPassword" @click="showPassword = !showPassword"><Icon name="eye" :size="19" /></button></div>
            <div class="auth-form-options"><span><Icon name="shield" :size="14" /> 自动识别账号身份</span><button type="button" @click="switchMode('recover')">忘记密码？</button></div>
            <p v-if="error" class="auth-error" role="alert">{{ error }}</p>
            <p v-if="notice" class="auth-success" role="status">{{ notice }}</p>
            <button class="auth-submit" type="submit" :disabled="busy"><span v-if="busy" class="spinner"></span>{{ busy ? '正在登录…' : '登录' }}<Icon v-if="!busy" name="arrow" :size="18" /></button>
          </form>
          <div class="auth-account-note"><Icon name="shield" :size="18" /><p>普通用户与管理员统一登录<span>系统将根据账号身份匹配功能权限</span></p></div>
          <button v-if="error" class="text wide" type="button" :disabled="busy" @click="recheck">重新检查登录状态</button>
        </div>

        <div v-else-if="mode === 'register'">
          <div class="auth-card-heading"><h2>创建你的账号</h2><p>填写信息即可完成注册并直接登录</p></div>
          <p class="auth-preview-note"><span></span>注册成功后立即可登录使用，无需等待审核</p>
          <form class="auth-form" @submit.prevent="submitRegister">
            <fieldset class="auth-roles"><legend>选择身份</legend>
              <label :class="{ selected: reg.role === 'user' }"><input v-model="reg.role" type="radio" name="registration-role" value="user" /><span><strong>普通用户</strong><small>智能问答 · 知识图谱</small></span></label>
              <label :class="{ selected: reg.role === 'admin' }"><input v-model="reg.role" type="radio" name="registration-role" value="admin" /><span><strong>管理员</strong><small>文档管理 · 图谱维护</small></span></label>
            </fieldset>
            <label for="register-name">用户名</label>
            <div class="auth-input"><input id="register-name" v-model="reg.username" autocomplete="username" required minlength="3" maxlength="64" placeholder="请输入用户名" :disabled="busy" /></div>
            <label for="register-email">邮箱</label>
            <div class="auth-input"><input id="register-email" v-model="reg.email" type="email" autocomplete="email" maxlength="254" placeholder="请输入邮箱（可选）" :disabled="busy" /></div>
            <div class="auth-password-pair">
              <div><label for="register-password">设置密码</label><div class="auth-input"><input id="register-password" v-model="reg.password" type="password" autocomplete="new-password" required minlength="12" maxlength="128" placeholder="12–128位密码" :disabled="busy" /></div></div>
              <div><label for="register-confirm">确认密码</label><div class="auth-input"><input id="register-confirm" v-model="reg.confirm" type="password" autocomplete="new-password" required maxlength="128" placeholder="再次输入密码" :disabled="busy" /></div></div>
            </div>
            <p v-if="error" class="auth-error" role="alert">{{ error }}</p>
            <p v-if="notice" class="auth-success" role="status">{{ notice }}</p>
            <button class="auth-submit" type="submit" :disabled="busy"><span v-if="busy" class="spinner"></span>{{ busy ? '正在注册…' : '注册并登录' }}<span v-if="!busy">→</span></button>
          </form>
          <p class="auth-switch-note">已有账号？<button @click="switchMode('login')">立即登录</button></p>
        </div>

        <div v-else>
          <div class="auth-card-heading"><h2>找回密码</h2><p>先联系管理员核验身份，再使用一次性恢复令牌设置密码</p></div>
          <p class="auth-preview-note"><span></span>恢复令牌由管理员签发，使用一次后失效；本流程不发送邮件</p>
          <form class="auth-form" @submit.prevent="submitRecover">
            <label for="recover-token">恢复令牌</label>
            <div class="auth-input"><input id="recover-token" v-model="recoverForm.token" type="password" autocomplete="off" required minlength="20" maxlength="256" placeholder="粘贴管理员提供的恢复令牌" :disabled="busy" /></div>
            <div class="auth-password-pair">
              <div><label for="recover-password">新密码</label><div class="auth-input"><input id="recover-password" v-model="recoverForm.password" type="password" autocomplete="new-password" required minlength="12" maxlength="1024" placeholder="至少 12 个字符" :disabled="busy" /></div></div>
              <div><label for="recover-confirm">确认新密码</label><div class="auth-input"><input id="recover-confirm" v-model="recoverForm.confirm" type="password" autocomplete="new-password" required maxlength="1024" placeholder="再次输入新密码" :disabled="busy" /></div></div>
            </div>
            <p v-if="error" class="auth-error" role="alert">{{ error }}</p>
            <p v-if="notice" class="auth-success" role="status">{{ notice }}</p>
            <button class="auth-submit" type="submit" :disabled="busy"><span v-if="busy" class="spinner"></span>{{ busy ? '正在重置…' : '重置密码' }}<span v-if="!busy">→</span></button>
          </form>
          <p class="auth-switch-note">想起密码了？<button @click="switchMode('login')">返回登录</button></p>
        </div>
      </section>
      <p class="auth-footer">知线 · 输电线路故障智能诊断辅助系统</p>
    </main>
  </div>

  <!-- 首次登录强制改密 -->
  <div v-else-if="user.must_reset" class="auth-page reset-page">
    <form class="auth-card" @submit.prevent="changePassword">
      <BrandMark />
      <div class="auth-card-heading"><h2>请修改初始密码</h2><p>修改后重新登录，即可进入工作空间。</p></div>
      <div class="auth-form">
        <label for="current-password">当前密码</label>
        <div class="auth-input"><input id="current-password" v-model="password" type="password" autocomplete="current-password" required :disabled="busy" /></div>
        <label for="new-password">新密码</label>
        <div class="auth-input"><input id="new-password" v-model="newPassword" type="password" autocomplete="new-password" minlength="12" maxlength="1024" required placeholder="至少 12 个字符" :disabled="busy" /></div>
      </div>
      <p v-if="error" class="auth-error" role="alert">{{ error }}</p>
      <p v-if="notice" class="auth-success" role="status">{{ notice }}</p>
      <button class="auth-submit" type="submit" :disabled="busy">{{ busy ? '正在修改…' : '修改密码' }}</button>
      <button type="button" class="text wide" :disabled="busy" @click="logout">退出登录</button>
    </form>
  </div>

  <!-- 工作台 -->
  <div v-else class="app-shell">
    <aside class="nav-rail">
      <a class="rail-brand" href="./" title="知线"><BrandMark /></a>
      <div class="rail-divider"></div>
      <nav class="rail-nav" aria-label="主导航">
        <button v-for="item in navItems" :key="item.key" :class="{ selected: view === item.key }" :title="item.label + ' · ' + item.hint" @click="view = item.key">
          <span class="rail-icon"><Icon :name="item.icon" :size="20" /></span><span>{{ item.label }}</span>
        </button>
      </nav>
      <div class="rail-bottom"><span class="status-dot"></span><span>知识已发布</span></div>
    </aside>

    <div class="app-body">
      <header class="topbar">
        <div class="breadcrumbs"><span class="crumb-parent">知线工作台</span><span>›</span><strong>{{ currentNav?.label }}</strong></div>
        <div class="connection-label"><span class="status-dot"></span>已连接发布知识</div>
        <div class="top-divider"></div>
        <div class="account">
          <span class="avatar">{{ initial }}</span>
          <span class="account-name">{{ user.display_name || user.username }}</span>
          <span class="role-badge">{{ isAdmin ? '管理员' : '普通用户' }}</span>
          <button class="text" :disabled="busy" @click="logout">退出</button>
        </div>
      </header>

      <p v-if="error" class="alert error global-alert" role="alert">{{ error }}<button class="text small" @click="error = ''">关闭</button></p>
      <p v-if="notice" class="alert success global-alert" role="status">{{ notice }}</p>

      <main class="workspace-main">
        <ChatView v-if="view === 'chat'" />
        <DiagnosisView v-else-if="view === 'diagnosis'" />
        <GraphView v-else-if="view === 'graph'" :is-admin="isAdmin" />
        <ReportsView v-else-if="view === 'reports'" />
        <DocAdmin v-else-if="view === 'docs'" />
        <AdminUsers v-else-if="view === 'admin'" :current-user-id="user.user_id" @notice="notice = $event" @error="error = $event" />
      </main>
    </div>
  </div>
</template>
