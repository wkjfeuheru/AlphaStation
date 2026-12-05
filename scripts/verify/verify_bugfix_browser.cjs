// Use the isolated stack's Web port. NODE_PATH may point to an installed Playwright.
const assert = require('node:assert/strict')
const { chromium } = require('playwright')
const port = Number(process.argv[2])
assert(port > 0 && port <= 65535)
const base = `http://127.0.0.1:${port}`

async function checkDialogAndRouting(page, workspaceId) {
  const fileName = '键盘回归.txt'
  async function upload(name, content) {
    const response = await page.request.post(base + '/api/v1/files', { multipart: {
      workspace_id: workspaceId, file: { name, mimeType: 'text/plain', buffer: Buffer.from(content) },
    } })
    assert.equal(response.status(), 201)
    return response.json()
  }
  const firstFile = await upload(fileName, '第一个文件的正文')
  const nextFile = await upload('切换预览.txt', '第二个文件的正文')
  const oldPreviewUrl = base + '/api/v1/files/' + firstFile.id + '/preview'
  let releasePreview
  const gate = new Promise(resolve => { releasePreview = resolve })
  await page.route(oldPreviewUrl, async route => { await gate; await route.continue() })
  await page.goto(base + '/#/workspace/' + workspaceId)
  await page.getByRole('tab', { name: '文件', exact: true }).click()
  await page.getByText('工作区上传及历史文件', { exact: true }).click()
  const trigger = page.getByRole('button', { name: new RegExp(fileName) })
  await Promise.all([page.waitForRequest(oldPreviewUrl), trigger.click()])
  const drawer = page.getByRole('dialog', { name: fileName })
  const close = drawer.getByRole('button', { name: '关闭', exact: true })
  const remove = drawer.getByRole('button', { name: '移除', exact: true })
  const focused = locator => locator.evaluate(el => el === document.activeElement)
  assert(await focused(close))
  await page.keyboard.press('Shift+Tab')
  assert(await focused(remove))
  await page.keyboard.press('Tab')
  assert(await focused(close))
  await remove.click()
  const modal = page.getByRole('dialog', { name: '确认移除附件' })
  await modal.waitFor()
  await page.keyboard.press('Escape')
  await modal.waitFor({ state: 'detached' })
  assert(await focused(remove))
  await page.keyboard.press('Escape')
  await drawer.waitFor({ state: 'detached' })
  assert(await focused(trigger))

  await page.getByRole('button', { name: new RegExp(nextFile.name) }).click()
  const nextDrawer = page.getByRole('dialog', { name: nextFile.name })
  await nextDrawer.getByText('第二个文件的正文', { exact: true }).waitFor()
  const oldResponse = page.waitForResponse(oldPreviewUrl)
  releasePreview()
  assert.equal((await (await oldResponse).json()).preview_text, '第一个文件的正文')
  // Let React Query deliver the delayed response and the browser paint any affected UI.
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
  assert.equal(await nextDrawer.locator('pre').textContent(), '第二个文件的正文')
  await page.keyboard.press('Escape')

  await page.goto(base + '/#/workspace/%')
  await page.reload()
  await page.getByRole('heading', { name: '页面不存在' }).waitFor()
  await page.evaluate(() => { location.hash = '#/drafts/%E0%A4%A' })
  await page.getByRole('link', { name: '回到工作区' }).click()
  assert(new URL(page.url()).hash === '#/workspaces')
}

async function main() {
  const browser = await chromium.launch({ headless: true, channel:process.env.FMA_BROWSER_CHANNEL || undefined })
  try {
    const page = await browser.newPage()
    const errors = []
    page.on('pageerror', error => errors.push(error.message))

    const response = await page.request.post(base + '/api/v1/workspaces', {
      data: { name: '浏览器回归-' + Date.now() },
    })
    assert.equal(response.status(), 201)
    const ws = await response.json()
    await checkDialogAndRouting(page, ws.id)
    console.log('PASS M10 out-of-order previews, L04 nested dialog keyboard navigation and L07 malformed routes')
    const create = async title => {
      const result = await page.request.post(base + '/api/v1/threads', { data: { workspace_id: ws.id, title } })
      assert.equal(result.status(), 201)
      return (await result.json()).id
    }
    const running = await create('正在生成的原线程')
    const empty = await create('空白线程')
    const snapshot = /\/threads\/([^/]+)\/turns\?[^#]*status=running(?:&|$)/
    await page.route(snapshot, route => route.fulfill({json: {
      items: snapshot.exec(route.request().url())[1] === running ? [{ id: 'turn-1', status: 'running' }] : [],
      next_cursor: null,
    }}))
    await page.route('**/threads/' + running + '/snapshot', route => route.fulfill({
      json: { event_cursor: 'fixture', snapshot_seq: 0 },
    }))
    await page.route(new RegExp('/threads/' + running + '/events(?:\\?|$)'), route => route.fulfill({
      contentType: 'text/event-stream',
      body: 'event: agent.token\ndata: {"turn_id":"turn-1","delta":"只属于原线程"}\n\n',
    }))
    await page.goto(base + '/#/workspace/' + ws.id + '?thread=' + running)
    await page.getByText('只属于原线程').waitFor()
    const textbox = page.getByRole('textbox', {name: '输入研究问题'})
    assert(await textbox.isEnabled())
    await page.getByRole('button', {name:'补充到当前回答'}).waitFor()
    await page.getByRole('tab', {name:'空白线程'}).click()
    await textbox.fill('新线程可以输入')
    assert.equal(await page.getByText('只属于原线程').count(), 0)
    assert.equal(await page.getByRole('button', { name: '取消', exact: true }).count(), 0)

    const endpoint = '/api/v1/artifacts/art_browser'
    await page.route('**'+endpoint, route => route.fulfill({json: {id:'art_browser', plan_id:'pl_browser',
      title:'分页来源',version:1,compiled_artifact_id:'art_browser_json',exportable:false}}))
    await page.route('**'+endpoint+'/content', route => route.fulfill({body:'## 财务分析\n收入 123元'}))
    await page.route('**'+endpoint+'/versions', route => route.fulfill({json:{items:[{id:'art_browser',version:1}],next_cursor:null}}))
    await page.route('**/api/v1/plans/pl_browser', route => route.fulfill({json:{title:'分页来源'}}))
    await page.route('**'+endpoint+'_json/content', route => route.fulfill({json:{claims:[
      {claim_id:'claim',value:'123',unit:'元',fact_ids:['revenue'],evidence_refs:['req_last']},
    ]}}))
    const seen = []
    await page.route(new RegExp(endpoint+'/provenance(?:\\?.*)?$'), route => {
      const cursor = new URL(route.request().url()).searchParams.get('cursor')
      seen.push(cursor)
      const source = (n, request_id) => ({id:'prv_'+n,request_id,tool:'fixture',snippet:'数据来源 '+n})
      return route.fulfill({json:cursor ?
        {items:[source(51,'req_last')],next_cursor:null} :
        {items:Array.from({length:50}, (_,i)=>source(i+1,'req_'+(i+1))),next_cursor:'page2'}})
    })
    await page.goto(base+'/#/drafts/art_browser')
    await page.getByRole('button', {name:'123元'}).click()
    await page.getByText('数据来源 51', {exact:true}).waitFor()
    assert.deepEqual(seen, [null,'page2'])
    assert.deepEqual(errors, [])
    console.log('PASS B18 active thread switch and B20 source on page 2')
  } finally {
    await browser.close()
  }
}

main().catch(error => { console.error(error); process.exitCode = 1 })
