import assert from 'node:assert/strict';
import fs from 'node:fs';
import { execFileSync } from 'node:child_process';
import { launchChromium } from './_playwright_helper.mjs';

const css = fs.readFileSync(new URL('../hakoniwa/static/space/space-clear.css', import.meta.url), 'utf8');
const browser = await launchChromium();
try {
  const page = await browser.newPage({ viewport: {width:1211,height:760}, reducedMotion:'reduce' });
  await page.setContent(`<!doctype html><body style="margin:0">
    <div class="hk-space-root" data-posture="music" data-music-mode="clean" data-song-art="on">
      <div class="sp-bg-vignette"></div>
    </div>
    <style>${css}
      .hk-space-root {width:100vw;height:100vh;background:white}
      .sp-bg-vignette {position:absolute;inset:0}
    </style>`);
  const pixel = async (width, x) => {
    await page.setViewportSize({width,height:760});
    const png = await page.screenshot({clip:{x,y:10,width:1,height:1},animations:'disabled'});
    return Number(execFileSync('python3', ['-c', "from PIL import Image; import io,sys; print(Image.open(io.BytesIO(sys.stdin.buffer.read())).convert('RGB').getpixel((0,0))[0])"], {input:png,encoding:'utf8'}).trim());
  };
  const points = [];
  for (const width of [1211, 1212, 1213, 1250, 1300, 1440]) points.push(await pixel(width,64));
  assert.ok(Math.max(...points.slice(0,3)) - Math.min(...points.slice(0,3)) <= 1, `左上角跨断点不跳亮: ${points}`);
  assert.ok(points.at(-1) >= points[0]+30, `保留宽屏应有的透亮: ${points}`);
  const nav = await pixel(1440, 452);
  assert.ok(nav < points.at(-1)-30, '导航中心仍有可读暗纱');
  console.log('space_art_resize_behavior OK', points);
} finally { await browser.close(); }
