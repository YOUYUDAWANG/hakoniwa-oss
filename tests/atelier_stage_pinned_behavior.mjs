import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');

const fullShell = process.argv.includes('--full-shell');
const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:40633';
const root = new URL('../hakoniwa/static/', import.meta.url);
const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-atelier.css"><div id="toast-host" popover="manual"></div><div id="host"></div>
<script type="module">
${fullShell ? `
import spaceView from '/static/space/space-shell.js';
await spaceView(document.getElementById('host'));
` : `
import { createAtelierView } from '/static/space/atelier-view.js';
const view = createAtelierView();
document.getElementById('host').append(view.root);
view.reveal();
window.addEventListener('keydown', e => {
  if (e.key === 'Escape') view.dismissBackLayer();
  if (view.key(e)) e.preventDefault();
}, true);
`}
</script>`;
const browser = await launchChromium();
try {
  for (const width of [390,1280]) {
    const context = await browser.newContext({viewport:{width,height:850},hasTouch:width<700,isMobile:width<700});
    const page = await context.newPage(), errors = [], writes = [];
    let finish=false, polls=0;
    page.on('pageerror',e=>errors.push(e.message));
    await context.route('**/*', async route => {
      const req = route.request(), u = new URL(req.url());
      if(u.origin!==base) return route.abort();
      if(u.pathname==='/synthetic-compare') return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname.startsWith('/synthetic-img')) return route.fulfill({contentType:'image/svg+xml',body:`<svg xmlns="http://www.w3.org/2000/svg" width="440" height="280"><rect width="100%" height="100%" fill="${u.pathname.includes('1')?'navy':'purple'}"/></svg>`});
      if(u.pathname.startsWith('/api/') && req.method() !== 'GET') { if (u.pathname.startsWith('/api/atelier')) writes.push(u.pathname); return route.fulfill({json:{}}); }
      if(u.pathname==='/api/atelier/works/1') {
        polls++;
        const version = (id, parent_id) => ({id,parent_id,change:'测试版本'+id,refs:[],segments:{},images:[{id:id*10,url:'/synthetic-img'+id,thumb_url:'/synthetic-img'+id},{id:id*10+1,url:'/synthetic-img'+id+'-alt',thumb_url:'/synthetic-img'+id+'-alt'}]});
        const current=version(2,1);
        current.job={state:finish?'done':'running',want:3,done:finish?3:2};
        if(finish) current.images.push({id:22,url:'/synthetic-img-new',thumb_url:'/synthetic-img-new'});
        return route.fulfill({json:{work:{id:1,title:'测试作品'},versions:[version(1,null),current]}});

      }
      if(u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
      if(u.pathname.startsWith('/static/') && req.method()==='GET') {
        if(live) return route.continue();
        const f = new URL(u.pathname.slice(8),root);
        if(f.href.startsWith(root.href)&&fs.existsSync(f)&&fs.statSync(f).isFile()) return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
      }
      return route.fulfill({status:404});
    });
    await page.goto(base+'/synthetic-compare#/space/atelier?work=1&v=2');
    const first=page.getByRole('button',{name:'第 1 张',exact:true});
    await first.press('Enter');
    const startPolls=polls;
    const saved=await first.evaluate(el=>{window.fixtureFirst=el; return el===document.activeElement;});
    finish=true;
    const last=page.getByRole('button',{name:'第 3 张',exact:true});
    await last.waitFor();
    assert.ok(polls>startPolls);
    assert.deepEqual({
      pinned:await first.getAttribute('aria-current'),
      same:await first.evaluate(el=>el===window.fixtureFirst),
      focused:await first.evaluate(el=>el===document.activeElement),
    },{pinned:'true',same:true,focused:saved},'a new result does not pull a previous choice to the new image or replace that thumbnail');
    assert.equal(saved,true,'activation does not discard thumbnail focus');
    await last.press('Space');
    assert.equal(await last.getAttribute('aria-current'),'true');
    finish=false;
    await page.reload();
    const second=page.getByRole('button',{name:'第 2 张',exact:true});
    await second.waitFor();
    assert.equal(await second.getAttribute('aria-current'),'true');
    finish=true;
    await last.waitFor();
    assert.equal(await last.getAttribute('aria-current'),'true','existing default follow-latest behavior is preserved');
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    await context.close();
    console.log('ATELIER_PINNED_IMAGE',width);
  }
} finally { await browser.close(); }
