import { FormEvent, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { LoadMore, usePagedList } from '../components/pagination'
import { Icon } from '../components/icons'
import { approvals, Page, plans, settings, Workspace, errorMessage, workspaces } from '../api'
import { LocalFolderField } from '../components/LocalFolderField'
import type { PickedFolder } from '../api/localFolder'
import { useFolderImports } from '../components/FolderImportStatus'
import { CreatePlan } from './CreatePlan'
import { MarketWave } from '../components/MarketWave'
import { EmptyState, IconButton, Modal, Skeleton, toast } from '../components/ui'

export function formatTime(value: string) {
  return value.replace('T', ' ').slice(0, 16)
}

export function WorkspacesPage() {
  const client = useQueryClient()
  const imports = useFolderImports()
  const active = usePagedList(['workspaces', 'active'], cursor => workspaces.list('active', cursor))
  const archived = usePagedList(['workspaces', 'archived'], cursor => workspaces.list('archived', cursor))
  const [layout,setLayout]=useState<'grid'|'list'>('grid')
  const [showArchived,setShowArchived]=useState(false)
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<Workspace | null>(null)
  const [removing, setRemoving] = useState<Workspace | null>(null)
  const [formError, setFormError] = useState('')

  const create = useMutation({
    mutationFn: async ({ body, folder }: { body: Record<string, unknown>; folder: PickedFolder | null }) => {
      const row = await workspaces.create(body)
      return {row,folder}
    },
    onSuccess: ({row,folder}) => {
      toast('工作区「'+row.name+'」已创建')
      if(folder?.files.length) void imports.run(row.id,folder)
      setCreating(false)
      setShowArchived(false)
      client.invalidateQueries({ queryKey: ['workspaces'] })
    },
    onError: (error) => setFormError(errorMessage(error)),
  })

  const save = useMutation({
    mutationFn: async ({ row, body, folder }: { row: Workspace; body: Record<string, unknown>; folder: PickedFolder | null }) => {
      const updated = await workspaces.patch(row.id, row.version, body)
      return {updated,folder}
    },
    onSuccess: ({updated,folder}) => {
      toast('工作区设置已保存')
      if(folder?.files.length) void imports.run(updated.id,folder)
      setEditing(null)
      client.invalidateQueries({ queryKey: ['workspaces'] })
    },
    onError: (error) => setFormError(errorMessage(error)),
  })

  const archive = useMutation({
    mutationFn: (row: Workspace) => workspaces.archive(row.id),
    onSuccess: (row) => {
      toast('已归档「' + row.name + '」')
      setEditing(null)
      client.invalidateQueries({ queryKey: ['workspaces'] })
    },
    onError: (error) => setFormError(errorMessage(error)),
  })

  const restore = useMutation({
    mutationFn: (row: Workspace) => workspaces.restore(row.id),
    onSuccess: (row) => {
      toast('已恢复「' + row.name + '」')
      client.invalidateQueries({ queryKey: ['workspaces'] })
    },
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const remove = useMutation({
    mutationFn: (row: Workspace) => workspaces.remove(row.id),
    onSuccess: (_data, row) => {
      toast('已删除「' + row.name + '」，存储清理已排队')
      setRemoving(null)
      setEditing(null)
      client.invalidateQueries({ queryKey: ['workspaces'] })
    },
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const running = useQuery({
    queryKey: ['plans', 'running'],
    queryFn: () => plans.list('running'),
    refetchInterval: 4000,
  })
  const pending = useQuery({
    queryKey: ['approvals', 'pending'],
    queryFn: () => approvals.list('pending'),
    refetchInterval: 4000,
  })
  const connectors = useQuery({
    queryKey: ['connectors'],
    queryFn: settings.connectors,
    refetchInterval: 30000,
  })

  const list=showArchived?archived:active
  const createWorkspace=()=>{setFormError('');setCreating(true)}
  const metrics=[
    {label:'活跃工作区',icon:'folder',href:'',value:active.isError?'—':active.isPending?'…':<>{active.items.length}{active.hasNextPage&&<small>已加载</small>}</>},
    {label:'执行中任务',icon:'activity',href:'#/plans?status=running',value:<StatCount query={running}/>},
    {label:'待审批',icon:'clock',href:'#/approvals?history=pending',value:<StatCount query={pending}/>},
    {label:'MCP 服务',icon:'database',href:'#/settings?tab=gateway',value:<StatCount query={connectors}/>},
  ]
  return <main className="page home">
    {imports.status}
    <section className="research-start">
      <MarketWave/>
      <h1><Icon name="ai"/>研究工作台</h1>
      <CreatePlan initial="" onCreateWorkspace={createWorkspace}/>
    </section>
    <section className="metrics card" aria-label="研究概况">
      {metrics.map(({label,icon,href,value})=>{
        const content=<><span className="metric-icon"><Icon name={icon}/></span>
          <div><span>{label}</span><strong>{value}</strong></div>
          <Icon name="chevronRight"/></>
        return href?<a key={icon} href={href}>{content}</a>:
          <button key={icon} type="button" onClick={()=>{
            setShowArchived(false)
            document.getElementById('workspace-list')?.focus()
          }}>{content}</button>
      })}
    </section>
    <section id="workspace-list" tabIndex={-1} aria-label="工作区列表">
      <div className="work-toolbar">
        <h2>{showArchived?'已归档工作区':'我的工作区'}</h2>
        <button className="btn ghost archives" type="button" aria-pressed={showArchived} onClick={()=>setShowArchived(!showArchived)}>
          <Icon name={showArchived?'back':'archive'}/>{showArchived?'返回':'已归档'}
        </button>
        {!!list.items.length&&<div className="switch-layout" role="group" aria-label="切换视图">
          <IconButton icon="grid" label="卡片视图" aria-pressed={layout==='grid'} onClick={()=>setLayout('grid')}/>
          <IconButton icon="list" label="列表视图" aria-pressed={layout==='list'} onClick={()=>setLayout('list')}/>
        </div>}
        {!!active.items.length&&<button className="btn primary" type="button" onClick={createWorkspace}><Icon name="plus"/>新建工作区</button>}
      </div>
      {list.isError&&<div className="notice red" role="alert">{errorMessage(list.error)}
        <button className="text-btn" onClick={()=>list.refetch()}>重试</button></div>}
      {list.isPending&&<section className="card"><Skeleton rows={5}/></section>}
      {list.isSuccess&&!list.items.length&&<div className="card">
        <EmptyState icon={showArchived?'archive':'folder'} title={showArchived?'暂无归档':'创建第一个工作区'}>
          {showArchived?'已归档的工作区可以恢复。':'按研究主题管理对话、文件和成果。'}
        </EmptyState>
      </div>}
      <div className={'ws-grid '+layout}>{list.items.map(row=>
        <WorkspaceCard key={row.id} row={row} onEdit={row=>{setFormError('');setEditing(row)}} onRestore={()=>restore.mutate(row)}
          onDelete={()=>setRemoving(row)}/>)}</div>
      <LoadMore list={list} label={showArchived?'加载更多归档工作区':'加载更多工作区'}/>
    </section>
    {creating ? <WorkspaceForm title="新建工作区" error={formError} busy={create.isPending}
      onClose={() => setCreating(false)}
      onSubmit={(body, folder) => { setFormError(''); create.mutate({ body, folder }) }} /> : null}
    {editing ? <WorkspaceForm title="工作区设置" workspace={editing} busy={save.isPending||archive.isPending} error={formError}
      onClose={() => setEditing(null)}
      onArchive={() => archive.mutate(editing)}
      onDelete={() => setRemoving(editing)}
      onSubmit={(body, folder) => save.mutate({ row: editing, body, folder })} /> : null}
    {removing ? <DeleteWorkspaceDialog workspace={removing} busy={remove.isPending}
      onClose={() => setRemoving(null)} onConfirm={() => remove.mutate(removing)} /> : null}
  </main>
}

function StatCount({ query }: {
  query: { isPending: boolean; isError: boolean; data?: Page<unknown> }
}) {
  if (query.isPending) return '…'
  if (query.isError || !query.data) return '—'
  return <>{query.data.items.length}{query.data.next_cursor&&<small>已加载</small>}</>
}

function WorkspaceCard({ row, onEdit, onRestore, onDelete }: {
  row: Workspace; onEdit: (row: Workspace) => void; onRestore?: () => void; onDelete?: () => void
}) {
  return <article className="ws-card card">
    <div className="ws-top">
      <span className="folder-art" aria-hidden="true"><i/></span>
      <h3><a href={'#/workspace/'+row.id} aria-label={'打开工作区 '+row.name}>{row.name}</a></h3>
      {row.pinned&&<span className="ws-pin" title="置顶"><Icon name="bookmark"/></span>}
      <IconButton icon="more" label="工作区操作" onClick={()=>onEdit(row)}/>
    </div>
    <p className="ws-goal" title={row.goal||undefined}>{row.goal||'尚未填写研究目标'}</p>
    <div className="ws-foot">
      <span><Icon name="message"/>{row.counts.threads} 会话</span>
      <span><Icon name="tasks"/>{row.counts.plans} 任务</span>
      <span><Icon name="doc"/>{row.counts.files} 文件</span>
      <time dateTime={row.last_activity_at} title={'更新于 '+formatTime(row.last_activity_at)}>{formatTime(row.last_activity_at).slice(5,10)}</time>
    </div>
    {row.status==='archived'&&<div className="row">
      <button className="btn sm" type="button" onClick={onRestore}>恢复</button>
      <button className="btn sm danger" type="button" onClick={onDelete}><Icon name="trash"/>删除</button>
    </div>}
  </article>
}

export function WorkspaceForm({ title, workspace, error, busy, onClose, onSubmit, onArchive, onDelete }: {
  title: string; workspace?: Workspace; error?: string; busy?: boolean
  onClose: () => void; onSubmit: (body: Record<string, unknown>, folder: PickedFolder | null) => void
  onArchive?: () => void; onDelete?: () => void
}) {
  const [nameError, setNameError] = useState(false)
  const [folder, setFolder] = useState<PickedFolder | null>(null)
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const name = String(data.get('name') || '').trim()
    if (!name) { setNameError(true); event.currentTarget.querySelector<HTMLInputElement>('#workspace-name')?.focus(); return }
    onSubmit(workspace
      ? { name, goal: String(data.get('goal') || '').trim(), pinned: data.get('pinned') === 'on' }
      : { name, goal: String(data.get('goal') || '').trim() || null }, folder)
  }
  return <Modal title={title} subtitle={workspace ? workspace.name : '每个工作区独立保存研究对话、文件和记忆。'} onClose={onClose}
    footer={<>
      {workspace && onArchive && workspace.status === 'active'
        ? <button className="text-btn danger" type="button" disabled={busy} onClick={onArchive}><Icon name="archive" />归档该工作区</button> : null}
      {workspace && onDelete && workspace.status === 'archived'
        ? <button className="text-btn danger" type="button" onClick={onDelete}><Icon name="trash" />删除该工作区</button> : null}
      <button className="btn ghost" type="button" onClick={onClose}>取消</button>
      <button className="btn primary" type="submit" form="ws-form" disabled={busy}>{busy ? (workspace ? '保存中…' : '创建中…') : (workspace ? '保存' : '创建工作区')}</button>
    </>}>
    <form id="ws-form" className="stack-16" onSubmit={submit}>
      <div className="field"><label htmlFor="workspace-name">工作区名称 <span className="req">*</span></label>
        <input type="text" id="workspace-name" data-initial-focus="" aria-required="true" aria-invalid={nameError} aria-describedby={nameError?"name-error":undefined} onChange={()=>setNameError(false)} name="name" defaultValue={workspace?.name} maxLength={80} placeholder="例如：光伏 · 供需与盈利跟踪" />
        {nameError ? <span id="name-error" role="alert" className="input-error show">请输入工作区名称</span> : null}</div>
      <div className="field"><label htmlFor="workspace-goal">研究目标</label>
        <textarea id="workspace-goal" name="goal" defaultValue={workspace?.goal ?? ''} placeholder="描述这个工作区要回答的问题、覆盖范围与产出" /></div>
      {workspace ? <label className="row" style={{ justifyContent: 'space-between', padding: '10px 12px', border: '1px solid var(--line-soft)', borderRadius: 9 }}>
        <span>置顶工作区</span><input type="checkbox" name="pinned" defaultChecked={workspace.pinned} /></label> : null}
      <LocalFolderField value={folder} onChange={setFolder}
        currentRoot={workspace ? (workspace.root_path || '隔离卷') : undefined} />
      {error ? <div className="notice red" role="alert"><Icon name="alert" /><div>{error}</div></div>
        : null}
    </form>
  </Modal>
}

export function DeleteWorkspaceDialog({ workspace, busy, onClose, onConfirm }: {
  workspace: Workspace; busy?: boolean; onClose: () => void; onConfirm: () => void
}) {
  const counts = workspace.counts
  return <Modal title="永久删除工作区" subtitle={workspace.name} onClose={onClose}
    footer={<>
      <button className="btn ghost" type="button" onClick={onClose}>取消</button>
      <button className="btn danger" type="button" disabled={busy} onClick={onConfirm}>{busy ? '删除中…' : '确认删除'}</button>
    </>}>
    <div className="stack-16">
      <div className="notice red"><Icon name="alert" /><div>
        将清空该工作区的会话、任务、文件、产物与记忆，且不可恢复。之后可使用相同名称新建工作区。
      </div></div>
      <p className="small">当前包含 {counts.threads} 个会话 · {counts.plans} 个任务 · {counts.files} 个文件 · {counts.artifacts} 个产物。</p>
      <p className="tiny muted">{workspace.root_status === 'bound'
        ? '绑定目录中的原始文件会保留，仅删除本工作区写入的会话、记忆与产物副本。'
        : '隔离卷中的工作区文件将一并删除。'}</p>
    </div>
  </Modal>
}
