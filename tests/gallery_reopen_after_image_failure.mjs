import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const staticDir = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30719';
const gone = '/static/synthetic-gone.svg';
const flaky = '/static/synthetic-flaky.svg';
const stable = '/static/synthetic-stable.svg';
const fixture = `export const WALL_THEMES = [{id:'light',label:'测试图集'}];
export const themeOfWallpaper = () => 'light';
export const getAllWallpapers = () => [
  {id:'flaky',src:${JSON.stringify(flaky)},name:'会恢复的图片'},
  {id:'stable',src:${JSON.stringify(stable)},name:'一直可用的图片'},
  {id:'gone',src:${JSON.stringify(gone)},name:'服务端确认不存在的图片'},
];`;
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import { createGalleryView } from '/static/space/wallpaper-picker.js';
window.gallery = createGalleryView();
document.body.append(window.gallery.root);
window.gallery.reveal();
</script>`;
const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20"><rect width="30" height="20" fill="green"/></svg>';

const browser = await launchChromium();
try {
  let recovered = false;
  let failures = 0;
  let recoveries = 0;
  let nonexistent = 0;
  const page = await browser.newPage({ viewport: { width: 400, height: 800 } });
  const script = (route, body) => route.fulfill({ body, contentType: 'text/javascript' });
  await page.route('**/*', async (route) => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (u.pathname === '/static/space/wallpaper-data.js') return script(route, fixture);
    if (u.pathname === flaky) {
      if (!recovered) { failures++; return route.fulfill({ status: 503, body: 'synthetic' }); }
      recoveries++;
      return route.fulfill({ contentType: 'image/svg+xml', body: svg });
    }
    if (u.pathname === stable) return route.fulfill({ contentType: 'image/svg+xml', body: svg });
    if (u.pathname === gone) { nonexistent++; return route.fulfill({ status: 404 }); }
    if (u.pathname === '/api/atelier/static-walls') return route.fulfill({ json: { paths: [flaky, stable] } });
    if (u.pathname.startsWith('/api/')) return route.fulfill({ json: {} });
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const file = path.resolve(staticDir, u.pathname.slice('/static/'.length));
      if (file.startsWith(staticDir) && fs.existsSync(file)) return script(route, fs.readFileSync(file, 'utf8'));
    }
    return route.fulfill({ status: 404 });
  });
  await page.goto(base);
  const stableCard = page.getByRole('listitem', { name: '一直可用的图片' });
  const flakyCard = page.getByRole('listitem', { name: '会恢复的图片' });
  await stableCard.waitFor({ timeout: 5000 });
  assert.equal(failures, 1);
  await flakyCard.waitFor({ state: 'detached', timeout: 5000 });
  assert.equal(nonexistent, 0);

  recovered = true;
  await page.evaluate(() => { window.gallery.conceal(); window.gallery.reveal(); });
  await flakyCard.waitFor({ timeout: 3000 });
  await page.waitForFunction(() => document.querySelector('img[src="/static/synthetic-flaky.svg"]')?.naturalWidth > 0);
  assert.equal(recoveries, 1);
  assert.equal(await stableCard.count(), 1);
  assert.equal(nonexistent, 0, '仍尊重服务端明确缺失清单');
  console.log('gallery_reopen_after_image_failure OK');
} finally {
  await browser.close();
}
