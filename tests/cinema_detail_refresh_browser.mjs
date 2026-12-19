import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { launchChromium } from './_playwright_helper.mjs';
const root = path.resolve(process.argv[2] || '.');
const base = 'http://cinema.fixture.test';
const series = {
  id: 'series', type: 'Series', name: '合成剧', season_id: 's1',
  seasons: [{ id: 's1', name: '第一季' }, { id: 's2', name: '第二季' }],
  episodes: [{ id: 'e1', name: '首季合成集', type: 'Episode' }],
};
const second = { episodes: [{ id: 'e2', name: '次季合成集', type: 'Episode' }] };

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}
const browser = await launchChromium();
let failed = false;
try {
  for (const width of [390, 1280]) {
    for (const scenario of ['initial-failure', 'background-failure', 'background-success', 'access-loss', 'season-failure', 'season-race']) {
      const page = await browser.newPage({ viewport: { width, height: 800 } });
      const errors = [], unexpected = [];
      page.on('pageerror', (e) => errors.push(e.message));
      try {
        let reads = 0, seasonReads = 0;
        const sawRefreshSeason = deferred(), releaseRefresh = deferred();
        await page.route('**/*', async (route) => {
          const { pathname, origin } = new URL(route.request().url());
          const json = (value, status = 200) => route.fulfill({ json: value, status });
          const error = () => json({ detail: '合成超时' }, 500);
          if (origin !== base) { unexpected.push(origin); return route.abort(); }
          if (pathname === '/') return route.fulfill({ contentType: 'text/html', body: `<!doctype html><meta charset="utf-8"><div id="toast-host"></div><script type="module">import { createCinemaView } from '/hakoniwa/static/space/cinema-view.js';const view=createCinemaView();document.body.append(view.root);view.openTarget({item:'series'});</script>` });
          if (pathname === '/hakoniwa/static/views/os-music.js') return route.fulfill({ contentType: 'text/javascript', body: 'export const musicPlayer={};' });
          if (pathname.startsWith('/hakoniwa/static/') && pathname.endsWith('.js')) {
            return route.fulfill({ contentType: 'text/javascript', body: fs.readFileSync(path.join(root, pathname)) });
          }
          if (pathname === '/api/cinema/played' && route.request().method() === 'POST') return json({ ok: true });
          if (pathname === '/api/cinema/item/series') {
            reads += 1;
            if ((scenario === 'initial-failure' && reads === 1) || (scenario === 'background-failure' && reads === 2)) return error();
            if (scenario === 'access-loss' && reads === 2) return json({ detail: '请登录' }, 401);
            const score = width === 390 ? 'AniList 73%' : 'Bangumi 7.8 · AniList 75%';
            return json({ ...series, score, rating: 8.5, progress: { played: reads > 1 } });
          }
          if (pathname === '/api/cinema/episodes/series/s1') return json({ episodes: series.episodes });
          if (pathname === '/api/cinema/episodes/series/s2') {
            seasonReads += 1;
            if (seasonReads === 1) return json(second);
            sawRefreshSeason.resolve();
            if (scenario === 'season-race') {
              await releaseRefresh.promise;
              return json({ episodes: [{ id: 'old', name: '旧刷新合成集', type: 'Episode' }] });
            }
            return error();
          }
          unexpected.push(pathname);
          return route.abort();
        });
        await page.goto(base);
        const heading = page.getByRole('heading', { name: '合成剧' });
        const mark = page.getByRole('button', { name: '整部标成看过', exact: true });
        const tab = (i) => page.getByRole('tab', { name: i === 1 ? '第一季' : '第二季' });
        const clickAndWait = async (button, responsePath) => {
          await Promise.all([page.waitForResponse((r) => new URL(r.url()).pathname === responsePath, { timeout: 3000 }), button.click({ timeout: 3000 })]);
          await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
        };
        if (scenario === 'initial-failure') {
          await page.getByText(/读不到/).waitFor({ timeout: 3000 });
          await page.getByRole('button', { name: '重试详情' }).click({ timeout: 1000 });
          await heading.waitFor({ timeout: 3000 });
        } else {
          await heading.waitFor({ timeout: 3000 });
          assert.equal(await page.locator('.sp-cin-kicker.is-meta').textContent(),
            (width === 390 ? 'AniList 73%' : '★ 7.8'));
          if (scenario.startsWith('season')) {
            await clickAndWait(tab(2), '/api/cinema/episodes/series/s2');
            assert.equal(await tab(2).getAttribute('aria-selected'), 'true');
          }
          if (scenario === 'season-race') {
            await mark.click();
            await Promise.race([sawRefreshSeason.promise, new Promise((_, no) => setTimeout(() => no(new Error('no pending refresh')), 3000))]);
            try {
              await clickAndWait(tab(1), '/api/cinema/episodes/series/s1');
              assert.equal(await tab(1).getAttribute('aria-selected'), 'true');
            } finally {
              const done = page.waitForResponse((r) => new URL(r.url()).pathname.endsWith('/series/s2'), { timeout: 3000 });
              releaseRefresh.resolve();
              await done;
              await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
            }
            assert.equal(await tab(1).getAttribute('aria-selected'), 'true');
            assert.equal(await page.locator('.sp-cin-ep').count(), 1);
            assert.match(await page.locator('.sp-cin-ep').innerText(), /首季合成集/);
          } else {
            await clickAndWait(mark, scenario === 'season-failure' ? '/api/cinema/episodes/series/s2' : '/api/cinema/item/series');
            if (scenario === 'access-loss') {
              assert.equal(await heading.count(), 0);
              await page.getByText('读不到：请登录', { exact: true }).waitFor({ timeout: 3000 });
              await page.getByRole('button', { name: '重试详情' }).waitFor({ timeout: 3000 });
            } else {
              assert.ok(await heading.isVisible(), '详情在静默刷新失败后仍应可见');
            }
            if (scenario === 'background-success') {
              await page.getByRole('button', { name: '整部标成没看过', exact: true }).waitFor({ timeout: 3000 });
            }
            if (scenario === 'season-failure') {
              assert.equal(await tab(2).getAttribute('aria-selected'), 'true');
              assert.match(await page.locator('.sp-cin-ep').innerText(), /次季合成集/);
            }
          }
        }
        assert.deepEqual(errors, []);
        assert.deepEqual(unexpected, []);
        console.log(`PASS ${width} ${scenario}`);
      } catch (e) {
        failed = true;
        console.error(`FAIL ${width} ${scenario}: ${e.message}`, errors, unexpected);
      } finally {
        await page.close();
      }
    }
  }
} finally {
  await browser.close();
}
if (failed) process.exitCode = 1;
