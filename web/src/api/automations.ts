import { api, type Page } from './index'

export const kinds = {
  daily_news: '每日新闻', close_summary: '收盘总结', price_alert: '盘中异动', important_news: '重要消息',
} as const
export type Kind = keyof typeof kinds
export type Status = 'active' | 'paused' | 'draft'
export const statuses: Record<Status, string> = { active: '已启用', paused: '已暂停', draft: '草稿' }
export const runStates: Record<string, string> = {
  queued: '排队中', running: '运行中', succeeded: '已完成', failed: '失败', cancelled: '已撤销', skipped: '已跳过',
}
export type Rule = {
  tool?: string; params?: Record<string, unknown>; symbol?: string; keywords?: string[]
  metric?: 'price' | 'change_pct'; operator?: 'gt' | 'lt' | 'gte' | 'lte'; threshold?: number
}
export type AutomationConfig = {
  name: string; kind: Kind; schedule_cron: string; timezone: string; instructions: string; rule: Rule; status: Status
}
export type Automation = AutomationConfig & {
  id: string; workspace_id: string; version: number; last_run_at: string | null; last_run_id: string | null
  last_run_status: string | null; next_run_at: string | null; owner_id: string
}
export type Run = {
  id: string; automation_id: string; name: string; status: string; rule_version: number; scheduled_at: string
  started_at: string | null; ended_at: string | null; trigger: string; error: string | null
  result: {title?: string; body?: string; items?: {id:string;title:string;summary?:string;url?:string;published_at:string}[];
    sources?: {tool: string; title?: string; provenance_id?: string; as_of?: string; url?: string}[]} | null
}
export type ToolSource = {tool: string; role: 'news' | 'quote'; kinds: Kind[]; label: string; input_schema: Record<string, unknown>}
const base = '/api/v1/automations'
function queryString(filters: Record<string, string | null>) {
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries(filters)) if (value) params.set(name, value)
  return params.toString()
}
export const automations = {
  list: (workspace: string, q: string, status: string, cursor: string | null) =>
    api<Page<Automation>>(base + '?' + queryString({workspace_id: workspace, q, status, cursor})),
  get: (id: string) => api<Automation>(base + '/' + id),
  sources: (workspace: string) => api<{items: ToolSource[]}>(base + '/sources?' + queryString({workspace_id: workspace})),
  create: (workspace_id: string, config: AutomationConfig, key: string) => api<Automation>(base, {
    method: 'POST', headers:{'Idempotency-Key':key}, body: JSON.stringify({workspace_id, ...config}),
  }),
  update: (item: Automation, config: AutomationConfig) => api<Automation>(base + '/' + item.id, {
    method: 'PATCH', headers: {'If-Match': String(item.version)}, body: JSON.stringify(config),
  }),
  toggle: (item: Automation) => api<Automation>(base + '/' + item.id + (item.status === 'active' ? '/pause' : '/resume'), {
    method: 'POST', headers: {'If-Match': String(item.version)},
  }),
  remove: (item: Automation) => api<void>(base + '/' + item.id, {
    method: 'DELETE', headers: {'If-Match': String(item.version)},
  }),
  run: (id: string, key: string) => api<Run>(base + '/' + id + '/run', {method: 'POST', headers: {'Idempotency-Key': key}}),
  runs: (id: string, cursor: string | null) => api<Page<Run>>(base + '/' + id + '/runs?' + queryString({cursor})),
  result: (id: string, run: string) => api<Run>(base + '/' + id + '/runs/' + run),
}
export function dateTime(value: string | null, zone?: string) {
  if (!value) return '—'
  return new Intl.DateTimeFormat('zh-CN', {dateStyle:'short', timeStyle:'medium', timeZone:zone}).format(new Date(value))
}

