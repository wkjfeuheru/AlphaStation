import {test} from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'vite'

test('China-time preview follows the server rules across weekends, invalid months and end dates', async () => {
  const server = await createServer({ server: { middlewareMode:true, hmr:false }, appType:'custom' })
  try {
    const {nextTime,cadence,runStates,statuses}=await server.ssrLoadModule('/src/api/automations.ts')
    assert.equal(runStates.incomplete,'未完成')
    assert.equal(runStates.failed,'执行失败')
    assert.equal(statuses.completed,'已结束')
    const anchor=Date.parse('2028-02-04T01:00:00Z')
    const config=(schedule_type,extra={})=>({schedule_type,schedule_config:{time:'09:00',...extra}})
    assert.equal(nextTime(config('daily'),anchor),'2028-02-05 09:00')
    assert.equal(nextTime(config('weekdays'),anchor),'2028-02-07 09:00')
    assert.equal(nextTime(config('monthly',{day:31}),anchor),'2028-03-31 09:00')
    assert.equal(nextTime(config('once',{date:'2028-02-04'}),anchor),'')
    const weekly=config('weekly',{weekdays:[3,7]})
    assert.equal(cadence(weekly),'每周三、日 09:00')
    assert.equal(nextTime({...weekly,end_date:'2028-02-05'},anchor),'')
    assert.equal(nextTime({...weekly,end_date:'2028-02-06'},anchor),'2028-02-06 09:00')
    assert.equal(nextTime(config('weekly',{weekdays:[]}),anchor),'')
  } finally {
    await server.close()
  }
})
