import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=path.resolve(fileURLToPath(new URL('../hakoniwa/static/',import.meta.url)));
const base='http://127.0.0.1:30796';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><div id="toast-host" popover="manual"></div>
<style>body{margin:0;background:#141210}.sp-wall-wrap{height:540px;overflow:auto}</style>
<script type="module">import {createGalleryView} from '/static/space/wallpaper-picker.js';const v=createGalleryView();document.body.append(v.root);v.reveal();</script>`;
const staticImage='/static/mock-art.svg';
const pic=(id,title)=>({id,title,source:'song_art',author:'song_art',url:staticImage,thumb_url:staticImage,width:160,height:100});
let more=0, initial=0, recoverPage=false, failRefresh=false;
const browser=await launchChromium();
try {
  const page=await browser.newPage({viewport:{width:900,height:700},reducedMotion:'reduce'});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(5000);
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname===staticImage)return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100"><rect width="160" height="100" fill="navy"/></svg>'});
    if(u.pathname==='/api/atelier/static-walls')return route.fulfill({json:{paths:[]}});
    if(u.pathname==='/api/atelier/results' && u.searchParams.get('scope')==='song_art' && !u.searchParams.get('featured')){
      if(u.searchParams.get('before_id')){
        ++more;
        if(recoverPage)return route.fulfill({json:{images:[pic(9,'下一页作品')],total:2,has_more:false}});
        if(more>10)return route.abort(); // 旧代码自动循环也不让测试无界发请求
        return route.fulfill({status:503,json:{error:'fixture_network',detail:'暂时读不到下一页'}});
      }
      ++initial;
      return route.fulfill(failRefresh?{status:503,json:{error:'fixture_network',detail:'暂时读不到首屏'}}:
        {json:{images:[pic(10,'已显示的作品')],total:2,has_more:!recoverPage,next_before_id:10}});
    }
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{images:[],drawings:[],files:[],items:[]}});
    if(u.pathname.startsWith('/static/')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root+path.sep)&&fs.existsSync(f))return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const artTab=page.getByRole('tab',{name:'曲绘',exact:true});
  await artTab.click();
  const first=page.getByRole('listitem',{name:'已显示的作品',exact:true});
  await first.waitFor();
  const retry=page.getByRole('button',{name:'重试',exact:true});
  await retry.waitFor();
  await page.waitForTimeout(360);
  assert.equal(more,1,'下一页失败后停止自动重试，不反复请求同一个游标');
  assert.equal(await first.count(),1);
  recoverPage=true;
  await retry.click();
  await page.getByRole('listitem',{name:'下一页作品',exact:true}).waitFor();
  assert.equal(more,2);
  assert.equal(await retry.count(),0);
  failRefresh=true;
  await page.getByRole('tab',{name:'画作',exact:true}).click();
  await artTab.click();
  await page.getByText(/暂时读不到首屏/).waitFor();
  assert.equal(await first.count(),1,'首屏同类刷新失败仍保留已有同源作品');
  assert.equal(await page.getByRole('listitem',{name:'下一页作品',exact:true}).count(),1);
  failRefresh=false;
  await retry.click();
  await retry.waitFor({state:'hidden'});
  assert.equal(initial,3);
  assert.equal(await first.count(),1);
  assert.deepEqual(errors,[]);
  console.log('gallery_song_art_network_recovery OK');
} finally{await browser.close();}
