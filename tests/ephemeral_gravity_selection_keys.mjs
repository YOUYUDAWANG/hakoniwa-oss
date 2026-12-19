import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const origin = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:30837';
const dest = '/static/lab/ephemeral/';
const browser = await launchChromium();
try {
  for (const width of [390,1280]) {
    const page = await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
    const errors=[], unexpected=[];
    page.on('pageerror', e=>errors.push(e.message));
    page.setDefaultTimeout(4500);
    await page.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.origin!==origin) return route.abort();
      if (req.method()!=='GET') {unexpected.push(url.pathname);return route.abort();}
      if (url.pathname==='/api/sanctuary/ephemeral') return route.fulfill({status:401,json:{}});
      if (!url.pathname.startsWith(dest)) return route.abort();
      if (live) return route.continue();
      const name = url.pathname===dest?'index.html':url.pathname.split('/').at(-1);
      return route.fulfill({contentType:name.endsWith('.css')?'text/css':name.endsWith('.js')?'text/javascript':'text/html',
        body:await readFile('hakoniwa'+dest+name)});
    });
    await page.goto(origin+dest);
    if(width===390) await page.locator('#rail-toggle').click();
    await page.locator('[data-slug="demo-tokyo-rent-gravity"]').click();
    const frame=page.frameLocator('#instrument-frame');
    const dots=frame.locator('.g-dot'), a=dots.first(), b=dots.nth(1);
    const label=frame.locator('#g-sel-title'), note=frame.locator('#g-note');
    await a.waitFor();
    const aName=await a.locator('.g-name').textContent(), bName=await b.locator('.g-name').textContent();
    await a.click();
    await note.fill('甲的合成备注');
    await b.press('Tab');
    assert.equal(await label.textContent(),aName,'just traversing focus is not a new selection');
    await note.fill('追加甲的合成备注');
    await b.press('Space');
    assert.equal(await label.textContent(),bName,'Space activates a dot and updates the visible target');
    assert.notEqual(await note.inputValue(),'追加甲的合成备注','Tab must not silently attach edits to B');
    assert.equal(await b.getAttribute('aria-pressed'),'true');
    await note.fill('乙的合成备注');
    await a.press('Enter');
    assert.equal(await label.textContent(),aName);
    assert.equal(await note.inputValue(),'追加甲的合成备注');
    await b.press('ArrowRight');
    assert.equal(await label.textContent(),bName);
    assert.equal(await note.inputValue(),'乙的合成备注');
    assert.equal(await b.evaluate(el=>el===document.activeElement),true);
    assert.deepEqual(errors,[]);
    assert.deepEqual(unexpected,[]);
    console.log('GRAVITY_SELECTION_OWNS_NOTE',width);
    await page.close();
  }
} finally {await browser.close();}
