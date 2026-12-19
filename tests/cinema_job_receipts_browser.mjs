// Recent cinema jobs are not an episode checklist for this search or a chat turn.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const base = 'http://127.0.0.1:31580';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-cinema.css"><style>.sp-cin-posture{height:100vh}</style>
<div id="toast-host" popover="manual"></div><script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
const real = window.setTimeout;
window.setTimeout = (fn, ms, ...args) => ms === 8000 ? (window.jobsPoll = fn, -1) : real(fn, ms, ...args);
const view = createCinemaView(); document.body.append(view.root); view.reveal();
</script>`;
const jobs = [
  {id:3, title:'纸船 S02E03', status:'in_library', tmdb_id:11},
  {id:4, title:'纸船 S02E04', status:'submitted'},
  {id:5, title:'纸船 S02E05', status:'duplicate'},
  {id:6, title:'纸船 S02E06', status:'failed', message:'来源不可用'},
  {id:7, title:'纸船 S02E07', status:'offline', message:'当前库内已有集：[7]', tmdb_id:11},
];
const refresh = {details:[jobs[0], {...jobs[1], verified:false}, jobs[4]]};
const mismatched = {details:[{...jobs[0], title:'纸船 S01E03'}, {...jobs[4], id:10}]};

const browser = await launchChromium();
try {
  for (const width of [390,1280]) {
    const page = await browser.newPage({viewport:{width,height:844}});
    page.setDefaultTimeout(5000);
    const writes = [], errors = [], requests = [];
    let reply = {json:{ok:true,jobs}};
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', async route => {
      const req = route.request(), u = new URL(req.url()), p = u.pathname;
      if (u.origin !== base) return route.abort();
      if (p.startsWith('/api/music/sessions/')) return route.fulfill({status:204});
      if (p === '/api/cinema/media/ingest') {
        requests.push(req.postDataJSON());
        return route.fulfill({json:[
          {state:'failed',message:'刮削失败',retry:'a'.repeat(24)},
          {state:'failed',message:'片库刷新失败',retry:'refresh'},
          {state:'waiting',message:'等待片库确认'},
        ][requests.length-1]});
      }
      if (req.method() !== 'GET') { writes.push(p); return route.abort(); }
      if (p === '/') return route.fulfill({contentType:'text/html',body:html});
      if (p.startsWith('/static/')) return route.fulfill({contentType:p.endsWith('.js')?'text/javascript':'text/css',body:await readFile('hakoniwa'+p)});
      if (p === '/api/cinema') return route.fulfill({json:{connected:true,shelves:[{id:'fixture',name:'合成片库'}]}});
      if (p === '/api/cinema/search') return route.fulfill({json:{items:[]}});
      if (p === '/api/cinema/media/sources') return route.fulfill({json:{ok:true,candidates:[{title:'示例'}]}});
      if (p === '/api/cinema/media/jobs') return route.fulfill(reply);
      return route.fulfill({json:{}});
    });
    await page.goto(base);
    const q = page.locator('.sp-cin-search input, input.sp-cin-search').first();
    await q.fill('纸船');
    await q.press('Enter');
    await page.getByRole('button',{name:'去下载',exact:true}).click();
    const panel = page.locator('.sp-cin-bring');
    const rows = panel.locator('.sp-cin-jobs');
    await rows.getByText('纸船 S02E04').waitFor();
    const poll = async next => {
      reply = next;
      await page.waitForFunction(() => typeof window.jobsPoll === 'function');
      await page.evaluate(() => { const f=window.jobsPoll; window.jobsPoll=null; f(); });
      await page.waitForFunction(() => typeof window.jobsPoll === 'function' || !document.querySelector('.sp-cin-jobs'));
    };
    assert.match(await rows.innerText(), /上次登记已入库/);
    await poll({json:{ok:true,jobs,refresh}});
    const text = await rows.innerText();
    assert.match(text, /本次核到已入库/);
    assert.match(text, /已提交请求 · 入库未核实/);
    assert.match(text, /来源返回重复/);
    assert.match(text, /提交失败 · 来源不可用/);
    assert.match(text, /本次核到尚未入库/);
    assert.doesNotMatch(text, /已转存|整理中|当前库内已有集|S02E08/);
    await rows.getByRole('button',{name:'立即整理入库'}).click();
    await rows.getByText('刮削失败',{exact:true}).waitFor();
    await poll({json:{ok:true,jobs,refresh}});
    await rows.getByRole('button',{name:'重试失败步骤'}).click();
    await rows.getByRole('button',{name:'重试刷新'}).click();
    await rows.getByText('等待片库确认',{exact:true}).waitFor();
    assert.deepEqual(requests,[{title:'纸船'},{retry_id:'a'.repeat(24)},{refresh_only:true}]);
    await poll({json:{ok:true,jobs,refresh:mismatched}});
    assert.doesNotMatch(await rows.innerText(), /本次核到/);
    await poll({status:503,json:{error:'不可用'}});
    assert.match(await rows.innerText(), /未能刷新/);
    assert.equal(await rows.locator('button').count(), 0);
    assert.equal(await panel.locator('.sp-cin-srcs').evaluate(n => n.inert), true);
    await poll({json:{ok:true,jobs,refresh}});
    assert.equal(await panel.locator('.sp-cin-srcs').evaluate(n => n.inert), false);
    await poll({json:{ok:true,jobs:[]}});
    assert.equal(await rows.locator('.sp-cin-job').count(), 0);
    await poll({json:{ok:true,jobs,refresh}});
    await poll({status:403,json:{error:'forbidden'}});
    assert.doesNotMatch(await panel.innerText(), /纸船/);
    assert.equal(await panel.locator('button').count(), 0);
    assert.deepEqual(writes, []);
    assert.deepEqual(errors, []);
    console.log('CINEMA_JOB_RECEIPTS_OK', width);
    await page.close();
  }
} finally { await browser.close(); }
