import { FormEvent, ReactNode, useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Icon } from '../components/icons'
import { MarketWave } from '../components/MarketWave'
import { Brand, IconButton, Skeleton, toast } from '../components/ui'
import { api, errorMessage, HttpError, Page, setCsrf } from '../api'
import { useEventChannel } from '../api/researchEvents'

const noticeEvents=['notification.created','notification.updated','session.expired'] as const

const root = '/api/v1'
type Identity = { user: { display_name: string; role: string }; csrf_token?: string; account_enabled: boolean }
type Notice = { id: string; title: string; body: string; href: string; read_at?: string }
type Hit = { id: string; title: string; href: string; scope: string }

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
  const [loggingIn,setLoggingIn]=useState(false)
  async function login(e:FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if(loggingIn)return
    setLoggingIn(true)
    const form=new FormData(e.currentTarget)
    try {
      await api(root+'/auth/login',{method:'POST',body:JSON.stringify({email:form.get("email"), password:form.get("password")})})
      setMessage('')
      await me.refetch()
    } catch(err){setMessage(errorMessage(err))} finally {setLoggingIn(false)}
  }
  if(me.isPending)return <main className="login-page"><section className="card card-pad login-loading" style={{width:'min(420px,100%)'}}>
    <div className="sk sk-line" style={{width:'46%',height:'18px'}}/><div className="sk sk-line" style={{width:'72%'}}/><div className="sk sk-line" style={{width:'60%'}}/>
    <span>正在读取账号…</span></section></main>
  if(me.error instanceof HttpError && me.error.status===401)return <main className="login-page">
    <div className="login-card">
      <section className="login-brand" aria-hidden="true">
        <Brand/>
        <MarketWave/>
        <h2>AI 金融投研工作台</h2>
        <ul className="login-points">
          <li><span className="li-ico"><Icon name="tasks"/></span>规划研究任务，跟踪多智能体执行进度</li>
          <li><span className="li-ico"><Icon name="book"/></span>从研究结论回溯数据来源与计算依据</li>
          <li><span className="li-ico"><Icon name="shield"/></span>复核研究成果，确认交付版本</li>
        </ul>
        <div className="login-foot">ALPHASTATION · LOCAL DEPLOYMENT</div>
      </section>
      <form className="login-form" onSubmit={login}>
        <h1>登录投研工作台</h1>
        <p className="login-sub">使用本机账号继续访问工作区、研究任务与草稿。</p>
        <label className="field"><span>邮箱</span><input name="email" type="email" required autoComplete="username"/></label>
        <label className="field"><span>密码</span><input name="password" type="password" required autoComplete="current-password"/></label>
        <button className="btn primary" disabled={loggingIn}>{loggingIn?'正在登录…':'登录'}</button>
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

export function Account() {
  const me = useQueryClient().getQueryData<Identity>(['identity'])
  const name = me?.user?.display_name || '本地用户'
  const role = me?.user?.role || ''
  const roles:Record<string,string> = {admin:'管理员',approver:'审批人',researcher:'研究员',viewer:'只读成员',analyst:'分析师'}
  async function logout(){
    try {
      await api(root+'/auth/logout',{method:'POST'})
      setCsrf(null)
      location.reload()
    } catch(error) {toast(errorMessage(error),'error')}
  }
  return <div className="account">
    <span className="avatar" aria-hidden="true">{name.slice(0,1).toUpperCase()}</span>
    <div className="grow"><strong>{name}</strong><small>{roles[role]||role}</small></div>
    {me?.account_enabled&&<IconButton label="退出登录" icon="logout" onClick={logout}/>}
  </div>
}

export function GlobalActions() {
  const client=useQueryClient()
  const [q,setQ]=useState('')
  const count=useQuery({queryKey:['notices','count'],queryFn:()=>api<{count:number}>(root+'/notifications/unread-count')})
  const ready=useQuery({queryKey:['readyz-topbar'],queryFn:async()=>{
    const response=await fetch('/readyz',{cache:'no-store'})
    const body=await response.json()
    return {checks:body.checks as Record<string,string>, checked:response.headers.get('Last-Modified')}
  },refetchInterval:30000})
  const search=useRef<HTMLInputElement>(null)
  useEffect(()=>{
    function shortcut(e:KeyboardEvent){
      if(!(e.metaKey||e.ctrlKey)||e.key.toLowerCase()!=='k'||document.querySelector('dialog[open],.rail.open'))return
      e.preventDefault()
      if(search.current?.offsetWidth) search.current.select()
      else location.hash='/search'
    }
    window.addEventListener('keydown',shortcut)
    return ()=>window.removeEventListener('keydown',shortcut)
  },[])
  useEventChannel(root+'/notifications/events',root+'/notifications/snapshot',noticeEvents,{
    onSnapshot:snapshot=>{const value=snapshot as typeof snapshot&{unread_count?:number}
      if(typeof value.unread_count==='number')client.setQueryData(['notices','count'],{count:value.unread_count})},
    onReconnect:()=>void client.invalidateQueries({queryKey:['notices']}),
    onFrame:type=>{if(type==='session.expired')window.dispatchEvent(new Event('session-expired'))
      else void client.invalidateQueries({queryKey:['notices']})},
  })
  const state=(raw?:string)=>ready.isPending?'checking':raw==='ok'?'ok':raw==='unconfigured'?'degraded':'down'
  const iwencai=state(ready.data?.checks?.iwencai)
  const checked=ready.data?.checked ? " · 最近检测 "+new Date(ready.data.checked).toLocaleTimeString() : ""
  const unread=count.data?.count||0
  return <div className="global-actions">
    <a className="icon-btn small-search" href="#/search" aria-label="搜索"><Icon name="search"/></a>
    <form className="global-search" role="search" onSubmit={e=>{e.preventDefault();if(q.trim().length>=2)location.hash='/search?q='+encodeURIComponent(q.trim())}}>
      <Icon name="search"/>
      <input ref={search} aria-label="全局搜索" placeholder="搜索工作区、任务、成果" minLength={2} required value={q} onChange={e=>setQ(e.target.value)}/>
      <kbd>Ctrl K</kbd>
    </form>
    <a className={'gw-chip '+iwencai} href="#/settings?tab=gateway" title={"问财 MCP 协议状态；真实取数待验证"+checked}>问财 {iwencai==='ok'?'协议可达':GATEWAY_LABEL[iwencai]}</a>
    <a className="icon-btn notif" href="#/notifications" aria-label={unread?`通知，${unread} 条未读`:'通知'} title="通知中心">
      <Icon name="bell"/>{unread>0&&<span className="dot-badge"/>}</a>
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

const SCOPES: Record<string,string> = { workspace:'工作区', plans:'研究', threads:'会话', files:'文件', results:'成果' }
const SCOPE_ICONS: Record<string,string> = { workspace:'folder', plans:'play', threads:'activity', files:'file', results:'doc' }

const PAGE_META: Record<string,{eyebrow:string;title:string;sub:string;icon:string}> = {
  search:{eyebrow:'检索',title:'全局搜索',sub:'在整个投研工作台中检索工作区、研究计划、线程与文件。',icon:'search'},
  notifications:{eyebrow:'提醒',title:'通知',sub:'审批请求、任务失败与系统事件的提醒汇总。',icon:'bell'},
  factors:{eyebrow:'研究工具 · 预览',title:'因子实验室',sub:'因子定义、实验维度与评价指标的规划视图。',icon:'cpu'},
  backtests:{eyebrow:'研究工具 · 预览',title:'策略回测',sub:'策略参数、交易假设与结果指标的规划视图。',icon:'chart'},
}

export function Operations({kind,query}:{kind:string;query:URLSearchParams}){
  const term=query.get('q')||''
  const [draft,setDraft]=useState(term)
  useEffect(()=>{setDraft(term)},[term])
  const hits=useQuery({queryKey:['search',term],enabled:kind==='search'&&term.length>=2,queryFn:()=>api<{items:Hit[]}>(root+'/search?q='+encodeURIComponent(term))})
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
