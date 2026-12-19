import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30744';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createAtelierView} from '/static/space/atelier-view.js';
const view = createAtelierView({onPresenceChange: p => window.ownership = p});
document.body.append(view.root);
view.reveal();
</script>`;
const titles = new Map([[1, '甲作品'], [2, '乙作品']]);
let jobState;
const work = id => ({work:{id,title:titles.get(id)},today:0,
  versions:[{id,change:`${id}版`,images:[],refs:[],created_at:new Date().toISOString(),job:id===2 && jobState ? {state:jobState} : null,segments:{subject:`${id}原稿`}}]});
const patches = [];
const errors = [];
const browser = await launchChromium();
try {
  const page = await browser.newPage({reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (url.pathname === '/api/atelier/works') return route.fulfill({json:{works:[...titles].map(([id,title]) => ({id,title}))}});
    const match = url.pathname.match(/^\/api\/atelier\/works\/(\d+)$/);
    if (match) {
      const id = Number(match[1]);
      if (req.method() !== 'PATCH') return route.fulfill({json:work(id)});
      const {title} = req.postDataJSON();
      let finish;
      const pending = new Promise(resolve => { finish = resolve; });
      patches.push({id,title,finish});
      if (!await pending) return route.fulfill({status:503,json:{detail:'上一笔更名失败'}});
      titles.set(id,title);
      return route.fulfill({json:work(id)});
    }
    if (url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (url.pathname.startsWith('/static/')) {
      const f = path.resolve(root,url.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  const waitPatch = async index => {
    for (let i = 0; i < 100 && !patches[index]; ++i) await new Promise(resolve => setTimeout(resolve,25));
    assert.ok(patches[index], `缺第 ${index+1} 笔改名请求`);
    return patches[index];
  };
  const settle = async (patch, ok = true) => {
    const got = page.waitForResponse(r=>r.request().method()==='PATCH' && r.request().postDataJSON().title===patch.title);
    patch.finish(ok);
    await (await got).finished();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  };
  await page.goto(base);
  const open = title => page.locator('.atl-tile').filter({hasText:title}).click();
  const titleField = page.getByRole('textbox',{name:'作品名',exact:true});
  const rename = async name => { await titleField.fill(name); await titleField.press('Enter'); };
  await open('甲作品');
  await rename('甲的新名');
  const old = await waitPatch(0);
  await page.getByRole('button',{name:'返回作品列表',exact:true}).click();
  await open('乙作品');
  await settle(old);
  assert.equal(await page.evaluate(() => window.ownership.focusCard.id), '2:2', '在乙作品时不能收到甲的标题和作品版本身份');
  assert.equal(await titleField.inputValue(), '乙作品');
  await rename('乙第一个名');
  const first = await waitPatch(1);
  assert.equal(first.id,2,'下一次保存也必须指向乙作品');
  await rename('乙最新名');
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(patches.length,2,'同一作品的写入必须按发起顺序送到服务端');
  await settle(first, false);
  const second = await waitPatch(2);
  assert.equal(second.title,'乙最新名');
  assert.equal(await page.getByText('上一笔更名失败',{exact:true}).count(),0,'已有更新意图时不显示过期失败');
  await settle(second);
  assert.equal(await titleField.inputValue(),'乙最新名');
  assert.equal(titles.get(2),'乙最新名');
  assert.equal(await page.evaluate(() => window.ownership.focusCard.id), '2:2');
  // 没改渲染内容的轮询不动版本栏 DOM；真的变动，也不抢键盘焦点。
  const railButton = page.locator('.atl-rail-btn[aria-current="true"]');
  await railButton.focus();
  await page.evaluate(() => { window.versionButton = document.activeElement; });
  const refresh = async () => {
    const response = page.waitForResponse(r => r.request().method()==='GET' && r.url().endsWith('/works/2'));
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection:'atelier',work_id:2}})));
    await (await response).finished();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  };
  await refresh();
  assert.equal(await page.evaluate(() => window.versionButton === document.activeElement && window.versionButton.isConnected),true);
  jobState = 'queued';
  await refresh();
  assert.equal(await page.locator('.atl-rail-thumb').getAttribute('data-state'),'queued');
  assert.equal(await railButton.evaluate(el=>el===document.activeElement),true);
  jobState = undefined;

  const longName = '一段很长但真实存在的合成画桌作品标题'.repeat(3);
  await rename(longName);
  const longSave = await waitPatch(3);
  await settle(longSave);
  await page.waitForFunction(() => getComputedStyle(document.querySelector('.atl-work-title')).textOverflow==='ellipsis');
  for (const width of [1440, 390]) {
    await page.setViewportSize({width,height:860});
    const box = await titleField.boundingBox();
    if (width === 390) assert.ok((await page.getByRole('button',{name:'返回作品列表'}).boundingBox()).height >= 43.5, '手机返回触区至少 44 CSS px');
    assert.ok(box.x >= 0 && box.x+box.width <= width+1, '标题不挤出视口');
    await titleField.focus();
    assert.equal(await titleField.inputValue(),longName);
    assert.equal(await titleField.evaluate(el=>getComputedStyle(el).textOverflow),'clip','编辑时能滚动到长标题尾部');
    await titleField.blur();
    const blurred = await titleField.boundingBox();
    assert.ok(Math.abs(blurred.height-box.height) < .5 && Math.abs(blurred.y-box.y) < .5,'聚焦不让版本栏垂直跳动');
  }
  assert.deepEqual(errors,[]);
  console.log('atelier_title_scope_behavior OK');
} finally {
  await browser.close();
}
