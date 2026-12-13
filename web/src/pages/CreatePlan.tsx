import { FormEvent, useRef, useState } from 'react'
import { api, errorMessage, files, type FileItem, workspaces } from '../api'
import { Icon } from '../components/icons'
import { Modal } from '../components/ui'
import { LoadMore, usePagedList } from '../components/pagination'
import { PromptIdeas } from '../components/PromptIdeas'

export function CreatePlan({initial,skill,fingerprint,threadId,onCreateWorkspace}:{onCreateWorkspace?:()=>void;initial:string;skill?:string|null;fingerprint?:string|null;threadId?:string|null}){
  const ws=usePagedList(['workspaces','active'],cursor=>workspaces.list('active',cursor))
  const home=!!onCreateWorkspace
  const [options,setOptions]=useState(false)
  const editor=useRef<HTMLTextAreaElement>(null)
  const upload=useRef<HTMLInputElement>(null)
  const [workspace,setWorkspace]=useState(initial)
  const [op,setOp]=useState('percent_change'),[rawValues,setRawValues]=useState('')
  const operations:Record<string,string>={percent_change:'变动率（基期、本期）',add:'求和',subtract:'相减',multiply:'乘积',divide:'相除',mean:'算术平均'}
  const [source,setSource]=useState(''),[question,setQuestion]=useState(''),[noCode,setNoCode]=useState(false)
  const [err,setErr]=useState(''),[busy,setBusy]=useState(false)
  const [staged,setStaged]=useState<FileItem[]>([]),[uploading,setUploading]=useState(false)
  const [purpose,setPurpose]=useState(''),[formats,setFormats]=useState<string[]>([])
  const request=useRef({body:'',key:''})
  const workspaceId=workspace||ws.items[0]?.id
  const pure=source==='pure_calculation'
  const hasOptions=!!(source||purpose||noCode||formats.length)
  async function submit(e:FormEvent){
    e.preventDefault()
    if (busy||uploading||(!pure&&!question.trim())) return
    if (!workspaceId) {onCreateWorkspace?.();return}
    if (!ws.items.some(item=>item.id===workspaceId)&&workspaceId!==initial) {
      setErr('请重新选择可用工作区')
      return
    }
    setBusy(true);setErr('')
    const workspace_id=workspaceId
    const payload=pure?{workspace_id,source:'direct',mode_rationale:operations[op],inputs:{direct_mode:'pure_calculation',calculation:{operation:op,values:rawValues.trim().split(/[，,\s]+/)}}}:
      {workspace_id,objective:question, ...(threadId&&initial===workspace_id?{origin_thread_id:threadId}:{}),
        ...(source?{tool_execution:source}:{}),file_refs:staged.map(file=>file.id),
        constraints:{no_code:noCode,...(purpose?{delivery_purpose:purpose}:{}),...(formats.length?{delivery_formats:formats}:{})},
       ...(skill&&fingerprint?{skill_refs:[{name:skill,fingerprint}]}:{})}
    const serialized=JSON.stringify(payload)
    if(request.current.body!==serialized)request.current={body:serialized,key:crypto.randomUUID()}
    try{const p=await api<{id:string}>('/api/v1/plans',{method:'POST',body:serialized,headers:{'Idempotency-Key':request.current.key}});location.hash='/plans/'+p.id}catch(e){setErr(errorMessage(e))}finally{setBusy(false)}
  }
  const constraints=<div className="constraints">
      <label>工具执行方式<select value={source} onChange={e=>setSource(e.target.value)}><option value="">按角色配置</option>
      <option value="direct">Direct calling</option><option value="ptc">允许 PTC 编排</option>{!home&&!skill&&<option value="pure_calculation">纯计算</option>}</select></label>
      {source!=='pure_calculation'&&<>
        <label><input type="checkbox" checked={noCode} onChange={e=>setNoCode(e.target.checked)}/>禁止运行生成代码</label>
        <label>交付用途<select value={purpose} onChange={e=>setPurpose(e.target.value)}><option value="">由研究要求确定</option>
          <option value="internal_research">内部研究</option><option value="external_publication">对外发布</option><option value="investment_decision">投决</option></select></label>
        <fieldset><legend>所需文件</legend>{(['docx','pdf','csv','xlsx'] as const).map(format=><label key={format}>
          <input type="checkbox" checked={formats.includes(format)} onChange={e=>setFormats(items=>e.target.checked?[...items,format]:items.filter(item=>item!==format))}/>
          {format==='docx'?'Word':format.toUpperCase()}</label>)}</fieldset></>}
  </div>
  const workspacePicker=<label className="workspace-picker">
    <Icon name="folder"/>
    <select value={workspaceId||''} aria-label="选择工作区" disabled={uploading||busy||!ws.items.length}
      onChange={e=>{setWorkspace(e.target.value);setStaged([]);setErr('')}}>
      {!ws.items.some(item=>item.id===workspaceId)&&<option value={workspaceId||''}>
        {ws.isPending?'加载中…':workspaceId===initial?initial:workspaceId?'选择工作区':'暂无工作区'}</option>}
      {ws.items.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}
    </select>
    <Icon name="down"/>
  </label>
  const attachments=<>
    <input type="file" multiple hidden ref={upload} aria-label="本次研究附件" disabled={uploading||busy||!workspaceId}
      onChange={async e=>{
      const selected=Array.from(e.currentTarget.files||[]);e.currentTarget.value=''
      if(!workspaceId||!selected.length)return
      const remaining=Math.max(0,32-staged.length)
      setWorkspace(workspaceId);setUploading(true);setErr('')
      try{for(const file of selected.slice(0,remaining)) {
        const saved=await files.upload(workspaceId,file);setStaged(items=>[...items,saved])
      }
      if(selected.length>remaining)setErr('已达到 32 个附件的上限，其余文件未上传。')
      }catch(error){setErr(errorMessage(error))}finally{setUploading(false)}
    }}/>
    <button className="attach" type="button" disabled={uploading||busy||!workspaceId}
      onClick={()=>upload.current?.click()} title="添加研究附件" aria-label="添加研究附件">
      <Icon name="paperclip"/><span>{uploading?'上传中…':'添加附件'}</span>
    </button>
  </>
  return <>
    <form className={home?'launch':'stage-form card plan-form'} onSubmit={submit}>
      {!home&&<><h2>发起研究</h2>{workspacePicker}</>}
      {pure?<><label>运算<select value={op} onChange={e=>setOp(e.target.value)}>{Object.entries(operations).map(([key,text])=><option key={key} value={key}>{text}</option>)}</select></label>
        <label>输入数值<input required value={rawValues} onChange={e=>setRawValues(e.target.value)} placeholder="按运算顺序填写，用空格分隔，如 100 125"/></label></>:
        <label className="objective">{!home&&'研究目标'}
          <textarea ref={editor} aria-label="研究目标" rows={2} value={question} disabled={busy}
            placeholder="输入研究问题，例如：分析宁德时代近三年的盈利能力与竞争优势…"
            onChange={e=>setQuestion(e.target.value)} onKeyDown={e=>{
              if((e.ctrlKey||e.metaKey)&&e.key==='Enter'&&!e.nativeEvent.isComposing)e.currentTarget.form?.requestSubmit()
            }}/>
        </label>}
      {!pure&&staged.map(file=><div className="row" key={file.id}><span className="grow break">{file.name}</span>
        <button type="button" className="btn sm" disabled={busy} onClick={()=>setStaged(rows=>rows.filter(item=>item.id!==file.id))}>移除附件</button></div>)}
      {!home&&<>{!pure&&attachments}<details><summary>研究设置</summary>{constraints}</details></>}
      {skill&&<p className="tiny">研究方法 {skill}</p>}
      {!home&&ws.hasNextPage&&<LoadMore list={ws} label="加载更多工作区"/>}
      {(err||ws.error)&&<div className="notice red" role="alert"><Icon name="alert"/><span>{err||errorMessage(ws.error)}</span></div>}
      <div className="launch-bar">
        {home&&<>{workspacePicker}{attachments}
          <button className="attach" type="button" aria-label="研究设置" title="研究设置" onClick={()=>setOptions(true)}>
            <Icon name="tune"/><span>研究设置</span>{hasOptions&&<i/>}
          </button></>}
        {workspaceId||ws.isPending?<button type="submit" className="btn primary" disabled={busy||uploading||!workspaceId||(!pure&&!question.trim())}
          title="Ctrl + Enter">{busy?'创建中…':uploading?'上传中…':home?'发起研究':'创建任务'}<Icon name="arrowRight"/></button>:
          home?<button type="button" className="btn primary" onClick={onCreateWorkspace}><Icon name="plus"/>新建工作区</button>:
          <a href="#/workspaces">请先创建工作区</a>}
      </div>
    </form>
    {home&&<PromptIdeas onPick={text=>{
      setQuestion(current=>[current.trimEnd(),text].filter(Boolean).join('\n'))
      editor.current?.focus()
    }}/>}
    {options&&<Modal title="研究设置" subtitle="仅对本次研究生效" onClose={()=>setOptions(false)}
      footer={<button className="btn primary" type="button" onClick={()=>setOptions(false)}>完成</button>}>
      <div className="stage-form">{constraints}</div>
    </Modal>}
  </>
}
