// 底图恢复中，部分成功不能提前撤掉正在点击的重试按钮。
import assert from 'node:assert/strict';
import { launchChromium } from './_playwright_helper.mjs';

const browser = await launchChromium();
try {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  let fail = true;
  let tileCount = 0;
  const tile = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL9WQAAAABJRU5ErkJggg==', 'base64');
  await context.route('https://talk.fixture.test/**/*', async route => {
    const p = new URL(route.request().url()).pathname;
    if (p === '/fixture') return route.fulfill({ contentType: 'text/html', body: '<div id="host"></div><script type="module" src="/fixture.js"></script>' });
    if (p === '/fixture.js') return route.fulfill({ contentType: 'text/javascript', path: 'tests/_place_map_health_fixture.js' });
    if (p.startsWith('/static/')) return route.fulfill({ path: 'hakoniwa' + p });
    if (p.startsWith('/api/map/tiles/')) {
      if (fail) return route.fulfill({ status: 502, json: {} });
      // 第一块先成功，后续瓦片仍在飞，固定原按钮被替换的时序。
      if (tileCount++ > 0) await new Promise(resolve => setTimeout(resolve, 100));
      return route.fulfill({ status: 200, contentType: 'image/png', body: tile });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('https://talk.fixture.test/fixture');
  await page.locator('dialog [data-pm-act="retry-tiles"]').waitFor();
  fail = false;
  await page.locator('dialog [data-pm-act="retry-tiles"]').click();
  await page.locator('dialog .hk-pm-status').waitFor({ state: 'hidden' });
  await page.locator('.hk-place-map > .hk-pm-viewport > .hk-pm-status').waitFor({ state: 'hidden' });
  assert.ok(tileCount > 1, '必须实际覆盖多块瓦片先后成功');
  await page.evaluate(() => window.view.destroy());
  await context.close();
  console.log('place_map_health_handoff: PASS');
} finally {
  await browser.close();
}
