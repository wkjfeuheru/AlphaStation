import assert from 'node:assert/strict'
import { test } from 'node:test'
import { JSDOM } from 'jsdom'
import { act, createElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createServer } from 'vite'

async function renderPage(component, props, prepare, verify) {
  const dom = new JSDOM('<div id="root"></div>', {url:'http://localhost/#/workspaces'})
  const requests = []
  const globals = {
    window:dom.window, document:dom.window.document, location:dom.window.location,
    IS_REACT_ACT_ENVIRONMENT:true,
    fetch:async (path,options) => {
      requests.push({path,options})
      return Response.json({id:'pl_new'})
    },
  }
  const saved = Object.fromEntries(Object.keys(globals).map(key=>[key,globalThis[key]]))
  Object.assign(globalThis,globals)
  const {createRoot} = await import('react-dom/client')
  const server = await createServer({server:{middlewareMode:true,hmr:false,ws:false},
    appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  const root = createRoot(document.getElementById('root'))
  const client = new QueryClient({defaultOptions:{queries:{retry:false,staleTime:Infinity}}})
  try {
    prepare(client)
    const { [component]: Page } = await server.ssrLoadModule('/src/pages/'+(component==='CreatePlan'?'CreatePlan':'Planning')+'.tsx')
    await act(async()=>root.render(createElement(QueryClientProvider,{client},createElement(Page,props))))
    await verify(requests)
  } finally {
    await act(async()=>root.unmount())
    client.clear()
    await server.close()
    dom.window.close()
    for(const [key,value] of Object.entries(saved))value===undefined?delete globalThis[key]:globalThis[key]=value
  }
}

test('home templates only prefill the objective and send it to the selected workspace on submit',async()=>{
  await renderPage('CreatePlan',{initial:'',onCreateWorkspace(){}},client=>{
    const items = [{id:'ws_a',name:'A'},{id:'ws_b',name:'B'}]
    client.setQueryData(['workspaces','active'],{pages:[{items,next_cursor:null}],pageParams:[null]})
  },async requests=>{
    const submit = document.querySelector('button[type=submit]')
    assert.equal(submit.disabled,true)
    await act(async()=>document.querySelector('.ideas button').click())
    const question = document.querySelector('textarea').value
    assert.ok(question.length)
    assert.equal(requests.length,0)
    const picker = document.querySelector('select')
    await act(async()=>{
      picker.value='ws_b'
      picker.dispatchEvent(new window.Event('change',{bubbles:true}))
    })
    await act(async()=>submit.click())
    assert.equal(requests.length,1)
    const [{path,options}] = requests
    assert.equal(path,'/api/v1/plans')
    assert.ok(options.headers.get('Idempotency-Key'))
    assert.deepEqual(JSON.parse(options.body),{workspace_id:'ws_b',objective:question,file_refs:[],constraints:{no_code:false}})
    assert.equal(location.hash,'#/plans/pl_new')
  })
})

test('progress reflects completed steps and exposes individual tasks and the trace',async()=>{
  await renderPage('ResearchProgress',{planId:'pl_1'},client=>{
    client.setQueryData(['plan','pl_1'],{
      id:'pl_1',execution_status:'RUNNING',dependencies:[],tasks:[
        {id:'first',task_key:'fetch',status:'SUCCEEDED'},
        {id:'second',task_key:'draft',status:'RUNNING'},
      ],
    })
  },async()=>{
    const progress=document.querySelector('progress')
    assert.equal(progress.max,2)
    assert.equal(progress.value,1)
    assert.match(document.querySelector('a[href="#/plans/pl_1?task=second"]').textContent,/执行中/)
    assert.ok(document.querySelector('a[href="#/plans/pl_1?tab=trace"]'))
  })
})
