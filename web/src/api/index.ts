export type ApiError = { code: string; message: string; details?: Record<string, unknown> | null }

export class HttpError extends Error {
  status: number
  error: ApiError
  constructor(status: number, error: ApiError) {
    super(error.message)
    this.status = status
    this.error = error
  }
}

export type Workspace = {
  id: string; name: string; goal: string | null
  turn_warn_cny: string; turn_limit_cny: string
  root_path: string | null; root_status: 'bound' | 'unbound'; can_change_root: boolean
  owner: { id: string; display_name: string }; status: 'active' | 'archived'
  pinned: boolean; counts: { threads: number; plans: number; files: number; artifacts: number }
  last_activity_at: string; archived_at: string | null; created_at: string; updated_at: string; version: number
}

export type Thread = {
  scheduled_task_id?: string
  id: string; workspace_id: string; title: string | null; status: string
  created_by: string; last_turn_at: string | null; created_at: string; updated_at: string; version: number
}

export type FileItem = {
  id: string; workspace_id: string; path: string; name: string; mime: string | null
  size_bytes: number | null; sha256: string | null; removed_at: string | null
  origin: string; readonly: boolean; created_at: string
}

export type Page<T> = { items: T[]; next_cursor: string | null }

async function parse(response: Response) {
  const text = await response.text()
  const data = text ? JSON.parse(text) : null
  if (!response.ok) {
    const error = data?.error ?? { code: 'internal_error', message: '请求失败' }
    throw new HttpError(response.status, error)
  }
  return data
}

let csrfToken = ""
export function setCsrf(token?: string | null) { csrfToken = token || "" }

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  if (csrfToken && init.method && !["GET", "HEAD"].includes(init.method.toUpperCase())) headers.set("X-CSRF-Token", csrfToken)
  const response = await fetch(path, { ...init, headers })
  if (response.status === 401 && !path.startsWith("/api/v1/auth/")) window.dispatchEvent(new Event("session-expired"))
  return parse(response)
}

function getPage<T>(path: string, cursor: string | null, filters?: Record<string, string>) {
  const params = new URLSearchParams({ ...filters, limit: '200' })
  if (cursor) params.set('cursor', cursor)
  return api<Page<T>>(path + '?' + params)
}

export const workspaces = {
  list: (status = 'active', cursor: string | null = null) => getPage<Workspace>('/api/v1/workspaces', cursor, { status }),
  get: (id: string) => api<Workspace>('/api/v1/workspaces/' + id),
  create: (body: object) => api<Workspace>('/api/v1/workspaces', { method: 'POST', body: JSON.stringify(body) }),
  patch: (id: string, version: number, body: object) => api<Workspace>('/api/v1/workspaces/' + id, {
    method: 'PATCH', headers: { 'If-Match': String(version) }, body: JSON.stringify(body),
  }),
  archive: (id: string) => api<Workspace>('/api/v1/workspaces/' + id + '/archive', { method: 'POST' }),
  restore: (id: string) => api<Workspace>('/api/v1/workspaces/' + id + '/restore', { method: 'POST' }),
  remove: (id: string) => api<{workspace_id:string;storage_cleanup:'queued'}>('/api/v1/workspaces/' + id, { method: 'DELETE' }),
  bindRoot: (id: string, root_path: string) => api<Workspace>('/api/v1/workspaces/' + id + '/root', {
    method: 'PUT', body: JSON.stringify({ root_path }),
  }),
  threads: (id: string, cursor: string | null = null) => getPage<Thread>('/api/v1/workspaces/' + id + '/threads', cursor),
  files: (id: string, cursor: string | null = null) => getPage<FileItem>('/api/v1/workspaces/' + id + '/files', cursor),
}

export type ChatMessage = {
  id: string
  thread_id: string
  turn_id: string | null
  role: 'user' | 'assistant' | 'tool'
  content: string
  citations: Array<{ provenance_id?: string; source?: string; tool?: string; quote?: string; locator?: string; as_of?: string | null; pit_quality?: string | null; warnings?: string[] }>
  attachments: Array<{ file_id: string; name?: string | null; sha256?: string }>
  status?: string
  calculation_receipts?: {artifact_id:string;version:number;content_hash:string}[]
  calculation_receipt?: {artifact_id:string;version:number;content_hash:string}
  data_status?: string | null
  steers?: Steer[]
  created_at: string
}

export type Provenance = {
  availability?: string
  evidence_ids?: string[]
  review_limit?: string
  id: string
  turn_id: string | null
  plan_id: string | null
  task_run_id: string | null
  source: string
  tool: string | null
  params_redacted: Record<string, unknown> | null
  as_of: string | null
  fetched_at: string | null
  result_hash: string | null
  snippet: string | null
  locator: string | null
  status: string
  pit_quality: string | null
  cache_hit: boolean
  warnings: string[] | null
  created_at: string
}

export type ModelTier = {
  tier: string
  model_name: string
  provider: string
  status: string
  max_concurrency: number
  price_per_mtok: string
  latency_ms: number | null
  is_default: boolean
}

export type Connector = {
  id: string
  display_name: string
  transport: string
  endpoint: string
  auth: { type: string; header_name?: string | null }
  is_builtin: boolean
  enabled: boolean
  status: string
  discovered_tools: Array<{ name: string; description?: string; enabled: boolean }>
  enabled_tools: string[]
  last_error: string | null
  last_checked_at: string | null
  latency_ms: number | null
}

export type Steer = { steer_id: string; content: string; status: 'received' | 'applied' }
export type ChatTurn = { id: string; status: string; steers?: Steer[] }
export const threads = {
  create: (workspace_id: string, title?: string) => api<Thread>('/api/v1/threads', {
    method: 'POST', body: JSON.stringify({ workspace_id, title }),
  }),
  get: (id: string) => api<Thread>('/api/v1/threads/' + id),
  messages: (id: string, cursor: string | null = null) => getPage<ChatMessage>('/api/v1/threads/' + id + '/messages', cursor),
  activeTurn: (id: string, status: 'queued' | 'running') => api<Page<ChatTurn>>('/api/v1/threads/' + id + '/turns?status=' + status + '&limit=1'),
  steer: (id: string, turn_id: string, content: string, key: string) => api<Steer>('/api/v1/threads/' + id + '/steer', {
    method: 'POST', headers: {'Idempotency-Key': key}, body: JSON.stringify({turn_id,content,client_msg_id:key}),
  }),
  send: (id: string, content: string, idempotencyKey: string, skill_refs: {name:string;fingerprint:string}[] = [], attachments: string[] = []) => api<{ turn_id: string; status: string; seq: number }>('/api/v1/threads/' + id + '/messages', {
    method: 'POST',
    headers: { 'Idempotency-Key': idempotencyKey },
    body: JSON.stringify({ content, client_msg_id: idempotencyKey, skill_refs, attachments }),
  }),
  cancel: (id: string, turn_id: string) => api<{ id: string; status: string }>('/api/v1/threads/' + id + '/cancel', {
    method: 'POST', body: JSON.stringify({ turn_id }),
  }),
}

export const provenance = {
  get: (id: string) => api<Provenance>('/api/v1/provenance/' + encodeURIComponent(id)),
  list: (turnId: string) => api<Page<Provenance>>('/api/v1/provenance?limit=200&turn_id=' + encodeURIComponent(turnId)),
}

export const plans = {
  list: (status?: string, cursor: string | null = null) =>
    getPage<{ id: string; status: string }>('/api/v1/plans', cursor, status ? { status } : undefined),
}

export const approvals = {
  list: (status = 'pending', cursor: string | null = null) =>
    getPage<{ id: string; status: string }>('/api/v1/approvals', cursor, { status }),
}

export type CostGroup = 'tier' | 'plan' | 'workspace'
type CostTotals = { cost_cny: string; prompt_tokens: number; completion_tokens: number; model_calls: number }
type CostReport = {
  total: CostTotals
  unknown: { count: number; cost_cny: string; ttl_hours: number }
  groups: Array<CostTotals & { key: string }>
  next_cursor: string | null
}
type AuditRow = {
  id: string; action: string; actor_id: string; target_type: string | null
  target_id: string | null; detail: Record<string, unknown> | null; created_at: string
}

export const settings = {
  models: () => api<ModelTier[]>('/api/v1/settings/models'),
  connectors: () => api<Page<Connector>>('/api/v1/connectors?limit=200'),
  createConnector: (body: object) => api<Connector>('/api/v1/connectors', { method: 'POST', body: JSON.stringify(body) }),
  patchConnector: (id: string, body: object) => api<Connector>('/api/v1/connectors/' + id, { method: 'PATCH', body: JSON.stringify(body) }),
  testConnector: (id: string) => api<{ status: string; reachable: boolean; data_coverage: string; latency_ms: number; tools_discovered: number; message?: string | null }>('/api/v1/connectors/' + id + '/test', { method: 'POST' }),
  cost: (group: CostGroup, workspace: string, cursor: string | null) => {
    const query = new URLSearchParams({ group_by: group, limit: '20' })
    if (workspace) query.set('workspace_id', workspace)
    if (cursor) query.set('cursor', cursor)
    return api<CostReport>('/api/v1/cost?' + query)
  },
}
export const files = {
  upload: async (workspace_id: string, file: File, path?: string, planId?: string) => {
    const body = new FormData()
    body.set('workspace_id', workspace_id)
    if (path) body.set('path', path)
    if (planId) body.set('plan_id', planId)
    body.set('file', file)
    return api<FileItem>('/api/v1/files', { method: 'POST', body })
  },
  get: (id: string) => api<FileItem>('/api/v1/files/' + id),
  preview: (id: string) => api<{ file_id: string; preview_text: string; truncated: boolean }>('/api/v1/files/' + id + '/preview'),
  remove: (id: string) => api<null>('/api/v1/files/' + id, { method: 'DELETE', headers: { 'X-Confirm-Delete': 'true' } }),
  contentUrl: (id: string) => '/api/v1/files/' + id + '/content',
}

export const auditLogs = {
  list: (cursor: string | null) => {
    const query = new URLSearchParams({ limit: '20' })
    if (cursor) query.set('cursor', cursor)
    return api<Page<AuditRow>>('/api/v1/audit-logs?' + query)
  },
}

export function errorMessage(error: unknown) {
  if (error instanceof HttpError) return error.error.message
  if (error instanceof Error) return error.message
  return '请求失败'
}
