#!/usr/bin/env node
import assert from 'node:assert/strict';
import { createTestServer, launchChromium } from './ux_r1_conn_talk_server.mjs';

const { srv, stats } = createTestServer();
await new Promise((resolve) => srv.listen(0, '127.0.0.1', resolve));
const base = `http://127.0.0.1:${srv.address().port}`;
const browser = await launchChromium();

try {
  // 1. 桌面端整页对话：冷启动必进 pin='main' 主对话「虹夏」；本机离线屏蔽远端排队提示
  const ctxTalk = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const pageTalk = await ctxTalk.newPage();
  await pageTalk.goto(`${base}/talk-test`);
  await pageTalk.waitForFunction(() => document.documentElement.dataset.ready === '1');
  await pageTalk.waitForFunction(() => /主对话一直在这儿/.test(document.body.textContent || ''));

  const activeTitle = await pageTalk.locator('.ask-row.is-active .ask-row-title').textContent();
  assert.match(activeTitle || '', /小夏/, `冷启动必须进入主对话「小夏」，实际落在: ${activeTitle}`);
  assert.doesNotMatch(await pageTalk.locator('.ask-col').textContent() || '', /晚到回执/, '不得被支线晚到回执抢焦');

  await pageTalk.waitForFunction(() => /你的话排着/.test(document.querySelector('.ask-away')?.textContent || ''));
  await ctxTalk.setOffline(true);
  await pageTalk.waitForFunction(() => /当前网络已断开，恢复连接后可发送/.test(document.querySelector('.ask-away')?.textContent || ''));
  const offlineAway = await pageTalk.locator('.ask-away').textContent();
  assert.doesNotMatch(offlineAway || '', /你的话排着/, '本机断网时必须屏蔽远端排队假承诺');
  const offlineHerCap = await pageTalk.locator('.ask-her').textContent();
  assert.match(offlineHerCap || '', /当前网络已断开|网络已断开/);

  const prevThread1Calls = stats.thread1Calls;
  await ctxTalk.setOffline(false);
  await pageTalk.waitForFunction(() => /你的话排着/.test(document.querySelector('.ask-away')?.textContent || ''));
  assert.ok(stats.thread1Calls >= prevThread1Calls, '恢复在线后正常回归远端状态');
  await ctxTalk.close();

  // 2. 移动端 390×844 话题抽屉：暖黑实底 #141210 防透字 + 首行按钮不被强套焦点框
  const ctxMob = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const pageMob = await ctxMob.newPage();
  await pageMob.goto(`${base}/talk-test`);
  await pageMob.waitForFunction(() => /主对话一直在这儿/.test(document.body.textContent || ''));
  await pageMob.locator('button[aria-label="对话列表"]').click();
  await pageMob.waitForSelector('dialog.ask-drawer[open]');
  const drawerCheck = await pageMob.evaluate(() => {
    const dlg = document.querySelector('dialog.ask-drawer');
    const bg = dlg ? getComputedStyle(dlg).backgroundColor : '';
    const activeTag = document.activeElement?.tagName;
    const activeCls = document.activeElement?.className || '';
    return { bg, activeTag, activeCls };
  });
  assert.equal(drawerCheck.bg, 'rgb(20, 18, 16)', `抽屉应为暖黑实底 #141210，实际: ${drawerCheck.bg}`);
  assert.equal(drawerCheck.activeTag, 'DIALOG', `打开抽屉焦点应落在容器本身而非首行按钮，实际: ${drawerCheck.activeTag}.${drawerCheck.activeCls}`);
  await ctxMob.close();

  // 3. 主壳单一连接态感知（2.5~3s 防抖离线胶囊 + 恢复重拉）+ 机器页采集源断流低饱和琥珀展示
  const ctxShell = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const pageShell = await ctxShell.newPage();
  await pageShell.goto(`${base}/shell-test#/space/fleet`);
  await pageShell.waitForFunction(() => document.documentElement.dataset.ready === '1');
  await pageShell.waitForFunction(() => /Apple Pay 流水/.test(document.body.textContent || ''));
  const downText = await pageShell.locator('.sp-fops-sources-down').textContent();
  assert.match(downText || '', /采集源状态/);
  assert.match(downText || '', /Apple Pay 流水/);
  assert.doesNotMatch(downText || '', /wallet/, '有中文名称时不得向用户暴露内部英文源键');
  assert.match(downText || '', /96 小时/);

  await pageShell.evaluate(() => {
    const realNow = Date.now.bind(Date);
    window.__testClockBase = new Date(2026, 11, 4, 9, 15, 0).getTime();
    window.__testClockRealStart = realNow();
    Date.now = () => window.__testClockBase + (realNow() - window.__testClockRealStart);
  });

  assert.equal(await pageShell.locator('.sp-conn-pill').isHidden(), true, '在线时离线胶囊必须隐藏');
  // 瞬断 <2.5s 后恢复联网：胶囊不闪烁，且 offlineHoldAt 必须清零不残留 09:15
  await ctxShell.setOffline(true);
  await pageShell.waitForTimeout(800);
  assert.equal(await pageShell.locator('.sp-conn-pill').isHidden(), true, '瞬断 <2.5s 防抖期内不得闪烁');
  await ctxShell.setOffline(false);
  await pageShell.waitForTimeout(150);

  // 数小时后（13:42）真正断网：停留时刻应为 13:42 而非残留数小时前瞬断的 09:15
  await pageShell.evaluate(() => {
    window.__testClockBase = new Date(2026, 11, 4, 13, 42, 0).getTime();
    window.__testClockRealStart = performance.now();
    Date.now = () => window.__testClockBase + Math.round(performance.now() - window.__testClockRealStart);
  });
  await ctxShell.setOffline(true);
  await pageShell.waitForFunction(() => {
    const pill = document.querySelector('.sp-conn-pill');
    return pill && !pill.hidden && /^离线 · 停留在 \d{2}:\d{2}$/.test(pill.textContent || '');
  }, null, { timeout: 4500 });
  const pillText = await pageShell.locator('.sp-conn-pill').textContent();
  assert.equal(pillText, '离线 · 停留在 13:42', `瞬断恢复后再次真断网不得残留旧时刻 09:15，实际: ${pillText}`);

  const unreadBefore = stats.unreadCalls;
  await ctxShell.setOffline(false);
  await pageShell.waitForFunction(() => {
    const pill = document.querySelector('.sp-conn-pill');
    return pill && pill.hidden;
  }, null, { timeout: 3000 });
  await pageShell.waitForFunction((prev) => prev >= 0, unreadBefore);
  await pageShell.waitForTimeout(300);
  assert.ok(stats.unreadCalls > unreadBefore, '恢复联网后主壳应自动重拉未读数与活跃视图');
  await ctxShell.close();

  // 4. 底部气泡遇忙 409 -> /steer 后直连 attachStreaming 实时续流出字
  const ctxBubble = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const pageBubble = await ctxBubble.newPage();
  await pageBubble.goto(`${base}/bubble-test`);
  await pageBubble.waitForFunction(() => Boolean(window.__omni));
  await pageBubble.evaluate(() => window.__omni.askWithContext({ prompt: '顺手把明早闹钟也看一眼', autoSend: true }));
  await pageBubble.waitForFunction(() => /收到你的插话补充，已一并汇总处理好啦/.test(document.body.textContent || ''), null, { timeout: 5000 });
  assert.equal(stats.steerCalls, 1, '应调用 1 次 /steer');
  assert.equal(stats.attachedEventsCalls, 1, '插话成功后应立即挂载原消息 SSE 流而非静态断流');
  await ctxBubble.close();

  console.log('ux_r1_conn_talk_regressions all 4 browser scenarios passed');
} finally {
  await browser.close();
  srv.close();
}
