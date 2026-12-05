import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Icon } from '../components/icons'
import { api, FileItem, Workspace, errorMessage, files, threads, workspaces } from '../api'
import { LocalFolderField } from '../components/LocalFolderField'
import type { PickedFolder } from '../api/localFolder'
import { useFolderImports } from '../components/FolderImportStatus'
import { Drawer, Modal, Skeleton, toast } from '../components/ui'
import { LoadMore, usePagedList } from '../components/pagination'
import { ChatPane } from './ChatPane'
import { ResearchPane, useThreadResearch, type PaneTab, type SourceTarget } from './ResearchPane'
import { DeleteWorkspaceDialog } from './WorkspacesPage'

function formatSize(bytes: number | null) {
  if (bytes == null) return '—'
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB'
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB'
}

function formatTime(value: string) {
  return value.replace('T', ' ').slice(0, 16)
}

function folderOf(path: string) {
  const index = path.lastIndexOf('/')
  return index <= 0 ? '根目录' : path.slice(0, index)
}

export function WorkspacePage({ id, threadId }: { id: string; threadId: string | null }) {
  const client = useQueryClient()
  const imports = useFolderImports()
  const workspace = useQuery({ queryKey: ['workspace', id], queryFn: () => workspaces.get(id) })
  const threadQuery = usePagedList(['threads', id], cursor => workspaces.threads(id, cursor))
  const fileQuery = usePagedList(['files', id], cursor => workspaces.files(id, cursor))
  const [sideTab, setSideTab] = useState<PaneTab>('tasks')
  const [source, setSource] = useState<SourceTarget|null>(null)
  const [selectedPlan,setSelectedPlan]=useState<{thread:string;id:string}|null>(null)
  const [filter, setFilter] = useState('')
  const [editing, setEditing] = useState<Workspace | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [editFolder, setEditFolder] = useState<PickedFolder | null>(null)
  const [preview, setPreview] = useState<FileItem | null>(null)
  const previewQuery = useQuery({queryKey:['file-preview', id, preview?.id],
    enabled: !!preview && preview.workspace_id === id, queryFn: () => files.preview(preview!.id)})
  const previewText = previewQuery.data?.preview_text
  const previewRequest = useRef(0)
  const fileId = new URLSearchParams(location.hash.split('?')[1]).get('file')
  useEffect(() => {
    if (!fileId) return
    const request = ++previewRequest.current
    api<FileItem>('/api/v1/files/'+encodeURIComponent(fileId)).then(item => {
      if (request === previewRequest.current && item.workspace_id === id) setPreview(item)
    }).catch(error => { if (request === previewRequest.current) toast(errorMessage(error), 'error') })
    return () => { previewRequest.current++ }
  }, [id,fileId])
  const [removing, setRemoving] = useState<FileItem | null>(null)
  const uploadRef = useRef<HTMLInputElement>(null)

  const createThread = useMutation({
    mutationFn: () => threads.create(id, '新会话'),
    onSuccess: (row) => {
      client.invalidateQueries({ queryKey: ['threads', id] })
      client.invalidateQueries({ queryKey: ['workspace', id] })
      location.hash = '#/workspace/' + id + '?thread=' + row.id
      toast('已创建会话')
    },
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const upload = useMutation({
    mutationFn: (file: File) => files.upload(id, file),
    onSuccess: (row) => {
      toast('已上传 ' + row.name)
      client.invalidateQueries({ queryKey: ['files', id] })
      client.invalidateQueries({ queryKey: ['workspace', id] })
    },
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const remove = useMutation({
    mutationFn: (fileId: string) => files.remove(fileId),
    onSuccess: () => {
      toast('已移出活动文件树，原件保留')
      setRemoving(null)
      setPreview(null)
      client.invalidateQueries({ queryKey: ['files', id] })
      client.invalidateQueries({ queryKey: ['workspace', id] })
    },
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const save = useMutation({
    mutationFn: async ({ original, body, folder }: { original: Workspace; body: Record<string, unknown>; folder: PickedFolder | null }) => {
      const updated = await workspaces.patch(original.id, original.version, body)
      return {updated,folder}
    },
    onSuccess: ({updated,folder}) => {
      toast('工作区设置已保存')
      if(folder?.files.length) void imports.run(updated.id,folder)
      setEditing(null)
      setEditFolder(null)
      client.invalidateQueries({ queryKey: ['workspace', id] })
      client.invalidateQueries({ queryKey: ['workspaces'] })
      client.invalidateQueries({ queryKey: ['files', id] })
    },
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const archive = useMutation({
    mutationFn: () => workspaces.archive(id),
    onSuccess: () => {
      toast('工作区已归档')
      location.hash = '#/workspaces'
    },
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const restore = useMutation({
    mutationFn: () => workspaces.restore(id),
    onSuccess: (row) => {
      toast('已恢复「' + row.name + '」')
      client.invalidateQueries({ queryKey: ['workspace', id] })
      client.invalidateQueries({ queryKey: ['workspaces'] })
    },
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const removeWorkspace = useMutation({
    mutationFn: () => workspaces.remove(id),
    onSuccess: () => {
      toast('工作区记录已删除，存储清理已排队')
      setDeleting(false)
      location.hash = '#/workspaces'
    },
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const threadList = threadQuery.items
  const listedThread = threadList.find(item => item.id === threadId)
  const selected = useQuery({
    queryKey: ['thread', id, threadId],
    queryFn: () => threads.get(threadId!),
    enabled: Boolean(threadId && !listedThread),
  })
  const activeThread = threadId ? listedThread ?? (selected.data?.workspace_id === id ? selected.data : null) : threadList[0]
  const research=useThreadResearch(activeThread?.id||null)
  const choices=research.data?.items||[]
  const urlPlan=new URLSearchParams(location.hash.split('?')[1]).get('plan')
  const choice=choices.find(plan=>plan.id===(selectedPlan?.thread===activeThread?.id?selectedPlan?.id:urlPlan))||choices[0]||null
  const choose=(planId:string)=>{
    if(activeThread)setSelectedPlan({thread:activeThread.id,id:planId})
    setSource(null)
  }
  const openSource=(target:SourceTarget)=>{
    const matching=choices.find(plan=>target.resultId?plan.result_version_id===target.resultId:
      target.turnId&&plan.origin_turn_id===target.turnId)
    if(matching)choose(matching.id)
    setSource(target);setSideTab('sources')
  }
  useEffect(()=>{setSource(null);setSideTab('tasks')},[activeThread?.id])
  const fileItems = fileQuery.items
  const groups = useMemo(() => {
    const map = new Map<string, FileItem[]>()
    fileItems.filter((item) => !filter || item.name.toLowerCase().includes(filter.toLowerCase())).forEach((item) => {
      const key = folderOf(item.path)
      map.set(key, [...(map.get(key) ?? []), item])
    })
    return [...map.entries()]
  }, [fileItems, filter])

  if (workspace.isError) {
    return <div className="page"><div className="empty" style={{ padding: 80 }}><span className="empty-ico amber"><Icon name="alert" /></span>
      <div className="big">无法打开工作区</div><span>{errorMessage(workspace.error)}</span>
      <a className="btn primary" href="#/workspaces">回到工作区</a></div></div>
  }
  if (workspace.isPending || !workspace.data) {
    return <div className="page"><section className="card card-pad"><Skeleton rows={6} /></section></div>
  }
  const ws = workspace.data

  return <div className="page">
    {imports.status}
    <div className="page-head">
      <div>
        <div className="eyebrow"><Icon name="folder" />研究工作区</div>
        <h1>{ws.name}</h1>
        <p className="muted small" style={{ marginTop: 6, maxWidth: '64ch' }}>{ws.goal || '尚未填写研究目标。'}</p>
        <div className="head-sub">
          <span className="tiny">更新于 {formatTime(ws.last_activity_at)} · {ws.counts.threads} 个会话 · 根目录 {ws.root_status === 'bound' ? ws.root_path : '隔离卷'}</span>
        </div>
      </div>
      <div className="page-actions">
        <button className="icon-btn bordered" type="button" aria-label="工作区操作" onClick={() => { setEditFolder(null); setEditing(ws) }}><Icon name="more" /></button>
        {ws.status === 'archived'
          ? <>
            <button className="btn" type="button" onClick={() => restore.mutate()} disabled={restore.isPending}>恢复工作区</button>
            <button className="btn danger" type="button" onClick={() => setDeleting(true)}><Icon name="trash" />删除</button>
          </>
          : <>
            <button className="btn" type="button" onClick={() => createThread.mutate()}><Icon name="edit" />新会话</button>
            <a className="btn primary" href={'#/plans?new=1&workspace='+ws.id+(activeThread?'&thread='+activeThread.id:'')}><Icon name="play" />发起研究</a>
          </>}
      </div>
    </div>
    {ws.status === 'archived' ? <div className="notice amber" style={{ marginBottom: 14 }}><Icon name="archive" /><div>该工作区已归档，文件与会话仍可读取。可恢复，或永久删除并清空对话与产物。</div></div> : null}
    <div className="ws-body">
      <section className="card chat-card">
        <div className="thread-strip" role="tablist" aria-label="会话切换">
          {threadList.map((item) =>
            <button key={item.id} type="button" className="thread-chip" role="tab" aria-selected={activeThread?.id === item.id}
              onClick={() => { location.hash = '#/workspace/' + id + '?thread=' + item.id }}>
              <Icon name="list" />{item.title || '未命名会话'}
            </button>)}
          <LoadMore list={threadQuery} label="加载更多会话" />
          {ws.status === 'archived' ? null : <button type="button" className="thread-chip thread-new" onClick={() => createThread.mutate()}><Icon name="plus" />新会话</button>}
          <span className="spacer" />
        </div>
        <ChatPane thread={activeThread ?? null} archived={ws.status === 'archived'} onOpenSources={openSource}
          research={choices} onOpenResearch={(planId)=>{choose(planId);setSideTab('tasks')}}/>
      </section>
      <ResearchPane workspaceId={ws.id} choice={choice} choices={choices} choose={choose} tab={sideTab} setTab={setSideTab}
        source={source} openSource={openSource} editable={ws.status!=='archived'} legacyFiles={<div className="panel-block">
            <div className="file-toolbar">
              <div className="search-input" style={{ height: 30 }}><Icon name="search" />
                <input value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="过滤文件" aria-label="过滤文件" /></div>
              <button type="button" className="icon-action" aria-label="上传文件" onClick={() => uploadRef.current?.click()}><Icon name="upload" /></button>
              <input ref={uploadRef} type="file" hidden onChange={(event) => {
                const file = event.target.files?.[0]
                if (file) upload.mutate(file)
                event.target.value = ''
              }} />
            </div>
            {fileQuery.isError ? <div className="notice red" role="alert"><Icon name="alert" /><span>{errorMessage(fileQuery.error)}</span></div> : null}
            {fileQuery.isPending ? <Skeleton rows={5} /> : null}
            {!fileQuery.isPending && fileItems.length === 0 ? <div className="empty" style={{ padding: 30 }}>
              <span className="empty-ico" style={{ width: 38, height: 38 }}><Icon name="folder" /></span>
              <div className="big">暂无文件</div>
              <p className="tiny">上传 PDF、Word、Excel、CSV、Markdown、文本或图片。</p>
            </div> : <div className="file-tree">{groups.map(([folder, group]) =>
              <details key={folder} open data-folder-group>
                <summary><Icon name="folder" />{folder}<span className="tiny muted">{group.length}</span><span className="chev"><Icon name="chevronRight" /></span></summary>
                {group.map((item) => <button key={item.id} type="button" className="file-row" onClick={() => { previewRequest.current++; setPreview(item) }}><Icon name="doc" /><span className="break">{item.name}</span><span className="sz">{formatSize(item.size_bytes)}</span></button>)}
              </details>)}</div>}
            <LoadMore list={fileQuery} label="加载更多文件" />
            <div className="tiny muted" style={{ marginTop: 10 }}>移除需确认并记审计；原件保留，同路径重传使用新文件 ID。</div>
          </div>}/>
    </div>
    {preview && preview.workspace_id === id ? <Drawer title={preview.name} subtitle={<><span className="chip">工作区文件</span><span className="chip mono">{preview.id}</span></>}
      onClose={() => {previewRequest.current++; setPreview(null)}}
      footer={<>
        {preview.origin==='upload'&&preview.sha256&&ws.status!=='archived'&&<button className="btn" type="button" onClick={async()=>{
          try{
            await api('/api/v1/workspaces/'+ws.id+'/knowledge-assets',{method:'POST',body:JSON.stringify({file_id:preview.id,sha256:preview.sha256})})
            await client.invalidateQueries({queryKey:['knowledge',ws.id]})
            toast('已保存到工作区知识库')
          }catch(e){toast(errorMessage(e),'error')}
        }}>保存到工作区知识库</button>}
        <button className="btn subtle" type="button" onClick={() => { location.href = files.contentUrl(preview.id) }}><Icon name="download" />下载</button>
        <button className="btn danger" type="button" onClick={() => setRemoving(preview)}><Icon name="trash" />移除</button>
      </>}>
      <div className="kv-grid">
        <div><div className="k">路径</div><div className="v">{preview.path}</div></div>
        <div><div className="k">大小</div><div className="v">{formatSize(preview.size_bytes)}</div></div>
        <div><div className="k">类型</div><div className="v">{preview.mime || '—'}</div></div>
        <div><div className="k">SHA-256</div><div className="v">{preview.sha256 || '—'}</div></div>
      </div>
      {previewText !== undefined ? <div className="msec" style={{ marginTop: 14 }}><div className="msec-title"><Icon name="doc" />预览</div>
        <pre className="code-block" style={{ maxHeight: 320, overflow: 'auto' }}>{previewText}</pre></div>
        : <div className="gap-box" style={{ marginTop: 14 }}><Icon name="info" /><div>{previewQuery.error ? errorMessage(previewQuery.error) : '正在准备预览…'}</div></div>}
    </Drawer> : null}
    {removing ? <Modal title="确认移除附件" subtitle={removing.name} onClose={() => setRemoving(null)}
      footer={<>
        <button className="btn ghost" type="button" onClick={() => setRemoving(null)}>取消</button>
        <button className="btn danger" type="button" disabled={remove.isPending} onClick={() => remove.mutate(removing.id)}>确认移除</button>
      </>}>
      <p className="small">移除后活动文件树不再显示该文件，原件保留并可按原 ID 读回。此操作会写入审计记录。</p>
    </Modal> : null}
    {deleting ? <DeleteWorkspaceDialog workspace={ws} busy={removeWorkspace.isPending}
      onClose={() => setDeleting(false)} onConfirm={() => removeWorkspace.mutate()} /> : null}
    {editing ? <Modal title="工作区设置" subtitle={editing.name} onClose={() => { setEditing(null); setEditFolder(null) }}
      footer={<>
        {editing.status === 'archived'
          ? <button className="text-btn danger" type="button" onClick={() => { setEditing(null); setDeleting(true) }}><Icon name="trash" />删除该工作区</button>
          : <button className="text-btn danger" type="button" onClick={() => archive.mutate()}><Icon name="archive" />归档该工作区</button>}
        <button className="btn ghost" type="button" onClick={() => { setEditing(null); setEditFolder(null) }}>取消</button>
        <button className="btn primary" type="submit" form="ws-edit" disabled={save.isPending}>{save.isPending ? '保存中…' : '保存'}</button>
      </>}>
      <form id="ws-edit" className="stack-16" onSubmit={(event) => {
        event.preventDefault()
        const data = new FormData(event.currentTarget)
        const name = String(data.get('name') || '').trim()
        if (!name) return
        save.mutate({ original: editing, folder: editFolder, body: {
          name, goal: String(data.get('goal') || '').trim(),
          pinned: data.get('pinned') === 'on',
        } })
      }}>
        <div className="field"><label>名称</label><input type="text" name="name" defaultValue={editing.name} /></div>
        <div className="field"><label>研究目标</label><textarea name="goal" defaultValue={editing.goal ?? ''} /></div>
        <label className="row"><span>置顶工作区</span><input type="checkbox" name="pinned" defaultChecked={editing.pinned} /></label>
        <LocalFolderField value={editFolder} onChange={setEditFolder} currentRoot={editing.root_path || '隔离卷'} />
      </form>
    </Modal> : null}
  </div>
}
