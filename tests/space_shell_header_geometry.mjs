import assert from 'node:assert/strict';
import { createTestServer, launchChromium } from './ux_r1_conn_talk_server.mjs';
const { srv } = createTestServer();
await new Promise(resolve => srv.listen(0, '127.0.0.1', resolve));
const browser = await launchChromium();
try {
  for (const width of [320,390,768,1024,1440]) {
    const context = await browser.newContext({viewport:{width,height:850},reducedMotion:'reduce'});
    const page = await context.newPage();
    await page.goto(`http://127.0.0.1:${srv.address().port}/shell-test#/space/fleet`);
    await page.waitForFunction(() => document.documentElement.dataset.ready === '1');
    await page.waitForFunction(() => !!document.querySelector('link[data-hk-space-clear-css]')?.sheet);
    const measure = async () => page.evaluate(() => Object.fromEntries(
      ['.sp-posture-tabs','.sp-topbar','.sp-top-right','.sp-topbar .sp-chat-toggle','.sp-topbar .sp-settings-link'].map(sel => {
        const r=document.querySelector(sel).getBoundingClientRect(); return [sel,[r.x,r.y,r.width,r.height].map(Math.round)];
      })));
    const settings = page.locator('.sp-topbar .sp-settings-link');
    await settings.focus();
    const before = await measure();
    await context.setOffline(true);
    await page.locator('.sp-conn-pill').waitFor({state:'visible',timeout:5500});
    const offline = await measure();
    assert.deepEqual(offline, before, `${width}px：离线状态不得挤动顶栏、导航或设置按钮`);
    const state = await page.evaluate(() => {
      const pill = document.querySelector('.sp-conn-pill');
      const ctrl = document.querySelector('.sp-settings-link');
      const p = pill.getBoundingClientRect(), c = ctrl.getBoundingClientRect();
      return { below: p.top >= c.bottom, within: p.left >= 0 && p.right <= innerWidth,
        passesClicks: getComputedStyle(pill).pointerEvents === 'none', focused: document.activeElement === ctrl };
    });
    assert.deepEqual(state, { below:true, within:true, passesClicks:true, focused:true }, `${width}px 状态提示不可遮挡导航或抢焦点`);
    await context.setOffline(false);
    await page.locator('.sp-conn-pill').waitFor({state:'hidden',timeout:5500});
    const after = await measure();
    assert.deepEqual(after, before, `${width}px：联网恢复也不重新排版导航`);
    console.log(`shell geometry ${width}px OK`);
    await context.close();
  }
} finally { await browser.close(); srv.close(); }
