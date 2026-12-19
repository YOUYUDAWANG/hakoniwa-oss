import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30748';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><div id="toast-host" popover="manual"></div><button id="outside">外层操作</button>
<script type="module">
import {createObservatoryView} from '/static/space/observatory-view.js';
const model = (amount, missing) => ({rhythm:{hourly:[
  ...(!missing ? [{hour:'08',label:amount+' 分钟',minutes:amount,kind:'create'}] : []),
  {hour:'09',label:'25 分钟',minutes:25,kind:'read'},
]}});
const view = createObservatoryView({snapshot:model(10,false),initialBoard:'rhythm',companionPulse:{}});
document.body.append(view.root);
window.setFixtureAmount = (n,missing=false) => view.update(model(n,missing),{});
</script>`;
const browser = await launchChromium();
try {
 for(const width of [390,1280]){
  const page = await browser.newPage({viewport:{width,height:840}});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(4500);
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const board=page.locator('.sp-obs-posture');
  const early=board.getByRole('button',{name:/^08:00/});
  const caption=board.locator('.sp-spectrum-card .sp-card-caption');
  await early.focus();
  assert.match(await caption.innerText(),/08:00 · 10 分钟/);
  await page.evaluate(()=>setFixtureAmount(14));
  assert.ok(await early.evaluate(el=>el===document.activeElement),'refresh preserves focus on the same hourly control');
  assert.match(await caption.innerText(),/08:00 · 14 分钟/);
  await page.evaluate(()=>setFixtureAmount(14,true));
  assert.ok(await board.evaluate(el=>el===document.activeElement),'removed hour falls back to the board, not a different record');
  const outside=page.locator('#outside');
  await outside.focus();
  await page.evaluate(()=>setFixtureAmount(16));
  assert.ok(await outside.evaluate(el=>el===document.activeElement));
  assert.deepEqual(errors,[]);
  console.log('OBSERVATORY_RHYTHM_FOCUS',width);
  await page.close();
 }
} finally {
  await browser.close();
}
