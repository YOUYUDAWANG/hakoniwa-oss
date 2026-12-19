import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:31881';
const entry=process.env.WALL_GALLERY_ENTRY||'/static/space/wallpaper-picker.js';
const style='/static/space/space-gallery.css';
const a='2026-12-07T11:40:00+00:00', b='2026-12-07T11:41:00+00:00';
const image=rev=>'/api/space/wallpaper/image?v='+encodeURIComponent(rev);
const local='/static/fixture-wall.svg';
const browser=await launchChromium();
try {
 for(const width of [390,1280]) {
  const page=await browser.newPage({viewport:{width,height:844}});
  page.setDefaultTimeout(4200);
  const reads=[], clears=[], errors=[];
  let server=b, holdClear=null;
  page.on('pageerror', e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(), u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
   <link rel="stylesheet" href="${style}"><div id="toast-host" popover="manual"></div><script type="module">
   import {createGalleryView} from '${entry}';
   window.applied=[];window.activeWall=${JSON.stringify(local)};
   localStorage.setItem('hk.space.wallpaper',window.activeWall);
   const view=createGalleryView({getCurrent:()=>window.activeWall,onPick:src=>{window.activeWall=src;window.applied.push(src)}});
   document.body.append(view.root);view.reveal();
   </script>`});
   if(u.pathname==='/api/space/wallpaper'){
    reads.push(server);
    return route.fulfill({json:{present:true,updated_at:server,url:image(server)}});
   }
   if(u.pathname==='/api/space/wallpaper/clear'&&req.method()==='POST'){
    const rev=u.searchParams.get('expected');
    clears.push(rev);
    if(rev && rev!==server) return route.fulfill({status:409,json:{detail:'背景已在别处更新，请确认后再试'}});
    if(holdClear) { const pending=holdClear; holdClear=null; pending.started.resolve(); await pending.release.promise; }
    server=null;
    return route.fulfill({json:{ok:true,present:false}});
   }
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{items:[],images:[],files:[],paths:[]}});
   if(u.pathname.startsWith('/static/')&&/\.(js|css)$/.test(u.pathname)&&req.method()==='GET'){
    if(live)return route.continue();
    const f=path.resolve(root,u.pathname.slice(8));
    if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
   }
   return route.fulfill({status:404});
  });
  await page.goto(base);
  const settings=page.getByRole('button',{name:'显示选项',exact:true});
  const reset=page.getByRole('button',{name:'换回默认的晴窗',exact:true});
  await settings.click();await reset.click();
  await page.waitForFunction(()=>window.activeWall==='');
  await page.waitForTimeout(150);
  assert.deepEqual(reads,[],'resetting a local override must not discover and clear the hidden shared image');
  assert.deepEqual(clears,[]);
  assert.equal(server,b);
  await page.evaluate(url=>{window.applied=[];window.activeWall=url},image(a));
  await reset.click();
  await page.getByText('背景已在别处更新，请确认后再试',{exact:true}).first().waitFor();
  assert.deepEqual(clears,[a],'send the exact version the user saw');
  assert.deepEqual(await page.evaluate(()=>window.applied),[],'do not claim success before the server confirms');
  assert.equal(server,b,'the newer image survives');
  await page.evaluate(url=>{window.activeWall=url},image(b));
  await reset.click();
  await page.waitForFunction(()=>window.activeWall==='');
  assert.deepEqual(clears,[a,b]);
  assert.equal(server,null);
  server=b;
  holdClear={started:Promise.withResolvers(),release:Promise.withResolvers()};
  const pending=holdClear;
  await page.evaluate(url=>{window.applied=[];window.activeWall=url},image(b));
  await reset.click();
  await pending.started.promise;
  await reset.click();
  await page.evaluate(url=>{window.activeWall=url},local);
  pending.release.resolve();
  await page.waitForTimeout(150);
  assert.deepEqual(clears,[a,b,b],'repeated activation does not duplicate the pending clear');
  assert.deepEqual(await page.evaluate(()=>window.applied),[],'late success does not reset a later selected local wallpaper');
  assert.equal(await page.evaluate(()=>window.activeWall),local);
  assert.deepEqual(errors,[]);
  console.log('GALLERY_RESET_SCOPE_OK',width);
  await page.close();
 }
} finally { await browser.close(); }
