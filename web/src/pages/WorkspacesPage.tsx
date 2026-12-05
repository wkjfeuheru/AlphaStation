import { FormEvent, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { LoadMore, usePagedList } from '../components/pagination'
import { Icon } from '../components/icons'
import { approvals, Page, plans, settings, Workspace, errorMessage, workspaces } from '../api'
import { LocalFolderField } from '../components/LocalFolderField'
import type { PickedFolder } from '../api/localFolder'
import { useFolderImports } from '../components/FolderImportStatus'
import { Modal, Skeleton, toast } from '../components/ui'

function formatTime(value: string) {
  return value.replace('T', ' ').slice(0, 16)
}

export function WorkspacesPage() {
  const client = useQueryClient()
  const imports = useFolderImports()
  const active = usePagedList(['workspaces', 'active'], cursor => workspaces.list('active', cursor))
  const archived = usePagedList(['workspaces', 'archived'], cursor => workspaces.list('archived', cursor))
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
    onError: (error) => toast(errorMessage(error), 'error'),
  })

  const archive = useMutation({
    mutationFn: (row: Workspace) => workspaces.archive(row.id),
    onSuccess: (row) => {
      toast('已归档「' + row.name + '」')
      setEditing(null)
      client.invalidateQueries({ queryKey: ['workspaces'] })
    },
    onError: (error) => toast(errorMessage(error), 'error'),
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

  const items = active.items
  const archivedItems = archived.items

  return <div className="page">
    {imports.status}
    <div className="page-head">
      <div>
        <div className="eyebrow"><Icon name="grid" />研究工作区</div>
        <h1>你的研究工作台</h1>
        <div className="head-sub">每个工作区拥有独立的文件树、记忆与会话历史 · 对话与任务共享同一套来源与产物</div>
      </div>
      <div className="page-actions">
        <button className="btn" type="button" onClick={() => {
          const block = document.getElementById('archived-block')
          if (block) { (block as HTMLDetailsElement).open = true; block.scrollIntoView({ behavior: 'smooth', block: 'center' }) }
          else toast('当前没有归档工作区', 'warn')
        }}><Icon name="archive" />归档</button>
        <button className="btn primary" type="button" onClick={() => { setFormError(''); setCreating(true) }}><Icon name="plus" />新建工作区</button>
      </div>
    </div>
    <div className="stat-grid">
      <div className="stat"><div className="k">活跃工作区<Icon name="folder" /></div><div className="v">{active.isPending ? '…' : items.length}<small>{active.hasNextPage ? '个已加载' : '个'}</small></div></div>
      <div className="stat"><div className="k">进行中的任务<Icon name="activity" /></div><div className="v"><StatCount query={running} /></div></div>
      <div className="stat"><div className="k">待审批<Icon name="checkCircle" /></div><div className="v"><StatCount query={pending} /></div></div>
      <div className="stat"><div className="k">MCP 服务<Icon name="globe" /></div><div className="v"><StatCount query={connectors} unit="个" /></div></div>
    </div>
    {active.isError ? <p className="notice red" role="alert"><Icon name="alert" /><span>{errorMessage(active.error)}</span></p> : null}
    {active.isPending ? <section className="card"><Skeleton rows={6} /></section> : null}
    {!active.isPending && items.length === 0 ? <div className="empty" style={{ padding: 48 }}>
      <span className="empty-ico"><Icon name="folder" /></span>
      <div className="big">还没有工作区</div>
      <p>创建一个工作区后即可上传文件、管理会话。可选导入本机目录，不选则使用隔离卷。</p>
      <div className="empty-actions"><button className="btn primary" type="button" onClick={() => setCreating(true)}><Icon name="plus" />新建工作区</button></div>
    </div> : <div className="ws-grid">{items.map((row) => <WorkspaceCard key={row.id} row={row} onEdit={setEditing} />)}</div>}
    <LoadMore list={active} label="加载更多工作区" />
    {archived.isError ? <p role="alert">{errorMessage(archived.error)}</p> : null}
    {archivedItems.length ? <details className="archived-block" id="archived-block">
      <summary><Icon name="chevronRight" />已归档工作区（{archived.hasNextPage ? '已加载 ' : ''}{archivedItems.length}）</summary>
      <div className="ws-grid archived-grid">{archivedItems.map((row) =>
        <WorkspaceCard key={row.id} row={row} onEdit={setEditing} onRestore={() => restore.mutate(row)}
          onDelete={() => setRemoving(row)} />)}</div>
      <LoadMore list={archived} label="加载更多归档工作区" />
    </details> : null}
    {creating ? <WorkspaceForm title="新建工作区" error={formError} busy={create.isPending}
      onClose={() => setCreating(false)}
      onSubmit={(body, folder) => { setFormError(''); create.mutate({ body, folder }) }} /> : null}
    {editing ? <WorkspaceForm title="工作区设置" workspace={editing} busy={save.isPending}
      onClose={() => setEditing(null)}
      onArchive={() => archive.mutate(editing)}
      onDelete={() => setRemoving(editing)}
      onSubmit={(body, folder) => save.mutate({ row: editing, body, folder })} /> : null}
    {removing ? <DeleteWorkspaceDialog workspace={removing} busy={remove.isPending}
      onClose={() => setRemoving(null)} onConfirm={() => remove.mutate(removing)} /> : null}
  </div>
}

function StatCount({ query, unit }: {
  query: { isPending: boolean; isError: boolean; data?: Page<unknown> }
  unit?: string
}) {
  if (query.isPending) return '…'
  if (query.isError || !query.data) return '—'
  const suffix = query.data.next_cursor ? (unit || '') + '已加载' : (unit || '')
  return <>{query.data.items.length}{suffix ? <small>{suffix}</small> : null}</>
}

function WorkspaceCard({ row, onEdit, onRestore, onDelete }: {
  row: Workspace; onEdit: (row: Workspace) => void; onRestore?: () => void; onDelete?: () => void
}) {
  return <article className="ws-card" tabIndex={0} role="link" aria-label={'打开工作区 ' + row.name}
    onClick={() => { location.hash = '#/workspace/' + row.id }}
    onKeyDown={(event) => { if (event.key === 'Enter') location.hash = '#/workspace/' + row.id }}>
    <div className="ws-top">
      <span className="ws-ico"><Icon name="folder" /></span>
      <div className="grow">
        <div className="row" style={{ gap: 6 }}><div className="ws-name">{row.name}</div>
          {row.pinned ? <span className="ws-pin" title="置顶"><Icon name="bookmark" /></span> : null}</div>
        <div className="ws-goal">{row.goal || '尚未填写研究目标。'}</div>
      </div>
      <button className="mini-icon-btn" type="button" aria-label="工作区操作" onClick={(event) => { event.stopPropagation(); onEdit(row) }}><Icon name="more" /></button>
    </div>
    <div className="ws-foot">
      <span>{row.counts.threads} 会话 · {row.counts.plans} 任务 · {row.counts.files} 文件</span>
      <span className="row" style={{ gap: 6 }}>更新 {formatTime(row.last_activity_at)}<span className="arrow"><Icon name="arrowRight" /></span></span>
    </div>
    {row.status === 'archived' ? <div className="row" style={{ marginTop: 10, gap: 8 }}>
      {onRestore ? <button className="btn sm" type="button" onClick={(event) => { event.stopPropagation(); onRestore() }}>恢复</button> : null}
      {onDelete ? <button className="btn sm danger" type="button" onClick={(event) => { event.stopPropagation(); onDelete() }}><Icon name="trash" />删除</button> : null}
    </div> : null}
  </article>
}

function WorkspaceForm({ title, workspace, error, busy, onClose, onSubmit, onArchive, onDelete }: {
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
    if (!name) { setNameError(true); return }
    onSubmit(workspace
      ? { name, goal: String(data.get('goal') || '').trim(), pinned: data.get('pinned') === 'on' }
      : { name, goal: String(data.get('goal') || '').trim() || null }, folder)
  }
  return <Modal title={title} subtitle={workspace ? workspace.name : '工作区是文件、记忆与运行的最小隔离单元。'} onClose={onClose}
    footer={<>
      {workspace && onArchive && workspace.status === 'active'
        ? <button className="text-btn danger" type="button" onClick={onArchive}><Icon name="archive" />归档该工作区</button> : null}
      {workspace && onDelete && workspace.status === 'archived'
        ? <button className="text-btn danger" type="button" onClick={onDelete}><Icon name="trash" />删除该工作区</button> : null}
      <button className="btn ghost" type="button" onClick={onClose}>取消</button>
      <button className="btn primary" type="submit" form="ws-form" disabled={busy}>{busy ? (workspace ? '保存中…' : '创建中…') : (workspace ? '保存' : '创建工作区')}</button>
    </>}>
    <form id="ws-form" className="stack-16" onSubmit={submit}>
      <div className="field"><label>工作区名称 <span className="req">*</span></label>
        <input type="text" name="name" defaultValue={workspace?.name} maxLength={80} placeholder="例如：光伏 · 供需与盈利跟踪" />
        {nameError ? <span className="input-error show">请输入工作区名称</span> : null}</div>
      <div className="field"><label>研究目标</label>
        <textarea name="goal" defaultValue={workspace?.goal ?? ''} placeholder="描述这个工作区要回答的问题、覆盖范围与产出" /></div>
      {workspace ? <label className="row" style={{ justifyContent: 'space-between', padding: '10px 12px', border: '1px solid var(--line-soft)', borderRadius: 9 }}>
        <span>置顶工作区</span><input type="checkbox" name="pinned" defaultChecked={workspace.pinned} /></label> : null}
      <LocalFolderField value={folder} onChange={setFolder}
        currentRoot={workspace ? (workspace.root_path || '隔离卷') : undefined} />
      {error ? <div className="notice red" role="alert"><Icon name="alert" /><div>{error}</div></div>
        : workspace ? null : <div className="notice"><Icon name="info" /><div>不选目录即可创建。之后仍可在工作区里上传单个文件。</div></div>}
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
