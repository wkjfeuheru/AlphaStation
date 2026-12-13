import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createServer } from 'vite'

test('memory confirmation displays proposed content without claiming publication',async()=>{
  const server=await createServer({server:{middlewareMode:true,hmr:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  const client=new QueryClient()
  try{
    const {MemoryCandidates}=await server.ssrLoadModule('/src/pages/MemoryCandidates.tsx')
    client.setQueryData(['memory-candidates','ws_test'],{items:[{id:'one',version:1,status:'pending',content:'先核对合并口径',kind:'experience',confidence:.82,previous:{text:'旧的检查步骤'},fields:{action:'查报告期',outcome:'发现差异'},evidence_status:'unverified',scope:'workspace',source_event_ids:['source-1']}]})
    const html=renderToStaticMarkup(createElement(QueryClientProvider,{client},createElement(MemoryCandidates,{workspace:'ws_test'})))
    for(const text of ['先核对合并口径','保存','修改后保存','不保存','待验证','82%','旧的检查步骤','查报告期','发现差异'])assert.ok(html.includes(text),text)
    assert.ok(!html.includes('已保存到长期记忆'))
  }finally{client.clear();await server.close()}
})


test('ambiguous memory requires editing and shows retry failures',async()=>{
  const server=await createServer({server:{middlewareMode:true,hmr:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  const client=new QueryClient()
  try{
    const {MemoryCandidates}=await server.ssrLoadModule('/src/pages/MemoryCandidates.tsx')
    client.setQueryData(['memory-candidates','ws_test'],{items:[{id:'one',version:1,status:'pending',content:'请填写希望保存的内容',requires_edit:true,source_event_ids:['source-1']}]})
    client.setQueryData(['memory-generation','ws_test'],{enabled:true,jobs:[{id:'job',status:'failed',kind:'intent',attempts:1,calls:1,error:'memory_budget_exceeded'}],archives:[]})
    const html=renderToStaticMarkup(createElement(QueryClientProvider,{client},createElement(MemoryCandidates,{workspace:'ws_test'})))
    for(const text of ['填写后确认','不保存','重试未完成部分','memory_budget_exceeded','source-1'])assert.ok(html.includes(text),text)
    assert.ok(!html.includes('>保存</button>'))
  }finally{client.clear();await server.close()}
})
