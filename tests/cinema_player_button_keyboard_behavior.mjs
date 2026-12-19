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
Object.defineProperty(HTMLMediaElement.prototype, 'src', {set() {}});
HTMLMediaElement.prototype.play = function() { window.playCalls++; return Promise.resolve(); };
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
document.addEventListener('keydown', view.key, true);
view.openTarget({play:'synthetic'});
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  const searches=[];
  let releaseFirst, releaseIme;
  const hold=new Promise(resolve=>{releaseFirst=resolve;});
  const imeHold=new Promise(resolve=>{releaseIme=resolve;});
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (url.pathname === '/api/cinema') return route.fulfill({json:{connected:true, continue:[], shelves:[]}});
    if (url.pathname === '/api/cinema/play/synthetic') return route.fulfill({json:{
      id:'synthetic', label:'合成片', source:'fixture', container:'mp4', playable:true, duration:240,
    }});
    if(url.pathname==='/api/cinema/danmaku/search'){
      const q=url.searchParams.get('q'); searches.push(q);
      if(q==='旧合成')await hold;
      if(q==='正在返回')await imeHold;
      return route.fulfill({json:{items:[]}});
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
  await page.getByText('合成片',{exact:true}).first().waitFor();
  const player = page.getByRole('dialog',{name:'播放器'});
  const settings = player.getByRole('button',{name:'播放设置',exact:true});
  const drawer = player.getByRole('complementary',{name:'播放设置面板'});
  const before = await page.evaluate(() => window.playCalls);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await settings.focus();
  await page.keyboard.press('Space');
  assert.equal(await drawer.isVisible(), true, 'Space activates the focused settings button');
  assert.equal(await page.evaluate(() => window.playCalls), before, 'a focused button must not trigger the playback shortcut');
  await settings.focus();
  await page.keyboard.press('k');
  assert.equal(await page.evaluate(() => window.playCalls), before + 1, 'K still toggles playback');
  const tab = name => drawer.getByRole('tab',{name,exact:true});
  await tab('字幕').focus();
  await page.keyboard.press('Enter');
  assert.equal(await tab('字幕').getAttribute('aria-selected'),'true');
  assert.equal(await tab('字幕').evaluate(el=>el===document.activeElement),true,'switching the inspector tab must keep keyboard focus');
  await page.keyboard.press('ArrowRight');
  assert.equal(await tab('弹幕').evaluate(el=>el===document.activeElement),true,'ArrowRight on an inspector tab moves focus rather than seeking the movie');
  assert.equal(await tab('字幕').getAttribute('aria-selected'),'true','arrow navigation does not activate a potentially costly panel');
  await page.keyboard.press('End');
  assert.equal(await tab('画面').evaluate(el=>el===document.activeElement),true);
  await page.keyboard.press('Home');
  assert.equal(await tab('字幕').evaluate(el=>el===document.activeElement),true);
  await tab('画面').focus();
  await page.keyboard.press('Space');
  const fit=drawer.getByRole('button',{name:'裁黑边撑满',exact:true});
  await fit.focus();
  await page.keyboard.press('Enter');
  assert.equal(await fit.evaluate(el=>el===document.activeElement),true,'adjusting a visual setting must not throw focus out');
  await tab('弹幕').press('Enter');
  const source = drawer.getByRole('textbox',{name:'搜索弹幕源',exact:true});
  await source.fill('旧合成');
  await source.press('Enter');
  await page.waitForFunction(()=>document.querySelector('[aria-label="搜索弹幕源"]')===document.activeElement);
  await source.fill('较新合成');
  await source.press('Enter');
  await drawer.getByText('未搜到「较新合成」的弹幕源',{exact:true}).waitFor();
  const late=page.waitForResponse(r=>new URL(r.url()).searchParams.get('q')==='旧合成');
  releaseFirst();
  await late;
  assert.equal(await drawer.getByText('未搜到「旧合成」的弹幕源',{exact:true}).count(),0);
  assert.equal(await source.inputValue(),'较新合成');
  assert.equal(await source.evaluate(el=>el===document.activeElement),true,'search results keep input focus');
  await source.fill('正在返回');
  await source.press('Enter');
  const composing=await source.elementHandle();
  await source.dispatchEvent('compositionstart');
  await source.press('Enter');
  const imeResponse=page.waitForResponse(r=>new URL(r.url()).searchParams.get('q')==='正在返回');
  releaseIme();
  await imeResponse;
  await page.waitForTimeout(180);
  assert(await composing.evaluate(el=>el===document.activeElement),'a response cannot remount a field during composition');
  await source.dispatchEvent('compositionend');
  await drawer.getByText('未搜到「正在返回」的弹幕源',{exact:true}).waitFor();
  assert.deepEqual(searches,['旧合成','较新合成','正在返回']);
  await drawer.getByRole('button',{name:'关闭面板',exact:true}).press('Enter');
  assert.equal(await drawer.isVisible(),false);
  assert.equal(await settings.evaluate(el=>el===document.activeElement),true,'closing the pane restores its opener');
  assert.deepEqual(errors,[]);
  console.log('cinema_player_button_keyboard_behavior OK');
} finally {
  await browser.close();
}
