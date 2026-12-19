/** Browser behavioral regression only (L3 injected APIs/audio; no user microphone).
 * PLAYWRIGHT_MODULE=/absolute/path/to/playwright node tests/voice_call_browser.cjs http://127.0.0.1:18941
 */
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = process.argv[2] || 'http://127.0.0.1:18941';
assert.equal(new URL(base).hostname, '127.0.0.1');
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--mute-audio'] });
  const context = await browser.newContext();
  const page = await context.newPage();
  const requests = [], errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
    window.probe = { spoken: [], stops: 0, micCalls: 0, tracksStopped: 0 };
    const voice = { name: 'Tingting', voiceURI: 'local', lang: 'zh-CN', localService: true };
    Object.defineProperty(window, 'speechSynthesis', { value: {
      getVoices: () => [voice, { name: 'Remote', voiceURI: 'cloud', lang: 'zh-CN', localService: false }],
      addEventListener() {}, cancel() { probe.stops++; }, speak(u) { probe.spoken.push(u.text); u.onstart?.(); },
    } });
    navigator.mediaDevices.getUserMedia = () => {
      probe.micCalls++;
      if (probe.deferMic) return new Promise(resolve => { probe.resolveMic = () => resolve({ getTracks: () => [{ stop() { probe.tracksStopped++; } }] }); });
      return Promise.reject(new DOMException('test denial', 'NotAllowedError'));
    };
  });
  let heldSend = null, personaId = 'nijika', closeDuringCheck = false;
  await page.route('**/api/**', async route => {
    const req = route.request(), url = new URL(req.url());
    requests.push({ path: url.pathname, search: url.search, method: req.method(), body: req.postDataJSON() });
    if (closeDuringCheck && url.pathname === '/api/chat/threads/42' && url.searchParams.has('before_id')) {
      await page.locator('#end').click({ noWaitAfter: true });
    }
    if (url.pathname === '/api/chat/bubble') { heldSend = route; return; }
    if (url.pathname.endsWith('/stop')) return route.fulfill({ json: { ok: true } });
    if (url.pathname === '/api/chat/threads/42') return route.fulfill({ json: { thread: { id: 42, title: '隔离合成会话', persona_id: personaId }, messages: [{ id: 10, role: 'assistant', status: 'done', parts: [{ type: 'text', text: '已有记录' }, { type: 'tool_result', content: '非文本测试' }] }] } });
    return route.fulfill({ status: 404, json: { error: 'not in fixture' } });
  });
  try {
    await page.goto(`${base}/static/space/voice-call.html?thread=42`);
    await page.waitForFunction(() => !document.querySelector('#send').disabled);
    assert.equal(await page.evaluate(() => probe.micCalls), 0);
    assert.equal(await page.locator('#voice option').count(), 2, 'never select a network voice');
    assert.equal(await page.locator('#back').getAttribute('href'), '/#/space/talk?thread=42');
    await page.locator('#record').click();
    await page.waitForFunction(() => document.querySelector('#status').textContent.includes('未获得'));
    assert.equal(await page.locator('#send').isDisabled(), false);
    await page.locator('#text').fill('【验收】晚到回复');
    await page.locator('#send').click();
    await page.waitForTimeout(100);
    await page.locator('#stop').click();
    const message = { id: 12, role: 'assistant', status: 'done', parts: [{ type: 'text', text: '不该自动朗读的晚到回复' }] };
    await heldSend.fulfill({ contentType: 'text/event-stream', body: `event: start\ndata: ${JSON.stringify({ thread: { id: 42 }, assistant: message })}\n\nevent: done\ndata: ${JSON.stringify({ message })}\n\n` });
    await page.waitForFunction(() => !document.querySelector('#send').disabled);
    await page.waitForTimeout(100);
    assert.equal(await page.evaluate(() => probe.spoken.length), 0, 'late completion must not speak after stop');
    assert(requests.some(r => r.path === '/api/chat/messages/12/stop'));
    assert.deepEqual(requests.find(r => r.path === '/api/chat/bubble').body, { text: '【验收】晚到回复', thread_id: 42, reply_form: 'bubble' });
    assert(await page.locator('#messages').innerText().then(text => text.includes('已有记录') && text.includes('晚到回复')));
    // Explicit playback uses a local native voice and stop is synchronous, before network work.
    await page.locator('#message-12 button').click();
    assert.equal(await page.evaluate(() => probe.spoken.length), 1);
    await page.locator('#stop').click();
    assert((await page.evaluate(() => probe.stops)) > 0);
    assert.equal(await page.locator('#message-10 a').getAttribute('href'), '/#/space/talk?thread=42');
    await page.locator('#text').fill('【验收】断流'); await page.locator('#send').click();
    await page.waitForTimeout(100);
    const spokenBeforeClose = await page.evaluate(() => probe.spoken.length);
    await heldSend.fulfill({ contentType: 'text/event-stream', body: `event: start\ndata: ${JSON.stringify({ assistant: { id: 13, role: 'assistant', status: 'streaming', parts: [] } })}\n\n` });
    await page.waitForFunction(() => document.querySelector('#status').textContent.includes('连接中断'));
    assert.equal(await page.evaluate(() => probe.spoken.length), spokenBeforeClose);
    assert.equal(requests.filter(r => r.path === '/api/chat/bubble').length, 2);
    // End while a permission dialog is pending: late tracks must be stopped immediately.
    await page.evaluate(() => { probe.deferMic = true; });
    await page.locator('#record').click(); await page.locator('#end').click();
    await page.evaluate(() => probe.resolveMic());
    await page.waitForFunction(() => probe.tracksStopped === 1);
    assert.equal(await page.locator('#send').isDisabled(), true);
    assert.equal(await page.locator('#record').isDisabled(), true);
    await page.goto(`${base}/static/space/voice-call.html`);
    await page.waitForFunction(() => document.querySelector('#status').textContent.includes('原对话'));
    assert.equal(await page.locator('#send').isDisabled(), true);
    const preflight = requests.length;
    personaId = 'other-role';
    await page.goto(`${base}/static/space/voice-call.html?thread=42`);
    await page.waitForFunction(() => document.querySelector('#status').textContent.includes('只支持小夏'));
    assert.equal(await page.locator('#send').isDisabled(), true);
    assert.equal(await page.evaluate(() => probe.micCalls), 0);
    assert.deepEqual(requests.slice(preflight).map(r => r.search), ['?before_id=1']);
    personaId = 'nijika'; closeDuringCheck = true;
    await page.goto(`${base}/static/space/voice-call.html?thread=42`);
    await page.waitForLoadState('networkidle');
    assert.match(await page.locator('#status').textContent(), /已结束/);
    assert.equal(await page.locator('#messages').innerText(), '');
    assert.deepEqual(requests.slice(preflight).map(r => r.search), ['?before_id=1', '?before_id=1']);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ passed: true, scenarios: ['no-auto-mic','permission-denied','local-voices-only','same-thread','stop-before-start','no-late-audio','manual-stop','end-during-permission','non-text-handoff','sse-close-no-retry','explicit-thread-required','other-persona-rejected','end-before-history'], evidence: 'L3 browser regressions', requests: requests.length }));
  } finally { await context.close(); await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
