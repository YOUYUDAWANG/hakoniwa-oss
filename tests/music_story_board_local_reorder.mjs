import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:31089';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/space/space-story.css"><main class="hk-space-root"></main><div id="toast-host" popover="manual"></div>
<script type="module">
import {createStoryPlayer} from '/static/space/music-art-story.js';
window.seeks=[];
window.sp=createStoryPlayer({onSeek:s=>window.seeks.push(s)});
const pixel='data:image/svg+xml,%3Csvg%20xmlns=%22http://www.w3.org/2000/svg%22%20width=%22320%22%20height=%22180%22%3E%3Cpath%20fill=%22%23677690%22%20d=%22M0,0h320v180H0z%22/%3E%3C/svg%3E';
window.fixture={id:42,status:'ready',narrative_mode:'comic4',story_title:'合成夜行',scene_count:4,ready_count:4,
 scenes:[1,2,3,4].map(n=>({scene_no:n,start_ms:(n-1)*10000,end_ms:n*10000,status:'ready',summary:'样例序幕 '+n,url:pixel}))};
document.querySelector('main').append(sp.root);sp.playStory(fixture);
</script>`;
const browser=await launchChromium();
try{
 for(const width of [320,390,1280]){
  const page=await browser.newPage({viewport:{width,height:850},hasTouch:width<500,reducedMotion:'reduce'});
  page.setDefaultTimeout(4000);
  const errors=[], outside=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base || req.method()!=='GET'){outside.push(req.method()+' '+u.href);return route.abort();}
   if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')&&/\.(js|css)$/.test(u.pathname)){
    const f=path.resolve(root,u.pathname.slice('/static/'.length));
    if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
   }
   return route.fulfill({status:404});
  });
  await page.goto(base);
  const open=page.getByRole('button',{name:'故事板',exact:true});
  const close=page.getByRole('button',{name:'关闭故事板',exact:true});
  const card=n=>page.locator('.hk-sb-card[data-scene-no="'+n+'"]');
  const order=()=>page.locator('.hk-sb-card').evaluateAll(xs=>xs.map(x=>Number(x.dataset.sceneNo)));
  const earlier=n=>page.getByRole('button',{name:'第 '+n+' 幕前移',exact:true});
  const later=n=>page.getByRole('button',{name:'第 '+n+' 幕后移',exact:true});
  const arrange=page.getByRole('button',{name:'调整拼贴',exact:true});
  const use=async locator=>width<500?locator.tap():locator.press('Enter');
  await open.click();
  assert.deepEqual(await order(),[1,2,3,4]);
  assert.equal(await earlier(3).isVisible(),false,'default reading view is unchanged');
  await use(arrange);
  await earlier(3).waitFor();
  assert.equal(await page.getByRole('button',{name:'删除',exact:true}).isVisible(),false);
  assert.equal(await card(1).getByRole('button',{name:/前移|后移/}).count(),0);
  assert.ok(await earlier(2).isDisabled());
  assert.ok(await later(4).isDisabled());
  await use(earlier(3));
  assert.deepEqual(await order(),[1,3,2,4]);
  assert.ok(await later(3).evaluate(el=>{
    const r=el.getBoundingClientRect(), g=el.closest('.hk-sb-grid').getBoundingClientRect();
    return r.top >= g.top - 1 && r.bottom <= g.bottom + 1;
  }),'the moved card controls stay visible without searching for them');
  const bounds=await page.locator('.hk-story-board').evaluate(e=>[e.clientWidth,e.scrollWidth]);
  assert.ok(bounds[1]<=bounds[0]+1,'no horizontal overflow with ordering controls visible');
  if(process.env.BOARD_SHOTS) await page.screenshot({path:`${process.env.BOARD_SHOTS}/board-${width}.png`});
  if(width===1280)assert.ok(await later(3).evaluate(el=>el===document.activeElement),'focus stays on the moved card at its new boundary');
  await use(later(2));
  assert.deepEqual(await order(),[1,3,4,2]);
  assert.equal(await close.isVisible(),true,'rearranging a card does not leave the story');
  assert.deepEqual(await page.evaluate(()=>window.seeks),[],'rearranging is not a seek or play gesture');
  assert.deepEqual(await page.evaluate(()=>fixture.scenes.map(s=>s.scene_no)),[1,2,3,4],'official timeline is not mutated');
  await close.click(); await open.click();
  assert.deepEqual(await order(),[1,3,4,2],'same local collage returns on reopening');
  assert.equal(await earlier(2).isVisible(),false);
  await page.getByRole('button',{name:'恢复原序',exact:true}).click();
  assert.deepEqual(await order(),[1,2,3,4]);
  assert.deepEqual(outside,[]);assert.deepEqual(errors,[]);
  console.log(width,'touch/keyboard collage ordering, local only, anchor and real timing intact');
  await page.close();
 }
}finally{await browser.close();}
