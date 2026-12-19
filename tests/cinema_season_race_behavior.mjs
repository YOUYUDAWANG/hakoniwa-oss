import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const live=process.argv.includes('--live');
const base = live?'https://hakoniwa.example.com':'http://127.0.0.1:30725';
const entry=process.env.CINEMA_ENTRY||'/static/space/cinema-view.js';
const css=process.env.CINEMA_CSS||'/static/space/space-cinema.css';
const fixture='/cinema-detail-choice-fixture';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="${css}"><button id="outside">其他控件</button><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '${entry}';
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
</script>`;
const browser = await launchChromium();
try {
 for(const width of [390,1280]){
  const page = await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
  page.setDefaultTimeout(6000);
  const seasonNames = ['第一季', '第二季', '第三季'];
  const ep = (season) => ({id: 'ep' + season, name: seasonNames[season-1] + '样本集', number: 1});
  let releaseTwo;
  const slow = new Promise(resolve => { releaseTwo = resolve; });
  let requestedTwo;
  const twoStarted = new Promise(resolve => { requestedTwo = resolve; });
  let oneCount = 0, laterTwo = null;
  const errors=[],writes=[];page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname.startsWith('/api/music/sessions/')) return route.fulfill({json:{}});
    if (route.request().method() !== 'GET') {writes.push(u.pathname);return route.abort();}
    if (u.pathname === fixture) return route.fulfill({contentType:'text/html', body:html});
    if (u.pathname === '/api/cinema') return route.fulfill({json:{
      connected:true, continue:[], shelves:[{id:'fixture',name:'合成片库'}],
    }});
    if (u.pathname === '/api/cinema/library/fixture') return route.fulfill({json:{
      total:2, items:[{id:'show', type:'Series', name:'合成剧集'},{id:'film',type:'Movie',name:'合成影片'}],
    }});
    if (u.pathname === '/api/cinema/item/show') return route.fulfill({json:{
      id:'show', type:'Series', name:'合成剧集', season_id:'s1', episodes:[ep(1)],
      seasons:seasonNames.map((name, i) => ({id:'s'+(i+1), name})),
    }});
    if (u.pathname === '/api/cinema/item/film') return route.fulfill({json:{
      id:'film', type:'Movie', name:'合成影片',
      versions:[{id:'default',label:'标准版',selected:true},{id:'alternate',label:'另一个版本'}],
    }});
    const match = u.pathname.match(/^\/api\/cinema\/episodes\/show\/s([123])$/);
    if (match) {
      const n = +match[1];
      if (n === 2) { requestedTwo(); await slow; if(laterTwo){laterTwo.mark();await laterTwo.held;} }
      if (n === 1 && ++oneCount === 1) return route.fulfill({status:503,json:{error:'fixture_unavailable',detail:'合成暂时失败'}});
      return route.fulfill({json:{episodes:[ep(n)]}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && /\.(js|css)$/.test(u.pathname)) {
      if(live)return route.continue();
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  const tab = n => page.getByRole('tab', {name:seasonNames[n-1],exact:true});
  const episode = n => page.locator('.sp-cin-ep').getByText(ep(n).name, {exact:true});
  await page.goto(base+fixture);
  await page.getByRole('tab',{name:'合成片库',exact:true}).click();
  await page.locator('.sp-cin-grid').getByText('合成剧集',{exact:true}).click();
  await episode(1).waitFor();
  await tab(2).click();
  await twoStarted;
  await tab(3).press('Enter');
  await episode(3).waitFor();
  assert.ok(await tab(3).evaluate(e=>e===document.activeElement),'season result keeps focus on the chosen tab');
  const late = page.waitForResponse(r => r.url().endsWith('/episodes/show/s2'));
  releaseTwo();
  await late;
  await page.waitForTimeout(180);
  assert.equal(await tab(3).getAttribute('aria-selected'),'true');
  assert.equal(await episode(2).count(),0,'第三季标签下不能显示较晚返回的第二季剧集');
  assert.equal(await episode(3).count(),1);
  const failure = page.waitForResponse(r => r.url().endsWith('/episodes/show/s1') && r.status() === 503);
  await tab(1).click();
  await failure;
  await page.getByText('这一季读不到：',{exact:false}).waitFor();
  assert.equal(await tab(3).getAttribute('aria-selected'),'true','失败时保留上次成功的标签与剧集');
  await tab(1).click();
  await episode(1).waitFor();
  assert.equal(await tab(1).getAttribute('aria-selected'),'true');
  assert.equal(oneCount,2,'失败后可以重试同一季');
  assert.ok(await tab(1).evaluate(e=>e===document.activeElement));
  let mark,open;
  laterTwo={mark:null,held:new Promise(r=>open=r)};
  const seen=new Promise(r=>mark=r);
  laterTwo.mark=mark;
  await tab(2).press('Enter');await seen;
  const outside=page.getByRole('button',{name:'其他控件'});
  await outside.focus();open();
  await episode(2).waitFor();
  assert.ok(await outside.evaluate(e=>e===document.activeElement),'a late result may not reclaim focus from elsewhere');
  await page.getByRole('button',{name:'回到默认季'}).press('Enter');
  await episode(1).waitFor();
  assert.ok(await tab(1).evaluate(e=>e===document.activeElement),'when Reset disappears, return focus to the active tab');
  await page.locator('.sp-cin-back').click();
  await page.locator('.sp-cin-grid').getByText('合成影片',{exact:true}).click();
  const versions=page.getByRole('combobox',{name:'切换片源版本'});
  await versions.focus();
  await versions.selectOption('alternate');
  assert.ok(await versions.evaluate(e=>e===document.activeElement),'choosing a version leaves focus in its dropdown');
  await page.getByRole('button',{name:'恢复默认版本'}).press('Enter');
  assert.equal(await versions.inputValue(),'default');
  assert.ok(await versions.evaluate(e=>e===document.activeElement));
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('cinema_season_race_behavior OK',width);
 }
} finally {
  await browser.close();
}
