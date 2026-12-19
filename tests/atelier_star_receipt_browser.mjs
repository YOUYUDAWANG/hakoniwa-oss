import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:31865';
const entry=process.env.ATELIER_DIST_MODULE || '/static/space/atelier-view.js';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<script type="module">
import {createAtelierView} from '${entry}';
const view=createAtelierView(); document.body.append(view.root);view.reveal();
</script>`;
function hold(){ let release; const waiting=new Promise(r=>{release=r});return {waiting,release}; }
const frames=(page)=>page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
  page.setDefaultTimeout(4500);
  const errors=[], visits=[], writes=[];
  let stars=new Set(), nextRead, writesHeld=new Map();
  const work=()=>({work:{id:1,title:'合成作品'},today:0,versions:[11,12].map(id=>({id,change:'版本 '+id,images:[{id,url:'/fixture.svg',width:1,height:1,starred:stars.has(id)}],refs:[],segments:{subject:'合成'+id}}))});
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/fixture.svg')return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'});
   const match=u.pathname.match(/^\/api\/atelier\/images\/(11|12)\/star$/);
   if(match&&req.method()==='POST'){
    const id=Number(match[1]), {on}=req.postDataJSON();
    writes.push([id,on]);
    const h=writesHeld.get(id);
    if(h)await h.waiting;
    on?stars.add(id):stars.delete(id);
    return route.fulfill({json:{starred:on}});
   }
   if(req.method()!=='GET')return route.abort();
   if(u.pathname==='/api/atelier/works')return route.fulfill({json:{works:[{id:1,title:'合成作品'}]}});
   if(u.pathname==='/api/atelier/works/1'){
    visits.push(u.pathname);
    const snapshot=work(),h=nextRead;
    nextRead=null;
    if(h)await h.waiting;
    return route.fulfill({json:snapshot});
   }
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')&&/\.(js|css)$/.test(u.pathname)){
    if(live)return route.continue();
    const f=path.resolve(root,u.pathname.slice(8));
    if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
   }
   return route.fulfill({status:404});
  });
  const select=id=>page.locator('.atl-rail-btn[data-version-id="'+id+'"]').click();
  const star=page.locator('.atl-star');
  const issue=(id)=>page.waitForRequest(r=>r.url().endsWith('/'+id+'/star')&&r.method()==='POST');
  const receipt=(id)=>page.waitForResponse(r=>r.url().endsWith('/'+id+'/star'));
  const refresh=async ({finish=true}={})=>{
   const started=page.waitForRequest(r=>r.url().endsWith('/works/1'));
   const updated=page.waitForResponse(r=>r.url().endsWith('/works/1'));
   await page.evaluate(()=>window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection:'atelier',work_id:1}})));
   await started;
   if(finish){await (await updated).finished();await frames(page);}
   return {updated};
  };
  await page.goto(base);
  await page.locator('.atl-tile').filter({hasText:'合成作品'}).click();
  await select(12);
  const a=hold(), b=hold();writesHeld.set(12,a);writesHeld.set(11,b);
  const postedA=issue(12);await star.press('Enter');await postedA;
  // Repaint the work before the first receipt: the captured image object is stale.
  await refresh();
  await select(11);
  const postedB=issue(11);await star.press('Enter');
  await postedB;
  const gotA=receipt(12);a.release();await (await gotA).finished();await frames(page);
  assert.equal(await star.getAttribute('aria-pressed'),'false','one image receipt cannot change the visible different image');
  await select(12);
  assert.equal(await star.getAttribute('aria-pressed'),'true','receipt reconciles into the current copy after a refresh');

  // Start an older read and return it after B commits. B must remain favorited.
  nextRead=hold();
  const lag=nextRead;
  const {updated}=await refresh({finish:false});
  const gotB=receipt(11);b.release();await (await gotB).finished();await frames(page);
  lag.release();await (await updated).finished();await frames(page);
  await select(11);
  assert.equal(await star.getAttribute('aria-pressed'),'true');
  assert.equal(await star.textContent(),'已收藏');
  assert.deepEqual(writes,[[12,true],[11,true]]);
  assert.equal(visits.length,3);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('ATELIER_STAR_RECEIPTS',width);
 }
}finally{await browser.close();}
