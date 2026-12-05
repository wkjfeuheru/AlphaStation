import { FormEvent, ReactNode, useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Icon } from '../components/icons'
import { Skeleton } from '../components/ui'
import { api, errorMessage, HttpError, Page, setCsrf, workspaces } from '../api'
import { useEventChannel } from '../api/researchEvents'

const noticeEvents=['notification.created','notification.updated','session.expired'] as const

const root = '/api/v1'
type Identity = { user: { display_name: string; role: string }; csrf_token?: string; account_enabled: boolean }
type Notice = { id: string; title: string; body: string; href: string; read_at?: string }
type Hit = { id: string; title: string; href: string; scope: string }

const num = (value: number | string | undefined) => Number(value || 0).toLocaleString('zh-CN')
const compact = (value: number | string | undefined) =>
  Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 }).format(Number(value || 0))
const cny = (value: number | string | undefined) => {
  const n = Number(value || 0)
  return n > 0 && n < 0.01 ? n.toFixed(4) : n.toFixed(2)
}
const when = (value: string) => {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

export function SessionGate({children}: {children: ReactNode}) {
  const client = useQueryClient()
  const me = useQuery({queryKey:['identity'], queryFn:async()=>{
    const identity = await api<Identity>(root+'/auth/me')
    setCsrf(identity.csrf_token)
    return identity
  }, retry:false})
  const [message,setMessage]=useState('')
  useEffect(()=>{
    const expire=()=>{setCsrf(null);client.clear();void client.invalidateQueries({queryKey:['identity']});location.reload()}
    window.addEventListener('session-expired',expire)
    return ()=>window.removeEventListener('session-expired',expire)
  },[client])
  async function login(e:FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form=new FormData(e.currentTarget)
    try {
      await api(root+'/auth/login',{method:'POST',body:JSON.stringify({email:form.get("email"), password:form.get("password")})})
      setMessage('')
      await me.refetch()
    } catch(err){setMessage(errorMessage(err))}
  }
  if(me.isPending)return <main className="login-page"><section className="card card-pad login-loading" style={{width:'min(420px,100%)'}}>
    <div className="sk sk-line" style={{width:'46%',height:'18px'}}/><div className="sk sk-line" style={{width:'72%'}}/><div className="sk sk-line" style={{width:'60%'}}/>
    <span>正在读取账号…</span></section></main>
  if(me.error instanceof HttpError && me.error.status===401)return <main className="login-page">
    <div className="login-card">
      <section className="login-brand" aria-hidden="true">
        <span className="brand"><span className="brand-mark"><i/><i/><i/></span>
          <span className="brand-text"><strong>AlphaStation</strong><small>金融投研工作台</small></span></span>
        <h2>从数据获取到终稿交付，研究过程全程可追踪。</h2>
        <ul className="login-points">
          <li><span className="li-ico"><Icon name="play"/></span>任务中心编排研究计划，分阶段轨迹实时可见</li>
          <li><span className="li-ico"><Icon name="doc"/></span>草稿数字逐条引用，来源与口径可回溯</li>
          <li><span className="li-ico"><Icon name="shield"/></span>审批与审计保障每一次交付合规</li>
        </ul>
        <div className="login-foot">ALPHASTATION · LOCAL DEPLOYMENT</div>
      </section>
      <form className="login-form" onSubmit={login}>
        <h1>登录投研工作台</h1>
        <p className="login-sub">使用本机账号继续访问工作区、研究任务与草稿。</p>
        <label className="field"><span>邮箱</span><input name="email" type="email" required autoComplete="username"/></label>
        <label className="field"><span>密码</span><input name="password" type="password" required autoComplete="current-password"/></label>
        <button className="btn primary">登录</button>
        {message&&<p className="notice red" role="alert">{message}</p>}
        <div className="login-meta"><Icon name="info"/>账号由本机管理员创建，凭证仅保存在本地部署</div>
      </form>
    </div>
  </main>
  if(me.error)return <main className="login-page"><section className="card card-pad" style={{width:'min(420px,100%)'}}>
    <div className="notice red"><Icon name="alert"/><span>{errorMessage(me.error)}</span></div>
    <button className="btn primary" style={{marginTop:'14px'}} onClick={()=>me.refetch()}>重试</button></section></main>
  return <>{children}</>
}

const GATEWAY_LABEL: Record<string,string> = { ok:'正常', degraded:'待配置', down:'异常', checking:'检测中' }

export function GlobalActions() {
  const client=useQueryClient()
  const [q,setQ]=useState('')
  const count=useQuery({queryKey:['notices','count'],queryFn:()=>api<{count:number}>(root+'/notifications/unread-count')})
  const ready=useQuery({queryKey:['readyz-topbar'],queryFn:async()=>{
    const response=await fetch('/readyz',{cache:'no-store'})
    const body=await response.json()
    return {checks:body.checks as Record<string,string>, checked:response.headers.get('Last-Modified')}
  },refetchInterval:30000})
  const me=client.getQueryData<Identity>(['identity'])
  useEventChannel(root+'/notifications/events',root+'/notifications/snapshot',noticeEvents,{
    onSnapshot:snapshot=>{const value=snapshot as typeof snapshot&{unread_count?:number}
      if(typeof value.unread_count==='number')client.setQueryData(['notices','count'],{count:value.unread_count})},
    onReconnect:()=>void client.invalidateQueries({queryKey:['notices']}),
    onFrame:type=>{if(type==='session.expired')window.dispatchEvent(new Event('session-expired'))
      else void client.invalidateQueries({queryKey:['notices']})},
  })
  const state=(raw?:string)=>ready.isPending?'checking':raw==='ok'?'ok':raw==='unconfigured'?'degraded':'down'
  const fuyao=state(ready.data?.checks.data_gateway)
  const knowledge=state(ready.data?.checks.knowledge)
  const checked=ready.data?.checked ? " · 最近检测 "+new Date(ready.data.checked).toLocaleTimeString() : ""
  const unread=count.data?.count||0
  return <div className="global-actions">
    <form className="global-search" role="search" onSubmit={e=>{e.preventDefault();if(q.trim().length>=2)location.hash='/search?q='+encodeURIComponent(q.trim())}}>
      <Icon name="search"/>
      <input aria-label="全局搜索" placeholder="搜索工作区、任务、文件和成果" minLength={2} required value={q} onChange={e=>setQ(e.target.value)}/>
    </form>
    <a className={'gw-chip '+fuyao} href="#/settings?tab=gateway" title={"同花顺 fuyao 数据网关"+checked}>fuyao {GATEWAY_LABEL[fuyao]}</a>
    <a className={'gw-chip '+knowledge} href="#/settings?tab=gateway" title={"financekb 知识库"+checked}>financekb {GATEWAY_LABEL[knowledge]}</a>
    <a className="icon-btn bordered notif" href="#/notifications" aria-label={unread?`通知，${unread} 条未读`:'通知'} title="通知中心">
      <Icon name="bell"/>{unread>0&&<span className="dot-badge"/>}</a>
    {me?.account_enabled&&<button className="icon-btn" aria-label="退出登录" title="退出登录" onClick={async()=>{await api(root+'/auth/logout',{method:'POST'});setCsrf(null);location.reload()}}><Icon name="logout"/></button>}
  </div>
}

function Notices(){
  const client=useQueryClient()
  const [cursor,setCursor]=useState('')
  const q=useQuery({queryKey:['notices','list',cursor],queryFn:()=>api<Page<Notice>>(root+'/notifications?cursor='+cursor)})
  const [err,setErr]=useState('')
  const count=useQuery({queryKey:['notices','count'],queryFn:()=>api<{count:number}>(root+'/notifications/unread-count')})
  async function mark(id?:string){
    try{await api(root+'/notifications/read',{method:'POST',body:JSON.stringify(id?{ids:[id]}:{all:true})});await client.invalidateQueries({queryKey:['notices']})}
    catch(e){setErr(errorMessage(e))}
  }
  return <section className="card card-table">
    <div className="card-head"><div className="card-title"><Icon name="bell"/>全部通知
      {!!count.data?.count&&<span className="card-sub">{count.data.count} 条未读</span>}</div>
      <button className="btn sm subtle" disabled={!count.data?.count} onClick={()=>mark()}>全部标为已读</button></div>
    {q.isPending&&<Skeleton rows={5}/>}
    {q.data&&!q.data.items.length&&<div className="empty"><span className="empty-ico"><Icon name="bell"/></span>
      <div className="big">暂无通知</div><p>研究交付、待处理事项及所需文件的生成结果会出现在这里。</p></div>}
    {!!q.data?.items.length&&<div className="notif-list">{q.data.items.map(n=><div key={n.id} className={'notif-item'+(n.read_at?'':' unread')}>
      {n.read_at?<span className="ni-ico"><Icon name="bell"/></span>:<span className="ni-unread" aria-label="未读"/>}
      <div className="ni-main"><a className="ni-t" href={n.href} onClick={()=>mark(n.id)}>{n.title}</a><div className="ni-d">{n.body}</div></div>
      <div className="ni-actions">{n.read_at?<span className="chip outline">已读</span>:<button className="btn xs subtle" onClick={()=>mark(n.id)}>标为已读</button>}</div>
    </div>)}</div>}
    {(err||q.error)&&<div className="card-pad"><div className="notice red" role="alert"><Icon name="alert"/><span>{err||errorMessage(q.error)}</span></div></div>}
    <div className="list-foot">{q.data?.next_cursor&&<button className="btn sm" onClick={()=>setCursor(q.data!.next_cursor!)}>下一页</button>}
      {cursor&&<button className="btn sm subtle" onClick={()=>setCursor('')}>返回首页</button>}</div>
  </section>
}

type Cost = { key: string; model_calls: number; cost_cny: string; prompt_tokens: number; completion_tokens: number }
const GROUP_NAMES: Record<string,string> = { tier:'模型档位', plan:'研究计划', workspace:'工作区' }
const TIERS: Record<string,string> = { fast:'快速档', standard:'标准档', strong:'强推理档' }

function Spend(){
  const [ws,setWs]=useState(''),[group,setGroup]=useState('tier'),[note,setNote]=useState('')
  const options=useQuery({queryKey:['ops','workspaces'],queryFn:()=>workspaces.list()})
  const selected=useQuery({queryKey:['workspace',ws],enabled:!!ws,queryFn:()=>workspaces.get(ws)})
  const costs=useQuery({queryKey:['ops','cost',ws,group],queryFn:()=>api<{groups:Cost[];total:Cost}>(root+'/cost?group_by='+group+(ws?'&workspace_id='+ws:''))})
  async function save(e:FormEvent<HTMLFormElement>){
    e.preventDefault()
    if(!selected.data)return
    const form=new FormData(e.currentTarget)
    try{await workspaces.patch(ws,selected.data.version,{turn_warn_cny:form.get("turn_warn_cny"),turn_limit_cny:form.get("turn_limit_cny")})
      await selected.refetch();setNote('预算已保存')}catch(err){setNote(errorMessage(err))}
  }
  const total=costs.data?.total
  const groups=costs.data?.groups||[]
  const maxCost=Math.max(...groups.map(r=>Number(r.cost_cny)),0.0001)
  return <>
    <div className="stat-grid">
      <div className="stat"><div className="k">近 30 天调用<span className="ico"><Icon name="activity"/></span></div><div className="v">{total?num(total.model_calls):'—'}<small>次</small></div></div>
      <div className="stat"><div className="k">费用合计<span className="ico"><Icon name="wallet"/></span></div><div className="v">¥ {total?cny(total.cost_cny):'—'}<small>元</small></div></div>
      <div className="stat"><div className="k">输入 tokens<span className="ico"><Icon name="chart"/></span></div><div className="v">{total?compact(total.prompt_tokens):'—'}</div></div>
      <div className="stat"><div className="k">输出 tokens<span className="ico"><Icon name="chart"/></span></div><div className="v">{total?compact(total.completion_tokens):'—'}</div></div>
    </div>
    <div className="filterbar">
      <label className="field-inline">
        <span>工作区</span>
        <select value={ws} onChange={e=>{setWs(e.target.value);setNote('')}}>
          <option value="">全部可见工作区</option>{options.data?.items.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}</select>
      </label>
      <div className="seg" role="tablist" aria-label="费用分组">
        {Object.entries(GROUP_NAMES).map(([key,label])=><button key={key} role="tab" aria-selected={group===key} onClick={()=>setGroup(key)}>{label}</button>)}
      </div>
      <span className="chip outline"><Icon name="clock"/>近 30 天</span>
    </div>
    <div className="split-grid">
      <section className="card card-table">
        <div className="card-head"><div className="card-title"><Icon name="chart"/>费用明细<span className="card-sub">按{GROUP_NAMES[group]}</span></div>
          {costs.isFetching&&<span className="chip outline">刷新中…</span>}</div>
        {costs.isPending&&<Skeleton rows={4}/>}
        {!!groups.length&&<div className="tbl-wrap"><table className="stage-table">
          <thead><tr><th>分组</th><th className="r">调用</th><th className="r">输入 tokens</th><th className="r">输出 tokens</th><th className="r">费用（元）</th><th>占比</th></tr></thead>
          <tbody>{groups.map(r=>{
            const share=total&&Number(total.cost_cny)>0?Math.round(Number(r.cost_cny)/Number(total.cost_cny)*100):0
            return <tr key={r.key}>
              <td>{group==='tier'?<span className={'chip tier-'+r.key}>{TIERS[r.key]||r.key}</span>:<span className="chip mono">{r.key}</span>}</td>
              <td className="num r">{num(r.model_calls)}</td><td className="num r">{compact(r.prompt_tokens)}</td>
              <td className="num r">{compact(r.completion_tokens)}</td><td className="num r">{cny(r.cost_cny)}</td>
              <td><div className="cell-bar"><div className="meter"><span className={Number(r.cost_cny)===maxCost&&groups.length>1?'amber':''} style={{width:Math.max(share,2)+'%'}}/></div><span className="num">{share}%</span></div></td>
            </tr>})}</tbody>
          {total&&<tfoot><tr><td>合计</td><td className="num r">{num(total.model_calls)}</td><td className="num r">{compact(total.prompt_tokens)}</td>
            <td className="num r">{compact(total.completion_tokens)}</td><td className="num r">{cny(total.cost_cny)}</td><td/></tr></tfoot>}
        </table></div>}
        {costs.data&&!groups.length&&<div className="empty"><span className="empty-ico"><Icon name="wallet"/></span><div className="big">暂无费用记录</div><p>发起研究任务后，模型调用开销会按分组汇总在这里。</p></div>}
        {costs.error&&<div className="card-pad"><div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(costs.error)}</span></div></div>}
      </section>
      <section className="card">
        <div className="card-head"><div className="card-title"><Icon name="wallet"/>单轮预算</div>
          {selected.data&&<span className="chip outline">{selected.data.name}</span>}</div>
        <div className="card-pad">
          {!ws&&<div className="empty" style={{padding:'26px 8px'}}><span className="empty-ico amber"><Icon name="wallet"/></span>
            <div className="big">选择工作区</div><p>选中工作区后可查看并调整单轮预算阈值。</p></div>}
          {ws&&selected.isPending&&<Skeleton rows={3}/>}
          {selected.data&&<form className="budget-form" key={ws+'-'+selected.data.version} onSubmit={save}>
            <label className="field"><span>单轮预警（元）</span><input type="number" min="0" step="any" name="turn_warn_cny" required defaultValue={selected.data.turn_warn_cny}/></label>
            <label className="field"><span>单轮硬上限（元）</span><input type="number" min="0" step="any" name="turn_limit_cny" required defaultValue={selected.data.turn_limit_cny}/></label>
            <p className="tiny">超过预警值会在通知中心提醒；达到硬上限后当前轮次停止。</p>
            <button className="btn primary">保存预算</button>
            <p aria-live="polite" className={note&&note!=='预算已保存'?'tiny bad-text':'tiny'}>{note}</p>
          </form>}
          {(options.error||selected.error)&&<div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(options.error||selected.error)}</span></div>}
        </div>
      </section>
    </div>
  </>
}

const SCOPES: Record<string,string> = { workspace:'工作区', plans:'研究', threads:'会话', files:'文件', results:'成果' }
const SCOPE_ICONS: Record<string,string> = { workspace:'folder', plans:'play', threads:'activity', files:'file', results:'doc' }

const PAGE_META: Record<string,{eyebrow:string;title:string;sub:string;icon:string}> = {
  search:{eyebrow:'检索',title:'全局搜索',sub:'在整个投研工作台中检索工作区、研究计划、线程与文件。',icon:'search'},
  notifications:{eyebrow:'提醒',title:'通知',sub:'审批请求、任务失败与系统事件的提醒汇总。',icon:'bell'},
  cost:{eyebrow:'用量与治理',title:'预算与费用',sub:'追踪模型调用开销，按档位、计划或工作区查看明细并设置单轮预算。',icon:'wallet'},
  audit:{eyebrow:'合规',title:'审计日志',sub:'关键操作留痕，用于合规追溯与问题排查。',icon:'shield'},
  factors:{eyebrow:'研究工具 · 预览',title:'因子实验室',sub:'因子定义、实验维度与评价指标的规划视图。',icon:'cpu'},
  backtests:{eyebrow:'研究工具 · 预览',title:'策略回测',sub:'策略参数、交易假设与结果指标的规划视图。',icon:'chart'},
}

export function Operations({kind,query}:{kind:string;query:URLSearchParams}){
  const term=query.get('q')||''
  const [draft,setDraft]=useState(term)
  const [cursor,setCursor]=useState('')
  const hits=useQuery({queryKey:['search',term],enabled:kind==='search'&&term.length>=2,queryFn:()=>api<{items:Hit[]}>(root+'/search?q='+encodeURIComponent(term))})
  const audit=useQuery({queryKey:['audit',cursor],enabled:kind==='audit',retry:false,queryFn:()=>api<Page<{id:string;actor_id:string;action:string;target_id:string;created_at:string}>>(root+'/audit-logs?cursor='+cursor)})
  const meta=PAGE_META[kind]||PAGE_META.search
  return <main className="page">
    <header className="page-head"><div><div className="eyebrow"><Icon name={meta.icon}/>{meta.eyebrow}</div><h1>{meta.title}</h1>
      <div className="head-sub">{meta.sub}</div></div>
      {(kind==='factors'||kind==='backtests')&&<div className="page-actions"><span className="chip amber">P0 只读预览</span></div>}</header>
    {kind==='search'&&<>
      <form className="filterbar" role="search" onSubmit={e=>{e.preventDefault();if(draft.trim().length>=2)location.hash='#/search?q='+encodeURIComponent(draft.trim())}}>
        <div className="search-input" style={{flex:'1 1 320px'}}><Icon name="search"/><input aria-label="搜索关键词" placeholder="输入工作区、任务、线程或文件名" minLength={2} value={draft} onChange={e=>setDraft(e.target.value)}/></div>
        <button className="btn primary" disabled={draft.trim().length<2}>搜索</button>
        {term&&<span className="chip outline">“{term}”</span>}
      </form>
      <section className="card card-table">
        {term.length<2&&<div className="empty"><span className="empty-ico"><Icon name="search"/></span><div className="big">开始搜索</div><p>输入至少 2 个字符，即可检索工作区、研究计划、线程与文件。</p></div>}
        {term.length>=2&&hits.isPending&&<Skeleton rows={5}/>}
        {!!hits.data?.items.length&&hits.data.items.map(h=><a className="stage-row" key={h.id} href={h.href}>
          <span className="row-ico"><Icon name={SCOPE_ICONS[h.scope]||'file'}/></span><span className="grow">{h.title}</span>
          <span className="chip outline">{SCOPES[h.scope]||h.scope}</span></a>)}
        {term.length>=2&&hits.data&&!hits.data.items.length&&<div className="empty"><span className="empty-ico"><Icon name="search"/></span>
          <div className="big">未找到与“{term}”相关的结果</div><p>尝试更换关键词，或缩短搜索范围。</p></div>}
        {hits.error&&<div className="card-pad"><div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(hits.error)}</span></div></div>}
      </section>
    </>}
    {kind==='notifications'&&<Notices/>}
    {kind==='cost'&&<Spend/>}
    {kind==='audit'&&<section className="card card-table">
      <div className="card-head"><div className="card-title"><Icon name="shield"/>操作留痕{!!audit.data?.items.length&&<span className="card-sub">{audit.data.items.length} 条</span>}</div></div>
      {audit.isPending&&<Skeleton rows={5}/>}
      {!!audit.data?.items.length&&<div className="tbl-wrap"><table className="stage-table">
        <thead><tr><th>时间</th><th>操作</th><th>操作者</th><th>对象</th></tr></thead>
        <tbody>{audit.data.items.map(r=><tr key={r.id}>
          <td className="num">{when(r.created_at)}</td><td><span className="chip mono">{r.action}</span></td>
          <td className="num">{r.actor_id}</td><td className="sub num">{r.target_id||'—'}</td></tr>)}</tbody></table></div>}
      {audit.data&&!audit.data.items.length&&<div className="empty"><span className="empty-ico"><Icon name="shield"/></span><div className="big">暂无审计记录</div><p>成员管理、审批与配置变更等操作会记录在这里。</p></div>}
      {audit.error&&<div className="card-pad"><div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(audit.error)}</span></div></div>}
      <div className="list-foot">{audit.data?.next_cursor&&<button className="btn sm" onClick={()=>setCursor(audit.data!.next_cursor!)}>下一页</button>}
        {cursor&&<button className="btn sm subtle" onClick={()=>setCursor('')}>返回首页</button>}</div>
    </section>}
    {(kind==='factors'||kind==='backtests')&&<>
      <div className="notice amber mb-16"><Icon name="info"/><span><strong>P0 只读预览</strong>：参数配置与运行能力将在后续版本开放，当前仅展示规划字段。</span></div>
      <section className="def-grid">{(kind==='factors'?[['价值、动量、质量','因子类型覆盖基本面与量价维度，统一口径入库。'],
        ['样本区间、标的池、因子暴露','按研究目标切片，支持分层与中性化处理。'],['IC、分层收益与换手率','以 IC 与分层收益评估有效性，跟踪换手成本。']]:
        [['标的池、调仓规则、起止日期','策略输入完整声明，保证实验可复现。'],['手续费、滑点与基准','交易假设显式建模，贴近真实成本。'],
        ['累计收益、回撤与波动率','结果指标对齐风险收益，支持基准对比。']]).map(([title,desc],i)=><div className="def-card card" key={title}>
          <div className="msec-title"><Icon name={i===0?'folder':i===1?'settings':'chart'}/>{title}</div>
          <p className="tiny">{desc}</p></div>)}</section>
    </>}
  </main>
}
