import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:31975';
const entry=process.env.SANC_DIST_MODULE || '/static/space/sanctuary-view.js';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<script type="module">
import {createSanctuaryView} from '${entry}';
const view=createSanctuaryView({companionPulse:{nijikaThoughts:[]},onPresenceChange: data=>window.sancPresence=data});
document.body.append(view.root);
</script>`;
const titles=['合成工具甲','合成工具乙','合成工具丙'];
const items=titles.map((title,i)=>({id:i+1,slug:'fixture-'+i,title,kind:'mini_tool',version:1,seen_at:'2026-12-07'}));
const detail=(i,version=1)=>({...items[i],version,code_html:'<h1>'+titles[i]+' '+version+'</h1>'});
const browser=await launchChromium();
try{
  for(const width of [390,1280]){
    const page=await browser.newPage({viewport:{width,height:850}});
    page.setDefaultTimeout(4500);
    const errors=[], pending=new Map();
    let hold=new Set([1]);
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url());
      if(u.origin!==base||req.method()!=='GET')return route.abort();
      if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/api/sanctuary/creations')return route.fulfill({json:items});
      const match=u.pathname.match(/^\/api\/sanctuary\/creations\/fixture-([0-2])$/);
      if(match){
        const i=Number(match[1]);
        const status=hold.has(i)?await new Promise(r=>pending.set(i,r)):200;
        return route.fulfill(status>=400?{status,json:{error:'合成暂不可用'}}:{json:detail(i,status===201?2:1)});
      }
      if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
      if(u.pathname.startsWith('/static/') && /\.(js|css)$/.test(u.pathname)){
        if(live)return route.continue();
        const type=u.pathname.endsWith('.css')?'text/css':'text/javascript';
        try {return await route.fulfill({contentType:type,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
        catch {return route.abort();}
      }
      return route.abort();
    });
    const rail=i=>page.locator('[data-creation-key="fixture-'+i+'"]');
    const stage=page.locator('.sp-sanc-stage-head');
    const content=(i,version=1)=>page.frameLocator('.sp-sanc-iframe').getByRole('heading',{name:titles[i]+' '+version,exact:true});
    const wait=async i=>{
      for(let j=0;j<100&&!pending.has(i);j++)await new Promise(r=>setTimeout(r,20));
      assert.ok(pending.has(i),'fixture held '+i);
    };
    const release=async (i,status)=>{
      await wait(i);
      const response=page.waitForResponse(r=>r.url().endsWith('/creations/fixture-'+i));
      pending.get(i)(status);pending.delete(i);
      await (await response).finished();
      await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    };
    await page.goto(base);
    await content(0).waitFor();
    await rail(1).click();await wait(1);
    await rail(2).click();await content(2).waitFor();
    await release(1,200);
    assert.equal(await stage.getByRole('heading').innerText(),titles[2],'late details cannot replace the selected tool');
    assert.equal(await page.evaluate(()=>window.sancPresence.creationSlug),'fixture-2');
    assert.equal(await content(2).count(),1);
    await rail(1).click();await wait(1);
    assert.equal(await page.locator('.sp-sanc-iframe').count(),0,'pending tool cannot expose the old tool controls');
    await release(1,503);
    await page.getByText('暂时打不开这件小工具。',{exact:true}).waitFor();
    await page.getByRole('button',{name:'重试打开'}).click();await wait(1);
    await release(1,200);
    await content(1).waitFor();
    await page.evaluate(()=>window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection:'sanctuary'}})));
    await wait(1);
    await rail(2).click();await content(2).waitFor();
    await release(1,201);
    assert.equal(await stage.getByRole('heading').innerText(),titles[2],'late behind-the-scenes refresh stays with its requested tool');
    assert.equal(await content(2).count(),1);
    const sync=()=>page.evaluate(()=>window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection:'sanctuary'}})));
    hold=new Set([2]);
    await sync(); await wait(2);
    await rail(0).click(); await content(0).waitFor();
    await release(2,403);
    assert.equal(await content(0).count(),1,'late denial for a previous selection must not blank this one');
    hold=new Set([0]);
    await sync(); await release(0,503);
    assert.equal(await content(0).count(),1,'a transient error is not loss of access');
    await sync(); await release(0,403);
    const denied=page.getByText('暂时无法查看这件小工具。',{exact:true});
    await denied.waitFor();
    assert.equal(await page.locator('.sp-sanc-iframe,.sp-sanc-head-actions').count(),0);
    await sync(); await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(pending.size,0,'a denied preview must not automatically refetch');
    await rail(1).click(); await content(1).waitFor();
    await rail(0).click(); await release(0,401);
    await denied.waitFor();
    assert.equal(await page.getByRole('button',{name:'重试打开'}).count(),0);
    assert.deepEqual(errors,[]);
    await page.close();
    console.log('SANCTUARY_SELECTION_SCOPE',width);
  }
} finally {await browser.close();}
