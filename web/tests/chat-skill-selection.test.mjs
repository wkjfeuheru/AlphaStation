import assert from 'node:assert/strict'
import { test } from 'node:test'
import { JSDOM } from 'jsdom'
import { act, createElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createServer } from 'vite'

async function mounted(query, check) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/#/workspace?' + query })
  const keys = ['window', 'document', 'location', 'fetch', 'EventSource', 'IS_REACT_ACT_ENVIRONMENT']
  const saved = Object.fromEntries(keys.map(key => [key, globalThis[key]]))
  const submissions = []
  let failNext = true
  const catalog = ['macro', 'report'].map(name => ({name, description: name, version: '2.0',
    fingerprint: 'sha256:current-' + name, user_selectable: true}))
  Object.assign(globalThis, { window: dom.window, document: dom.window.document,
    location: dom.window.location, IS_REACT_ACT_ENVIRONMENT: true,
    EventSource: class { addEventListener() {} close() {} },
    fetch: async (path, init) => {
      if (init?.method === 'POST' && path.endsWith('/messages')) {
        submissions.push({ body: JSON.parse(init.body), key: new Headers(init.headers).get('Idempotency-Key') })
        if (failNext) { failNext = false; throw Error('temporary outage') }
        return Response.json({ turn_id: 'turn-test', status: 'queued', seq: 1 })
      }
      return Response.json({items: [], next_cursor: null, snapshot_seq: 0, event_cursor: null})
    },
  })
  dom.window.HTMLElement.prototype.scrollTo = () => {}
  const { createRoot } = await import('react-dom/client')
  const server = await createServer({server: {middlewareMode: true, hmr: false, ws: false},
    appType: 'custom', optimizeDeps: {noDiscovery: true, include: []}})
  const client = new QueryClient({defaultOptions: {queries: {retry: false, staleTime: Infinity}}})
  client.setQueryData(['selectable-skills'], {items: catalog, next_cursor: null})
  const root = createRoot(document.getElementById('root'))
  const select = () => document.querySelector('[aria-label="本回合技能"]')
  async function input(value) {
    const textarea = document.querySelector('textarea')
    Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, 'value').set.call(textarea, value)
    await act(async () => textarea.dispatchEvent(new dom.window.Event('input', {bubbles: true})))
  }
  async function click(selector) {
    await act(async () => document.querySelector(selector).click())
  }
  try {
    const { ChatPane } = await server.ssrLoadModule('/src/pages/ChatPane.tsx')
    await act(async () => root.render(createElement(QueryClientProvider, {client}, createElement(ChatPane, {
      thread: {id: 'thread-test', workspace_id: 'workspace-test'}, archived: false, onOpenSources() {},
    }))))
    await act(() => new Promise(resolve => setTimeout(resolve, 20)))
    await check({submissions, select, input, click, dom})
  } finally {
    await act(async () => root.unmount())
    client.clear()
    await server.close()
    dom.window.close()
    for (const [key, value] of Object.entries(saved)) value === undefined ? delete globalThis[key] : globalThis[key] = value
  }
}

test('pinned URL skill survives send failure and retry, then clears with the composer', async () => {
  await mounted('skill=macro&fingerprint=sha256:pinned', async ({submissions, select, input, click}) => {
    assert.equal(select().value, 'macro')
    assert.match(document.querySelector('.skill-chip').textContent, /macro@2.0/)
    await input('研究问题')
    await click('[aria-label="发送"]')
    assert.equal(submissions.length, 1)
    assert.ok(submissions[0].key)
    assert.deepEqual(submissions[0].body.skill_refs, [{name: 'macro', fingerprint: 'sha256:pinned'}])
    assert.equal(select().value, 'macro')
    await click('[aria-label="发送"]')
    assert.deepEqual(submissions[1], submissions[0])
    assert.equal(select().value, '')
    assert.equal(document.querySelector('.skill-chip'), null)
    assert.equal(document.querySelector('textarea').value, '')
  })
})

test('name-only URL uses the current catalog and dropdown, clear and mention share one selection', async () => {
  await mounted('skill=macro', async ({submissions, select, input, click, dom}) => {
    assert.equal(document.querySelector('.skill-chip'), null)
    await input('研究问题')
    await click('[aria-label="发送"]')
    assert.deepEqual(submissions[0].body.skill_refs, [{name: 'macro', fingerprint: 'sha256:current-macro'}])
    await act(async () => {
      select().value = 'report'
      select().dispatchEvent(new dom.window.Event('change', {bubbles: true}))
    })
    assert.match(document.querySelector('.skill-chip').textContent, /report@2.0/)
    await click('[aria-label="移除技能"]')
    assert.equal(select().value, '')
    assert.equal(document.querySelector('.skill-chip'), null)
    await input('问题 @macro')
    await click('#skill-option-macro')
    assert.equal(select().value, 'macro')
    assert.equal(document.querySelector('textarea').value, '问题')
    await click('[aria-label="发送"]')
    assert.deepEqual(submissions[1].body.skill_refs, [{name: 'macro', fingerprint: 'sha256:current-macro'}])
    assert.notEqual(submissions[1].key, submissions[0].key)
  })
})
