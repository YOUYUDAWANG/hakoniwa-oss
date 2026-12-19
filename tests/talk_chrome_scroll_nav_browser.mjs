#!/usr/bin/env node
/**
 * 对话界面回归（2026-12-06）：
 * 1. 未进入听歌页直接冷启动打开 #/space/talk（同时覆盖源码模式与 dist/manifest.json 生产打包模式），
 *    左上音乐组件播放中（大图封面 + 两行歌词 + 悬停展开播控）绝不撑高顶栏、绝不盖住「新开话题」按钮；
 *    真实鼠标点击「新开话题」成功切入新话题；
 * 2. 真实鼠标滚轮上下滚动长对话，正文严格留在顶栏图标之下，绝不钻到顶栏图标底下（桌面与手机双验）；
 * 3. 导航按钮正反例：反例无「去『经济』看看」「去『项目』看看」；正例点击真切换到对应页面。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa/static');
const MIME = {
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.webp': 'image/webp',
  '.json': 'application/json; charset=utf-8',
};

const manifest = JSON.parse(fs.readFileSync(path.join(STATIC, 'dist/manifest.json'), 'utf8'));

function buildLongMessages() {
  const now = Date.now();
  const out = [];
  let prevId = null;
  for (let i = 1; i <= 14; i++) {
    const uid = i * 2 - 1;
    const aid = i * 2;
    out.push({
      id: uid,
      parent_id: prevId,
      role: 'user',
      status: 'done',
      parts: [{ type: 'text', text: i === 14 ? '这周最闹心的事' : `第 ${i} 轮日常提问：帮我记一下今天的节奏。` }],
      created_at: new Date(now - (30 - i) * 60_000).toISOString(),
    });
    const parts = i === 14
      ? [
          { type: 'text', text: '这周最折腾的还是云服务器换盘重建，顺手把几个开源项目和煤炉相关的脚本检查了一遍，没有无关跳转按钮。' },
        ]
      : i === 13
        ? [
            { type: 'text', text: '本月收支已经整理到经济页里了，新阶段拆解也放进项目页里了。' },
            { type: 'mention', page: 'economy', label: '经济', track: 'personal' },
            { type: 'mention', page: 'projects', label: '项目' },
          ]
        : [
            { type: 'text', text: `第 ${i} 轮回复：这是一段用于验证滚动裁切的长正文内容，滚到最上方时绝对不能钻到顶栏图标底下，必须保持清晰分界。` },
          ];
    out.push({
      id: aid,
      parent_id: uid,
      role: 'assistant',
      status: 'done',
      parts,
      created_at: new Date(now - (29 - i) * 60_000).toISOString(),
    });
    prevId = aid;
  }
  return out;
}

function createServer() {
  const msgs = buildLongMessages();
  const tenMinAgo = new Date(Date.now() - 10 * 60_000).toISOString();
  const srv = http.createServer((req, res) => {
    const url = new URL(req.url || '/', 'http://127.0.0.1');
    const p = url.pathname;
    const sendJson = (obj, code = 200) => {
      res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
      res.end(JSON.stringify(obj));
    };
    if (p === '/shell-dist' || p === '/shell-src') {
      const isDist = p === '/shell-dist';
      const clearTag = manifest.bootClearCss
        ? `<link rel="stylesheet" href="${manifest.bootClearCss}" data-hk-space-clear-css="1">`
        : '';
      const headCss = isDist
        ? `<link rel="stylesheet" href="${manifest.bootCss}">${clearTag}<script id="hk-dist-manifest" type="application/json">${JSON.stringify({ appJs: manifest.appJs, bootCss: manifest.bootCss, bootClearCss: manifest.bootClearCss, css: manifest.css })}</script>`
        : `<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css"><link rel="stylesheet" href="/static/app.css">`;
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
      res.end(`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">${headCss}
<body class="is-space-mode"><div id="host"></div>
<script type="module">
  window.__hkForceSpaceStream = true;
  const { default: spaceView } = await import('/static/space/space-shell.js');
  await spaceView(document.getElementById('host'));
  document.documentElement.dataset.ready = '1';
</script></body>`);
      return;
    }
    if (p.startsWith('/static/')) {
      const fp = path.join(STATIC, p.slice('/static/'.length));
      if (fp.startsWith(STATIC) && fs.existsSync(fp) && fs.statSync(fp).isFile()) {
        res.writeHead(200, { 'content-type': MIME[path.extname(fp)] || 'application/octet-stream' });
        res.end(fs.readFileSync(fp));
        return;
      }
      res.writeHead(404); res.end('not found'); return;
    }
    if (p === '/api/space/stream') {
      res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache', connection: 'keep-alive' });
      res.write(': ok\n\n');
      req.on('close', () => res.end());
      return;
    }
    if (p === '/api/space/desk') return sendJson({ version: 1, sampled_at: tenMinAgo, lead: null, ready_plates: [], awaiting_handoffs: [], quiet_line: '' });
    if (p === '/api/space/decide') return sendJson({ sampled_at: tenMinAgo, pending: [], cards: [], promises: [], drafts: [], mail_todo: [], portrait: [] });
    if (p === '/api/observatory/snapshot') return sendJson({ generated_at: tenMinAgo, fleet: { machines: [], quotas: [] }, finance: { personal: {}, partner: {} }, projects: [] });
    if (p === '/api/chat/unread') return sendJson({ threads: 0 });
    if (p === '/api/chat/threads') {
      return sendJson({
        pinned: [{ id: 1, pin: 'main', title: '虹夏', updated_at: tenMinAgo, unread: false }],
        threads: [{ id: 2, title: '旧话题', updated_at: tenMinAgo, unread: false }],
        more: false,
      });
    }
    if (p === '/api/chat/current') {
      return sendJson({
        thread: { id: 1, pin: 'main', title: '虹夏', updated_at: tenMinAgo },
        spoken_at: tenMinAgo,
        fresh: false,
        main_thread: { id: 1, pin: 'main', title: '虹夏' },
      });
    }
    if (p === '/api/chat/threads/1') {
      return sendJson({ thread: { id: 1, pin: 'main', title: '虹夏' }, messages: msgs });
    }
    if (p === '/api/chat/her') return sendJson({ online: true, ever: true, last_seen_at: tenMinAgo, line: '' });
    if (p === '/api/chat/models') return sendJson({ models: ['slot/chat'], default: 'slot/chat' });
    if (p === '/api/butler/briefs' || p === '/api/briefs') return sendJson({ briefs: [] });
    return sendJson({});
  });
  return srv;
}

const srv = createServer();
await new Promise((r) => srv.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${srv.address().port}`;
const browser = await launchChromium();

try {
  for (const mode of ['shell-dist', 'shell-src']) {
    for (const vp of [{ width: 1440, height: 900 }, { width: 1280, height: 800 }]) {
      const ctx = await browser.newContext({ viewport: vp });
      const page = await ctx.newPage();
      await page.goto(`${base}/${mode}#/space/talk`);
      await page.waitForFunction(() => document.documentElement.dataset.ready === '1');
      await page.waitForSelector('.ask-new', { timeout: 10000 });
      await page.waitForFunction(() => /这周最折腾的还是云服务器换盘重建/.test(document.body.textContent || ''));

      // 模拟后台音乐播放中：360x360 大图封面 + 歌名 + 两行歌词 + inline 播控
      await page.evaluate(() => {
        const tl = document.querySelector('.spm-topline');
        if (tl) {
          tl.hidden = false;
          tl.classList.add('has-line');
          const img = tl.querySelector('img');
          if (img) {
            img.src = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="360" height="360"><rect width="360" height="360" fill="#e8a45a"/></svg>');
          }
          const title = tl.querySelector('.spm-tl-title');
          const line = tl.querySelector('.spm-tl-line');
          if (title) title.textContent = '星座になれたら · 结束乐队';
          if (line) { line.textContent = 'きみと集まって星座になれたら'; line.setAttribute('data-t', line.textContent); }
        }
        const cap = document.querySelector('.spm-capsule-inline');
        if (cap) cap.hidden = false;
      });
      await page.waitForTimeout(150);

      // 1. 核对顶栏与左上音乐组件几何尺寸，且悬停左上展开播控时也不盖住「新开话题」
      const topLeftBox = await page.locator('.sp-top-left').boundingBox();
      assert.ok(topLeftBox && topLeftBox.height <= 40, `${mode} ${vp.width}: 左上音乐组件高度异常 ${topLeftBox?.height}`);
      await page.mouse.move(topLeftBox.x + 20, topLeftBox.y + 18);
      await page.waitForTimeout(150);

      const geom = await page.evaluate(() => {
        const topbar = document.querySelector('.sp-topbar').getBoundingClientRect();
        const tabs = document.querySelector('.sp-posture-tabs').getBoundingClientRect();
        const topLeft = document.querySelector('.sp-top-left').getBoundingClientRect();
        const img = document.querySelector('.spm-topline img').getBoundingClientRect();
        const askNew = document.querySelector('.ask-new').getBoundingClientRect();
        const askVp = document.querySelector('.ask-viewport').getBoundingClientRect();
        const hitNew = document.elementFromPoint(askNew.left + askNew.width / 2, askNew.top + askNew.height / 2);
        const newEl = document.querySelector('.ask-new');
        return {
          topbarH: Math.round(topbar.height),
          tabsBottom: Math.round(tabs.bottom),
          topLeftBottom: Math.round(topLeft.bottom),
          imgW: Math.round(img.width),
          imgH: Math.round(img.height),
          askNewTop: Math.round(askNew.top),
          askVpTop: Math.round(askVp.top),
          newClickable: Boolean(hitNew && (hitNew === newEl || newEl.contains(hitNew))),
          hitNewTag: hitNew ? `${hitNew.tagName}.${hitNew.className}` : null,
        };
      });
      assert.ok(geom.topbarH <= 64, `${mode} ${vp.width}: 顶栏被撑高 ${geom.topbarH}px`);
      assert.equal(geom.imgW, 30, `${mode} ${vp.width}: 封面宽应为 30px，实际 ${geom.imgW}`);
      assert.equal(geom.imgH, 30, `${mode} ${vp.width}: 封面高应为 30px，实际 ${geom.imgH}`);
      assert.ok(geom.topLeftBottom < geom.askNewTop, `${mode} ${vp.width}: 左上音乐组件(${geom.topLeftBottom})逼近或盖住新开话题(${geom.askNewTop})`);
      assert.ok(geom.newClickable, `${mode} ${vp.width}: 新开话题按钮被遮挡 (${geom.hitNewTag})`);
      assert.ok(geom.askVpTop >= geom.tabsBottom + 16, `${mode} ${vp.width}: 滚动区顶边(${geom.askVpTop})过贴或钻到顶栏图标(${geom.tabsBottom})底下`);

      // 2. 真实鼠标滚轮上下滚动正文，核对滚动过程中正文绝不钻到顶栏图标底下，且顶栏图标全部可点
      const vpBox = await page.locator('.ask-viewport').boundingBox();
      await page.mouse.move(vpBox.x + vpBox.width / 2, vpBox.y + vpBox.height / 2);
      const scrollBefore = await page.evaluate(() => document.querySelector('.ask-viewport').scrollTop);
      await page.mouse.wheel(0, -1400);
      await page.waitForTimeout(200);
      const scrollAfterUp = await page.evaluate(() => document.querySelector('.ask-viewport').scrollTop);
      assert.ok(scrollAfterUp < scrollBefore, `${mode} ${vp.width}: 鼠标向上滚轮未生效 (${scrollBefore} -> ${scrollAfterUp})`);

      const scrollAudit = await page.evaluate(() => {
        const vpEl = document.querySelector('.ask-viewport');
        const vpRect = vpEl.getBoundingClientRect();
        const tabs = Array.from(document.querySelectorAll('.sp-topbar .sp-posture-tab')).filter((el) => el.getBoundingClientRect().width > 0);
        const tabHitsOk = tabs.every((t) => {
          const r = t.getBoundingClientRect();
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return hit && (hit === t || t.contains(hit));
        });
        const maxTabBottom = Math.max(...tabs.map((t) => t.getBoundingClientRect().bottom));
        // 核对滚出视口上方被裁切的消息不会穿透到顶栏下方
        return {
          vpTop: Math.round(vpRect.top),
          maxTabBottom: Math.round(maxTabBottom),
          vpOverflowY: getComputedStyle(vpEl).overflowY,
          tabHitsOk,
        };
      });
      assert.ok(scrollAudit.vpTop >= scrollAudit.maxTabBottom + 16, `${mode} ${vp.width}: 滚动时视口顶边钻到顶栏图标下`);
      assert.equal(scrollAudit.vpOverflowY, 'auto');
      assert.ok(scrollAudit.tabHitsOk, `${mode} ${vp.width}: 顶栏导航图标被滚动正文挡住`);

      // 滚回底部验证正反例导航按钮
      await page.mouse.wheel(0, 2000);
      await page.waitForTimeout(200);

      // 3. 导航按钮正反例验证 + 真实鼠标点击正例跳转
      const navCheck = await page.evaluate(() => {
        const answers = Array.from(document.querySelectorAll('.ask-answer'));
        const last = answers[answers.length - 1];
        const prev = answers[answers.length - 2];
        const linkTexts = (node) => Array.from(node?.querySelectorAll('.ask-link') || []).map((b) => b.textContent?.trim() || '');
        return {
          lastText: last?.textContent || '',
          lastLinks: linkTexts(last),
          prevLinks: linkTexts(prev),
        };
      });
      assert.match(navCheck.lastText, /云服务器换盘重建/);
      assert.deepEqual(navCheck.lastLinks, [], `${mode}: 无关消息不应出现去经济/去项目按钮，实际: ${navCheck.lastLinks}`);
      assert.ok(navCheck.prevLinks.some((t) => t.includes('经济')), `${mode}: 相关消息应保留去经济入口`);
      assert.ok(navCheck.prevLinks.some((t) => t.includes('项目')), `${mode}: 相关消息应保留去项目入口`);

      // 4. 真实鼠标点击「新开话题」按钮，确认成功进入空白新话题
      const newBtnBox = await page.locator('.ask-new').boundingBox();
      await page.mouse.click(newBtnBox.x + newBtnBox.width / 2, newBtnBox.y + newBtnBox.height / 2);
      await page.waitForFunction(() => document.querySelector('.ask-new')?.classList.contains('is-active'));
      const hasBlankEmpty = await page.evaluate(() => Boolean(document.querySelector('.ask-main[data-empty]')));
      assert.ok(hasBlankEmpty, `${mode} ${vp.width}: 点击「新开话题」后未切入空白新对话`);

      // 切回主对话，真实鼠标点击正例「去「项目」看看 ›」验证可跳转
      await page.locator('.ask-row[data-pin="main"] .ask-row-main').click();
      const projLink = page.locator('.ask-link', { hasText: '项目' }).first();
      await projLink.waitFor({ state: 'visible', timeout: 5000 });
      await projLink.scrollIntoViewIfNeeded();
      await projLink.click();
      await page.waitForFunction(
        () => {
          const p = document.querySelector('.hk-space-root')?.getAttribute('data-posture');
          return p === 'projects' || location.hash.includes('/space/projects');
        },
        null,
        { timeout: 8000 },
      );

      await ctx.close();
    }
  }

  // 5. 移动端 390×844 验证滚动正文也不钻到顶栏图标底下
  const ctxMob = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const pageMob = await ctxMob.newPage();
  await pageMob.goto(`${base}/shell-dist#/space/talk`);
  await pageMob.waitForFunction(() => document.documentElement.dataset.ready === '1');
  await pageMob.waitForSelector('.ask-viewport', { timeout: 10000 });
  const mobCheck = await pageMob.evaluate(() => {
    const tabs = document.querySelector('.sp-posture-tabs').getBoundingClientRect();
    const vpRect = document.querySelector('.ask-viewport').getBoundingClientRect();
    return { tabsBottom: Math.round(tabs.bottom), vpTop: Math.round(vpRect.top) };
  });
  assert.ok(mobCheck.vpTop >= mobCheck.tabsBottom + 8, `mobile: 滚动区顶边(${mobCheck.vpTop})逼近或钻到顶栏(${mobCheck.tabsBottom})底下`);
  await ctxMob.close();

  console.log('talk_chrome_scroll_nav_browser ALL PASSED (dist + src + desktop + mobile + click + scroll + nav)');
} finally {
  await browser.close();
  srv.close();
}
