/** Local browser callbacks. Use --native for actual system TTS events with muted output. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

async function verifyPlayback() {
  const native = process.argv.includes('--native');
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--mute-audio'] });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    const writes = [];
    page.on('pageerror', error => errors.push(error.message));
    if (!native) await page.addInitScript(() => {
      window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
      window.spoken = [];
      Object.defineProperty(window, 'speechSynthesis', { value: {
        getVoices: () => [{ name: 'Tingting', voiceURI: 'local', lang: 'zh-CN', localService: true }],
        addEventListener() {},
        cancel() { spoken.at(-1)?.onend?.(); },
        speak(utterance) { spoken.push(utterance); },
      } });
    });
    await page.route('**/api/**', route => {
      const request = route.request();
      if (request.method() !== 'GET') writes.push(request.method());
      const messages = ['晚上好。', '今晚适合听雨，也适合放慢一点。我们可以慢慢把故事说完，不用着急。']
        .map((text, index) => ({
          id: index + 1, parent_id: index || null, role: 'assistant', status: 'done', parts: [{ type: 'text', text }],
        }));
      return route.fulfill({ json: { thread: { id: 42, title: '合成播放验收', persona_id: 'nijika' }, messages, has_more: false } });
    });
    const base = process.env.VOICE_TEST_URL || 'http://127.0.0.1:18945';
    await page.goto(base + '/static/space/voice-call.html?thread=42');
    await page.waitForFunction(() => !document.querySelector('#send').disabled);
    const original = await page.locator('#message-2 > div').innerText();
    const receipt = id => page.locator(`#message-${id} .playback-status`);
    const play = id => page.locator(`#message-${id} button`).click();
    const stop = () => page.locator('#stop').click();

    if (native) {
      await page.waitForFunction(() => document.querySelector('#voice').options.length > 1);
      await play(1);
      await receipt(1).getByText('朗读完成', { exact: true }).waitFor({ timeout: 30000 });
      await play(2);
      await receipt(2).getByText('正在朗读', { exact: true }).waitFor();
      await stop();
      await receipt(2).getByText('已停止朗读', { exact: true }).waitFor();
      if (process.env.VOICE_TEST_ARTIFACTS) {
        const artifactPath = process.env.VOICE_TEST_ARTIFACTS;
        await page.screenshot({ path: artifactPath + '/playback-mobile.png' });
        const telemetry = await page.evaluate(() => __headphoneTelemetry);
        fs.writeFileSync(artifactPath + '/native-playback.json', JSON.stringify(telemetry, null, 2));
      }
    } else {
      await play(1);
      assert.equal(await receipt(1).innerText(), '准备朗读');
      await page.evaluate(() => {
        spoken[0].onstart();
        spoken[0].onstart();  // Duplicate start should not become another playback event.
        spoken[0].onerror({ error: 'synthesis-failed' });
        spoken[0].onend();
        spoken[0].onstart();
      });
      assert.equal(await receipt(1).innerText(), '朗读失败');
      assert.equal(await page.evaluate(() => __headphoneTelemetry.speechStarts.length), 1);

      await play(1);
      await page.evaluate(() => spoken[1].onstart());
      await play(2);
      await page.evaluate(() => { spoken[1].onend(); spoken[1].onstart(); });
      assert.equal(await receipt(1).innerText(), '已停止朗读');
      assert.equal(await receipt(2).innerText(), '准备朗读');
      await page.evaluate(() => spoken[2].onstart());
      await stop();
      await page.evaluate(() => spoken[2].onend());
      assert.equal(await receipt(2).innerText(), '已停止朗读');

      await play(1);
      await page.evaluate(() => spoken[3].onend());
      assert.equal(await receipt(1).innerText(), '朗读失败');
      await play(1);
      await page.evaluate(() => { spoken[4].onstart(); spoken[4].onend(); spoken[4].onerror({ error: 'late' }); });
      assert.equal(await receipt(1).innerText(), '朗读完成');
      const events = await page.evaluate(() => __headphoneTelemetry.playbackEvents);
      assert.equal(events.filter(event => event.phase === 'completed').length, 1);
    }

    assert.equal(await page.evaluate(() => __headphoneTelemetry.microphoneRequests), 0);
    assert.equal(await page.locator('#message-2 > div').innerText(), original);
    assert.deepEqual(errors, []);
    assert.deepEqual(writes, []);
    console.log(native ? 'Native muted playback checks passed' : 'Browser callback order checks passed');
  } finally {
    await browser.close();
  }
}

verifyPlayback().catch(error => { console.error(error); process.exitCode = 1; });
