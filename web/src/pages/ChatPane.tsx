import { KeyboardEvent, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { skillList } from './Planning'
import { ChatApprovals } from './Reports'
import { ChatMessage, FileItem, HttpError, Thread, api, errorMessage, files, threads, workspaces } from '../api'
import { PromptIdeas } from '../components/PromptIdeas'
import { IconButton, EmptyState, Skeleton, toast } from '../components/ui'
import { Icon } from '../components/icons'
import { LoadMore, usePagedList } from '../components/pagination'
import { researchEvents, useEventChannel } from '../api/researchEvents'
import type { ResearchChoice, SourceTarget } from './ResearchPane'
import { ResearchCitationButtons } from './ResearchResults'

const conversationEvents=['turn.queued','turn.started','turn.completed','turn.failed','turn.cancelled',
  'turn.steer_received','turn.steer_applied','agent.token','budget.warning',...researchEvents] as const

const labels: Record<string, string> = {
  queued: '排队', running: '生成中', succeeded: '完成', failed: '失败', cancelled: '已取消',
}

type SkillOption = { name: string; description: string; version: string; fingerprint: string; user_selectable: boolean }
type SelectedSkill = { name: string; version?: string; fingerprint?: string }

function lastMentionAt(text: string) {
  return Math.max(text.lastIndexOf('@'), text.lastIndexOf('＠'))
}

function activeMention(text: string): string | null {
  const at = lastMentionAt(text)
  if (at < 0) return null
  const token = text.slice(at + 1)
  if (/\s/.test(token)) return null
  return token
}

function skillMatches(item: SkillOption, query: string) {
  if (!item.user_selectable) return false
  if (!query) return true
  const needle = query.toLowerCase()
  return [item.name, item.description, item.version].some((value) => value.toLowerCase().includes(needle))
}

type ChatPaneProps = {
  thread: Thread | null
  archived: boolean
  onOpenSources: (target:SourceTarget) => void
  research?:ResearchChoice[]
  onOpenResearch?:(id:string)=>void
}

export function ChatPane(props: ChatPaneProps) {
  return <ThreadChat key={props.thread?.id ?? 'empty'} {...props} />
}

function ThreadChat({ thread, archived, onOpenSources, research=[], onOpenResearch }: ChatPaneProps) {
  const client = useQueryClient()
  const available = useQuery({queryKey:['selectable-skills'],queryFn:()=>skillList(true)})
  const params = new URLSearchParams((location.hash.split('?')[1] || ''))
  const [selectedSkill, setSelectedSkill] = useState<SelectedSkill | null>(() => {
    const name = params.get('skill')
    return name ? { name } : null
  })
  const skill = selectedSkill?.name || ''
  const chip = selectedSkill?.fingerprint !== undefined ? selectedSkill : null
  const [draft, setDraft] = useState('')
  const [picked, setPicked] = useState<FileItem[]>([])
  const [mentionClosed, setMentionClosed] = useState(false)
  const [mentionIndex, setMentionIndex] = useState(0)
  const [pending, setPending] = useState('')
  const [stream, setStream] = useState({id:'', text:''})
  const [notice, setNotice] = useState('')
  const [supplementTarget,setSupplementTarget]=useState('')
  const followTail=useRef(true)
  const editor=useRef<HTMLTextAreaElement>(null)
  const upload=useRef<HTMLInputElement>(null)
  const [uploading,setUploading]=useState(false)
  const [showLatest,setShowLatest]=useState(false)
  const terminal = useRef(new Set<string>())
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const retryIdentity = useRef({fingerprint:'', key:''})
  const running = useQuery({
    queryKey: ['active-turns', thread?.id, 'running'],
    enabled: Boolean(thread),
    queryFn: () => threads.activeTurn(thread!.id,'running'),
  })
  const queued = useQuery({
    queryKey: ['active-turns', thread?.id, 'queued'],
    enabled: Boolean(thread),
    queryFn: () => threads.activeTurn(thread!.id,'queued'),
  })
  const scroll = useRef<HTMLDivElement>(null)
  const handler = useRef<(event: string, data: Record<string, unknown>) => void>(() => undefined)
  const messages = usePagedList(
    ['messages', thread?.id ?? 'none'],
    (cursor) => thread ? threads.messages(thread.id, cursor) : Promise.resolve({ items: [], next_cursor: null }),
  )
  const workspaceFiles = useQuery({
    queryKey: ['chat-files', thread?.workspace_id],
    enabled: Boolean(thread?.workspace_id),
    queryFn: () => workspaces.files(thread!.workspace_id),
  })
  useEffect(() => {
    const name = params.get('skill')
    const fingerprint = params.get('fingerprint')
    if (!name || !fingerprint || !available.data) return
    const found = available.data.items.find((item) => item.name === name && item.user_selectable)
    if (found) {
      setSelectedSkill({ name: found.name, version: found.version, fingerprint })
    }
  }, [available.data, thread?.id])
  function refreshTurns() {
    if (refreshTimer.current !== null) return
    refreshTimer.current = setTimeout(()=>{
      refreshTimer.current = null
      void client.invalidateQueries({queryKey:['active-turns',thread?.id]})
      void client.invalidateQueries({queryKey:['messages',thread?.id]})
    },60)
  }
  handler.current = (event, data) => {
    const turnId = String(data.turn_id || '')
    if (event === 'agent.token' && terminal.current.has(turnId)) return
    if (event === 'agent.token') {
      setStream(previous => ({id:turnId,text:(previous.id === turnId ? previous.text : '') + String(data.delta || '')}))
      return
    }
    if (event.startsWith('turn.')) refreshTurns()
    if (event === 'budget.warning') setNotice('本轮费用已达到告警线，仍在继续。')
    if (event === 'turn.completed' || event === 'turn.failed' || event === 'turn.cancelled') {
      terminal.current.add(turnId)
      setStream(previous=>previous.id===turnId ? {id:'',text:''} : previous)
    }
  }
  const streamPath=thread?'/api/v1/threads/'+thread.id:null
  useEventChannel(streamPath?streamPath+'/events':null,streamPath?streamPath+'/snapshot':null,conversationEvents,
    {onReconnect:()=>{refreshTurns();void client.invalidateQueries({queryKey:['thread-research',thread?.id]})},
      onFrame:(name,payload)=>{
        if(typeof payload.plan_id==='string'){
          void client.invalidateQueries({queryKey:['thread-research',thread?.id]})
          for(const prefix of ['plan','supplements','instances'])void client.invalidateQueries({queryKey:[prefix,payload.plan_id]})
          if(/^(result|review|delivery|export)\./.test(name))void client.invalidateQueries({queryKey:['delivery']})
        } else handler.current(name,payload)
      }})
  useEffect(()=>()=>{if(refreshTimer.current!==null)clearTimeout(refreshTimer.current)},[])
  useEffect(() => {
    if(followTail.current && scroll.current)scroll.current.scrollTo({ top: scroll.current.scrollHeight })
  }, [messages.items, stream.text])
  const rows = [...(messages.items ?? [])].reverse()
  const activeTurn = running.data?.items[0]?.id || stream.id
  const attachable=research.filter(item=>item.can_supplement)
  const activePlan=attachable.length===1?attachable[0]:attachable.find(item=>item.id===supplementTarget)
  const live = activeTurn === stream.id ? stream.text : ''
  const busy = !!activeTurn || !!queued.data?.items.length
  const activePhase = activeTurn ? 'running' : busy ? 'queued' : ''
  const mentionQuery = activeMention(draft)
  const mentioning = mentionQuery !== null && !mentionClosed
  const mentionChoices = useMemo(() => {
    const items = (available.data?.items || []) as SkillOption[]
    return items.filter((item) => skillMatches(item, mentionQuery || '')).slice(0, 8)
  }, [available.data, mentionQuery])
  useEffect(() => { setMentionIndex(0) }, [mentionQuery, mentioning])
  useEffect(()=>{
    if(mentioning)document.getElementById('skill-option-'+mentionChoices[mentionIndex]?.name)?.scrollIntoView?.({block:'nearest'})
  },[mentioning,mentionIndex,mentionChoices])
  function chooseSkill(item: SkillOption) {
    setSelectedSkill({ name: item.name, version: item.version, fingerprint: item.fingerprint })
    const at = lastMentionAt(draft)
    setDraft(at >= 0 ? draft.slice(0, at).trimEnd() : draft)
    setMentionClosed(false)
    setMentionIndex(0)
    editor.current?.focus()
  }
  async function send(steering:'turn'|'plan'|false=false) {
    if (!thread || !draft.trim() || uploading || pending || archived || (steering==='turn'&&!activeTurn) || (steering==='plan'&&!activePlan)) return
    const content = draft
    const fingerprint = JSON.stringify([steering==='plan'?activePlan?.id:steering?activeTurn:null,content,skill,chip ? [chip] : [],picked.map(file=>file.id)])
    if (retryIdentity.current.fingerprint!==fingerprint) retryIdentity.current={fingerprint,key:crypto.randomUUID()}
    const key = retryIdentity.current.key
    setMentionClosed(false)
    setPending('发送中')
    setNotice('')
    try {
      const selected = chip || (available.data?.items as SkillOption[] | undefined)?.find((item) => item.name === skill)
      const refs = selected ? [{ name: selected.name, fingerprint: selected.fingerprint! }] : []
      if (steering==='plan'&&activePlan) {
        await api('/api/v1/threads/'+thread.id+'/steer',{method:'POST',headers:{'Idempotency-Key':key},
          body:JSON.stringify({plan_id:activePlan.id,content,client_msg_id:key,file_refs:picked.map(file=>file.id)})})
        void client.invalidateQueries({queryKey:['supplements',activePlan.id]})
        onOpenResearch?.(activePlan.id)
        setNotice('补充已收到，等待研究应用')
      } else if (steering==='turn') await threads.steer(thread.id,activeTurn,content,key)
      else await threads.send(thread.id, content, key, refs, picked.map((file) => file.id))
      retryIdentity.current = {fingerprint:'',key:''}
      setDraft('')
      setSelectedSkill(null)
      setPicked([])
      setPending('')
      refreshTurns()
    } catch (error) {
      setPending('')
      setNotice(steering && error instanceof HttpError && error.error.code==='turn_not_running' ? '当前回答已结束，可将输入作为新消息发送。' : errorMessage(error))
      refreshTurns()
    }
  }
  async function cancel(id:string) {
    if (!thread) return
    try {
      await threads.cancel(thread.id, id)
      refreshTurns()
    } catch (error) {
      setNotice(errorMessage(error))
    }
  }
  if (!thread) return <EmptyState title="还没有会话" icon="message">
    {archived?'该工作区已归档。':'点击「新会话」开始提问，也可以直接发起研究。'}
  </EmptyState>
  return <>
    <div className="chat-scroll" id="chat-scroll" ref={scroll} onScroll={event=>{
      const node=event.currentTarget;followTail.current=node.scrollHeight-node.scrollTop-node.clientHeight<96;setShowLatest(!followTail.current)
    }}>
      <div className="conversation">
        <ChatApprovals thread={thread.id}/>
        {messages.isPending&&<Skeleton rows={4}/>}
        {messages.isSuccess&&!rows.length&&!busy&&!archived&&<EmptyState title="从一个研究问题开始" icon="ai"
          action={<PromptIdeas onPick={text=>{setDraft(prev=>[prev,text].filter(Boolean).join('\n'));editor.current?.focus()}}/>}>
          直接提问，或选择下方模板补充研究对象。
        </EmptyState>}
        {messages.isError ? <p role="alert">{errorMessage(messages.error)}</p> : null}
        {messages.hasNextPage ? <LoadMore list={messages} label="加载更早的消息" /> : null}
        {rows.map((item) => <Message key={item.id + item.role} item={item} onOpenSources={onOpenSources} onCancel={cancel}
          research={item.turn_id?research.filter(plan=>plan.origin_turn_id===item.turn_id):[]} onOpenResearch={onOpenResearch}/>)}
        {live ? <article className="msg-assistant">
          <div className="msg-author"><span className="author-mark"><Icon name="ai" /></span><strong>投研助手</strong><span className="time">生成中</span></div>
          <p className="answer streaming">{live}</p>
        </article> : null}
      </div>
    </div>
    <div className="chat-composer">
      {showLatest&&<button className="btn sm latest" type="button" onClick={()=>{
        followTail.current=true
        if(scroll.current)scroll.current.scrollTop=scroll.current.scrollHeight
      }}><Icon name="down"/>回到最新</button>}
      <div className="composer-shell">
      <div role="status" className="send-state">{uploading?'正在上传附件…':pending||labels[activePhase]} {notice}</div>
      {chip ? <div className="skill-chips"><span className="skill-chip">{chip.name}@{chip.version || 'pinned'}<button type="button" aria-label="移除技能" onClick={() => setSelectedSkill(null)}>×</button></span></div> : null}
      {picked.length ? <div className="skill-chips">{picked.map((file) => <span key={file.id} className="skill-chip">{file.name}<button type="button" aria-label="移除附件" onClick={() => setPicked((rows) => rows.filter((row) => row.id !== file.id))}>×</button></span>)}</div> : null}
      {available.isError ? <div className="notice red" role="alert"><Icon name="alert" /><span>{errorMessage(available.error)}</span></div> : null}
      <textarea ref={editor} rows={2} value={draft} aria-label="输入研究问题" placeholder={archived ? '归档工作区不能发送' : '输入研究问题，用 @ 选择技能'}
        disabled={archived || !!pending} aria-expanded={mentioning} aria-controls="skill-mention-list"
        aria-activedescendant={mentioning && mentionChoices[mentionIndex] ? 'skill-option-' + mentionChoices[mentionIndex].name : undefined}
        onChange={(event) => {
          const value = event.target.value
          const previous = mentionQuery
          setDraft(value)
          const next = activeMention(value)
          if (next === null || next !== previous) setMentionClosed(false)
        }}
        onKeyDown={(event: KeyboardEvent<HTMLTextAreaElement>) => {
          if (event.nativeEvent.isComposing) return
          if (mentioning) {
            if (event.key === 'ArrowDown') {
              event.preventDefault()
              setMentionIndex((index) => Math.min(index + 1, Math.max(mentionChoices.length - 1, 0)))
              return
            }
            if (event.key === 'ArrowUp') {
              event.preventDefault()
              setMentionIndex((index) => Math.max(index - 1, 0))
              return
            }
            if (event.key === 'Enter' || event.key === 'Tab') {
              const choice = mentionChoices[mentionIndex]
              if (choice) { event.preventDefault(); chooseSkill(choice) }
              else if (event.key === 'Enter' && !event.shiftKey) event.preventDefault()
              return
            }
            if (event.key === 'Escape') { event.preventDefault(); setMentionClosed(true); return }
          }
          if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); void send() }
        }} />
      {mentioning ? <div className="mention-list" id="skill-mention-list" role="listbox">{
        mentionChoices.length
          ? mentionChoices.map((item, index) =>
            <button key={item.name} id={'skill-option-' + item.name} type="button" role="option"
              aria-selected={index === mentionIndex} onMouseEnter={() => setMentionIndex(index)}
              onClick={() => chooseSkill(item)}>{item.name}@{item.version} · {item.description}</button>)
          : <div className="mention-empty">没有匹配的技能</div>
      }</div> : null}
      <div className="composer-bar">
        <select aria-label="本回合技能" value={skill} disabled={!!pending||archived} onChange={(event) => {
          const name = event.target.value
          const found = (available.data?.items as SkillOption[] | undefined)?.find((item) => item.name === name)
          setSelectedSkill(found ? { name: found.name, version: found.version, fingerprint: found.fingerprint } : name ? { name } : null)
        }}><option value="">选择技能</option>{available.data?.items.map(s=><option key={s.name} value={s.name}>{s.description}</option>)}</select>
        <select aria-label="绑定工作区文件" disabled={!!pending||archived} value="" onChange={(event) => {
          const item = workspaceFiles.data?.items.find((file) => file.id === event.target.value)
          if (item && !picked.some((file) => file.id === item.id)) setPicked([...picked, item])
        }}><option value="">工作区文件</option>
          {!workspaceFiles.isPending && !workspaceFiles.data?.items.length ? <option value="__empty" disabled>暂无已入库文件</option> : null}
          {workspaceFiles.data?.items.map((file) => <option key={file.id} value={file.id}>{file.path}</option>)}</select>
        <IconButton icon="paperclip" label="上传附件" disabled={archived||!!pending||uploading} onClick={()=>upload.current?.click()}/>
        <input ref={upload} type="file" hidden disabled={archived || !!pending} onChange={async (event) => {
          const file = event.target.files?.[0]
          event.currentTarget.value = ''
          if (!file || !thread) return
          setUploading(true);setNotice('')
          try {
            const uploaded = await files.upload(thread.workspace_id, file)
            setPicked((rows) => rows.some((item) => item.id === uploaded.id) ? rows : [...rows, uploaded])
            client.invalidateQueries({ queryKey: ['chat-files', thread.workspace_id] })
            client.invalidateQueries({ queryKey: ['files', thread.workspace_id] })
          } catch (error) { setNotice(errorMessage(error)) }
          finally {setUploading(false)}
        }}/>
        <span className="grow"/>
        {attachable.length>1&&<select aria-label="补充到哪个研究" value={supplementTarget}
          onChange={event=>setSupplementTarget(event.target.value)}><option value="">选择要补充的研究</option>
          {attachable.map(item=><option key={item.id} value={item.id}>{item.title}</option>)}</select>}
        {attachable.length>0&&<button type="button" className="btn" disabled={!activePlan||uploading||!!pending||archived||!draft.trim()||!!skill}
          title={activePlan?.title||'选择要补充的研究'} onClick={()=>void send('plan')}>补充到研究</button>}
        {!!activeTurn && !attachable.length && <button type="button" className="btn" disabled={uploading||!!pending||archived||!draft.trim()||!!skill||!!picked.length} title="向当前回答补充文字要求"
          onClick={()=>void send('turn')}>补充到当前回答</button>}
        <button type="button" className={busy?'btn primary':'send-btn'} aria-label={busy?'排队发送':'发送'} disabled={archived || uploading || !!pending || !draft.trim()} onClick={() => void send()}>
          <Icon name="up" />{busy?'排队发送':''}</button>
      </div>
    </div></div>
  </>
}

function draftLinks(text:string) {
  const links = [...new Set(text.match(/#\/automations\/au_[a-f0-9]{32}(?![a-f0-9])/gi) || [])]
  return links.map(href=><a key={href} className="btn sm" href={href}>核对并启用定时任务</a>)
}
function Message({ item, onOpenSources, onCancel,research,onOpenResearch }: {
  item:ChatMessage;onOpenSources:(target:SourceTarget)=>void;onCancel:(id:string)=>Promise<void>;
  research:ResearchChoice[];onOpenResearch?:(id:string)=>void}) {
  if (item.role === 'user') return <article className="msg-user">
    <div className="meta">{item.created_at?.replace('T', ' ').slice(0, 16)} · {labels[item.status || ''] || item.status}</div>
    <div className="bubble-user"><p>{item.content}</p>
      {item.attachments?.length ? <p className="tiny">{item.attachments.map((file) => file.name || file.file_id).join('、')} · {item.attachments.map((file) => file.sha256?.slice(0, 12)).join(' ')}</p> : null}
    </div>
    {item.steers?.map(s=><div className="chat-steer" key={s.steer_id}>{s.status==='applied'?'补充已应用':'补充已接收'} · {s.content}</div>)}
    {item.turn_id && (item.status==='queued'||item.status==='running') && <button type="button" className="btn xs" onClick={()=>void onCancel(item.turn_id!)}>{item.status==='queued'?'取消排队':'取消回答'}</button>}
  </article>
  if (item.role === 'tool') return <div className="tool-output">
    <details><summary><Icon name="terminal"/> 工具返回</summary><pre>{item.content}</pre></details>
    {draftLinks(item.content)}</div>
  const failed = item.data_status === 'failed' || item.status === 'failed'
  return <article className="msg-assistant">
    <div className="msg-author"><span className="author-mark"><Icon name="ai" /></span><strong>投研助手</strong>
      <span className="time">{labels[item.status || ''] || ''}</span>
      <span className="grow"/>
      <IconButton label="复制回答" icon="copy" onClick={async()=>{
        try {await navigator.clipboard.writeText(item.content);toast('回答已复制')}
        catch {toast('无法访问剪贴板，请手动复制','error')}
      }}/>
      {item.turn_id ? <button type="button" className="text-btn" aria-label="查看来源"  onClick={() => onOpenSources({turnId:item.turn_id!})}><Icon name="book" />来源</button> : null}
    </div>
    {failed ? <div className="notice amber"><Icon name="info" /><div>本次没有成功完成取数。下面的文字不能当作已验证数据。</div></div> : null}
    <p className="answer">{item.content}</p>
    {research.map(plan=><div className="chat-plan" key={plan.id}><button className="text-btn" type="button"
      onClick={()=>onOpenResearch?.(plan.id)}><Icon name="activity"/>查看研究 · {plan.title}<Icon name="arrowRight"/></button>
      {plan.result_version_id&&<ResearchCitationButtons id={plan.result_version_id} onSource={onOpenSources}/>}</div>)}
    {draftLinks(item.content)}
    {(item.calculation_receipts ?? (item.calculation_receipt ? [item.calculation_receipt] : [])).map((receipt, index, all) =>
      <a key={receipt.artifact_id} href={`/api/v1/artifacts/${encodeURIComponent(receipt.artifact_id)}/content`}
        target="_blank" rel="noreferrer">查看计算回执{all.length > 1 ? ` ${index + 1}` : ''} · v{receipt.version}</a>)}
    {item.citations?.length ? <div className="citations"><div className="msec-title">数据来源 · {item.citations.length}</div>
      {item.citations.map((cite,i) => <button key={(cite.provenance_id||'')+i} type="button" className="citation"
        onClick={() => onOpenSources({turnId:item.turn_id||undefined,ref:cite.provenance_id})}>
        <span className="ref-index">{i+1}</span><span className="grow">{[cite.source,cite.tool,cite.as_of||'时点未注明',cite.pit_quality].filter(Boolean).join(' · ')}</span>
        <Icon name="chevronRight"/>
      </button>)}
    </div> : null}
  </article>
}
