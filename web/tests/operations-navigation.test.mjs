import assert from 'node:assert/strict'
import { test } from 'node:test'
import { JSDOM } from 'jsdom'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createServer } from 'vite'

test('search input follows URL navigation in the mounted page', async () => {
  const dom = new JSDOM('<div id="root"></div>', {url: 'http://localhost/'})
  const saved = Object.fromEntries(['window', 'document', 'location', 'IS_REACT_ACT_ENVIRONMENT'].map(k => [k, globalThis[k]]))
  Object.assign(globalThis, {window: dom.window, document: dom.window.document, location: dom.window.location, IS_REACT_ACT_ENVIRONMENT: true})
  const server = await createServer({server:{middlewareMode:true,hmr:false,ws:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  const client = new QueryClient({defaultOptions:{queries:{staleTime:Infinity,retry:false}}})
  const root = createRoot(document.getElementById('root'))
  try {
    const {Operations} = await server.ssrLoadModule('/src/pages/Operations.tsx')
    for (const word of ['alpha', 'beta', 'alpha', '']) {
      client.setQueryData(['search', word], {items:[]})
      await act(async () => root.render(createElement(QueryClientProvider, {client}, createElement(Operations, {kind:'search',query:new URLSearchParams({q:word})}))))
      assert.equal(document.querySelector('input[aria-label="搜索关键词"]').value, word)
    }
  } finally {
    await act(async () => root.unmount())
    client.clear()
    await server.close()
    dom.window.close()
    for (const [key, value] of Object.entries(saved)) value === undefined ? delete globalThis[key] : globalThis[key] = value
  }
})
