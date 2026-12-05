import { useDeferredValue, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { errorMessage, workspaces } from '../api'
import { automations, kinds, statuses, runStates, dateTime, type Automation } from '../api/automations'
import { Icon } from '../components/icons'
import { LoadMore, usePagedList } from '../components/pagination'
import { Modal, Skeleton, toast } from '../components/ui'
import { AutomationForm } from './AutomationForm'
import { ProvenanceDetail } from './SourcesPanel'
import '../styles/automations.css'

const back = <a className="page-back" href="#/automations"><Icon name="chevronRight"/>全部定时任务</a>
const route = (id:string, run?:string) => '#/automations/' + id + (run ? '?run=' + encodeURIComponent(run) : '')
const failure = (error:unknown) => <p className="notice red" role="alert">{errorMessage(error)}</p>
const inProgress = (status?:string) => status === 'running' || status === 'queued'

export function AutomationsPage({id, query}:{id:string|null; query:URLSearchParams}) {
  const run = query.get('run')
  if (id && run) return <RunResult id={id} run={run}/>
  return id ? <TaskDetail id={id}/> : <TaskList initialWorkspace={query.get('workspace_id') || ''}/>
}

function TaskList({initialWorkspace}:{initialWorkspace:string}) {
  const [workspace,setWorkspace] = useState(initialWorkspace)
  const [search,setSearch] = useState('')
  const [status,setStatus] = useState('')
  const [creating,setCreating] = useState(false)
  const filter = useDeferredValue(search.trim())
  const spaces = usePagedList(['automation-workspaces'], cursor => workspaces.list('active',cursor))
  const list = usePagedList(['automations',workspace,filter,status], cursor => automations.list(workspace,filter,status,cursor),10000)
  const createAttempt = useRef({payload:'',key:''})
  const client = useQueryClient()
  return <main className="page">
    <header className="page-head"><h1>定时任务</h1><button className="btn primary" onClick={()=>setCreating(true)}><Icon name="plus"/>新建定时任务</button></header>
    <section className="card table-card">
      <div className="automation-filters">
        <label className="field"><span>工作区</span><select value={workspace} onChange={e=>setWorkspace(e.target.value)}><option value="">全部工作区</option>
          {spaces.items.map(ws=><option key={ws.id} value={ws.id}>{ws.name}</option>)}</select></label>
        <label className="field"><span>状态</span><select value={status} onChange={e=>setStatus(e.target.value)}><option value="">全部状态</option>
          {Object.entries(statuses).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></label>
        <label className="field"><span>搜索任务</span><input type="search" value={search} placeholder="按名称搜索" onChange={e=>setSearch(e.target.value)}/></label>
        <LoadMore list={spaces} label="更多工作区"/>
      </div>
      {spaces.error && failure(spaces.error)}
      {list.error && failure(list.error)}
      {list.isPending ? <Skeleton/> : list.items.length ? <div className="tbl-wrap"><table className="tbl"><thead><tr>
        <th>任务名称</th><th>状态</th><th>上次运行</th><th>下次触发</th><th>操作</th>
      </tr></thead><tbody>{list.items.map(item=><tr key={item.id}>
        <td><a className="strong" href={route(item.id)}>{item.name}</a><small className="sub">{kinds[item.kind]} · {spaces.items.find(s=>s.id===item.workspace_id)?.name || item.workspace_id}</small></td>
        <td><StatusBadge item={item}/></td>
        <td>{item.last_run_id ? <a href={route(item.id,item.last_run_id)}>{runStates[item.last_run_status || ''] || item.last_run_status}</a> : '—'}
          {item.last_run_at && <small className="sub">{dateTime(item.last_run_at,item.timezone)}</small>}</td>
        <td>{dateTime(item.next_run_at,item.timezone)}{item.next_run_at && <small className="sub">{item.timezone}</small>}</td>
        <td><TaskActions item={item}/></td>
      </tr>)}</tbody></table></div> : !list.error && <div className="empty"><span className="empty-ico"><Icon name="clock"/></span>
        <p className="big">{workspace || search || status ? '没有符合条件的定时任务' : '还没有定时任务'}</p></div>}
      <LoadMore list={list} label="加载更多定时任务"/>
    </section>
    {creating && <AutomationForm spaces={spaces.items} initialWorkspace={workspace} moreSpaces={<LoadMore list={spaces} label="更多工作区"/>}
      close={()=>setCreating(false)} save={async(ws,config)=>{
        const payload=JSON.stringify([ws,config])
        if(createAttempt.current.payload!==payload)createAttempt.current={payload,key:crypto.randomUUID()}
        await automations.create(ws,config,createAttempt.current.key)
        createAttempt.current={payload:'',key:''}; setCreating(false); setSearch(''); setStatus(''); setWorkspace(ws)
        await client.invalidateQueries({queryKey:['automations']}); toast(config.status==='draft' ? '草稿已保存' : '定时任务已启用')
      }}/>}
  </main>
}

function StatusBadge({item}:{item:Automation}) {
  return <span className={'badge '+(item.status==='active'?'ok':item.status==='paused'?'warn':'idle')}><span className="d"/>{statuses[item.status]}</span>
}

function TaskActions({item,detail=false}:{item:Automation; detail?:boolean}) {
  const client = useQueryClient()
  const [dialog,setDialog] = useState<'edit'|'delete'|'enable'|null>(null)
  const [snapshot,setSnapshot] = useState(item)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const runKey = useRef<string|null>(null)
  const workspace = useQuery({queryKey:['workspace',item.workspace_id],queryFn:()=>workspaces.get(item.workspace_id),enabled:!!dialog})
  function open(kind:typeof dialog) { setSnapshot(item); setError(''); setDialog(kind) }
  async function refresh() {
    await Promise.all([client.invalidateQueries({queryKey:['automations']}),client.invalidateQueries({queryKey:['automation',item.id]}),
      client.invalidateQueries({queryKey:['automation-runs',item.id]})])
  }
  async function act(action:'toggle'|'run'|'delete', row=item) {
    if (busy) return
    setBusy(true); setError('')
    try {
      if (action==='run') {
        runKey.current ??= crypto.randomUUID()
        const run = await automations.run(row.id,runKey.current)
        runKey.current = null
        location.hash = route(row.id,run.id)
      } else if (action==='delete') {
        await automations.remove(row)
        if (detail) location.hash = '#/automations'
        toast('定时任务已删除')
      } else {
        await automations.toggle(row); toast(row.status==='active'?'定时任务已暂停':'定时任务已启用')
      }
      setDialog(null); await refresh()
    } catch(e) { setError(errorMessage(e)); await refresh() }
    finally { setBusy(false) }
  }
  return <>
    <div className="automation-actions">
      {detail && <button className="btn sm" onClick={()=>open('edit')}><Icon name="edit"/>编辑</button>}
      <button className="btn sm" disabled={busy} onClick={()=>item.status==='active' ? void act('toggle') : open('enable')}>
        {item.status==='active'?'暂停':item.status==='paused'?'恢复':'启用'}</button>
      <button className="btn sm" disabled={busy || item.status==='draft'} title={item.status==='draft'?'启用后可立即运行':undefined}
        onClick={()=>void act('run')}><Icon name="play"/>立即运行</button>
      {detail && <button className="btn sm danger" onClick={()=>open('delete')}><Icon name="trash"/>删除</button>}
    </div>
    {error && !dialog && failure(Error(error))}
    {dialog==='edit' && <AutomationForm item={snapshot} initialWorkspace={item.workspace_id} spaces={workspace.data?[workspace.data]:[]} moreSpaces={null}
      close={()=>setDialog(null)} save={async(_ws,config)=>{await automations.update(snapshot,config);setDialog(null);await refresh();toast('修改已保存')}}/>}
    {dialog==='delete' && <Modal title="删除定时任务" onClose={()=>{if(!busy)setDialog(null)}} footer={<>
      <button className="btn" disabled={busy} onClick={()=>setDialog(null)}>返回</button>
      <button className="btn danger" disabled={busy} onClick={()=>void act('delete',snapshot)}>确认删除</button></>}>
      <strong>{snapshot.name}</strong><p>删除后停止调度并撤销排队中的运行。已开始的运行会继续，历史通知仍可查看。</p>
      {error && failure(Error(error))}</Modal>}
    {dialog==='enable' && <Modal title="确认启用定时任务" onClose={()=>{if(!busy)setDialog(null)}} footer={<>
      <button className="btn" disabled={busy} onClick={()=>setDialog(null)}>返回</button>
      <button className="btn primary" disabled={busy} onClick={()=>void act('toggle',snapshot)}>确认启用</button></>}>
      <h3>{snapshot.name}</h3><RuleDetails item={snapshot} owner={workspace.data?.owner.display_name}/>{error && failure(Error(error))}</Modal>}
  </>
}

function RuleDetails({item,owner}:{item:Automation;owner?:string}) {
  const r = item.rule
  const fields = [
    ['类型',kinds[item.kind]],['执行时间',item.schedule_cron+' · '+item.timezone],['数据源',r.tool || '待配置'],
    ['标的',r.symbol],['关键词',r.keywords?.join('、')],
    ['触发条件',item.kind==='price_alert' ? (r.metric==='price'?'价格':'涨跌幅')+' '+({lt:'<',gt:'>',lte:'≤',gte:'≥'}[r.operator || 'gte'])+' '+(r.threshold ?? '—')+(r.metric==='change_pct'?'%':'') : undefined],
    ['推送要求',item.instructions],['接收人',owner || item.owner_id],
  ]
  return <dl className="automation-rules">{fields.filter(([,v])=>v).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
}

function TaskDetail({id}:{id:string}) {
  const detail = useQuery({queryKey:['automation',id], queryFn:()=>automations.get(id),refetchInterval:10000})
  const runs = usePagedList(['automation-runs',id], cursor=>automations.runs(id,cursor),10000)
  const workspace = useQuery({queryKey:['workspace',detail.data?.workspace_id],queryFn:()=>workspaces.get(detail.data!.workspace_id),enabled:!!detail.data})
  const item = detail.data
  return <main className="page">{back}
    {detail.error && failure(detail.error)}{detail.isPending && <Skeleton/>}
    {item && <><header className="page-head"><div><h1>{item.name}</h1><p className="head-sub">{workspace.data?.name || item.workspace_id} · 规则版本 {item.version}</p></div>
      <TaskActions item={item} detail/></header>
      <section className="card card-pad"><div className="card-title">调度规则 <StatusBadge item={item}/></div>
        <RuleDetails item={item} owner={workspace.data?.owner.display_name}/>
        <p className="small">下次触发　{dateTime(item.next_run_at,item.timezone)}</p>
      </section>
      <section className="card table-card automation-history"><div className="card-head"><h2 className="card-title">运行历史</h2><button className="btn xs" onClick={()=>void runs.refetch()}>刷新</button></div>
        {runs.error && failure(runs.error)}{runs.isPending ? <Skeleton/> : !runs.items.length ? <p className="empty">暂无运行记录</p> :
          <div className="tbl-wrap"><table className="tbl"><thead><tr><th>触发时间（{item.timezone}）</th><th>状态</th><th>规则版本</th><th>结果</th></tr></thead>
            <tbody>{runs.items.map(r=><tr key={r.id}><td>{dateTime(r.scheduled_at,item.timezone)}</td><td>{runStates[r.status] || r.status}</td>
              <td>v{r.rule_version}</td><td><a href={route(id,r.id)}>查看结果</a></td></tr>)}</tbody></table></div>}
        <LoadMore list={runs} label="加载更多运行记录"/>
      </section></>}
  </main>
}

function safeHref(url?:string) {
  if (!url) return undefined
  try { const u = new URL(url); if (['http:', 'https:'].includes(u.protocol)) return u.href } catch { /* missing or relative source */ }
  return undefined
}

function RunResult({id,run}:{id:string;run:string}) {
  const [sourceId,setSourceId]=useState<string|null>(null)
  const result = useQuery({queryKey:['automation-result',id,run],queryFn:()=>automations.result(id,run),
    refetchInterval:q=>inProgress(q.state.data?.status)?2000:false})
  const row = result.data
  return <main className="page">{back}{result.isPending && <Skeleton/>}{result.error && failure(result.error)}
    {row && <><header className="page-head"><div><h1>{row.result?.title || row.name || '运行结果'}</h1>
      <p className="head-sub">{runStates[row.status] || row.status} · 规则版本 {row.rule_version} · {dateTime(row.scheduled_at)}</p></div></header>
      <section className="card card-pad">
        {row.error && failure(Error(row.error))}
        {row.result?.body ? <p className="automation-body">{row.result.body}</p> : !row.error && <p>{inProgress(row.status)?'等待运行结果…':'本次没有推送内容'}</p>}
        {!!row.result?.items?.length && <details><summary>新闻原文（{row.result.items.length}）</summary><ul className="automation-sources">
          {row.result.items.map(news=><li key={news.id}>{safeHref(news.url) ? <a href={safeHref(news.url)} target="_blank" rel="noreferrer">{news.title}</a> : news.title}
            <small>{news.published_at}</small>{news.summary && <p>{news.summary}</p>}</li>)}
        </ul></details>}
        {!!row.result?.sources?.length && <><h2 className="card-title">数据来源</h2><ul className="automation-sources">{row.result.sources.map((s,i)=>{
          const href = safeHref(s.url)
          return <li key={s.provenance_id+'-'+i}>{href ? <a href={href} target="_blank" rel="noreferrer">{s.title || s.tool}</a> : <strong>{s.title || s.tool}</strong>}
            <small>{s.as_of ? '数据时间 · '+s.as_of : ''}</small>
            {s.provenance_id && <button type="button" className="btn xs" onClick={()=>setSourceId(s.provenance_id!)}>来源记录 {s.provenance_id}</button>}</li>
        })}</ul></>}
      </section></>}
    {sourceId && <Modal title="来源记录" onClose={()=>setSourceId(null)}><ProvenanceDetail id={sourceId}/></Modal>}
  </main>
}

