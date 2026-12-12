export const API_BASE = import.meta.env.VITE_API_BASE || '/api';
let csrf = '';
export function setCsrf(value: string) { csrf = value; }
export class ApiError extends Error { status: number; constructor(message: string, status: number) { super(message); this.status = status; } }
function errorMessage(detail: unknown, status: number): string {
  if (status >= 500) return '服务暂时不可用，请稍后重试；若持续失败，请联系管理员检查服务配置。';
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map(x => x.msg || '输入不符合要求').join('；');
  if (detail && typeof detail === 'object' && 'message' in detail) return String(detail.message);
  return ({401:'登录已失效，请重新登录',403:'无权操作或安全令牌已失效，请重新登录',404:'未找到请求的内容',409:'内容已变化，请刷新后重试',429:'请求过于频繁，请稍后重试'} as Record<number,string>)[status] || `请求失败（${status}）`;
}
export async function apiFetch(path: string, options: RequestInit = {}) {
  const headers = new Headers(options.headers);
  if (csrf) headers.set('X-CSRF-Token', csrf);
  let res: Response;
  try { res = await fetch(API_BASE + path, { ...options, headers, credentials: 'include' }); }
  catch (e) { if ((e as Error).name === 'AbortError') throw e; throw new Error('无法连接服务，请检查网络与后端是否启动。'); }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    if (res.status === 401 && !path.startsWith('/auth/')) window.dispatchEvent(new Event('session-expired'));
    throw new ApiError(errorMessage(body.detail || body.message, res.status), res.status);
  }
  return res;
}
export async function json<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !(options.body instanceof FormData) && !(options.body instanceof Blob)) headers.set('Content-Type','application/json');
  const res = await apiFetch(path,{...options, headers});
  return res.status === 204 ? undefined as T : res.json();
}
export interface User { user_id: string; username: string; display_name?: string; role: string; must_reset?: boolean; csrf_token?: string }
export interface Conversation { conversation_id: string; title: string; updated_at?: string; active_release_id?: string }
export interface Attachment { name?: string; mime_type?: string; data?: string; url?: string; data_url?: string }
export interface Message { message_id: string; role: string; content: string; status: string; turn_index: number; attachments?: Attachment[]; created_at?: string }
const body = (data: unknown) => JSON.stringify(data);
const id = encodeURIComponent;
export const authApi = {
  login: (username: string,password: string) => json<{user:User;csrf_token:string}>('/auth/login',{method:'POST',body:body({username,password})}),
  me: () => json<User>('/auth/me'), logout: () => json('/auth/logout',{method:'POST'}),
  register: (data:{username:string;email:string;password:string;role:string}) => json('/auth/register',{method:'POST',body:body(data)}),
  recover: (token:string,new_password:string) => json('/auth/recover',{method:'POST',body:body({token,new_password})}),
  password: (current_password:string,new_password:string) => json('/auth/change-password',{method:'POST',body:body({current_password,new_password})}),
};
export const adminApi = {
  users: () => json<any[]>('/admin/users'),
  createUser: (data:{username:string;password:string;display_name:string;role:string}) => json('/admin/users',{method:'POST',body:body(data)}),
  disableUser: (userId:string) => json(`/admin/users/${id(userId)}/disable`,{method:'POST'}),
  enableUser: (userId:string) => json(`/admin/users/${id(userId)}/enable`,{method:'POST'}),
  resetPassword: (userId:string,password:string) => json(`/admin/users/${id(userId)}/reset-password`,{method:'POST',body:body({password})}),
  recoveryToken: (userId:string) => json<{token:string;expires_at:string}>(`/admin/users/${id(userId)}/recovery-token`,{method:'POST'}),
};
export const qaApi = {
  conversations: () => json<Conversation[]>('/qa/conversations'),
  create: () => json<Conversation>('/qa/conversations',{method:'POST',body:body({title:''})}),
  detail: (c:string) => json<Conversation & {messages:Message[]}>(`/qa/conversations/${id(c)}`),
  rename: (c:string,title:string) => json(`/qa/conversations/${id(c)}`,{method:'PATCH',body:body({title})}),
  remove: (c:string) => json(`/qa/conversations/${id(c)}`,{method:'DELETE'}),
  stream: (c:string, data:unknown, signal:AbortSignal, action='ask/stream') => apiFetch(`/qa/conversations/${id(c)}/${action}`, {method:'POST',headers:{'Content-Type':'application/json','Accept':'text/event-stream'},body:body(data),signal}),
  stop: (c:string,_m?:string) => json(`/qa/conversations/${id(c)}/stop`,{method:'POST'}),
};
export interface DocJobItem { job_id: string; document_id: string; filename: string; status: string; phase: string; status_label?: string; phase_label?: string; error_message?: string | null; byte_size?: number; page_count?: number | null; uploaded_at?: string | null; updated_at?: string | null }
export const docsApi = {
  upload: (file:File) => json<{job_id:string;document_id:string;duplicate:boolean}>('/documents/upload?filename='+id(file.name),{method:'POST',headers:{'Content-Type':'application/pdf'},body:file}),
  list: (limit = 20, cursor?: string | null) => json<{items:DocJobItem[];next_cursor:string | null}>(`/documents/jobs?limit=${limit}${cursor ? `&cursor=${id(cursor)}` : ''}`),
  status: (j:string) => json<any>(`/documents/jobs/${id(j)}`),
  preview: (j:string) => json<any>(`/documents/jobs/${id(j)}/preview`),
  process: (j:string) => json<any>(`/documents/jobs/${id(j)}/process`,{method:'POST'}),
  extract: (j:string) => json<any>(`/documents/jobs/${id(j)}/extract`,{method:'POST'}),
  retry: (j:string) => json<any>(`/documents/jobs/${id(j)}/retry`,{method:'POST'}),
  edit: (j:string,revision:number,candidate:unknown) => json<any>(`/documents/jobs/${id(j)}/candidate`,{method:'PUT',body:body({revision,candidate})}),
  publish: (j:string,data:unknown) => json<any>(`/documents/jobs/${id(j)}/publish`,{method:'POST',body:body(data)}),
};
export interface GraphNode { node_id: string; node_type: string; business_key: string; name: string; aliases?: string[]; properties?: Record<string, unknown>; entity_revision?: number }
export interface GraphAssertion { statement_kind?: string; fact_state?: string; certainty?: string; available_stage?: string; available_step?: number; availability_basis?: string; review_status?: string }
export interface GraphEdge { relation_id: string; relation_type: string; from_id: string; to_id: string; properties?: Record<string, unknown>; assertion?: GraphAssertion }
export interface GraphOverview { release_id: string; node_count: number; relation_count: number; node_types: Record<string, number>; relation_types: Record<string, number>; nodes: GraphNode[]; edges?: GraphEdge[]; truncated: boolean; next_cursor?: string | null; offset?: number }
export interface GraphSubgraph { nodes: GraphNode[]; edges: GraphEdge[]; center: string; truncated: boolean; total_nodes: number }
export interface GraphMeta { release_id: string; node_count: number; relation_count: number; node_types: Record<string, number>; relation_types: Record<string, number> }
export interface GraphDetail { release_id: string; node: GraphNode; guard?: { decision: string } | null; neighbors: { nodes: GraphNode[]; edges: GraphEdge[]; truncated: boolean; total_nodes: number }; blocking?: { blocking: string[]; relations: string[]; memberships: string[]; units: string[] }; can_edit: boolean }
export const graphApi = {
  overview: (limit = 200, cursor?: string | null, offset = 0) => json<GraphOverview>(`/graph/overview?limit=${limit}&offset=${offset}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`),
  meta: () => json<GraphMeta>('/graph/meta'),
  subgraph: (nodeId: string, depth = 1, limit = 120) => json<GraphSubgraph>(`/graph/subgraph/${id(nodeId)}?depth=${depth}&limit=${limit}`),
  search: (q: string, nodeType?: string, limit = 50, offset = 0, cursor?: string | null) => json<{ release_id: string; nodes: GraphNode[]; edges?: GraphEdge[]; truncated: boolean; next_cursor?: string | null; offset?: number }>(`/graph/search?q=${id(q)}&limit=${limit}&offset=${offset}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}${nodeType ? `&node_type=${id(nodeType)}` : ''}`),
  node: (nodeId: string, depth = 1) => json<GraphDetail>(`/graph/node/${id(nodeId)}?depth=${depth}`),
  create: (data: unknown) => json('/graph/nodes', { method: 'POST', body: body(data) }),
  update: (nodeId: string, data: unknown) => json(`/graph/nodes/${id(nodeId)}`, { method: 'PUT', body: body(data) }),
  deletionPreview: (nodeId: string) => json(`/graph/nodes/${id(nodeId)}/deletion-preview`),
  remove: (nodeId: string, data: unknown) => json(`/graph/nodes/${id(nodeId)}`, { method: 'DELETE', body: body(data) }),
  addRelation: (data: unknown) => json('/graph/relations', { method: 'POST', body: body(data) }),
  removeRelation: (relationId: string) => json(`/graph/relations/${id(relationId)}`, { method: 'DELETE' }),
  pin: (nodeId: string, matchKeys?: string[]) => json(`/graph/nodes/${id(nodeId)}/pin`, { method: 'POST', body: body({ match_keys: matchKeys || null }) }),
  conflicts: () => json<{ conflicts: any[] }>('/graph/conflicts'),
};
export interface DiagnosisStep { step: string; summary: string; reason?: string }
export interface DiagnosisTask { report_id: string; owner_id: string; mode: string; title: string; status: string; created_at?: string; steps?: DiagnosisStep[]; tool_trace?: any[]; conclusion?: Record<string, any>; error?: string }
export interface ReportQuery { limit?: number; offset?: number; status?: string; object_keyword?: string; mode?: string }
export interface ReportPage { reports: any[]; total: number; limit: number; offset: number }
export const diagnosisApi = {
  create: (data: { mode: 'FAULT' | 'DEFECT'; query: string; attachments?: string[]; device_subdomain?: string }) => json<{ report_id: string; status: string; mode: string; release_id?: string; conclusion?: Record<string, any> }>('/diagnosis/tasks', { method: 'POST', body: body(data) }),
  task: (reportId: string) => json<DiagnosisTask>(`/diagnosis/tasks/${id(reportId)}`),
  cancel: (reportId: string) => json(`/diagnosis/tasks/${id(reportId)}/cancel`, { method: 'POST' }),
  reports: (query: ReportQuery = {}) => {
    const params = new URLSearchParams();
    if (query.limit) params.set('limit', String(query.limit));
    if (query.offset) params.set('offset', String(query.offset));
    if (query.status) params.set('status', query.status);
    if (query.object_keyword) params.set('object_keyword', query.object_keyword);
    if (query.mode) params.set('mode', query.mode);
    return json<ReportPage>(`/diagnosis/reports?${params.toString()}`);
  },
  exportFile: async (reportId: string, fmt: 'md' | 'pdf') => {
    const res = await apiFetch(`/diagnosis/reports/${id(reportId)}/export.${fmt}`);
    return res.blob();
  },
  report: (reportId: string) => json(`/diagnosis/reports/${id(reportId)}`),
  maintenance: (data: unknown) => json('/diagnosis/maintenance-advice', { method: 'POST', body: body(data) }),
  inspection: (data: unknown) => json('/diagnosis/inspection-guidance', { method: 'POST', body: body(data) }),
};
export async function consumeStream(response:Response, onEvent:(event:string,data:any)=>void) {
  if (!response.headers.get('Content-Type')?.includes('text/event-stream')) { onEvent('result',await response.json()); return; }
  const reader = response.body?.getReader();
  if (!reader) throw new Error('服务未返回可读取的消息流');
  const decoder = new TextDecoder(); let buffer=''; let complete=false;
  function dispatch(frame:string) {
    let event='message'; const lines:string[]=[];
    for (const line of frame.split('\n')) { if (line.startsWith('event:')) event=line.slice(6).trim(); if (line.startsWith('data:')) lines.push(line.slice(5).trimStart()); }
    if (!lines.length) return;
    const raw=lines.join('\n'); let data:any=raw;
    if (raw==='[DONE]') { complete=true; onEvent('done',{}); return; }
    try { data=JSON.parse(raw); } catch { /* Plain text delta is allowed by SSE. */ }
    if (['done','complete','completed','result','error'].includes(event) || ['done','complete','completed','error'].includes(data?.type)) complete=true;
    onEvent(event,data);
  }
  try {
    while(true) { const {done,value}=await reader.read(); buffer+=decoder.decode(value,{stream:!done}).replace(/\r\n/g,'\n'); let end:number; while((end=buffer.indexOf('\n\n'))>=0) { dispatch(buffer.slice(0,end)); buffer=buffer.slice(end+2); } if(done) break; }
    if(buffer.trim()) dispatch(buffer);
    if(!complete) throw new Error('连接在生成完成前中断，请重新生成。');
  } finally { await reader.cancel().catch(()=>{}); reader.releaseLock(); }
}
