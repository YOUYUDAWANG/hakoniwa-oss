import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const bundle=process.argv.find(a=>/^cinema-view-[A-Z0-9]+\.js$/.test(a));
const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:32757';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-cinema.css"><style>.sp-cin-posture{height:100vh}</style>
<div id="toast-host" popover="manual"></div><script type="module">
import {createCinemaView} from '${bundle?'/static/dist/c/'+bundle:'/static/space/cinema-view.js'}';
const view=createCinemaView();document.body.append(view.root);view.reveal();window.testCinema=view;
</script>`;
const browser=await launchChromium();
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:840}});page.setDefaultTimeout(4000);
  const calls=[],replies=[],errors=[],unexpected=[];
  page.on('pageerror',e=>errors.push(e.message));
  const shared='同一部合成番',other='第二部合成番';
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/follow-fixture')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/cinema')return route.fulfill({json:{connected:true,shelves:[{id:'fixture',name:'合成片库'}]}});
   if(u.pathname==='/api/cinema/schedule')return route.fulfill({json:{ok:true,days:[
    {id:1,items:[{name:shared}]},{id:2,items:[{name:shared},{name:other}]},
   ],following:[]}});
   if(u.pathname==='/api/cinema/media/subscribe'&&req.method()==='POST'){
    calls.push(req.postDataJSON().title);
    const ok=await new Promise(resolve=>replies.push(resolve));
    return route.fulfill({json:ok?{ok:true}:{ok:false,error:'合成追番未成'}});
   }
   if(u.pathname==='/api/cinema/library/fixture')return route.fulfill({json:{total:1,items:[{id:'tile-0',name:'留在合成片库',type:'Movie'}]}});
   if(u.pathname.startsWith('/api/music/sessions/'))return route.fulfill({status:204});
   if(u.pathname.startsWith('/api/')&&req.method()==='GET')return route.fulfill({json:{}});
   if(u.pathname.startsWith('/api/')){unexpected.push(u.pathname);return route.abort();}
   if(req.method()!=='GET'||!u.pathname.startsWith('/static/'))return route.abort();
   if(live)return route.continue();
   try{return route.fulfill({contentType:u.pathname.endsWith('.js')?'text/javascript':'text/css',body:await readFile('hakoniwa'+u.pathname)});}
   catch{return route.abort();}
  });
  const chooseDay=async day=>{
   await page.getByRole('tablist',{name:'每日放送'}).getByRole('tab',{name:new RegExp('^'+day)}).press('Enter');
  };
  const row=title=>page.locator('.sp-cin-still-wrap').filter({hasText:title});
  const follow=title=>row(title).locator('.sp-cin-sched-sub');
  const received=async (ok,n)=>{
   for(let i=0;i<50&&replies.length<n;i++)await new Promise(r=>setTimeout(r,10));
   assert.ok(replies[n-1],'synthetic receipt pending');
   const response=page.waitForResponse(r=>r.url().endsWith('/media/subscribe'));
   replies[n-1](ok); await (await response).finished();
  };
  await page.goto(base+'/follow-fixture');
  await page.getByRole('tab',{name:'追番',exact:true}).press('Enter');
  await chooseDay('周一');
  const first=page.waitForRequest(r=>r.url().endsWith('/media/subscribe'));
  await follow(shared).press('Enter');await first;
  await chooseDay('周二');
  // The same title on a second day mounts a different button.
  await follow(shared).press('Enter');
  await page.waitForTimeout(120);
  assert.deepEqual(calls,[shared],'one subscription only, even after changing weekday');
  assert.equal(await follow(shared).getAttribute('aria-disabled'),'true');
  await received(true,1);
  await page.getByRole('heading',{name:'我在追'}).waitFor();
  assert.equal(await follow(shared).count(),0);
  assert.equal(await page.evaluate(()=>document.activeElement.querySelector('b')?.textContent),shared,
    'keyboard focus stays on the original show that was just followed');
  assert.equal(await page.locator('.sp-cin-weekdays [aria-selected="true"]').textContent().then(t=>t.includes('周二')),true);

  const second=page.waitForRequest(r=>r.url().endsWith('/media/subscribe'));
  await follow(other).press('Enter');await second;
  await received(false,2);
  await page.getByText('合成追番未成',{exact:true}).waitFor();
  assert.notEqual(await follow(other).getAttribute('aria-disabled'),'true');
  assert.equal(await follow(other).evaluate(e=>e===document.activeElement),true);
  const third=page.waitForRequest(r=>r.url().endsWith('/media/subscribe'));
  await follow(other).press('Space');await third;
  await page.getByRole('tab',{name:'合成片库',exact:true}).press('Enter');
  await page.getByRole('button',{name:'留在合成片库',exact:true}).waitFor();
  const library=await page.getByRole('button',{name:'留在合成片库',exact:true}).elementHandle();
  await received(true,3);
  await page.waitForTimeout(100);
  assert.ok(await library.evaluate(e=>e.isConnected),'late success does not repaint the library wall');
  assert.equal(await page.getByRole('heading',{name:'我在追'}).count(),0);
  await page.getByRole('tab',{name:'追番',exact:true}).press('Enter');
  await page.locator('.sp-cin-follow-sec').getByText(other,{exact:true}).waitFor();
  assert.deepEqual(calls,[shared,other,other]);
  assert.deepEqual(errors,[]);
  assert.deepEqual(unexpected,[]);
  console.log('CINEMA_FOLLOW_TITLE_AND_FOCUS',width);
  await page.close();
 }
}finally{await browser.close();}
