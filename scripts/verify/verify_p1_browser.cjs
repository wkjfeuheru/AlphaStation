const assert = require('node:assert/strict')
const { chromium } = require('playwright')

async function queueAndSteer(page, base) {
  async function create(path,data) {
    const res=await page.request.post(new URL('/api/v1/'+path,base).href,{data})
    assert.equal(res.status(),201)
    return res.json()
  }
  const suffix=Date.now()
  const ws=await create('workspaces',{name:'P1队列浏览器-'+suffix})
  const thread=await create('threads',{workspace_id:ws.id,title:'插话与排队'})
  await page.goto(new URL('/#/workspace/'+ws.id+'?thread='+thread.id,base).href)
  const box=page.getByRole('textbox',{name:'输入研究问题'})
  const supplement='补充要求-'+suffix
  await box.fill('slow-浏览器验证-'+suffix)
  await page.getByRole('button',{name:'发送',exact:true}).click()
  await page.getByRole('button',{name:'补充到当前回答'}).waitFor()
  await box.fill(supplement)
  await page.getByRole('button',{name:'补充到当前回答'}).click()
  await page.getByText('补充已接收 · '+supplement,{exact:true}).waitFor()
  await box.fill('排队的另一个请求-'+suffix)
  await page.getByRole('button',{name:'排队发送'}).click()
  await page.getByRole('button',{name:'取消排队'}).click()
  await page.reload()
  await page.getByText('补充已应用 · '+supplement,{exact:true}).waitFor({timeout:45000})
  await page.locator('.msg-assistant').filter({hasText:supplement}).waitFor({timeout:45000})
  assert(await box.isEnabled())
  console.log('PASS busy input, steer received/applied, queued cancel, restored supplement and final reply',thread.id)
}

async function main() {
  const base = new URL(process.argv[2])
  assert.equal(base.hostname, '127.0.0.1')
  const browser = await chromium.launch({ headless: true, channel: process.env.FMA_BROWSER_CHANNEL || undefined })
  try {
    const context = await browser.newContext()
    const page = await context.newPage()
    page.setDefaultTimeout(8000)
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    if(process.argv.includes('--result')) {
      await page.goto(base.href)
      await page.getByRole('button',{name:/^来源记录 prv_/}).first().click()
      const record=page.getByRole('dialog')
      await record.getByText('fetched_at',{exact:true}).waitFor()
      assert((await record.locator('pre').innerText())!=='无摘录')
      assert.deepEqual(errors,[])
      console.log('PASS verified source record with fetched_at and excerpt',base.hash)
      return
    }
    if(process.argv.includes('--queue')) {
      await queueAndSteer(page,base)
      assert.deepEqual(errors,[])
      return
    }
    await page.goto(new URL('/#/extensions?tab=agents', base).href)
    await page.getByRole('heading', { name: '定时任务', exact: true }).waitFor()
    assert.equal(new URL(page.url()).hash, '#/automations')
    assert.equal(await page.locator('aside[aria-label="主导航"] a.active[data-nav="automations"]').count(), 1)
    if (process.argv.includes('--navigation-only')) return
    const suffix = Date.now()
    const wsResponse = await page.request.post(new URL('/api/v1/workspaces', base).href, {
      data: { name: 'P1浏览器验收-' + suffix },
    })
    assert.equal(wsResponse.status(), 201)
    const workspace = await wsResponse.json()
    const name = '新闻速览-' + suffix
    await page.reload()
    await page.getByRole('button', { name: '新建定时任务' }).click()
    let dialog = page.getByRole('dialog')
    await dialog.getByLabel('所属工作区').selectOption(workspace.id)
    await dialog.getByLabel('任务名称').fill(name)
    await dialog.getByRole('button', { name: '保存草稿' }).click()
    await dialog.waitFor({ state: 'hidden' })
    await page.getByLabel('搜索任务').fill(name)
    await page.getByRole('link', { name, exact: true }).click()
    await page.getByRole('heading', { name, exact: true }).waitFor()
    const stale = await page.context().newPage()
    await stale.goto(page.url())
    await stale.getByRole('button',{name:'编辑',exact:true}).click()
    await page.getByRole('button', { name: '编辑', exact: true }).click()
    dialog = page.getByRole('dialog')
    await dialog.getByLabel('任务名称').fill(name + '-修订')
    const source = process.env.FMA_BROWSER_NEWS_TOOL
    if (source) {
      await dialog.getByLabel('数据源').selectOption(source)
      await dialog.getByLabel('运行频率').selectOption('interval')
      await dialog.getByLabel('轮询间隔（分钟）').fill('1')
    }
    await dialog.getByRole('button', { name: '保存修改' }).click()
    await page.getByRole('heading', { name: name + '-修订' }).waitFor()
    const staleForm=stale.getByRole('dialog')
    await staleForm.getByLabel('任务名称').fill(name+'-过期版本')
    await staleForm.getByRole('button',{name:'保存修改'}).click()
    await staleForm.getByRole('alert').waitFor()
    await stale.close()
    await page.reload()
    await page.getByRole('heading', { name: name + '-修订' }).waitFor()
    let noticeLink
    if (source) {
      const detail = page.url()
      await page.getByRole('button', {name:'启用',exact:true}).click()
      await page.getByRole('button', {name:'确认启用'}).click()
      await page.getByRole('button', {name:'暂停',exact:true}).waitFor()
      const automationId = new URL(detail).hash.split('/').pop()
      const historyURL = new URL('/api/v1/automations/'+automationId+'/runs',base).href
      let scheduled
      const deadline = Date.now() + 120000
      do {
        const response = await page.request.get(historyURL)
        assert.equal(response.status(),200)
        const history = (await response.json()).items
        scheduled = history.find(r=>r.trigger==='scheduled' && r.status==='succeeded')
        const failure = history.find(r=>r.status==='failed')
        if (failure) throw Error('Scheduled job failed: '+failure.error)
        if (!scheduled) await new Promise(resolve=>setTimeout(resolve,1500))
      } while (!scheduled && Date.now() < deadline)
      assert(scheduled,'No completed scheduled occurrence before the deadline')
      console.log('PASS real scheduled occurrence',scheduled.id,scheduled.ended_at)
      await page.getByRole('button', {name:'暂停',exact:true}).click()
      await page.getByRole('button', {name:'恢复',exact:true}).click()
      await page.getByRole('button', {name:'确认启用'}).click()
      await page.getByRole('button', {name:'暂停',exact:true}).click()
      await page.getByRole('button', {name:'恢复',exact:true}).waitFor()
      await page.getByRole('button', {name:'立即运行',exact:true}).click()
      await page.getByRole('heading', {name:'数据来源'}).waitFor({timeout:30000})
      noticeLink = new URL(page.url()).hash
      await page.goto(detail)
    }
    await page.getByRole('button', { name: '删除', exact: true }).click()
    await page.getByRole('dialog').getByText(name + '-修订', { exact: true }).waitFor()
    await page.getByRole('button', { name: '确认删除' }).click()
    await page.getByRole('heading', { name: '定时任务', exact: true }).waitFor()
    await page.getByLabel('搜索任务').fill(name)
    await page.getByText('没有符合条件的定时任务').waitFor()
    if (noticeLink) {
      await page.goto(new URL('/#/notifications',base).href)
      await page.locator('a[href="'+noticeLink+'"]').click()
      await page.getByRole('heading', {name:'数据来源'}).waitFor()
      await page.reload()
      await page.getByRole('heading', {name:'数据来源'}).waitFor()
      console.log('PASS scheduled run, pause, resume, immediate run, deleted task notification permalink',noticeLink)
    }
    assert.deepEqual(errors, [])
    console.log('PASS legacy link, navigation, create, filter, read, edit, refresh, delete')
  } finally {
    await browser.close()
  }
}

main().catch(error => { console.error(error); process.exitCode = 1 })

