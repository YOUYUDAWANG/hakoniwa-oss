import assert from 'node:assert/strict';
import fs from 'node:fs';
import {launchChromium} from './_playwright_helper.mjs';
import {createDemoReel} from '../hakoniwa/static/lab/memory-film/demo-reel.js';

const staticRoot=new URL('../hakoniwa/static/',import.meta.url);
const live=process.argv.includes('--live');
const url=live?'https://hakoniwa.example.com':'http://127.0.0.1:40241';
const asset='/static/lab/memory-film/index.html';
const reel=createDemoReel();
const first=reel.song_threads[0];
reel.has_real_memories=true;
reel.song_threads=[
 {...first,song_key:'fixture-version-a',song_id:'fixture-a',title:'同名合成曲',artist:'合成甲'},
 {...first,song_key:'fixture-version-b',song_id:'fixture-b',title:'同名合成曲',artist:'合成乙'},
];
function gate(){let release;const waiting=new Promise(r=>{release=r});return {release,waiting};}
async function prepare(browser,width,respond){
 const context=await browser.newContext({viewport:{width,height:840}});
 context.setDefaultTimeout(3500);
 const requests=[],errors=[];
 await context.route('**/*',route=>{
  const request=route.request(),u=new URL(request.url());
  assert.equal(request.method(),'GET','preview never writes');
  if(u.origin!==url)return route.abort();
  if(u.pathname==='/api/space/memory-film'){ requests.push(u);return respond(route,requests.length); }
  if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset=utf-8><h1>合成登录入口</h1>'});
  if(u.pathname.startsWith('/static/lab/memory-film/') || ['/static/space/space-appearance.js','/static/space/focus-modality.js'].includes(u.pathname)){
   if(live)return route.continue();
   const f=new URL(u.pathname.slice(8),staticRoot);
   if(f.href.startsWith(staticRoot.href)&&fs.existsSync(f)&&fs.statSync(f).isFile()){
    const kind=f.pathname.endsWith('.js')?'text/javascript':f.pathname.endsWith('.css')?'text/css':'text/html';
    return route.fulfill({contentType:kind,body:fs.readFileSync(f)});
   }
  }
  return route.fulfill({status:404});
 });
 const page=await context.newPage();
 page.setDefaultTimeout(3500);
 page.on('pageerror',e=>errors.push(e.message));
 return {context,page,requests,errors};
}

const browser=await launchChromium();
try{
 for(const width of [320,390,1280]){
  const slow=gate();
  const demo=await prepare(browser,width,async(route,n)=>{
   if(n===1)await slow.waiting;
   return route.fulfill({json:reel});
  });
  await demo.page.goto(url+asset+'?song=fixture-version-b');
  await demo.page.getByRole('button',{name:'先看演示'}).press('Enter');
  await demo.page.locator('#source-label').getByText(/演示底片/).waitFor();
  const readDemo=demo.page.locator('#btn-reload-real');
  const active=page=>page.evaluate(()=>document.activeElement.id);
  assert.equal(await active(demo.page),'btn-reload-real','source switch keeps focus in the same control group');
  assert.equal(await readDemo.getAttribute('aria-disabled'),'true','busy control is announced but stays in the tab order');
  await readDemo.press('Enter');
  assert.equal(demo.requests.length,1,'bootstrap and a repeat key press cannot duplicate the read');
  const modes=demo.page.getByRole('tablist',{name:'漫游视角'}).getByRole('tab');
  await modes.first().focus();
  await demo.page.keyboard.press('ArrowRight');
  assert.equal(await modes.nth(1).getAttribute('aria-selected'),'true','Right switches to the song lens from the lens row');
  await demo.page.getByRole('tabpanel',{name:'按歌漫游'}).waitFor();
  assert.equal(await modes.nth(1).evaluate(el=>el===document.activeElement),true);
  await demo.page.keyboard.press('End');
  await demo.page.getByRole('tabpanel',{name:'按地漫游'}).waitFor();
  await demo.page.keyboard.press('Home');
  await demo.page.getByRole('tabpanel',{name:'某一晚'}).waitFor();
  await demo.page.getByRole('button',{name:'灯箱铺面'}).click();
  assert.deepEqual(await modes.evaluateAll(nodes=>nodes.map(e=>[e.getAttribute('aria-selected'),e.tabIndex])),[['false',0],['false',-1],['false',-1]]);
  await modes.first().press('ArrowLeft');
  await demo.page.getByRole('tabpanel',{name:'按地漫游'}).waitFor();
  await demo.page.keyboard.press('Home');
  const sprockets=demo.page.locator('#sprockets');
  const tabs=sprockets.getByRole('tab');
  const tabStops=()=>tabs.evaluateAll(nodes=>nodes.flatMap((el,i)=>el.tabIndex===0?[i]:[]));
  const selectedIsVisible=()=>tabs.evaluateAll(nodes=>{
   const selected=nodes.find(e=>e.getAttribute('aria-selected')==='true');
   const strip=selected.parentElement.getBoundingClientRect(), tab=selected.getBoundingClientRect();
   return tab.left>=strip.left-1&&tab.right<=strip.right+1;
  });
  assert.deepEqual(await tabStops(),[0], 'exactly one night is in the initial tab order');
  await tabs.first().focus();
  await demo.page.keyboard.press('Tab');
  assert.equal(await demo.page.evaluate(()=>document.activeElement.id),'btn-next','Tab leaves the strip instead of walking every frame');
  await tabs.nth(0).evaluate(el=>el.dataset.probe='keep');
  await tabs.nth(0).press('ArrowRight');
  assert.equal(await tabs.nth(0).getAttribute('data-probe'),'keep','tab markers remain mounted while changing nights');
  assert.equal(await tabs.nth(1).getAttribute('aria-selected'),'true');
  assert.ok(await tabs.nth(1).evaluate(el=>el===document.activeElement));
  assert.equal(await tabs.nth(0).getAttribute('tabindex'),'-1');
  assert.deepEqual(await tabStops(),[1]);
  await demo.page.keyboard.press('End');
  assert.ok(await tabs.last().evaluate(el=>el===document.activeElement));
  assert.deepEqual(await tabStops(),[await tabs.count()-1]);
  assert.ok(await selectedIsVisible());
  await demo.page.keyboard.press('Home');
  assert.ok(await tabs.first().evaluate(el=>el===document.activeElement));
  await demo.page.keyboard.press('End');
  const prev=demo.page.getByRole('button',{name:'上一晚',exact:true});
  const next=demo.page.getByRole('button',{name:'下一晚',exact:true});
  await prev.press('Enter');
  assert.ok(await prev.evaluate(el=>el===document.activeElement),'while there are earlier nights, retain focus on previous');
  await next.press('Enter');
  assert.ok(await next.isDisabled());
  assert.ok(await tabs.last().evaluate(el=>el===document.activeElement),'the just-opened last night receives focus when Next becomes unavailable');
  assert.ok(await selectedIsVisible());
  await demo.page.keyboard.press('Home');
  await next.press('Space');
  await prev.press('Space');
  assert.ok(await prev.isDisabled());
  assert.ok(await tabs.first().evaluate(el=>el===document.activeElement),'the just-opened first night receives focus when Previous becomes unavailable');
  await demo.page.keyboard.press('ArrowRight');
  const explicitDemo=await demo.page.locator('#strip-counter').textContent();
  assert.equal(new URL(demo.page.url()).searchParams.get('song'),'fixture-version-b','sample navigation cannot overwrite a pending real deep link');
  const receipt=demo.page.waitForResponse(r=>r.url().includes('/api/space/memory-film'));
  slow.release();
  await receipt;
  await demo.page.getByRole('button',{name:'重新读取我的真实底片'}).waitFor();
  assert.equal(await demo.page.locator('#strip-counter').textContent(),explicitDemo,'automatic result cannot overwrite a deliberate demo');
  await demo.page.getByRole('button',{name:'重新读取我的真实底片'}).click();
  await demo.page.locator('#view-song').getByText('合成乙',{exact:true}).waitFor();
  assert.equal(await active(demo.page),'btn-toggle-demo','successful retry hands focus to the new source switch');
  assert.equal(new URL(demo.page.url()).searchParams.get('song'),'fixture-version-b');
  assert.equal(await demo.page.getByRole('link',{name:'登录箱庭'}).count(),0);
  assert.deepEqual(demo.errors,[]);
  await demo.context.close();

  let status=401, pendingRead=null;
  const expired=await prepare(browser,width,async route=>{
    if(pendingRead)await pendingRead.waiting;
    return route.fulfill(status===200?{json:reel}:{status,json:{error:'synthetic'}});
  });
  await expired.page.goto(url+asset+'?song=fixture-version-b');
  const login=expired.page.getByRole('link',{name:'登录箱庭',exact:true});
  await login.waitFor();
  assert.match(expired.page.url(),/[?]song=fixture-version-b/);
  const opened=expired.context.waitForEvent('page');
  await login.click();
  const signIn=await opened;
  await signIn.getByRole('heading',{name:'合成登录入口'}).waitFor();
  assert.equal(new URL(signIn.url()).pathname,'/');
  await signIn.close();
  assert.equal(new URL(expired.page.url()).searchParams.get('song'),'fixture-version-b');
  status=403;
  await expired.page.getByRole('button',{name:'重新读取我的真实底片'}).click();
  await expired.page.getByText(/当前账号不能读取真实底片/).first().waitFor();
  assert.equal(await login.count(),0);
  status=200;
  await expired.page.getByRole('button',{name:'重新读取我的真实底片'}).click();
  await expired.page.locator('#view-song').getByText('合成乙',{exact:true}).waitFor();
  await expired.page.reload();
  await expired.page.locator('#view-song').getByText('合成乙',{exact:true}).waitFor();
  assert.equal(new URL(expired.page.url()).searchParams.get('song'),'fixture-version-b','refresh preserves the exact recording rather than first song of the same title');
  const showSample=expired.page.getByRole('button',{name:'看演示样本',exact:true});
  const returnReal=expired.page.getByRole('button',{name:'重新读取我的真实底片',exact:true});
  await showSample.press('Enter');
  assert.equal(await active(expired.page),'btn-reload-real');
  await expired.page.getByRole('button',{name:'下一晚',exact:true}).click();
  assert.equal(new URL(expired.page.url()).searchParams.get('song'),'fixture-version-b','browse the fictional sample without moving the actual point of return');
  status=503;
  pendingRead=gate();
  const beforeRetry=expired.requests.length;
  await returnReal.press('Enter');
  await expired.page.getByText('正在重新读取近 120 天真实记忆底片…',{exact:true}).waitFor();
  assert.equal(await active(expired.page),'btn-reload-real','focus stays through a slow request');
  await returnReal.press('Space');
  assert.equal(expired.requests.length,beforeRetry+1);
  pendingRead.release(); pendingRead=null;
  await expired.page.getByText('暂时连不上箱庭接口，先保留演示底片',{exact:true}).waitFor();
  assert.equal(await active(expired.page),'btn-reload-real','failure keeps the retry button focused');
  assert.equal(await returnReal.getAttribute('aria-disabled'),null);
  assert.equal(new URL(expired.page.url()).searchParams.get('song'),'fixture-version-b','recovery retains the anchor after a temporary failure');
  status=200;
  await returnReal.press('Enter');
  await expired.page.locator('#view-song').getByText('合成乙',{exact:true}).waitFor();
  await expired.page.getByRole('tab',{name:'某一晚',exact:true}).click();
  await expired.page.getByRole('button',{name:'下一晚',exact:true}).click();
  const selected=new URL(expired.page.url()).searchParams.get('date');
  await expired.page.getByRole('button',{name:'灯箱铺面',exact:true}).click();
  await showSample.press('Enter');
  await expired.page.getByRole('button',{name:'下一晚',exact:true}).click();
  pendingRead=gate();
  await returnReal.press('Enter');
  await expired.page.getByText('正在重新读取近 120 天真实记忆底片…',{exact:true}).waitFor();
  await expired.page.locator('#btn-appearance').focus();
  pendingRead.release(); pendingRead=null;
  await expired.page.locator('#view-table').waitFor();
  assert.equal(await active(expired.page),'btn-appearance','a late receipt cannot steal focus someone moved while waiting');
  assert.equal(new URL(expired.page.url()).searchParams.get('date'),selected,'the actual selected date follows its table posture back from the sample');
  assert.equal(expired.requests.at(-1).searchParams.get('date'),selected);
  assert.equal(await expired.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  assert.deepEqual(expired.errors,[]);
  await expired.context.close();
  const absent=await prepare(browser,width,route=>route.fulfill({json:reel}));
  for(const [key,value,name] of [['song','fixture-no-longer-present','歌曲'],['place','fixture-unknown-place','地点'],['date','2026-01-01','日期']]){
    await absent.page.goto(url+asset+'?'+key+'='+value);
    await absent.page.locator('#view-night').waitFor();
    assert.match(await absent.page.locator('#live-msg').textContent(),new RegExp(name+'.*最近一晚'),'do not silently substitute another frame for a missing '+key+' anchor');
    assert.equal(new URL(absent.page.url()).searchParams.get(key),value,'opening a missing deep link does not silently replace it');
    await absent.page.getByRole('button',{name:'下一晚'}).click();
    assert.match(absent.page.url(),/[?]date=/);
    assert.notEqual(new URL(absent.page.url()).searchParams.get(key),value,'explicit navigation may replace the original target');
  }
  assert.deepEqual(absent.errors,[]);
  await absent.context.close();
  console.log('MEMORY_FILM_ENTRY',width);
 }
} finally { await browser.close(); }
