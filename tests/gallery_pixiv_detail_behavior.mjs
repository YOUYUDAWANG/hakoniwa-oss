import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createRequire} from 'node:module';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const staticDir = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:37219';
const galleryEntry = process.env.GALLERY_ENTRY || '/static/space/wallpaper-picker.js';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-gallery.css">
<div id="toast-host" popover="manual"></div>
<script type="module">
import { createGalleryView } from ${JSON.stringify(galleryEntry)};
const view = createGalleryView();
document.body.append(view.root);
view.reveal();
window.galleryFixture = view;
</script>`;

const makeArt = (id, name, extra = {}) => ({
  id: String(id), source: 'pixiv', type: 'illust', name,
  src: `/synthetic/${id}.svg`, full: `/synthetic/${id}.svg`, regular: `/synthetic/${id}.svg`,
  w: 600, h: 800, pages: 1, author: '虹夏画师', author_id: '77',
  author_avatar: '/synthetic/avatar.svg', author_followed: false,
  caption: '第一行作品简介\n第二行画师留言\n第三行说明\n第四行超长简介内容展开测试。'.repeat(2),
  tags: ['ぼっち・ざ・ろっく!', '伊地知虹夏'],
  tag_items: [
    { name: 'ぼっち・ざ・ろっく!', translated: '孤独摇滚' },
    { name: '伊地知虹夏', translated: '' },
  ],
  ...extra,
});

const browser = process.env.GALLERY_WEBKIT
  ? await createRequire(import.meta.url)('playwright-core').webkit.launch()
  : await launchChromium();
try {
  const page = await browser.newPage({ viewport: { width: Number(process.env.GALLERY_WIDTH || 1280), height: 840 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(6000);
  const errors = [];
  const followCalls = [];
  const searchQueries = [];
  let recFetches = 0;
  let relatedPageCalls = 0;
  const detailOrder = Boolean(process.env.GALLERY_DETAIL_ORDER);
  let showAuthor, finishBannerFollow, holdProfile = detailOrder, oldFollow = false;
  const profile = new Promise(resolve => { showAuthor = resolve; });
  const bannerFollowResponse = new Promise(resolve => { finishBannerFollow = resolve; });
  page.on('pageerror', (e) => errors.push(e.message));

  await page.route('**/*', async (route) => {
    const req = route.request();
    const u = new URL(req.url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (u.pathname.startsWith('/synthetic/')) {
      return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="800"><rect width="600" height="800" fill="#526072"/></svg>' });
    }
    if (u.pathname === '/api/gallery/sources') return route.fulfill({ json: { pixiv: { connected: true }, pinterest: { connected: false } } });
    if (u.pathname === '/api/atelier/static-walls') return route.fulfill({ json: { paths: [] } });
    if (u.pathname === '/api/gallery/author') {
      if (holdProfile) await profile;
      return route.fulfill({ json: { ok: true, author: { id: '77', name: '虹夏画师', avatar: '/synthetic/avatar.svg', followed: holdProfile && process.env.GALLERY_PROFILE_ORDER ? oldFollow : false, comment: '日常画二次元插画', total_illusts: 15, total_manga: 2 } } });
    }
    if (u.pathname === '/api/gallery/follow' && req.method() === 'POST') {
      const body = JSON.parse(req.postData() || '{}');
      followCalls.push(body);
      if (followCalls.length === 2) await bannerFollowResponse;
      return route.fulfill({ json: { ok: true, followed: Boolean(body.follow) } });
    }
    if (u.pathname === '/api/gallery/feed') {
      const feed = u.searchParams.get('feed');
      if (feed === 'recommended') {
        recFetches += 1;
        return route.fulfill({ json: { items: [makeArt(101, '主推作品甲'), makeArt(102, '主推作品乙')], next: '' } });
      }
      if (feed === 'author') {
        const mode = u.searchParams.get('mode') || 'all';
        return route.fulfill({ json: { items: [makeArt(301, `画师作品(${mode})`), makeArt(302, '画师另一作')], next: '' } });
      }
      if (feed === 'related') {
        relatedPageCalls += 1;
        const id = u.searchParams.get('id');
        const next = u.searchParams.get('next');
        if (next === 'rel-page-2') {
          return route.fulfill({ json: { items: [makeArt(503, '第二页相似图')], next: '' } });
        }
        if (id === '501') {
          return route.fulfill({ json: { items: [makeArt(601, '二层相似图')], next: '' } });
        }
        return route.fulfill({ json: { items: [makeArt(501, '相似作品一', { author: '另一画师', author_id: '88' }), makeArt(502, '相似作品二')], next: 'rel-page-2' } });
      }
      if (feed === 'search') {
        searchQueries.push({ q: u.searchParams.get('q'), target: u.searchParams.get('target') });
        return route.fulfill({ json: { items: [makeArt(701, '标签搜索结果')], next: '' } });
      }
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({ json: { ok: true, prefs: {} } });
    if (u.pathname.startsWith('/static/')) {
      const f = path.resolve(staticDir, u.pathname.slice('/static/'.length));
      if (f.startsWith(staticDir) && fs.existsSync(f)) {
        return route.fulfill({ contentType: f.endsWith('.css') ? 'text/css' : 'text/javascript', body: fs.readFileSync(f, 'utf8') });
      }
    }
    return route.fulfill({ status: 404 });
  });

  await page.goto(base);
  await page.getByRole('button', { name: 'pixiv', exact: true }).click();
  await page.getByRole('listitem', { name: /主推作品甲/ }).click();

  // 1) 按 I 展开一体化详情：验证画师行、关注、折叠简介、双语标签、同画师作品、多列相似瀑布流
  await page.getByRole('button', { name: '信息（I）' }).click();
  const detail = page.locator('.gx-detail');
  await detail.getByText('孤独摇滚').waitFor();
  await detail.getByText('展开简介').click();
  await detail.getByText('收起').waitFor();
  if (detailOrder) {
    const follow = detail.locator('.gx-follow-btn');
    await follow.click();
    await page.waitForFunction(() => document.querySelector('.gx-detail .gx-follow-btn')?.textContent === '已关注');
    showAuthor();
    await detail.locator('.gx-author-thumb').first().waitFor();
    assert.equal(await follow.textContent(), '已关注', 'late detail profile cannot undo confirmed follow');
    assert.equal(followCalls.length, 1);
    assert.deepEqual(errors, []);
    console.log('GALLERY_DETAIL_FOLLOW_ORDER_OK');
  } else {
    await detail.locator('.gx-author-thumb').first().waitFor();
    await detail.getByRole('button', { name: '相似作品一', exact: true }).waitFor();

    // 2) 一键关注画师
    const followBtn = detail.locator('.gx-follow-btn');
    await followBtn.click();
    await page.waitForFunction(() => document.querySelector('.gx-detail .gx-follow-btn')?.textContent === '已关注');
    assert.equal(followCalls.length, 1);
    assert.equal(followCalls[0].author_id, '77');
    assert.equal(followCalls[0].follow, true);

    // 3) 大图内压栈钻入相似作品 → 顶栏显示「上一张 (1)」和「回网格」，按 Esc 退回上一张不丢原图
    await detail.getByRole('button', { name: '相似作品一', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('.gx-vtitle')?.textContent?.includes('相似作品一'));
    assert.equal((await page.locator('.gx-back').innerText()).trim(), '上一张 (1)');
    assert.equal(await page.locator('.gx-back-grid').isVisible(), true);
    // 钻入后按 Esc 退回「主推作品甲」
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => document.querySelector('.gx-vtitle')?.textContent?.includes('主推作品甲'));
    assert.equal(await page.locator('.gx-back-grid').isVisible(), false);

    // 4) 单击双语标签 → exact 精确搜 + 顶栏出现「返回推荐」→ 点返回无重新请求恢复原流
    const beforeRec = recFetches;
    await detail.locator('.gx-tag').first().click();
    await page.getByRole('listitem', { name: /标签搜索结果/ }).waitFor();
    assert.equal(searchQueries[0].q, 'ぼっち・ざ・ろっく!');
    assert.equal(searchQueries[0].target, 'exact');
    const feedBack = page.locator('.gx-feed-back');
    await feedBack.waitFor({ state: 'visible' });
    await feedBack.click();
    await page.getByRole('listitem', { name: /主推作品甲/ }).waitFor();
    assert.equal(recFetches, beforeRec, '返回上一流应直接恢复快照，不重复请求推荐流');

    // 5) 点画师名进入画师主页流 + 切漫画模式 + 点返回退回推荐流
    await page.getByRole('listitem', { name: /主推作品甲/ }).click();
    await page.getByRole('button', { name: '信息（I）' }).click();
    holdProfile = true;
    await detail.locator('.gx-author-btn').click();
    await page.locator('.gx-author-banner h2', { hasText: '虹夏画师' }).waitFor();
    await page.getByRole('listitem', { name: /画师作品\(all\)/ }).waitFor();
    const mangaMode = page.locator('.gx-author-banner-modes').getByRole('button', { name: '漫画' });
    await mangaMode.focus();
    await page.keyboard.press('Enter');
    await page.getByRole('listitem', { name: /画师作品\(manga\)/ }).waitFor();
    assert.ok(await mangaMode.evaluate(node => document.activeElement === node), 'switching the author archive keeps keyboard focus');
    assert.equal(await mangaMode.getAttribute('aria-pressed'), 'true');
    if (process.env.GALLERY_PROFILE_ORDER) {
      const profileFollow = page.locator('.gx-author-banner .gx-follow-btn');
      oldFollow = (await profileFollow.textContent()) === '已关注';
      await profileFollow.focus();
      await page.keyboard.press('Enter');
      finishBannerFollow();
      await page.waitForFunction(() => document.querySelector('.gx-author-banner .gx-follow-btn')?.getAttribute('aria-disabled') === 'false');
      assert.equal((await profileFollow.textContent()) === '已关注',!oldFollow,'confirmed synthetic follow result');
      showAuthor();
      await page.locator('.gx-author-banner').getByText('日常画二次元插画').waitFor();
      assert.equal((await profileFollow.textContent()) === '已关注',!oldFollow,'an older in-flight profile cannot undo the confirmed follow');
    } else {
      const modeNode = await mangaMode.elementHandle();
      showAuthor();
      await page.locator('.gx-author-banner').getByText('日常画二次元插画').waitFor();
      assert.ok(await mangaMode.evaluate((node, old) => node === old && document.activeElement === old, modeNode),
        'late author data updates the profile without replacing or stealing the current control');
      const bannerFollow = page.locator('.gx-author-banner .gx-follow-btn');
      await bannerFollow.focus();
      await page.keyboard.press('Enter');
      await page.keyboard.press('Enter');
      assert.equal(await bannerFollow.getAttribute('aria-disabled'), 'true');
      assert.ok(await bannerFollow.evaluate(node => document.activeElement === node), 'pending follow keeps the keyboard position');
      finishBannerFollow();
      await page.waitForFunction(() => document.querySelector('.gx-author-banner .gx-follow-btn')?.getAttribute('aria-disabled') === 'false');
      assert.equal(followCalls.length, 2, 'repeated Enter submits only one additional synthetic follow');
      assert.ok(await bannerFollow.evaluate(node => document.activeElement === node), 'follow result does not move focus');
    }
    await page.locator('.gx-feed-back').click();
    await page.getByRole('listitem', { name: /主推作品甲/ }).waitFor();

    assert.deepEqual(errors, []);
    console.log('GALLERY_PIXIV_DETAIL_BEHAVIOR OK', { relatedPageCalls, followCalls: followCalls.length });
  }
} finally {
  await browser.close();
}
