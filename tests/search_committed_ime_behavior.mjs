import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const staticDir = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30721';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import { openCellarSearch } from '/static/space/cellar-dialog.js';
openCellarSearch();
</script>`;
const browser = await launchChromium();
try {
  const queries = [];
  const page = await browser.newPage();
  const fixtureRoute = async (route) => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (/^\/api\/(?:space\/)?cellar\/search$/.test(u.pathname)) {
      queries.push(u.searchParams.get('q'));
      return route.fulfill({ json: {items: []} });
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({ json: {} });
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const file = path.resolve(staticDir, u.pathname.slice('/static/'.length));
      if (file.startsWith(staticDir) && fs.existsSync(file)) {
        return route.fulfill({ contentType: 'text/javascript', body: fs.readFileSync(file, 'utf8') });
      }
    }
    return route.fulfill({ status: 404 });
  };
  await page.route('**/*', fixtureRoute);
  await page.goto(base);
  const input = page.getByRole('combobox', {name:'搜索底册档案'});
  await input.focus();
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Input.imeSetComposition', { text: 'syntheticwancheng', selectionStart: 17, selectionEnd: 17 });
  await page.waitForTimeout(250);
  assert.deepEqual(queries, [], '未确认的拼音不应触发远程搜索');
  const committed = page.waitForResponse((res) => new URL(res.url()).searchParams.get('q') === '完成组字合成', {timeout:4000});
  await cdp.send('Input.insertText', { text: '完成组字合成' });
  await committed;
  await page.waitForTimeout(220);
  assert.deepEqual(queries, ['完成组字合成']);

  await input.fill('syntheticdebounced');
  await input.evaluate((el) => el.select());
  await cdp.send('Input.imeSetComposition', { text: 'syntheticcomposition', selectionStart: 20, selectionEnd: 20 });
  await page.waitForTimeout(240);
  assert.deepEqual(queries, ['完成组字合成'], '开始组字时也要取消还没发出的旧防抖请求');
  const fresh = await browser.newPage();
  await fresh.route('**/*', fixtureRoute);
  const tab = name => fresh.getByRole('tab',{name,exact:true});
  const focused = control => control.evaluate(el => document.activeElement === el);
  await fresh.goto(base);
  await tab('全部').focus();
  await fresh.keyboard.press('Enter');
  assert.equal(await focused(tab('全部')), true, 'Enter activating a tab keeps its focus');
  await fresh.keyboard.press('ArrowRight');
  assert.equal(await focused(tab('事项脉络')), true, 'new category follows 全部 in keyboard order');
  await fresh.keyboard.press('ArrowRight');
  assert.equal(await focused(tab('对话')), true);
  assert.equal(await tab('对话').getAttribute('aria-selected'), 'true');
  await fresh.keyboard.press('End');
  assert.equal(await focused(tab('静音记录')), true);
  await fresh.keyboard.press('Home');
  assert.equal(await focused(tab('全部')), true);
  await fresh.keyboard.press('ArrowDown');
  assert.equal(await focused(fresh.getByRole('combobox',{name:'搜索底册档案'})), true);
  console.log('search_committed_ime_behavior OK');
} finally {
  await browser.close();
}
