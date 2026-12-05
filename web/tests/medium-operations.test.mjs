import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

test('chart normalizes checked display cells without converting missing data to zero', async () => {
  const server=await createServer({server:{middlewareMode:true,hmr:false,ws:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  try {
    const { chartNumber }=await server.ssrLoadModule('/src/components/chartNumber.ts')
    for (const [input,value] of [['−１,２００．５０％',-12.005],['+1.5e+2',150],['０',0],['',null],['1,2',null],['未披露',null]]) {
      assert.equal(chartNumber(input),value,input)
    }
  } finally { await server.close() }
})

test('retry keeps only uncommitted files and uploads attachments with their plan', async () => {
  const server=await createServer({server:{middlewareMode:true,hmr:false,ws:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  const fetchOriginal=globalThis.fetch
  try {
    const {files}=await server.ssrLoadModule('/src/api/index.ts')
    const {importPickedFolder}=await server.ssrLoadModule('/src/api/localFolder.ts')
    const paths=[]
    const file = new File(['sample'],'report.txt',{type:'text/plain'})
    const picked={name:'folder', files:['good','pending'].map(path=>({file,path})),skipped:0}
    let failed=true
    globalThis.fetch=async (path, init)=>{
      if(path.endsWith('/files') && init.body.get('plan_id')) {
        assert.equal(init.body.get('plan_id'),'pl_example')
        return Response.json({id:'file_example'},{status:201})
      }
      const name=init.body.get('path')
      paths.push(name)
      if(name==='pending' && failed) throw Error('temporary outage')
      return Response.json({id:'file_example'},{status:201})
    }
    const remaining=await importPickedFolder('ws_example',picked)
    assert.deepEqual(remaining.files.map(row=>row.path),['pending'])
    failed=false
    assert.deepEqual((await importPickedFolder('ws_example',remaining)).files,[])
    assert.deepEqual(paths,['good','pending','pending'])
    assert.equal((await files.upload('ws_example',file,undefined,'pl_example')).id,'file_example')
    const bytes=await crypto.subtle.digest('SHA-256',await file.arrayBuffer())
    const digest=Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('')
    globalThis.fetch=async (url,init)=>{
      if (init.method==='POST') return Response.json({error:{code:'conflict',message:'exists'}},{status:409})
      const key=new URL(url,'http://localhost').searchParams.get('path')
      return Response.json({items:[{path:key,sha256:key==='good'?digest:'different',size_bytes:file.size}],next_cursor:null})
    }
    assert.deepEqual((await importPickedFolder('ws_example',picked)).files.map(row=>row.path),['pending'])
  } finally {globalThis.fetch=fetchOriginal;await server.close()}
})
