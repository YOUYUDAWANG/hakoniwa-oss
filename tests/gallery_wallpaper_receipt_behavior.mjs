import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const origin='http://127.0.0.1:30757', img='/static/drawing.svg', old='/static/selected-wall.svg';
const html=`<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">import {createGalleryView} from '/static/space/wallpaper-picker.js';
window.appliedWallpapers=[];
const v=createGalleryView({onPick:url=>window.appliedWallpapers.push(url)});document.body.append(v.root);v.reveal();</script>`;
const replies = () => [{status:200,json:{}},{status:200,json:{ok:false,url:img}},
  {status:503,json:{error:'fixture',detail:'合成挂载失败'}},{status:200,json:{ok:true,url:img}}];
const receipts = new Map([['/api/nijika/drawings/810/mount',replies()],['/api/atelier/images/811/mount',replies()]]);
const browser=await launchChromium();
try{
  const page=await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(value=>localStorage.setItem('hk.space.wallpaper',value),old);
  await page.route('**/*',route=>{
    const u=new URL(route.request().url());
    if(u.origin!==origin)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname===img)return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100"><rect width="160" height="100" fill="navy"/></svg>'});
    if(receipts.has(u.pathname))return route.fulfill(receipts.get(u.pathname).shift());
    if(u.pathname==='/api/atelier/results'&&u.searchParams.get('scope')==='works')return route.fulfill({json:{images:[{id:811,url:img,thumb_url:img,title:'合成画桌作品'}]}});
    if(u.pathname==='/api/nijika/drawings')return route.fulfill({json:{drawings:[{id:810,url:img,note:'合成挂载画作'}]}});
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{items:[],images:[],files:[],paths:[]}});
    if(u.pathname.startsWith('/static/')){
      const f=path.resolve(root,u.pathname.slice(8));
      if(f.startsWith(root)&&fs.existsSync(f)&&/\.(js|css)$/.test(f))return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  for(const name of ['合成挂载画作','合成画桌作品']){
    await page.goto(origin);
    await page.getByRole('tab',{name:'画作',exact:true}).click();
    await page.getByRole('listitem',{name,exact:true}).dblclick();
    const apply=page.getByRole('button',{name:'用作背景',exact:true});
    const wallpaper=()=>page.evaluate(()=>localStorage.getItem('hk.space.wallpaper'));
    for (const message of ['没有收到有效的背景地址，已保留原壁纸','没有收到有效的背景地址，已保留原壁纸','合成挂载失败']){
      const reply=page.waitForResponse(res=>res.url().endsWith('/mount'));
      await apply.click();
      await reply;
      await page.getByText(message,{exact:true}).first().waitFor();
      assert.equal(await wallpaper(),old,'an unverified response must not remove the existing local wallpaper');
      assert.deepEqual(await page.evaluate(()=>window.appliedWallpapers),[]);
    }
    await apply.click();
    await page.waitForFunction(()=>window.appliedWallpapers.length===1);
    assert.deepEqual(await page.evaluate(()=>window.appliedWallpapers),[img]);
    assert.equal(await wallpaper(),null,'a confirmed mounted wallpaper takes over');
  }
  assert.ok([...receipts.values()].every(list=>!list.length));
  assert.deepEqual(errors,[]);
  console.log('gallery wallpaper mount receipts OK for drawings and atelier');
} finally {await browser.close();}
