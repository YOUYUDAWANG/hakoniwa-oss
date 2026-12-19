import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');


const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:40633';
const root = new URL('../hakoniwa/static/', import.meta.url);
const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-atelier.css"><div id="toast-host" popover="manual"></div><div id="host"></div>
<script type="application/json" id="hk-dist-manifest">{"appJs":"/static/dist/app-STALE123.js","bootCss":"/static/dist/boot-FIXTURE1.css"}</script>
<script type="module">
import spaceView from '/static/space/space-shell.js';
await spaceView(document.getElementById('host'));
</script>`;
const browser = await launchChromium();
try {
  for (const width of [390,1280]) {
    const context = await browser.newContext({viewport:{width,height:850},hasTouch:width<700,isMobile:width<700});
    const page = await context.newPage(), errors = [], writes = [];
    let probes=0, startProbe, releaseProbe;
    const started=new Promise(resolve=>{startProbe=resolve;});
    const waitProbe=new Promise(resolve=>{releaseProbe=resolve;});
    page.setDefaultTimeout(4500);
    const current = process.argv.includes('--same-build');
    const leave=process.argv.includes('--leave');
    page.on('pageerror', error=>errors.push(error.message));
    await context.route('**/*', async route => {
      const req = route.request(), u = new URL(req.url());
      if(u.origin!==base) return route.abort();
      if(u.pathname==='/synthetic-compare') return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/static/dist/app-STALE123.js') {
        probes++;
        assert.equal(req.method(),'HEAD');
        assert.ok(u.searchParams.has('asset_check'));
        startProbe();
        if (leave) await waitProbe;
        return route.fulfill({status:current?200:404});
      }
      if(u.pathname==='/static/space/cinema-view.js') return route.fulfill({status:404});
      if(u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
      if(u.pathname.startsWith('/static/') && req.method()==='GET') {
        if(live) return route.continue();
        const f = new URL(u.pathname.slice(8),root);
        if(f.href.startsWith(root.href)&&fs.existsSync(f)&&fs.statSync(f).isFile()) return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
      }
      return route.fulfill({status:404});
    });
    await page.goto(base+'/synthetic-compare#/space');
    await page.locator('.hk-space-root[data-posture="desk"]').waitFor();
    const mark='original-document';
    await page.evaluate(m=>window.fixtureDocument=m,mark);
    await page.evaluate(()=>{window.location.hash='#/space/cinema';});
    if (leave) {
      await started;
      await page.evaluate(()=>{window.location.hash='#/space';});
      await page.waitForFunction(()=>!location.hash.includes('/cinema'));
      const done=page.waitForResponse(r=>r.url().includes('asset_check='));
      releaseProbe();
      await done;
      await page.waitForTimeout(80);
      assert.equal(await page.getByText(/这个标签页的旧版资源已不可用/).count(),0,'superseded tab failure cannot show a late reload notice');
    } else {
    await page.getByText(current?'这一页加载失败，请再点一次重试':'这个标签页的旧版资源已不可用。先保存草稿，再刷新页面。',{exact:true}).waitFor();
    }
    assert.equal(probes,1,'only one public static HEAD is sent');
    assert.equal(await page.evaluate(()=>window.fixtureDocument),mark,'the shell did not reload automatically');
    assert.equal(await page.locator('.hk-space-root').getAttribute('data-posture'),'desk','the currently visible posture stays on screen');
    assert.deepEqual(errors,[]);
    await context.close();
    console.log('SPACE_BUILD_GONE',width,leave?'superseded':current?'transient':'missing');
  }
} finally { await browser.close(); }
