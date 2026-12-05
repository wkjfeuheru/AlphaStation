import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { errorMessage, type Workspace } from '../api'
import { automations, kinds, type Automation, type AutomationConfig, type Kind, type Rule, type Status } from '../api/automations'
import { Modal } from '../components/ui'

const schedules: Record<Kind, string> = {
  daily_news: '0 8 * * *', close_summary: '5 15 * * 1-5', price_alert: '* * * * 1-5', important_news: '*/5 * * * *',
}
function cadence(cron:string) {
  const parts = cron.split(' ')
  if (parts.length!==5 || parts[2]!=='*' || parts[3]!=='*') return 'custom'
  if (/^\d+$/.test(parts[0]) && /^\d+$/.test(parts[1]) && ['*','1-5'].includes(parts[4])) return parts[4]==='*'?'daily':'weekday'
  if (parts[1]==='*' && (parts[0]==='*' || /^\*\/\d+$/.test(parts[0])) && parts[4]==='*') return 'interval'
  return 'custom'
}

export function AutomationForm({ item, spaces, initialWorkspace, moreSpaces, save, close }: {
  item?: Automation; spaces: Workspace[]; initialWorkspace: string; moreSpaces: React.ReactNode
  save: (workspace: string, config: AutomationConfig) => Promise<void>; close: () => void
}) {
  const [workspaceId, setWorkspace] = useState(item?.workspace_id || initialWorkspace || spaces[0]?.id || '')
  const [kind, setKind] = useState<Kind>(item?.kind || 'daily_news')
  const [name, setName] = useState(item?.name || '')
  const [cron, setCron] = useState(item?.schedule_cron || schedules.daily_news)
  const [mode, setMode] = useState(cadence(item?.schedule_cron || schedules.daily_news))
  const [timezone, setTimezone] = useState(item?.timezone || 'Asia/Shanghai')
  const [instructions, setInstructions] = useState(item?.instructions || '')
  const [tool, setTool] = useState(item?.rule.tool || '')
  const [symbol, setSymbol] = useState(item?.rule.symbol || '')
  const [keywords, setKeywords] = useState((item?.rule.keywords || []).join('，'))
  const [metric, setMetric] = useState<Rule['metric']>(item?.rule.metric || 'change_pct')
  const [operator, setOperator] = useState<Rule['operator']>(item?.rule.operator || 'gte')
  const [threshold, setThreshold] = useState(String(item?.rule.threshold ?? '5'))
  const [params, setParams] = useState(item?.rule.params ? JSON.stringify(item.rule.params, null, 2) : '')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const market = kind === 'price_alert' || kind === 'close_summary'
  const sources = useQuery({queryKey:['automation-sources',workspaceId], enabled:!!workspaceId, queryFn:()=>automations.sources(workspaceId)})
  const available = sources.data?.items.filter(source => source.kinds?.includes(kind) ?? source.role === (market ? 'quote' : 'news')) || []
  const workspace = spaces.find(row => row.id === workspaceId)
  const source = available.find(source=>source.tool===tool)
  const sourceParams = source?.input_schema.properties as Record<string,{description?:string;type?:string}> | undefined
  const [minute,hour] = cron.split(' ')
  async function submit(status: Status) {
    if (pending) return
    setError('')
    try {
      if (!workspaceId || !name.trim()) throw Error('请选择工作区并填写任务名称')
      const rule: Rule = { tool }
      if (params.trim()) {
        const value: unknown = JSON.parse(params)
        if (typeof value !== 'object' || value === null || Array.isArray(value)) throw Error('来源参数须为 JSON 对象')
        rule.params = value as Record<string, unknown>
      }
      if (market) rule.symbol = symbol.trim()
      else rule.keywords = keywords.split(/[,，、\n]/).map(v => v.trim()).filter(Boolean)
      if (kind === 'price_alert') {
        if (!threshold.trim() || !Number.isFinite(Number(threshold))) throw Error('请填写有效的触发阈值')
        Object.assign(rule, {metric, operator, threshold:Number(threshold)})
      }
      if (status === 'active' && !available.some(source => source.tool === tool)) throw Error('请选择已启用且支持此任务的数据源')
      setPending(true)
      await save(workspaceId, {name:name.trim(), kind, schedule_cron:cron.trim(), timezone:timezone.trim(), instructions:instructions.trim(), rule, status})
    } catch (e) { setError(errorMessage(e)) }
    finally { setPending(false) }
  }
  return <Modal title={item ? '编辑定时任务' : '新建定时任务'} onClose={()=>{if (!pending) close()}} footer={<>
    <button className="btn" disabled={pending} onClick={close}>取消</button>
    {!item && <button className="btn" disabled={pending} onClick={()=>void submit('draft')}>保存草稿</button>}
    <button className="btn primary" disabled={pending} onClick={()=>void submit(item?.status || 'active')}>{item ? '保存修改' : '保存并启用'}</button>
  </>}>
    <div className="automation-form">
      <label className="field"><span>所属工作区</span><select value={workspaceId} disabled={!!item} onChange={e=>{setWorkspace(e.target.value);setTool('');setParams('')}}>
        <option value="">选择工作区</option>
        {workspaceId && !workspace && <option value={workspaceId}>{workspaceId}</option>}
        {spaces.map(ws=><option key={ws.id} value={ws.id}>{ws.name}</option>)}
      </select></label>{moreSpaces}
      <label className="field"><span>任务名称</span><input value={name} maxLength={160} onChange={e=>setName(e.target.value)} autoFocus/></label>
      <label className="field"><span>任务类型</span><select value={kind} onChange={e=>{
        const next = e.target.value as Kind
        setKind(next); setTool(''); setParams('')
        if (cron === schedules[kind]) {setCron(schedules[next]);setMode(cadence(schedules[next]))}
      }}>{Object.entries(kinds).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></label>
      <div className="form-grid-2">
        <label className="field"><span>运行频率</span><select value={mode} onChange={e=>{
          const next=e.target.value;setMode(next)
          if(next==='daily'||next==='weekday')setCron('0 8 * * '+(next==='daily'?'*':'1-5'))
          if(next==='interval')setCron('*/5 * * * *')
        }}><option value="daily">每天</option><option value="weekday">周一至周五</option><option value="interval">每隔几分钟</option><option value="custom">自定义 Cron</option></select></label>
        <label className="field"><span>时区</span><input value={timezone} onChange={e=>setTimezone(e.target.value)}/></label>
      </div>
      {mode==='custom' ? <label className="field"><span>执行时间（Cron）</span><input value={cron} onChange={e=>setCron(e.target.value)}/><small>分　时　日　月　周</small></label>
        : mode==='interval' ? <label className="field"><span>轮询间隔（分钟）</span><input type="number" min="1" max="59" value={minute==='*'?'1':minute.slice(2)}
          onChange={e=>setCron('*/'+e.target.value+' * * * *')}/></label> :
        <label className="field"><span>执行时刻</span><input type="time" value={hour.padStart(2,'0')+':'+minute.padStart(2,'0')} onChange={e=>{
          if(e.target.value){const [h,m]=e.target.value.split(':');setCron(Number(m)+' '+Number(h)+' * * '+(mode==='weekday'?'1-5':'*'))}
        }}/></label>}
      <label className="field"><span>数据源</span><select value={tool} onChange={e=>{setTool(e.target.value);setParams('')}}>
        <option value="">{sources.isPending && workspaceId ? '正在读取数据源' : '选择已启用的数据源'}</option>
        {tool && !available.some(s=>s.tool===tool) && <option value={tool}>{tool}（当前不可用）</option>}
        {available.map(s=><option key={s.tool} value={s.tool}>{s.label || s.tool} · {s.tool}</option>)}
      </select></label>
      {sources.error && <p role="alert">{errorMessage(sources.error)}</p>}
      {sources.isSuccess && !available.length && <p className="tiny">当前没有支持此任务的已启用来源，可先保存草稿。 <a href="#/settings?tab=gateway">查看数据网关</a></p>}
      {market ? <label className="field"><span>标的代码</span><input value={symbol} placeholder="如 600519.SH" onChange={e=>setSymbol(e.target.value)}/></label>
        : <label className="field"><span>关键词</span><input value={keywords} placeholder="用逗号分隔" onChange={e=>setKeywords(e.target.value)}/></label>}
      {kind==='price_alert' && <div className="automation-threshold">
        <label className="field"><span>指标</span><select value={metric} onChange={e=>setMetric(e.target.value as Rule['metric'])}><option value="change_pct">涨跌幅（%）</option><option value="price">价格</option></select></label>
        <label className="field"><span>触发条件</span><select value={operator} onChange={e=>setOperator(e.target.value as Rule['operator'])}><option value="gt">大于</option><option value="gte">大于等于</option><option value="lt">小于</option><option value="lte">小于等于</option></select></label>
        <label className="field"><span>阈值</span><input type="number" step="any" value={threshold} onChange={e=>setThreshold(e.target.value)}/></label>
      </div>}
      <details><summary>来源附加参数</summary>
        {sourceParams && <ul>{Object.entries(sourceParams).map(([key,p])=><li key={key}><code>{key}</code> · {p.description || p.type}</li>)}</ul>}
        <label className="field"><span>JSON 对象（可选）</span><textarea value={params} onChange={e=>setParams(e.target.value)} placeholder="{}"/></label>
      </details>
      <label className="field"><span>推送内容要求</span><textarea value={instructions} onChange={e=>setInstructions(e.target.value)}/></label>
      <p className="small">站内通知接收人 · {workspace?.owner.display_name || '工作区所有者'}</p>
      {error && <p className="notice red" role="alert">{error}</p>}
    </div>
  </Modal>
}

