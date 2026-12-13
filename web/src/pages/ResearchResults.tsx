import {ConstraintChecks, type ConstraintValidation} from './ResearchContract'
import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, errorMessage, type Page } from '../api'
import { LoadMore, usePagedList } from '../components/pagination'
import { Icon } from '../components/icons'
import { Drawer, EmptyState, Skeleton, StatusBadge } from '../components/ui'
import { chartNumber } from '../components/chartNumber'
import type { SourceTarget } from './ResearchPane'

type Purpose = 'internal_research' | 'external_publication' | 'investment_decision'
const purposes: Record<Purpose,string> = {internal_research:'内部研究', external_publication:'对外发布', investment_decision:'投决'}
const formats = {docx:'Word', pdf:'PDF', csv:'CSV ZIP', xlsx:'Excel'}
const labels: Record<string,string> = {passed:'审核通过', pending:'待处理', blocked:'审核受阻', running:'生成中', succeeded:'文件已生成', failed:'生成失败'}
type Format = keyof typeof formats
type Delivery = {id:string; purpose:Purpose; status:string; required_formats:Format[]}
type Result = {constraint_validation?:ConstraintValidation|null;id:string; title:string; logical_id:string; plan_id:string; version:number; review_status:string;
  delivery_records:Delivery[]; preview?:string; evidence_availability?:string;
  body?: {summary:string; sections:{title:string;text:string;claim_keys:string[]}[];
    claims:{key:string;text:string;evidence:string[];calculation?:string|null}[]; tables:{key:string;columns:string[];rows:{values:string[]}[]}[];
    charts:{key:string;title:string;table:string;x:string;y:string}[];
    assumptions?:string[]; limitations?:string[];
    disclosures:{data_cutoff:string|null;applicability_scope:string;research_specific_limits:string[]}} | null;
  change_summary?:string;affected_sections?:string[];parent_version_id?:string|null;
  evidence?:Record<string,{source?:string;version?:string;period?:string;locator?:unknown;missing?:string[];excerpt?:string}>}
type Pending = {tool?:string;arguments?:Record<string,unknown>;expires_at?:string;id:string;kind:string;version:number;purpose:Purpose;plan_id:string;status:string;result_version_id:string;
  result_version:number;title:string;content_hash:string;available_actions:string[];reason?:string;budget_version?:string;requested_increase?:Record<string,string>;continuation_scope?:string;caps?:Record<string,string>;accounts?:Record<string,{limit:string|null;reserve:string;spent:string;held:string}>}
type ExportRow = {id:string;delivery_record_id:string;status:string;format:Format;artifact_id?:string;filename?:string;error?:string;attempt:number}
type Finding = {id?:string;severity:string;location:string;reason?:string;suggestion?:string;evidence?:string[];verification?:string;followup_version_id?:string}
const endpoint = '/api/v1'
const post = (path:string, value?:object, headers?:Record<string,string>) =>
  api(endpoint+path,{method:'POST',body:value ? JSON.stringify(value) : undefined,headers})

export function ResultLinks({planId}:{planId?:string}) {
  const data=usePagedList<Result>(['delivery','list',planId || 'all'], cursor=>{
    const params=new URLSearchParams()
    if (planId) params.set('plan_id',planId)
    if (cursor) params.set('cursor',cursor)
    return api(endpoint+'/results?'+params)
  },4000)
  return <section className="card card-pad">
    <h2 className="card-title"><Icon name="doc"/>{planId?'研究成果':'成果版本'}</h2>
    {data.isPending&&<Skeleton rows={3}/>}
    {data.items.map(row=>{
      const delivered=row.delivery_records.some(item=>item.status==='complete')
      return <a className="stage-row result-row" key={row.id} href={'#/drafts/'+row.id}>
        <span className="grow">{row.title}</span><small>v{row.version}</small>
        <StatusBadge tone={delivered||row.review_status==='passed'?'ok':row.review_status==='blocked'?'bad':'wait'}>
          {delivered?'已交付':labels[row.review_status]||'草稿'}
        </StatusBadge><Icon name="chevronRight"/>
      </a>
    })}
    {data.isSuccess && data.items.length===0 && (planId?<p className="tiny muted">暂无研究成果。</p>:
      <EmptyState icon="doc" title="暂无研究成果" action={<a href="#/plans?new=1" className="btn primary">发起研究</a>}>任务生成的成果版本会在这里汇总。</EmptyState>)}
    <LoadMore list={data} label="加载更多研究成果" />
    {data.error && <p role="alert">{errorMessage(data.error)}</p>}
  </section>
}

function ActionFilters({workspace,kind,onWorkspace,onKind}:{workspace:string;kind:string;onWorkspace:(value:string)=>void;onKind:(value:string)=>void}){
  const workspaces=usePagedList(['delivery','action-workspaces'],cursor=>
    api<Page<{id:string;name:string}>>(endpoint+'/workspaces?limit=100'+(cursor?'&cursor='+encodeURIComponent(cursor):'')))
  return <div className="filterbar">
    <label>工作区 <select value={workspace} onChange={event=>onWorkspace(event.target.value)}>
      <option value="">全部工作区</option>{workspaces.items.map(ws=><option key={ws.id} value={ws.id}>{ws.name}</option>)}
    </select></label>
    <LoadMore list={workspaces} label="加载更多工作区"/>
    <label>事项类别 <select value={kind} onChange={event=>onKind(event.target.value)}>
      <option value="">全部类别</option><option value="extend_budget">预算扩额</option>
      <option value="confirm_delivery">交付确认</option><option value="clarify_purpose">用途澄清</option>
      <option value="resolve_blocker">审核阻断</option><option value="tool_approval">工具调用审批</option></select></label>
    {workspaces.error&&<p role="alert">{errorMessage(workspaces.error)}</p>}
  </div>
}

export function DeliveryActions({resultId,planId,actionId}:{resultId?:string;planId?:string;actionId?:string}) {
  const client=useQueryClient()
  const params=new URLSearchParams()
  const globalList=!resultId&&!planId&&!actionId
  const [workspace,setWorkspace]=useState(''),[kind,setKind]=useState('')
  if(globalList&&workspace)params.set('workspace_id',workspace)
  if(globalList&&kind)params.set('kind',kind)
  if(resultId)params.set('result_version_id',resultId)
  if(planId)params.set('plan_id',planId)
  const data=useQuery({queryKey:['delivery','actions',params.toString()],enabled:!actionId,
    queryFn:()=>api<{items:Pending[]}>(endpoint+'/pending-actions?'+params),refetchInterval:4000})
  const single=useQuery({queryKey:['delivery','action',actionId],enabled:!!actionId,
    queryFn:()=>api<Pending>(endpoint+'/pending-actions/'+actionId),refetchInterval:4000})
  const [busy,setBusy]=useState(''),[error,setError]=useState('')
  const [content,setContent]=useState<Record<string,string>>({})
  const [dimensions,setDimensions]=useState<Record<string,string>>({})
  const [increments,setIncrements]=useState<Record<string,string>>({})
  const [selected,setSelected]=useState<Record<string,Purpose>>({})
  const actions=actionId?(single.data?[single.data]:[]):(data.data?.items||[])
  async function decide(item:Pending,action:string) {
    setBusy(item.id);setError('')
    try {
      await post('/pending-actions/'+item.id+'/responses',{action,expected_version:item.version,
        ...(action==='extend_budget'?{expected_budget_version:item.budget_version,requested_increase:{[dimensions[item.id]||Object.keys(item.caps||{})[0]]:increments[item.id]}}:{}),
        result_version_id:item.result_version_id,content_hash:item.content_hash,
        purpose:action==='set_purpose'?selected[item.id]||'internal_research':item.purpose,content:content[item.id]||null})
      await client.invalidateQueries({queryKey:['delivery']})
    } catch(err) {setError(errorMessage(err))}
    finally {setBusy('')}
  }
  if(!globalList&&!actions.length&&!error&&!data.error&&!single.error)return actionId?<p>正在读取待办…</p>:null
  return <section className="card card-pad actions">
    <h2 className="card-title"><Icon name="checkCircle"/>{globalList?'待处理事项':'待我确认'}</h2>
    {globalList&&<ActionFilters workspace={workspace} kind={kind} onWorkspace={setWorkspace} onKind={setKind}/>}
    {globalList&&!actions.length&&!data.error&&(data.isLoading?<Skeleton rows={3}/>:<EmptyState icon="checkCircle" title="当前筛选下没有待办。"/>)}
    {actions.map(item=><div key={item.id} className="panel-block">
      {item.kind==='tool_approval'?<strong>确认工具调用</strong>:item.kind==='extend_budget'?<strong>确认研究预算增量</strong>:<a href={'#/drafts/'+item.result_version_id}>{item.kind==='confirm_delivery'?'确认本版本用途':item.kind==='clarify_purpose'?'明确交付用途':'处理审核阻断'}</a>}
      <p>{item.title}{item.result_version && ` · v${item.result_version}`}</p>
      <p>{item.status==='pending'?'待处理':item.status==='resolved'?'已处理':'已取消'}{item.purpose && ' · '+purposes[item.purpose]}</p>
      <a className="btn sm" href={'#/plans/'+item.plan_id}>查看关联研究</a>
      {item.kind==='tool_approval'&&<div><p>工具：{item.tool}</p>
        <pre>{JSON.stringify(item.arguments,null,2)}</pre>
        {item.expires_at&&<p>有效期至 {new Date(item.expires_at).toLocaleString()}</p>}</div>}
      {item.kind==='extend_budget'&&<div>
        {item.continuation_scope&&<p>原研究范围 {item.continuation_scope}</p>}
        {Object.entries(item.requested_increase||{}).map(([dimension,delta])=><p key={dimension}>本次调用至少需增加 {dimension} {delta}</p>)}
        {Object.entries(item.accounts||{}).map(([name,a])=><p key={name}>{name} · 已用 {a.spent} / 额度 {a.limit} · 占用 {a.held} · 收尾预留 {a.reserve} · 上限 {item.caps?.[name]||'未配置'}</p>)}
        {item.status==='pending'&&<><label>扩额维度 <select value={dimensions[item.id]||Object.keys(item.caps||{})[0]||''} onChange={e=>setDimensions({...dimensions,[item.id]:e.target.value})}>
          {Object.keys(item.caps||{}).map(key=><option key={key}>{key}</option>)}</select></label>
          <label>继续执行的范围 <input value={content[item.id]||''} onChange={e=>setContent({...content,[item.id]:e.target.value})}/></label>
          <label>增加额度 <input type="number" min="0" step="any" value={increments[item.id]||''} onChange={e=>setIncrements({...increments,[item.id]:e.target.value})}/></label></>}
      </div>}
      {item.reason&&<p>{item.reason==='budget_limit'?'研究预算不足':item.reason==='review_limit'?'自动修正已达上限':item.reason}</p>}
      {item.kind==='clarify_purpose'&&<label>用途 <select value={selected[item.id]||'internal_research'}
        onChange={event=>setSelected({...selected,[item.id]:event.target.value as Purpose})}>
        {Object.entries(purposes).map(([key,text])=><option key={key} value={key}>{text}</option>)}</select></label>}
      {item.kind==='resolve_blocker'&&<label>材料说明或范围调整<textarea value={content[item.id]||''}
        onChange={event=>setContent({...content,[item.id]:event.target.value})}/></label>}
      {item.status==='pending'&&<div className="stage-tools">{item.available_actions.map(action=><button key={action} type="button"
        className={['reject_tool','stop'].includes(action)?'btn danger':'btn'}
        disabled={!!busy||(action==='extend_budget'&&(!content[item.id]?.trim()||!Object.keys(item.caps||{}).length||!(Number(increments[item.id])>0)))||(['provide_material','adjust_scope'].includes(action)&&!content[item.id]?.trim())}
        onClick={()=>void decide(item,action)}>
        {{approve_tool:'批准本次调用',reject_tool:'拒绝本次调用',extend_budget:'本人确认扩额',confirm_delivery:'本人确认',set_purpose:'确认用途',provide_material:'补充材料',continue:'继续修正',adjust_scope:'确认调整范围',stop:'终止研究'}[action]||action}
      </button>)}</div>}
    </div>)}
    {(error||data.error||single.error)&&<p role="alert">{error||errorMessage(data.error||single.error)}</p>}
  </section>
}

export function ResearchCitationButtons({id,onSource}:{id:string;onSource:(target:SourceTarget)=>void}) {
  const query=useQuery({queryKey:['delivery','result',id],queryFn:()=>api<Result>(endpoint+'/result-versions/'+id)})
  const claims=query.data?.body?.claims||[]
  const refs=[...new Set(claims.flatMap(claim=>claim.evidence))].slice(0,6)
  return <>{refs.map((ref,index)=><button className="report-claim" key={ref} type="button"
    onClick={()=>onSource({resultId:id,ref})}>引用 {index+1}</button>)}</>
}

export function ResultPreview({id,onSource}:{id:string;onSource:(target:SourceTarget)=>void}){
  const q=useQuery({queryKey:['delivery','result',id],queryFn:()=>api<Result>(endpoint+'/result-versions/'+id),refetchInterval:4000})
  if(q.error)return <p role="alert">{errorMessage(q.error)}</p>
  const item=q.data
  if(!item)return <p>正在读取成果版本…</p>
  return <section className="panel-block"><h3>{item.title}</h3>
    <p>v{item.version} · {item.preview==='delivered'?'已交付':'草稿预览'} · {labels[item.review_status]}</p>
    {item.change_summary&&<p>{item.change_summary}</p>}
    <ConstraintChecks validation={item.constraint_validation}/>
    {item.body?<><p>{item.body.summary}</p>
      <ResearchCitationButtons id={id} onSource={onSource}/>
      {item.body.claims.filter(claim=>claim.calculation).map(claim=><button className="btn sm" type="button" key={claim.key}
        onClick={()=>onSource({resultId:id,calculation:claim.calculation!})}>查看计算证据 · {claim.key}</button>)}
    </>:<p>当前来源权限限制此版本的读取。</p>}
    <a className="btn sm" href={'#/drafts/'+id}>完整阅读与导出</a>
  </section>
}

export function ResultReview({id,onSource}:{id:string;onSource?:(target:SourceTarget)=>void}) {
  const path=endpoint+'/result-versions/'+id
  const review=useQuery({queryKey:['delivery','review',id],queryFn:()=>api<{
    cycles:number;max_cycles:number;items:{role:string;status:string;cycle:number;checks:unknown[]}[]
  }>(path+'/reviews'),refetchInterval:4000})
  const findings=useQuery({queryKey:['delivery','findings',id],queryFn:()=>api<{items:Finding[]}>(path+'/findings'),refetchInterval:4000})
  const items=findings.data?.items||[]
  const stateLabels:Record<string,string>={blocked:'待修正或复核',followup_passed:'后续版本复核通过',pending:'待复核'}
  return <section className="panel-block review">
    <h3 className="card-title"><Icon name="shield"/>质量审核</h3>
    {(review.isPending||findings.isPending)&&<Skeleton rows={2}/>}
    {(review.error||findings.error)&&<p role="alert">{errorMessage(review.error||findings.error)}</p>}
    {review.data&&<div className="row wrap">自动修正 {review.data.cycles} / {review.data.max_cycles} 轮
      {findings.isSuccess&&<StatusBadge tone={items.some(item=>item.severity==='blocker')?'bad':'idle'}>
        {items.filter(item=>item.severity==='blocker').length} 个阻断项</StatusBadge>}
    </div>}
    {(['blocker','suggestion'] as const).map(severity=>{
      const group=items.filter(item=>item.severity===severity)
      return !!group.length&&<details key={severity} className={severity} open={severity==='blocker'}><summary>{severity==='blocker'?'阻断问题':'改进建议'}（{group.length}）</summary>
        {group.map((item,i)=><article key={item.id||i} className="msec"><strong>{item.location}</strong>
          <p>{item.reason}</p>{item.suggestion&&<p className="suggestion">建议　{item.suggestion}</p>}{item.verification&&<p>{stateLabels[item.verification]||item.verification}</p>}
          {item.followup_version_id&&<a href={'#/drafts/'+item.followup_version_id}>查看复核版本</a>}
          {onSource&&item.evidence?.filter(ref=>ref.startsWith('ev_')||ref.startsWith('prv_')).map(ref=><button className="report-claim"
            key={ref} type="button" onClick={()=>onSource({resultId:id,ref})}>定位证据</button>)}
        </article>)}</details>
    })}
    {review.data&&<details><summary>各项审核记录</summary><ul>{review.data.items.map(item=><li key={item.role+item.cycle}>
      {item.role} · {labels[item.status]||item.status} · 第 {item.cycle} 轮 · {item.checks.length} 项检查</li>)}</ul></details>}
  </section>
}

export function ResultDetail({id}:{id:string}) {
  const client=useQueryClient()
  const path='/result-versions/'+id
  const result=useQuery({queryKey:['delivery','result',id],queryFn:()=>api<Result>(endpoint+path),refetchInterval:3000})
  const versions=useQuery({queryKey:['delivery','versions',result.data?.logical_id],enabled:!!result.data,
    queryFn:()=>api<{items:Result[]}>(endpoint+'/results/'+result.data!.logical_id+'/versions')})
  const jobs=useQuery({queryKey:['delivery','exports',id],queryFn:()=>api<{items:ExportRow[]}>(endpoint+path+'/exports'),refetchInterval:3000})
  const [format,setFormat]=useState<Format>('pdf'),[record,setRecord]=useState(''),[purpose,setPurpose]=useState<Purpose>('internal_research')
  const [busy,setBusy]=useState(false),[message,setMessage]=useState(''),[revision,setRevision]=useState('')
  const [revisionRequest,setRevisionRequest]=useState(()=>crypto.randomUUID())
  const [evidence,setEvidence]=useState<string|null>(null)
  const exportTarget=new URLSearchParams(location.hash.split('?')[1]).get('export')
  useEffect(()=>{
    const job=exportTarget?jobs.data?.items.find(row=>row.id===exportTarget):undefined
    if(!job)return
    setRecord(job.delivery_record_id)
    const tick=requestAnimationFrame(()=>document.querySelector('[data-export-id="'+job.id+'"]')?.scrollIntoView({block:'nearest'}))
    return ()=>cancelAnimationFrame(tick)
  },[exportTarget,jobs.data])
  const item=result.data, body=item?.body
  const active=item?.delivery_records.find(row=>row.id===record)||item?.delivery_records[0]
  const source=evidence?item?.evidence?.[evidence]:null
  async function action(callback:()=>Promise<unknown>) {
    setBusy(true);setMessage('')
    try {await callback();await client.invalidateQueries({queryKey:['delivery']})}
    catch (error) {setMessage(errorMessage(error))}
    finally {setBusy(false)}
  }
  return <main className="page result-page">
    {result.isPending&&<Skeleton rows={6}/>}
    <a className="page-back" href="#/drafts">返回研究成果</a>
    {result.error&&<p role="alert">{errorMessage(result.error)}</p>}
    {item&&<>
      <header className="page-head"><div><h1>{item.title}</h1><p>v{item.version} · {item.preview==='delivered'?'已交付':'草稿预览'} · {labels[item.review_status]}</p></div>
        <a className="btn" href={'#/plans/'+item.plan_id}>查看研究任务</a></header>
      <div className="stage-tools">{versions.data?.items.map(version=><a className="btn sm" key={version.id} href={'#/drafts/'+version.id}>
        v{version.version}{version.id===id?'（当前）':''}</a>)}</div>
      {item.change_summary&&<p>{item.change_summary}{item.affected_sections?.length?' · 影响章节：'+item.affected_sections.join('、'):''}</p>}
      <DeliveryActions resultId={id}/>
      {body?<section className="card card-pad reading">
        <ConstraintChecks validation={item.constraint_validation}/>
        <p>{body.summary}</p>
        {body.sections.map((section,index)=><div key={index}><h2>{section.title}</h2><p style={{whiteSpace:'pre-wrap'}}>{section.text}</p>
          {section.claim_keys.map(key=>body.claims.find(claim=>claim.key===key)).filter(claim=>!!claim)
            .flatMap(claim=>claim!.evidence).map((ref,i)=><button type="button" key={ref+i} className="report-claim" onClick={()=>setEvidence(ref)}>来源 {i+1}</button>)}
        </div>)}
        {body.claims.map(claim=><div key={claim.key}>{claim.text} {claim.evidence.map((ref,index)=><button type="button" key={ref} className="report-claim" onClick={()=>setEvidence(ref)}>引用 {index+1}</button>)}</div>)}
        {body.tables.map(table=><details key={table.key}><summary>{table.key}</summary><div className="tbl-wrap"><table className="stage-table"><thead><tr>{table.columns.map(item=><th key={item}>{item}</th>)}</tr></thead>
          <tbody>{table.rows.map((row,index)=><tr key={index}>{row.values.map((value,i)=><td key={i}>{value}</td>)}</tr>)}</tbody></table></div></details>)}
        {body.charts.map(chart=>{
          const table=body.tables.find(table=>table.key===chart.table)
          if(!table)return null
          const x=table.columns.indexOf(chart.x), y=table.columns.indexOf(chart.y)
          const bars=table.rows.map(row=>({label:row.values[x],display:row.values[y],value:chartNumber(row.values[y])}))
          const scale=bars.reduce((max,bar)=>Math.max(max,Math.abs(bar.value ?? 0)),1)
          return <figure key={chart.key}><figcaption>{chart.title}</figcaption>{bars.map(({label,display,value},index)=><div key={index}>
            <span>{label}　{display}</span> {value===null ? <small>无法绘图</small> :
              <meter min={-scale} max={scale} value={value}>{display}</meter>}</div>)}</figure>
        })}
        <h2>声明与适用范围</h2>
        <p>AI 辅助生成。数据截止：{body.disclosures.data_cutoff||'未明确'}；{body.disclosures.applicability_scope}</p>
        {([['关键假设', body.assumptions], ['研究局限', body.limitations],
          ['本次研究的特定限制', body.disclosures.research_specific_limits]] as const).map(([label, lines]) =>
          lines?.length ? <div key={label}><h3>{label}</h3>
            <ul>{lines.map((line, index) => <li key={index}>{line}</li>)}</ul></div> : null)}
      </section>:<p className="notice amber">当前来源权限限制此版本的复核与读取。</p>}
      {evidence&&body&&<Drawer title="引用证据" subtitle={evidence} onClose={()=>setEvidence(null)}>
        {source?<section className="panel-block evidence">
          <h3>{source.source||'来源未注明'}</h3>
          <p>{source.period||'期间未注明'} · {source.version||'版本未注明'}</p>
          {source.missing?.includes('locator')&&<p className="notice amber" role="status">定位不足，无法复核引用的具体内容。</p>}
          <p>{source.locator?JSON.stringify(source.locator):'位置未注明'}</p>
          {source.excerpt&&<blockquote>{source.excerpt}</blockquote>}
        </section>:<p role="status">此版本未提供可读取的证据详情。</p>}
      </Drawer>}
      <ResultReview id={id} onSource={body?target=>setEvidence(target.ref||null):undefined}/>
      <section className="card card-pad">
        <h2>按用途交付</h2>
        <div className="stage-tools"><label>交付记录 <select value={active?.id||''} onChange={e=>setRecord(e.target.value)}>
          {!active&&<option value="">暂无交付记录</option>}
          {item.delivery_records.map(row=><option value={row.id} key={row.id}>{purposes[row.purpose]} · {row.status==='complete'?'已完成':'未完成'}</option>)}
        </select></label>
        {item.review_status==='passed'&&<><label>格式 <select value={format} onChange={e=>setFormat(e.target.value as Format)}>
          {Object.entries(formats).map(([key,name])=><option key={key} value={key}>{name}</option>)}
        </select></label><button className="btn" type="button" disabled={busy||!active} onClick={()=>active&&void action(()=>post(path+'/exports',{delivery_record_id:active.id,format}))}>生成文件</button></>}</div>
        {active?.required_formats.length ? <p>约定文件：{active.required_formats.map(key=>formats[key]).join('、')}</p>:null}
        {jobs.data?.items.filter(row=>row.delivery_record_id===active?.id || exportTarget===row.id).map(row=><div className="stage-row" key={row.id}
          data-export-id={row.id} aria-current={exportTarget===row.id?'true':undefined}>
          <span className="grow">{formats[row.format]}　{labels[row.status]}{row.status==='failed'&&row.error?' · '+row.error:''}</span>
          {row.artifact_id&&<a className="btn sm" href={endpoint+'/artifacts/'+row.artifact_id+'/content?download=true'} download={row.filename}>下载</a>}
          {row.status==='failed'&&<button className="btn sm" type="button" disabled={busy}
            onClick={()=>void action(()=>post('/exports/'+row.id+'/retry'))}>重试{formats[row.format]}</button>}
        </div>)}
        {item.review_status==='passed'&&<div className="stage-tools"><label>新增用途 <select value={purpose} onChange={e=>setPurpose(e.target.value as Purpose)}>
          {Object.entries(purposes).map(([key,name])=><option key={key} value={key}>{name}</option>)}</select></label>
          <button className="btn" type="button" disabled={busy||item.delivery_records.some(row=>row.purpose===purpose)}
            onClick={()=>void action(()=>post(path+'/deliveries',{purpose,formats:[]}))}>登记用途</button></div>}
      </section>
      {item.preview==='delivered'&&<section className="card card-pad"><h2>提出修订</h2>
        <label className="field">修改要求<textarea value={revision} onChange={event=>setRevision(event.target.value)}/></label>
        <button className="btn" type="button" disabled={busy||!revision.trim()} onClick={()=>void action(async()=>{
          const out=await post(path+'/revisions',{content:revision},{'Idempotency-Key':revisionRequest}) as {plan_id:string}
          setRevision('');setRevisionRequest(crypto.randomUUID());location.hash='#/plans/'+out.plan_id
        })}>发起修订</button>
      </section>}
      {message&&<p role="alert">{message}</p>}
    </>}
  </main>
}
