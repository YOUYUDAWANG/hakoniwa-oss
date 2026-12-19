import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30740';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createAtelierView} from '/static/space/atelier-view.js';
const view = createAtelierView();
document.body.append(view.root);
view.reveal();
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  let finishUpload, startUpload;
  const waitForUpload = new Promise(resolve => { startUpload = resolve; });
  const delayed = new Promise(resolve => { finishUpload = resolve; });
  let startFile, finishFile, seenFiles = 0;
  const fileStarted = new Promise(resolve => { startFile = resolve; });
  const fileDelayed = new Promise(resolve => { finishFile = resolve; });
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/atelier/works') return route.fulfill({json:{works:[{id:1,title:'合成作品'}]}});
    if (u.pathname === '/api/atelier/works/1') return route.fulfill({json:{
      work:{id:1,title:'合成作品'},today:0,
      versions:[{id:1,change:'甲版',images:[],refs:[]},{id:2,change:'乙版',images:[],refs:[]}],
    }});
    if (u.pathname === '/api/atelier/images' && route.request().method() === 'POST') {
      if (route.request().headers()['content-type']?.startsWith('image/')) {
        if (++seenFiles === 1) { startFile(); await fileDelayed; }
        return route.fulfill({json:{id:14,thumb_url:'/synthetic-file.png'}});
      }
      if (route.request().postDataJSON().url.endsWith('/old.png')) { startUpload(); await delayed; }
      return route.fulfill({json:{id:13,thumb_url:'/synthetic-thumbnail.png'}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.locator('.atl-tile').filter({hasText:'合成作品'}).click();
  const ref = page.getByRole('textbox',{name:/参考图地址/});
  const add = page.getByRole('button',{name:'加上',exact:true});
  await ref.fill('https://fixture.invalid/old.png');
  await add.click();
  await waitForUpload;
  await page.getByRole('button',{name:/甲版/}).click();
  await ref.fill('https://fixture.invalid/new.png');
  const oldDone = page.waitForResponse(r=>new URL(r.url()).pathname==='/api/atelier/images');
  finishUpload();
  await oldDone;
  await page.waitForTimeout(100);
  assert.equal(await page.getByRole('button',{name:'去掉这张',exact:true}).count(),0,'旧版参考图不能附到新版本');
  assert.equal(await ref.inputValue(),'https://fixture.invalid/new.png','旧请求不能清掉新的输入');
  await add.click();
  await page.getByRole('button',{name:'去掉这张',exact:true}).waitFor();
  assert.equal(await ref.inputValue(),'');
  await page.locator('input[type=file][multiple]').setInputFiles([
    {name:'one.png',mimeType:'image/png',buffer:Buffer.from('synthetic one')},
    {name:'two.png',mimeType:'image/png',buffer:Buffer.from('synthetic two')},
  ]);
  await fileStarted;
  await page.getByRole('button',{name:/乙版/}).click();
  const oldFileDone = page.waitForResponse(r=>new URL(r.url()).pathname==='/api/atelier/images');
  finishFile();
  await oldFileDone;
  await page.waitForTimeout(100);
  assert.equal(seenFiles,1,'do not send the next file of an abandoned batch');
  assert.equal(await page.getByRole('button',{name:'去掉这张',exact:true}).count(),0,'late files must not attach to the next version');
  console.log('atelier_reference_scope_behavior OK');
} finally {
  await browser.close();
}
