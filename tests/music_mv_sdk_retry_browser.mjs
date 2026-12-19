import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30738';
const sdk = 'https://www.youtube.com/iframe_api';
const browser = await launchChromium();
try {
  const page = await browser.newPage({reducedMotion:'reduce'});
  let sdkRequests = 0;
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.href === sdk) {
      sdkRequests++;
      if (sdkRequests === 2) return route.abort();
      const body = sdkRequests === 1 || sdkRequests === 4 ? '/* no ready callback */'
        : `window.YT = {Player: function Player(_, opts) {
          if (opts) {
            const n = window.playersCreated = (window.playersCreated || 0) + 1;
            if (location.search === '?iframe' && n === 1) window.lateReady = opts.events.onReady;
            else queueMicrotask(opts.events.onReady);
          }
          this.setVolume = () => {}; this.playVideo = () => { window.playedMv = true; };
          this.destroy = () => { window.playerDestroyed = (window.playerDestroyed || 0) + 1; };
        }}; window.onYouTubeIframeAPIReady();`;
      return route.fulfill({contentType:'text/javascript', body});
    }
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:`<!doctype html>
<script type="module">
import {createMv, loadYouTube} from '/static/space/music-mv.js';
if (location.search === '?view' || location.search === '?iframe') {
  const mv = createMv();
  document.body.append(mv.chip, mv.layer);
  mv.setSong({id:'synthetic'});
}
window.previousCalls = 0;
window.previousReady = window.onYouTubeIframeAPIReady = () => { window.previousCalls++; };
window.trySdk = () => {
  const first = loadYouTube();
  window.samePromise = first === loadYouTube();
  first.then(api => { window.result = api?.Player ? 'ready' : 'missing'; },
             err => { window.result = err.message; });
};
</script>`});
    if (url.pathname === '/api/music/mv/synthetic') return route.fulfill({json:{video:{id:'fixture-video'}}});
    if (url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (url.pathname === '/static/views/os-music.js') return route.fulfill({contentType:'text/javascript', body:`
      export const musicAuto = {}, musicRadio = {}, coverUrl = () => '', mmss = () => '';
      window.audioCommands = [];
      export const musicPlayer = {audio:{volume:.7}, has:() => true, current:() => ({duration:200}),
        duration:() => 200, meta:() => ({position:0, volume:.7, status:location.search === '?iframe' ? 'playing' : 'paused'}),
        command: async cmd => { window.audioCommands.push(cmd); }};
    `});
    if (url.pathname.startsWith('/static/') && url.pathname.endsWith('.js')) {
      const file = path.resolve(root, url.pathname.slice('/static/'.length));
      if (file.startsWith(root) && fs.existsSync(file)) {
        return route.fulfill({contentType:'text/javascript', body:fs.readFileSync(file,'utf8')});
      }
    }
    return route.fulfill({status:404});
  });
  await page.clock.install();
  await page.goto(base);
  await page.waitForFunction(() => typeof window.trySdk === 'function', null, {timeout:5000});
  assert.equal(sdkRequests, 0, 'do not load YouTube until requested');
  const firstResponse = page.waitForResponse(sdk);
  await page.evaluate(() => window.trySdk());
  await firstResponse;
  assert.equal(await page.evaluate(() => window.samePromise), true, 'concurrent callers share one request');
  await page.clock.fastForward(12500);
  assert.equal(await page.evaluate(() => window.result), 'YouTube 连接超时');
  assert.equal(await page.evaluate(() => window.onYouTubeIframeAPIReady === window.previousReady), true);
  assert.equal(await page.locator(`script[src="${sdk}"]`).count(), 0, 'remove the timed-out script');
  await page.evaluate(() => { window.result = ''; window.trySdk(); });
  await page.waitForFunction(() => window.result, null, {timeout:5000});
  assert.equal(await page.evaluate(() => window.result), 'YouTube 连不上');
  await page.evaluate(() => { window.result = ''; window.trySdk(); });
  await page.waitForFunction(() => window.result, null, {timeout:5000});
  assert.equal(await page.evaluate(() => window.result), 'ready');
  assert.equal(await page.evaluate(() => window.previousCalls), 1, 'preserve another widget’s callback');
  assert.equal(await page.evaluate(() => window.onYouTubeIframeAPIReady === window.previousReady), true);
  assert.equal(sdkRequests, 3, 'retry only when explicitly requested');
  await page.goto(base + '?view');
  const toggle = page.getByRole('button',{name:'MV',exact:true});
  await toggle.waitFor();
  const viewResponse = page.waitForResponse(sdk);
  await toggle.click();
  await viewResponse;
  assert.equal(await toggle.getAttribute('aria-pressed'), 'true');
  await page.clock.fastForward(12500);
  assert.equal(await toggle.getAttribute('aria-pressed'), 'false', 'close the player on SDK timeout');
  assert.equal(await page.locator('.spm-mv-msg').textContent(), 'YouTube 连接超时');
  assert.deepEqual(await page.evaluate(() => window.audioCommands), ['pause'], 'do not start audio that was already paused');
  await toggle.click();
  await page.waitForFunction(() => window.playedMv === true, null, {timeout:5000});
  assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'allow reopening and playing after the failed load');
  assert.equal(sdkRequests, 5);
  await page.goto(base + '?iframe');
  await toggle.click();
  await page.waitForFunction(() => window.playersCreated === 1, null, {timeout:5000});
  assert.equal(sdkRequests, 6, 'the SDK itself has already loaded successfully');
  await page.clock.fastForward(10500);
  assert.equal(await toggle.getAttribute('aria-pressed'), 'false', 'an iframe that never becomes ready must not hang forever');
  assert.equal(await page.locator('.spm-mv-msg').textContent(), 'MV 播放器连接超时');
  assert.deepEqual(await page.evaluate(() => window.audioCommands), ['pause','resume']);
  assert.equal(await page.evaluate(() => window.playerDestroyed), 1, 'free the stalled player');
  await page.evaluate(() => window.lateReady());
  assert.equal(await toggle.getAttribute('aria-pressed'), 'false', 'late readiness cannot reopen an old player');
  await toggle.click();
  await page.waitForFunction(() => window.playedMv, null, {timeout:5000});
  assert.equal(await page.evaluate(() => window.playersCreated), 2);
  assert.equal(sdkRequests, 6, 'reuse the already loaded SDK on a player-only retry');
  console.log('music_mv_sdk_retry_browser OK');
} finally {
  await browser.close();
}
