import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30734';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/space/space-music.css">
<button id="under">背景</button><button id="shared">画册大图</button><button id="song">本曲速览</button>
<button id="after">下一个背景动作</button>
<script type="module">
import { el, confirmDialog } from '/static/lib.js';
import {openSharedArtViewer, openSongArtLightbox} from '/static/space/music-art-lightbox.js';
import {createSongArt} from '/static/space/music-song-art.js';
createSongArt({getSnap:()=>({song:{id:'fixture'}}), get:async()=>({ok:true,images:[]}), showArt(){}, restore(){}});
let viewerVisit = 0;
document.querySelector('#shared').onclick = () => {
  viewerVisit++;
  openSharedArtViewer({
  items: [1, 2, 3].map(i => ({title:'测试曲绘 ' + i, url:'/art.svg?visit='+viewerVisit+'&item='+i,
    width:i===2?600:900, height:i===2?900:600})),
  renderActions: () => [el('button', {onclick: () => confirmDialog('合成确认')}, '确认示例')],
}); };
document.querySelector('#song').onclick = () => openSongArtLightbox({song:{id:'fixture', title:'合成曲'}});
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  let imageFail = false, requests = 0, holdItem, observed;
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="8"><path fill="#567386" d="M0 0h12v8H0z"/></svg>';
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (url.pathname === '/art.svg') {
      requests++;
      if (holdItem && url.searchParams.get('item') === '2') {
        observed();
        if (await holdItem === 'error') return route.fulfill({status:503});
      }
      if (imageFail) return route.fulfill({status:503});
      return route.fulfill({contentType:'image/svg+xml',body:svg}).catch(err => { if (!route.request().failure()) throw err; });
    }
    if (url.pathname === '/static/space/space-music.css') return route.fulfill({
      contentType:'text/css',body:fs.readFileSync(path.join(root, 'space/space-music.css'), 'utf8'),
    });
    if (url.pathname.startsWith('/static/') && url.pathname.endsWith('.js')) {
      const file = path.resolve(root, url.pathname.slice('/static/'.length));
      if (file.startsWith(root) && fs.existsSync(file)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(file,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const hasFocus = selector => page.evaluate(sel => document.activeElement.matches(sel), selector);
  const press = key => page.keyboard.press(key);
  const art = page.getByRole('dialog', {name:'曲绘速览', exact:true});
  await page.locator('#shared').focus();
  await press('Enter');
  assert.equal(await hasFocus('.spm-gal-viewer'), true, 'open moves focus off the background trigger');
  await press('Shift+Tab');
  assert.equal(await hasFocus('.spm-lb-prev-acts button'), true, 'reverse Tab stays inside');
  await press('Tab');
  assert.equal(await hasFocus('.spm-lb-prev'), true, 'forward Tab wraps to first action');
  await press('ArrowRight');
  await art.getByRole('img',{name:'测试曲绘 2'}).waitFor();
  assert.equal(await hasFocus('.spm-lb-prev'), true, 'keyboard navigation keeps the current control through repaint');
  await art.getByRole('button',{name:'确认示例'}).click();
  const confirm = page.locator('dialog[open]');
  await confirm.waitFor();
  await press('Escape');
  await confirm.waitFor({state:'hidden'});
  assert.equal(await art.count(), 1, 'Escape closes the confirmation first');
  await press('Escape');
  assert.equal(await hasFocus('#shared'), true, 'closing returns focus to the opener');

  await page.locator('#song').focus();
  await press('Enter');
  await page.getByText('还没有可展示的曲绘',{exact:true}).waitFor();
  assert.equal(await hasFocus('.spm-lb-quick'), true, 'asynchronous empty state keeps focus inside');
  await press('Tab');
  assert.equal(await hasFocus('.spm-lb-top-x'), true);
  await press('Tab');
  assert.equal(await hasFocus('.spm-lb-top-x'), true, 'one-button dialog never tabs to background');
  await press('Enter');
  assert.equal(await hasFocus('#song'), true);
  await art.waitFor({state:"detached"});

  await page.setViewportSize({width: 390, height: 844});
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Emulation.setTouchEmulationEnabled', {enabled: true, maxTouchPoints: 5});
  await page.locator('#shared').click();
  const stage = art.locator('.spm-lb-prev-stage');
  const origin = await stage.boundingBox();
  assert.ok(origin && origin.width > 200);
  const x = Math.round(origin.x + origin.width / 2);
  const y = Math.round(origin.y + origin.height / 2);
  const touch = (type, ...touchPoints) => cdp.send('Input.dispatchTouchEvent', {type, touchPoints});
  const swipe = async (dx, dy) => {
    await touch('touchStart', {x,y});
    await touch('touchMove', {x:x+dx/2,y:y+dy/2});
    await touch('touchMove', {x:x+dx,y:y+dy});
    await touch('touchEnd');
  };
  const showing = i => art.getByRole('img', {name:'测试曲绘 ' + i}).waitFor();
  await swipe(-95, 6);
  await showing(2);
  await swipe(95, 8);
  await showing(1);
  await swipe(-30, 4);
  await showing(1);
  await swipe(-32, 85);
  await showing(1);
  await touch('touchStart', {x,y,id:0});
  await touch('touchStart', {x,y,id:0}, {x:x+40,y:y+15,id:1});
  await touch('touchMove', {x:x-90,y,id:0}, {x:x-50,y:y+15,id:1});
  await touch('touchEnd', {x:x-90,y,id:0});
  await touch('touchEnd');
  await showing(1);
  await press('Escape');
  await art.waitFor({state:"detached"});

  for (const width of [390, 1440]){
    await page.setViewportSize({width,height:844});
    imageFail=true;
    await page.locator('#shared').click();
    const retry=art.getByRole('button',{name:'重试原图'});
    await retry.waitFor({timeout:2000});
    assert.equal(await art.getByText('原图暂时读不到').count(),1);
    const before=requests;
    await retry.press('Enter');
    await page.waitForFunction(()=>document.querySelector('.spm-lb-image-retry button')?.getAttribute('aria-disabled')!=='true');
    assert.equal(requests,before+1,'an explicit retry asks for the same original once');
    assert(await retry.evaluate(el=>el===document.activeElement),'a repeat error does not strand keyboard focus');
    imageFail=false;
    await retry.press('Enter');
    await retry.waitFor({state:'hidden'});
    assert(await art.getByRole('img',{name:'测试曲绘 1'}).evaluate(el=>el.naturalWidth>0));
    assert(await hasFocus('.spm-gal-viewer'),'after recovery keyboard focus remains in the dialog');
    await press('Escape');
    await art.waitFor({state:'detached'});
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({width,height:844});
    let release;
    const started = new Promise(resolve => {observed = resolve;});
    holdItem = new Promise(resolve => {release = resolve;});
    await page.locator('#shared').click();
    const first = art.getByRole('img',{name:'测试曲绘 1'});
    await page.waitForFunction(() => document.querySelector('.spm-lb-prev-full')?.naturalWidth > 0);
    const firstNode = await first.elementHandle();
    const before = await stage.boundingBox();
    const next = art.getByRole('button',{name:'下一张',exact:true});
    await next.focus();
    await press('Enter');
    await started;
    assert.equal(await firstNode.evaluate(node => node.isConnected && Boolean(node.naturalWidth)),true);
    assert.deepEqual(await stage.boundingBox(),before,'慢网不应先改旧画尺寸');
    assert.ok((await art.locator('.spm-lb-prev-meta').innerText()).startsWith('1 / 3'));
    assert.equal(await art.getByRole('status').innerText(),'正在读取第 2 张原图…');
    assert.equal(await next.evaluate(node => node===document.activeElement),true);
    if (width === 390) {
      release('error');
      holdItem = null;
      const retry = art.getByRole('button',{name:'重试原图'});
      await retry.waitFor();
      assert.match(await art.locator('.spm-lb-prev-meta').innerText(),/2 \/ 3/);
      await retry.press('Enter');
      await showing(2);
      assert.equal(await art.getByRole('img',{name:'测试曲绘 2'}).evaluate(node=>node.naturalWidth>0),true);
    } else {
      const stale = page.waitForEvent('requestfailed',{predicate:req=>req.url().includes('item=2')});
      await press('Enter');
      await showing(3);
      await stale; // Chromium releases network bandwidth, not just the old paint.
      release('ok');
      holdItem = null;
      await showing(3);
      assert.equal(await art.getByRole('status').count(),0);
    }
    await press('Escape');
    await art.waitFor({state:'detached'});
  }
  assert.deepEqual(errors,[]);
  console.log('music_art_keyboard_focus_behavior OK');
} finally {
  await browser.close();
}
