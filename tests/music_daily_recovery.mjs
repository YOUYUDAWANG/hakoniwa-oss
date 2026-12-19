import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const baseline = process.argv.includes('--baseline');
const root = new URL('../hakoniwa/static/', import.meta.url);
const stage = process.argv.find(arg => /^music-stage-view-[A-Z0-9]+\.js$/.test(arg));
const live = process.argv.includes('--live');
if (live) assert.ok(stage, 'live tests use the actual stage bundle');
const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:40391';
const distManifest = JSON.parse(fs.readFileSync(new URL('dist/manifest.json', root), 'utf8'));
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/space/space-music.css">
<link rel="stylesheet" href="${distManifest.bootCss}">
<div class="hk-space-root" id="host"></div><div id="toast-host" popover="manual"></div>
<script type="module">
${stage ? `
import { createMusicStageView } from '/static/dist/c/${stage}';
localStorage.setItem('hk.space.music.mode','library');
const music = createMusicStageView({});
document.querySelector('#host').append(music.root);
music.reveal();
` : `
import { createLibrary } from '/static/space/music-library.js';
const lib = createLibrary();
document.querySelector('#host').append(lib.side, lib.main);
lib.navigate('foryou','daily',{user:true});
`}
</script>`;

const browser = await launchChromium();
try {
  for (const width of [390,1280]) {
    for (const fault of ['http','empty','reason']) {
      const context = await browser.newContext({viewport:{width,height:820}});
      const page = await context.newPage();
      const requests = [], errors = [];
      page.on('pageerror', e => errors.push(e.message));
      let recovered = false, clicked = false;
      await page.route('**/*', async route => {
        const req = route.request(), u = new URL(req.url());
        if (u.origin !== base) return route.abort();
        if (u.pathname === '/synthetic-daily') return route.fulfill({contentType:'text/html',body:html});
        if (u.pathname === '/api/music') return route.fulfill({json:{configured:true,home:{recent:[],newest:[],frequent:[],playlists:[]}}});
        if (u.pathname === '/api/music/foryou') return route.fulfill({json:{daily:null,fresh:{songs:[]}}});
        if (u.pathname === '/api/music/foryou/daily') {
          requests.push(req.postDataJSON());
          if (recovered && clicked) return route.fulfill({json:{daily:{songs:[{id:'synthetic-1',title:'雨后的虚构街道',artist:'样例'}]}}});
          if (fault === 'empty') {
            if (requests.length > 4) return route.fulfill({status:503,json:{error:'test limit'}});
            return route.fulfill({json:{daily:{songs:[]}}});
          }
          if (fault === 'reason') return route.fulfill({json:{daily:null,reason:'合成服务暂时没有可用曲目'}});
          return route.fulfill({status:503,json:{error:'synthetic upstream failure'}});
        }
        if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
        if (req.method() === 'GET' && u.pathname.startsWith('/static/')) {
          if (live) return route.continue();
          const f = new URL(u.pathname.slice(8),root);
          if (f.href.startsWith(root.href) && fs.existsSync(f) && fs.statSync(f).isFile()) {
            return route.fulfill({contentType:u.pathname.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f)});
          }
        }
        return route.fulfill({status:404});
      });
      await page.goto(base+'/synthetic-daily');
      if (stage) await page.getByRole('button',{name:'查看歌单',exact:true}).click({timeout:6500});
      if (baseline) {
        await page.getByText('正在取今日精选…', {exact:true}).waitFor();
        if (fault === 'empty') {
          await page.waitForResponse(r => r.url().endsWith('/foryou/daily') && r.status() === 503);
          assert.equal(requests.length, 5, 'the synthetic cap breaks repeated POSTs');
        }
        assert.equal(await page.getByRole('button', {name:'重试今日精选'}).count(),0);
        console.log(`${width}/${fault}: misleading loading remains; ${requests.length} daily requests`);
      } else {
        const retry = page.getByRole('button', {name:'重试今日精选'});
        await retry.waitFor();
        await retry.focus();
        assert.equal(requests.length,1);
        assert.equal(await page.getByText('正在取今日精选…', {exact:true}).count(),0);
        if (fault === 'reason') assert.equal(await page.getByText('合成服务暂时没有可用曲目').count(),1);
        await page.getByRole('button',{name:'新发现',exact:true}).click();
        await page.getByRole('heading',{name:'新发现'}).waitFor();
        await page.getByRole('button',{name:'今日精选',exact:true}).click();
        await retry.waitFor();
        assert.equal(requests.length,1,'returning to the page should not replay a recommendation write');
        await retry.focus();
        recovered = true; clicked = true;
        await retry.press('Enter');
        await page.getByText('雨后的虚构街道', {exact:true}).first().waitFor();
        assert.deepEqual(requests,[{again:false,fast:true},{again:fault==='empty',fast:true}]);
        assert.equal(await page.getByText('正在取今日精选…',{exact:true}).count(),0);
        assert.equal(await page.evaluate(() => document.activeElement?.textContent), '今日精选');
        assert.deepEqual(errors,[]);
        console.log(`${width}/${fault}: failure settles, switching tabs stays idle, manual retry restores the song`);
      }
      await context.close();
    }
  }
} finally {
  await browser.close();
}
