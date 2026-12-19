#!/usr/bin/env node
/** ref：刚改了什么浮条要认得新顶栏页；ref 撤销覆盖改日程/订阅 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const src = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/recent-change.js'), 'utf8');
for (const page of ['desk', 'gallery', 'cinema', 'music', 'talk', 'mail', 'atelier', 'calendar', 'ledger', 'economy', 'rhythm', 'review', 'projects', 'fleet', 'growth', 'workshop']) {
  assert.match(src, new RegExp(`${page}:\\s*'`), `PAGE_LABEL missing ${page}`);
}
assert.doesNotMatch(src, /sanctuary:\s*'/, 'sanctuary showcase should be retired from PAGE_LABEL');
assert.match(src, /schedule_update/);
assert.match(src, /manual_subscriptions/);

// U20：鼠标停在条上时到点不收，移开后再等一小会儿才收（以前正要点「×」时条刚好没了，点到了下面那一行）
{
  const shim = `const el=()=>({}),api=async()=>({}),post=async()=>({}),toast=()=>{};`;
  const code = src.replace(/^import .*lib\.js';$/m, shim);
  const mod = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
  const root = new EventTarget(); root.hidden = false;
  let hidden = 0;
  const auto = mod.armAutoHide(root, () => { hidden += 1; root.hidden = true; }, 40, 30);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  auto.start();
  root.dispatchEvent(new Event('pointerenter'));
  await sleep(90);
  assert.equal(hidden, 0, '鼠标停在条上时不该自己收起');
  root.dispatchEvent(new Event('pointerleave'));
  await sleep(10);
  assert.equal(hidden, 0, '刚移开不该马上收');
  await sleep(60);
  assert.equal(hidden, 1, '移开一小会儿后收起');
  root.hidden = false; auto.start();
  await sleep(80);
  assert.equal(hidden, 2, '没碰它，到点照常收起');
}

// 2026-11-27 friction:4..7/11/14/15/16 回归：
// 1) 左右方向键滑过顶栏与连续快扫页签不得误报 page_bounce；
// 2) 点击顶栏/启动台切走页面不得把离开页误判为「已交互」而盲掉真秒退；
// 3) 中途有真实交互或正常停留必须重置连续计数；真连续 3 次秒退才上报且带中文页名与 bounce:v2: 键；
// 4) 成长页模块徽标须映射到中文页面名而非英文原键。
{
  const fwSrc = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/friction-watch.js'), 'utf8')
    .replace(/^import \{ post \} from '\.\.\/lib\.js';$/m, 'const post = async () => ({});')
    .replace(/^import \{ isFixtureMode \} from '\.\/space-api\.js';$/m, 'const isFixtureMode = () => false;');
  const rcShim = `const el=()=>({}),api=async()=>({}),post=async()=>({}),toast=()=>{};`;
  const rcMod = await import('data:text/javascript;base64,' + Buffer.from(src.replace(/^import .*lib\.js';$/m, rcShim)).toString('base64'));
  const fwMod = await import('data:text/javascript;base64,' + Buffer.from(fwSrc).toString('base64'));

  const makeStore = () => {
    const m = new Map();
    return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)) };
  };

  // 场景 A：左右键来回横扫全部顶栏页面，每次停留 ~900ms → 0 误报
  {
    let t = Date.parse('2026-11-27T01:00:00+09:00');
    const reports = [];
    const fw = fwMod.createFrictionWatch({
      pageLabels: rcMod.PAGE_LABEL, now: () => t, report: (p) => reports.push(p), storage: makeStore(), isVisible: () => true, attachDom: false,
    });
    fw.notePosture('desk');
    const { NAV_POSTURES } = await import('../hakoniwa/static/space/space-postures.js');
    const tabs = NAV_POSTURES.slice(1).map(([id]) => id);
    for (let round = 0; round < 4; round += 1) {
      for (const id of tabs) { t += 900; fw.notePosture(id, { via: 'arrow' }); }
      for (const id of [...tabs].reverse()) { t += 900; fw.notePosture(id, { via: 'arrow' }); }
      t += 900; fw.notePosture('desk', { via: 'arrow' });
    }
    assert.equal(reports.length, 0, `左右键扫过不应误报 page_bounce，实际：${JSON.stringify(reports)}`);
  }

  // 场景 B：连续用数字键快扫多个页签（每页 1.1s）→ 0 误报
  {
    let t = Date.parse('2026-11-27T01:00:00+09:00');
    const reports = [];
    const fw = fwMod.createFrictionWatch({
      pageLabels: rcMod.PAGE_LABEL, now: () => t, report: (p) => reports.push(p), storage: makeStore(), isVisible: () => true, attachDom: false,
    });
    fw.notePosture('desk');
    for (let round = 0; round < 3; round += 1) {
      t += 5000; fw.notePosture('economy', { via: 'key' });
      t += 1100; fw.notePosture('review', { via: 'key' });
      t += 1100; fw.notePosture('projects', { via: 'key' });
      t += 1100; fw.notePosture('fleet', { via: 'key' });
      t += 1100; fw.notePosture('desk', { via: 'key' });
    }
    // 只有每次扫页起点 economy 会被计入，但其余中间扫过的页面绝不误报
    assert.ok(reports.every((r) => !['review', 'projects', 'fleet'].includes(r.module)), JSON.stringify(reports));
  }

  // 场景 C：点击顶栏切入「对话」1.5s 未触正文再点顶栏切回台面；中途互动一次重置计数；再连续 3 次真秒退才上报且用中文「对话」
  {
    let t = Date.parse('2026-11-27T01:00:00+09:00');
    const reports = [];
    const fw = fwMod.createFrictionWatch({
      pageLabels: rcMod.PAGE_LABEL, now: () => t, report: (p) => reports.push(p), storage: makeStore(), isVisible: () => true, attachDom: false,
    });
    const navTarget = { closest: (sel) => (sel.includes('.sp-topbar') ? {} : null) };
    const bodyTarget = { closest: () => null };
    fw.notePosture('desk');
    const bounceTalk = () => {
      t += 5000; fw.notePointerDown({ target: navTarget }); fw.notePosture('talk', { via: 'click' });
      t += 1500; fw.notePointerDown({ target: navTarget }); fw.notePosture('desk', { via: 'click' });
    };
    bounceTalk();
    bounceTalk();
    assert.equal(reports.length, 0, '未满连续 3 次不应提前上报');
    // 正常交互一次：应重置连续计数
    t += 5000; fw.notePosture('talk', { via: 'click' });
    t += 1200; fw.notePointerDown({ target: bodyTarget });
    t += 300; fw.notePosture('desk', { via: 'click' });
    bounceTalk();
    bounceTalk();
    assert.equal(reports.length, 0, '中途有正常交互后计数应已清零，再秒退 2 次不应上报');
    bounceTalk();
    assert.equal(reports.length, 1, '连续 3 次真秒退应上报 1 条');
    assert.equal(reports[0].key, 'bounce:v2:talk');
    assert.match(reports[0].summary, /连续 3 次切入「对话」/);
  }

  const growthSrc = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/growth-view.js'), 'utf8');
  assert.match(growthSrc, /import \{ PAGE_LABEL \} from '\.\/recent-change\.js';/);
  assert.match(growthSrc, /moduleName\(f\.module\)/);
}

console.log('OK space_recent_change_pages: PAGE_LABEL + undoableFor coverage + hover keeps the bar + friction-watch bounce guard');
