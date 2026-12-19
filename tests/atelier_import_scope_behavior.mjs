import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30742';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createAtelierView} from '/static/space/atelier-view.js';
const view = createAtelierView();
document.body.append(view.root);
view.reveal();
</script>`;
const browser = await launchChromium();
try {
  const width=process.argv.includes('--mobile')?390:1280;
  const page = await browser.newPage({viewport:{width,height:850}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(5000);
  const waits = new Map();
  const delay = id => {
    let release, observed;
    const pending = new Promise(resolve => { release = resolve; });
    const started = new Promise(resolve => { observed = resolve; });
    waits.set(id, {pending, observed});
    return {release, started};
  };
  const titles = {1:'慢作品',2:'快作品',3:'失败作品'};
  const importing=delay('import');
  let requests=0;
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/atelier/import') {
      requests++;
      assert.equal(route.request().method(),'POST');
      if(requests===1) { const wait=waits.get('import'); wait.observed(); await wait.pending; }
      return route.fulfill({json:{work:{id:4,title:'导入稿'},today:0,
        versions:[{id:41,change:'导入稿',images:[],refs:[],segments:{subject:'导入稿'}}]}});
    }
    if (u.pathname === '/api/atelier/works') return route.fulfill({json:{
      works:Object.entries(titles).map(([id,title])=>({id:Number(id),title})),
    }});
    const match = u.pathname.match(/^\/api\/atelier\/works\/(\d+)$/);
    if (match) {
      const id = Number(match[1]);
      const wait = waits.get(id);
      if (wait) { waits.delete(id); wait.observed(); await wait.pending; }
      if (id === 3) return route.fulfill({status:503,json:{detail:'旧失败'}});
      return route.fulfill({json:{work:{id,title:titles[id]},today:0,
        versions:[{id,change:titles[id],images:[],refs:[],segments:{subject:titles[id]}}]}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const tile = title => page.locator('.atl-tile').filter({hasText:title});
  const subject = page.getByRole('textbox',{name:'主体',exact:true});
  const check = async title => {
    await subject.waitFor();
    assert.equal(await subject.inputValue(), title, '当前作品不能被迟到的响应覆盖');
  };
  const back = () => page.getByRole('button',{name:'返回作品列表',exact:true}).click();
  const file={name:'synthetic.png',mimeType:'image/png',buffer:Buffer.from('synthetic fixture')};
  const input=page.locator('input[type=file]').first();
  await input.setInputFiles(file);
  await importing.started;
  await tile('快作品').click();
  await check('快作品');
  await subject.fill('不要丢失的新草稿');
  const response=page.waitForResponse(r=>r.url().endsWith('/api/atelier/import'));
  importing.release();
  await response;
  await page.getByText(/底图开了新作品/).waitFor();
  assert.equal(await subject.inputValue(),'不要丢失的新草稿','a late import must not open over a newer draft');
  assert.match(page.url(),/work=2/);
  await page.getByRole('button',{name:'打开导入作品'}).waitFor();
  await back();
  await input.setInputFiles(file);
  await page.waitForURL(/work=4/);
  await check('导入稿');
  assert.equal(requests,2);
  assert.match(page.url(),/work=4/);
  assert.deepEqual(errors,[]);
  console.log('ATELIER_IMPORT_OWNERSHIP_OK',width);
} finally { await browser.close(); }
