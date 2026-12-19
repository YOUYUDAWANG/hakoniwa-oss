import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const {chromium,webkit}=createRequire(import.meta.url)('playwright');
const now='2026-11-26T08:45:00+09:00';
const main={key:'due:manual_subscription:2026-11-27:41',title:'GitHub Copilot',label:'扣费',kind:'renew',date:'2026-11-27',days_left:1};
const other={...main,key:'due:manual_subscription:2026-11-27:42',title:'GitHub Team Storage'};
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/space/space.css"><main class="hk-space-root"></main><script type="module">
  import {createDeskView} from '/static/space/desk-view.js';
  import {normalizeDesk,normalizeCompanionPulse} from '/static/space/space-api.js';
  window.show=(desk,pulse)=>{const view=createDeskView({deskState:normalizeDesk(desk),companionPulse:normalizeCompanionPulse(pulse),now:new Date('${now}')});document.querySelector('main').replaceChildren(view.root)};
</script>`;
const server=createServer((req,res)=>{
  if (req.method!=='GET') {res.writeHead(405);return res.end();}
  const p=new URL(req.url,'http://127.0.0.1').pathname;
  if (p==='/') {res.writeHead(200,{'Content-Type':'text/html'});return res.end(html);}
  let root=path.resolve('hakoniwa/static'), f=path.resolve('hakoniwa'+p);
  if (f.startsWith(root+path.sep)) {
    try {const bytes=readFileSync(f);res.writeHead(200,{'Content-Type':path.extname(f)==='.js'?'text/javascript':'text/css'});return res.end(bytes);} catch {}
  }
  res.writeHead(204);res.end();
});
await new Promise(r=>server.listen(0,'127.0.0.1',r));
const origin='http://127.0.0.1:'+server.address().port;
const browser=process.env.WEBKIT_NATIVE?await webkit.launch():await chromium.launch({executablePath:process.env.CHROME_PATH,args:['--no-sandbox']});
try {
  for(const width of [390,1440]){
    const page=await browser.newPage({viewport:{width,height:820}});
    await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    await page.goto(origin);await page.waitForFunction(()=>typeof window.show==='function');
    const lead={id:'lead',title:'整理 GitHub 仓库权限'};
    const paint=(l,items=[main,other],status='current')=>page.evaluate(({l,items,status})=>window.show({manifest:{lead_compass:l}},{due_soon:items,renewal_source:status}),{l,items,status});
    const due=page.locator('.desk-whisper-row.is-due');
    await paint(lead);assert.equal(await due.count(),2);
    await paint({...lead,title:'整理代码仓库的权限'});assert.equal(await due.count(),2);
    await paint({...lead,evidence_refs:[{kind:'due',id:main.key}]});
    assert.equal(await due.count(),1);assert.match(await due.first().textContent(),/GitHub Team Storage/);
    await paint(null,[other],'unknown');assert.equal(await due.count(),1);
    assert.match(await due.first().textContent(),/GitHub Team Storage/);assert.equal(await page.getByText('年轮续费暂未核实').isVisible(),true);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width,engine:process.env.WEBKIT_NATIVE?'webkit':'chromium',brandsNotGuessed:true,explicitIdOnly:true,serverFilteredOccurrence:true,offlineVisible:true}));
    await page.close();
  }
}finally{await browser.close();server.closeAllConnections();await new Promise(r=>server.close(r));}
