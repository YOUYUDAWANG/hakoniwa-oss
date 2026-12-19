import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30739';
const html = `<!doctype html><meta charset="utf-8">
<button id="open">打开启动台</button><div id="host"></div><button id="outside">背后的功能</button>
<script type="module">
import {createLaunchpad} from '/static/space/launchpad.js';
const groups = [{label:'更多',items:[{id:'gallery',label:'画廊',icon:'image',keywords:'图库 图片 壁纸 曲绘'},{id:'cinema',label:'放映厅',icon:'video'}]}];
const pad = createLaunchpad({getGroups:() => groups, onPick:id => { window.picked = id; }});
document.getElementById('host').append(pad.root);
document.getElementById('open').onclick = pad.open;
document.addEventListener('keydown', e => { if (pad.key(e)) e.stopImmediatePropagation(); }, true);
</script>`;
const browser = process.env.LAUNCH_WEBKIT
  ? await createRequire(import.meta.url)('playwright-core').webkit.launch()
  : await launchChromium();
try {
  for (const width of [390, 1280]) {
    const page = await browser.newPage({viewport:{width,height:800}});
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== base) return route.abort();
      if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
      if (url.pathname.startsWith('/static/') && url.pathname.endsWith('.js')) {
        const file = path.resolve(root, url.pathname.slice('/static/'.length));
        if (file.startsWith(root) && fs.existsSync(file)) {
          return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(file,'utf8')});
        }
      }
      return route.fulfill({status:404});
    });
    await page.goto(base);
    const opener = page.locator('#open');
    const search = page.getByRole('textbox',{name:'找一页'});
    const focused = () => page.evaluate(() => document.activeElement.dataset.launch || document.activeElement.id ||
      document.activeElement.getAttribute('aria-label'));
    await opener.press('Enter');
    await page.waitForFunction(() => document.activeElement.getAttribute('aria-label') === '找一页');
    await page.keyboard.press('Shift+Tab');
    assert.equal(await focused(), 'cinema', 'reverse tab wraps to the last tile, not underneath the dialog');
    await page.keyboard.press('Tab');
    assert.equal(await focused(), '找一页', 'forward tab wraps to search');
    await page.keyboard.press('Tab');
    assert.equal(await focused(), 'gallery');
    await page.keyboard.press('Space');
    assert.equal(await page.evaluate(() => window.picked), 'gallery', 'focused tile keeps native activation');

    await opener.press('Enter');
    await search.fill('不存在的入口');
    await page.keyboard.press('Tab');
    assert.equal(await focused(), '找一页', 'empty results keep focus on search');
    await page.keyboard.press('Shift+Tab');
    assert.equal(await focused(), '找一页');
    await search.evaluate(node => node.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape',isComposing:true,bubbles:true})));
    assert.equal(await search.isVisible(), true, 'an IME Escape does not dismiss the launcher');
    await page.keyboard.press('Escape');
    assert.equal(await search.isVisible(), false);
    assert.equal(await focused(), 'open', 'closing restores the opener');
    await opener.press('Enter');
    await search.focus();
    await page.evaluate(() => { window.picked = null; });
    const composition = await search.evaluate(node => {
      node.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));
      node.value = 'がり';
      node.dispatchEvent(new InputEvent('input',{bubbles:true,data:'り',inputType:'insertCompositionText',isComposing:true}));
      const during = document.querySelectorAll('.sp-launch-tile:not([hidden])').length;
      node.value = '画廊';
      node.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'画廊'}));
      node.dispatchEvent(new InputEvent('input',{bubbles:true,data:'画廊',inputType:'insertText'}));
      for (const key of ['Enter','Escape']) {
        node.dispatchEvent(new KeyboardEvent('keydown',{bubbles:true,cancelable:true,key}));
      }
      return {during,after:document.querySelectorAll('.sp-launch-tile:not([hidden])').length,
        picked:window.picked,open:!node.closest('div[role=dialog]').hidden};
    });
    assert.deepEqual(composition,{during:2,after:1,picked:null,open:true},
      'uncommitted text keeps destinations, and the IME commit keys do not pick or close');
    await page.waitForTimeout(70);
    await page.keyboard.press('Enter');
    assert.equal(await page.evaluate(() => window.picked),'gallery','a later explicit Enter still opens the committed matching page');

    if (!process.env.LAUNCH_WEBKIT) {
      await opener.press('Enter');
      await search.focus();
      const cdp = await page.context().newCDPSession(page);
      try {
        await cdp.send('Input.imeSetComposition',{text:'がり',selectionStart:2,selectionEnd:2});
        assert.equal(await page.locator('.sp-launch-tile:not([hidden])').count(),2);
        await cdp.send('Input.insertText',{text:'画廊'});
        assert.equal(await page.locator('.sp-launch-tile:not([hidden])').count(),1);
      } finally {
        await cdp.detach();
      }
      await page.waitForTimeout(70);
      await page.keyboard.press('Escape');
      assert.equal(await search.isVisible(),false);
    }

    await opener.press('Enter');
    await search.fill('壁纸   画廊');
    assert.equal(await page.getByRole('button',{name:'画廊',exact:true}).isVisible(), true,
      'search words can match a keyword and the label in either order');
    assert.equal(await page.getByRole('button',{name:'放映厅',exact:true}).count(), 0);
    await search.fill('壁纸  放映厅');
    assert.equal(await page.getByText('没有这一页',{exact:true}).isVisible(), true,
      'all words must match one destination');
    await search.fill('GALLERY　曲绘');
    await page.evaluate(() => { window.picked = null; });
    await page.keyboard.press('Enter');
    assert.equal(await page.evaluate(() => window.picked), 'gallery');
    assert.equal(await search.isVisible(), false);
    await page.close();
  }
  console.log('space_launchpad_focus_behavior OK');
} finally {
  await browser.close();
}
