import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30746';
const cells = ['06','07','08'].map(n=>({date:`2026-12-${n}`,day:Number(n),in_month:true}));
const html = `<!doctype html><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCalendarView} from '/static/space/calendar-view.js';
const cells = ${JSON.stringify(cells)};
window.focusedDates = [];
const v = createCalendarView({onPresenceChange:info=>window.focusedDates.push(info.label),
  snapshot:{year:2026,month:'2026-12',selected_date:'2026-12-06',today:'2026-12-06',cells,selected_detail:{date:'2026-12-06'}}});
document.body.append(v.root);
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  let startedFirst, releaseFirst;
  let reject = false;
  const started = new Promise(resolve=>{startedFirst=resolve;});
  const held = new Promise(resolve=>{releaseFirst=resolve;});
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/space/calendar') {
      const selected = u.searchParams.get('selected');
      if (selected==='2026-12-07') { startedFirst(); await held; }
      if (reject && selected==='2026-12-06') return route.fulfill({status:422,json:{detail:'合成日程读取失败'}});
      return route.fulfill({json:{year:2026,month:'2026-12',selected_date:selected,today:'2026-12-06',cells,selected_detail:{date:selected}}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.locator('[data-cal-date="2026-12-06"]').focus();
  await page.keyboard.press('ArrowRight');
  await started;
  await page.keyboard.press('ArrowRight');
  await page.waitForFunction(()=>document.activeElement?.dataset.calDate==='2026-12-08');
  const old = page.waitForResponse(r=>new URL(r.url()).searchParams.get('selected')==='2026-12-07');
  const context = await page.evaluate(()=>window.focusedDates.at(-1));
  releaseFirst();
  await old;
  await page.waitForTimeout(130);
  assert.equal(await page.evaluate(()=>document.activeElement?.dataset.calDate),'2026-12-08','older day cannot reset keyboard focus');
  assert.equal(await page.evaluate(()=>window.focusedDates.at(-1)),context,'older day cannot reset visible context');
  assert.equal(await page.locator('[data-cal-date="2026-12-08"]').getAttribute('aria-pressed'),'true');
  reject = true;
  const oldDate=page.locator('[data-cal-date="2026-12-06"]');
  await oldDate.click();
  await page.getByText('合成日程读取失败',{exact:true}).waitFor();
  assert.match(await page.locator('.sp-cal-detail-date').innerText(),/8日/);
  assert.equal(await oldDate.getAttribute('aria-pressed'),'false','a failed day cannot look selected while the old day still supplies the details');
  assert.equal(await page.locator('[data-cal-date="2026-12-08"]').getAttribute('aria-pressed'),'true');
  assert.equal(await oldDate.evaluate(n=>document.activeElement===n),true,'failed selection does not throw keyboard focus away');
  reject = false;
  await oldDate.press('Enter');
  await page.locator('.sp-cal-detail-date').filter({hasText:/6日/}).waitFor();
  assert.equal(await oldDate.getAttribute('aria-pressed'),'true');
  console.log('space_calendar_day_focus_behavior OK');
} finally {
  await browser.close();
}
