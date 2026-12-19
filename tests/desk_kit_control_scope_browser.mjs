import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {launchChromium} from './_playwright_helper.mjs';
const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'https://kit.fixture.test';
const entry=process.env.KIT_ENTRY||'/static/space/desk-kit-widget.js';
const exportName=process.env.KIT_EXPORT||'createDeskKitWidget';
const kitStyles=process.env.KIT_CSS||'/static/space/space-clear.css';
const compare={id:9,slug:'fixture-compare',widget_type:'compare',widget_spec:{title:'合成比选',options:[
 {id:'a',title:'选项 A',url:'/fixture-spec'}, {id:'b',title:'选项 B'}
]}};
const clock={id:10,slug:'fixture-clock',widget_type:'countdown',widget_spec:{title:'合成倒计时',seconds:12}};
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="${kitStyles}">
<div id="toast-host" popover="manual"></div><main class="hk-space-root" style="position:static;height:auto"></main>
<script type="module">import { ${exportName} as createDeskKitWidget } from '${entry}';
 for (const setup of ${JSON.stringify([clock,compare])}) {
  const w=createDeskKitWidget(setup); document.querySelector('main').append(w.root);
 }
</script>`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const context=await browser.newContext({viewport:{width,height:820}});
  const page=await context.newPage();
  await page.clock.install();
  page.setDefaultTimeout(4900);
  const writes=[],errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/__desk_kit_fixture')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/fixture-spec')return route.fulfill({contentType:'text/html',body:'合成说明'});
   const match=u.pathname.match(/^\/api\/sanctuary\/creations\/(9|10)\/kv(\/[^/]+)?$/);
   if(match&&req.method()==='GET')return route.fulfill({json:{data:{}}});
   if(match&&req.method()==='PUT'){
     writes.push([match[1],JSON.parse(req.postDataJSON().value)]);
     return route.fulfill({json:{ok:true}});
   }
   if(!u.pathname.startsWith('/static/')||req.method()!=='GET'||!/[.](js|css)$/.test(u.pathname))return route.abort();
   if(live)return route.continue();
   const f=path.resolve('hakoniwa',u.pathname.slice(1));
   if(!fs.existsSync(f))return route.abort();
   return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
  });
  await page.goto(base+'/__desk_kit_fixture');
  if(!process.argv.includes('--compare-only')){
  const section=page.getByRole('region',{name:'合成倒计时'}), timer=section.locator('.sp-kit-count');
  const start=section.getByRole('button',{name:'开始',exact:true});
  await start.press('Enter');
  const pause=section.getByRole('button',{name:'暂停',exact:true});
  await pause.focus();
  const node=await pause.elementHandle();
  await section.evaluate(node=>{
   window.kitControlsMutations=0;
   new MutationObserver(records=>{window.kitControlsMutations+=records.length;})
    .observe(node.querySelector('.sp-kit-actions'),{childList:true,subtree:true,attributes:true});
  });
  await page.clock.runFor(1000);
  assert.equal(await timer.textContent(),'00:11');
  assert.equal(await node.evaluate(el=>el.isConnected&&el===document.activeElement),true,'each tick must keep the focused button');
  await page.clock.fastForward(5000);
  assert.equal(await timer.textContent(),'00:06','after suspended timers, remaining time is based on elapsed time, not callback count');
  assert.equal(await page.evaluate(()=>kitControlsMutations),0,'timer ticks do not redraw controls');
  await page.keyboard.press('Space');
  await start.waitFor();
  assert.equal(await start.evaluate(el=>el===document.activeElement),true);
  assert.deepEqual(writes,[['10',{remaining:6}]]);
  await start.press('Enter');
  await page.clock.fastForward(6600);
  assert.equal(await timer.textContent(),'到了');
  assert.equal(await timer.getAttribute('aria-live'),'off','do not announce each tick');
  assert.equal(await section.getByRole('status').textContent(),'倒计时结束');
  assert.deepEqual(writes,[['10',{remaining:6}],['10',{remaining:0}]]);
  }
  const region=page.getByRole('region',{name:'合成比选'});
  const link=region.getByRole('link',{name:/打开链接/});
  const opened=page.waitForEvent('popup',{timeout:2000}).catch(()=>null);
  await link.press('Enter');
  const popup=await opened;
  assert.equal(writes.filter(([id])=>id==='9').length,0,'opening a link must not silently select the parent option');
  assert.ok(popup,'the actual specification link should open');
  await popup.waitForURL(base+'/fixture-spec');
  await popup.close();
  const b=region.getByRole('radio',{name:/选项 B/});
  await b.press('Space');
  await page.waitForFunction(()=>document.querySelector('[role=radio][aria-checked=true]')?.textContent.includes('选项 B'));
  assert.equal(await b.evaluate(el=>el===document.activeElement),true);
  assert.equal(writes.at(-1)[1].selected,'b');
  assert.deepEqual(errors,[]);
  console.log('DESK_KIT_CONTROL_SCOPE',width);
  await context.close();
 }
}finally{await browser.close();}
