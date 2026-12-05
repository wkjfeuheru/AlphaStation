import { FormEvent, useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Icon } from '../components/icons'
import { Skeleton } from '../components/ui'
import { api, errorMessage, files, type FileItem, Page, workspaces } from '../api'
import { ResearchAttachments } from './ResearchKnowledge'
import { DeliveryActions, ResultLinks } from './ResearchResults'
import { useEventChannel, researchEvents } from '../api/researchEvents'

const base='/api/v1'
const profileNames: Record<string, string> = {
  leader: 'Leader', 'data-research': 'Data', 'domain-research': 'Domain',
  'financial-analysis': 'Model', review: 'Review',
}
const profileName = (id: string) => profileNames[id] ?? id
export type Skill = {name:string;description:string;method_summary?:string;materials?:string[];kind:string;status:string;version:string;fingerprint:string;adapter:string;allowed_profiles:string[];required_capabilities:string[];user_selectable:boolean;references:{name:string;description:string}[]}
type Task = {id:string;task_key:string;kind:string;profile:string;status:string;last_error:string;attempts:number;input_ports:string[];output_ports:string[];skill_binding?:{name:string;fingerprint:string};task_runs?:{id:string;attempt:number;status:string;input_fingerprint:string;output_ports:unknown;resolved_inputs:unknown;error:string}[];
  sandbox_executions?:{id:string;language:string;status:string;error?:string}[]}
type Plan = Routing & {id:string;title:string;source:string;status:string;execution_status?:string;delivery_status?:string;event_cursor?:string;origin_thread_id?:string;current_plan_run_id?:string;plan_runs?:{id:string;attempt:number;status:string;error?:string;output_ports?:{summary?:string}}[];waiting_reason:string;workspace_id:string;ticker:string;mode_rationale:string;plan_version:number;task_summary:{total:number;succeeded:number};tasks:Task[];dependencies:{from_task_id:string;to_task_id:string}[];pause_requested:boolean;completion_verdict:unknown}
type Artifact = {id:string;logical_id:string;version:number;kind:string;sha256:string}
type Routing = {can_complete_initial_budget?:boolean; execution_mode?:string; routing_status?:string; route_decision_id?:string; route_candidate?:string; waiting_condition?:{reason:string}}
type Supplement = {id:string;content:string;status:string;application_status?:string;affected_steps?:string[];failure_reason?:string}
type AgentRole = {id?:string;role_id?:string;name:string;description:string}
type AgentInstance = {
  id:string;task_id:string;task_key:string;run_id:string|null;status:string;waiting_reason:string|null
  role_id:string;role_version:string;goal:string
  result?:{summary?:string;missing?:string[];provenance_ids?:string[];
    checks?:{invocation_id:string;ref:string;outcome:string}[]}
}
type Capabilities = {tools:Record<string,string>;skills:Record<string,string>}
type InstanceDetail = AgentInstance & {
  effective_grant:Capabilities|null;loaded:Capabilities|null
  calls:{id:string;tool:string;status:string;provenance_ids:string[]}[]
}
const modeNames: Record<string,string> = {direct:'Direct',planning:'Planning',ptc:'PTC',hybrid:'Hybrid'}
const displayMode=(p:Plan)=>p.execution_mode?modeNames[p.execution_mode]:p.route_candidate?`建议 ${modeNames[p.route_candidate]}`:p.routing_status?'自动选择':p.source
const states:Record<string,string>={planned:'已排期',running:'执行中',waiting:'等待处理',succeeded:'执行完成',failed:'失败',cancelled:'已取消',pending:'待执行',ready:'就绪',retrying:'等待重试',recovering:'恢复中',cancelling:'取消收尾中',interrupted:'已中断',superseded:'已替代'}
const state=(s:string)=>states[s.toLowerCase()]||s
const checkStates:Record<string,string>={matched:'一致',mismatch:'不一致',unverifiable:'无法核验'}
const sandboxStates:Record<string,string>={queued:'等待资源',reserved:'已分配资源',export_pending:'产物待保存'}
const sandboxErrors:Record<string,string>={sandbox_capacity:'资源不足',sandbox_timeout:'超过执行时限',sandbox_oom:'超过内存限额',sandbox_output_missing:'缺少必要产物',sandbox_interrupted:'沙箱中断',sandbox_program_failed:'程序执行失败',sandbox_export_pending:'产物保存待恢复'}
const tone=(s:string)=>({succeeded:'ok',ready:'ok',running:'run',waiting:'wait',retrying:'wait',planned:'idle',pending:'idle',failed:'bad',cancelled:'idle'} as Record<string,string>)[s.toLowerCase()]||'idle'
const post=(path:string,body:object={})=>api<Plan>(base+path,{method:'POST',body:JSON.stringify(body)})
export const skillList=(selectable=false)=>api<Page<Skill>>(base+'/skills'+(selectable?'?user_selectable=true':''))
function CreatePlan({initial,skill,fingerprint,threadId}:{initial:string;skill?:string|null;fingerprint?:string|null;threadId?:string|null}){
  const ws=useQuery({queryKey:['plan-workspaces'],queryFn:()=>workspaces.list()})
  const [workspace,setWorkspace]=useState(initial)
  const [op,setOp]=useState('percent_change'),[rawValues,setRawValues]=useState('')
  const operations:Record<string,string>={percent_change:'变动率（基期、本期）',add:'求和',subtract:'相减',multiply:'乘积',divide:'相除',mean:'算术平均'}
  const [source,setSource]=useState(''),[question,setQuestion]=useState(''),[noCode,setNoCode]=useState(false)
  const [err,setErr]=useState(''),[busy,setBusy]=useState(false)
  const [staged,setStaged]=useState<FileItem[]>([]),[uploading,setUploading]=useState(false)
  const [purpose,setPurpose]=useState(''),[formats,setFormats]=useState<string[]>([])
  const request=useRef({body:'',key:''})
  const workspaceId=workspace||ws.data?.items[0]?.id
  async function submit(e:FormEvent){
    e.preventDefault();setBusy(true);setErr('')
    const pure=source==='pure_calculation'
    const workspace_id=workspaceId
    const payload=pure?{workspace_id,source:'direct',mode_rationale:operations[op],inputs:{direct_mode:'pure_calculation',calculation:{operation:op,values:rawValues.trim().split(/[，,\s]+/)}}}:
      {workspace_id,objective:question, ...(threadId&&initial===workspace_id?{origin_thread_id:threadId}:{}),
        ...(source?{requested_mode:source}:{}),file_refs:staged.map(file=>file.id),
        constraints:{no_code:noCode,...(purpose?{delivery_purpose:purpose}:{}),...(formats.length?{delivery_formats:formats}:{})},
       ...(skill&&fingerprint?{skill_refs:[{name:skill,fingerprint}]}:{})}
    const serialized=JSON.stringify(payload)
    if(request.current.body!==serialized)request.current={body:serialized,key:crypto.randomUUID()}
    try{const p=await api<Plan>(base+'/plans',{method:'POST',body:serialized,headers:{'Idempotency-Key':request.current.key}});location.hash='/plans/'+p.id}catch(e){setErr(errorMessage(e))}finally{setBusy(false)}
  }
  return <form className="stage-form card" onSubmit={submit}><h2>发起研究</h2><label>工作区<select value={workspaceId||''} disabled={uploading||busy}
    onChange={e=>{setWorkspace(e.target.value);setStaged([])}} required>{ws.data?.items.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}</select></label>
    {source==='pure_calculation'?<><label>运算<select value={op} onChange={e=>setOp(e.target.value)}>{Object.entries(operations).map(([key,text])=><option key={key} value={key}>{text}</option>)}</select></label>
    <label>输入数值<input required value={rawValues} onChange={e=>setRawValues(e.target.value)} placeholder="按运算顺序填写，用空格分隔，如 100 125"/></label></>:<><label>研究目标<textarea required value={question} onChange={e=>setQuestion(e.target.value)}/></label>
    <label>本次研究附件<input type="file" multiple disabled={uploading||busy||!workspaceId} onChange={async e=>{
      const selected=Array.from(e.currentTarget.files||[]);e.currentTarget.value=''
      if(!workspaceId||!selected.length)return
      setUploading(true);setErr('')
      try{for(const file of selected.slice(0,Math.max(0,32-staged.length))) {
        const saved=await files.upload(workspaceId,file);setStaged(items=>[...items,saved])
      }}catch(error){setErr(errorMessage(error))}finally{setUploading(false)}
    }}/></label>
    {staged.map(file=><div className="stage-row" key={file.id}><span className="grow">{file.name}</span>
      <button type="button" className="btn sm" onClick={()=>setStaged(rows=>rows.filter(item=>item.id!==file.id))}>移除附件</button></div>)}</>}
    <details><summary>可选约束</summary>
      <label>执行模式<select value={source} onChange={e=>setSource(e.target.value)}><option value="">自动选择</option>
      {Object.entries(modeNames).map(([key,name])=><option key={key} value={key}>{name}</option>)}{!skill&&<option value="pure_calculation">纯计算</option>}</select></label>
      {source!=='pure_calculation'&&<>
        <label><input type="checkbox" checked={noCode} onChange={e=>setNoCode(e.target.checked)}/>禁止运行生成代码</label>
        <label>交付用途<select value={purpose} onChange={e=>setPurpose(e.target.value)}><option value="">由研究要求确定</option>
          <option value="internal_research">内部研究</option><option value="external_publication">对外发布</option><option value="investment_decision">投决</option></select></label>
        <fieldset><legend>所需文件</legend>{(['docx','pdf','csv','xlsx'] as const).map(format=><label key={format}>
          <input type="checkbox" checked={formats.includes(format)} onChange={e=>setFormats(items=>e.target.checked?[...items,format]:items.filter(item=>item!==format))}/>
          {format==='docx'?'Word':format.toUpperCase()}</label>)}</fieldset></>}
    </details>
    {skill&&<p className="tiny">研究方法 {skill}</p>}
    {err&&<div className="notice red" role="alert"><Icon name="alert"/><span>{err}</span></div>}<button className="btn primary" disabled={busy||uploading}>{busy?'创建中…':uploading?'上传中…':'创建任务'}</button></form>
}

export function WorkspacePlans({ws}:{ws:string}){
  const result=useQuery({queryKey:['workspace-plans',ws],queryFn:()=>api<Page<Plan>>(base+'/workspaces/'+ws+'/plans'),refetchInterval:4000})
  if(result.error)return <p role="alert">{errorMessage(result.error)}</p>
  return <div className="panel-block">{result.data?.items.map(p=><a className="stage-row" key={p.id} href={'#/plans/'+p.id}>{p.title}<span>{state(p.status)}</span></a>)}
    {result.data?.items.length===0&&<p>还没有任务记录</p>}<a href={'#/plans?workspace='+ws}>查看任务中心</a></div>
}

export function WorkspaceAgents({ws}:{ws:string}){
  const plans=useQuery({queryKey:['workspace-plans',ws],queryFn:()=>api<Page<Plan>>(base+'/workspaces/'+ws+'/plans'),refetchInterval:4000})
  const [selected,setSelected]=useState('')
  const id=selected||plans.data?.items[0]?.id
  const detail=useQuery({queryKey:['plan',id],enabled:!!id,queryFn:()=>api<Plan>(base+'/plans/'+id),refetchInterval:3000})
  const current=!!detail.data?.routing_status
  const instances=useQuery({queryKey:['instances',id],enabled:!!id&&current,queryFn:()=>api<{items:AgentInstance[]}>(base+'/plans/'+id+'/instances'),refetchInterval:2500})
  const roles=useQuery({queryKey:['agent-roles'],enabled:current,queryFn:()=>api<{items:AgentRole[]}>(base+'/agent-roles')})
  return <div className="panel-block">{id?<><label>研究计划<select value={id} onChange={e=>setSelected(e.target.value)}>{plans.data?.items.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label>
    {current?<>{instances.data?.items.map(item=><a className="stage-row" key={item.id} href={'#/plans/'+id+'?tab=instances'}>{roles.data?.items.find(role=>role.id===item.role_id)?.name||item.role_id} · {item.task_key}<span>{state(item.status)}</span></a>)}
      {instances.data?.items.length===0&&<p>暂无已派发的子 Agent。</p>}
      {instances.error&&<p role="alert">{errorMessage(instances.error)}</p>}</>:detail.data?.tasks.filter(t=>t.kind==='agent').map(t=><a className="stage-row" key={t.id} href={'#/plans/'+id}>{profileName(t.profile)} · {t.task_key}<span>{state(t.status)}</span></a>)}</>:<p>还没有研究任务</p>}</div>
}

const TRACE_STAGE:Record<string,{name:string;done:string;run:string}>={
  collect:{name:'数据获取',done:'已获取标的财务与行情数据（经数据网关）',run:'正在获取财务与行情数据…'},
  analyze:{name:'分析计算',done:'已完成财务分析与 claims',run:'正在计算盈利能力与估值指标…'},
  draft:{name:'撰写草稿',done:'已生成结构化点评草稿',run:'正在按 report_comment 起草…'},
  qc:{name:'质量门禁',done:'submit_report 门禁已通过',run:'正在校验数字一致性与引用覆盖…'},
  approval:{name:'人工审批',done:'审批已通过，渲染已解锁',run:'等待人工审批…'},
  render:{name:'渲染导出',done:'已渲染 Markdown / DOCX',run:'正在渲染终稿…'},
}
const TASK_STAGE:Record<string,string>={fetch:'collect',fin_analyze:'analyze',valuation:'analyze',macro_memo:'analyze',industry_memo:'analyze',domain_memo:'analyze',draft:'draft',submit_report:'draft',qc:'qc',approval:'approval',render:'render'}

export function PlansPage({id,query}:{id:string|null;query:URLSearchParams}){
  const [filter,setFilter]=useState(''),[q,setQ]=useState(''),[show,setShow]=useState(query.get('new')==='1')
  const [cursor,setCursor]=useState(''),[previous,setPrevious]=useState<string[]>([])
  const ws=query.get('workspace')||''
  const params=new URLSearchParams({limit:'30',...(ws?{workspace_id:ws}:{}),...(filter?{status:filter}:{}),...(q?{q}:{}),...(cursor?{cursor}:{})})
  const list=useQuery({queryKey:['plans',params.toString()],queryFn:()=>api<Page<Plan>>(base+'/plans?'+params),refetchInterval:4000})
  useEffect(()=>{setCursor('');setPrevious([])},[filter,q,ws])
  const hasFilter=!!(filter||q||ws)
  return <main className="page">
    <header className="page-head"><div><div className="eyebrow"><Icon name="play"/>研究编排</div><h1>任务中心</h1>
      <div className="head-sub">创建研究计划，追踪每个任务的执行轨迹与产物。</div></div>
      <div className="page-actions"><a className="btn" href="#/automations"><Icon name="clock"/>定时任务</a>
      <button className="btn primary" onClick={()=>setShow(!show)}><Icon name="plus"/>{show?'收起表单':'新建任务'}</button></div></header>
    {show&&<CreatePlan key={ws+':'+query.get('thread')} initial={ws} threadId={query.get('thread')} skill={query.get('skill')} fingerprint={query.get('fingerprint')}/>}
    <div className="filterbar">
      <div className="search-input" style={{flex:'1 1 280px'}}><Icon name="search"/>
        <input aria-label="搜索任务" placeholder="搜索标题或标的" value={q} onChange={e=>setQ(e.target.value)}/></div>
      <select aria-label="任务状态" value={filter} onChange={e=>setFilter(e.target.value)}><option value="">全部状态</option>{['planned','running','waiting','succeeded','failed','cancelled'].map(s=><option key={s} value={s}>{state(s)}</option>)}</select>
      {list.isFetching&&<span className="chip outline"><Icon name="activity"/>刷新中…</span>}
    </div>
    <div className="tc-layout">
    <section className="card card-table">
    {list.isPending?<Skeleton rows={7}/>:<>
    <div className="tbl-wrap"><table className="stage-table"><thead><tr><th>研究任务</th><th>模式</th><th>进度</th><th>状态</th></tr></thead><tbody>{list.data?.items.map(p=>{
      return <tr key={p.id} className={p.id===id?'chosen':undefined}><td><a href={'#/plans/'+p.id}>{p.title}</a></td>
        <td><span className="chip mono">{displayMode(p)}</span></td>
        <td>{p.task_summary.total?`已完成 ${p.task_summary.succeeded} 项，当前共 ${p.task_summary.total} 项`:'根任务'}{p.delivery_status==='complete'&&<small>已交付</small>}</td>
        <td><span className={'badge '+tone(p.execution_status||p.status)}><span className="d"/>{state(p.execution_status||p.status)}</span></td></tr>})}</tbody></table></div>
    {list.data&&!list.data.items.length&&<div className="empty"><span className="empty-ico"><Icon name="play"/></span>
      <div className="big">{hasFilter?'没有符合条件的任务':'还没有研究任务'}</div>
      <p>{hasFilter?'调整搜索关键词或状态筛选后再试。':'通过对话或发起研究表单提交目标。'}</p>
      {!hasFilter&&<div className="empty-actions"><button className="btn primary" onClick={()=>setShow(true)}><Icon name="plus"/>新建任务</button></div>}</div>}</>}
    {list.error&&<div className="card-pad"><div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(list.error)}</span></div></div>}
    <div className="list-foot">{previous.length>0&&<button className="btn sm subtle" onClick={()=>{setCursor(previous.at(-1)!);setPrevious(previous.slice(0,-1))}}>上一页</button>}
    {list.data?.next_cursor&&<button className="btn sm" onClick={()=>{setPrevious([...previous,cursor]);setCursor(list.data!.next_cursor!)}}>下一页</button>}</div></section>
    <section className={'card'+(id?' card-pad':' tc-detail-empty')}>{id?<PlanDetail key={id+':'+query.get('tab')+':'+query.get('task')} id={id}
      initialTab={query.get('tab')==='instances'?'instances':'plan'} initialTask={query.get('task')}/>:<div className="empty"><span className="empty-ico"><Icon name="list"/></span>
      <div className="big">选择一个研究任务</div><p>在左侧列表点击任务，即可查看计划视图、任务详情与执行轨迹，无需离开列表。</p></div>}</section>
    </div></main>
}

export function PlanInstances({planId,onTask}:{planId:string;onTask?:(id:string)=>void}){
  const [selected,setSelected]=useState('')
  const list=useQuery({queryKey:['instances',planId],queryFn:()=>api<{items:AgentInstance[]}>(base+'/plans/'+planId+'/instances'),refetchInterval:2500})
  const roles=useQuery({queryKey:['agent-roles'],queryFn:()=>api<{items:AgentRole[]}>(base+'/agent-roles')})
  const detail=useQuery({queryKey:['instance',selected],enabled:!!selected,queryFn:()=>api<InstanceDetail>(base+'/instances/'+selected),refetchInterval:2500})
  const error=list.error||roles.error||detail.error
  return <section aria-label="子 Agent 实例">
    {error&&<p role="alert">{errorMessage(error)}</p>}
    {list.isPending&&<Skeleton rows={3}/>}
    {list.data?.items.length===0&&<p>暂无已派发的子 Agent。</p>}
    {list.data?.items.map(item=><article key={item.id} className="card card-pad">
      <h3>{roles.data?.items.find(role=>(role.id||role.role_id)===item.role_id)?.name||item.role_id} · {item.task_key}</h3>
      <p>{state(item.status)} · 角色版本 {item.role_version}</p>
      <p>{item.goal}</p>
      {!!item.result?.checks?.length&&<ul aria-label="确定性校验">{item.result.checks.map(check=><li key={check.invocation_id}>{checkStates[check.outcome]||check.outcome} · {check.ref}</li>)}</ul>}
      {item.result?.summary&&<p style={{whiteSpace:'pre-wrap'}}>{item.result.summary}</p>}
      {!!item.result?.provenance_ids?.length&&<p>证据引用 {item.result.provenance_ids.join('、')}</p>}
      {!!item.result?.missing?.length&&<ul aria-label="未完成事项">{item.result.missing.map((gap,i)=><li key={i}>{gap}</li>)}</ul>}
      <div className="stage-tools">
        {onTask?<button className="btn" type="button" onClick={()=>onTask(item.task_id)}>查看任务</button>:
          <a className="btn" href={'#/plans/'+planId+'?task='+item.task_id}>查看任务</a>}
        <button className="btn" type="button" aria-expanded={selected===item.id} onClick={()=>setSelected(selected===item.id?'':item.id)}>授权与调用</button>
      </div>
      {selected===item.id&&(detail.isPending?<Skeleton rows={2}/>:detail.data&&<dl>
        <dt>工具</dt><dd>{detail.data.effective_grant?Object.keys(detail.data.effective_grant.tools).join('、')||'无':'待分配'}</dd>
        <dt>Skill</dt><dd>{detail.data.effective_grant?Object.keys(detail.data.effective_grant.skills).join('、')||'无':'待分配'}</dd>
        <dt>实际加载</dt><dd>{detail.data.loaded?[...Object.keys(detail.data.loaded.tools),...Object.keys(detail.data.loaded.skills)].join('、')||'尚无':'尚无'}</dd>
        <dt>调用记录</dt><dd>{detail.data.calls.length?<ul>{detail.data.calls.map(call=><li key={call.id}>{call.tool} · {state(call.status)}{call.provenance_ids.length>0&&' · '+call.provenance_ids.join('、')}</li>)}</ul>:'暂无调用'}</dd>
      </dl>)}
    </article>)}
    <details><summary>角色说明</summary>{roles.data?.items.map(role=><p key={role.id||role.role_id}><strong>{role.name}</strong>　{role.description}</p>)}</details>
  </section>
}

function PlanDetail({id,initialTab,initialTask}:{id:string;initialTab:'plan'|'instances';initialTask:string|null}){
  const qc=useQueryClient(),[focus,setFocus]=useState(initialTask||''),[feedback,setFeedback]=useState(''),[err,setErr]=useState(''),[busy,setBusy]=useState(false)
  const [history,setHistory]=useState<{seq:number;type:string;text:string;stage?:string}[]>([]),[extra,setExtra]=useState(''),[tab,setTab]=useState<'plan'|'task'|'trace'|'instances'|'files'>(initialTask?'task':initialTab)
  const plan=useQuery({queryKey:['plan',id],queryFn:()=>api<Plan>(base+'/plans/'+id),refetchInterval:2000})
  const p=plan.data,selected=focus||p?.tasks[0]?.id||''
  const task=useQuery({queryKey:['task',selected],queryFn:()=>api<Task>(base+'/tasks/'+selected),enabled:!!selected,refetchInterval:2500})
  const artifacts=useQuery({queryKey:['artifacts',id],queryFn:()=>api<Page<Artifact>>(base+'/plans/'+id+'/artifacts'),refetchInterval:3500})
  const timeline=useQuery({queryKey:['timeline',id],enabled:tab==='trace',
    queryFn:()=>api<{items:{seq:number;type:string;tool?:string;status?:string}[]}>(base+'/plans/'+id+'/timeline')})
  const tasksRef=useRef<Task[]>([])
  tasksRef.current=p?.tasks||[]
  const planPath=base+'/plans/'+id
  useEventChannel(p?planPath+'/events':null,p?.event_cursor?planPath:null,[...researchEvents,'tool.call','plan.resumed','task.revised','plan.revised'],{
    onReconnect:()=>void qc.invalidateQueries({queryKey:['plan',id]}),
    onFrame:(type,msg)=>{
      const taskId=String(msg.task_id||'')
      const key=tasksRef.current.find(t=>t.id===taskId)?.task_key || String(msg.task_key||'')
      const stage=TASK_STAGE[key]
      const label=TRACE_STAGE[stage]
      let text=String(msg.plan_seq||'')+' · '
      if(type==='tool.call'&&label) text+=label.run+' · '+String(msg.tool||'')
      else if(type==='sandbox.status_changed'){
        const sandboxStatus=String(msg.status||'')
        const cause=String(msg.reason||'')
        text+=(msg.language==='python'?'Python':'JavaScript')+' · '+(sandboxStates[sandboxStatus]||state(sandboxStatus))
        if(cause)text+=' · '+(sandboxErrors[cause]||cause)
      }
      else if(type==='task_run.succeeded'&&label) text+=label.done
      else if(type==='task_run.started'&&label) text+=label.run
      else text+=type
      if(msg.error_code) text+=' · '+String(msg.error_code)
      const seq=Number(msg.plan_seq||msg.seq||0)
      setHistory(h=>h.some(item=>item.seq===seq)?h:[...h.slice(-99),{seq,type,text,stage}])
      void qc.invalidateQueries({queryKey:['plan',id]})
      if(type.startsWith('supplement.'))void qc.invalidateQueries({queryKey:['supplements',id]})
      if(/^(delivery|review|result|export)\./.test(type))void qc.invalidateQueries({queryKey:['delivery']})
    }})
  async function act(path:string,body:object={}){
    setBusy(true);setErr('')
    try{await post('/plans/'+id+'/'+path,body);await qc.invalidateQueries({queryKey:['plan',id]});await qc.invalidateQueries({queryKey:['task',selected]})}catch(e){setErr(errorMessage(e))}finally{setBusy(false)}
  }
  async function control(path:string,body:object,after?:()=>void){
    setBusy(true);setErr('')
    try{
      await api(base+path,{method:'POST',body:JSON.stringify(body),headers:{'Idempotency-Key':crypto.randomUUID(),'If-Match':String(p?.plan_version)}})
      await Promise.all([qc.invalidateQueries({queryKey:['plan',id]}),qc.invalidateQueries({queryKey:['task',selected]}),qc.invalidateQueries({queryKey:['supplements',id]})]);after?.()
    }catch(e){setErr(errorMessage(e))}finally{setBusy(false)}
  }
  if(!p)return plan.error?<div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(plan.error)}</span></div>:<Skeleton rows={6}/>
  const t=task.data,terminal=['cancelled','succeeded','failed'].includes(p.status)
  const trace=[...new Map([
    ...(timeline.data?.items||[]).map(item=>[item.seq,{...item,text:[item.type,item.tool,item.status].filter(Boolean).join(' · ')}] as const),
    ...history.map(item=>[item.seq,item] as const),
  ]).values()].sort((a,b)=>a.seq-b.seq)
  return <div><header className="page-head"><div><div className="eyebrow"><Icon name="play"/>研究任务</div><h2>{p.title}</h2>
    <div className="head-sub"><span className={'badge '+tone(p.execution_status||p.status)}><span className="d"/>{state(p.execution_status||p.status)}</span>
      {p.delivery_status&&<span className="chip outline">{p.delivery_status==='complete'?'已交付':'交付未完成'}</span>}
      <span className="chip mono">{displayMode(p)}</span><span className="chip outline">v{p.plan_version}</span></div></div>
    <div className="stage-tools" style={{margin:0}}>{p.can_complete_initial_budget&&<button className="btn" disabled={busy} onClick={()=>control('/plans/'+id+'/initial-budget',{})}>应用已配置预算并恢复</button>}{!terminal&&(p.pause_requested?<button className="btn" disabled={busy} onClick={()=>act('resume')}><Icon name="play"/>恢复</button>:['running','planned'].includes(p.status)&&<button className="btn" disabled={busy} onClick={()=>act('pause')}>暂停</button>)}{!terminal&&<button className="btn danger" disabled={busy} onClick={()=>{if(confirm('取消此计划及尚未完成的任务？'))void act('cancel',{reason:'任务中心取消'})}}>取消计划</button>}</div></header>
    {err&&<div className="notice red" role="alert"><Icon name="alert"/><span>{err}</span></div>}
    {p.routing_status&&<p>{p.mode_rationale}{p.waiting_condition?.reason==='dependencies'?' · 等待步骤结果':''}</p>}
    {!terminal&&p.routing_status==='confirm'&&p.route_candidate&&<button className="btn" disabled={busy} onClick={()=>control('/plans/'+id+'/route-confirmation',{decision_id:p.route_decision_id,mode:p.route_candidate})}>确认切换至 {modeNames[p.route_candidate]}</button>}
    {p.origin_thread_id&&<a className="btn sm" href={'#/workspace/'+p.workspace_id+'?thread='+p.origin_thread_id+'&plan='+p.id}>返回研究对话</a>}
    {p.routing_status&&<SupplementPanel plan={p}/>}
    <DeliveryActions planId={id}/>
    {p.plan_runs&&<section aria-label="主 Agent 执行记录">{p.plan_runs.map(r=><div key={r.id}>
      <h3>第 {r.attempt} 次执行 · {state(r.status)}</h3>
      {r.output_ports?.summary&&<p style={{whiteSpace:'pre-wrap'}}>{r.output_ports.summary}</p>}
      {r.error&&<p role="alert">{r.error}</p>}
    </div>)}</section>}
    <div className="side-tabs" role="tablist">{([['plan','计划视图'],['task','任务详情'],['instances','子 Agent 实例'],['trace','执行轨迹'],['files','本次附件']] as const).map(([key,label])=>
      <button key={key} type="button" role="tab" aria-selected={tab===key} onClick={()=>setTab(key)}>{label}</button>)}</div>
    {tab==='instances'&&<PlanInstances planId={id} onTask={taskId=>{setFocus(taskId);setTab('task')}}/>}
    {tab==='plan'&&<ResultLinks planId={id}/>}
    {tab==='files'&&<ResearchAttachments planId={id} workspaceId={p.workspace_id}/>}
    {tab==='plan'&&<div>{p.tasks.map(n=><button key={n.id} className={'stage-node '+(n.id===selected?'chosen':'')} onClick={()=>{setFocus(n.id);setTab('task')}}><strong>{n.task_key}</strong><span>{state(n.status)}</span><small>{p.dependencies.filter(e=>e.to_task_id===n.id).map(e=>p.tasks.find(x=>x.id===e.from_task_id)?.task_key).join(' + ')||'入口'} → {n.task_key}</small></button>)}</div>}
    {tab==='task'&&<div>{t&&<><h3>{t.task_key} · {state(t.status)}</h3><p>{profileName(t.profile)||t.kind} · 执行 {t.attempts} 次</p><p>输入　{t.input_ports.join('、')||'—'}<br/>输出　{t.output_ports.join('、')||'—'}</p>
    {t.skill_binding&&<a href={'#/extensions/'+t.skill_binding.name}>技能　{t.skill_binding.name}</a>}{t.last_error&&<p role="alert">{t.last_error}</p>}
    {!!t.sandbox_executions?.length&&<section aria-label="沙箱执行"><h3>沙箱执行</h3><ul>{t.sandbox_executions.map(run=><li key={run.id}>{run.language==='javascript'?'JavaScript':'Python'} · {sandboxStates[run.status]||state(run.status)}{run.error&&' · '+(sandboxErrors[run.error]||run.error)}</li>)}</ul></section>}
    {!p.routing_status&&t.status==='FAILED'&&p.status!=='cancelled'&&<button className="btn" disabled={busy} onClick={()=>act('tasks/'+t.id+'/retry')}>重试</button>}
    {p.routing_status&&!terminal&&['PENDING','READY','RUNNING','WAITING','RECOVERING'].includes(t.status)&&<button className="btn danger" disabled={busy} onClick={()=>control('/tasks/'+t.id+'/cancel',{reason:'用户取消分支'})}>取消分支</button>}
    {p.waiting_reason==='needs_attention'&&t.kind==='agent'&&<div className="stage-tools"><label>修订意见<input value={feedback} onChange={e=>setFeedback(e.target.value)}/></label><button className="btn" disabled={!feedback.trim()||busy} onClick={()=>act('tasks/'+t.id+'/revise',{feedback})}>修订并重新执行</button></div>}
    {t.task_runs?.map(r=><details key={r.id}><summary>第 {r.attempt} 次 · {state(r.status)}</summary><pre>{JSON.stringify(r,null,2)}</pre></details>)}</>}
    <h3>产物</h3>{artifacts.data?.items.map(a=><a className="stage-row" key={a.id} href={a.kind==='draft'?'#/drafts/'+a.id:base+'/artifacts/'+a.id+'/content'} target={a.kind==='draft'?undefined:'_blank'} rel="noreferrer">{a.logical_id.split('/').pop()} · v{a.version}<small>{a.kind}</small></a>)}
    {artifacts.data&&!artifacts.data.items.length&&<p className="tiny">任务完成或生成草稿后，产物会出现在这里。</p>}
    {!terminal&&(p.source==='workflow'||p.waiting_reason==='completion_unsatisfied')&&<details><summary>追加研究</summary><label className="field"><span>追加请求 JSON</span><textarea value={extra} onChange={e=>setExtra(e.target.value)} placeholder='{"tasks":[{"task_key":"industry_memo"}]}'/></label><button className="btn" disabled={busy||!extra} onClick={()=>{try{void act('append-research',JSON.parse(extra))}catch{setErr('请输入有效的 JSON')}}}>追加</button></details>}</div>}
    {tab==='trace'&&<ol className="stage-events">{(!p.routing_status?Object.values(TRACE_STAGE):[]).map(stage=>{
      const hit=history.filter(item=>item.stage && TRACE_STAGE[item.stage]?.name===stage.name)
      const latest=hit.at(-1)
      return <li key={stage.name}><strong>{stage.name}</strong> · {latest?latest.text:'待执行'}</li>
    })}{trace.map(item=><li key={item.seq+item.type}>{item.text}</li>)}</ol>}
  </div>
}

const waitingLabels:Record<string,string>={dependencies:'等待依赖步骤',needs_attention:'需要检查未完成事项',
  clarify:'等待补充信息',confirm:'等待确认执行模式',quality_blocked:'等待处理审核阻断',paused:'用户已暂停',
  budget_unconfigured:'等待预算配置',context_overflow:'上下文超出可用容量',sandbox_queued:'等待沙箱资源',
  quality_repair:'等待修正与复核',permission_denied:'当前没有执行权限',new_requirements:'等待应用补充要求'}

function SupplementPanel({plan}:{plan:Plan}) {
  const client=useQueryClient()
  const [content,setContent]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('')
  const [picked,setPicked]=useState<FileItem[]>([]),[uploading,setUploading]=useState(false)
  const key=useRef({body:'',id:''})
  const query=useQuery({queryKey:['supplements',plan.id],queryFn:()=>api<{items:Supplement[]}>(base+'/plans/'+plan.id+'/supplements'),refetchInterval:4000})
  const editable=['PENDING','RUNNING','WAITING','RECOVERING'].includes(plan.execution_status||'')
  async function submit(event:FormEvent) {
    event.preventDefault();setBusy(true);setError('')
    const body=JSON.stringify({content,file_refs:picked.map(item=>item.id)})
    if(key.current.body!==body)key.current={body,id:crypto.randomUUID()}
    try {
      await api(base+'/plans/'+plan.id+'/supplements',{method:'POST',body,
        headers:{'Idempotency-Key':key.current.id,'If-Match':String(plan.plan_version)}})
      setContent('');setPicked([]);key.current={id:'',body:''};await query.refetch()
    } catch(failure) {setError(errorMessage(failure));void client.invalidateQueries({queryKey:['plan',plan.id]})}
    finally {setBusy(false)}
  }
  const labels:Record<string,string>={received:'已收到',pending:'待应用',applied:'已应用',rejected:'无法应用'}
  if(!editable&&!query.data?.items.length&&!query.error)return null
  return <section className="panel-block"><h3>补充要求</h3>
    {editable&&<form onSubmit={submit}>
      <label>要求或说明<textarea value={content} onChange={e=>setContent(e.target.value)} required/></label>
      <label>补充附件<input type="file" disabled={uploading||busy} onChange={async event=>{
        const file=event.currentTarget.files?.[0];event.currentTarget.value='';if(!file)return
        setUploading(true)
        try{const item=await files.upload(plan.workspace_id,file);setPicked(rows=>[...rows,item])}
        catch(failure){setError(errorMessage(failure))} finally{setUploading(false)}
      }}/></label>
      {picked.map(item=><div key={item.id}>{item.name} <button className="btn sm" type="button"
        onClick={()=>setPicked(rows=>rows.filter(row=>row.id!==item.id))}>移除</button></div>)}
      <button className="btn" disabled={busy||uploading||!content.trim()}>提交补充</button>
    </form>}
    {(error||query.error)&&<p role="alert">{error||errorMessage(query.error)}</p>}
    {query.data?.items.map(item=><div className="msec" key={item.id}>
      <strong>{labels[item.application_status||item.status]||item.status}</strong><p>{item.content}</p>
      {!!item.affected_steps?.length&&<p>影响步骤：{item.affected_steps.join('、')}</p>}
      {item.failure_reason&&<p>{item.failure_reason}</p>}
    </div>)}
  </section>
}

export function ResearchProgress({planId}:{planId:string}) {
  const client=useQueryClient()
  const query=useQuery({queryKey:['plan',planId],queryFn:()=>api<Plan>(base+'/plans/'+planId),refetchInterval:5000})
  const [error,setError]=useState('')
  const p=query.data
  if(!p)return query.error?<p role="alert">{errorMessage(query.error)}</p>:<Skeleton rows={3}/>
  const status=p.execution_status||p.status
  const wait=p.waiting_condition?.reason
  async function confirmRoute(){
    if(!p)return
    try{
      await api(base+'/plans/'+planId+'/route-confirmation',{method:'POST',
        headers:{'Idempotency-Key':crypto.randomUUID(),'If-Match':String(p.plan_version)},
        body:JSON.stringify({decision_id:p.route_decision_id,mode:p.route_candidate})})
      await client.invalidateQueries({queryKey:['plan',planId]})
    }catch(failure){setError(errorMessage(failure))}
  }
  return <div className="panel-block">
    <div className="stage-tools"><span className={'badge '+tone(status)}>{state(status)}</span>
      <span className="chip">{displayMode(p)}</span>{p.delivery_status&&<span>{p.delivery_status==='complete'?'已交付':'交付未完成'}</span>}</div>
    <p>{p.mode_rationale}</p>{wait&&<p role="status">{waitingLabels[wait]||'研究正在等待处理，任务详情提供更多信息。'}</p>}
    {p.routing_status==='confirm'&&p.route_candidate&&<button className="btn" type="button" onClick={()=>void confirmRoute()}>
      确认切换至 {modeNames[p.route_candidate]}</button>}
    {error&&<p role="alert">{error}</p>}
    {!!p.tasks.length&&<ol>{p.tasks.map(task=><li key={task.id}>
      <a href={'#/plans/'+planId+'?task='+task.id}>{task.task_key}</a> · {state(task.status)}
    </li>)}</ol>}
    {!!p.dependencies.length&&<details><summary>步骤依赖</summary><ul>{p.dependencies.map(edge=><li key={edge.from_task_id+edge.to_task_id}>
      {p.tasks.find(task=>task.id===edge.from_task_id)?.task_key} → {p.tasks.find(task=>task.id===edge.to_task_id)?.task_key}
    </li>)}</ul></details>}
    <a className="btn sm" href={'#/plans/'+planId}>完整任务详情</a>
    {p.routing_status&&<SupplementPanel plan={p}/>}
  </div>
}

type Version={version:string;fingerprint:string;status:string;files:{path:string;sha256:string}[]}
export function SkillsPage({name,query}:{name:string|null;query?:URLSearchParams}){
  const all=useQuery({queryKey:['skills'],queryFn:()=>skillList()}),[search,setSearch]=useState(''),[fp,setFp]=useState('')
  const tab=query?.get('tab')||'skills'
  const skill=all.data?.items.find(s=>s.name===name)
  const versions=useQuery({queryKey:['versions',name],enabled:!!name,queryFn:()=>api<Page<Version>>(base+'/skills/'+name+'/versions')})
  const v=versions.data?.items.find(x=>x.fingerprint===fp)||versions.data?.items[0]
  const filtered=all.data?.items.filter(s=>(s.name+s.description).includes(search))||[]
  return <main className="page"><header className="page-head"><div>
    {name&&<a className="page-back" href="#/extensions"><Icon name="chevronRight"/>全部技能</a>}
    <div className="eyebrow"><Icon name="cpu"/>技能中心</div>
    <h1>{skill?.description||'技能中心'}</h1>
    <div className="head-sub">浏览可复用的研究技能，锁定历史版本发起研究任务。</div></div></header>
    <div className="side-tabs" role="tablist">
      <a href="#/extensions" className={tab==='skills'?'active':undefined}>技能包</a>
      <a href="#/extensions?tab=connectors" className={tab==='connectors'?'active':undefined}>连接器</a>
    </div>
    {tab==='connectors'&&<section className="card card-pad"><div className="card-title"><Icon name="globe"/>连接器已迁移</div>
      <p className="tiny" style={{marginTop:8}}>数据网关与 MCP 连接器改在设置中管理。</p>
      <div className="stage-tools" style={{marginTop:12}}><a className="btn primary" href="#/settings?tab=gateway"><Icon name="globe"/>打开设置 · 数据网关</a></div></section>}
    {tab!=='connectors'&&<>
    {all.error&&<div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(all.error)}</span></div>}
    {name&&skill?<section className="card">
      <div className="card-head"><div className="card-title"><Icon name="cpu"/><span className="num">{skill.name}</span>
        <span className={'badge '+(skill.status==='enabled'?'ok':'idle')}><span className="d"/>{skill.status==='enabled'?'已启用':skill.status}</span></div>
        {skill.user_selectable&&v&&<button className="btn primary" type="button" onClick={()=>{location.hash='#/plans?new=1&skill='+encodeURIComponent(skill.name)+'&fingerprint='+encodeURIComponent(v.fingerprint)}}><Icon name="play"/>用此版本发起研究</button>}</div>
      <div className="card-pad">
        <p>{skill.description}</p>
        <dl><dt>适用方法</dt><dd>{skill.method_summary||skill.description}</dd>
          <dt>所需资料</dt><dd>{skill.materials?.join('、')||'按研究目标准备可核验的资料。'}</dd></dl>
        <details><summary>版本与能力详情</summary>
        <div className="kv-grid">
          <div><div className="k">类型</div><div className="v">{skill.kind} · {skill.adapter}</div></div>
          <div><div className="k">执行画像</div><div className="v">{skill.allowed_profiles.map(profileName).join('、')||'—'}</div></div>
          <div><div className="k">必需 MCP 能力</div><div className="v">{skill.required_capabilities.join('、')||'无'}</div></div>
        </div>
        <div className="filterbar" style={{marginTop:12,marginBottom:0}}>
          <label className="field-inline"><span>历史版本</span>
            <select value={v?.fingerprint||''} onChange={e=>setFp(e.target.value)}>{versions.data?.items.map(x=><option key={x.fingerprint} value={x.fingerprint}>{x.version}</option>)}</select></label>
          {v&&<span className="chip mono" title={v.fingerprint}>{v.version}</span>}
          {versions.isFetching&&<span className="chip outline"><Icon name="activity"/>读取版本…</span>}
        </div>
        {versions.error&&<div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(versions.error)}</span></div>}
        </details>
      </div>
      <div className="card-pad" style={{paddingTop:0}}>
        <div className="card-title"><Icon name="folder"/>包内文件<span className="card-sub">{v?.files.length??0} 个</span></div>
      </div>
      <div>{v?.files.map(f=><a className="stage-row" key={f.path} href={base+'/skills/'+name+'/versions/'+v.fingerprint+'/files/'+f.path.split('/').map(encodeURIComponent).join('/')} download>
        <span className="row-ico"><Icon name="doc"/></span><span className="grow">{f.path}</span><small className="num">{f.sha256.slice(0,12)}</small></a>)}</div>
    </section>:<>
      <div className="filterbar"><div className="search-input"><Icon name="search"/>
        <input aria-label="搜索技能" placeholder="搜索技能名称" value={search} onChange={e=>setSearch(e.target.value)}/></div>
        {search&&<span className="chip outline">关键词 “{search}”</span>}</div>
      {all.isPending&&<section className="card"><Skeleton rows={5}/></section>}
      {!all.isPending&&<div className="stage-cards">{filtered.map(s=><a className="card" key={s.name} href={'#/extensions/'+s.name}><small>{s.kind} · v{s.version}</small><h2>{s.description}</h2><p>{s.name}</p><span>{s.allowed_profiles.map(profileName).join(' / ')}</span></a>)}</div>}
      {all.data&&!filtered.length&&<div className="card"><div className="empty"><span className="empty-ico"><Icon name="cpu"/></span>
        <div className="big">{search?'没有匹配的技能':'暂无技能包'}</div><p>{search?'尝试更换关键词。':'技能包发布后会出现在这里，可用于锁定版本发起研究。'}</p></div></div>}</>}
    </>}
  </main>
}
