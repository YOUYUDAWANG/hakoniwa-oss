import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:41083';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<button id="before">继续读</button><div id="spot" hidden><button>在提示中读</button></div>
<div id="toast-host" popover="manual"></div>
<script type="module">
import {armAutoHide,createRecentChange} from '/static/space/recent-change.js';
const spot=document.querySelector('#spot');
const auto=armAutoHide(spot,()=>{spot.hidden=true;},40,30);
window.arm=()=>{spot.hidden=false;auto.start();};
window.recent=createRecentChange({getPosture:()=> 'desk',openPage:ui=>{window.went=ui;},onUndone:ui=>{window.undone=ui;}});
document.body.append(recent.root);
</script>`;
const browser=await launchChromium();
try{
  for (const width of [390,1280]){
    const page=await browser.newPage({viewport:{width,height:850}});
    page.setDefaultTimeout(3500);
    await page.clock.install();
    const errors=[], undoRequests=[];
    let undoReceipt;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url());
      if(u.origin!==origin)return route.abort();
      if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/api/butler/runs/17')return route.fulfill({json:{items:[
        {id:21,mode:'done',can_undo:true,action:{type:'schedule_add'}},
      ]}});
      if(u.pathname==='/api/butler/items/21/undo'&&req.method()==='POST'){
        undoRequests.push(u.pathname);
        await new Promise(r=>{undoReceipt=r});
        return route.fulfill({json:{ok:true}});
      }
      if(req.method()!=='GET'||!u.pathname.startsWith('/static/')||!u.pathname.endsWith('.js'))return route.abort();
      if(live)return route.continue();
      try{return await route.fulfill({contentType:'text/javascript',body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
      catch{return route.abort();}
    });
    await page.goto(origin+'/fixture');
    await page.waitForFunction(()=>window.arm);
    await page.evaluate(()=>{arm();document.querySelector('#spot button').focus();});
    await page.clock.fastForward(200);
    assert.ok(await page.locator('#spot').isVisible(),'keyboard focus keeps the bar from disappearing');
    await page.locator('#before').focus();
    await page.clock.fastForward(50);
    assert.ok(await page.locator('#spot').isHidden(),'leaving the bar restores its delayed expiry');

    const banner=page.locator('.sp-recent-change');
    await page.evaluate(()=>recent.show({run:17,text:'旧的合成日程提示',ui:{kind:'page',page:'calendar'}}));
    const pending=page.waitForRequest(r=>r.url().endsWith('/items/21/undo'));
    await banner.getByRole('button',{name:'撤销'}).press('Enter');
    await pending;
    await page.evaluate(()=>recent.show({text:'新的合成画桌提示',ui:{kind:'page',page:'atelier',work_id:7}}));
    const received=page.waitForResponse(r=>r.url().endsWith('/items/21/undo'));
    undoReceipt();
    await (await received).finished();
    await page.waitForFunction(()=>window.undone?.page==='calendar');
    assert.ok(await banner.getByText('新的合成画桌提示').isVisible(),'an old undo cannot close a new notice');
    await banner.getByRole('button',{name:'去看看'}).press('Enter');
    assert.equal(await page.evaluate(()=>window.went.work_id),7);

    await page.evaluate(()=>recent.showOffer({text:'旧的合成自定义提示',actionLabel:'接受',onAction:()=>new Promise(r=>{window.resolveOffer=r;})}));
    await banner.getByRole('button',{name:'接受'}).press('Enter');
    await page.evaluate(()=>{recent.show({text:'要保留的合成提示',ui:{kind:'page',page:'music'}});window.resolveOffer();});
    await page.clock.fastForward(50);
    assert.ok(await banner.getByText('要保留的合成提示').isVisible(),'resolving old custom action cannot close the new banner');
    assert.equal(undoRequests.length,1);
    assert.deepEqual(errors,[]);
    console.log('RECENT_CHANGE_KEYBOARD',width);
    await page.close();
  }
}finally{await browser.close();}
