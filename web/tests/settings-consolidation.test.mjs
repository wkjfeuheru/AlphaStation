import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import { test } from 'node:test'
import { JSDOM } from 'jsdom'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createServer } from 'vite'

async function mounted(hash, role, check, connectors = [], cache = null) {
  const dom = new JSDOM('<div id="root"></div>', {url: 'http://localhost/' + hash})
  const keys = ['window', 'document', 'location', 'fetch', 'IS_REACT_ACT_ENVIRONMENT']
  const saved = Object.fromEntries(keys.map(k => [k, globalThis[k]]))
  const requests = []
  const total = {model_calls: 3, cost_cny: '6.00', prompt_tokens: 100, completion_tokens: 40}
  const fetch = async (path, options = {}) => {
    const url = new URL(path, 'http://localhost')
    requests.push(url)
    switch (url.pathname) {
      case '/api/v1/settings/models': return Response.json([])
      case '/api/v1/cost': return Response.json({
        groups: [{...total, key: 'fast'}], total,
        unknown: {count: 1, cost_cny: '1.00', ttl_hours: 24}, next_cursor: null,
      })
      case '/api/v1/audit-logs': return Response.json({items: [{
        id: 'row', action: 'workspace.update', actor_id: 'us_example',
        target_type: 'workspace', target_id: 'workspace-1', created_at: '2026-12-06T00:00:00Z',
      }], next_cursor: null})
      case '/readyz': return Response.json({checks: {postgres: 'ok', iwencai: 'ok'}})
      case '/api/v1/connectors': return Response.json({items: connectors, next_cursor:null})
      case '/api/v1/notifications/unread-count': return Response.json({count: 0})
      case '/api/v1/workspaces': return Response.json({items: cache ? [{id:'ws_example',name:'研究一组'}] : [], next_cursor: null})
      case '/api/v1/workspaces/ws_example/source-usage-policies/cache': {
        if (options.method === 'PATCH') {
          cache.saved = JSON.parse(options.body)
          cache.rule.ttl_seconds = cache.saved.ttl_seconds
          cache.rule.version++
          return Response.json({version:cache.rule.version})
        }
        return Response.json({items:[cache.rule], windows:{snapshot:5,bar:10,history:86400,adjusted:3600,financial:21600,profile:86400,news:60}})
      }
      default: return Response.json({items: [], snapshot_seq: 0, event_cursor: null})
    }
  }
  Object.assign(globalThis, {window: dom.window, document: dom.window.document,
    location: dom.window.location, IS_REACT_ACT_ENVIRONMENT: true, fetch})
  const server = await createServer({server: {middlewareMode: true, hmr: false, ws: false},
    appType: 'custom', optimizeDeps: {noDiscovery: true, include: []}})
  const client = new QueryClient({defaultOptions: {queries: {retry: false, staleTime: Infinity}}})
  client.setQueryData(['identity'], {account_enabled: true, user: {role}})
  const root = createRoot(document.getElementById('root'))
  try {
    const {App} = await server.ssrLoadModule('/src/App.tsx')
    await act(async () => root.render(createElement(QueryClientProvider, {client}, createElement(App))))
    for (let i = 0; i < 3; i++) await act(() => new Promise(resolve => setTimeout(resolve, 10)))
    await check(requests)
  } finally {
    await act(async () => root.unmount())
    client.clear()
    await server.close()
    dom.window.close()
    for (const [key, value] of Object.entries(saved)) value === undefined ? delete globalThis[key] : globalThis[key] = value
  }
}

test('old cost link opens the merged models tab and loads cost only once', async () => {
  await mounted('#/cost', 'admin', requests => {
    assert.equal(location.hash, '#/settings?group=system&tab=models')
    assert.equal(document.querySelector('[aria-label="系统设置"] [aria-selected="true"]').textContent, '模型与成本')
    for (const label of ['费用明细', '单轮预算', '全部可见工作区的未知用量']) {
      assert.ok(document.body.textContent.includes(label), label)
    }
    assert.equal(requests.filter(url => url.pathname === '/api/v1/cost').length, 1)
    assert.equal(document.querySelector('[data-nav="settings"]').className, 'active')
    assert.equal(document.querySelector('aside a[href="#/cost"]'), null)
  })
})

test('old audit link opens security settings and displays actor data for admin', async () => {
  await mounted('#/audit', 'admin', requests => {
    assert.equal(location.hash, '#/settings?group=system&tab=security')
    assert.ok(document.body.textContent.includes('安全策略'))
    assert.ok(document.body.textContent.includes('us_example'))
    assert.equal(requests.filter(url => url.pathname === '/api/v1/audit-logs').length, 1)
    assert.equal(document.querySelector('aside a[href="#/audit"]'), null)
  })
})

test('a member following the old audit link makes no audit request', async () => {
  await mounted('#/audit', 'member', requests => {
    assert.equal(location.hash, '#/settings?group=system&tab=security')
    assert.ok(document.body.textContent.includes('无审计日志权限'))
    assert.ok(![...document.querySelectorAll('[role="tab"]')].some(tab => tab.textContent === '安全与审计'))
    assert.equal(requests.filter(url => url.pathname === '/api/v1/audit-logs').length, 0)
  })
})


test('Iwencai settings display 25 tools and separate protocol health from live data acceptance', async () => {
  const tools = JSON.parse(readFileSync(new URL('../../src/finance_multiagent/application/sources/iwencai_tools.json', import.meta.url), 'utf8'))
  await mounted('#/settings?group=system&tab=gateway', 'admin', requests => {
    assert.equal(document.querySelectorAll('.conn-tools input[type="checkbox"]').length, 25)
    assert.ok(document.body.textContent.includes('协议可达'))
    assert.ok(document.body.textContent.includes('真实取数待验证'))
    assert.ok(!document.body.textContent.includes('financekb'))
    assert.ok(!document.body.textContent.includes('fuyao'))
    assert.equal(requests.filter(url => url.pathname === '/api/v1/connectors').length, 1)
  }, [{id:'iwencai', display_name:'同花顺问财', endpoint:'http://iwencai-mcp:8080/mcp',
       transport:'streamable_http', is_builtin:true, enabled:true, status:'ok', capabilities:[],
       enabled_tools:tools.map(t=>t.name), discovered_tools:tools.map(t=>({...t,input_schema:{type:'object'}}))}])
})


test('cache policy enables a workspace-scoped TTL and hides controls from members', async () => {
  const cache = {rule:{source:'iwencai',tool:'query_market_data',ttl_seconds:0,version:7,valid_until:'2028-01-01T00:00:00Z'}}
  const hash = '#/settings?group=system&tab=gateway'
  await mounted(hash,'admin',async () => {
    const button = [...document.querySelectorAll('button')].find(b=>b.textContent==='保存设置')
    const form = button.closest('form')
    const enabled = form.querySelector('input[type=checkbox]')
    assert.equal(enabled.checked,false)
    await act(async()=>enabled.click())
    const seconds = form.querySelector('input[type=number]')
    assert.equal(seconds.max, '86400')
    assert.equal(seconds.value,'300')
    await act(async()=>button.click())
    assert.deepEqual(cache.saved,{source:'iwencai',tool:'query_market_data',expected_version:7,ttl_seconds:300})
  },[],cache)
  await mounted(hash,'member',requests=>{
    assert.ok(!document.body.textContent.includes('查询结果缓存'))
    assert.ok(!requests.some(url=>url.pathname.endsWith('/source-usage-policies/cache')))
  },[],cache)
})
