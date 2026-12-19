import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30745';
const html = `<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/space/space-calendar.css"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCalendarView} from '/static/space/calendar-view.js';
const v = createCalendarView({snapshot:{month:'2026-12',selected_date:'2026-12-06',today:'2026-12-06',days:[]}});
document.body.append(v.root);
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
  let startedFirst, releaseFirst;
  const started = new Promise(resolve=>{startedFirst=resolve;});
  const held = new Promise(resolve=>{releaseFirst=resolve;});
  const requests = [];
  const rejected = new Set();
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/space/calendar') {
      const month = u.searchParams.get('month');
      requests.push(month);
      if (requests.length === 1) { startedFirst(); await held; }
      if (rejected.has(month)) return route.fulfill({status:422,json:{detail:'合成日期失败'}});
      return route.fulfill({json:{month, selected_date:u.searchParams.get('selected'), today:'2026-12-06',days:[]}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && /\.(js|css)$/.test(u.pathname)) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const next = page.getByRole('button',{name:'下个月',exact:true});
  const title = page.locator('.sp-cal-month-title');
  await next.waitFor();
  const {width,height} = await next.boundingBox();
  assert.ok(width>=44 && height>=44, 'touch devices need a full month navigation hit area');
  await next.tap();
  await started;
  const second = page.waitForResponse(r=>new URL(r.url()).pathname==='/api/space/calendar');
  await next.tap();
  await second;
  try {
    assert.deepEqual(requests.slice(0,2),['2027-01','2027-02'],'two taps must advance two months, including year boundary');
  } finally {
    releaseFirst();
  }
  await title.filter({hasText:/2月/}).waitFor();
  await page.waitForTimeout(130);
  assert.match(await title.innerText(),/2月/,'late January cannot rewind February');

  rejected.add('2027-03');
  await next.tap();
  await page.getByText('合成日期失败',{exact:true}).waitFor();
  assert.match(await title.innerText(),/2月/);
  rejected.clear();
  const retry = page.waitForResponse(r=>new URL(r.url()).searchParams.get('month')==='2027-03');
  await next.tap();
  await retry;
  await title.filter({hasText:/3月/}).waitFor();
  console.log('space_calendar_month_intent_behavior OK');
} finally {
  await browser.close();
}
