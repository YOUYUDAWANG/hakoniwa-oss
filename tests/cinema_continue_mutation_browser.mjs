import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { launchChromium } from './_playwright_helper.mjs';

const root = path.resolve(process.argv[2] || '.');
const base = 'https://cinema.watchlist.fixture';
const entry = process.env.HK_CINEMA_MODULE || '/hakoniwa/static/space/cinema-view.js';
const cont = { id: 'watched-a', name: '刚看过的电影', type: 'Movie', progress: { percent: 20 } };
const library = Array.from({ length: 18 }, (_, i) => ({ id: `m${i}`, type: 'Movie', name: `片库 ${i}` }));
const hold = () => {
  let release;
  return { promise: new Promise((resolve) => { release = resolve; }), release: () => release() };
};
const webkitPath = process.env.HK_TEST_PLAYWRIGHT;
const engine = webkitPath ? await (await import(webkitPath)).default.webkit.launch() : await launchChromium();
try {
  for (const width of [390, 1280]) {
    for (const action of ['mark', 'undo', 'hide', 'undo-hide']) {
      const page = await engine.newPage({ viewport: { width, height: 800 } });
      const started = hold(), finish = hold();
      const undo = action.startsWith('undo'), hide = action.endsWith('hide');
      const postPath = hide ? '/api/cinema/continue/hide' : '/api/cinema/played';
      let reads = 0, wallReads = 0;
      const writes = [], errors = [], external = [];
      page.on('pageerror', (error) => errors.push(error.message));
      try {
        await page.route('**/*', async (route) => {
          const { origin, pathname } = new URL(route.request().url());
          const json = (value) => route.fulfill({ json: value });
          if (origin !== base) { external.push(origin); return route.abort(); }
          if (pathname === '/') return route.fulfill({ contentType: 'text/html', body: `<!doctype html><meta charset=utf-8>
            <style>.sp-cin-scroll{height:340px;overflow:auto}.sp-cin-poster{display:block;height:70px}.sp-cin-menu{position:fixed;z-index:9}</style>
            <body><div id="toast-host"></div><script type="module">
            import {createCinemaView} from '${entry}';
            const view=createCinemaView();document.body.append(view.root);view.reveal();</script>` });
          if (pathname === '/hakoniwa/static/views/os-music.js') return route.fulfill({ contentType: 'text/javascript', body: 'export const musicPlayer={};' });
          if ((pathname.startsWith('/hakoniwa/static/') || pathname.startsWith('/static/')) && pathname.endsWith('.js')) {
            const filename = pathname.startsWith('/static/') ? '/hakoniwa' + pathname : pathname;
            return route.fulfill({ contentType: 'text/javascript', body: fs.readFileSync(path.join(root, filename)) });
          }
          if (pathname === '/static/os-music.css') return route.fulfill({ contentType: 'text/css', body: '' });
          if (pathname === '/api/music/autocontinue' && route.request().method() === 'GET') return json({ enabled: false });
          if (/^\/api\/music\/sessions\/[\w-]+$/.test(pathname) && route.request().method() === 'POST') {
            return json({ commands: [] }); // The packed app registers an empty local playback session.
          }
          if (pathname === '/favicon.ico') return route.fulfill({ status: 404 });
          if (pathname === '/api/cinema') {
            reads++;
            return json({ connected: true, shelves: [{ id: 'movies', name: '电影库' }],
              continue: undo ? (reads === 1 || writes.length === 2 ? [cont] : []) : (writes.length ? [] : [cont]) });
          }
          if (pathname === '/api/cinema/library/movies') {
            wallReads++;
            return json({ items: library, total: library.length });
          }
          if (pathname === '/api/cinema/schedule') return json({ days: [], following: [] });
          if (pathname === '/api/cinema/library/movies/genres') return json({ genres: [] });
          if (pathname === postPath && route.request().method() === 'POST') {
            writes.push(route.request().postDataJSON());
            if (!undo || writes.length === 2) { started.release(); await finish.promise; }
            return json({ ok: true });
          }
          external.push(pathname);
          return route.abort();
        });
        await page.goto(base);
        await page.getByRole('button', { name: /的更多操作/ }).click({ timeout: 3000 });
        await page.getByRole('menuitem', { name: hide ? '从继续观看拿掉' : '标成看过' }).click();
        if (undo) {
          await page.getByRole('tab', { name: '电影库' }).click();
          await page.getByRole('button', { name: '撤销' }).click();
        } else {
          await Promise.race([started.promise, new Promise((_, reject) => setTimeout(() => reject(new Error('no mark request')), 2000))]);
          await page.getByRole('tab', { name: '电影库' }).click();
        }
        await started.promise;
        const poster = page.getByRole('button', { name: '片库 7', exact: true });
        await poster.waitFor();
        await poster.evaluate((node) => {
          node.closest('.sp-cin-scroll').scrollTop = 430;
          node.focus({ preventScroll: true });
          node.dataset.originalCard = 'yes';
        });
        const pos = await page.locator('.sp-cin-scroll').evaluate((node) => node.scrollTop);
        const reqs = wallReads;
        assert.ok(pos > 100, 'fixture must scroll');
        const responsePath = hide && !undo ? postPath : '/api/cinema';
        const refreshed = page.waitForResponse((res) => new URL(res.url()).pathname === responsePath);
        finish.release();
        await refreshed;
        await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
        const end = await page.locator('.sp-cin-scroll').evaluate((node) => node.scrollTop);
        const active = await page.evaluate(() => document.activeElement?.getAttribute('aria-label'));
        console.log({ width, action, pos, end, active, reqs, wallReads });
        assert.equal(end, pos);
        assert.equal(active, '片库 7');
        assert.equal(await poster.getAttribute('data-original-card'), 'yes');
        assert.equal(wallReads, reqs);
        const flag = hide ? 'hide' : 'played';
        assert.deepEqual(writes, [{ id: cont.id, [flag]: true }, ...(undo ? [{ id: cont.id, [flag]: false }] : [])]);
        assert.deepEqual(errors, []);
        assert.deepEqual(external, []);
      } catch (error) {
        console.error({ width, action, errors, external });
        throw error;
      } finally { finish.release(); await page.close(); }
    }
  }
} finally { await engine.close(); }
