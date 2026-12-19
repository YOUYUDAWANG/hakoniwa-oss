// Local assets, synthetic thread. Hold every POST before any message can reach a server.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const origin = 'http://localhost:18001';
const html = `<!doctype html><meta charset="utf-8"><body><script type="module">
  import { createOmniConverse } from '/static/space/omni-converse.js';
  const bubble = createOmniConverse();
  document.body.append(bubble.root);
  await bubble.openThread(7);
</script></body>`;
const options = ['晚霞', '晨光'].map((description, i) => ({ description, label: '风景', value: 'internal-' + i }));
const browser = await launchChromium();
try {
  for (const kind of ['single', 'multi', 'form', 'modal', 'relay', 't3']) {
    const ctx = await browser.newContext({ viewport: { width: 390, height: 820 }, serviceWorkers: 'block' });
    const ordinary = kind !== 'relay' && kind !== 't3';
    const modal = kind === 'form' || kind === 'modal';
    const card = {
      type: 'widget', id: 'w1', state: 'open', prompt: '选择图案', options, allow_custom: false,
      mode: ['form', 'multi'].includes(kind) ? kind : 'single', presentation: modal ? 'modal' : 'inline',
      ...(kind === 'form' ? { questions: [{ options, id: 'art', prompt: '选哪个？', allow_custom: false }] } : {}),
      ...(kind === 'relay' ? { relayed_consent_id: 'fixture' } : {}),
      ...(kind === 't3' ? { t3_target: { kind: 'question' } } : {}),
    };
    const messages = [{ id: 8, role: 'assistant', speaker: 'nijika', status: 'done', parts: [{ type: 'text', text: '请选择' }, card] }];
    let release;
    const held = new Promise(resolve => { release = resolve; });
    await ctx.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
      if (url.pathname === '/api/chat/threads/7') return route.fulfill({ json: { thread: { id: 7, title: '选色' }, messages } });
      if (url.pathname === '/api/chat/messages/8/widget') await held;
      if (url.pathname.startsWith('/static/') && url.pathname.endsWith('.js')) {
        return route.fulfill({ contentType: 'text/javascript', body: readFileSync(new URL('../hakoniwa' + url.pathname, import.meta.url)) });
      }
      return route.abort();
    });
    try {
      const page = await ctx.newPage();
      page.setDefaultTimeout(4000);
      await page.goto(origin);
      if (modal) await page.getByText('打开选择框').click();
      const button = page.locator(modal ? '.sp-cm-grid button' : '.sp-turn-opts .sp-turn-opt').nth(1);
      assert.equal((await button.innerText()).includes('晨光'), ordinary, kind);
      const [request] = await Promise.all([
        page.waitForRequest(origin + '/api/chat/messages/8/widget'),
        (async () => {
          await button.click();
          if (modal || kind === 'multi') await page.getByRole('button', { name: /确认提交/ }).click();
        })(),
      ]);
      const body = request.postDataJSON();
      assert.equal(body.value ?? body.answers?.art ?? body.values?.[0], 'internal-1', kind);
      assert(!('summary' in body));
      const reply = await page.locator('.sp-turn.is-user').last().innerText();
      assert.equal(reply.includes('晨光'), ordinary, kind);
      assert(!reply.includes('晚霞') && !reply.includes('internal-'));
    } finally {
      release();
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
console.log('Bubble: 6 synthetic choice previews passed');
