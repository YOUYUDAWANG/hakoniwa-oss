import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30748';
const cinemaEntry = process.env.CINEMA_ENTRY || '/static/space/cinema-view.js';
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space-cinema.css"><style>.sp-cin-posture{height:100vh}</style><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from ${JSON.stringify(cinemaEntry)};
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
</script>`;
const browser=process.env.CINEMA_WEBKIT
  ? await createRequire(import.meta.url)('playwright-core').webkit.launch()
  : await launchChromium();
try {
  const page=await browser.newPage({viewport:{width:1150,height:800},reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const errors=[], calls=[], queries=[];
  let scheduleCalls=0, completeSchedule, completeFirstRetry;
  const firstRetryResponse=new Promise(resolve=>{completeFirstRetry=resolve;});
  const scheduleResponse=new Promise(resolve=>{completeSchedule=resolve;});
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html', body:html});
    if(u.pathname==='/api/cinema')return route.fulfill({json:{connected:true,continue:[{id:'continue-fixture',type:'Movie',name:'合成待续'}],shelves:[{id:'fixture',name:'合成片库'}]}});
    if(u.pathname==='/api/cinema/schedule'){
      if(++scheduleCalls===1)return route.fulfill({json:{ok:false,error:'合成断网',days:[],following:[]}});
      await scheduleResponse;
      return route.fulfill({json:{days:[{id:1,items:[]},{id:2,items:[]}],following:[]}});
    }
    if(u.pathname==='/api/cinema/library/fixture/genres')return route.fulfill({json:{genres:['动画','纪录片']}});
    if(u.pathname==='/api/cinema/library/fixture'){
      queries.push(u.searchParams);
      const offset=Number(u.searchParams.get('offset'));
      const filter=u.searchParams.get('watched')||'';
      const key=filter+':'+offset;
      calls.push(key);
      if(filter==='unplayed' && u.searchParams.get('sort')==='added' && offset===0){
        return route.fulfill({json:{total:1,items:[{id:'solo',type:'Movie',name:'合成独立电影'}]}});
      }
      if(filter==='unplayed')return route.fulfill({json:{total:0,items:[]}});
      if((offset===60||filter==='played')&&calls.filter(x=>x===key).length===1)return route.fulfill({status:503,json:{error:'fixture_offline',detail:'合成断网'}});
      if(filter==='played' && offset===0)await firstRetryResponse;
      return route.fulfill({json:{total:61,items:Array.from({length:offset===0?60:1},(_,i)=>({id:String(i+offset),type:'Movie',name:'合成电影 '+(i+offset)}))}});
    }
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
    if(u.pathname.startsWith('/static/')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f)&&/\.(js|css)$/.test(f))return route.fulfill({contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.addInitScript(() => {
    const NativeObserver = window.IntersectionObserver;
    window.IntersectionObserver = class extends NativeObserver {
      constructor(cb, opts) {
        super((entries, obs) => {
          if (!window.holdCinemaPrefetch || !entries.some(e => e.target.matches('.sp-cin-more'))) cb(entries, obs);
        }, opts);
      }
    };
    window.holdCinemaPrefetch = true;
  });
  await page.goto(base);
  await page.getByRole('tab',{name:'合成片库',exact:true}).click();
  const grid=page.locator('.sp-cin-grid');
  const first=grid.getByText('合成电影 0',{exact:true});
  await first.waitFor();
  await page.getByRole('button',{name:'加载更多',exact:true}).waitFor({timeout:1000});
  await page.evaluate(() => { window.holdCinemaPrefetch = false; });
  const existingPoster=await first.elementHandle();
  await page.locator('.sp-cin-scroll').evaluate(n=>n.scrollTop=0);
  await page.waitForTimeout(250);
  await page.locator('.sp-cin-scroll').evaluate(n=>n.scrollTop=n.scrollHeight);
  await page.waitForFunction(()=>document.body.textContent.includes('读不到'));
  const retry=page.getByRole('button',{name:'重试',exact:true});
  await retry.waitFor({timeout:1000});
  assert.equal(await first.count(),1);
  assert.equal(calls.filter(x=>x===':60').length,1,'no auto loop on a failed offset');
  await page.setViewportSize({width:390,height:844});
  await retry.focus();
  await page.keyboard.press('Enter');
  await grid.getByText('合成电影 60',{exact:true}).waitFor();
  assert.deepEqual(calls.filter(x=>x.startsWith(':')),[':0',':60',':60']);
  assert.ok(await first.evaluate((node,old)=>node===old,existingPoster),'retry appends without replacing the wall');
  assert.equal(await page.evaluate(()=>document.activeElement?.textContent),'已到片库末尾','keyboard focus stays in place after the final page');
  await page.getByText('筛选与排序',{exact:true}).click();
  await page.getByRole('combobox',{name:'观看状态'}).selectOption('played');
  await retry.waitFor();
  assert.equal(await first.count(),0,'new filter must not retain results from previous filter');
  await retry.focus();
  await page.keyboard.press('Enter');
  assert.equal(await retry.getAttribute('aria-disabled'),'true');
  assert.equal(await retry.evaluate(node=>document.activeElement===node),true,'first-page recovery keeps keyboard focus');
  await page.keyboard.press('Enter');
  completeFirstRetry();
  await first.waitFor();
  assert.equal(await page.getByRole('button',{name:'加载更多',exact:true}).evaluate(node=>document.activeElement===node),true,'successful retry leaves the same usable page button');
  assert.equal(calls.filter(x=>x==='played:0').length,2);
  await page.getByRole('combobox',{name:'观看状态'}).selectOption('unplayed');
  await grid.getByText('合成独立电影',{exact:true}).waitFor();
  assert.equal(await page.getByText('这个筛选下还没有影片',{exact:true}).count(),0,'a populated final first page is not empty');
  await page.waitForTimeout(350);
  assert.equal(calls.filter(x=>x==='unplayed:0').length,1,'a one-film result never requests a second page');
  await page.getByRole('combobox',{name:'排序',exact:true}).selectOption('year');
  await page.getByText('这个筛选下还没有影片',{exact:true}).waitFor();
  await page.getByRole('combobox',{name:'类型',exact:true}).selectOption('动画');
  await page.getByText('这个筛选下还没有影片',{exact:true}).waitFor();
  assert.equal(await grid.getByText('合成独立电影',{exact:true}).count(),0,'a genuinely empty filter clears the old film');
  assert.ok(queries.some(q=>q.get('watched')==='unplayed'&&q.get('sort')==='year'&&q.get('genre')==='动画'),'mobile controls use one coherent filter state');
  await page.setViewportSize({width:1150,height:800});
  assert.equal(await page.getByRole('button',{name:'未看',exact:true}).getAttribute('aria-pressed'),'true','same filter across sizes');
  assert.equal(await page.getByRole('combobox',{name:'按类型筛选'}).inputValue(),'动画','genre stays in sync on desktop');
  const all=page.getByRole('button',{name:'全部',exact:true});
  const allNode=await all.elementHandle();
  await all.focus();
  await page.keyboard.press('Enter');
  assert.ok(await all.evaluate((node,old)=>node===old && document.activeElement===node,allNode),'desktop filter activation keeps the same focused control');
  await page.keyboard.press(process.env.CINEMA_WEBKIT ? 'Alt+Tab' : 'Tab');
  assert.equal(await page.evaluate(()=>document.activeElement.textContent),'未看','Tab continues through desktop filters');
  const nameSort=page.getByRole('button',{name:'名字',exact:true});
  await nameSort.focus();
  await page.keyboard.press('Enter');
  assert.equal(await page.evaluate(()=>document.activeElement.textContent),'名字','desktop sorting does not discard keyboard focus');
  const resetDesktop=page.getByRole('button',{name:'恢复默认',exact:true});
  await resetDesktop.focus();
  await page.keyboard.press('Enter');
  assert.equal(await page.evaluate(()=>document.activeElement.textContent),'全部','when reset disappears, focus moves to the restored filter');
  await page.setViewportSize({width:390,height:844});
  await page.getByRole('combobox',{name:'观看状态'}).selectOption('unplayed');
  const resetMobile=page.getByRole('button',{name:'恢复默认',exact:true});
  assert.equal(await resetMobile.count(),1,'narrow layout only offers one reset button');
  await resetMobile.focus();
  await page.keyboard.press('Enter');
  assert.equal(await page.evaluate(()=>document.activeElement.tagName),'SUMMARY','mobile reset restores focus to the filter disclosure');
  assert.equal(await page.getByRole('combobox',{name:'观看状态'}).inputValue(),'');
  await page.getByRole('tab',{name:'追番',exact:true}).click();
  await page.getByText('时间表读不到',{exact:false}).waitFor();
  assert.equal(await page.getByText('今天没有更新条目',{exact:true}).count(),0,'a failed source is not a genuinely empty schedule');
  const scheduleRetry=page.getByRole('button',{name:'重试',exact:true});
  await scheduleRetry.focus({timeout:1200});
  await page.keyboard.press('Enter');
  await page.keyboard.press('Enter');
  assert.equal(await scheduleRetry.getAttribute('aria-disabled'),'true','retry remains focused but can only start one request');
  await page.waitForFunction(()=>document.body.textContent.includes('正在读取当季新番时间表'));
  await page.waitForTimeout(180);
  assert.equal(scheduleCalls,2,'repeated keyboard activation never starts a duplicate recovery request');
  completeSchedule();
  const weekdays=page.getByRole('tablist',{name:'每日放送'});
  await weekdays.waitFor();
  assert.equal(await page.evaluate(()=>document.activeElement.getAttribute('aria-selected')),'true','retry hands focus to the selected day');
  const tuesday=weekdays.getByRole('tab',{name:/周二/});
  await tuesday.focus();
  await page.keyboard.press('Enter');
  assert.equal(await tuesday.getAttribute('aria-selected'),'true');
  assert.match(await page.evaluate(()=>document.activeElement.textContent),/周二/,'switching days never drops focus back to the document');
  const emptyDay = await tuesday.textContent();
  await page.getByText(emptyDay.includes('今天') ? '今天没有更新条目' : '当天没有更新条目',{exact:true}).waitFor();
  assert.equal(scheduleCalls,2,'successful empty days are cached and do not retry');
  assert.deepEqual(errors,[]);
  console.log('cinema_library_network_recovery and mobile filters OK');
} finally {await browser.close();}
