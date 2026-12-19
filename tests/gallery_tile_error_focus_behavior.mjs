import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const base='http://127.0.0.1:36841', browser=await launchChromium();
const card=(i,fail)=>`<button type="button" class="sp-wall-card" data-idx="${i}" data-ratio="1" id="c${i}">样本 ${i}${fail===i?'<img alt="" id="failed">':''}</button>`;
const pageHTML=fail=>`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<style>.sp-wall-grid{display:flex;gap:8px;max-width:700px}.sp-wall-col{flex:1}.sp-wall-card{width:100%;height:85px}</style>
<main class="sp-gal"><p class="sp-wall-count">全部 · 5 张</p><div class="sp-wall-grid">
<div class="sp-wall-col">${[0,2,4].map(i=>card(i,fail)).join('')}</div>
<div class="sp-wall-col">${[1,3].map(i=>card(i,fail)).join('')}</div></div></main>
<script type="module">
import '/static/space/gallery-mine.js';
window.ready=true;
</script>`;

try {
 for(const [width,fail,focus,keep] of [[390,4,2,2],[1280,0,2,2],[390,0,0,1]]) {
  const page=await browser.newPage({viewport:{width,height:750}});
  page.setDefaultTimeout(3500);
  const errors=[],blocked=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base||route.request().method()!=='GET'){blocked.push(u.pathname);return route.abort();}
    if(u.pathname==='/') return route.fulfill({contentType:'text/html',body:pageHTML(fail)});
    if(u.pathname==='/static/fixture-gone.webp')return route.fulfill({status:404});
    if(/^\/static\/[\w./-]+\.js$/.test(u.pathname))return route.fulfill({contentType:'text/javascript',body:await readFile('hakoniwa'+u.pathname)});
    blocked.push(u.pathname); return route.abort();
  });
  await page.goto(base);
  await page.waitForFunction(()=>window.ready);
  const target=page.locator('#c'+focus), before=await target.boundingBox();
  await target.focus();
  await page.evaluate(()=>{
    window.movedCards=[];
    window.reflowObserver=new MutationObserver(ms=>ms.forEach(m=>{
      for(const n of m.addedNodes)if(n.matches?.('.sp-wall-card'))window.movedCards.push(n.id);
    }));
    window.reflowObserver.observe(document.querySelector('.sp-wall-grid'),{subtree:true,childList:true});
    document.querySelector('#failed').src='/static/fixture-gone.webp';
  });
  await page.getByText('全部 · 4 张',{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>document.activeElement.id),'c'+keep,'a missing image must not drop keyboard focus');
  if(fail===4) {
    assert.deepEqual(await target.boundingBox(),before);
    assert.deepEqual(await page.evaluate(()=>window.movedCards),[],'a tail failure need not disconnect or move any good tile');
  }
  const cols=await page.locator('.sp-wall-col').evaluateAll(list=>list.map(c=>[...c.children].map(a=>Number(a.dataset.idx))));
  assert.deepEqual(cols,fail===4?[[0,2],[1,3]]:[[1,3],[2,4]]);
  assert.deepEqual(errors,[]);
  assert.deepEqual(blocked,[]);
  console.log(width, 'lost',fail,'retained focus on',keep,cols);
  await page.close();
 }
} finally {await browser.close();}
