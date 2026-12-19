// ref：真实工坊卡、真实浏览器，所有接口仅由本地合成夹具响应，绝不派工。
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const STATIC = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
export async function checkQuestionIntent(browser) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(5000);
  const errors = [], posts = [];
  page.on('pageerror', e => errors.push(e.message));
  const row = { thread_id: 'same', title: '同题', status: 'completed', latest_run_id: 'A', environment_id: 'home' };
  const snap = { reachable: true, configured: true, environment: { id: 'home' }, threads: [row] };
  const question = (version, question, options = []) => ({
    request_id: 'req-B', request_version: version, is_approval: false, kind: 'user_input',
    prompt: '请补充', questions: [{ id: 'qB', question, option_items: options }],
  });
  let pending, release;
  await page.route('**/*', async route => {
    const req = route.request();
    const { origin, pathname, search } = new URL(req.url());
    if (origin !== 'https://cards.test') return route.abort();
    if (pathname === '/') return route.fulfill({ contentType: 'text/html; charset=utf-8', body:
      '<meta name="viewport" content="width=device-width"><link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="/static/space/space-t3.css">' +
      '<body style="background:#171513"><main class="hk-space-root"></main></body>' });
    if (pathname.startsWith('/static/')) {
      const src = path.join(STATIC, pathname.slice(8));
      if (src.startsWith(STATIC) && fs.existsSync(src)) return route.fulfill({ path: src });
    }
    if (pathname === '/api/t3/overview') return route.fulfill({ json: snap });
    if (pathname === '/api/t3/threads/same' && search === '?env=home')
      return route.fulfill({ json: { messages: [], pending_requests: pending ? [pending] : [] } });
    if (req.method() === 'POST') {
      posts.push([pathname, req.postDataJSON()]);
      return new Promise(resolve => { release = (status, error) => resolve(route.fulfill({ status, json: { error } })); });
    }
    return route.abort();
  });
  await page.goto('https://cards.test/');
  await page.evaluate(async snap => {
    const { createT3CardsSection } = await import('/static/space/t3-workspace-view.js');
    window.cards = createT3CardsSection({ compact: true });
    document.querySelector('main').append(window.cards.root);
    window.cards.setSnapshot(snap);
  }, snap);
  const flush = async (status, error) => {
    const p = page.waitForResponse(r => r.request().method() === 'POST');
    release(status, error);
    await p;
  };
  const type = page.locator('.sp-t3-thread-expand .sp-t3-steer-input');
  const answer = page.locator('.sp-t3-waiting-bar input');
  const open = page.locator('[data-thread="same"]');
  await open.click();
  await page.getByText('这条会话暂时还没有可展示的正文。').waitFor();
  const send = async (input, text) => {
    await input.fill(text);
    const request = page.waitForRequest(r => r.method() === 'POST');
    await input.press('Enter');
    await request;
  };
  await send(type, '先改标题');
  await type.fill('下一条还没发');
  await type.evaluate(e => e.setSelectionRange(1, 3, 'backward'));
  pending = question('one', '要用哪种字号？');
  await flush(409, 'pending_request'); // 概览仍是旧 A，只有详情知道 B。
  await page.getByText(/查看原文/).waitFor();
  assert.deepEqual(posts, [['/api/t3/threads/same/send', { mode: 'auto', environment_id: 'home', message: '先改标题' }]]);
  await page.locator('.sp-t3-waiting-prompt').filter({ hasText: '要用哪种字号？' }).waitFor();
  assert.deepEqual(await type.evaluate(e => [e.value, e === document.activeElement, e.selectionStart, e.selectionEnd, e.selectionDirection]),
    ['下一条还没发', true, 1, 3, 'backward']);
  assert.ok((await page.locator('.sp-t3-thread-expand').textContent()).includes('先改标题'));
  assert.equal(await answer.inputValue(), '');
  await type.press('Enter');
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT });
  assert.equal(posts.length, 1);
  await send(answer, '小四');
  assert.deepEqual(posts[1], ['/api/t3/threads/same/respond', { environment_id: 'home', request_id: 'req-B',
    request_version: 'one', answers: { qB: '小四' } }]);
  pending = question('two', '用哪种颜色？', [{ label: '蓝色', value: 'blue' }]);
  await flush(409, 'request_changed');
  await page.getByText(/用哪种颜色/).first().waitFor();
  assert.equal(await answer.inputValue(), '');
  assert.ok((await page.locator('.sp-t3-thread-card').textContent()).includes('小四'));
  assert.equal(await type.inputValue(), '下一条还没发');
  const reply = page.waitForRequest(r => r.method() === 'POST');
  await page.getByRole('button', { name: '蓝色' }).click();
  await reply;
  assert.deepEqual(posts[2], ['/api/t3/threads/same/respond', { environment_id: 'home', request_id: 'req-B',
    request_version: 'two', answers: { qB: 'blue' } }]);
  pending = null;
  await flush(200);
  await answer.waitFor({ state: 'detached' });
  assert.equal(await type.inputValue(), '下一条还没发');
  await send(type, '改成横版');
  await flush(200);
  await page.waitForFunction(() => !document.querySelector('.sp-t3-thread-expand input').value);
  assert.equal(posts.length, 4);
  assert.equal(posts[3][0], '/api/t3/threads/same/send');
  // 缺版本或题号不猜答，题目字段缺失也不是审批。已知审批仍是显式按钮，不接收自由文本。
  await page.setViewportSize({ width: 1280, height: 800 });
  const show = async req => {
    pending = req;
    Object.assign(row, { status: 'waiting', pending_request: req });
    const done = page.waitForResponse(r => r.url().endsWith('/same?env=home'));
    await page.evaluate(s => window.cards.setSnapshot(s), snap);
    await done;
    await page.getByText('这条会话暂时还没有可展示的正文。').waitFor();
  };
  await show({ request_id: 'legacy', prompt: '旧版问题', kind: 'question' });
  assert.equal(await page.locator('.sp-t3-waiting-bar button, .sp-t3-answer-input').count(), 0);
  await show({ request_id: 'owner', request_version: 'approve', is_approval: true, prompt: '确认这项操作？' });
  assert.equal(await answer.count(), 0);
  await page.getByRole('button', { name: '批准继续' }).waitFor();
  await page.getByRole('button', { name: '拒绝' }).waitFor();
  assert.equal(posts.length, 4);
  // ref：展示文案与原值分离；同名选项凭完整说明区分，不能靠截断后的标题猜答案。
  await page.setViewportSize({ width: 390, height: 844 });
  const prefix = 'a'.repeat(160);
  const choices = page.locator('.sp-t3-waiting-acts button');
  for (const [version, values, labels] of [
    ['value', [prefix + 'A', prefix + 'B'], ['白天', '夜景']],
    ['label', [prefix + 'A', prefix + 'B'], [prefix + 'A', prefix + 'B']],
    ['same', [' a ', ' b '], ['模式', '模式']],
    ['empty-value', ['a', ''], ['选一', '不指定']],
  ]) {
    const shown = question(version, '请选择配色', labels.map((label, i) => ({
      label, value: values[i], description: i ? '黑底' : '白底',
    })));
    shown.questions[0].allow_custom_answer = false;
    await show(shown);
    assert.equal(await answer.count(), 0);
    assert.deepEqual(await choices.allTextContents(), [labels[0] + ' · 白底', labels[1] + ' · 黑底']);
    assert.ok(await choices.nth(1).evaluate(b => b.scrollWidth <= b.clientWidth + 1 &&
      b.getBoundingClientRect().right <= innerWidth + 1));
    const before = posts.length;
    const send = page.waitForRequest(r => r.method() === 'POST');
    await choices.nth(1).click();
    await send;
    assert.equal(posts.length, before + 1);
    assert.deepEqual(posts.at(-1), ['/api/t3/threads/same/respond', {
      environment_id: 'home', request_id: 'req-B', request_version: version, answers: { qB: values[1] },
    }]);
    pending = null;
    await flush(200);
    await choices.first().waitFor({ state: 'detached' });
  }
  // 无法区分的题只在源会话答；九题也不能从快览偷交部分答案。
  await page.evaluate(() => {
    window.destinations = [];
    window.addEventListener('hakoniwa:open-t3', e => window.destinations.push(e.detail));
  });
  const multi = question('nine', '共九题');
  multi.questions = Array.from({ length: 9 }, (_, i) => ({ id: 'q' + i, question: '第 ' + (i + 1) + ' 题' }));
  const before = posts.length;
  for (const req of [
    question('dup', '选择', [{ label: '模式', value: 'a' }, { label: '模式', value: 'b' }]),
    { ...question('legacy-collision', '选择'), questions: [{ id: 'q', question: '选择', requires_full_form: true,
        option_items: [{ label: '白天', value: prefix }, { label: '夜景', value: prefix + 'B' }] }] },
    question('preview', '选择', [{ label: '模式', value: 'a', preview: '请先看完整预览' }]),
    question('same-value', '选择', [{ label: '白天', value: 'x' }, { label: '黑夜', value: 'x' }]),
    multi,
  ]) {
    await show(req);
    assert.equal(await choices.count(), 0);
    assert.equal(await answer.count(), 0);
    await page.getByRole('button', { name: '进工坊查看完整题目' }).click();
    const dest = await page.evaluate(() => window.destinations.at(-1));
    assert.equal(dest.threadId, 'same');
    assert.equal(dest.envId, 'home');
  }
  assert.equal(posts.length, before);
  assert.deepEqual(errors, []);
  await page.close();
}

if (path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const engine = process.argv[2] || 'chromium';
  const browser = engine === 'webkit' ? await createRequire(import.meta.url)('playwright-core').webkit.launch() : await launchChromium();
  try {
    await checkQuestionIntent(browser);
    console.log(engine, 'OK');
  } finally {
    await browser.close();
  }
}
