import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, errorMessage, files } from '../api'
import { EvidenceSummary, type Evidence } from './SourcesPanel'

const base='/api/v1'
const post=(path:string,body:object={})=>api(base+path,{method:'POST',body:JSON.stringify(body)})
type Asset={id:string;file_id:string;name:string;sha256:string;status:string}
type Impact={blocked:boolean;snapshot:string;plans:string[];turns:string[];evidence:string[]}
type Cleanup={id:string;status:string;error?:string}
type Memory={id:string;kind:string;revision:number;content:string}

export function KnowledgePanel({workspace}:{workspace:string}){
  const cache=useQueryClient(), [archived,setArchived]=useState(false),[error,setError]=useState('')
  const [pending,setPending]=useState<{asset:Asset;impact:Impact}|null>(null)
  const [jobId,setJobId]=useState('')
  const list=useQuery({queryKey:['knowledge',workspace,archived],
     queryFn:()=>api<{items:Asset[]}>(base+'/workspaces/'+workspace+'/knowledge-assets?include_archived='+archived)})
  const job=useQuery({queryKey:['knowledge-cleanup',jobId],enabled:!!jobId,
     queryFn:()=>api<Cleanup>(base+'/deletion-jobs/'+jobId),refetchInterval:2000})
  async function act(action:()=>Promise<unknown>){
    setError('')
    try{await action();await cache.invalidateQueries({queryKey:['knowledge',workspace]})}
    catch(e){setError(errorMessage(e))}
  }
  return <section className="panel-block" aria-label="工作区知识库">
    <label><input type="checkbox" checked={archived} onChange={e=>setArchived(e.target.checked)}/>显示已归档</label>
    {(error||list.error||job.error)&&<p role="alert">{error||errorMessage(list.error||job.error)}</p>}
    {list.data?.items.length===0&&<p>暂无知识资产</p>}
    {list.data?.items.map(asset=><article className="msec" key={asset.id}>
      <strong>{asset.name}</strong><p>{asset.status==='archived'?'已归档':'可检索'}</p>
      <a className="btn" href={files.contentUrl(asset.file_id)}>下载</a>
      {asset.status==='active'?<button className="btn" onClick={()=>act(()=>post('/knowledge-assets/'+asset.id+'/archive'))}>归档</button>:
        <button className="btn" onClick={()=>act(async()=>setPending({asset,impact:await api<Impact>(base+'/knowledge-assets/'+asset.id+'/deletion-impact')}))}>查看删除影响</button>}
    </article>)}
    {pending&&<div className="notice amber"><div><p>{pending.asset.name} · {pending.impact.blocked?'仍有依赖，无法删除':'当前未发现依赖'}</p>
      <p>研究 {pending.impact.plans.length} · 对话 {pending.impact.turns.length} · 证据 {pending.impact.evidence.length}</p>
      <button className="btn" onClick={()=>setPending(null)}>关闭</button>
      {!pending.impact.blocked&&<button className="btn danger" onClick={()=>act(async()=>{
        const item=await api<Cleanup>(base+'/knowledge-assets/'+pending.asset.id+'/deletion-jobs',
            {method:'POST',body:JSON.stringify({snapshot:pending.impact.snapshot,confirmed:true})})
        setJobId(item.id);setPending(null)
      })}>确认清理上传副本</button>}
    </div></div>}
    {job.data&&<p role="status">{job.data.status==='succeeded'?'清理完成':'清理未完成'}{job.data.error&&' · '+job.data.error}</p>}
  </section>
}

export function ResearchMemories({workspace}:{workspace?:string}){
  const [edit,setEdit]=useState<string|null>(null),[content,setContent]=useState(''),[notice,setNotice]=useState(''),[history,setHistory]=useState(false)
  const [jobId,setJobId]=useState(''),[error,setError]=useState('')
  const list=useQuery({queryKey:['memories',workspace],queryFn:()=>api<{items:Memory[];vector_status:string}>(base+'/memories'+(workspace?'?workspace_id='+workspace:''))})
  const legacy=useQuery({queryKey:['legacy-memory',workspace],enabled:history&&!!workspace,
    queryFn:()=>api<{content:string}>(base+'/workspaces/'+workspace+'/legacy-memory')})
  useQuery({queryKey:['memory-publication',jobId],enabled:!!jobId,refetchInterval:2000,queryFn:async()=>{
    const state=await api<{status:string;error?:string}>(base+'/memory-jobs/'+jobId)
    if(state.status==='published'){setJobId('');setNotice('纠正已发布');await list.refetch()}
    if(state.status==='failed'){setJobId('');setError('记忆未保存'+(state.error?' · '+state.error:''))}
    return state
  }})
  async function correct(item:Memory){
    setError('');setNotice('')
    try{
      const result=await api<{id:string;status:string}>(base+'/memories/'+item.id+'/corrections',{
        method:'POST',body:JSON.stringify({content,expected_revision:item.revision,event_id:crypto.randomUUID()})})
      setEdit(null)
      if(result.status==='published'){setNotice('纠正已发布');await list.refetch()}
      else {setJobId(result.id);setNotice('纠正等待发布')}
    }catch(e){setError(errorMessage(e))}
  }
  return <section className="panel-block" aria-label="研究记忆">
    {(error||list.error||legacy.error)&&<p role="alert">{error||errorMessage(list.error||legacy.error)}</p>}
    {notice&&<p role="status">{notice}</p>}
    {list.data?.vector_status==="unavailable"&&<p role="status">工作区向量记忆暂不可用</p>}
    {list.data?.items.length===0&&list.data.vector_status!=="unavailable"&&<p>暂无当前记忆</p>}
    {list.data?.items.map(item=><article className="msec" key={item.id}>
      <strong>{item.kind==='preference'?'个人偏好':'工作区经验'} · v{item.revision}</strong><p>{item.content}</p>
      {edit===item.id?<form onSubmit={e=>{e.preventDefault();void correct(item)}}><label>纠正内容<textarea value={content} maxLength={1500} onChange={e=>setContent(e.target.value)}/></label><button className="btn" disabled={!content.trim()}>保存纠正</button></form>:
        <button className="btn" onClick={()=>{setEdit(item.id);setContent(item.content)}}>纠正记忆</button>}
    </article>)}
    {workspace&&<button className="btn" type="button" onClick={()=>setHistory(!history)}>{history?'收起历史记忆':'查看历史记忆'}</button>}
    {history&&legacy.data&&<pre className="code-block">{legacy.data.content||'暂无 Markdown 历史记忆'}</pre>}
  </section>
}

export function ResearchAttachments({planId,workspaceId,editable=true}:{planId:string;workspaceId?:string;editable?:boolean}){
  const [parsed,setParsed]=useState<{status:string;items:Evidence[]}|null>(null)
  const [err,setErr]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false)
  const cache=useQueryClient()
  const query=useQuery({queryKey:['plan-files',planId],queryFn:()=>api<{can_edit:boolean;items:{id:string;file_id:string;name:string;sha256:string;status:string}[]}>(base+'/plans/'+planId+'/files')})
  async function change(action:()=>Promise<unknown>,message:string){
    setBusy(true);setErr('');setNotice('')
    try{await action();await query.refetch();setNotice(message);if(workspaceId)void cache.invalidateQueries({queryKey:['knowledge',workspaceId]})}
    catch(e){setErr(errorMessage(e))}finally{setBusy(false)}
  }
  async function parse(file:string){
    setErr('');setParsed(null)
    try{setParsed(await api(base+'/plans/'+planId+'/files/'+file+'/parse',{method:'POST'}))}
    catch(e){setErr(errorMessage(e))}
  }
  return <section aria-label="本次研究附件">{(err||query.error)&&<p role="alert">{err||errorMessage(query.error)}</p>}
    {notice&&<p role="status">{notice}</p>}
    {workspaceId&&editable&&query.data?.can_edit&&<label>上传并关联本次研究<input type="file" disabled={busy} onChange={event=>{
      const file=event.currentTarget.files?.[0];event.currentTarget.value=''
      if(file)void change(()=>files.upload(workspaceId,file,undefined,planId),'已关联本次研究')
    }}/></label>}
    {query.data?.items.length===0&&<p>暂无本次研究附件</p>}
    {query.data?.items.map(item=><div key={item.id} className="msec"><p>{item.name} · {item.status==='detached'?'已解除关联':'已绑定'}</p>
      {item.status==='active'&&editable&&<button className="btn" type="button" onClick={()=>parse(item.file_id)}>定位与解析</button>}
      {item.status==='active'&&editable&&query.data?.can_edit&&<button className="btn sm" type="button" disabled={busy}
        onClick={()=>void change(()=>api(base+'/plans/'+planId+'/file-bindings/'+item.id,{method:'DELETE'}),'已解除研究关联，原件与证据保留')}>解除研究关联</button>}
      {workspaceId&&editable&&item.status==='active'&&<button className="btn sm" type="button" disabled={busy}
        onClick={()=>void change(()=>post('/workspaces/'+workspaceId+'/knowledge-assets',{file_id:item.file_id,sha256:item.sha256}),'已保存到工作区知识库')}>保存到工作区知识库</button>}</div>)}
    {parsed&&<><p role="status">{parsed.status==='ready'?'解析可用':'部分内容待核验'}</p>
      {parsed.items.map(item=><EvidenceSummary key={item.id} item={item}/>)}</>}
  </section>
}
