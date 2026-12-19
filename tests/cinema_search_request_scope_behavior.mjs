import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30723';
const entry = process.env.CINEMA_ENTRY || '/static/space/cinema-view.js';
const styles = process.env.CINEMA_STYLE || '/static/space/space-cinema.css';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="${styles}"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '${entry}';
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
window.cinemaFixture = view;
</script>`;
const browser = await launchChromium();
try {
  const queries = [];
  const width=process.argv.includes('--mobile')?390:1280;
  const page = await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
  page.setDefaultTimeout(4500);
  const errors = [];
  page.on('pageerror', (error) => errors.push(String(error)));
  const pending = new Map();
  const fails = new Map();
  function hold(query) {
    let release, wake;
    const finished=new Promise(r=>release=r), started=new Promise(r=>wake=r);
    pending.set(query,{finished,wake});
    return {release, started};
  }
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (u.pathname === '/api/cinema/search') {
      const q=u.searchParams.get('q');
      queries.push(q);
      if(pending.has(q)) {const p=pending.get(q);pending.delete(q);p.wake();await p.finished;}
      if(fails.get(q)) {fails.delete(q);return route.fulfill({status:503,json:{error:'合成网络中断'}});}
      return route.fulfill({json:{items:[]}});

    }
    if (u.pathname === '/api/cinema/item/already-here') return route.fulfill({json:{id:'already-here',type:'Movie',name:'合成继续影片'}});
    if (u.pathname === '/api/cinema') return route.fulfill({json:{connected:true,continue:[{id:'already-here',type:'Movie',name:'合成继续影片'}],shelves:[]}});
    if (u.pathname.startsWith('/api/')) {
      if (!u.pathname.startsWith('/api/music/sessions/')) assert.equal(route.request().method(),'GET');
      return route.fulfill({json:{}});
    }
    if (u.pathname.startsWith('/static/') && /\.(js|css)$/.test(u.pathname)) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const input=page.locator('.sp-cin-search input, input.sp-cin-search').first();
  await input.waitFor({timeout:5000});
  // Type and deliberately enter a visible movie before the debounce. A
  // pending draft must not navigate away from the movie 320 ms later.
  await page.getByRole('button',{name:'详情',exact:true}).waitFor();
  await input.fill('还没提交的标题');
  await page.getByRole('button',{name:'详情',exact:true}).click();
  await page.getByRole('heading',{name:'合成继续影片',exact:true}).waitFor();
  await page.waitForTimeout(420);
  assert.equal(await page.getByRole('heading',{name:'合成继续影片',exact:true}).count(),1,
    'old search debounce must not replace the explicitly opened film');
  assert.deepEqual(queries,[],'abandoned drafts must not query after entering detail');
  assert.equal(await page.evaluate(()=>window.cinemaFixture.dismissBackLayer()),true);
  await input.waitFor();
  const first=hold('慢片名');
  await input.fill('慢片名');
  await input.press('Enter');
  await first.started;
  await input.fill('https://bangumi.invalid/synthetic-cinema');
  const answer=page.waitForResponse(r=>new URL(r.url()).searchParams.get('q')==='慢片名');
  first.release();
  await answer;
  await page.waitForTimeout(380);
  assert.equal(await page.getByText('库里没有「慢片名」',{exact:true}).count(),0,'late title search cannot offer to download the wrong title after a new link was pasted');
  await page.getByRole('status').getByText('按回车处理链接。').waitFor();
  assert.deepEqual(queries,['慢片名'],'pasting does not trigger a title search or submit a link');
  fails.set('需要重试',true);
  await input.fill('需要重试');
  await input.press('Enter');
  const retry=page.getByRole('button',{name:'重试搜索',exact:true});
  await retry.waitFor();
  assert.equal(await input.inputValue(),'需要重试');
  await retry.press('Enter');
  await page.getByText('库里没有「需要重试」',{exact:true}).waitFor();
  assert.deepEqual(queries,['慢片名','需要重试','需要重试']);
  // Inspect in the same browser task: the old title's download action must
  // stop being usable immediately, not after the debounce or network reply.
  const change=await input.evaluate(node => {
    node.value='改搜这一部';
    node.dispatchEvent(new InputEvent('input',{bubbles:true}));
    return {
      oldAction:[...document.querySelectorAll('button')].some(b=>b.textContent==='去下载' && b.getClientRects().length),
      focus:document.activeElement===node,
    };
  });
  assert.deepEqual(change,{oldAction:false,focus:true},'new draft cannot act on the previous title');
  await page.getByText('库里没有「改搜这一部」',{exact:true}).waitFor();
  assert.deepEqual(queries,['慢片名','需要重试','需要重试','改搜这一部']);
  await input.evaluate(node=>node.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true})));
  assert.equal(await page.getByRole('button',{name:'去下载',exact:true}).count(),0,'previous title must be retired during IME');
  await page.waitForTimeout(400);
  assert.deepEqual(queries,['慢片名','需要重试','需要重试','改搜这一部'],'composition must not fire a query');
  assert.deepEqual(errors,[]);
  console.log('CINEMA_SEARCH_INTENT_OK',width);
} finally { await browser.close(); }
