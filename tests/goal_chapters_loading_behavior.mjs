import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:30861';
const root = new URL('../hakoniwa/static/', import.meta.url);
const browser = await launchChromium();
try {
  for (const width of [390, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 844 } });
    page.setDefaultTimeout(3000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    let replyInitial, replySecondary, replyNext;
    const initial = new Promise(resolve => { replyInitial = resolve; });
    const secondary = new Promise(resolve => { replySecondary = resolve; });
    const next = new Promise(resolve => { replyNext = resolve; });
    let reads = 0;
    const writes = [];
    const item = { id: 90, goal_id: 7, on_date: '2026-12-05', note: '这条旧记录现在读到了' };
    await page.route('**/*', async route => {
      const req = route.request();
      const u = new URL(req.url());
      if (u.origin !== base) return route.abort();
      if (u.pathname === '/synthetic-goal-load') return route.fulfill({ contentType: 'text/html', body: `<!doctype html><meta charset="utf-8"><script type="module">
        import {createGoalsChaptersSection} from '/static/space/goals-chapters.js';
        const section=createGoalsChaptersSection();
        document.body.append(section.root);
        void section.refresh();
      </script>` });
      if (u.pathname === '/api/c/goals') return route.fulfill({json:{items:[{id:7,title:'合成目标',area:'学习',status:'进行中'}]}});
      if (u.pathname === '/api/c/goal_logs' && req.method() === 'GET') {
        reads += 1;
        if (reads === 1) {
          await initial;
          return route.fulfill({ status: 503, json: { error: 'fixture_history_unavailable' } });
        }
        await next;
        return route.fulfill({ json: { items:[item] } });
      }
      if (u.pathname === '/api/c/goal_logs' && req.method() === 'POST') {
        const data = req.postDataJSON();
        writes.push(data.note);
        return route.fulfill({json:{item:{id:91,...data}}});
      }
      if (u.pathname === '/api/c/life_events' || u.pathname === '/api/c/excerpts') {
        await secondary;
        return route.fulfill({json:{items:[]}});
      }
      if (u.pathname.startsWith('/api/')) return route.fulfill({json:{items:[]}});
      if (u.pathname.startsWith('/static/')) {
        if (live) return route.continue();
        const f = new URL(u.pathname.slice('/static/'.length), root);
        if (f.href.startsWith(root.href)&&fs.existsSync(f)&&fs.statSync(f).isFile()) {
          return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
        }
      }
      return route.abort();
    });
    await page.goto(base + '/synthetic-goal-load');
    const target = page.getByRole('button', { name: /合成目标/ });
    await target.click();
    const dlg = page.getByRole('dialog');
    const draft = dlg.getByRole('textbox', { name: '记录目标进展' });
    await draft.fill('读取期间写的第一笔');
    assert.equal(await dlg.getByText('这个目标还没有历史章节记录。').count(), 0);
    await dlg.getByText('正在读取历史章节…').waitFor();
    replyInitial();
    const retry = dlg.getByRole('button',{name:'重试读取章节'});
    await retry.waitFor();
    assert.equal(await draft.inputValue(), '读取期间写的第一笔');
    replySecondary();
    await retry.press('Enter');
    await dlg.getByRole('button',{name:'记一笔',exact:true}).click();
    await dlg.getByText('读取期间写的第一笔').waitFor();
    await draft.fill('第二笔新草稿');
    replyNext();
    await dlg.getByText(item.note).waitFor();
    assert.equal(await dlg.getByText('读取期间写的第一笔').count(), 1);
    assert.equal(await draft.inputValue(), '第二笔新草稿');
    assert.deepEqual(writes, ['读取期间写的第一笔']);
    assert.deepEqual(errors, []);
    console.log(width, 'primary goals opened before deferred reads; failed history retried, confirmed note and next draft kept');
    await page.close();
  }
} finally { await browser.close(); }
