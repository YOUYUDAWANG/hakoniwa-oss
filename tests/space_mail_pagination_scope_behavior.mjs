import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30743';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createMailView} from '/static/space/mail-view.js';
const view = createMailView();
document.body.append(view.root);
view.reveal();
</script>`;
const email = 'b@fixture.invalid';
const accounts = [{email:'a@fixture.invalid',badge_label:'合成甲邮箱'},{email,badge_label:'合成乙邮箱'}];
const thread = (thread_key,subject,acct) => ({thread_key,subject,account:acct,date:'2026-12-05T00:00:00Z',unread:true});
const deferred = () => {
  let start, finish;
  const started = new Promise(resolve=>{start=resolve;});
  const pending = new Promise(resolve=>{finish=resolve;});
  return {start,finish,started,pending};
};
const a = deferred(), b = deferred(), staleError = deferred();
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5500);
  let bPage = 0;
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (url.pathname === '/api/mailbox/threads') {
      const account = url.searchParams.get('account');
      const isB = account === email;
      const offset = Number(url.searchParams.get('offset'));
      if (offset) {
        const d = !isB ? a : (++bPage === 1 ? b : staleError);
        d.start();
        await d.pending;
        if (d === staleError) return route.fulfill({status:503, json:{detail:'旧页合成失败'}});
        return route.fulfill({json:{
          has_more:true,
          threads:isB ? [thread('bp','乙邮箱第二页',email),thread('bp','乙邮箱第二页',email)] : [thread('ap','甲邮箱迟到第二页',accounts[0].email)],
        }});
      }
      return route.fulfill({json:{
        accounts, account, view:isB ? 'account' : 'aggregate', has_more:true,
        threads:[isB ? thread('b','乙邮箱第一页',email) : thread('a','甲邮箱第一页',accounts[0].email)],
      }});
    }
    if (url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (url.pathname.startsWith('/static/') && url.pathname.endsWith('.js')) {
      const file = path.resolve(root,url.pathname.slice('/static/'.length));
      if (file.startsWith(root) && fs.existsSync(file)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(file,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const more = () => page.getByRole('button',{name:'再看一批',exact:true});
  await more().focus();
  await page.keyboard.press('Enter');
  await a.started;
  const loading=page.getByRole('button',{name:'正在加载…',exact:true});
  assert.equal(await loading.evaluate(n=>document.activeElement===n),true,'loading should not drop the keyboard off the pagination control');
  await page.getByRole('button',{name:'合成乙邮箱',exact:true}).click();
  await page.getByText('乙邮箱第一页',{exact:true}).waitFor();
  await more().focus();
  await page.keyboard.press('Enter');
  await b.started;
  const oldResult = page.waitForResponse(r => r.url().includes('account=all') && r.url().includes('offset='));
  a.finish();
  await oldResult;
  await page.waitForTimeout(130);
  assert.equal(await page.getByText('甲邮箱迟到第二页',{exact:true}).count(),0,'切换账号后旧页不能混进新账号列表');
  assert.equal(await page.getByRole('button',{name:'正在加载…',exact:true}).isDisabled(),true,'旧页收尾不能清除新账号的加载状态');
  b.finish();
  await page.getByText('乙邮箱第二页',{exact:true}).waitFor();
  assert.equal(await page.getByText('乙邮箱第二页',{exact:true}).count(),1,'a repeated row within one page is only shown once');
  assert.equal(await more().evaluate(n=>document.activeElement===n),true,'new page should keep keyboard at the same control');
  await more().click();
  await staleError.started;
  await page.getByRole('button',{name:/全部邮箱/}).first().click();
  await page.getByText('甲邮箱第一页',{exact:true}).waitFor();
  const oldFailure = page.waitForResponse(r => r.status() === 503);
  staleError.finish();
  await oldFailure;
  await page.waitForTimeout(130);
  assert.equal(await page.getByText('旧页合成失败',{exact:true}).count(),0,'上一视图的加载失败不应弹到当前账号');
  assert.equal(await more().isEnabled(),true);
  console.log('space_mail_pagination_scope_behavior OK');
} finally {
  await browser.close();
}
