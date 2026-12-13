import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Icon } from '../components/icons'
import { Skeleton } from '../components/ui'
import { api, errorMessage, type Page } from '../api'
import { LoadMore, usePagedList } from '../components/pagination'
import { DeliveryActions, ResultDetail, ResultLinks } from './ResearchResults'

const root = '/api/v1'
type Ref = {artifact_id:string}
type Draft = {id:string;compiled_artifact_id?:string;title:string;ticker:string;as_of:string;plan_id:string;version:number;approval_id?:string;approval_status?:string;exportable:boolean;final_artifacts:Record<string,Ref>;sha256:string;created_at:string}
type Approval = {id:string;title:string;ticker:string;assignee:{id:string;display_name:string}|null;plan_id:string;artifact_id:string;artifact_version:number;status:string;question:string;summary:string;risk:string;comment?:string;due_at:string|null;gate_summary:{name:string;ok:boolean}[];review_verdict?:{status:string}}
type Claim = {claim_id:string;fact_ids:string[];value:string;unit:string;evidence_refs:string[]}
type Source = {id:string;request_id:string;source:string;tool:string;as_of:string;locator?:string;snippet:string}
const states:Record<string,string> = {pending:'待审批',approved:'已通过',rejected:'已驳回',expired:'已过期',cancelled:'已取消'}
const names:Record<string,string>={report_qc:'七章与估值',tie_out:'数值对账',provenance_integrity:'来源完整性'}
const approvalTone=(s:string)=>({pending:'wait',approved:'ok',rejected:'bad'} as Record<string,string>)[s]||'idle'
const draftTone=(s?:string)=>s==='approved'?'ok':s==='rejected'?'bad':s==='pending'?'wait':'idle'

function Decision({a}:{a:Approval}) {
  const [comment,setComment]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('')
  const client=useQueryClient()
  const identity=client.getQueryData<{account_enabled:boolean;user:{id:string;role:string}}>(['identity'])
  const mayAssign=identity?.account_enabled && identity.user.role==='admin' && a.status==='pending'
  const mayDecide=a.status==='pending' && !!a.assignee && (!identity?.account_enabled ||
    (identity.user.id===a.assignee.id && ['approver','admin'].includes(identity.user.role)))
  const [assignee,setAssignee]=useState('')
  const members=useQuery({queryKey:['approval-assignees'],enabled:!!mayAssign,
    queryFn:()=>api<Page<{id:string;role:string;status:string;display_name:string}>>(root+'/members?limit=100')})
  async function reassign(){
    setBusy(true);setError('')
    try {
      await api(root+'/approvals/'+a.id+'/reassign',{method:'POST',body:JSON.stringify({assignee_id:assignee})})
      setAssignee('');await client.invalidateQueries({queryKey:['reports']})
    } catch(e){setError(errorMessage(e))} finally{setBusy(false)}
  }
  async function submit(decision:string){
    setBusy(true);setError('')
    try {
      await api(root+'/approvals/'+a.id+'/decision',{method:'POST',body:JSON.stringify({decision,comment})})
      setComment('');await client.invalidateQueries({queryKey:['reports']})
    } catch(e){setError(errorMessage(e))} finally{setBusy(false)}
  }
  return <section className="card card-pad">
    <header className="page-head"><div><div className="eyebrow"><Icon name="checkCircle"/>审批请求</div>
      <h2>{a.question} · v{a.artifact_version}</h2>
      <div className="head-sub"><span className="chip mono">{a.title}</span><span className="chip mono">{a.ticker}</span>
        <span className={'badge '+approvalTone(a.status)}><span className="d"/>{states[a.status]}</span></div></div></header>
    <div className="filterbar" style={{marginBottom:'12px'}}>
      <span className="chip outline"><Icon name="activity"/>{a.assignee?'指派 '+a.assignee.display_name:'待指派审批人'}</span>
      <span className="chip outline"><Icon name="clock"/>{a.due_at?'截止 '+a.due_at:'未设截止时间'}</span>
      {a.review_verdict&&<span className="chip violet">独立审核 {a.review_verdict.status}</span>}
    </div>
    <div className="decision-body"><p>{a.summary}</p><p><strong>风险提示</strong>　{a.risk}</p></div>
    <div className="filterbar" style={{marginTop:'12px'}}>{a.gate_summary.map(c=><span key={c.name} className={'chip '+(c.ok?'green':'red')}>
      <Icon name={c.ok?'checkCircle':'alert'}/>{names[c.name]||c.name} {c.ok?'通过':'未通过'}</span>)}</div>
    <div className="stage-tools">
      <a className="btn sm" href={'#/drafts/'+a.artifact_id}><Icon name="doc"/>查看此版全文和来源</a>
      <a className="btn sm subtle" href={'#/plans/'+a.plan_id}><Icon name="play"/>查看原计划</a>
    </div>
    {mayAssign&&<div className="stage-tools"><label>新审批人<select value={assignee} onChange={e=>setAssignee(e.target.value)}>
      <option value="">选择成员</option>{members.data?.items.filter(m=>m.status==='active'&&['approver','admin'].includes(m.role))
        .map(m=><option value={m.id} key={m.id}>{m.display_name}</option>)}</select></label>
      <button className="btn" disabled={busy||!assignee} onClick={reassign}>转交审批</button></div>}
    {a.status==='expired'&&<div className="notice amber"><Icon name="info"/><span>此审批已过期。可在原计划中取消并重新发起点评。</span></div>}
    {mayDecide?<div className="decision-actions">
      <label className="field"><span>审批批注</span><textarea value={comment} onChange={e=>setComment(e.target.value)} placeholder="说明批准依据或驳回原因"/></label>
      <div className="stage-tools" style={{margin:'12px 0 0'}}>
        <button className="btn primary" disabled={busy||!comment.trim()} onClick={()=>submit('approve')}><Icon name="checkCircle"/>批准此版本</button>
        <button className="btn danger" disabled={busy||!comment.trim()} onClick={()=>submit('reject')}>驳回修订</button></div>
    </div>:a.comment&&<p className="tiny">审批批注：{a.comment}</p>}
    {error&&<div className="notice red" role="alert"><Icon name="alert"/><span>{error}</span></div>}
  </section>
}

export function ChatApprovals({thread}:{thread:string}){
  const q=useQuery({queryKey:['reports','chat',thread],queryFn:()=>api<Page<Approval>>(root+'/approvals?thread_id='+thread+'&status=pending'),refetchInterval:4000})
  return <>{q.data?.items.map(a=><Decision key={a.id} a={a}/>)}</>
}

export function ReportCenter({approval,id}:{approval:boolean;id:string|null}){
  const [status,setStatus]=useState('pending'),[cursor,setCursor]=useState(''),[back,setBack]=useState<string[]>([])
  const path=approval?'/approvals?status='+status:'/artifacts?kind=draft&is_current=true'
  const list=useQuery({queryKey:['reports','list',path,cursor],queryFn:()=>api<Page<Draft|Approval>>(root+path+'&limit=24&cursor='+encodeURIComponent(cursor)),enabled:!id,refetchInterval:4000})
  if(id)return approval?(id.startsWith('pa_')?<main className="page"><a href="#/approvals">返回待我确认</a>
    <DeliveryActions actionId={id}/></main>:<ApprovalDetail key={id} id={id}/>):id.startsWith('rv_')?<ResultDetail id={id}/>:<DraftDetail key={id} id={id}/>
  const page=list.data
  const showHistory=approval&&new URLSearchParams(location.hash.split('?')[1]).get('history')==='pending'
  return <main className="page">
    <header className="page-head"><div><div className="eyebrow"><Icon name={approval?'checkCircle':'doc'}/>{approval?'审批流转':'研报交付'}</div>
      <h1>{approval?'待我确认':'研究成果'}</h1>
      <div className="head-sub">{approval?'处理与本人关联的研究事项。':'查看成果版本、来源和各格式交付状态。'}</div></div>
      <div className="page-actions"><a className="btn" href={approval?'#/drafts':'#/approvals'}>
        <Icon name={approval?'doc':'checkCircle'}/>{approval?'研究成果':'待我确认'}</a></div></header>
    {approval?<DeliveryActions/>:<ResultLinks/>}
    <details open={showHistory}><summary>{approval?'历史审批':'历史草稿'}</summary>
    {approval&&<div className="filterbar"><label className="field-inline"><span>审批状态</span>
      <select value={status} onChange={e=>{setStatus(e.target.value);setBack([]);setCursor('')}}>
        {Object.entries({...states,all:'全部'}).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      {list.isFetching&&<span className="chip outline"><Icon name="activity"/>刷新中…</span>}</div>}
    <section className="card card-table">
      {list.isPending&&<Skeleton rows={6}/>}
      {page?.items.map(row=>'artifact_id' in row
        ?<a className="stage-row" key={row.id} href={'#/approvals/'+row.id}>
          <span className="row-ico amber"><Icon name="checkCircle"/></span>
          <span className="grow">{row.summary.slice(0,66)} · v{row.artifact_version}
            <small>{row.assignee?'指派 '+row.assignee.display_name:'待指派'}　{row.due_at?'截止 '+row.due_at:'未设截止'}</small></span>
          <span className={'badge '+approvalTone(row.status)}><span className="d"/>{states[row.status]}</span></a>
        :<a className="stage-row" key={row.id} href={'#/drafts/'+row.id}>
          <span className="row-ico"><Icon name="doc"/></span>
          <span className="grow">{row.title} · v{row.version}<small>{row.ticker}　{row.as_of}</small></span>
          <span className={'badge '+draftTone(row.approval_status)}><span className="d"/>{states[row.approval_status||'']||'待送审'}</span></a>)}
      {page&&!page.items.length&&<div className="empty"><span className={'empty-ico'+(approval?' amber':'')}><Icon name={approval?'checkCircle':'doc'}/></span>
        <div className="big">{approval?'没有符合条件的审批':'还没有草稿'}</div>
        <p>{approval?'切换审批状态筛选，或等待新的审批请求。':'在研究任务中生成点评草稿后，会出现在这里。'}</p></div>}
      {list.error&&<div className="card-pad"><div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(list.error)}</span></div></div>}
      <div className="list-foot">{back.length>0&&<button className="btn sm subtle" onClick={()=>{setCursor(back.at(-1)!);setBack(back.slice(0,-1))}}>上一页</button>}
        {page?.next_cursor&&<button className="btn sm" onClick={()=>{setBack([...back,cursor]);setCursor(page.next_cursor!)}}>下一页</button>}</div>
    </section></details></main>
}

function ApprovalDetail({id}:{id:string}){
  const q=useQuery({queryKey:['reports','approval',id],queryFn:()=>api<Approval>(root+'/approvals/'+id),refetchInterval:3000})
  return <main className="page"><a className="page-back" href="#/approvals"><Icon name="chevronRight"/>返回审批中心</a>
    <header className="page-head"><div><div className="eyebrow"><Icon name="checkCircle"/>审批详情</div><h1>审批详情</h1>
      <div className="head-sub">核对摘要与门禁结果后作出审批决定。</div></div></header>
    {q.isPending&&<section className="card"><Skeleton rows={6}/></section>}
    {q.data&&<Decision a={q.data}/>}
    {q.error&&<div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(q.error)}</span></div>}
  </main>
}

function DraftDetail({id}:{id:string}){
  const [selected,setSelected]=useState<Claim|null>(null)
  const path=root+'/artifacts/'+id
  const row=useQuery({queryKey:['reports','draft',id],queryFn:()=>api<Draft>(path),refetchInterval:3000})
  const body=useQuery({queryKey:['reports','body',id],queryFn:async()=>{const r=await fetch(path+'/content');if(!r.ok)throw Error('读取正文失败');return r.text()}})
  const versions=useQuery({queryKey:['reports','versions',id],queryFn:()=>api<Page<Draft>>(path+'/versions'),refetchInterval:4000})
  const sources=usePagedList(['reports','sources',id], cursor =>
    api<Page<Source>>(path+'/provenance'+(cursor?'?cursor='+encodeURIComponent(cursor):'')))
  const plan=useQuery({queryKey:['reports','plan',row.data?.plan_id],enabled:!!row.data,queryFn:()=>api<{title:string}>(root+'/plans/'+row.data!.plan_id)})
  const compiledId=row.data?.compiled_artifact_id
  const compiled=useQuery({queryKey:['reports','claims',compiledId],enabled:!!compiledId,queryFn:()=>api<{claims:Claim[]}>(root+'/artifacts/'+compiledId+'/content')})
  const d=row.data,err=row.error||body.error||versions.error||sources.error||compiled.error
  const claims=compiled.data?.claims||[]
  const shownSources=sources.items.filter(s=>!selected||selected.evidence_refs.includes(s.request_id))
  const needsMore=!!selected && selected.evidence_refs.some(ref=>!shownSources.some(s=>s.request_id===ref))
  const {hasNextPage,isFetching,isError,fetchNextPage}=sources
  useEffect(()=>{
    if (needsMore && hasNextPage && !isFetching && !isError) void fetchNextPage()
  },[needsMore,hasNextPage,isFetching,isError,fetchNextPage])
  let nextClaim=0
  function renderLine(line:string,i:number){
    if(line.startsWith('## '))return <h2 key={i}>{line.slice(3)}</h2>
    if(!line)return null
    const parts=[];let rest=line
    while(nextClaim<claims.length){
      const c=claims[nextClaim],shown=String(c.value)+c.unit
      const offset=rest.indexOf(shown)
      if(offset<0)break
      parts.push(rest.slice(0,offset),<button key={c.claim_id} className="report-claim" title="查看该数字的来源" onClick={()=>setSelected(c)}>{shown}</button>)
      rest=rest.slice(offset+shown.length);nextClaim++
    }
    return <p key={i}>{parts}{rest}</p>
  }
  return <main className="page"><a className="page-back" href="#/drafts"><Icon name="chevronRight"/>返回草稿中心</a>
    <header className="page-head"><div><div className="eyebrow"><Icon name="doc"/>研报草稿</div><h1>{plan.data?.title||'草稿详情'}</h1>
      {d&&<div className="head-sub"><span className={'badge '+draftTone(d.approval_status)}><span className="d"/>{states[d.approval_status||'']||'待送审'}</span>
        <span className="chip mono">{d.ticker}</span><span className="chip outline">{d.as_of}</span><span className="chip mono">v{d.version}</span></div>}</div>
      <div className="page-actions"><label className="field-inline"><span>版本</span>
        <select value={id} onChange={e=>location.hash='#/drafts/'+e.target.value}>{versions.data?.items.map(v=><option key={v.id} value={v.id}>v{v.version}</option>)}</select></label></div></header>
    {d&&<div className="filterbar">
      {d.approval_id&&<a className="btn sm" href={'#/approvals/'+d.approval_id}><Icon name="checkCircle"/>查看审批</a>}
      <a className="btn sm subtle" href={'#/plans/'+d.plan_id}><Icon name="play"/>查看原计划</a>
      {d.exportable&&Object.entries(d.final_artifacts).map(([k,ref])=><a className="btn sm subtle" key={k} href={root+'/artifacts/'+ref.artifact_id+'/content?download=1'}><Icon name="download"/>下载 {k.slice(6).toUpperCase()}</a>)}
      {d.exportable&&<a className="btn sm subtle" href={path+'/provenance?download=1'} download><Icon name="download"/>导出引用链</a>}</div>}
    {err&&<div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(err)}</span></div>}
    <article className="card doc-pad draft-doc">{body.isPending?<Skeleton rows={8}/>:body.data?.split('\n').map(renderLine)}</article>
    <section className="card" aria-live="polite">
      <div className="card-head"><div className="card-title"><Icon name="globe"/>{selected?'数值来源 · '+selected.value+selected.unit:'本版数据来源'}</div>
        {selected&&<button className="btn xs subtle" onClick={()=>setSelected(null)}>查看全部来源</button>}</div>
      {selected&&<div className="card-pad" style={{paddingBottom:0}}><p className="tiny">命中事实　{selected.fact_ids.join('、')}</p></div>}
      <div className="card-pad src-list">
        {shownSources.map(s=><details key={s.id} open={selected?true:undefined}>
          <summary>{s.tool} · {s.as_of}</summary><p>{s.snippet}</p><small>{s.request_id}　{s.locator||s.id}</small></details>)}
        {!selected&&<LoadMore list={sources} label="加载更多来源"/>}
        {!shownSources.length&&selected&&(isFetching||hasNextPage)&&<p className="tiny">正在加载该数字的引用来源…</p>}
      </div>
    </section></main>
}
