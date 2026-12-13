import { api, type Page } from './index'

export const frequencies = {once:'单次', daily:'每天', weekdays:'工作日', weekly:'每周', monthly:'每月'}
export type Frequency = keyof typeof frequencies
export type Status = 'active' | 'paused' | 'draft' | 'completed'
export const statuses: Record<Status, string> = {active:'已启用', paused:'已暂停', draft:'草稿', completed:'已结束'}
export const runStates: Record<string,string> = {
  queued:'排队中', running:'执行中', waiting:'等待处理', succeeded:'已完成', incomplete:'未完成', failed:'执行失败', cancelled:'已取消', skipped:'已跳过',
}
export type AutomationConfig = {
  name:string; instructions:string; status:Status; timezone:'Asia/Shanghai'
  schedule_type:Frequency
  schedule_config:{time:string; date?:string; weekdays?:number[]; day?:number}
  end_type:'never'|'date'|'count'; end_date:string|null; max_runs:number|null
}
export type Automation = AutomationConfig & {
  id:string; workspace_id:string; owner_id:string; version:number; run_count:number
  last_run_at:string|null; last_run_id:string|null; last_run_status:string|null; next_run_at:string|null
}
export type Run = {
  id:string; workspace_id:string; automation_id:string; status:string; trigger:'scheduled'|'manual'
  thread_id:string|null; turn_id:string|null; scheduled_at:string; started_at:string|null; ended_at:string|null
  outcome?:{status:string; reason:string; evidence_refs:string[]} | null
  error_code?:string|null
  error:string|null; task_snapshot:Omit<AutomationConfig,'status'> & {version:number}
}
export function cadence(item:Pick<AutomationConfig,'schedule_type'|'schedule_config'>) {
  const c=item.schedule_config
  const days=c.weekdays?.map(day=>'一二三四五六日'[day-1]).join('、')
  const frequency=c.date || (days ? '每周'+days : c.day ? '每月'+c.day+'日' : frequencies[item.schedule_type])
  return frequency+' '+c.time
}

// Asia/Shanghai civil dates, independent of the browser's time zone.
export function nextTime(item:AutomationConfig, now=Date.now()) {
  const c=item.schedule_config
  if (!c.time || (item.end_type==='date' && !item.end_date)) return ''
  const local=now+8*3600000
  const start=new Date(local)
  const [h,m]=c.time.split(':').map(Number)
  start.setUTCHours(h,m,0,0)
  if (item.schedule_type==='once') {
    if (!c.date || !(Date.parse(c.date+'T'+c.time+':00+08:00') > now)) return ''
    return c.date+' '+c.time
  }
  for(let n=0;n<=62;n++, start.setUTCDate(start.getUTCDate()+1)) {
    if(start.getTime()<=local) continue
    const date=start.toISOString().slice(0,10)
    if(item.end_date && date>item.end_date) return ''
    const day=start.getUTCDay() || 7
    if(item.schedule_type==='weekdays' && day>5) continue
    if(item.schedule_type==='weekly' && !c.weekdays?.includes(day)) continue
    if(item.schedule_type==='monthly' && c.day!==start.getUTCDate()) continue
    return date+' '+c.time
  }
  return ''
}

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

