import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Icon } from './components/icons'
import { Members } from './pages/Members'
import { Account, GlobalActions, Operations, SessionGate } from './pages/Operations'

import { SettingsPage } from './pages/SettingsPage'
import { WorkspacesPage } from './pages/WorkspacesPage'
import { workspaces } from './api'
import { usePagedList } from './components/pagination'
import { Brand, IconButton, Skeleton, ToastHost } from './components/ui'

const WorkspacePage = lazy(()=>import('./pages/WorkspacePage').then(m=>({default:m.WorkspacePage})))
const AutomationsPage = lazy(()=>import('./pages/Automations').then(m=>({default:m.AutomationsPage})))
const ReportCenter = lazy(()=>import('./pages/Reports').then(m=>({default:m.ReportCenter})))
const PlansPage = lazy(()=>import('./pages/Planning').then(m=>({default:m.PlansPage})))
const SkillsPage = lazy(()=>import('./pages/Planning').then(m=>({default:m.SkillsPage})))

const extra: Record<string,string> = {members:'成员',search:'搜索',notifications:'通知',factors:'因子实验室',backtests:'策略回测'}
const NAV = [
  { id: 'workspaces', label: '工作区', icon: 'grid' },
  { id: 'plans', label: '任务中心', icon: 'tasks' },
  { id: 'drafts', label: '研究成果', icon: 'doc' },
  { id: 'approvals', label: '待我确认', icon: 'checkCircle' },
  { id: 'extensions', label: '技能中心', icon: 'layers' },
]

function RecentWorkspaces({current}:{current:string|null}) {
  const {items} = usePagedList(['workspaces','active'], cursor => workspaces.list('active',cursor))
  const recent = [...items].sort((a,b) => Date.parse(b.last_activity_at)-Date.parse(a.last_activity_at)).slice(0,5)
  if (!recent.length) return null
  return <nav className="rail-nav recent" aria-label="最近工作区">
    <p className="rail-label">最近工作区</p>
    {recent.map(item => <a key={item.id} href={'#/workspace/'+item.id} title={item.name}
      aria-current={current===item.id?'page':undefined}>
      <Icon name={item.pinned?'bookmark':'folder'}/><span>{item.name}</span>
    </a>)}
  </nav>
}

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
  const settingsTab = key === 'cost' ? 'models' : key === 'audit' ? 'security' : null
  if (settingsTab) {
    const target = 'group=system&tab=' + settingsTab
    location.replace('#/settings?' + target)
    return { key: 'settings', id: null, query: new URLSearchParams(target), nav: 'settings', title: '设置', crumbs: ['设置'] }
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
  const [collapsed,setCollapsed] = useState(false)
  const menu = useRef<HTMLButtonElement>(null)
  const rail = useRef<HTMLElement>(null)
  const view = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const update = () => {
      setRoute(parseHash())
      setRailOpen(false)
    }
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  useEffect(()=>{document.title=route.title+' · AlphaStation'},[route.title])
  useEffect(()=>{ if(view.current) view.current.scrollTop=0 },[route.key,route.id])
  useLayoutEffect(()=>{
    if (!railOpen) return
    const opener=menu.current
    rail.current?.querySelector('a')?.focus()
    const close = () => setRailOpen(false)
    const onEscape = (event:KeyboardEvent) => {
      if (event.key==='Escape') close()
    }
    window.addEventListener('keydown',onEscape)
    const desktop = window.matchMedia('(min-width: 901px)')
    desktop.addEventListener('change',close)
    return () => {
      window.removeEventListener('keydown',onEscape)
      desktop.removeEventListener('change',close)
      opener?.focus()
    }
  },[railOpen])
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
  return <SessionGate><div className={'app'+(collapsed?' compact':'')}>
    {railOpen&&<div className="rail-backdrop" onClick={()=>setRailOpen(false)}/>}
    <aside ref={rail} id="navigation" className={'rail' + (railOpen ? ' open' : '')} aria-label="主导航"
      onClick={event=>{if((event.target as Element).closest('a'))setRailOpen(false)}}>
      <div className="rail-brand">
        <a href="#/workspaces" aria-label="AlphaStation 首页"><Brand/></a>
        <IconButton icon="x" label="关闭导航" className="icon-btn mobile-toggle" onClick={()=>setRailOpen(false)}/>
      </div>
      <div className="rail-scroll">
        <nav className="rail-nav" aria-label="投研导航">
          <p className="rail-label">投研导航</p>
          {NAV.map(item=><a key={item.id} href={'#/'+item.id} data-nav={item.id} title={item.label} aria-label={item.label}
            aria-current={route.nav===item.id?'page':undefined} className={route.nav===item.id?'active':undefined}>
            <Icon name={item.icon}/><span>{item.label}</span>
          </a>)}
        </nav>
        <RecentWorkspaces current={route.key==='workspace'?route.id:null}/>
      </div>
      <nav className="rail-nav">
        <a href="#/settings" data-nav="settings" className={route.nav==='settings'?'active':undefined}
          title="设置" aria-label="设置" aria-current={route.nav==='settings'?'page':undefined}>
          <Icon name="settings"/><span>设置</span>
        </a>
      </nav>
      <Account/>
    </aside>
    <div className="main" inert={railOpen}>
      <header className="topbar">
        <button className="icon-btn mobile-toggle" type="button" ref={menu} aria-label="展开导航"
          aria-expanded={railOpen} aria-controls="navigation" onClick={()=>setRailOpen(true)}><Icon name="menu"/></button>
        <IconButton icon="panel" className="icon-btn desktop-toggle" label={collapsed?'展开导航':'收起导航'}
          aria-expanded={!collapsed} aria-controls="navigation" onClick={()=>setCollapsed(!collapsed)}/>
        <div className="crumbs">{route.crumbs[1]
          ? <><a href={'#/'+route.nav}>{route.crumbs[0]}</a><Icon name="chevronRight"/>
              <strong>{route.key==='workspace'?'研究对话':route.crumbs[1]}</strong></>
          : <strong>{route.title}</strong>}</div>
        <GlobalActions/>
      </header>
      <div className="view" ref={view}>
        <Suspense fallback={<section className="card"><Skeleton rows={6}/></section>}>
          {route.key === "members" ? <Members/> : route.key in extra ? <Operations key={route.key} kind={route.key} query={route.query}/> : page}
        </Suspense>
      </div>
    </div>
    <ToastHost />
  </div></SessionGate>
}
