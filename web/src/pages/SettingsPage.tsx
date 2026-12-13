import { FormEvent, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, auditLogs, Connector, errorMessage, settings, workspaces } from '../api'
import { Icon } from '../components/icons'
import { LoadMore, usePagedList } from '../components/pagination'
import { Skeleton, toast } from '../components/ui'
import { Members } from './Members'
import { ModelSpend } from './ModelSpend'

const labels: Record<string, string> = {
  postgres: 'PostgreSQL', redis: 'Redis', minio: 'MinIO',
  iwencai: '问财 MCP（协议连通性）', model: '云端模型',
}
const statusText: Record<string, string> = { ok: '可用', unavailable: '不可用', unconfigured: '未配置', online: '在线', offline: '未配置' }
const tabs = [['models', '模型与成本'], ['gateway', '数据连接器'], ['members', '成员与权限'], ['resources','资源配置'], ['security', '安全与审计']] as const
type Identity = { account_enabled: boolean; user: { id: string; role: string; display_name?: string } }

const policies = [
  { icon: 'shield', title: '密钥托管', desc: '模型与 MCP 密钥只写入服务端，前端不回显。' },
  { icon: 'list', title: '审计留存', desc: '审批、导出、配置与成员变更写入审计日志，管理员可检索。' },
  { icon: 'download', title: '导出水印', desc: '覆盖研究时点、来源链与免责声明，不会改写已冻结的报告文件。' },
  { icon: 'checkCircle', title: '独立复核', desc: 'review 请求修订时保留人工处置；运行时失败仅允许管理员显式降级。' },
]

function ResourceSettings() {
  const query = useQuery({queryKey:['settings','resources'],queryFn:()=>api<Record<string,number>>('/api/v1/settings/resources')})
  const labels:Record<string,string>={global_sandbox_slots:'全局沙箱槽位',workspace_sandbox_slots:'工作区沙箱槽位',
    sandbox_queue_seconds:'最长排队时间（秒）',ptc_max_calls:'单次 PTC 调用上限',ptc_max_inflight:'PTC 在途调用上限'}
  return <section className="card card-pad"><h2>研究资源配置</h2>
    {query.error?<p role="alert">{errorMessage(query.error)}</p>:query.data?<dl>{Object.entries(labels).map(([key,label])=>
      <div key={key}><dt>{label}</dt><dd>{query.data?.[key]}</dd></div>)}</dl>:<p>正在读取配置…</p>}
    <a href="#/settings?group=system&tab=models">模型与成本</a></section>
}

export function SettingsPage({ query }: { query?: URLSearchParams }) {
  const requested = query?.get('tab')
  const systemRequested=tabs.some(([key])=>key===requested)||query?.get('group')==='system'
  const identity=useQueryClient().getQueryData<Identity>(['identity'])
  const canReadAudit = identity?.user.role === 'admin'
  const admin = canReadAudit || identity?.account_enabled === false
  const systemTabs = tabs.filter(([key]) => key === 'security' ? canReadAudit : admin || !['members', 'resources'].includes(key))
  const active = requested === 'security' || systemTabs.some(([key]) => key === requested) ? requested : 'models'
  return <div className="page settings-page">
    <div className="page-head"><div>
      <h1>设置</h1>
    </div></div>
    <div className="tabs" role="tablist" aria-label="设置分组">
      <button type="button" role="tab" aria-selected={!systemRequested} onClick={()=>{location.hash='#/settings'}}>个人设置</button>
      <button type="button" role="tab" aria-selected={systemRequested} onClick={()=>{location.hash='#/settings?group=system'}}>系统管理</button>
    </div>
    {!systemRequested?<PersonalSettings/>:<>
    <div className="tabs" role="tablist" aria-label="系统设置">
      {systemTabs.map(([key, label]) => <button key={key} role="tab" aria-selected={active === key}
        onClick={() => { location.hash = '#/settings?group=system&tab='+key }}>{label}</button>)}
    </div>
    {active === 'models' && <ModelsPanel />}
    {active === 'gateway' && <GatewayPanel admin={admin} />}
    {active === 'members' && <MembersPanel />}
    {active === 'resources'&&<ResourceSettings/>}
    {active === 'security' && (canReadAudit ? <SecurityPanel /> :
      <section className="card card-pad" role="status">无审计日志权限。审计记录仅对管理员开放。</section>)}
    </>}
  </div>
}

const preferenceLabels={delivery:'研究已交付',actions:'需要本人处理',failures:'研究执行失败',exports:'所需文件生成结果'}
type NotificationPreferences={version:number;enabled:Record<keyof typeof preferenceLabels,boolean>}

function PersonalSettings(){
  const client=useQueryClient()
  const query=useQuery({queryKey:['notice-preferences'],queryFn:()=>api<NotificationPreferences>('/api/v1/settings/notifications')})
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[note,setNote]=useState('')
  async function saveNotice(key:keyof typeof preferenceLabels,enabled:boolean){
    if(!query.data)return
    const previous=query.data
    setBusy(true);setError('');setNote('')
    client.setQueryData<NotificationPreferences>(['notice-preferences'],{...previous,enabled:{...previous.enabled,[key]:enabled}})
    try {
      const next=await api<NotificationPreferences>('/api/v1/settings/notifications',{method:'PATCH',
        body:JSON.stringify({expected_version:previous.version,enabled:{[key]:enabled}})})
      client.setQueryData(['notice-preferences'],next);setNote('通知偏好已保存')
    }catch(e){client.setQueryData(['notice-preferences'],previous);setError(errorMessage(e));await query.refetch()}finally{setBusy(false)}
  }
  return <div className="personal-settings">
    {(error||query.error)&&<p role="alert">{error||errorMessage(query.error)}</p>}
    {note&&<p role="status">{note}</p>}
    <p className="muted">在工作区的「长期记忆」中管理研究经验、设置偏好或导入原个人偏好。</p>
    <section className="card card-pad"><h2 className="card-title"><Icon name="bell"/>通知偏好</h2>
      {query.isPending&&<Skeleton rows={2}/>}
      {Object.entries(preferenceLabels).map(([key,label])=>query.data&&<p key={key}><label><input type="checkbox"
        disabled={busy} checked={query.data.enabled[key as keyof typeof preferenceLabels]}
        onChange={event=>void saveNotice(key as keyof typeof preferenceLabels,event.target.checked)}/> {label}</label></p>)}
      <p className="tiny">关闭通知后，相关待办仍可在「待我确认」处理。</p>
    </section>
  </div>
}

function ModelsPanel() {
  const readiness = useQuery({
    queryKey: ['readiness'],
    queryFn: async (): Promise<Record<string, string>> => {
      const response = await fetch('/readyz', { cache: 'no-store' })
      if (!response.ok && response.status !== 503) throw new Error('获取状态失败')
      const { checks } = await response.json()
      if (!checks) throw new Error('获取状态失败')
      return checks
    },
    refetchInterval: 30000,
  })
  const models = useQuery({ queryKey: ['models'], queryFn: settings.models })
  return <>
    <section className="card card-table mb-16">
      <div className="card-head"><div className="card-title"><Icon name="cpu" />模型档位
        <span className="card-sub">由服务端配置，前端只读</span></div></div>
      {models.isPending && <Skeleton rows={3} />}
      {models.isError && <div className="card-pad"><div className="notice red" role="alert"><Icon name="alert" /><span>{errorMessage(models.error)}</span></div></div>}
      {models.data && <div className="tbl-wrap"><table className="stage-table">
        <thead><tr><th>档位</th><th>模型</th><th>提供方</th><th>状态</th><th className="r">百万 token 价格（元）</th></tr></thead>
        <tbody>{models.data.map((item) => <tr key={item.tier}>
          <td><span className={'chip tier-' + item.tier}>{item.tier}</span>{item.is_default && <span className="chip outline" style={{ marginLeft: 6 }}>默认</span>}</td>
          <td><span className="num">{item.model_name || '未配置'}</span></td>
          <td>{item.provider}</td>
          <td><span className={'badge ' + (item.status === 'ok' ? 'ok' : 'idle')}><span className="d" />{statusText[item.status] || item.status}</span></td>
          <td className="num r">{item.price_per_mtok}</td>
        </tr>)}</tbody></table></div>}
    </section>
    <ModelSpend />
    <section className="card card-table">
      <div className="card-head"><div className="card-title"><Icon name="activity" />服务状态<span className="card-sub">每 30 秒刷新</span></div></div>
      {readiness.isPending && <Skeleton rows={4} />}
      {readiness.isError && <div className="card-pad"><div className="notice red" role="alert"><Icon name="alert" /><span>无法读取服务状态</span></div></div>}
      {readiness.data && Object.entries(readiness.data).map(([key, state]) => <div className="stage-row" key={key}>
        <span className="row-ico"><Icon name="activity" /></span>
        <span className="grow">{labels[key] ?? key}<small>{key}</small></span>
        <span className={'badge ' + (state === 'ok' ? 'ok' : state === 'unavailable' ? 'bad' : 'idle')}><span className="d" />{statusText[state] ?? state}</span>
      </div>)}
    </section>
  </>
}

function GatewayPanel({admin}: {admin: boolean}) {
  const client = useQueryClient()
  const connectors = useQuery({ queryKey: ['connectors'], queryFn: settings.connectors })
  const refresh = () => client.invalidateQueries({ queryKey: ['connectors'] })
  return <div id="gateway">
    <section className="card card-table mb-16">
      <div className="card-head"><div className="card-title"><Icon name="globe" />数据网关<span className="card-sub">MCP 连接与工具开关</span></div>
        {connectors.data && <span className="chip outline">{connectors.data.items.length} 个连接器</span>}</div>
      <div className="card-pad">
        {connectors.isPending && <Skeleton rows={3} />}
        {connectors.isError && <div className="notice red" role="alert"><Icon name="alert" /><span>{errorMessage(connectors.error)}</span></div>}
        {connectors.data && connectors.data.items.length === 0 && <div className="empty" style={{ padding: '28px 8px' }}>
          <span className="empty-ico"><Icon name="globe" /></span><div className="big">还没有连接器</div>
          <p>配置 FMA_IWENCAI_MCP_URL 与独立服务凭据后重启。协议连通不代表真实取数通过；额度、保存和导出规则待核验。</p></div>}
        {connectors.data?.items.map((item) => <ConnectorCard key={item.id} item={item} onChanged={refresh} />)}
      </div>
    </section>
    {admin && <QueryCacheSettings />}
    <section className="card card-pad"><ConnectorForm onCreated={refresh} /></section>
  </div>
}

function MembersPanel() {
  const client = useQueryClient()
  const identity = client.getQueryData<Identity>(['identity'])
  if (identity?.account_enabled) return <Members embedded />
  return <section className="card card-pad">
    <div className="card-title"><Icon name="shield" />成员与权限</div>
    <p style={{ marginTop: 10 }}>当前为本地单用户模式，工作区与研究均由本机账户执行。</p>
    <p className="tiny">P1 预览：成员邀请与角色分配、审批人的显式指派、协作只读范围。账号模式启用后，这里会显示成员管理和权限调整。</p>
  </section>
}

function SecurityPanel() {
  const audit = usePagedList(['settings', 'audit'], auditLogs.list)
  return <>
    <section className="card card-pad mb-16">
      <div className="card-title"><Icon name="shield" />安全策略</div>
      <div className="def-grid policy-grid" style={{ marginTop: 12 }}>
        {policies.map((item) => <div className="def-card" key={item.title}>
          <div className="msec-title"><Icon name={item.icon} />{item.title}</div>
          <p className="tiny">{item.desc}</p></div>)}
      </div>
    </section>
    <section className="card card-table">
      <div className="card-head"><div className="card-title"><Icon name="list" />审计日志</div><span className="chip outline">最近操作</span></div>
      {audit.isPending && <Skeleton rows={4} />}
      {audit.isError && <div className="card-pad"><div className="notice red" role="alert"><Icon name="alert" /><span>{errorMessage(audit.error)}</span></div></div>}
      {!audit.isPending && !audit.isError && <>
        {!!audit.items.length && <div className="tbl-wrap"><table className="stage-table">
          <thead><tr><th>操作</th><th>操作者</th><th>对象类型</th><th>对象</th><th className="r">时间</th></tr></thead>
          <tbody>{audit.items.map((row) => <tr key={row.id}>
            <td><span className="chip mono">{row.action}</span></td>
            <td className="num">{row.actor_id}</td><td>{row.target_type || '—'}</td><td className="sub num">{row.target_id || '—'}</td>
            <td className="num r">{row.created_at}</td></tr>)}</tbody></table></div>}
        {!audit.items.length && <div className="empty"><span className="empty-ico"><Icon name="list" /></span><div className="big">还没有审计记录</div>
          <p>审批、导出与配置变更会记录在这里。</p></div>}
        <div className="card-pad" style={{ paddingTop: 0 }}><LoadMore list={audit} label="加载更多审计" /></div>
      </>}
    </section>
  </>
}

function ConnectorCard({ item, onChanged }: { item: Connector; onChanged: () => void }) {
  const [message, setMessage] = useState('')
  const test = useMutation({
    mutationFn: () => settings.testConnector(item.id),
    onSuccess: (result) => { setMessage(`握手成功，${result.tools_discovered} 个工具，${result.latency_ms} ms，${result.data_coverage==='unverified'?'数据覆盖未核验':'覆盖状态未知'}`); onChanged() },
    onError: (error) => setMessage(errorMessage(error)),
  })
  const save = useMutation({
    mutationFn: (body: object) => settings.patchConnector(item.id, body),
    onSuccess: () => { toast('已更新 ' + item.display_name); onChanged() },
    onError: (error) => toast(errorMessage(error), 'error'),
  })
  const tone = item.status === 'ok' ? 'ok' : item.status === 'down' ? 'bad' : 'idle'
  return <article className="conn-card">
    <div className="conn-head"><span className="row-ico"><Icon name="globe" /></span><strong>{item.display_name}</strong>
      <span className={'badge ' + (item.enabled ? tone : 'idle')}><span className="d" />{item.enabled ? item.id==='iwencai' && item.status==='ok' ? '协议可达' : statusText[item.status] || item.status : '已关闭'}</span></div>
    {item.id==='iwencai' && <p className="tiny">真实取数待验证；额度、数据保存及导出规则待核验。工具开关不替代来源授权。</p>}
    <p className="conn-meta">{item.id} · {item.transport} · {item.endpoint}</p>
    {item.last_error && <div className="notice red"><Icon name="alert" /><span>{item.last_error}</span></div>}
    <div className="conn-actions">
      <button type="button" className="btn sm" onClick={() => test.mutate()} disabled={test.isPending}>
        <Icon name="activity" />{test.isPending ? '测试中…' : '连接测试'}</button>
      <button type="button" className="btn sm ghost" onClick={() => save.mutate({ enabled: !item.enabled })}>{item.enabled ? '关闭' : '启用'}</button>
      {!!item.discovered_tools?.length && <span className="chip outline">{item.enabled_tools.length}/{item.discovered_tools.length} 个工具启用</span>}
      {item.latency_ms != null && <span className="chip outline">{item.latency_ms} ms</span>}
    </div>
    {message && <p className="tiny">{message}</p>}
    {!!item.discovered_tools?.length && <div className="conn-tools">
      {item.discovered_tools.map((tool) => <label key={tool.name}>
        <input type="checkbox" checked={item.enabled_tools.includes(tool.name)} onChange={(event) => {
          const next = event.target.checked ? [...item.enabled_tools, tool.name] : item.enabled_tools.filter((name) => name !== tool.name)
          save.mutate({ enabled_tools: next })
        }} />
        <span>{tool.name}</span>
      </label>)}
    </div>}
  </article>
}

function ConnectorForm({ onCreated }: { onCreated: () => void }) {
  const create = useMutation({
    mutationFn: (body: object) => settings.createConnector(body),
    onSuccess: () => { toast('连接器已接入'); onCreated() },
    onError: (error) => toast(errorMessage(error), 'error'),
  })
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const token = String(form.get('token') || '')
    create.mutate({
      id: String(form.get('id') || ''),
      display_name: String(form.get('display_name') || ''),
      transport: String(form.get('transport') || 'streamable_http'),
      endpoint: String(form.get('endpoint') || ''),
      auth: token ? { type: 'bearer', token } : { type: 'none' },
      enabled: true,
    })
    event.currentTarget.reset()
  }
  return <form onSubmit={submit}>
    <div className="card-title"><Icon name="plus" />添加用户连接器</div>
    <p className="tiny" style={{ marginTop: 4 }}>连接器只在服务端保存密钥。握手用于发现工具，研究调用还需有效的任务及来源授权。</p>
    <div className="form-grid-2" style={{ marginTop: 12 }}>
      <label className="field"><span>ID</span><input name="id" required pattern="[a-z][a-z0-9_-]{1,31}" placeholder="my-data" /></label>
      <label className="field"><span>显示名</span><input name="display_name" required /></label>
      <label className="field"><span>地址</span><input name="endpoint" required type="url" placeholder="https://example.com/mcp" /></label>
      <label className="field"><span>传输</span><select name="transport"><option value="streamable_http">streamable_http</option><option value="sse">sse</option></select></label>
      <label className="field"><span>密钥</span><input name="token" type="password" autoComplete="off" placeholder="只写入服务端，不会回显" /></label>
    </div>
    <button className="btn primary" type="submit" disabled={create.isPending} style={{ marginTop: 12 }}>{create.isPending ? '保存中…' : '保存并握手'}</button>
  </form>
}

type CacheRule = { source: string; tool: string; version: number; ttl_seconds: number; valid_until: string }
type CacheSettings = { items: CacheRule[]; windows: Record<string, number> }

function QueryCacheSettings() {
  const list = usePagedList(['cache-workspaces'], cursor => workspaces.list('active', cursor))
  const [id, setId] = useState('')
  const workspace = id || list.items[0]?.id
  const path = '/api/v1/workspaces/' + workspace + '/source-usage-policies/cache'
  const policies = useQuery({queryKey:['source-cache', workspace], enabled:!!workspace, queryFn:()=>api<CacheSettings>(path)})
  const [selected, setSelected] = useState('')
  const rule = policies.data?.items.find(r=>r.tool===selected) ?? policies.data?.items[0]
  const windows = policies.data?.windows
  return <section className="card card-pad mb-16">
    <div className="card-title">查询结果缓存</div>
    <p className="tiny">仅复用已授权的只读查询。最新行情和强制刷新始终重新取数。实际有效期还受数据时间与授权期限限制。</p>
    <label>工作区 <select className="input" value={workspace || ''} onChange={e=>setId(e.target.value)}>
      {list.items.map(ws=><option key={ws.id} value={ws.id}>{ws.name}</option>)}
    </select></label>
    <LoadMore list={list} label="加载更多工作区"/>
    {(list.error || policies.error) && <p role="alert">{errorMessage(list.error || policies.error)}</p>}
    {rule && windows ? <>
      <label>已授权工具 <select className="input" value={rule.tool} onChange={e=>setSelected(e.target.value)}>
        {policies.data?.items.map(r=><option key={r.tool} value={r.tool}>{r.tool}</option>)}
      </select></label>
      <p className="tiny">盘中快照 {windows.snapshot} 秒，未收盘 K 线 {windows.bar} 秒，历史行情 {windows.history} 秒，复权行情 {windows.adjusted} 秒，财报 {windows.financial} 秒，基础信息 {windows.profile} 秒，资讯 {windows.news} 秒。</p>
      <CacheForm key={workspace+rule.tool+rule.version} rule={rule} path={path} refresh={()=>policies.refetch()} />
    </> : !list.isPending && !policies.isFetching && !policies.error && <p className="tiny">暂无可配置的工具，请先登记工作区来源授权并启用对应工具。</p>}
  </section>
}

function CacheForm({rule, path, refresh}:{rule:CacheRule;path:string;refresh:()=>void}) {
  const [enabled,setEnabled] = useState(rule.ttl_seconds > 0)
  const [ttl,setTtl] = useState(String(rule.ttl_seconds || 300))
  const save = useMutation({mutationFn:()=>api(path,{method:'PATCH',body:JSON.stringify({
    source:rule.source,tool:rule.tool,expected_version:rule.version,ttl_seconds:enabled ? Number(ttl) : 0,
  })}),onSuccess:()=>{toast('已更新查询缓存'); refresh()},onError:error=>{toast(errorMessage(error),'error'); refresh()}})
  return <form onSubmit={e=>{e.preventDefault();save.mutate()}}>
    <p className="tiny">当前{rule.ttl_seconds ? '上限 '+rule.ttl_seconds+' 秒' : '已关闭'}，授权至 {new Date(rule.valid_until).toLocaleString()}</p>
    <label><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/> 启用缓存</label>
    {enabled && <label> 有效期上限（秒）<input type="number" min={1} max={86400} required value={ttl} onChange={e=>setTtl(e.target.value)}/></label>}
    <button className="btn sm" disabled={save.isPending}>保存设置</button>
  </form>
}
