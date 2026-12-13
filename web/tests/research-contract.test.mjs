import assert from 'node:assert/strict'
import {test} from 'node:test'
import {createElement} from 'react'
import {renderToStaticMarkup} from 'react-dom/server'
import {createServer} from 'vite'

test('research conditions retain literal codes, distinguish pending changes and show validation gaps', async () => {
  const server = await createServer({server:{middlewareMode:true,hmr:false,ws:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}})
  try {
    const {ResearchContract, ConstraintChecks} = await server.ssrLoadModule('/src/pages/ResearchContract.tsx')
    const markup = renderToStaticMarkup(createElement(ResearchContract, {contract:{revision:2,status:'clarify',
      narrative_summary:'基金研究',exact_constraints:[{id:'rc_code',field:'代码',values:['000001'],quote:'代码为000001',source_id:'request'}],
      ambiguities:['费率上限是0.5%还是0.3%？']}}))
    assert.match(markup, /代码为000001/)
    assert.match(markup, /已生效条件/)
    assert.match(markup, /新要求待澄清/)
    assert.match(markup, /0.5%还是0.3%/)
    const checks = renderToStaticMarkup(createElement(ConstraintChecks, {validation:{revision:3,result_revision:2,checks:[
      {constraint_id:'rc_code',status:'unverified',reason:'结果未按当前约束版本复核'},
    ]}}))
    assert.match(checks, /尚未验证/)
    assert.match(checks, /当前条件版本：3/)
    assert.match(checks, /结果未按当前约束版本复核/)
    assert.doesNotMatch(checks, /全部满足/)
  } finally {await server.close()}
})
