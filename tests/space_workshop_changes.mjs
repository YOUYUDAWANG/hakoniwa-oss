// 工坊只读改动面板（workshop-changes.js）真实浏览器回归测试：
// 覆盖轮次上限与 running 态、固定旧轮不覆盖、并发/换会话/hide 竞态、响应校验、重试、文件折叠与选区引用。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const STATIC = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const SRC = fs.readFileSync(path.join(STATIC, 'space/workshop-changes.js'), 'utf8');
assert.doesNotMatch(SRC, /innerHTML|localStorage|sessionStorage|indexedDB/);

const diffFilesA2 = [
  {
    path: 'src/app.js',
    status: 'modified',
    additions: 2,
    deletions: 1,
    patch: '--- a/src/app.js\n+++ b/src/app.js\n@@ -1,3 +1,4 @@\n const a = 1;\n-const b = 2;\n+const b = 3;\n+const c = 4;',
  },
  {
    path: 'src/extra.js',
    status: 'added',
    additions: 1,
    deletions: 0,
    patch: '@@ -0,0 +1,2 @@\n+export const ok = true;\n',
  },
];

const browser = await launchChromium();
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));

  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== 'https://changes.test') return route.abort();
    if (url.pathname === '/') {
      return route.fulfill({
        contentType: 'text/html; charset=utf-8',
        body: '<!doctype html><meta charset="utf-8"><body style="background:#171513;color:#f5f2eb"><main></main></body>',
      });
    }
    if (url.pathname.startsWith('/static/')) {
      const target = path.join(STATIC, url.pathname.slice('/static/'.length));
      if (target.startsWith(STATIC) && fs.existsSync(target)) {
        return route.fulfill({ path: target });
      }
    }
    return route.abort();
  });

  await page.goto('https://changes.test/');
  await page.evaluate(async () => {
    const { createWorkshopChanges } = await import('/static/space/workshop-changes.js');
    window.__quotes = [];
    window.__closes = 0;
    window.__apiCalls = [];
    window.__routes = new Map();
    const api = async (url) => {
      window.__apiCalls.push(url);
      const fn = window.__routes.get(url);
      if (!fn) throw new Error(`未配置夹具: ${url}`);
      return await fn(url);
    };
    window.__panel = createWorkshopChanges({
      api,
      onQuote: (payload) => window.__quotes.push(payload),
      onClose: () => { window.__closes += 1; },
    });
    document.querySelector('main').append(window.__panel.root);
  });

  // 1) 初始状态、根元素类与内部类名规范
  const initInfo = await page.evaluate(() => {
    const r = window.__panel.root;
    const classes = [...r.querySelectorAll('[class]')].flatMap((n) => [...n.classList]);
    return {
      tag: r.tagName,
      hasRootClass: r.classList.contains('sp-workshop-changes'),
      hidden: r.hidden,
      badClasses: classes.filter((c) => !c.startsWith('swc-')),
    };
  });
  assert.equal(initInfo.tag, 'ASIDE');
  assert.equal(initInfo.hasRootClass, true);
  assert.equal(initInfo.hidden, true);
  assert.deepEqual(initInfo.badClasses, []);

  // 2) running 态（run_count=3）默认选第 2 轮，不编造第 3 轮；统计、逐行类名、文件折叠
  await page.evaluate(async (files) => {
    window.__routes.set('/api/t3/threads/th-1?env=env-1&include_diff=0&max_messages=1', () => ({
      meta: { environment_id: 'env-1', thread_id: 'th-1', run_count: 3, status: 'running', latest_run_id: 'run-3' },
    }));
    window.__routes.set('/api/t3/threads/th-1/diff?env=env-1&from_turn=1&to_turn=2', () => ({
      environment_id: 'env-1', thread_id: 'th-1', from_turn: 1, to_turn: 2, diff_files: files,
    }));
    await window.__panel.show({ envId: 'env-1', threadId: 'th-1', title: '修工坊' });
  }, diffFilesA2);

  assert.equal(await page.locator('.sp-workshop-changes').isVisible(), true);
  assert.match(await page.locator('.swc-turn-label').innerText(), /第 2 \/ 2 轮.*进行中/);
  assert.equal(await page.locator('.swc-turn-next').isDisabled(), true);
  assert.equal(await page.locator('.swc-stats').innerText(), '2 文件+3-1');

  const lineSummary = await page.evaluate(() => {
    const pre = document.querySelector('.swc-file[data-path="src/app.js"] .swc-patch');
    return {
      adds: [...pre.querySelectorAll('.swc-add')].map((n) => n.textContent),
      dels: [...pre.querySelectorAll('.swc-del')].map((n) => n.textContent),
      hunks: [...pre.querySelectorAll('.swc-hunk')].map((n) => n.textContent),
    };
  });
  assert.deepEqual(lineSummary.adds, ['+const b = 3;', '+const c = 4;']);
  assert.deepEqual(lineSummary.dels, ['-const b = 2;']);
  assert.deepEqual(lineSummary.hunks, ['@@ -1,3 +1,4 @@']);

  await page.locator('.swc-file[data-path="src/extra.js"] .swc-file-toggle').click();
  assert.equal(await page.locator('.swc-file[data-path="src/extra.js"] .swc-patch').isVisible(), false);
  await page.locator('.swc-file[data-path="src/extra.js"] .swc-file-toggle').click();
  assert.equal(await page.locator('.swc-file[data-path="src/extra.js"] .swc-patch').isVisible(), true);

  // 3) 切换第 1 轮后，即使服务端新完成第 3 轮并再次 show，也固定住第 1 轮不自动覆盖
  await page.evaluate(async () => {
    window.__routes.set('/api/t3/threads/th-1/diff?env=env-1&from_turn=0&to_turn=1', () => ({
      environment_id: 'env-1',
      thread_id: 'th-1',
      from_turn: 0,
      to_turn: 1,
      diff_files: [{ path: 'src/old.js', status: 'modified', additions: 1, deletions: 0, patch: '@@ -1 +1 @@\n+const old = 1;' }],
    }));
  });
  await page.locator('.swc-turn-prev').click();
  await page.locator('.swc-file[data-path="src/old.js"]').waitFor();
  assert.match(await page.locator('.swc-turn-label').innerText(), /^第 1 \/ 2 轮/);

  await page.evaluate(async () => {
    window.__routes.set('/api/t3/threads/th-1?env=env-1&include_diff=0&max_messages=1', () => ({
      meta: { environment_id: 'env-1', thread_id: 'th-1', run_count: 3, status: 'completed', latest_run_id: 'run-3' },
    }));
    window.__routes.set('/api/t3/threads/th-1/diff?env=env-1&from_turn=2&to_turn=3', () => ({
      environment_id: 'env-1',
      thread_id: 'th-1',
      from_turn: 2,
      to_turn: 3,
      diff_files: [{ path: 'src/new.js', status: 'added', additions: 5, deletions: 0, patch: '+new' }],
    }));
    await window.__panel.show({ envId: 'env-1', threadId: 'th-1' });
  });
  assert.match(await page.locator('.swc-turn-label').innerText(), /^第 1 \/ 3 轮$/);
  assert.equal(await page.locator('.swc-file[data-path="src/old.js"]').isVisible(), true);
  assert.equal(await page.locator('.swc-turn-latest').innerText(), '最新第 3 轮');

  // 显式点「最新第 3 轮」才切过去
  await page.locator('.swc-turn-latest').click();
  await page.locator('.swc-file[data-path="src/new.js"]').waitFor();
  assert.match(await page.locator('.swc-turn-label').innerText(), /^第 3 \/ 3 轮$/);

  // 4) 选区引用：无选区只传路径、单文件真实选区、跨文件不泄漏、超 600 字截断、⌘K/Ctrl+K
  await page.evaluate(async (files) => {
    window.__quotes.length = 0;
    const longLine = '+' + 'x'.repeat(750);
    const bigFiles = [
      ...files,
      { path: 'src/long.js', status: 'modified', additions: 1, deletions: 0, patch: `@@ -1 +1 @@\n${longLine}` },
    ];
    window.__routes.set('/api/t3/threads/th-1/diff?env=env-1&from_turn=1&to_turn=2', () => ({
      environment_id: 'env-1', thread_id: 'th-1', from_turn: 1, to_turn: 2, diff_files: bigFiles,
    }));
  }, diffFilesA2);
  await page.locator('.swc-turn-prev').click();
  await page.locator('.swc-file[data-path="src/long.js"]').waitFor();

  // 无选区点「问小夏」
  await page.locator('.swc-file[data-path="src/app.js"] .swc-quote-btn').click();
  assert.deepEqual(await page.evaluate(() => window.__quotes.at(-1)), {
    envId: 'env-1', threadId: 'th-1', turn: 2, path: 'src/app.js', text: '',
  });

  // 在 src/app.js 中选中文字：点 src/extra.js 的「问小夏」只传路径；点 src/app.js 才带选区
  await page.evaluate(() => {
    const line = document.querySelector('.swc-file[data-path="src/app.js"] .swc-add');
    const r = document.createRange();
    r.selectNodeContents(line);
    const s = window.getSelection();
    s.removeAllRanges();
    s.addRange(r);
  });
  await page.locator('.swc-file[data-path="src/extra.js"] .swc-quote-btn').click();
  assert.deepEqual(await page.evaluate(() => window.__quotes.at(-1)), {
    envId: 'env-1', threadId: 'th-1', turn: 2, path: 'src/extra.js', text: '',
  });
  await page.locator('.swc-file[data-path="src/app.js"] .swc-quote-btn').click();
  assert.deepEqual(await page.evaluate(() => window.__quotes.at(-1)), {
    envId: 'env-1', threadId: 'th-1', turn: 2, path: 'src/app.js', text: '+const b = 3;',
  });

  // 跨文件选区按 Ctrl+K 不触发；清空选区按 Ctrl+K 不触发；超 600 字选区按 Ctrl+K 截断为 600 字
  const beforeCount = await page.evaluate(() => window.__quotes.length);
  await page.evaluate(() => {
    const a = document.querySelector('.swc-file[data-path="src/app.js"] .swc-patch');
    const b = document.querySelector('.swc-file[data-path="src/extra.js"] .swc-patch');
    const r = document.createRange();
    r.setStart(a, 0);
    r.setEnd(b, 1);
    const s = window.getSelection();
    s.removeAllRanges();
    s.addRange(r);
  });
  await page.keyboard.press('Control+k');
  assert.equal(await page.evaluate(() => window.__quotes.length), beforeCount);

  await page.evaluate(() => window.getSelection().removeAllRanges());
  await page.keyboard.press('Control+k');
  assert.equal(await page.evaluate(() => window.__quotes.length), beforeCount);

  await page.evaluate(() => {
    const line = document.querySelector('.swc-file[data-path="src/long.js"] .swc-add');
    const r = document.createRange();
    r.selectNodeContents(line);
    const s = window.getSelection();
    s.removeAllRanges();
    s.addRange(r);
  });
  await page.keyboard.press('Control+k');
  const longQuote = await page.evaluate(() => window.__quotes.at(-1));
  assert.equal(longQuote.path, 'src/long.js');
  assert.equal(longQuote.turn, 2);
  assert.equal(longQuote.text.length, 600);

  await page.keyboard.press('Meta+k');
  assert.equal(await page.evaluate(() => window.__quotes.length), beforeCount + 2);

  // 5) running 首轮未完成（run_count=1）与 run_count=0 均不发 diff 请求，诚实空态
  await page.evaluate(async () => {
    window.__apiCalls.length = 0;
    window.__routes.set('/api/t3/threads/th-zero?env=env-1&include_diff=0&max_messages=1', () => ({
      meta: { environment_id: 'env-1', thread_id: 'th-zero', run_count: 0, status: 'idle', latest_run_id: '' },
    }));
    await window.__panel.show({ envId: 'env-1', threadId: 'th-zero', title: '无轮次' });
  });
  assert.deepEqual(await page.evaluate(() => window.__apiCalls), ['/api/t3/threads/th-zero?env=env-1&include_diff=0&max_messages=1']);
  assert.match(await page.locator('.swc-empty').innerText(), /暂无已完成轮次的改动/);

  await page.evaluate(async () => {
    window.__apiCalls.length = 0;
    window.__routes.set('/api/t3/threads/th-run1?env=env-1&include_diff=0&max_messages=1', () => ({
      meta: { environment_id: 'env-1', thread_id: 'th-run1', run_count: 1, status: 'preparing', latest_run_id: 'r1' },
    }));
    await window.__panel.show({ envId: 'env-1', threadId: 'th-run1', title: '首轮进行中' });
  });
  assert.deepEqual(await page.evaluate(() => window.__apiCalls), ['/api/t3/threads/th-run1?env=env-1&include_diff=0&max_messages=1']);
  assert.match(await page.locator('.swc-empty').innerText(), /第 1 轮进行中/);

  // 6) 响应校验与出错重试、空 diff_files
  await page.evaluate(async () => {
    window.__routes.set('/api/t3/threads/th-bad?env=env-1&include_diff=0&max_messages=1', () => ({
      meta: { environment_id: 'env-1', thread_id: 'th-bad', run_count: 1, status: 'completed', latest_run_id: 'r1' },
    }));
    window.__routes.set('/api/t3/threads/th-bad/diff?env=env-1&from_turn=0&to_turn=1', () => ({
      environment_id: 'env-1', thread_id: 'other-thread', from_turn: 0, to_turn: 1, diff_files: [],
    }));
    await window.__panel.show({ envId: 'env-1', threadId: 'th-bad', title: '异常重试' });
  });
  await page.locator('.swc-error .swc-retry').waitFor();
  await page.evaluate(() => {
    window.__routes.set('/api/t3/threads/th-bad/diff?env=env-1&from_turn=0&to_turn=1', () => ({
      environment_id: 'env-1', thread_id: 'th-bad', from_turn: 0, to_turn: 1, diff_files: [],
    }));
  });
  await page.locator('.swc-error .swc-retry').click();
  await page.locator('.swc-empty').waitFor();
  assert.match(await page.locator('.swc-empty').innerText(), /没有文件改动/);

  // 7) 并发竞态：A 慢于 B 返回不覆盖 B；切会话立即清掉旧内容；轮次慢响应不覆盖快响应；hide() 使在途请求失效
  await page.evaluate(async () => {
    const slowA = Promise.withResolvers();
    window.__slowA = slowA;
    window.__routes.set('/api/t3/threads/th-A?env=env-1&include_diff=0&max_messages=1', async () => slowA.promise);
    window.__routes.set('/api/t3/threads/th-B?env=env-1&include_diff=0&max_messages=1', () => ({
      meta: { environment_id: 'env-1', thread_id: 'th-B', run_count: 2, status: 'completed', latest_run_id: 'rb2' },
    }));
    window.__routes.set('/api/t3/threads/th-B/diff?env=env-1&from_turn=1&to_turn=2', () => ({
      environment_id: 'env-1', thread_id: 'th-B', from_turn: 1, to_turn: 2,
      diff_files: [{ path: 'b2.js', status: 'modified', additions: 1, deletions: 0, patch: '+b2' }],
    }));
    window.__pA = window.__panel.show({ envId: 'env-1', threadId: 'th-A', title: '会话A' });
  });
  // 切换前旧内容（empty）已被清成 loading
  await page.locator('.swc-loading').waitFor();
  await page.evaluate(async () => {
    await window.__panel.show({ envId: 'env-1', threadId: 'th-B', title: '会话B' });
  });
  await page.locator('.swc-file[data-path="b2.js"]').waitFor();
  await page.evaluate(async () => {
    window.__slowA.resolve({
      meta: { environment_id: 'env-1', thread_id: 'th-A', run_count: 1, status: 'completed', latest_run_id: 'ra1' },
    });
    await window.__pA;
  });
  assert.equal(await page.locator('.swc-title').innerText(), '会话B');
  assert.equal(await page.locator('.swc-file[data-path="b2.js"]').isVisible(), true);

  // 轮次竞态：点上一轮挂起，再点下一轮先返回，之后上一轮才返回不覆盖
  await page.evaluate(() => {
    window.__slowTurn1 = Promise.withResolvers();
    window.__routes.set('/api/t3/threads/th-B/diff?env=env-1&from_turn=0&to_turn=1', async () => window.__slowTurn1.promise);
  });
  await page.locator('.swc-turn-prev').click();
  await page.locator('.swc-loading').waitFor();
  await page.locator('.swc-turn-next').click();
  await page.locator('.swc-file[data-path="b2.js"]').waitFor();
  await page.evaluate(async () => {
    window.__slowTurn1.resolve({
      environment_id: 'env-1', thread_id: 'th-B', from_turn: 0, to_turn: 1,
      diff_files: [{ path: 'b1.js', status: 'modified', additions: 1, deletions: 0, patch: '+b1' }],
    });
    await new Promise((r) => setTimeout(r, 20));
  });
  assert.match(await page.locator('.swc-turn-label').innerText(), /^第 2 \/ 2 轮$/);
  assert.equal(await page.locator('.swc-file[data-path="b2.js"]').isVisible(), true);

  // hide() 清理隐藏并使在途请求失效，且不调用 onClose；关闭按钮调用 hide() + onClose()
  await page.evaluate(async () => {
    const hang = Promise.withResolvers();
    window.__hangClose = hang;
    window.__routes.set('/api/t3/threads/th-C?env=env-1&include_diff=0&max_messages=1', async () => hang.promise);
    window.__pC = window.__panel.show({ envId: 'env-1', threadId: 'th-C', title: '会话C' });
    window.__panel.hide();
    hang.resolve({
      meta: { environment_id: 'env-1', thread_id: 'th-C', run_count: 1, status: 'completed', latest_run_id: 'rc1' },
    });
    await window.__pC;
  });
  assert.equal(await page.evaluate(() => ({
    hidden: window.__panel.root.hidden,
    bodyEmpty: window.__panel.root.querySelector('.swc-body').children.length === 0,
    closes: window.__closes,
  })).then((x) => `${x.hidden}:${x.bodyEmpty}:${x.closes}`), 'true:true:0');

  await page.evaluate(async () => {
    await window.__panel.show({ envId: 'env-1', threadId: 'th-B', title: '会话B' });
  });
  await page.locator('.swc-close').click();
  assert.equal(await page.evaluate(() => window.__panel.root.hidden), true);
  assert.equal(await page.evaluate(() => window.__closes), 1);

  assert.deepEqual(errors, []);
  console.log('space_workshop_changes ok');
} finally {
  await browser.close();
}
