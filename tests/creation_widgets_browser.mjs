import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
const cache=path.join(process.env.HOME,'.bun/install/cache');
const pkg=fs.readdirSync(cache).find(x=>x.startsWith('playwright-core@'));
const {chromium}=require(path.join(cache,pkg));
const root=process.cwd();
const dir=process.env.CREATION_SAMPLES || path.join(root,'tests/fixtures/generated_creations');
const items=[1,2,3].map(i=>({id:i,slug:`style-${i}`,title:['分摊计算','待办清单','倒计时'][i-1],kind:'mini_tool',placement:'desk',version:1,code_html:fs.readFileSync(`${dir}/style-tool-${i}.html`,'utf8')}));
if(process.env.SHOPPING_CHECK) items[1].code_html=fs.readFileSync('/tmp/shopping-widget.html','utf8');
const html=`<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="/static/space/space-clear.css"><style>html,body{margin:0;background:#32302b} .hk-space-root{position:relative;min-height:100vh;background:#32302b;color:#fff8ee} .sp-desk-column{width:min(900px,100%);margin:auto}</style><div class="hk-space-root" id="app"></div><script type="module">import {createDeskView} from '/static/space/desk-view.js';const view=createDeskView({deskState:{},companionPulse:{}});document.querySelector('#app').append(view.root);</script>`;
const kv={};
const server=http.createServer((req,res)=>{
 const u=new URL(req.url,'http://localhost');
 if(u.pathname==='/'){res.setHeader('Content-Type','text/html');return res.end(html);}
 if(u.pathname.startsWith('/api/')){
  res.setHeader('Content-Type','application/json');
  if(u.pathname==='/api/sanctuary/creations') return res.end(JSON.stringify(items));
  const m=u.pathname.match(/^\/api\/sanctuary\/creations\/([^/]+)/);if(m){const c=items.find(c=>c.slug===m[1]||String(c.id)===m[1]);if(u.pathname.includes('/kv/')){let body='';req.on('data',d=>body+=d);req.on('end',()=>{kv[u.pathname.split('/').pop()]=JSON.parse(body).value;res.end(JSON.stringify({ok:true}));});return;}if(u.pathname.endsWith('/kv'))return res.end(JSON.stringify({data:kv}));return res.end(JSON.stringify(c||{}));}
  return res.end('{}');
 }
 const file=path.join(root,'hakoniwa',u.pathname);if(!fs.existsSync(file)){res.statusCode=404;return res.end();}
 res.setHeader('Content-Type',file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'application/octet-stream');res.end(fs.readFileSync(file));
});
await new Promise(r=>server.listen(0,'127.0.0.1',r));
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true});
try{
 const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(String(e)));
 for(const width of [1440,390]){
  await page.setViewportSize({width,height:900});await page.goto(`http://127.0.0.1:${server.address().port}`);
  await page.locator('iframe').nth(2).waitFor();
  assert(await page.locator('iframe').first().evaluate(e=>e.getBoundingClientRect().height)>300);
  for(let i=0;i<3;i++){
   const f=page.frames()[i+1];await f.locator('input').first().waitFor();
   assert(await f.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'horizontal overflow');
   const bad=await f.evaluate(()=>[...document.querySelectorAll('button,input,select')].filter(e=>e.getBoundingClientRect().height>0&&e.getBoundingClientRect().height<24).map(e=>e.outerHTML));assert.deepEqual(bad,[]);
   await page.locator('.is-embedded-creation').nth(i).screenshot({path:`/tmp/style-${i+1}-${width}.png`});
   console.log(width,i+1,await f.locator('body').innerText());
  }
 }
 if(!process.env.SHOPPING_CHECK){
 const a=page.frames()[1],b=page.frames()[2],c=page.frames()[3];
 await a.locator('#amount').fill('200');assert.equal(await a.locator('#per-person').innerText(),'60.00');
 await b.locator('#task-input').fill('买毛巾');await b.getByRole('button',{name:'添加',exact:true}).click();assert.equal(await b.locator('#remaining').innerText(),'剩余 1 项');await b.getByRole('checkbox').check();assert.equal(await b.locator('#remaining').innerText(),'剩余 0 项');
 await c.locator('#seconds').fill('1');await c.getByRole('button',{name:'开始',exact:true}).click();await page.waitForTimeout(1600);assert.equal(await c.locator('#status').innerText(),'完成');
 assert(Object.keys(kv).length > 0, 'checklist state saved through host KV');
 } else {
 const f=page.frames()[2];console.log('shopping-before',await f.locator('body').innerText());
 await f.getByRole('checkbox').first().check();
 console.log('shopping-after',await f.locator('body').innerText());await f.getByRole('button',{name:'保存清单',exact:true}).click();await f.getByText('已保存。',{exact:true}).waitFor({timeout:5000});
 assert(Object.keys(kv).length>0);await page.locator('.is-embedded-creation').nth(1).screenshot({path:'/tmp/shopping-mobile.png'});
 }
 assert.deepEqual(errors,[]);console.log('three real generated widgets render on desk at 1440 and 390');
}finally{await browser.close();server.close();}
