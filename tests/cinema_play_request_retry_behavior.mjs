import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30737';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
window.playCalls = 0;
window.streamLoads = [];
Object.defineProperty(HTMLMediaElement.prototype, 'src', {set(value) { this.setAttribute('src', value); }});
HTMLMediaElement.prototype.load = function() {
  if (this.getAttribute('src')) {
    window.streamLoads.push(this.getAttribute('src'));
    this.currentTime = 0;
  }
};
window.mediaFailure = (code, at) => {
  const video = document.querySelector('video');
  video.currentTime = at;
  Object.defineProperty(video, 'error', {value: {code}, configurable: true});
  video.dispatchEvent(new Event('error'));
};
HTMLMediaElement.prototype.play = function() { window.playCalls++; return Promise.resolve(); };
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
document.addEventListener('keydown', view.key, true);
view.openTarget({play:'synthetic'});
</script>`;
const browser = await launchChromium();
const requests = [];
try {
  const page = await browser.newPage();
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (url.pathname === '/api/cinema') return route.fulfill({json:{connected:true, continue:[], shelves:[]}});
    if (url.pathname === '/api/cinema/play/synthetic') {
      requests.push(url.search);
      if (requests.length === 1) return route.fulfill({status:503,json:{error:'synthetic unavailable'}});
      return route.fulfill({json:{id:'synthetic', label:'合成片', source:'fixture',
        container:'mp4', playable:true, duration:240, start:42}});
    }
    if (url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (url.pathname.startsWith('/static/') && url.pathname.endsWith('.js')) {
      const file = path.resolve(root, url.pathname.slice('/static/'.length));
      if (file.startsWith(root) && fs.existsSync(file)) {
        return route.fulfill({contentType:'text/javascript', body:fs.readFileSync(file,'utf8')});
      }
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const player = page.getByRole('dialog',{name:'播放器'});
  await player.getByText(/读不到这一集/).waitFor();
  const retry = player.getByRole('button',{name:'重试播放',exact:true});
  assert.equal(await retry.count(), 1, 'a failed playback request must be retryable in place');
  assert.deepEqual(requests, [''], 'do not retry automatically');
  await retry.click();
  await player.getByText('合成片',{exact:true}).first().waitFor();
  await page.waitForFunction(() => window.playCalls === 1);
  assert.deepEqual(requests, ['', '']);
  assert.equal(await player.locator('video').evaluate(video => video.currentTime), 42);
  assert.equal(await retry.isVisible(), false, 'dismiss the error once playback is retried');
  await page.evaluate(() => window.mediaFailure(2, 223.75));
  await player.getByText(/网络断了/).waitFor();
  assert.equal(await retry.count(), 1, 'a midstream network failure must be retryable here');
  assert.deepEqual(await page.evaluate(() => window.streamLoads), []);
  await retry.click();
  await page.waitForFunction(() => window.playCalls === 2);
  assert.equal(await player.locator('video').evaluate(video => video.currentTime), 223.75,
    'keep the local position, even in the last thirty seconds');
  assert.deepEqual(await page.evaluate(() => window.streamLoads), ['/api/cinema/stream/synthetic/fixture?c=mp4']);
  assert.deepEqual(requests, ['', ''], 'retry the same stream without reopening the episode');
  assert.equal(await retry.isVisible(), false);
  await page.evaluate(() => window.mediaFailure(4, 225));
  await player.getByText(/放不了这个文件的格式/).waitFor();
  assert.equal(await retry.count(), 0, 'unsupported formats are not transient network errors');
  console.log('cinema_play_request_retry_behavior OK');
} finally {
  await browser.close();
}
