import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const staticDir = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const live = process.argv.includes('--live');
const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:30722';
const galleryModule = process.env.GALLERY_DIST_MODULE || '/static/space/wallpaper-picker.js';
const manifest = JSON.parse(fs.readFileSync(path.join(staticDir,'dist/manifest.json'),'utf8'));
const css = process.env.GALLERY_DIST_MODULE ? manifest.css['/static/space/space-gallery.css'] : '/static/space/space-gallery.css';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="${css}"><div id="toast-host" popover="manual"></div>
<script type="module">
import { createGalleryView } from '${galleryModule}';
const view = createGalleryView();
document.body.append(view.root);
view.reveal();
</script>`;
const browser = await launchChromium();
try {
 for (const width of [390,1280]) {
  const queries = [], searches = [], sorts = [];
  let releaseNew;
  const newResult = new Promise(resolve => { releaseNew = resolve; });
  const page = await browser.newPage({viewport:{width,height:844}});
  page.setDefaultTimeout(5000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*', async (route) => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (u.pathname === '/api/gallery/sources') {
      return route.fulfill({json:{pixiv:{connected:true},pinterest:{connected:false}}});
    }
    if (u.pathname === '/api/gallery/feed') {
      const kind=u.searchParams.get('feed'), q=u.searchParams.get('q');
      if (kind==='search') { searches.push(q); sorts.push(u.searchParams.get('sort')); }
      if (kind !== 'suggest') return route.fulfill({ json:{ items:[] } });
      queries.push(q);
      if(q==='新草稿')await newResult;
      return route.fulfill({json:{tags:[{name:q==='新草稿'?'新联想':'上一轮联想'}]}});

    }
    if (u.pathname === '/api/atelier/static-walls') return route.fulfill({json:{paths:[]}});
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && /\.(js|css)$/.test(u.pathname)) {
      const file = path.resolve(staticDir, u.pathname.slice('/static/'.length));
      if (file.startsWith(staticDir) && fs.existsSync(file)) {
        if (live) return route.continue();
        return route.fulfill({ contentType: file.endsWith('.css') ? 'text/css' : 'text/javascript', body: fs.readFileSync(file, 'utf8') });
      }
    }
    return route.fulfill({ status: 404 });
  });
  await page.goto(base);
  await page.getByRole('button', {name:'pixiv', exact:true}).click({timeout:5000});
  const searchButton = page.locator('.gx-search');
  const spotInput = page.locator('.gx-spot-input');
  await searchButton.press('Enter');
  await spotInput.waitFor({timeout:5000});
  await page.waitForFunction(()=>document.activeElement?.matches('.gx-spot-input'));
  await page.keyboard.press('Escape');
  assert.equal(await searchButton.evaluate(el=>el===document.activeElement),true,
    'closing search with Escape must put keyboard focus back on its opener');
  await page.keyboard.press('Enter');
  await spotInput.waitFor({timeout:5000});
  await page.waitForFunction(()=>document.activeElement?.matches('.gx-spot-input'));
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Input.imeSetComposition', { text:'syntheticpixiv', selectionStart:14, selectionEnd:14 });
  await page.waitForTimeout(320);
  assert.deepEqual(queries, [], '组字中的拼音不可发给 Pixiv 联想');
  const finished = page.waitForResponse((res) => {
    const u = new URL(res.url());
    return u.searchParams.get('feed') === 'suggest' && u.searchParams.get('q') === '已完成的合成输入';
  }, {timeout:5000});
  await cdp.send('Input.insertText', { text:'已完成的合成输入' });
  await finished;
  await page.waitForTimeout(260);
  assert.deepEqual(queries, ['已完成的合成输入']);
  await page.getByRole('option',{name:'上一轮联想',exact:true}).waitFor();
  await page.locator('.gx-spot-input').fill('新草稿');
  assert.equal(await page.getByRole('option',{name:'上一轮联想',exact:true}).count(),0,'previous suggestions must disappear as soon as the draft changes');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await page.waitForTimeout(220);
  assert.deepEqual(searches,['新草稿'],'keyboard must not submit a stale suggestion during the debounce window');
  await page.locator('.gx-search').click();
  const secondRequest=page.waitForRequest(req=>{
    const p=new URL(req.url()).searchParams;
    return p.get('feed')==='suggest' && p.get('q')==='新草稿';
  });
  await page.locator('.gx-spot-input').fill('新草稿');
  await secondRequest;
  const sort = page.getByRole('button',{name:'排序：热门',exact:true});
  await sort.focus();
  const tokenBefore = await sort.elementHandle();
  const before = await sort.boundingBox();
  releaseNew();
  await page.getByRole('option',{name:'新联想',exact:true}).waitFor();
  assert.ok(await tokenBefore.evaluate(node=>node.isConnected && node===document.activeElement),'late suggestions must not replace or blur the active filter');
  assert.deepEqual(await sort.boundingBox(),before,'late results should not move the filter rail');
  await page.keyboard.press('Enter');
  const latest = page.getByRole('menuitem',{name:/最新/});
  assert.ok(await page.getByRole('menuitem',{name:/热门/}).evaluate(el=>el===document.activeElement));
  await page.keyboard.press('Escape');
  assert.ok(await sort.evaluate(el=>el===document.activeElement),'Escape inside the menu returns to the same filter');
  await page.keyboard.press('Enter');
  if (width===390) await latest.click();
  else {
    await page.keyboard.press('ArrowDown');
    assert.ok(await latest.evaluate(el=>el===document.activeElement));
    await page.keyboard.press('Enter');
  }
  assert.ok(await page.getByRole('button',{name:'排序：最新',exact:true}).isVisible(),'chosen filter updates without throwing away suggestions');
  await page.locator('.gx-spot-input').fill('');
  assert.equal(await page.getByRole('option',{name:'新联想',exact:true}).count(),0,'clearing restores recent searches, not stale tag choices');
  await page.locator('.gx-spot-input').fill('筛选后的合成查询');
  await page.keyboard.press('Enter');
  assert.deepEqual(searches,['新草稿','筛选后的合成查询']);
  assert.deepEqual(sorts,['popular_desc','date_desc'],'the actual search request must use the chosen sort');
  if(process.env.DOT_GALLERY_SHOTS){
    await page.locator('.gx-search').click();
    await page.screenshot({path:`${process.env.DOT_GALLERY_SHOTS}/pixiv-${width}.png`});
  }
  assert.deepEqual(errors,[]);
  console.log('gallery_suggest_ime_behavior OK',width);
  await page.close();
 }
} finally {
  await browser.close();
}
