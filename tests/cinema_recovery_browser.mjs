// Drive the real player bridge and CSS. No Emby, external downloads or system clipboard.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30752';
const browser = await launchChromium();
const html = `<!doctype html><meta charset="utf-8">
<link rel="stylesheet" href="/static/space/space-cinema.css">
<style>*{box-sizing:border-box} body{margin:0} .sp-cin-posture{height:100vh} [hidden]{display:none!important}</style>
<div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
window.received = [];
window.__hkShell = {cinema:1, cinemaRecovery:true};
window.webkit = {messageHandlers:{hkShell:{postMessage:({cinema})=>{if(cinema)received.push(cinema)}}}};
window.view = createCinemaView({onAskNijika:ctx=>{window.draft=ctx}});
document.body.append(view.root);
view.reveal();
</script>`;
const ep = {type:'Episode',id:'1',series:'测试',name:'第一集',season:1,episode:1,runtime:200,
  progress:{position:21,percent:10.5,duration:200,played:false}};
const movie = {type:'Movie',name:'同名',year:2015,kind_label:'动画电影',id:'8',tmdb_id:60,playable:true};
const shelves = ['动画电影','动画剧集','真人电影','真人剧集','音乐现场','综艺','纪录片','短片'].map((name,i)=>({name,id:String(i+1)}));
try {
  const page = await browser.newPage({viewport:{width:1259,height:822},reducedMotion:'reduce'});
  page.setDefaultTimeout(6000);
  const errors = [], writes = [];
  let retry = false, offline = true;
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', async route => {
    const req=route.request(), u=new URL(req.url()), p=u.pathname, json=data=>route.fulfill({json:data});
    if(u.origin!==base)return route.abort();
    if(p==='/')return route.fulfill({contentType:'text/html',body:html});
    if(p.startsWith('/static/')){
      const f=path.resolve(root,p.slice(8));
      if(f.startsWith(root)&&fs.existsSync(f)&&/\.(js|css)$/.test(f))return route.fulfill({contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f)});
    }
    if(p==='/api/cinema')return json({connected:true,continue:[ep],shelves});
    if(p.endsWith('/play/2')&&!retry)return route.fulfill({status:503,json:{error:'offline'}});
    if(p.includes('/play/'))return json({...ep,id:p.at(-1),playable:true,start:21,duration:200,external:base+'/video',next:{id:'2'}});
    if(p.endsWith('/progress')){
      const data=req.postDataJSON();
      writes.push(data);
      if(offline)return route.fulfill({status:500,json:{ok:false}});
      ep.progress.position=data.seconds;
      return json({ok:true});
    }
    if(p.endsWith('/item/8'))return json(movie);
    if(p.endsWith('/schedule'))return json({days:[{id:1,items:[{name:'待收录',subscribed:true},{name:'新一集',in_library:true,unplayed:2}]}],following:[{name:'订阅'}]});
    return json({items:[movie],total:1,genres:[]});
  });
  await page.goto(base);
  const event = data => page.evaluate(e=>window.__hkCinemaEvent(e),data);
  const play = page.locator('.sp-cin-hero .sp-cin-play');
  await play.click();
  await page.waitForFunction(()=>received.some(r=>r.action==='play'));
  const sessionId=await page.evaluate(()=>received.find(r=>r.action==='play').sessionId);
  await event({type:'play_episode',sessionId,id:'2'});
  await page.waitForFunction(()=>received.some(r=>r.action==='switch_failed'));
  const attempt=await page.evaluate(()=>received.find(r=>r.action==='switch_failed').attempt);
  retry=true;
  await event({type:'retry_switch',attempt,sessionId});
  await page.waitForFunction(()=>received.some(r=>r.id==='2'&&r.action==='play'));
  await event({type:'closed',sessionId,pos:88});
  assert.equal(await page.evaluate(()=>view.isPlaying()),true);
  const second=await page.evaluate(()=>received.find(r=>r.id==='2'&&r.action==='play').sessionId);
  await event({type:'closed',sessionId:second,pos:58.4,dur:200});
  const button=page.getByRole('button',{name:'重试',exact:true});
  await button.waitFor();
  offline=false;
  await button.click();
  await page.getByText('进度已同步',{exact:true}).waitFor();
  assert(writes.find(r=>r.id==='2'&&r.seconds===58.4));
  assert(!writes.some(r=>r.seconds===88));
  const tab=name=>page.getByRole('tab',{name,exact:true}).click();
  await tab('动画电影');
  await page.locator('.sp-cin-grid .sp-cin-poster').first().waitFor();
  for(const width of [885,900,988,1100,1259,1440]){
    await page.setViewportSize({width,height:822});
    await page.evaluate(()=>view.focusSearch());
    const box=await page.locator('.sp-cin-search').boundingBox();
    assert(box.x>=0 && box.x+box.width<=width+1 && box.width>60, JSON.stringify({width,box}));
  }
  await tab('追番');
  await page.locator('.sp-cin-weekdays').waitFor();
  assert((await page.locator('.sp-cin-weekdays').boundingBox()).y < 400);
  assert.equal(await page.locator('[data-schedule-name]').first().getAttribute('data-schedule-name'),'新一集');
  await page.getByText('待入库',{exact:true}).waitFor();
  await page.evaluate(()=>view.focusSearch('同名 2015'));
  await page.getByText('2015 · 动画电影',{exact:true}).waitFor();
  assert((await page.locator('input.sp-cin-search').boundingBox()).width >= 250);
  await page.getByRole('button',{name:'同名',exact:true}).click();
  await page.getByText('匹配有误',{exact:true}).click();
  await page.getByRole('button',{name:/起草/}).click();
  const draft=await page.evaluate(()=>window.draft);
  assert(!draft.autoSend && draft.prompt.includes('TMDB 60'));
  assert.deepEqual(errors,[]);
} finally { await browser.close(); }
