// node tests/cinema_session_handoff.mjs · 只在隔离页面里暂扣心跳，不发线上指令。
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';

const browser = await launchChromium();
try {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const source = await readFile('hakoniwa/static/space/space-session.js', 'utf8');
  await page.route('**/*', route => route.request().url().endsWith('/session.js')
    ? route.fulfill({ contentType: 'text/javascript', body: source })
    : route.fulfill({ contentType: 'text/html', body: '<title>合成放映厅</title>' }));
  await page.goto('http://127.0.0.1:30748');
  const result = await page.evaluate(async () => {
    const { connectSpaceSession } = await import('/session.js');
    const sent = [], commands = [];
    let state = { revision: 1, playing: true, paused: false, item_id: 'a' };
    const view = { snapshot: () => state, command: action => { commands.push(action); return { ok: true, state }; } };
    const turn = () => new Promise(resolve => setTimeout(resolve, 0));
    const post = async (path, { state, enabled }) => {
      sent.push([path.split('/').pop(), state?.revision, state?.playing, state?.paused, enabled]);
      return { commands: [] };
    };
    let release;
    const slow = async (...args) => {
      await post(...args);
      if (args[1].state?.revision === 1) return new Promise(resolve => { release = resolve; });
      return { commands: [] };
    };
    const first = connectSpaceSession('cinema', view, slow);
    await turn();
    state = { revision: 2, playing: false, paused: true, item_id: '' };
    first.kick();
    first.dispose();
    state = { revision: 3, playing: true, paused: false, item_id: 'b' };
    const second = connectSpaceSession('cinema', view, post);
    // 旧会话迟到时，共用的播放器已经打开另一集。不能读回新状态或让旧命令生效。
    release({ commands: [{ id: 8, action: 'close', expected_revision: 1 }] });
    await turn();
    const active = sessionStorage.getItem('hk.space.session.cinema');
    second.dispose();

    state = { revision: 1, playing: true, paused: false, item_id: 'c' };
    const third = connectSpaceSession('cinema', view, slow);
    await turn();
    state = { ...state, revision: 2, paused: true };
    third.kick();
    third.kick();
    release({ commands: [] });
    await turn();
    state = { ...state, revision: 3, paused: false };
    third.kick();
    await turn();
    third.dispose();
    return { ids: [first.id(), second.id(), third.id()], active, sent, commands };
  });
  const [a, b, c] = result.ids;
  assert.equal(result.active, b);
  assert.deepEqual(result.commands, []);
  assert.deepEqual(errors, []);
  assert.deepEqual(result.sent, [
    [a, 1, true, false, true], [a, 2, false, true, false],
    [b, 3, true, false, true],
    [c, 1, true, false, true], [c, 2, true, true, true], [c, 3, true, false, true],
  ]);
  console.log('放映厅：迟到回复不触及重开后的播放器，暂停合并上报，继续正常。');
} finally { await browser.close(); }
