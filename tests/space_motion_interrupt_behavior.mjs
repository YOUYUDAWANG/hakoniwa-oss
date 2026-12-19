import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const browser = await launchChromium();
try {
  const page = await browser.newPage({ reducedMotion: 'no-preference' });
  const code = fs.readFileSync(new URL('../hakoniwa/static/space/motion.js', import.meta.url), 'utf8');
  await page.route('https://motion.test/**', route => {
    if (route.request().url().endsWith('/motion.js')) return route.fulfill({contentType:'text/javascript', body:code});
    return route.fulfill({contentType:'text/html', body:
      '<div id="host" style="position:relative; display:flex"><span id="ink" style="position:absolute;left:0;top:0;transform-origin:0 0"></span><button style="width:40px">A</button><button style="width:60px">B</button><button style="width:35px">C</button></div>'});
  });
  await page.goto('https://motion.test/');
  const result = await page.evaluate(async () => {
    const { slideIndicator } = await import('/motion.js');
    const ink = document.querySelector('#ink');
    const [a, b, c] = document.querySelectorAll('button');
    slideIndicator(ink, a, { instant:true });
    slideIndicator(ink, b);
    const first = ink.getAnimations()[0];
    slideIndicator(ink, b);
    const same = !!first && ink.getAnimations()[0] === first;
    slideIndicator(ink, c, { instant:true });
    // WAAPI cancellations deliver finished rejections asynchronously.
    await Promise.resolve();
    await Promise.resolve();
    const at = ink.getBoundingClientRect(), to = c.getBoundingClientRect();
    return { same, x: Math.round(at.x-to.x), width: Math.round(at.width-to.width), active: ink.getAnimations().length };
  });
  assert.deepEqual(result, {same:true,x:0,width:0,active:0});
  console.log('space_motion_interrupt_behavior OK');
} finally { await browser.close(); }
