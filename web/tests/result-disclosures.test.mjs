import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFileSync } from 'node:fs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createServer } from 'vite'

test('tool approval shows the frozen arguments and explicit approval choices', async () => {
  const server=await createServer({server:{middlewareMode:true,hmr:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  const client=new QueryClient()
  try {
    const {DeliveryActions}=await server.ssrLoadModule('/src/pages/ResearchResults.tsx')
    client.setQueryData(['delivery','action','pa_tool'],{id:'pa_tool',kind:'tool_approval',plan_id:'pl_test',status:'pending',
      version:1,title:'研究',tool:'write',arguments:{path:'report.md',content:'42'},available_actions:['approve_tool','reject_tool']})
    const html=renderToStaticMarkup(createElement(QueryClientProvider,{client},createElement(DeliveryActions,{actionId:'pa_tool'})))
    for(const text of ['确认工具调用','report.md','批准本次调用','拒绝本次调用'])assert.ok(html.includes(text),text)
    assert.ok(!html.includes('#/drafts/undefined'))
  }finally{client.clear();await server.close()}
})

test('full result view discloses the assumptions and limits of the selected version', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom', optimizeDeps: { noDiscovery: true, include: [] } })
  const client = new QueryClient()
  globalThis.location = { hash: '#/drafts/rv_example' }
  try {
    const { ResultDetail } = await server.ssrLoadModule('/src/pages/ResearchResults.tsx')
    const id = 'rv_example'
    const body = JSON.parse(readFileSync(new URL('../../tests/fixtures/disclosed-result.json', import.meta.url), 'utf8'))
    const record = { id, title: '研究结果', version: 3, delivery_records: [], body }
    const render = () => renderToStaticMarkup(createElement(QueryClientProvider, { client }, createElement(ResultDetail, { id })))
    client.setQueryData(['delivery', 'result', id], record)
    const html = render()
    for (const text of ['固定汇率假设', '历史区间有限', '海外覆盖有限', '内部分析']) assert.ok(html.includes(text), text)
    client.setQueryData(['delivery', 'result', id], { ...record, body: null })
    assert.ok(!render().includes('固定汇率假设'))
  } finally {
    delete globalThis.location
    client.clear()
    await server.close()
  }
})


test('the evidence panel labels a document-only reference as insufficient', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom', optimizeDeps: { noDiscovery: true, include: [] } })
  try {
    const { EvidenceSummary } = await server.ssrLoadModule('/src/pages/SourcesPanel.tsx')
    const item = { id: 'ev_old', availability: 'available', locator: { doc_id: 'annual-1' }, missing: ['locator'] }
    const html = renderToStaticMarkup(createElement(EvidenceSummary, { item }))
    assert.ok(html.includes('定位不足'))
    assert.ok(html.includes('annual-1'))
  } finally {
    await server.close()
  }
})


test('budget decisions render before a result exists with scope, amounts and cap',async () => {
  const server = await createServer({server:{middlewareMode:true,hmr:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  const client = new QueryClient()
  try {
    const {DeliveryActions} = await server.ssrLoadModule('/src/pages/ResearchResults.tsx')
    client.setQueryData(['delivery','action','pa_example'],{id:'pa_example',kind:'extend_budget',plan_id:'pl_example',
      status:'pending',version:1,title:'研究',available_actions:['extend_budget'],caps:{tokens:'200'},
      accounts:{tokens:{limit:'100',spent:'97',held:'2',reserve:'1'}}})
    const html=renderToStaticMarkup(createElement(QueryClientProvider,{client},createElement(DeliveryActions,{actionId:'pa_example'})))
    for(const label of ['确认研究预算增量','继续执行的范围','上限 200','已用 97','本人确认扩额'])assert.ok(html.includes(label),label)
    assert.ok(!html.includes('#/drafts/undefined'))
  }finally{client.clear();await server.close()}
})


test('global research action filters stay available with zero matches',async () => {
  const server=await createServer({server:{middlewareMode:true,hmr:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  const client=new QueryClient()
  try {
    const {DeliveryActions}=await server.ssrLoadModule('/src/pages/ResearchResults.tsx')
    client.setQueryData(['delivery','actions',''],{items:[]})
    client.setQueryData(['delivery','action-workspaces'],{pages:[{items:[{id:'ws_a',name:'样例工作区'}],next_cursor:null}],pageParams:[null]})
    const html=renderToStaticMarkup(createElement(QueryClientProvider,{client},createElement(DeliveryActions)))
    for(const label of ['事项类别','样例工作区','预算扩额','当前筛选下没有待办'])assert.ok(html.includes(label),label)
  }finally{client.clear();await server.close()}
})
