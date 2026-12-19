import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:40691';
const root = new URL('../hakoniwa/static/', import.meta.url);
const review = `<!doctype html><meta charset="utf-8"><script type="module">
import { buildThatDaySection } from '/static/space/review-that-day.js';
const chapter = {slug:'target-original',title:'合成的旧章节',lifecycle:'folded',chapter_note:'最后只留下那一张'};
const ordinary = {slug:'ordinary',title:'非封存的普通器物'};
const dom = buildThatDaySection({frozen:true,page:{creations:[ordinary,chapter,chapter]},date:'2026-12-06'},{llmReady:false});
if (dom) document.body.append(dom);
</script>`;
const browser = await launchChromium();
try {
  for (const [width, outcome] of [390,1280].flatMap(width => ['exact','missing','anonymous','wrong-status','retry'].map(outcome => [width,outcome]))) {
    const context = await browser.newContext({ viewport: { width, height: 844 } });
    const page = await context.newPage();
    const errors = [], archiveReads = [], writes = [];
    let recovered = false;
    context.on('page', p => p.on('pageerror', e => errors.push(e.message)));
    page.on('pageerror', e => errors.push(e.message));
    const old = { slug:'target-original',title:'合成的旧章节',kind:'mini_tool',version:1,code_html:'<h1>正确的章节</h1>' };
    const other = { slug:'ordinary',title:'非封存的普通器物',lifecycle:{status:'active',ephemeral:true} };
    await context.route('**/*', route => {
      const req = route.request(), u = new URL(req.url());
      if (u.origin !== base) return route.abort();
      if (req.method() !== 'GET') {
        // Existing review import starts a music heartbeat; none of it leaves this fixture.
        if (!u.pathname.startsWith('/api/music/sessions/')) writes.push(u.pathname);
        return route.abort();
      }
      if (u.pathname === '/fake-frozen-day') return route.fulfill({contentType:'text/html',body:review});
      if (u.pathname === '/api/sanctuary/ephemeral') return route.fulfill(outcome === 'anonymous' ? {status:401,json:{}} : {json:{active:[other],archived:[]}});
      if (u.pathname.startsWith('/api/sanctuary/creations/')) {
        archiveReads.push(u.pathname);
        if (outcome === 'missing') return route.fulfill({status:404,json:{}});
        if (outcome === 'retry' && !recovered) return route.fulfill({status:503,json:{}});
        return route.fulfill({json:u.pathname.endsWith('/kv') ? {data:{_ephemeral_lifecycle:JSON.stringify({
          status:outcome==='wrong-status'?'active':'archived', folded_day:'2026-12-06',chapter_note:'最后只留下那一张',
        })}} : old});
      }
      if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
      if (u.pathname.startsWith('/static/')) {
        if (live) return route.continue();
        const name = u.pathname.endsWith('/') ? u.pathname + 'index.html' : u.pathname;
        const f = new URL(name.slice(8),root);
        if (f.href.startsWith(root.href) && fs.existsSync(f) && fs.statSync(f).isFile()) {
          return route.fulfill({contentType:name.endsWith('.js')?'text/javascript':name.endsWith('.css')?'text/css':'text/html',body:fs.readFileSync(f)});
        }
      }
      return route.abort();
    });
    await page.goto(base+'/fake-frozen-day');
    await page.getByText('日页收录的器物 · 1 件',{exact:true}).click();
    assert.equal(await page.getByText('非封存的普通器物').count(),0);
    assert.equal(await page.getByText('最后只留下那一张').isVisible(),true);
    assert.deepEqual(archiveReads,[]);
    const waiting = context.waitForEvent('page');
    await page.getByRole('link',{name:'合成的旧章节'}).click();
    const tab = await waiting;
    if (outcome === 'anonymous') {
      await tab.getByRole('link',{name:'登录箱庭'}).waitFor();
      assert.match(await tab.locator('#demo-copy').textContent(),/这里是试玩/);
      assert.deepEqual(archiveReads,[]);
    } else if (outcome === 'exact' || outcome === 'retry') {
      if (outcome === 'retry') {
        await tab.getByText('暂时打不开这个封存章节',{exact:true}).waitFor();
        recovered = true;
        await tab.getByRole('button',{name:'重试打开原章',exact:true}).click();
      }
      await tab.getByText('已折入 2026-12-06 日页 · 原件与全部数据保留未删除',{exact:true}).waitFor();
      const iframe = tab.frameLocator('#instrument-frame');
      await iframe.getByText('正确的章节',{exact:true}).waitFor();
      assert.equal(await iframe.locator('html').getAttribute('data-hk-readonly'),'1');
      assert.equal(await tab.locator('#fold-btn').isVisible(),false);
    } else {
      await tab.getByText('没有找到链接对应的封存章节',{exact:true}).waitFor();
      assert.equal(await tab.locator('#stage-title').isVisible(),false);
    }
    if (outcome !== 'anonymous') {
      const expected = ['/api/sanctuary/creations/target-original','/api/sanctuary/creations/target-original/kv'];
      assert.deepEqual(archiveReads.sort(),(outcome==='retry' ? [...expected,...expected] : expected).sort());
    }
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log(width+'/'+outcome+': exact, read-only for the original archived object, no unrelated fallback or write');
    await context.close();
  }
} finally {
  await browser.close();
}
