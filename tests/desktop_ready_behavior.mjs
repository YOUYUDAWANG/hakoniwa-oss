// 打开桌面后要等到根节点出现再读。固定等 2.5 秒时，根节点晚一点挂上就会读到空。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import { DESKTOP_ROOT, DESKTOP_ROOT_TIMEOUT_MS, whenDesktopRoot } from './desktop_ready.mjs';

const FIXED_WAIT_MS = 2500;

function desktopThatAppearsAt(appearAt) {
  let now = 0;
  const rootNow = () => (now >= appearAt ? { dataset: { osTheme: '' } } : null);
  return {
    now: () => now,
    page: {
      async waitForTimeout(ms) {
        now += ms;
      },
      async waitForSelector(sel, opts) {
        assert.equal(sel, DESKTOP_ROOT);
        assert.equal(opts?.timeout, DESKTOP_ROOT_TIMEOUT_MS);
        const deadline = now + opts.timeout;
        while (now < appearAt) {
          const room = deadline - now;
          if (room <= 0) throw new Error('timeout');
          const step = Math.min(100, appearAt - now, room);
          if (step <= 0) throw new Error('timeout');
          now += step;
        }
      },
      async $(sel) {
        return sel === DESKTOP_ROOT ? rootNow() : null;
      },
    },
  };
}

async function readRootTheme(page, theme) {
  const node = await page.$(DESKTOP_ROOT);
  if (!node) throw new TypeError("Cannot read properties of null (reading 'dataset')");
  node.dataset.osTheme = theme;
  return node.dataset.osTheme;
}

test('固定等两秒半就读，根节点要三秒才出现时读到空', async () => {
  const desktop = desktopThatAppearsAt(3000);
  await desktop.page.waitForTimeout(FIXED_WAIT_MS);
  assert.equal(desktop.now(), FIXED_WAIT_MS);
  assert.equal(await desktop.page.$(DESKTOP_ROOT), null);
  await assert.rejects(() => readRootTheme(desktop.page, 'night'), /dataset/);
});

test('等到根节点出现再读，晚于两秒半也能读到', async () => {
  const desktop = desktopThatAppearsAt(3000);
  await whenDesktopRoot(desktop.page);
  assert.equal(await readRootTheme(desktop.page, 'night'), 'night');
  assert.ok(desktop.now() >= 3000);
  assert.ok(desktop.now() < FIXED_WAIT_MS + 1000);
});

test('根节点已经在，不必再空等两秒半', async () => {
  const desktop = desktopThatAppearsAt(0);
  await whenDesktopRoot(desktop.page);
  assert.equal(desktop.now(), 0);
  assert.equal(await readRootTheme(desktop.page, 'day'), 'day');
});

test('根节点一直不出现就超时，不会当成已经读到', async () => {
  const desktop = desktopThatAppearsAt(60_000);
  await assert.rejects(() => whenDesktopRoot(desktop.page), /timeout/);
  assert.equal(await desktop.page.$(DESKTOP_ROOT), null);
  assert.ok(desktop.now() <= DESKTOP_ROOT_TIMEOUT_MS);
});

test('点穿桌面的脚本打开桌面后等的是根节点，不再固定等两秒半', () => {
  const scripts = ['ui_sweep.mjs', 'contrast_sweep.mjs'];
  for (const name of scripts) {
    const text = fs.readFileSync(new URL(`./${name}`, import.meta.url), 'utf8');
    assert.match(text, /from '\.\/desktop_ready\.mjs'/);
    assert.match(text, /goto\(`\$\{BASE\}\/#\/os`\);[\s\S]{0,120}?whenDesktopRoot\(/, name);
    assert.doesNotMatch(text, /waitForTimeout\(2500\)/, name);
  }
});
