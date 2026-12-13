import { useDeferredValue, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { errorMessage, workspaces } from '../api'
import { automations, cadence, type Run, statuses, runStates, dateTime, type Automation } from '../api/automations'
import { Icon } from '../components/icons'
import { LoadMore, usePagedList } from '../components/pagination'
import { Modal, Skeleton, toast } from '../components/ui'
import { AutomationForm } from './AutomationForm'
import '../styles/automations.css'

const back = <a className="page-back" href="#/automations"><Icon name="chevronRight"/>全部定时任务</a>
const route = (id:string, run?:string) => '#/automations/' + id + (run ? '?run=' + encodeURIComponent(run) : '')
const failure = (error:unknown) => <p className="notice red" role="alert">{errorMessage(error)}</p>
const inProgress = (status?:string|null) => status==='running' || status==='queued' || status==='waiting'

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
        <td><a className="strong" href={route(item.id)}>{item.name}</a><small className="sub">{cadence(item)} · {spaces.items.find(s=>s.id===item.workspace_id)?.name || item.workspace_id}</small></td>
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
        location.hash = conversation(run)
      } else if (action==='delete') {
        await automations.remove(row)
        if (detail) location.hash = '#/automations'
        toast('定时任务已删除')
      } else {
        await automations.toggle(row); toast(row.status==='active'?'定时任务已暂停':'定时任务已启用')
      }
      await refresh(); setDialog(null)
    } catch(e) { setError(errorMessage(e)); await refresh() }
    finally { setBusy(false) }
  }
  return <>
    <div className="automation-actions">
      {item.status!=='completed' && <button className="btn sm" disabled={busy} onClick={()=>open('edit')}><Icon name="edit"/>编辑</button>}
      {item.status!=='completed' && <button className="btn sm" disabled={busy} onClick={()=>item.status==='active' ? void act('toggle') : open(item.status==='draft' ? 'edit' : 'enable')}>
        {item.status==='active'?'暂停':item.status==='paused'?'恢复':'启用'}</button>}
      {item.status!=='completed' && <button className="btn sm" disabled={busy || inProgress(item.last_run_status) || item.status==='draft'} title={item.status==='draft'?'启用后可立即运行':undefined}
        onClick={()=>void act('run')}><Icon name="play"/>立即运行</button>}
      <button className="btn sm danger" disabled={busy} onClick={()=>open('delete')}><Icon name="trash"/>删除</button>
    </div>
    {error && !dialog && failure(Error(error))}
    {dialog==='edit' && <AutomationForm item={snapshot} initialWorkspace={item.workspace_id} spaces={workspace.data?[workspace.data]:[]} moreSpaces={null}
      close={()=>setDialog(null)} save={async(_ws,config)=>{await automations.update(snapshot,config);await refresh();setDialog(null);toast('修改已保存')}}/>}
    {dialog==='delete' && <Modal title="删除定时任务" onClose={()=>{if(!busy)setDialog(null)}} footer={<>
      <button className="btn" disabled={busy} onClick={()=>setDialog(null)}>返回</button>
      <button className="btn danger" disabled={busy} onClick={()=>void act('delete',snapshot)}>确认删除</button></>}>
      <strong>{snapshot.name}</strong><p>删除后停止调度并撤销排队中的运行。已开始的运行会继续，历史通知仍可查看。</p>
      {error && failure(Error(error))}</Modal>}
    {dialog==='enable' && <Modal title="确认启用定时任务" onClose={()=>{if(!busy)setDialog(null)}} footer={<>
      <button className="btn" disabled={busy} onClick={()=>setDialog(null)}>返回</button>
      <button className="btn primary" disabled={busy} onClick={()=>void act('toggle',snapshot)}>确认启用</button></>}>
      <h3>{snapshot.name}</h3><RuleDetails item={snapshot}/>{error && failure(Error(error))}</Modal>}
  </>
}

function conversation(run:Run) {
  return '#/workspace/'+run.workspace_id+'?thread='+run.thread_id
}

function duration(run:Run) {
  if (!run.started_at || !run.ended_at) return '—'
  const seconds=Math.max(0,Math.round((Date.parse(run.ended_at)-Date.parse(run.started_at))/1000))
  return seconds<60 ? seconds+' 秒' : Math.floor(seconds/60)+' 分 '+seconds%60+' 秒'
}

function RuleDetails({item}:{item:Automation}) {
  return <><p className="automation-body">{item.instructions}</p>
    <dl className="automation-rules">
      <div><dt>执行时间（中国时间）</dt><dd>{cadence(item)}</dd></div>
      <div><dt>已定时执行</dt><dd>{item.run_count} 次</dd></div>
      {item.schedule_type!=='once' && <div><dt>结束重复</dt>
        <dd>{item.end_date || (item.max_runs ? item.max_runs+' 次后' : '永不')}</dd></div>}
    </dl></>
}

function TaskDetail({id}:{id:string}) {
  const detail = useQuery({queryKey:['automation',id], queryFn:()=>automations.get(id),refetchInterval:10000})
  const runs = usePagedList(['automation-runs',id], cursor=>automations.runs(id,cursor),10000)
  const workspace = useQuery({queryKey:['workspace',detail.data?.workspace_id],queryFn:()=>workspaces.get(detail.data!.workspace_id),enabled:!!detail.data})
  const item = detail.data
  return <main className="page">{back}
    {detail.error && failure(detail.error)}{detail.isPending && <Skeleton/>}
    {item && <><header className="page-head"><div><h1>{item.name}</h1><p className="head-sub">{workspace.data?.name || item.workspace_id} · 版本 {item.version}</p></div>
      <TaskActions item={item} detail/></header>
      <section className="card card-pad"><div className="card-title">调度规则 <StatusBadge item={item}/></div>
        <RuleDetails item={item}/>
        <p className="small">下次触发　{dateTime(item.next_run_at,item.timezone)}</p>
      </section>
      <section className="card table-card automation-history"><div className="card-head"><h2 className="card-title">运行历史</h2><button className="btn xs" onClick={()=>void runs.refetch()}>刷新</button></div>
        {runs.error && failure(runs.error)}{runs.isPending ? <Skeleton/> : !runs.items.length ? <p className="empty">暂无运行记录</p> :
          <div className="tbl-wrap"><table className="tbl"><thead><tr><th>触发时间（中国时间）</th><th>状态</th><th>耗时</th><th>结果</th></tr></thead>
            <tbody>{runs.items.map(r=><tr key={r.id}><td>{dateTime(r.scheduled_at,item.timezone)}</td><td>{runStates[r.status] || r.status}</td>
              <td>{duration(r)}</td><td>{r.error && <small className="sub">{r.error}</small>}
              {r.thread_id && <a href={conversation(r)}>查看对话</a>} <a href={route(id,r.id)}>详情</a></td></tr>)}</tbody></table></div>}
        <LoadMore list={runs} label="加载更多运行记录"/>
      </section></>}
  </main>
}

function RunResult({id,run}:{id:string;run:string}) {
  const result=useQuery({queryKey:['automation-run',id,run],queryFn:()=>automations.result(id,run),
    refetchInterval:query=>inProgress(query.state.data?.status || null) ? 3000 : false})
  const row=result.data
  return <main className="page">{back}
    {result.error && failure(result.error)}{result.isPending && <Skeleton/>}
    {row && <><header className="page-head"><h1>{row.task_snapshot.name}</h1>
      {row.thread_id && <a className="btn primary" href={conversation(row)}>查看对话</a>}</header>
      <section className="card card-pad">
        <div className="card-title">{runStates[row.status]} · {row.trigger==='manual'?'手动运行':'定时运行'}</div>
        <p className="automation-body">{row.task_snapshot.instructions}</p>
        <p>触发时间 {dateTime(row.scheduled_at,'Asia/Shanghai')}　耗时 {duration(row)}</p>
        {row.error && <p className="notice" role="status">{row.error}</p>}
        {!!row.outcome?.evidence_refs.length && <small className="sub">
          已核验 {row.outcome.evidence_refs.length} 条执行凭据，详情见关联对话
        </small>}
      </section></>}
  </main>
}
