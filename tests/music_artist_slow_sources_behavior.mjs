import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:30728';
const stageEntry = process.env.ARTIST_STAGE_MODULE || '/static/space/music-stage-view.js';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-music.css">
<style>body{margin:0}.hk-space-root{height:100vh}.spm-root{height:100%}</style>
<main class="hk-space-root" data-posture="music"></main><div id="toast-host" popover="manual"></div>
<script type="module">
import {createMusicStageView} from '${stageEntry}';
import {musicPlayer} from '/static/views/os-music.js';
const stage = createMusicStageView({});
document.querySelector('main').append(stage.root); stage.reveal();
window.musicShortcutCount = 0;
musicPlayer.has = () => true;
musicPlayer.toggle = musicPlayer.command = () => { window.musicShortcutCount++; };
</script>`;
const browser = await launchChromium();
try {
  for (const width of [320, 390, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 720 } });
    page.setDefaultTimeout(4000);
    const errors = [], unexpected = [], heroRequests = [];
    page.on('pageerror', error => errors.push(error.message));
    let startCatalog, finishCatalog, startFull, finishFull, startPartial, finishPartial, fullCalls = 0, catalogCalls = 0;
    const catalogRequested = new Promise(resolve => { startCatalog = resolve; });
    const catalogPending = new Promise(resolve => { finishCatalog = resolve; });
    const fullRequested = new Promise(resolve => { startFull = resolve; });
    const fullPending = new Promise(resolve => { finishFull = resolve; });
    const partialRequested = new Promise(resolve => { startPartial = resolve; });
    const partialPending = new Promise(resolve => { finishPartial = resolve; });
    const allCoversBroken = width === 320;
    const offeredCovers = allCoversBroken
      ? ['album1-broken','album2-broken','album3-broken','album4-broken']
      : ['album-broken','album-healthy'];
    const track = (id, title) => ({id, title, artist:'样本歌手', hot:1});
    await page.route('**/*', async route => {
      const u = new URL(route.request().url());
      if (u.origin !== base) return route.abort();
      if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
      if (u.pathname === '/api/music/artists') return route.fulfill({json:{artists:[{id:'fixture',name:'样本歌手'}]}});
      if (u.pathname === '/api/music/artist-page/fixture') {
        return route.fulfill({json:{artist:{name:'样本歌手'},songs:[track('local','曲库样本')],
          photo:'fixture-portrait-broken',albums:offeredCovers.map(id=>({id,name:id,inLibrary:true,coverArt:`fixture-${id}`}))}});
      }
      if (u.pathname.startsWith('/api/music/cover/fixture-')) {
        if (['120','1200'].includes(u.searchParams.get('size'))) heroRequests.push(u.pathname.split('/').at(-1));
        if(heroRequests.length>6) return route.fulfill({status:200,contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"/>'});
        if(u.pathname.endsWith('-broken'))return route.fulfill({status:404});
        return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><rect width="20" height="20" fill="tomato"/></svg>'});
      }
      if (u.pathname === '/api/music/artist-online') {
        if (u.searchParams.has('deep')) {
          catalogCalls++; startCatalog(); await catalogPending;
          return route.fulfill({json:{available:true,songs:[track('catalog','已汇总样本')]}});
        }
        if (++fullCalls === 1) {
          startFull(); await fullPending;
          return route.fulfill({status:503,json:{error:'synthetic'}});
        }
        if (fullCalls === 2) {
          startPartial(); await partialPending;
          return route.fulfill({json:{available:true,partial:true,songs:[track('partial','部分恢复样本'),track('catalog','已汇总样本')]}});
        }
        return route.fulfill({json:{available:true,songs:[track('recovered','补齐样本')]}});
      }
      if (u.pathname.startsWith('/api/') && route.request().method() === 'GET') return route.fulfill({json:{commands:[],lines:[],songs:[],albums:[],artists:[],items:[],enabled:false}});
      if (u.pathname.startsWith('/api/music/sessions/')) return route.fulfill({status:204});
      if (u.pathname.startsWith('/api/')) { unexpected.push(u.pathname); return route.abort(); }
      if (/^\/static\/.+\.(?:js|css)$/.test(u.pathname)) {
        if (live) return route.continue();
        return route.fulfill({contentType:u.pathname.endsWith('.css') ? 'text/css' : 'text/javascript',body:await readFile('hakoniwa'+u.pathname)});
      }
      return route.fulfill({status:404});
    });
    await page.goto(base + '/#/space/music');
    const library = page.getByRole('button',{name:'曲库',exact:true});
    if (await library.isVisible()) await library.click();
    await page.getByLabel('音乐导航').getByRole('button',{name:'歌手',exact:true}).click();
    await page.locator('.spm-card[title="样本歌手"]').click();
    await catalogRequested;
    if (allCoversBroken) {
      for (let i=0; i<100 && heroRequests.length<4; i++) await page.waitForTimeout(20);
      await page.locator('.spa-photo img').waitFor({state:'detached'});
      assert.deepEqual(heroRequests,['fixture-portrait-broken',...offeredCovers.slice(0,3).map(id=>`fixture-${id}`)]);
      assert.equal(await page.locator('.spa-page.has-photo').count(),0,'all broken leaves a plain, readable header');
    } else {
      await page.waitForFunction(()=>document.querySelector('.spa-photo img')?.naturalWidth>0);
      assert.deepEqual(heroRequests.slice(0,3),['fixture-portrait-broken','fixture-album-broken','fixture-album-healthy'],
        'after trying each broken URL once, use the next available album');
      assert.ok(await page.locator('.spa-photo').evaluate(el=>el.classList.contains('is-blur')));
    }
    const tabs = page.getByRole('tablist',{name:'歌手页'});
    const songs = tabs.getByRole('tab',{name:/歌曲/});
    const albums = tabs.getByRole('tab',{name:/专辑/});
    await songs.focus();
    await page.keyboard.press('ArrowRight');
    assert.equal(await albums.getAttribute('aria-selected'),'true','arrow keys switch to albums');
    assert.ok(await albums.evaluate(el => document.activeElement === el));
    const albumNode = await albums.elementHandle();
    finishCatalog();
    await fullRequested;
    assert.ok(await albumNode.evaluate(el => document.activeElement === el),'catalog does not replace the focused tab');
    await page.keyboard.press('ArrowLeft');
    await page.getByText('已汇总样本',{exact:true}).waitFor();
    const bodyRow = await page.getByText('已汇总样本',{exact:true}).elementHandle();
    const title = page.locator('.spa-hero h1');
    const positions = async () => [(await title.boundingBox()).y, (await tabs.boundingBox()).y];
    const before = await positions();
    finishFull();
    const retry = page.getByRole('button',{name:'重试来源'});
    await retry.waitFor();
    const failed = await positions();
    assert.deepEqual(failed, before,'a late response must not move the title or section tabs');
    assert.equal(await page.getByText('还在补酷我和 YT Music',{exact:true}).count(),0);
    assert.ok(await bodyRow.evaluate(el=>el.isConnected), 'failure must not repaint the readable catalog');
    assert.ok((await retry.boundingBox()).height >= 44, 'retry has a usable touch target');
    await retry.focus();
    await page.keyboard.press('Space');
    await partialRequested;
    const sameSong = page.locator('.spm-tr[data-song-id="catalog"]');
    const heart = width >= 1000 ? sameSong.locator('.spm-heart') : sameSong;
    await heart.focus();
    finishPartial();
    await page.getByText('部分恢复样本',{exact:true}).waitFor();
    assert.ok(await heart.evaluate(el=>document.activeElement===el),'late sources preserve the exact action on the same song');
    assert.ok(await retry.isVisible(),'partial 200 remains explicitly retryable');
    assert.ok(await retry.evaluate(el=>document.activeElement!==el),'retries must not reclaim focus once it moved to a song');
    await retry.focus();
    assert.equal(fullCalls,2,'partial reply must not auto-repeat');
    await page.keyboard.press('Space');
    await page.getByText('补齐样本',{exact:true}).waitFor();
    assert.deepEqual(await positions(), before,'retry completion must not move the artist header');
    assert.ok(await songs.evaluate(el=>document.activeElement === el),'go to current section when a focused retry is no longer needed');
    assert.equal(catalogCalls,1,'retry only the incomplete stage');
    assert.equal(fullCalls,3);
    assert.equal(await page.evaluate(()=>window.musicShortcutCount),0,'artist keys must not affect playback');
    assert.equal(heroRequests.filter(x=>x.endsWith('-broken')).length,allCoversBroken?4:2,'source refresh must not retry a known broken cover for the same open page');
    assert.deepEqual(unexpected,[]);
    assert.deepEqual(errors,[]);
    console.log(width, 'late catalog preserves focused tab; failed sources keep tracks with a targeted retry');
    await page.close();
  }
} finally { await browser.close(); }
