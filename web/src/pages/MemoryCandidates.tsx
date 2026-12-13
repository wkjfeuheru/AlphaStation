import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, errorMessage } from '../api'

const fieldNames={conditions:'适用条件',situation:'适用情境',action:'采取的行动',outcome:'执行效果'}
type Candidate={kind?:string;key?:string;origin?:string;confidence?:number;operation?:string;reason?:string;fields?:Record<string,string>;previous?:Record<string,string>;id:string;version:number;status:string;content?:string;requires_edit?:boolean;evidence_status?:string;source_event_ids?:string[]}
type GenerationJob={id:string;kind:string;status:string;error?:string;attempts:number;calls:number}
const labels:Record<string,string>={pending:'等待确认',accepted:'等待保存',publishing:'正在保存',published:'已保存到长期记忆',failed:'保存失败',rejected:'未保存',expired:'确认已过期',restricted:'来源已受限',deleted:'已删除',suppressed:'未重复保存'}

export function MemoryCandidates({workspace}:{workspace:string}){
  const [fields,setFields]=useState<Record<string,string>>({})
  const [editing,setEditing]=useState<string|null>(null),[content,setContent]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState<string|null>(null)
  const query=useQuery({queryKey:['memory-candidates',workspace],queryFn:()=>api<{items:Candidate[]}>('/api/v1/workspaces/'+workspace+'/memory-candidates'),refetchInterval:5000})
  const generation=useQuery({queryKey:['memory-generation',workspace],queryFn:()=>api<{enabled:boolean;jobs:GenerationJob[];archives:{session_id:string;pending_events:number;error?:string}[]}>('/api/v1/workspaces/'+workspace+'/memory-generation'),refetchInterval:5000})
  async function retry(job:GenerationJob){
    setBusy(job.id);setError('')
    try{
      await api('/api/v1/memory-generation-jobs/'+job.id+'/retry',{method:'POST',body:JSON.stringify({attempts:job.attempts})})
      await generation.refetch()
    }catch(e){setError(errorMessage(e))}finally{setBusy(null)}
  }
  async function decide(row:Candidate,decision:'accept'|'reject',edited?:string){
    setBusy(row.id);setError('')
    try{
      await api('/api/v1/memory-candidates/'+row.id+'/decision',{method:'POST',body:JSON.stringify({version:row.version,decision,...(edited===undefined?{}:{content:edited,fields})})})
      setEditing(null);await query.refetch()
    }catch(e){setError(errorMessage(e))}finally{setBusy(null)}
  }
  const failures=generation.data?.jobs.filter(j=>j.status==='failed')||[]
  const archives=generation.data?.archives.filter(a=>a.error)||[]
  if(!query.data?.items.length&&!failures.length&&!archives.length&&!error&&!query.error&&!generation.error)return null
  return <details className="panel-block" open={query.data?.items.some(row=>row.status==='pending')}>
    <summary>记忆写入与确认</summary>
    {(error||query.error||generation.error)&&<p role="alert">{error||errorMessage(query.error||generation.error)}</p>}
    {archives.map(a=><p role="alert" key={a.session_id}>会话日志归档待重试，尚有 {a.pending_events} 条事件未归档（{a.error}）</p>)}
    {failures.map(job=><p key={job.id}>记忆提炼未完成：{job.error}。已调用模型 {job.calls} 次。<button className="btn" disabled={busy===job.id} onClick={()=>void retry(job)}>重试未完成部分</button></p>)}
    {query.data?.items.map(row=><article className="msec" key={row.id}>
      <strong>{row.kind==='preference'?'用户偏好 · '+row.key:'研究经验'} · {labels[row.status]||row.status}</strong>
      {typeof row.confidence==='number'&&<p>{row.origin==='intent'?'主动识别':'任务总结'} · 置信度 {Math.round(row.confidence*100)}%</p>}
      {row.reason&&<p>{row.reason}</p>}
      {row.previous&&<div><strong>已有内容</strong><p>{row.previous.text}</p>
        {Object.entries(fieldNames).map(([key,label])=>row.previous?.[key]&&<p key={key}>{label} · {row.previous[key]}</p>)}
        <strong>拟保存内容</strong></div>}
      {Object.entries(fieldNames).map(([key,label])=>row.fields?.[key]&&<p key={key}>{label} · {row.fields[key]}</p>)}
      {row.content&&<><p>{row.content}</p><small>当前工作区 · {row.evidence_status==='unverified'?'待验证':row.evidence_status==='user_provided'?'用户提供':'执行记录观察'} · 来源事件 {row.source_event_ids?.length||0} 条</small></>}
      {!!row.source_event_ids?.length&&<details><summary>来源事件</summary>{row.source_event_ids.map(id=><div key={id}><code>{id}</code></div>)}</details>}
      {row.status==='pending'&&<div>
        {editing===row.id?<form onSubmit={e=>{e.preventDefault();void decide(row,'accept',content)}}>
          <label>拟保存内容<textarea value={content} maxLength={1000} onChange={e=>setContent(e.target.value)}/></label>
          {Object.entries(fieldNames).map(([key,label])=>(row.kind!=='preference'||key==='conditions')&&
            <label key={key}>{label}<textarea maxLength={300} value={fields[key]||''}
              onChange={e=>setFields({...fields,[key]:e.target.value})}/></label>)}
          <button className="btn" disabled={busy===row.id||!content.trim()}>确认保存修改</button>
          <button className="btn" type="button" onClick={()=>setEditing(null)}>取消修改</button>
        </form>:<>
          {!row.requires_edit&&row.operation!=='merge'&&<button className="btn" disabled={busy===row.id} onClick={()=>void decide(row,'accept')}>保存</button>}
          <button className="btn" disabled={busy===row.id} onClick={()=>{setFields(Object.fromEntries(Object.keys(fieldNames).filter(k=>row.kind!=='preference'||k==='conditions').map(k=>[k,row.fields?.[k]||''])));setEditing(row.id);setContent(row.requires_edit?'':row.content||'')}}>{row.operation==='merge'?'编辑合并内容':row.requires_edit?'填写后确认':'修改后保存'}</button>
        </>}
        <button className="btn" disabled={busy===row.id} onClick={()=>void decide(row,'reject')}>不保存</button>
      </div>}
    </article>)}
  </details>
}
