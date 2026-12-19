import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const mixed = process.argv.includes('--mixed');
const baseline = process.argv.includes('--baseline');
const fullShell = process.argv.includes('--full-shell');
const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:40633';
const root = new URL('../hakoniwa/static/', import.meta.url);
const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-atelier.css"><div id="toast-host" popover="manual"></div><div id="host"></div>
<script type="module">
${fullShell ? `
import spaceView from '/static/space/space-shell.js';
await spaceView(document.getElementById('host'));
` : `
import { createAtelierView } from '/static/space/atelier-view.js';
const view = createAtelierView();
document.getElementById('host').append(view.root);
view.reveal();
window.addEventListener('keydown', e => {
  if (e.key === 'Escape') view.dismissBackLayer();
  if (view.key(e)) e.preventDefault();
}, true);
`}
</script>`;
const browser = await launchChromium();
try {
  for (const width of [390,1280]) {
    const context = await browser.newContext({viewport:{width,height:850},hasTouch:width<700,isMobile:width<700});
    const page = await context.newPage(), errors = [], writes = [];
    let imageReads = 0;
    page.on('pageerror',e=>errors.push(e.message));
    await context.route('**/*', async route => {
      const req = route.request(), u = new URL(req.url());
      if(u.origin!==base) return route.abort();
      if(u.pathname==='/synthetic-compare') return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname.startsWith('/synthetic-img')) {
        imageReads++;
        const wide=u.pathname.includes('1'), w=mixed?(wide?880:540):440, h=mixed?(wide?540:880):280;
        const paper=wide?'#314c62':'#834a4a', sun=wide?'#f4c47c':'#f1ad9e';
        return route.fulfill({contentType:'image/svg+xml',body:`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 100 100" preserveAspectRatio="none">
<rect width="100" height="100" fill="${paper}"/><circle cx="30" cy="12" r="8" fill="${sun}"/>
<path d="M0 52 28 37 51 61 86 31 100 53V100H0Z" fill="#6c6d6b"/><rect x="4" y="4" width="92" height="92" fill="none" stroke="#f5e4b5" stroke-width="2"/>
</svg>`});
      }
      if(u.pathname.startsWith('/api/') && req.method() !== 'GET') { if (u.pathname.startsWith('/api/atelier')) writes.push(u.pathname); return route.fulfill({json:{}}); }
      if(u.pathname==='/api/atelier/works/1') {
        const version = (id, parent_id) => ({id,parent_id,change:'测试版本'+id,refs:[],segments:{},images:[{id:id*10,url:'/synthetic-img'+id,thumb_url:'/synthetic-img'+id},{id:id*10+1,url:'/synthetic-img'+id+'-alt',thumb_url:'/synthetic-img'+id+'-alt'}]});
        return route.fulfill({json:{work:{id:1,title:'测试作品'},versions:[version(1,null),version(2,1)]}});
      }
      if(u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
      if(u.pathname.startsWith('/static/') && req.method()==='GET') {
        if(live) return route.continue();
        const f = new URL(u.pathname.slice(8),root);
        if(f.href.startsWith(root.href)&&fs.existsSync(f)&&fs.statSync(f).isFile()) return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
      }
      return route.fulfill({status:404});
    });
    await page.goto(base+'/synthetic-compare#/space/atelier?work=1&v=2');
    const opener = page.getByRole('button',{name:'对比',exact:true});
    await opener.waitFor();
    assert.equal(await opener.isEnabled(), true);
    await opener.press('Enter');
    const slider = page.getByRole('slider',{name:'两版图片的分界线'});
    const divider = page.locator('.atl-cmp-handle');
    const active = () => page.evaluate(() => document.activeElement?.className);
    const pos = () => divider.evaluate(el => el.style.left);
    if (baseline) {
      assert.equal(await slider.count(),0);
      assert.equal(await pos(),'50%');
      await page.keyboard.press('ArrowRight');
      assert.equal(await pos(),'50%');
      await page.getByRole('button',{name:'不比了'}).press('Enter');
      assert.equal(await opener.evaluate(el => el === document.activeElement),false);
      console.log(`${width}: no keyboard slider or return focus in base version`);
      await context.close();
      continue;
    }
    assert.equal(await active(),'atl-cmp-range');
    assert.equal(await pos(),'50%');
    const firstImage = await page.locator('.atl-cmp-a').getAttribute('src');
    await slider.press('ArrowRight');
    assert.equal(await pos(),'51%');
    assert.match(new URL(page.url()).hash,/^#\/space\/atelier/);
    assert.equal(await page.locator('.atl-cmp-a').getAttribute('src'),firstImage,'shortcut cannot swap artworks under the focused slider');
    await slider.press('End');
    assert.equal(await pos(),'100%');
    if (mixed) {
      const fit = await page.locator('.atl-cmp-a').evaluate(img=>getComputedStyle(img).objectFit);
      assert.equal(fit,'contain','wipe must not crop a portrait against a horizontal canvas');
    }
    await slider.press('Home');
    assert.equal(await pos(),'0%');
    const slide = page.locator('.atl-cmp-slide');
    if (width < 700) await slide.tap({position:{x:104,y:50}});
    else await slide.click({position:{x:104,y:50}});
    assert.ok(parseInt(await pos(),10)>0 && parseInt(await pos(),10)<100);
    assert.equal(await slider.inputValue(),parseInt(await pos(),10).toString());
    await page.getByRole('button',{name:'并排',exact:true}).press('Enter');
    assert.equal(await slider.isVisible(),false);
    await page.getByRole('button',{name:'叠着拖',exact:true}).press('Enter');
    assert.equal(await slider.isVisible(),true);
    await page.getByRole('button',{name:'切整张',exact:true}).press('Enter');
    const full=page.locator('.atl-cmp-side');
    // Both candidate originals are already loaded by the compare view.
    await page.waitForFunction(()=>[...document.querySelectorAll('.atl-cmp-side img')].every(img=>img.naturalWidth));
    const was=await full.boundingBox(), reads=imageReads;
    const a=page.getByRole('img',{name:'这一版：测试版本2'});
    const b=page.getByRole('img',{name:'另一版：测试版本1'});
    assert.equal(await a.count(),1);
    assert.equal(await b.count(),0);
    const flip=page.getByRole('button',{name:'看另一版'});
    const toggle=await flip.elementHandle();
    if(width<700)await flip.tap();else await flip.press('Space');
    assert.equal(await a.count(),0);
    assert.equal(await b.count(),1);
    assert.deepEqual(await full.boundingBox(),was,'翻面前后不能移动画桌');
    assert.equal(await toggle.evaluate(node=>node.isConnected),true);
    if(width>=700) assert.equal(await toggle.evaluate(node=>node===document.activeElement),true);
    assert.equal(imageReads, reads, 'switching a decoded pair must not fetch originals again');
    const buttonBox = await toggle.boundingBox();
    assert.ok(buttonBox.y >= 0 && buttonBox.y + buttonBox.height <= 850,'the toggle stays visible above both orientations');
    if (process.env.COMPARE_SHOTS) await page.screenshot({path:`${process.env.COMPARE_SHOTS}/compare-flip-${width}.png`});
    await page.keyboard.press('Escape');
    assert.equal(await opener.evaluate(el => el === document.activeElement),true);
    await opener.press('Enter');
    await page.getByRole('button',{name:'不比了'}).press('Enter');
    assert.equal(await opener.evaluate(el => el === document.activeElement),true);
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log(`${width}: native keys, pointer position, compare mode and return focus all work together`);
    await context.close();
  }
} finally {
  await browser.close();
}
