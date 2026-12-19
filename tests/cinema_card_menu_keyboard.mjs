import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const baseline = process.argv.includes('--baseline');
const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const live = process.argv.includes('--live');
const fullShell = process.argv.includes('--full-shell');
const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:30739';
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="/static/space/space-cinema.css"><div id="toast-host" popover="manual"></div><div id="app"></div>
<script type="module">
${fullShell ? `
import spaceView from '/static/space/space-shell.js';
await spaceView(document.querySelector('#app'));
` : `
import {createCinemaView} from '/static/space/cinema-view.js';
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
window.addEventListener('keydown', e => {
  if (e.key === 'Escape' && view.hasBackLayer() && view.dismissBackLayer()) e.stopImmediatePropagation();
}, true);`}
</script>`;
const items = ['甲', '乙', '丙'].map(name => ({id:name, name, type:'Movie', progress:{position:45}}));
const hidden = new Set();
const browser = await launchChromium();
try {
  for (const width of [390,1280]) {
  const page = await browser.newPage({ viewport: { width, height: 820 } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  page.setDefaultTimeout(4500);
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/synthetic-cinema-menu-verify') return route.fulfill({contentType:'text/html', body:html});
    if (url.pathname === '/api/cinema') return route.fulfill({json:{
      connected:true, continue:items.filter(x => !hidden.has(x.id)), shelves:[],
    }});
    if (url.pathname === '/api/cinema/continue/hide') {
      const payload = route.request().postDataJSON();
      if (payload.hide) hidden.add(payload.id); else hidden.delete(payload.id);
      return route.fulfill({json:{ok:true}});
    }
    if (url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (url.pathname.startsWith('/static/') && route.request().method()==='GET') {
      if (live) return route.continue();
      const file = path.resolve(root, url.pathname.slice('/static/'.length));
      if (file.startsWith(root) && fs.existsSync(file)) {
        return route.fulfill({contentType:url.pathname.endsWith('.css')?'text/css':'text/javascript', body:fs.readFileSync(file)});
      }
    }
    return route.fulfill({status:404});
  });
  await page.goto(base+'/synthetic-cinema-menu-verify#/space/cinema');
  const hero = page.locator('.sp-cin-hero');
  const heroTitle = name => hero.getByRole('heading',{name,exact:true});
  const remove = async name => {
    await page.getByRole('button',{name:`「${name}」的更多操作`,exact:true}).click();
    await page.getByRole('menuitem',{name:'从继续观看拿掉',exact:true}).click();
    await page.getByRole('button',{name:`「${name}」的更多操作`,exact:true}).waitFor({state:'hidden'});
  };
  await heroTitle('甲').waitFor();
  const opener = page.getByRole('button',{name:'「甲」的更多操作',exact:true});
  await opener.press('Enter');
  await page.getByRole('menuitem',{name:'标成看过',exact:true}).waitFor();
  await page.keyboard.press('ArrowDown');
  assert.equal(await page.evaluate(()=>document.activeElement?.textContent),'从继续观看拿掉');
  await page.keyboard.press('Escape');
  assert.equal(await page.getByRole('menuitem').count(),0);
  assert.equal(await opener.evaluate(el=>el===document.activeElement),!baseline);
  if (!baseline) {
    assert.equal(await opener.getAttribute('aria-expanded'),'false');
    await opener.press('Enter');
    assert.equal(await opener.getAttribute('aria-expanded'),'true');
    await page.keyboard.press('End');
    assert.equal(await page.evaluate(()=>document.activeElement?.textContent),'从继续观看拿掉');
    await page.keyboard.press('Home');
    assert.equal(await page.evaluate(()=>document.activeElement?.textContent),'标成看过');
    await page.keyboard.press('Tab');
    assert.equal(await page.getByRole('menuitem').count(),0);
    assert.match(await page.evaluate(()=>document.activeElement?.textContent),/乙/);
    await opener.press('Enter');
    const outside = page.getByRole('button',{name:'「乙」的更多操作',exact:true});
    await outside.click();
    await page.keyboard.press('Escape');
    assert.equal(await outside.evaluate(el=>el===document.activeElement),true);
  }
  assert.deepEqual([...hidden],[]);
  assert.deepEqual(pageErrors,[]);
  assert.equal(new URL(page.url()).hash,'#/space/cinema');
  console.log(width,baseline ? 'Cinema base loses the dismissing menu focus' : 'Cinema menu returns focus, preserves natural Tab and sits above the surrounding page escape layer');
  await page.close();
  }
} finally {
  await browser.close();
}
