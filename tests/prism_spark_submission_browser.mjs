import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:41181';
const bundled=process.env.PRISM_DIST_MODULE;
const entry=bundled || '/static/space/prism-studio.js';
const feature=bundled ? "createObservatoryView({initialBoard:'projects',snapshot:{}})" : 'createPrismStudioSection()';
const name=bundled ? 'createObservatoryView' : 'createPrismStudioSection';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<div class="hk-space-root" id="host"></div><div id="toast-host" popover="manual"></div>
<script type="module">import {${name}} from '${entry}';
document.querySelector('#host').append(${feature}.root);</script>`;
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const browser=await launchChromium();
try{
  for(const width of [390,1280]){
    const page=await browser.newPage({viewport:{width,height:850}});
    page.setDefaultTimeout(3500);
    const calls=[], releases=[], errors=[], bad=[];
    let releaseGoals;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url());
      if(u.origin!==origin)return route.abort();
      if(u.pathname==='/synthetic-prism')return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/api/c/goals'&&u.searchParams.get('limit')==='20'){
        await new Promise(r=>{releaseGoals=r});
        return route.fulfill({json:{items:[{id:91,title:'合成目标'}]}});
      }
      if(u.pathname==='/api/prism/sparks'&&req.method()==='POST'){
        calls.push(req.postDataJSON());
        const data=await new Promise(r=>releases.push(r));
        return route.fulfill({json:data});
      }
      if(bundled&&req.method()==='GET'&&u.pathname.startsWith('/api/'))return route.fulfill({json:{items:[]}});
      if(u.pathname.startsWith('/api/')){bad.push(u.pathname);return route.abort();}
      if(req.method()==='GET'&&u.pathname.startsWith('/static/')&&/\.(js|css)$/.test(u.pathname)){
        if(live)return route.continue();
        const mime=u.pathname.endsWith('.css')?'text/css':'text/javascript';
        try{return await route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
        catch{return route.abort();}
      }
      return route.abort();
    });
    await page.goto(origin+'/synthetic-prism');
    await page.getByRole('tab',{name:'事实与开放推演'}).click();
    const draft=page.getByPlaceholder(/限定一个关注方向/);
    const submit=page.getByRole('button',{name:'启动多机制跨界发现'});
    const initial='第一份合成问题';
    await draft.fill(initial);
    await page.getByRole('button',{name:'开放推演',exact:true}).click();
    await submit.click();
    await draft.fill('正在写下一份合成草稿');
    await page.getByRole('button',{name:'矛盾发现',exact:true}).click();
    await draft.focus();
    await draft.evaluate(e=>{e.setSelectionRange(3,3);window.originalDraft=e;});
    for(let i=0;i<40&&(!calls.length||!releaseGoals);i++)await wait(30);
    assert.equal(typeof releaseGoals,'function');
    if(!calls.length){
      releaseGoals();
      for(let i=0;i<40&&!calls.length;i++)await wait(30);
      assert.fail('点击后的编辑串到旧请求，实际请求：'+JSON.stringify(calls));
    }
    assert.deepEqual(calls,[{focus:initial,mode:'speculate'}]);
    releases.shift()({sparks:[{title:'合成结果甲',hypothesis:'合成内容'}],epistemic_track:'open_speculation'});
    await page.getByText('合成结果甲',{exact:true}).waitFor();
    assert.ok(await page.getByText('这组来自：开放推演 · 第一份合成问题',{exact:true}).isVisible());
    const draftState=()=>draft.evaluate(e=>[e===window.originalDraft,e===document.activeElement,e.selectionStart,e.value]);
    assert.deepEqual(await draftState(),[true,true,3,'正在写下一份合成草稿']);
    assert.equal(await page.getByRole('button',{name:/记入/}).count(),0);
    releaseGoals();
    await page.getByRole('button',{name:'记入「合成目标」'}).waitFor();
    assert.deepEqual(await draftState(),[true,true,3,'正在写下一份合成草稿']);
    await page.getByRole('button',{name:'换一组发现'}).click();
    for(let i=0;i<40&&calls.length<2;i++)await wait(30);
    assert.deepEqual(calls[1],{focus:'正在写下一份合成草稿',mode:'contradiction'});
    releases.shift()({sparks:[{title:'合成结果乙',hypothesis:'合成内容'}]});
    await page.getByText('合成结果乙',{exact:true}).waitFor();
    assert.ok(await page.getByText('这组来自：矛盾发现 · 正在写下一份合成草稿',{exact:true}).isVisible());
    assert.deepEqual(bad,[]);assert.deepEqual(errors,[]);
    await page.close();
    console.log('PRISM_SPARK_INPUT',width);
  }
} finally {await browser.close();}
