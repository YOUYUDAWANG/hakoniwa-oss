import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30751';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createObservatoryView} from '/static/space/observatory-view.js';
const pulse = {upcoming_schedule:[{id:'fixture',title:'合成日程',start_at:'2026-12-06T02:00:00Z',is_local:true,undo_item_id:41}]};
const view = createObservatoryView({snapshot:{rhythm:{}},companionPulse:pulse,initialBoard:'rhythm',now:new Date('2026-12-05T22:00:00Z')});
document.body.append(view.root);
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage({viewport:{width:390,height:844},reducedMotion:'reduce'});
  page.setDefaultTimeout(4500);
  let attempts = 0;
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (u.pathname === '/api/space/schedule/undo' && route.request().method()==='POST') {
      assert.deepEqual(route.request().postDataJSON(),{undo_item_id:41});
      if (++attempts === 1) return route.fulfill({status:422,json:{detail:'合成撤回失败'}});
      return route.fulfill({json:{ok:true}});
    }
    if (u.pathname === '/api/space/companion_pulse') return route.fulfill({json:{upcoming_schedule:[]}});
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const undo = page.getByRole('button',{name:'撤回日程「合成日程」',exact:true});
  await undo.click();
  await page.getByText('合成撤回失败',{exact:true}).waitFor();
  assert.equal(await undo.isEnabled(),true,'失败后同一个按钮应该能重试');
  assert.equal(attempts,1,'不能自动重复提交');
  await undo.click();
  await undo.waitFor({state:'hidden'});
  assert.equal(attempts,2);
  console.log('space_rhythm_undo_retry_behavior OK');
} finally {
  await browser.close();
}
