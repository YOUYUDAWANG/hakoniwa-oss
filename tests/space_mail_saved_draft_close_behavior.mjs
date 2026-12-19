import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30744';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {buildComposerForm} from '/static/space/mail-compose.js';
const form = buildComposerForm({
  outbox_id:73, subject:'纯合成草稿', body:'较早已存内容', to:'draft@fixture.invalid',
  onSend: async () => { throw new Error('fixture must never send'); },
  onCancel: () => form.remove(),
});
document.body.append(form);
</script>`;
const browser = await launchChromium();
try {
  let fail = false;
  let hold = false, requestStarted, releaseRequest;
  let attempts = [];
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/mailbox/drafts' && route.request().method() === 'POST') {
      attempts.push(route.request().postDataJSON());
      if (hold) { requestStarted(); await new Promise(r=>{releaseRequest=r;}); }
      return route.fulfill(fail ? {status:503,json:{detail:'草稿暂不可存'}} : {json:{id:73}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const file = path.resolve(root,u.pathname.slice('/static/'.length));
      if (file.startsWith(root) && fs.existsSync(file)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(file,'utf8')});
    }
    return route.fulfill({status:404});
  });
  const close = page.getByRole('button',{name:'关闭',exact:true});
  const form = page.locator('.sp-mail-compose'), body = form.locator('textarea');
  await page.goto(base);
  await body.fill('快速关闭前的新正文');
  await close.click();
  await form.waitFor({state:'hidden'});
  assert.equal(attempts.at(-1)?.body,'快速关闭前的新正文','关闭不能取消最后一笔草稿更新');
  assert.equal(attempts.at(-1)?.outbox_id,73,'保存更新原有草稿');

  fail = true;
  await page.reload();
  await body.fill('保存失败也得留在编辑器');
  await close.click();
  await page.getByText('草稿没存上，内容仍在编辑器里',{exact:true}).waitFor();
  assert.equal(await form.isVisible(),true);
  assert.equal(await body.inputValue(),'保存失败也得留在编辑器');

  fail = false;
  hold = true;
  const started = new Promise(r=>{requestStarted=r;});
  await body.fill('等待保存中的正文');
  await close.click();
  await started;
  await body.fill('保存期间继续编辑的新正文');
  hold = false;
  releaseRequest();
  await page.getByText('保存时又有新改动，继续编辑即可',{exact:true}).waitFor();
  assert.equal(await body.inputValue(),'保存期间继续编辑的新正文');
  await close.click();
  await form.waitFor({state:'hidden'});
  assert.equal(attempts.at(-1)?.body,'保存期间继续编辑的新正文');
  await page.reload();
  await body.fill('');
  await page.getByRole('textbox',{name:'收件',exact:true}).fill('');
  await page.getByRole('textbox',{name:'主题',exact:true}).fill('');
  const beforeEmpty = attempts.length;
  await close.click();
  const keep = page.getByRole('alertdialog').filter({hasText:'关闭并保留上次保存的草稿？'});
  await keep.getByRole('button',{name:'关闭',exact:true}).click();
  await form.waitFor({state:'hidden'});
  assert.equal(attempts.length,beforeEmpty,'空白关闭不会覆盖已有服务器草稿');
  console.log('space_mail_saved_draft_close_behavior OK');
} finally {
  await browser.close();
}
