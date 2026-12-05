import { useEffect, useState } from 'react'
import { Icon } from './components/icons'
import { Members } from './pages/Members'
import { GlobalActions, Operations, SessionGate } from './pages/Operations'

const extra: Record<string,string> = {members:'成员',search:'搜索',notifications:'通知',cost:'预算与费用',audit:'审计日志',factors:'因子实验室',backtests:'策略回测'}
import { ReportCenter } from './pages/Reports'
import { PlansPage, SkillsPage } from './pages/Planning'
import { SettingsPage } from './pages/SettingsPage'
import { WorkspacePage } from './pages/WorkspacePage'
import { WorkspacesPage } from './pages/WorkspacesPage'
import { ToastHost } from './components/ui'
import { AutomationsPage } from './pages/Automations'

const NAV = [
  { id: 'workspaces', href: '#/workspaces', label: '工作区', en: 'Workspace', icon: 'grid' },
  { id: 'plans', href: '#/plans', label: '任务中心', en: 'Task Center', icon: 'play' },
  { id: 'extensions', href: '#/extensions', label: '技能中心', en: 'SkillHub', icon: 'cpu' },
  { id: 'drafts', href: '#/drafts', label: '研究成果', en: 'Research Results', icon: 'doc' },
  { id: 'approvals', href: '#/approvals', label: '待我确认', en: 'Pending Actions', icon: 'checkCircle' },
]

type Route = { key: string; id: string | null; query: URLSearchParams; nav: string; title: string; crumbs: string[] }

function parseHash(): Route {
  const raw = (location.hash || '').replace(/^#/, '') || '/workspaces'
  const qi = raw.indexOf('?')
  const path = qi >= 0 ? raw.slice(0, qi) : raw
  const query = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : '')
  const segs = path.split('/').filter(Boolean)
  const key = segs[0] || 'workspaces'
  if (key === 'extensions' && query.get('tab') === 'agents') {
    return {key:'extensions',id:null,query:new URLSearchParams(),nav:'extensions',title:'技能中心',crumbs:['技能中心']}
  }
  if (key === 'mcp' || key === 'datasets') {
    if (location.hash !== '#/settings?tab=gateway') location.replace('#/settings?tab=gateway')
    return { key: 'settings', id: null, query: new URLSearchParams('tab=gateway'), nav: 'settings', title: '设置', crumbs: ['设置'] }
  }
  let id: string | null
  try {
    id = segs[1] ? decodeURIComponent(segs[1]) : null
  } catch (error) {
    if (!(error instanceof URIError)) throw error
    return {key:'not-found', id:null, query, nav:'', title:'页面不存在', crumbs:['未找到']}
  }
  if (key === 'workspace' && id) return { key, id, query, nav: 'workspaces', title: '工作区', crumbs: ['工作区', id] }
  if (key === 'automations') return {key,id,query,nav:'plans',title:'定时任务',crumbs:['任务中心','定时任务']}
  if (key === 'approvals') return {key,id,query,nav:'approvals',title:'待我确认',crumbs:['待我确认']}
  if (key in extra) return {key,id,query,nav:key,title:extra[key],crumbs:[extra[key]]}
  if (key === 'settings') return { key, id, query, nav: 'settings', title: '设置', crumbs: ['设置'] }
  const nav = NAV.find((item) => item.id === key) ?? NAV[0]
  return { key: nav.id, id, query, nav: nav.id, title: nav.label, crumbs: [nav.label] }
}

export function App() {
  const [route, setRoute] = useState(parseHash)
  const [railOpen, setRailOpen] = useState(false)
  useEffect(() => {
    const update = () => setRoute(parseHash())
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  const page = route.key === 'not-found'
    ? <main className="page"><h1>页面不存在</h1><a href="#/workspaces">回到工作区</a></main>
    : route.key === 'workspace' && route.id
    ? <WorkspacePage id={route.id} threadId={route.query.get('thread')} />
    : route.key === 'settings' ? <SettingsPage query={route.query} />
      : route.key === 'plans' ? <PlansPage id={route.id} query={route.query}/>
      : route.key === 'automations' ? <AutomationsPage key={route.id} id={route.id} query={route.query}/>
      : route.key === 'extensions' ? <SkillsPage key={String(route.id)+route.query.get('tab')} name={route.id} query={route.query}/>
      : route.key === 'workspaces' ? <WorkspacesPage />
        : <ReportCenter key={route.key+'/'+route.id} approval={route.key==='approvals'} id={route.id}/>
  return <SessionGate><div className="app">
    <aside className={'rail' + (railOpen ? ' open' : '')} aria-label="主导航">
      <a className="brand" href="#/workspaces" aria-label="AlphaStation 首页">
        <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
        <span className="brand-text"><strong>AlphaStation</strong><small>金融投研工作台</small></span>
      </a>
      <div className="rail-scroll">
        <p className="rail-label">入口</p>
        <nav className="rail-nav">{NAV.map((item) =>
          <a key={item.id} href={item.href} data-nav={item.id} className={route.nav === item.id ? 'active' : undefined}>
            <span className="rail-ico"><Icon name={item.icon} /></span><span className="rail-txt">{item.label}</span>
            <span className="rail-en">{item.en}</span>
          </a>)}</nav>
        <p className="rail-label">系统</p>
        <nav className="rail-nav">
          <a href="#/settings" data-nav="settings" className={route.nav === 'settings' ? 'active' : undefined}>
            <span className="rail-ico"><Icon name="settings" /></span><span className="rail-txt">设置</span>
          </a>
        </nav>
      </div>
    </aside>
    <div className="main">
      <header className="topbar">
        <button className="icon-btn burger" type="button" aria-label="展开导航" onClick={() => setRailOpen((open) => !open)}><Icon name="menu" /></button>
        <div className="crumbs">{route.crumbs[1]
          ? <><a href="#/workspaces">{route.crumbs[0]}</a><span className="sep">/</span><strong>{route.crumbs[1]}</strong></>
          : <strong>{route.crumbs[0]}</strong>}</div>
        <GlobalActions/>
      </header>
      <div className="view">{route.key === "members" ? <Members/> : route.key in extra ? <Operations key={route.key} kind={route.key} query={route.query}/> : page}</div>
    </div>
    <ToastHost />
  </div></SessionGate>
}
