import { FormEvent, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CostGroup, errorMessage, HttpError, settings, workspaces } from '../api'
import { Icon } from '../components/icons'
import { Skeleton } from '../components/ui'

const groups: Record<CostGroup, string> = { tier: '模型档位', plan: '研究计划', workspace: '工作区' }
const tiers: Record<string, string> = { fast: '快速档', standard: '标准档', strong: '强推理档' }
const number = new Intl.NumberFormat('zh-CN')
const compact = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 })
const money = (value: string) => {
  const amount = Number(value)
  return amount.toFixed(amount > 0 && amount < 0.01 ? 4 : 2)
}

export function ModelSpend() {
  const [workspace, setWorkspace] = useState('')
  const [group, setGroup] = useState<CostGroup>('tier')
  const [cursor, setCursor] = useState<string | null>(null)
  const options = useQuery({ queryKey: ['settings', 'cost', 'workspaces'], queryFn: () => workspaces.list() })
  const costs = useQuery({ queryKey: ['settings', 'cost', workspace, group, cursor],
    queryFn: () => settings.cost(group, workspace, cursor) })
  const report = costs.data
  const total = report?.total
  const unknown = report?.unknown
  return <div className="mb-16">
    <div className="stat-grid">
      <div className="stat"><div className="k">近 30 天调用<span className="ico"><Icon name="activity" /></span></div>
        <div className="v">{total ? number.format(total.model_calls) : '—'}<small>次</small></div></div>
      <div className="stat"><div className="k">费用合计<span className="ico"><Icon name="wallet" /></span></div>
        <div className="v">¥ {total ? money(total.cost_cny) : '—'}<small>元</small></div></div>
      <div className="stat"><div className="k">输入 tokens</div>
        <div className="v">{total ? compact.format(total.prompt_tokens) : '—'}</div></div>
      <div className="stat"><div className="k">输出 tokens</div>
        <div className="v">{total ? compact.format(total.completion_tokens) : '—'}</div></div>
    </div>
    {unknown && <p className="tiny">全部可见工作区的未知用量 {unknown.count} 次 · {unknown.cost_cny} 元 ·
      {unknown.ttl_hours > 0 ? `保留 ${unknown.ttl_hours} 小时` : '不自动回收'}</p>}
    <div className="filterbar">
      <label className="field-inline">
        <span>工作区</span>
        <select value={workspace} onChange={event => { setWorkspace(event.target.value); setCursor(null) }}>
          <option value="">全部可见工作区</option>
          {options.data?.items.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
      </label>
      <div className="seg" role="tablist" aria-label="费用分组">
        {(Object.keys(groups) as CostGroup[]).map(key => <button key={key} type="button" role="tab"
          aria-selected={group === key} onClick={() => { if (key !== group) { setGroup(key); setCursor(null) } }}>
          {groups[key]}</button>)}
      </div>
      <span className="chip outline"><Icon name="clock" />近 30 天</span>
    </div>
    {options.error && <p role="alert">{errorMessage(options.error)}</p>}
    <div className="split-grid">
      <section className="card card-table">
        <div className="card-head"><div className="card-title"><Icon name="chart" />费用明细
          <span className="card-sub">按{groups[group]}</span></div>
          {costs.isFetching && <span className="chip outline">刷新中…</span>}</div>
        {costs.isPending && <Skeleton rows={4} />}
        {costs.error && <div className="card-pad"><p role="alert">{errorMessage(costs.error)}</p></div>}
        {report && report.groups.length === 0 && <div className="empty">
          <span className="empty-ico"><Icon name="wallet" /></span><div className="big">暂无费用记录</div>
        </div>}
        {!!report?.groups.length && <div className="tbl-wrap"><table className="stage-table">
          <thead><tr><th>分组</th><th className="r">调用</th><th className="r">输入 tokens</th><th className="r">输出 tokens</th>
            <th className="r">费用（元）</th><th>占比</th></tr></thead>
          <tbody>{report.groups.map(row => {
            const totalCost = Number(report.total.cost_cny)
            const share = totalCost > 0 ? Math.round(Number(row.cost_cny) / totalCost * 100) : 0
            return <tr key={row.key}>
              <td>{group === 'tier' ? <span className={'chip tier-' + row.key}>{tiers[row.key] || row.key}</span>
                : <span className="chip mono">{row.key}</span>}</td>
              <td className="num r">{number.format(row.model_calls)}</td>
              <td className="num r">{compact.format(row.prompt_tokens)}</td>
              <td className="num r">{compact.format(row.completion_tokens)}</td>
              <td className="num r">{money(row.cost_cny)}</td>
              <td><div className="cell-bar"><div className="meter"><span style={{ width: share + '%' }} /></div>
                <span className="num">{share}%</span></div></td>
            </tr>
          })}</tbody>
        </table></div>}
        <div className="list-foot">
          {report?.next_cursor && <button type="button" className="btn sm" onClick={() => setCursor(report.next_cursor)}>下一页</button>}
          {cursor && <button type="button" className="btn sm subtle" onClick={() => setCursor(null)}>返回首页</button>}
        </div>
      </section>
      <section className="card">
        <div className="card-head"><div className="card-title"><Icon name="wallet" />单轮预算</div></div>
        <div className="card-pad">{workspace ? <WorkspaceBudget key={workspace} workspace={workspace} /> :
          <div className="empty"><div className="big">选择工作区</div><p>选中工作区后可查看并调整单轮预算阈值。</p></div>}</div>
      </section>
    </div>
  </div>
}

function WorkspaceBudget({workspace}: {workspace: string}) {
  const client = useQueryClient()
  const key = ['workspace', workspace]
  const selected = useQuery({ queryKey: key, queryFn: () => workspaces.get(workspace) })
  const save = useMutation({
    mutationFn: ({version, warning, limit}: {version: number; warning: string; limit: string}) =>
      workspaces.patch(workspace, version, { turn_warn_cny: warning, turn_limit_cny: limit }),
    onSuccess: updated => { client.setQueryData(key, updated) },
    onError: error => {
      if (error instanceof HttpError && error.error.code === 'stale_version') {
        void client.invalidateQueries({ queryKey: key })
      }
    },
  })
  const item = selected.data
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!item || save.isPending) return
    const data = new FormData(event.currentTarget)
    save.mutate({ version: item.version, warning: String(data.get('turn_warn_cny')), limit: String(data.get('turn_limit_cny')) })
  }
  if (selected.isPending) return <Skeleton rows={3} />
  if (!item) return <p role="alert">{errorMessage(selected.error)}</p>
  return <form className="budget-form" key={item.version} onSubmit={submit}>
    <label className="field"><span>单轮预警（元）</span><input type="number" min="0" step="any" name="turn_warn_cny"
      required defaultValue={item.turn_warn_cny} /></label>
    <label className="field"><span>单轮硬上限（元）</span><input type="number" min="0" step="any" name="turn_limit_cny"
      required defaultValue={item.turn_limit_cny} /></label>
    <p className="tiny">超过预警值会在通知中心提醒，达到硬上限后当前轮次停止。</p>
    <button type="submit" className="btn primary" disabled={save.isPending}>保存预算</button>
    {save.isSuccess && <p role="status" className="tiny">预算已保存</p>}
    {save.isError && <p role="alert" className="tiny bad-text">{errorMessage(save.error)}</p>}
  </form>
}
