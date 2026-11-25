#!/usr/bin/env node
/** ：刚改了什么浮条要认得新顶栏页； 撤销覆盖改日程/订阅 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const src = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/recent-change.js'), 'utf8');
for (const page of ['desk', 'gallery', 'cinema', 'music', 'mail', 'atelier', 'sanctuary', 'calendar', 'ledger', 'rhythm']) {
  assert.match(src, new RegExp(`${page}:\\s*'`), `PAGE_LABEL missing ${page}`);
}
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

console.log('OK space_recent_change_pages: PAGE_LABEL + undoableFor coverage + hover keeps the bar');
