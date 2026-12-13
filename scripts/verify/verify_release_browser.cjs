// Usage: node scripts/verify/verify_release_browser.cjs LOCAL_QA_PORT ACCOUNT_QA_PORT [--direct]
const {chromium}=require('playwright');
const [localPort, accountPort] = process.argv.slice(2);
if (![localPort, accountPort].every(p => /^\d{1,5}$/.test(p) && +p <= 65535)) throw Error('Specify both dedicated QA ports');
const local = 'http://127.0.0.1:' + localPort;
const accounts = 'http://127.0.0.1:' + accountPort;
(async()=>{
 for (const channel of ['chrome','msedge']) {
 const browser=await chromium.launch({channel,headless:true,args:process.argv.includes('--direct')?['--no-proxy-server']:[]});
 try {
 const times=[], navigation=[],errors=[];
 for(let i=0;i<5;i++){
 const context=await browser.newContext({viewport:{width:1440,height:900}});
 const page=await context.newPage();page.on('pageerror',e=>errors.push(e.name));
 const t=Date.now();await page.goto(local+'/#/workspaces');
 await page.getByText(/发布验收-/).first().waitFor();times.push(Date.now()-t);
 navigation.push(await page.evaluate(()=>({visible:Math.round(performance.now()),fcp:Math.round(performance.getEntriesByName('first-contentful-paint')[0]?.startTime||0),response:Math.round(performance.getEntriesByType('navigation')[0].responseStart)})));
 if(i===0){
 const label=await page.getByText(/发布验收-/).first().innerText();
 const suffix=label.match(/发布验收-([a-f0-9]+)/)[1];
 const search=page.getByRole('textbox',{name:'全局搜索'});
 await search.fill(suffix);await search.press('Enter');
 await page.getByRole('link',{name:new RegExp(suffix+'\\.txt')}).click();
 await page.getByText('stage6-'+suffix,{exact:false}).first().waitFor();
 for (const [route,title] of [['cost','预算与费用'],['audit','审计日志'],['notifications','通知'],['factors','因子实验室'],['backtests','策略回测'],['members','成员']]){
 await page.goto(local+'/#/'+route);
 await page.getByRole('heading',{name:title,exact:true}).first().waitFor();
 if (route==='cost'){
 const ws=page.locator('main select').first();await ws.locator('option').nth(1).waitFor({state:'attached'});
 await ws.selectOption({label:'发布验收-'+suffix});await page.getByRole('button',{name:'保存预算'}).click();
 await page.getByText('预算已保存').waitFor();}
 if (route==='notifications') await page.getByRole('button',{name:'全部标为已读'}).click();
 if (['factors','backtests'].includes(route)) await page.getByText('P0 只读预览').waitFor();}
 await page.goto(accounts);await page.getByRole('heading',{name:'登录投研工作台'}).waitFor();
 }
 await context.close();
 }
 console.log(JSON.stringify({channel,version:browser.version(),n:times.length,first_screen_ms:times,navigation,p95_ms:Math.max(...times),errors}));
 if(errors.length) process.exitCode=1;
 }finally{await browser.close();}
 }
})().catch(e=>{console.error(e.message);process.exitCode=1});
