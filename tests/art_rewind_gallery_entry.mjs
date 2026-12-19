import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const baseline = process.argv.includes('--baseline');
const source = process.argv.find(arg => /^music-stage-view-[A-Z0-9]+\.js$/.test(arg));
const prevArg = process.argv.find(arg => arg.startsWith('--prev='))?.slice('--prev='.length);
const prevSource = prevArg || (source === 'music-stage-view-IZHOFJP3.js' ? 'music-stage-view-PREV0001.js' : 'music-stage-view-IZHOFJP3.js');
assert.ok(source);
assert.notEqual(prevSource, source, 'cross-version fixture must use a distinct previous chunk name');
const site = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:40238';
const staticDir = new URL('../hakoniwa/static/', import.meta.url);
const distManifest = JSON.parse(fs.readFileSync(new URL('dist/manifest.json', staticDir), 'utf8'));
const lazyCss = distManifest.css['/static/space/space-music.css'];
const useSyntheticPrevChunk = !(live && prevArg);
const prevChunkFixtureBody = useSyntheticPrevChunk
  ? `${fs.readFileSync(new URL('dist/c/' + source, staticDir), 'utf8')}\nexport const __hkPrevVersionChunk = ${JSON.stringify(prevSource)};\n`
  : null;
const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="${distManifest.bootCss}"><link rel="stylesheet" href="${lazyCss}">
<div id="harness" class="hk-space-root"></div><div id="toast-host" popover="manual"></div>
<script type="module">
import { createMusicStageView } from '/static/dist/c/${source}';
localStorage.setItem('hk.space.music.mode','library');
const music = createMusicStageView({});
document.querySelector('#harness').append(music.root);
music.reveal();
</script>`;
const browser = await launchChromium();
try {
  for (const width of [320, 390, 1280]) {
    const context = await browser.newContext({ viewport: { width, height: 830 }, hasTouch: width < 800, isMobile: width < 800 });
    const page = await context.newPage();
    const errs = [], loadPages = [], labSideEffects = [];
    let prevChunkHits = 0;
    page.on('pageerror', e => errs.push(e.message));
    context.on('page', p => p.on('pageerror', e => errs.push(e.message)));
    await context.route('**/*', route => {
      const req = route.request(), u = new URL(req.url());
      if (u.origin !== site) return route.abort();
      if (u.pathname === '/synthetic-gallery') return route.fulfill({ contentType: 'text/html', body: html });
      if (u.pathname === '/synthetic.svg') return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="290"><rect width="480" height="290" fill="orange"/></svg>' });
      if (req.headers().referer?.includes('/static/lab/art-rewind/') && (u.pathname.startsWith('/api/') || req.method() !== 'GET')) {
        labSideEffects.push([req.method(),u.pathname]); return route.abort();
      }
      if (u.pathname === '/api/music/song-art/gallery' && req.method() === 'GET') {
        const pos = Number(u.searchParams.get('offset'));
        loadPages.push(pos);
        return route.fulfill({ json: { items: [{ image_id: pos + 1, title: '合成曲绘 ' + (pos + 1), url: '/synthetic.svg' }], total: 2, next_offset: pos ? null : 1 } });
      }
      if (u.pathname.startsWith('/api/')) return route.fulfill({ json: {} });
      if (u.pathname === '/static/dist/c/' + prevSource && req.method() === 'GET') {
        prevChunkHits += 1;
        if (!useSyntheticPrevChunk) return route.continue();
        return route.fulfill({ contentType: 'text/javascript', body: prevChunkFixtureBody });
      }
      if (u.pathname.startsWith('/static/') && req.method() === 'GET') {
        if (live) return route.continue();
        const f = new URL(u.pathname.slice(8), staticDir);
        if (f.href.startsWith(staticDir.href) && fs.existsSync(f) && fs.statSync(f).isFile()) {
          const contentType = u.pathname.endsWith('.js') ? 'text/javascript' : u.pathname.endsWith('.css') ? 'text/css' :
            u.pathname.endsWith('.svg') ? 'image/svg+xml' : u.pathname.endsWith('.html') ? 'text/html' : 'application/octet-stream';
          return route.fulfill({ contentType, body: fs.readFileSync(f) });
        }
      }
      return route.fulfill({ status: 404, body: '' });
    });
    await page.goto(site + '/synthetic-gallery');
    await page.getByRole('button', { name: '曲绘画册', exact: true }).click({ timeout:6000 });
    await page.getByRole('img', { name: '合成曲绘 1', exact: true }).waitFor();
    const link = page.getByRole('link', { name: /看曲绘猜歌/ });
    if (baseline) {
      assert.equal(await link.count(), 0);
      console.log(`${width}: no route into art replay from the existing artbook`);
      await context.close();
      continue;
    }
    await link.waitFor();
    const box = await link.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width, 'link is fully visible');
    if (width < 800) assert.ok(box.height >= 44, 'mobile link has a 44px target');
    await page.getByRole('button', { name: /展开更多/ }).press('Space');
    await page.getByRole('img', { name: '合成曲绘 2', exact: true }).waitFor();
    const popupEvent = context.waitForEvent('page');
    await link.press('Enter');
    const popup = await popupEvent;
    await popup.getByRole('heading', { name: '听图' }).waitFor();
    assert.equal(new URL(popup.url()).pathname, '/static/lab/art-rewind/index.html');
    await popup.close();
    assert.equal(await page.getByRole('img', { name: '合成曲绘 2', exact: true }).isVisible(), true);
    const prevCheck = await page.evaluate(async ({ curr, prev }) => {
      const [currMod, prevMod] = await Promise.all([
        import('/static/dist/c/' + curr),
        import('/static/dist/c/' + prev),
      ]);
      return {
        currType: typeof currMod.createMusicStageView,
        prevType: typeof prevMod.createMusicStageView,
        distinctModules: currMod !== prevMod,
        fixtureTag: prevMod.__hkPrevVersionChunk ?? null,
      };
    }, { curr: source, prev: prevSource });
    assert.equal(prevCheck.currType, 'function');
    assert.equal(prevCheck.prevType, 'function');
    assert.equal(prevCheck.distinctModules, true);
    if (useSyntheticPrevChunk) {
      assert.equal(prevCheck.fixtureTag, prevSource);
    }
    assert.ok(prevChunkHits >= 1, 'previous-version chunk route must actually be fetched');
    assert.deepEqual(loadPages, [0,1]);
    assert.deepEqual(labSideEffects, []);
    assert.deepEqual(errs, []);
    console.log(`${width}: real gallery entry ${Math.round(box.width)}×${Math.round(box.height)} opens demo, preserves the second page, and leaves preceding bundles usable`);
    await context.close();
  }
} finally {
  await browser.close();
}
