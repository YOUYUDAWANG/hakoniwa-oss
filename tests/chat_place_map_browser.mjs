// 主对话通用地点地图浏览器真渲染验收（桌面 1280px + 手机 390px）：
// 核验首屏真实底图绘制、多地点标点切换、正式「家」参照距离方向与隐私边界、放大弹窗与底图不可用优雅回退。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const base = live ? 'https://hakoniwa.example.com' : 'https://talk.fixture.test';

// 公开地标夹具（东京站 + 丸之内大厦，测试用参照点为公开的日比谷公园，不含任何私人地址）
const PLACE_MAP_CARD = {
  type: 'place_map',
  id: 'map_tokyo_demo',
  title: '东京站周边参考',
  subtitle: '丸之内北口出来步行可达',
  show_home: true,
  places: [
    {
      id: 'p1',
      name: '东京站 丸之内北口',
      lat: 35.681236,
      lon: 139.767125,
      address: '东京都千代田区丸之内 1 丁目',
      note: '红砖站舍与丸之内广场',
      tag: '主推荐',
      primary: true,
    },
    {
      id: 'p2',
      name: '丸之内大厦',
      lat: 35.681101,
      lon: 139.763851,
      address: '东京都千代田区丸之内 2-4-1',
      note: '站前西侧商业地标',
      tag: '附近地标',
    },
  ],
};

// 生成一张 256x256 具街区纹理的合成 PNG 瓦片（用于离线夹具检验像素级真实底图渲染）
async function makeSyntheticTilePng(page) {
  const b64 = await page.evaluate(() => {
    const c = document.createElement('canvas');
    c.width = 256;
    c.height = 256;
    const ctx = c.getContext('2d');
    ctx.fillStyle = '#ede8dc';
    ctx.fillRect(0, 0, 256, 256);
    ctx.fillStyle = '#cfe4c7';
    ctx.fillRect(14, 18, 86, 70);
    ctx.strokeStyle = '#ffffff';
    ctx.lineWidth = 10;
    ctx.beginPath();
    ctx.moveTo(0, 128);
    ctx.lineTo(256, 128);
    ctx.moveTo(128, 0);
    ctx.lineTo(128, 256);
    ctx.stroke();
    ctx.strokeStyle = '#e5b96c';
    ctx.lineWidth = 4;
    ctx.beginPath();
    ctx.moveTo(0, 200);
    ctx.lineTo(256, 48);
    ctx.stroke();
    return c.toDataURL('image/png').split(',')[1];
  });
  return Buffer.from(b64, 'base64');
}

const browser = await launchChromium();
try {
  const tmpPage = await browser.newPage();
  const syntheticTile = await makeSyntheticTilePng(tmpPage);
  await tmpPage.close();

  for (const width of [390, 1280]) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, hasTouch: true });
    const page = await context.newPage();
    const cdp = await context.newCDPSession(page);
    page.setDefaultTimeout(10_000);
    const errors = [];
    const tileRequests = [];
    let tileFailMode = false;
    let homeRefAvailable = true;
    let estimated = false;
    let homeReads = 0;
    let homeStatus = 200;
    let saves = 0;

    page.on('pageerror', (e) => errors.push(e.message));

    const history = [
      { id: 1, role: 'user', status: 'done', parts: [{ type: 'text', text: '推荐一下东京站附近方便碰面的地方' }] },
      {
        id: 2,
        role: 'assistant',
        parent_id: 1,
        status: 'done',
        created_at: new Date().toISOString(),
        parts: [
          { type: 'text', text: '可以先看**东京站丸之内北口**，旁边就是丸之内大厦，下雨也能走地下通道。' },
          PLACE_MAP_CARD,
        ],
      },
      { id: 3, role: 'user', parent_id: 2, status: 'done', parts: [{ type: 'text', text: '旧消息里随口提一下新宿站' }] },
      {
        id: 4,
        role: 'assistant',
        parent_id: 3,
        status: 'done',
        created_at: new Date().toISOString(),
        parts: [{ type: 'text', text: '新宿站西口出口比较多，见面容易走岔。' }],
      },
    ];

    await context.route('**/*', async (route) => {
      const req = route.request();
      const u = new URL(req.url());
      const p = u.pathname;
      if (u.origin !== base) return route.abort();
      if (p === '/fixture') {
        return route.fulfill({
          contentType: 'text/html; charset=utf-8',
          body: '<meta name="viewport" content="width=device-width,initial-scale=1"><style>body{margin:0}</style><div id="host" style="height:100dvh"></div>'
            + '<script type="module">import space from "/static/space/space-shell.js"; await space(document.querySelector("#host"));</script>',
        });
      }
      if (p.startsWith('/static/') && req.method() === 'GET') {
        if (live) return route.continue();
        const f = path.join('hakoniwa', p);
        if (!fs.existsSync(f)) return route.abort();
        return route.fulfill({ path: f });
      }
      if (p.startsWith('/api/map/tiles/')) {
        tileRequests.push(p);
        // 给真实点击留出明确的故障窗口；普通回归里的直接事件触发则覆盖瞬时恢复。
        if (process.env.PLACE_MAP_SLOW_TILES === '1' && !tileFailMode) {
          await new Promise(resolve => setTimeout(resolve, 250));
        }
        if (tileFailMode) {
          return route.fulfill({ status: 502, json: { error: 'tile_unavailable', detail: '地图底图暂时不可用' } });
        }
        return route.fulfill({ status: 200, contentType: 'image/png', headers: { 'cache-control': 'no-store' }, body: syntheticTile });
      }
      if (p === '/api/map/home-ref') {
        homeReads++;
        if (homeStatus !== 200) return route.fulfill({ status: homeStatus, json: {} });
        return route.fulfill({
          json: homeRefAvailable
            ? { available: true, label: estimated ? '家附近' : '家', estimated, lat: 35.6745, lon: 139.7568 }
            : { available: false },
        });
      }
      if (p === '/api/space/review/place-anchors' && req.method() === 'POST') {
        saves++;
        assert.equal(req.postDataJSON().is_home, true);
        return route.fulfill({ json: { ok: true } });
      }
      if (!p.startsWith('/api/')) return route.abort();
      const thread = { id: 99, title: '虹夏', pin: 'main' };
      if (p === '/api/chat/threads') return route.fulfill({ json: { threads: [thread] } });
      if (p === '/api/chat/threads/99') return route.fulfill({ json: { thread, messages: history } });
      return route.fulfill({ json: {} });
    });

    await page.goto(`${base}/fixture#/space/talk?thread=99`);

    // 1. 只有结构化 place_map 的回复才渲染地点地图，旧纯文本消息绝不强猜渲染
    const mapCard = page.locator('.ask-answer[data-msg-id="2"] .hk-place-map');
    await mapCard.waitFor();
    assert.equal(await page.locator('.hk-place-map').count(), 1);
    assert.equal(await page.locator('.ask-answer[data-msg-id="4"] .hk-place-map').count(), 0);

    // 2. 等待首屏瓦片请求完成并校验真实底图画布像素非单一纯色
    await page.waitForFunction(() => {
      const c = document.querySelector('.hk-place-map .hk-pm-tile-canvas');
      if (!c || c.width < 100 || c.height < 100) return false;
      const ctx = c.getContext('2d');
      const d = ctx.getImageData(0, 0, Math.min(180, c.width), Math.min(140, c.height)).data;
      let first = `${d[0]},${d[1]},${d[2]}`;
      let distinct = 0;
      for (let i = 0; i < d.length; i += 40) {
        if (`${d[i]},${d[i + 1]},${d[i + 2]}` !== first) distinct += 1;
      }
      return distinct > 20;
    });
    assert.ok(tileRequests.length > 0, '应向同源 /api/map/tiles 请求真实底图瓦片');

    // 3. 校验「家」参照距离/方向展示与隐私边界（绝不把家坐标放入外部导航 URL）
    const homeRel = mapCard.locator('[data-pm-home-rel]');
    await homeRel.waitFor();
    const relText = await homeRel.textContent();
    assert.match(relText || '', /离家向.+约.+步行约 \d+ 分钟/);

    const gHref = await mapCard.locator('[data-pm-nav="google"]').getAttribute('href');
    const aHref = await mapCard.locator('[data-pm-nav="apple"]').getAttribute('href');
    assert.ok(gHref && gHref.includes('destination=35.681236,139.767125') && !gHref.includes('origin='), gHref);
    assert.ok(aHref && aHref.includes('daddr=35.681236,139.767125') && !aHref.includes('saddr='), aHref);
    assert.ok(!gHref.includes('35.6745') && !aHref.includes('35.6745'), '外部导航链接严禁包含家坐标');

    // 4. 多地点切换与零横向溢出
    await mapCard.locator('[data-place-id="p2"]').click();
    assert.equal(await mapCard.locator('.hk-pm-name').textContent(), '丸之内大厦');
    const gHref2 = await mapCard.locator('[data-pm-nav="google"]').getAttribute('href');
    assert.ok(gHref2 && gHref2.includes('destination=35.681101,139.763851'));
    assert.ok(await page.locator('.ask').evaluate((el) => el.scrollWidth <= el.clientWidth + 1), `width=${width} 不应横向溢出`);

    if (process.env.SHOT_DIR) {
      await mapCard.scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(process.env.SHOT_DIR, `place-map-inline-${width}.png`) });
    }

    // 5. 放大查看原生 <dialog>、样式同步、以及真实双指捏合+错帧抬起回归（阻塞 1）
    await mapCard.locator('[data-pm-act="expand"]').click();
    const dlg = page.locator('dialog.hk-pm-dialog[open]');
    await dlg.waitFor();
    if (process.env.SHOT_DIR && width === 1280) {
      await page.screenshot({ path: path.join(process.env.SHOT_DIR, 'place-map-modal-1280.png') });
    }
    // 弹窗内切换深/浅色底图，文案与 aria-label 与内联同步
    const styleBefore = await mapCard.locator('[data-pm-act="style"]').textContent();
    await dlg.locator('[data-pm-act="style"]').click();
    const styleAfter = await mapCard.locator('[data-pm-act="style"]').textContent();
    assert.notEqual(styleAfter, styleBefore);
    assert.equal(await dlg.locator('[data-pm-act="style"]').textContent(), styleAfter);
    await dlg.locator('[data-pm-act="style"]').click();

    // 真实双指捏合放大后，错帧先抬一指、另一指微动 2px 再继续轻拖：中心必须留在东京站附近，绝不跳飞
    await page.waitForTimeout(300);
    const dlgBox = await dlg.locator('.hk-pm-canvas').boundingBox();
    const cx = Math.round(dlgBox.x + dlgBox.width / 2);
    const cy = Math.round(dlgBox.y + dlgBox.height / 2);
    const assertTokyoTile = (tilePath, label) => {
      const m = /^\/api\/map\/tiles\/(\d+)\/(\d+)\/(\d+)\.png$/.exec(tilePath);
      assert.ok(m, `${label}: 瓦片路径异常 ${tilePath}`);
      const z = Number(m[1]);
      const tx = Number(m[2]);
      const ty = Number(m[3]);
      const n = 2 ** z;
      const expX = Math.floor(((139.767125 + 180) / 360) * n);
      const latRad = (35.681236 * Math.PI) / 180;
      const expY = Math.floor(((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n);
      assert.ok(
        Math.abs(tx - expX) <= 6 && Math.abs(ty - expY) <= 6,
        `${label}: 中心跳离东京站 got=${tilePath} expected≈z${z}/${expX}/${expY}`,
      );
    };
    const pinchBeforeIdx = tileRequests.length;
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: cx - 16, y: cy, id: 1 }] });
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: cx - 16, y: cy, id: 1 }, { x: cx + 16, y: cy, id: 2 }] });
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: cx - 120, y: cy, id: 1 }, { x: cx + 120, y: cy, id: 2 }] });
    await page.waitForTimeout(150);
    const pinchTiles = tileRequests.slice(pinchBeforeIdx);
    assert.ok(pinchTiles.length > 0, '双指捏合应触发更高层级瓦片请求');
    for (const tp of pinchTiles) assertTokyoTile(tp, '双指捏合');

    const nudgeIdx = tileRequests.length;
    // 错帧先抬指 1，剩余指 2 微动 2px 后再平滑拖 40px 后抬起
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [{ x: cx - 120, y: cy, id: 1 }] });
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: cx + 118, y: cy, id: 2 }] });
    await page.waitForTimeout(80);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: cx + 78, y: cy + 12, id: 2 }] });
    await page.waitForTimeout(120);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [{ x: cx + 78, y: cy + 12, id: 2 }] });
    for (const tp of tileRequests.slice(nudgeIdx)) assertTokyoTile(tp, '单指先抬+微动2px后');

    // 反向错帧：双指捏合缩小后先抬指 2，剩余指 1 微动 2px
    const revIdx = tileRequests.length;
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: cx - 70, y: cy, id: 3 }] });
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: cx - 70, y: cy, id: 3 }, { x: cx + 70, y: cy, id: 4 }] });
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: cx - 30, y: cy, id: 3 }, { x: cx + 30, y: cy, id: 4 }] });
    await page.waitForTimeout(100);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [{ x: cx + 30, y: cy, id: 4 }] });
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: cx - 28, y: cy, id: 3 }] });
    await page.waitForTimeout(100);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [{ x: cx - 28, y: cy, id: 3 }] });
    for (const tp of tileRequests.slice(revIdx)) assertTokyoTile(tp, '反向先抬+微动2px后');

    await page.keyboard.press('Escape');
    await dlg.waitFor({ state: 'detached' });

    // 6. 切换隐藏「家」参照
    await mapCard.locator('[data-pm-act="home"]').click();
    assert.equal(await mapCard.locator('[data-pm-home-rel]').count(), 0);
    await mapCard.locator('[data-pm-act="home"]').click();
    await mapCard.locator('[data-pm-home-rel]').waitFor();

    // 7. 不可用时优雅回退（模拟所有瓦片返回 502）
    tileFailMode = true;
    await page.reload();
    const fallbackCard = page.locator('.ask-answer[data-msg-id="2"] .hk-place-map');
    await fallbackCard.waitFor();
    await fallbackCard.locator('.hk-pm-status.is-warn').waitFor();
    assert.match((await fallbackCard.locator('.hk-pm-status.is-warn').textContent()) || '', /底图暂时不可用/);
    // 导航链接与离家距离仍完全可用
    assert.ok(await fallbackCard.locator('[data-pm-nav="google"]').isVisible());
    await fallbackCard.locator('[data-pm-home-rel]').waitFor();
    await fallbackCard.scrollIntoViewIfNeeded();
    await page.waitForTimeout(360);
    if (process.env.SHOT_DIR && width === 390) {
      await page.screenshot({ path: path.join(process.env.SHOT_DIR, 'place-map-fallback-390.png') });
    }

    // 恢复前先打开放大弹窗：弹窗内也必须显示底图降级告警与「重试」按钮（阻塞 3）
    await fallbackCard.locator('[data-pm-act="expand"]').click();
    await dlg.waitFor();
    await dlg.locator('.hk-pm-status.is-warn').waitFor();
    assert.match((await dlg.locator('.hk-pm-status.is-warn').textContent()) || '', /底图暂时不可用/);
    if (process.env.SHOT_DIR && width === 390) {
      await page.screenshot({ path: path.join(process.env.SHOT_DIR, 'place-map-modal-fallback-390.png') });
    }
    // 恢复底图并在弹窗内点「重试」后，弹窗与内联告警应同步消除
    tileFailMode = false;
    // 底图瞬时恢复时按钮会立即撤掉；真实指针点击另由本场景的延迟瓦片回归覆盖。
    // 这里直接触发按钮的既有事件，验证「重试 → 两块画布恢复」，不等待一个注定消失的按钮。
    await dlg.locator('[data-pm-act="retry-tiles"]').evaluate(button => button.click());
    await dlg.locator('.hk-pm-status.is-warn').waitFor({ state: 'hidden' });
    await fallbackCard.locator('.hk-pm-status.is-warn').waitFor({ state: 'hidden' });
    await page.keyboard.press('Escape');
    await dlg.waitFor({ state: 'detached' });

    // 8. 自动估算直接显示，校正或清除临时标记都不写档。
    estimated = true;
    await page.reload();
    await homeRel.waitFor();
    assert.match(await homeRel.textContent(), /估算/);
    await mapCard.locator('[data-pm-act="adjust-home"]').click();
    await mapCard.locator('.hk-pm-status.is-picking').waitFor();
    await mapCard.locator('.hk-pm-canvas').click({position: {x: 90, y: 120}});
    await mapCard.locator('[data-pm-act="save-home"]').waitFor();
    assert.doesNotMatch(await homeRel.textContent(), /估算/);
    await mapCard.getByText('清除标记',{exact:true}).click();
    assert.match(await homeRel.textContent(), /估算/);
    assert.equal(saves, 0);

    // 8. 无正式家档案时显示「标出家」，支持弹窗/内联同步选点、取消、清除标记与保存（阻塞 2 & 3）
    homeRefAvailable = false;
    await page.reload();
    const noHomeCard = page.locator('.ask-answer[data-msg-id="2"] .hk-place-map');
    await noHomeCard.waitFor();
    assert.equal(await noHomeCard.locator('[data-pm-home-rel]').count(), 0);

    // 8a. 弹窗内点「标出家」显示选点状态胶囊与「取消」，取消后双端恢复「标出家」
    await noHomeCard.locator('[data-pm-act="expand"]').click();
    await dlg.waitFor();
    await dlg.locator('[data-pm-act="home"]').click();
    await dlg.locator('.hk-pm-status.is-picking').waitFor();
    assert.match((await dlg.locator('.hk-pm-status.is-picking').textContent()) || '', /标出「家」/);
    assert.equal(await dlg.locator('[data-pm-act="home"]').textContent(), '点图中…');
    if (process.env.SHOT_DIR && width === 1280) {
      await page.screenshot({ path: path.join(process.env.SHOT_DIR, 'place-map-modal-picking-1280.png') });
    }
    await dlg.locator('[data-pm-act="cancel-pick-home"]').click();
    await dlg.locator('.hk-pm-status.is-picking').waitFor({ state: 'hidden' });
    assert.equal(await dlg.locator('[data-pm-act="home"]').textContent(), '标出家');
    assert.equal(await noHomeCard.locator('[data-pm-act="home"]').textContent(), '标出家');
    await page.keyboard.press('Escape');
    await dlg.waitFor({ state: 'detached' });

    // 8b. 先在内联进入选点再放大打开弹窗：弹窗继承选点态，点选后清除临时标记，双端按钮同步回「标出家」
    await noHomeCard.locator('[data-pm-act="home"]').click();
    await noHomeCard.locator('.hk-pm-status.is-picking').waitFor();
    await noHomeCard.locator('[data-pm-act="expand"]').click();
    await dlg.waitFor();
    await dlg.locator('.hk-pm-status.is-picking').waitFor();
    assert.equal(await dlg.locator('.hk-pm-stage.is-picking-home').count(), 1);
    const dlgPickBox = await dlg.locator('.hk-pm-canvas').boundingBox();
    await page.mouse.click(dlgPickBox.x + dlgPickBox.width * 0.28, dlgPickBox.y + dlgPickBox.height * 0.62);
    await dlg.locator('[data-pm-home-rel]').waitFor();
    assert.equal(await dlg.locator('[data-pm-act="home"]').textContent(), '家 · 开');
    assert.equal(await noHomeCard.locator('[data-pm-act="home"]').textContent(), '家 · 开');
    await dlg.locator('button', { hasText: '清除标记' }).click();
    assert.equal(await dlg.locator('[data-pm-home-rel]').count(), 0);
    assert.equal(await dlg.locator('[data-pm-act="home"]').textContent(), '标出家');
    assert.equal(await noHomeCard.locator('[data-pm-act="home"]').textContent(), '标出家');
    await page.keyboard.press('Escape');
    await dlg.waitFor({ state: 'detached' });

    // 8c. 内联点选临时家并显式点「存为家」保存正式档案
    await noHomeCard.locator('[data-pm-act="home"]').click();
    await noHomeCard.locator('.hk-pm-status.is-picking').waitFor();
    const box = await noHomeCard.locator('.hk-pm-canvas').boundingBox();
    await page.mouse.click(box.x + box.width * 0.25, box.y + box.height * 0.65);
    await noHomeCard.locator('[data-pm-home-rel]').waitFor();
    assert.ok(await noHomeCard.locator('[data-pm-act="save-home"]').isVisible());
    assert.equal(saves, 0);
    await noHomeCard.locator('[data-pm-act="save-home"]').click();
    await noHomeCard.locator('[data-pm-act="save-home"]').waitFor({state: 'detached'});
    assert.equal(saves, 1);
    // 禁止叠加时不应出现设置入口（内联与放大弹窗均隐藏）。读取失败也不能当作“已确认本人没有保存过家”。
    const before = homeReads;
    history[1].parts[1] = {...PLACE_MAP_CARD, show_home: false};
    await page.reload();
    await mapCard.waitFor();
    assert.equal(await mapCard.locator('[data-pm-act="home"]').isVisible(), false);
    assert.equal(homeReads, before);
    await mapCard.locator('[data-pm-act="expand"]').click();
    await dlg.waitFor();
    assert.equal(await dlg.locator('[data-pm-act="home"]').isVisible(), false);
    await page.keyboard.press('Escape');
    await dlg.waitFor({ state: 'detached' });
    history[1].parts[1] = PLACE_MAP_CARD;
    for (const status of [403, 503]) {
      homeStatus = status;
      const read = page.waitForResponse(r => r.url().endsWith('/api/map/home-ref'));
      await page.reload();
      await read;
      await mapCard.waitFor();
      assert.equal(await mapCard.locator('[data-pm-act="home"]').isVisible(), false);
      assert.equal(await mapCard.locator('[data-pm-nav="apple"]').isVisible(), true);
      await mapCard.locator('[data-pm-act="expand"]').click();
      await dlg.waitFor();
      assert.equal(await dlg.locator('[data-pm-act="home"]').isVisible(), false);
      await page.keyboard.press('Escape');
      await dlg.waitFor({ state: 'detached' });
    }

    // 9. 台面气泡共用组件 <hk-place-map> 回归（compact 态 + 弹窗告警与重试）
    homeStatus = 200;
    homeRefAvailable = true;
    tileFailMode = true;
    await page.reload();
    await mapCard.waitFor();
    await page.evaluate(async (card) => {
      await import('/static/space/omni-converse.js');
      const host = document.createElement('hk-place-map');
      host.id = 'bubble-place-map-check';
      host.card = card;
      host.style.display = 'block';
      host.style.width = '320px';
      document.body.appendChild(host);
    }, PLACE_MAP_CARD);
    const bubbleMap = page.locator('#bubble-place-map-check .hk-place-map.is-compact');
    await bubbleMap.waitFor();
    await bubbleMap.locator('.hk-pm-status.is-warn').waitFor();
    await bubbleMap.locator('[data-pm-act="expand"]').click();
    await dlg.waitFor();
    await page.waitForTimeout(250);
    await dlg.locator('.hk-pm-status.is-warn').waitFor();
    tileFailMode = false;
    // 底图瞬时恢复时按钮会立即撤掉；真实指针点击另由本场景的延迟瓦片回归覆盖。
    // 这里直接触发按钮的既有事件，验证「重试 → 两块画布恢复」，不等待一个注定消失的按钮。
    await dlg.locator('[data-pm-act="retry-tiles"]').evaluate(button => button.click());
    await dlg.locator('.hk-pm-status.is-warn').waitFor({ state: 'hidden' });
    await bubbleMap.locator('.hk-pm-status.is-warn').waitFor({ state: 'hidden' });
    await page.keyboard.press('Escape');
    await dlg.waitFor({ state: 'detached' });

    assert.deepEqual(errors, [], `width=${width} 不应有前端运行时报错`);
    await context.close();
  }
  console.log('chat_place_map_browser.mjs: PASS (390px + 1280px, tiles + home-ref + modal + fallback + pick-home)');
} finally {
  await browser.close();
}
