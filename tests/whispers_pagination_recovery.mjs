import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const origin = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:36788';
const compiled = Boolean(process.env.WHISPERS_DIST_MODULE);
const entry = process.env.WHISPERS_DIST_MODULE || '/static/space/whispers-view.js';
const manifest = JSON.parse(await readFile('hakoniwa/static/dist/manifest.json'));
const routeCss = '/static/space/space-whispers.css';
const css = compiled ? manifest.css[routeCss] : routeCss;
const view = compiled ? 'createSanctuaryView' : 'createWhispersView';
const html = light => `<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width"><link rel=stylesheet href="${css}"><style>html,body{margin:0;background:${light?'#f3efe8':'#24211c'}}.hk-space-root{height:100vh;display:flex;flex-direction:column}</style>
<main class="hk-space-root" ${light?'data-light-stage':''}><button type="button" id="other">隔离的其他操作</button></main><script type=module>
import {${view}} from '${entry}';
const v=${view}({});
document.querySelector('main').append(v.root);
v.reveal?.();
</script>`;
const row = id => ({id,started_at:'2026-01-01T15:00:00Z',started_by:'alice',state:'done',lines:[{who:'爱丽丝',text:'合成旧记录 '+id}]});
const head = Array.from({length:20},(_,i)=>row(40-i));
const browser=await launchChromium();
try {
 for(const [width,light] of [[390,false],[1280,true]]){
  const page=await browser.newPage({viewport:{width,height:820}});
  page.setDefaultTimeout(4500);
  const paths=[],errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  let oldAttempts=0, revoked=0, failHead=false, holdPage=null, insertHead=false;
  let releaseOld;
  const held=new Promise(r=>{releaseOld=r});
  await page.route('**/*',async route=>{
   const request=route.request(), u=new URL(request.url());
   if(u.origin!==origin || request.method()!=='GET')return route.abort();
   if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html(light)});
   if(u.pathname==='/api/together/talks'){
    const before=u.searchParams.get('before');
    paths.push(before);
    if(revoked)return route.fulfill({status:revoked,json:{error:'fixture_access_revoked'}});
    if(!before){
     if(failHead)return route.fulfill({status:503,json:{error:'fixture_unavailable'}});
     return route.fulfill({json:{talks:insertHead?[row(41),...head.slice(0,19)]:head}});
    }
    if(++oldAttempts===1){ await held; return route.fulfill({status:503,json:{error:'fixture_unavailable'}}); }
    if(holdPage)await holdPage;
    return route.fulfill({json:{talks:[row(20),row(19)]}});
   }
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{items:[],creations:[]}});
   if(u.pathname.startsWith('/static/') && /\.(js|css)$/.test(u.pathname)){
    if(live)return route.continue();
    return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:await readFile('hakoniwa'+u.pathname)});
   }
   return route.fulfill({status:404});
  });
  const openView=async()=>{if(compiled)await page.getByRole('button',{name:'她和爱丽丝的悄悄话'}).click();};
  await page.goto(origin);
  await openView();
  const talks=page.getByRole('region',{name:'悄悄话',exact:true}).getByRole('article'), more=page.getByRole('button',{name:'更早的',exact:true});
  await more.waitFor();
  const first=await talks.first().elementHandle();
  const req=page.waitForRequest(r=>r.url().includes('before=21'));
  await more.press('Enter');
  await req;
  await more.press('Space');
  releaseOld();
  const retry=page.getByRole('button',{name:'重试更早的',exact:true});
  await retry.waitFor();
  assert.deepEqual(paths,[null,'21'],'a pending request cannot be repeated by key press');
  assert.ok(await retry.evaluate(el=>el===document.activeElement));
  assert.ok(await first.evaluate(el=>el.isConnected),'current reading is not re-created on error');
  assert.equal(await talks.count(),20);
  await retry.press('Enter');
  await page.getByText('合成旧记录 20',{exact:true}).waitFor();
  assert.deepEqual(paths,[null,'21','21'],'retry uses the same cursor');
  assert.equal(await talks.count(),22);
  assert.ok(await first.evaluate(el=>el.isConnected),'loading older entries appends without replacing current reading');
  if(!compiled)assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width,'the reading pane, including its padding, fits the viewport');
  assert.match(await page.evaluate(()=>document.activeElement.textContent),/合成旧记录 20/);
  assert.ok(!(await more.isVisible()));
  const reading=await talks.nth(20).elementHandle();
  await talks.nth(20).evaluate(el=>{
   el.focus();
   el.scrollIntoView({block:'start'});
   const list=el.parentElement;
   window.whisperRemovals=0;
   new MutationObserver(records=>{for(const r of records)window.whisperRemovals+=r.removedNodes.length;})
    .observe(list,{childList:true});
  });
  const offset = await reading.evaluate(el=>el.getBoundingClientRect().top);
  const signal = () => page.evaluate(()=>window.dispatchEvent(new Event('hakoniwa:resource-changed')));
  insertHead=true;
  await signal();
  await page.getByText('合成旧记录 41',{exact:true}).waitFor();
  assert.equal(await talks.count(),23,'refreshing the newest page does not remove older pages');
  assert.ok(await reading.evaluate(el=>el===document.activeElement),'continues reading the same focused row');
  assert.equal(await page.evaluate(()=>window.whisperRemovals),0,'unchanged rows stay mounted');
  assert.ok(Math.abs(await reading.evaluate(el=>el.getBoundingClientRect().top)-offset)<2,'the section being read does not move');
  assert.ok(!(await more.isVisible()),'the finished older cursor is not reset by a head refresh');
  if(process.env.DOT_WHISPERS_SHOTS)await page.screenshot({path:`${process.env.DOT_WHISPERS_SHOTS}/whispers-${width}.png`});
  revoked=403;
  await page.evaluate(()=>window.dispatchEvent(new Event('hakoniwa:resource-changed')));
  await page.getByText('当前不能查看悄悄话。',{exact:true}).waitFor();
  assert.equal(await talks.count(),0,'an access denial must remove previously loaded records');
  assert.deepEqual(errors,[]);
  // Cold-open recovery, then keep focus if the reader has moved elsewhere
  // while an older page is in flight.
  revoked=0;
  insertHead=false;
  failHead=true;
  await page.reload();
  await openView();
  const retryHead=page.getByRole('button',{name:'重试读取',exact:true});
  await retryHead.waitFor();
  assert.equal(await talks.count(),0);
  failHead=false;
  await retryHead.press('Enter');
  await more.waitFor();
  let releasePage;
  holdPage=new Promise(resolve=>{releasePage=resolve});
  const second=page.waitForRequest(r=>r.url().includes('before=21'));
  await more.press('Enter');
  await second;
  const other=page.getByRole('button',{name:'隔离的其他操作'});
  await other.focus();
  releasePage();
  await page.getByText('合成旧记录 20',{exact:true}).waitFor();
  assert.ok(await other.evaluate(el=>el===document.activeElement));
  revoked=401;
  await page.evaluate(()=>window.dispatchEvent(new Event('hakoniwa:resource-changed')));
  await page.getByText('当前不能查看悄悄话。',{exact:true}).waitFor();
  assert.equal(await talks.count(),0);
  assert.ok(await other.evaluate(el=>el===document.activeElement));
  assert.deepEqual(errors,[]);
  console.log('WHISPERS_RECOVERY',width,paths);
  await page.close();
 }
} finally { await browser.close(); }
