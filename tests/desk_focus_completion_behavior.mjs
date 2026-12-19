import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30740';
const session = {session_id:'synthetic-1',kind:'body_doubling',title:'合成计时',remaining_sec:600};
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createDeskView} from '/static/space/desk-view.js';
document.body.append(createDeskView({deskState:{},cartridge:{},companionPulse:{}}).root);
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage({reducedMotion:'reduce'});
  page.on('pageerror', err => console.error(err.message));
  let endCalls = 0;
  let ended = false;
  let holdPoll = false;
  let releasePoll;
  let pollCaptured;
  const captured = new Promise(resolve => { pollCaptured = resolve; });
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (url.pathname === '/api/life/adhd/active') {
      if (holdPoll) {
        holdPoll = false;
        await new Promise(resolve => { releasePoll = resolve; pollCaptured(); });
        return route.fulfill({json:{active_sessions:[session]},headers:{'x-fixture-delayed':'1'}});
      }
      return route.fulfill({json:{active_sessions:ended ? [] : [session]}});
    }
    if (url.pathname === '/api/life/adhd/sessions/synthetic-1/end' && route.request().method() === 'POST') {
      endCalls++;
      if (endCalls === 1) return route.fulfill({status:503,json:{error:'fixture failed'}});
      ended = true;
      return route.fulfill({json:{ok:true}});
    }
    if (url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (url.pathname.startsWith('/static/') && url.pathname.endsWith('.js')) {
      const file = path.resolve(root, url.pathname.slice('/static/'.length));
      if (file.startsWith(root) && fs.existsSync(file)) {
        return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(file,'utf8')});
      }
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const bar = page.locator('.sp-desk-focus-bar');
  await bar.getByText('合成计时').waitFor();
  const done = bar.getByRole('button',{name:'完成',exact:true});
  const failure = page.waitForResponse(response => response.status() === 503, {timeout:6000});
  await done.click();
  await (await failure).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await done.isEnabled(), true, 'release the complete button after a failed write');
  assert.equal(endCalls, 1, 'never automatically repeat the write');

  holdPoll = true;
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await captured;
  await done.click();
  await bar.waitFor({state:'hidden'});
  const delayed = page.waitForResponse(response => response.headers()['x-fixture-delayed'] === '1');
  releasePoll();
  await (await delayed).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await bar.count(), 0, 'the stale read must not resurrect a completed timer');
  assert.equal(endCalls, 2);
  console.log('desk_focus_completion_behavior OK');
} finally {
  await browser.close();
}
