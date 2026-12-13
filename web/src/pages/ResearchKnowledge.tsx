import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, errorMessage, files } from '../api'
import { EvidenceSummary, type Evidence } from './SourcesPanel'

const base='/api/v1'
const post=(path:string,body:object={})=>api(base+path,{method:'POST',body:JSON.stringify(body)})
type Asset={id:string;file_id:string;name:string;sha256:string;status:string}
type Impact={blocked:boolean;snapshot:string;plans:string[];turns:string[];evidence:string[]}
type Cleanup={id:string;status:string;error?:string}
type Memory={id:string;key?:string;revision:number;content:string;value?:{conditions:string};fields?:Record<string,string>}
const memoryFields={situation:'适用情境',conditions:'适用条件',action:'采取的行动',outcome:'执行效果'}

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

export function ResearchMemories({workspace}:{workspace:string}){
  const path=base+'/workspaces/'+workspace
  const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('')
  const [edit,setEdit]=useState<Memory|null>(null),[key,setKey]=useState('response.language')
  const [content,setContent]=useState(''),[fields,setFields]=useState<Record<string,string>>({})
  const [archive,setArchive]=useState(''),[job,setJob]=useState(''),[history,setHistory]=useState(false)
  const prefs=useQuery({queryKey:['preferences',workspace],enabled:open,refetchInterval:open?10000:false,
    queryFn:()=>api<{items:Memory[];keys:string[]}>(path+'/preferences')})
  const experiences=useQuery({queryKey:['experiences',workspace],enabled:open,refetchInterval:open?10000:false,
    queryFn:()=>api<{items:Memory[];vector_status:string}>(path+'/experiences')})
  const archives=useQuery({queryKey:['archived-preferences',workspace],enabled:open,
    queryFn:()=>api<{items:Memory[]}>(base+'/settings/archived-preferences')})
  const legacy=useQuery({queryKey:['legacy-memory',workspace],enabled:history&&open,
    queryFn:()=>api<{content:string}>(path+'/legacy-memory')})
  const publication=useQuery({queryKey:['memory-publication',job],enabled:!!job,
    refetchInterval:q=>['published','failed'].includes(q.state.data?.status||'')?false:3000,
    queryFn:()=>api<{status:string;error?:string}>(base+'/memory-jobs/'+job)})
  function start(row?:Memory){
    setEdit(row||null);setArchive('');setKey(row?.key||'response.language')
    setContent(row?.content||'');setFields(row?.fields||{conditions:row?.value?.conditions||''})
  }
  async function save(){
    setBusy(true);setError('')
    const common={expected_revision:edit?.revision||0,event_id:crypto.randomUUID()}
    try{
      if(edit?.fields){
        const result=await api<{id:string}>(path+'/experiences/'+edit.id,{method:'PUT',
          body:JSON.stringify({...common,...fields,text:content})})
        setJob(result.id)
      }else{
        await api(path+'/preferences/'+encodeURIComponent(key),{method:'PUT',
          body:JSON.stringify({...common,content,conditions:fields.conditions||'',archive_id:archive||null})})
        await prefs.refetch()
      }
      start()
    }catch(e){setError(errorMessage(e))}finally{setBusy(false)}
  }
  async function remove(row:Memory){
    if(!window.confirm('确定删除这条工作区记忆？'))return
    setBusy(true);setError('')
    try{
      await api(row.key?path+'/preferences/'+encodeURIComponent(row.key):base+'/memories/'+row.id,
        {method:'DELETE',headers:{'If-Match':String(row.revision)}})
      start();await Promise.all([prefs.refetch(),experiences.refetch()])
    }catch(e){setError(errorMessage(e))}finally{setBusy(false)}
  }
  const issue=prefs.error||experiences.error||legacy.error||archives.error||publication.error
  return <details className="panel-block" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>长期记忆 · 当前工作区</summary>
    {(error||issue)&&<p role="alert">{error||errorMessage(issue)}</p>}
    {publication.data&&<p role="status">{publication.data.status==='published'?'经验更新已发布':
      publication.data.status==='failed'?'发布失败 · '+publication.data.error:'经验等待发布'}</p>}
    {open&&<>
      <form onSubmit={e=>{e.preventDefault();void save()}}>
        <strong>{edit?.fields?'修改研究经验':edit?'修改工作区偏好':'新增工作区偏好'}</strong>
        {!edit&&!!archives.data?.items.length&&<label>导入本人旧偏好
          <select value={archive} onChange={e=>{setArchive(e.target.value)
            setContent(archives.data?.items.find(r=>r.id===e.target.value)?.content||'')}}>
            <option value="">手动输入</option>
            {archives.data.items.map(r=><option key={r.id} value={r.id}>{r.content}</option>)}
          </select></label>}
        {!edit?.fields&&<label>偏好键<input list="memory-keys" required disabled={!!edit} value={key}
          onChange={e=>setKey(e.target.value)}/><datalist id="memory-keys">
          {prefs.data?.keys.map(k=><option key={k} value={k}/>)}</datalist></label>}
        <label>{edit?.fields?'经验摘要':'默认要求'}<textarea required readOnly={!!archive} maxLength={1500}
          value={content} onChange={e=>setContent(e.target.value)}/></label>
        {Object.entries(memoryFields).map(([name,label])=>(edit?.fields||name==='conditions')&&
          <label key={name}>{label}<textarea maxLength={300} value={fields[name]||''}
            onChange={e=>setFields({...fields,[name]:e.target.value})}/></label>)}
        <button className="btn" disabled={busy||!content.trim()}>确认保存到当前工作区</button>
        {edit&&<button className="btn" type="button" onClick={()=>start()}>取消修改</button>}
      </form>
      {experiences.data?.vector_status==='unavailable'&&<p>向量检索暂不可用</p>}
      {experiences.data?.vector_status==='disabled'&&<p>工作区尚未启用研究经验向量检索</p>}
      {[...(prefs.data?.items||[]),...(experiences.data?.items||[])].map(row=>
        <article className="msec" key={row.id}>
          <strong>{row.key?'用户偏好 · '+row.key:'研究经验'} · v{row.revision}</strong>
          <p>{row.content}</p>
          {row.value?.conditions&&<p>适用条件 · {row.value.conditions}</p>}
          {row.fields&&Object.entries(memoryFields).map(([k,label])=>
            <p key={k}>{label} · {row.fields?.[k]||'未记录'}</p>)}
          <button className="btn" disabled={busy} onClick={()=>start(row)}>修改</button>
          <button className="btn" disabled={busy} onClick={()=>void remove(row)}>删除</button>
        </article>)}
      <button className="btn" onClick={()=>setHistory(!history)}>{history?'收起历史记忆':'查看历史记忆'}</button>
      {history&&legacy.data&&<pre className="code-block">{legacy.data.content||'暂无 Markdown 历史记忆'}</pre>}
    </>}
  </details>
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
