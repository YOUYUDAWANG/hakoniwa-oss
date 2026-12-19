import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30833';
const html = `<!doctype html><div id="toast-host" popover="manual"></div><main class="hk-space-root"></main>
<script type="module">
import {createMusicStageView} from '/static/space/music-stage-view.js';
import {applySongArtPrefs, createSongArt, hideSongArt, toggleSongArt} from '/static/space/music-song-art.js';
const view = createMusicStageView({});
document.querySelector('main').append(view.root);
view.reveal();
window.applyFixtureArtPrefs = applySongArtPrefs;
window.changeFixtureArt = async () => {
  const fixture = createSongArt({
    getSnap: () => ({song:{id:'fixture',title:'合成曲',duration:180}}),
    post: async () => ({ok:true, mode:'art', variant:'song-auto', atelier_work_id:77, image_id:39, url:'/static/fixture.webp', generated:false}),
    showArt() {}, restore() {},
    target: new EventTarget(),
  });
  const result = await toggleSongArt();
  const read = () => [...document.querySelectorAll('.spm-art-capsule')].map(node => node.classList.contains('is-shown'));
  const shown = read();
  hideSongArt();
  const hidden = read();
  fixture.dispose();
  return {mode:result.mode,shown,hidden};
};
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage({reducedMotion:'reduce'});
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (url.pathname.startsWith('/api/')) return route.fulfill({json:{items:[],songs:[],stories:[]}});
    if (url.pathname.startsWith('/static/') && /\.(js|css)$/.test(url.pathname)) {
      const f = path.resolve(root, url.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.waitForFunction(() => typeof window.applyFixtureArtPrefs === 'function');
  const outcome = await page.evaluate(async () => {
    const controls = [...document.querySelectorAll('.spm-art-capsule')];
    let mutations = 0;
    const observer = new MutationObserver(records => { mutations += records.length; });
    for (const node of controls) observer.observe(node, {attributes:true,subtree:true,childList:true});
    const text = controls.map(node => node.textContent);
    for (let i = 0; i < 10; i++) {
      // The popover's generation preferences should still change; the stage buttons' visual state should not.
      window.applyFixtureArtPrefs({drawCount:(i % 3) + 1});
    }
    await Promise.resolve();
    observer.disconnect();
    return {count:controls.length,mutations,textUnchanged:text.every((value,i)=>value===controls[i].textContent)};
  });
  console.log('art stage controls',outcome);
  assert.deepEqual(outcome,{count:1,mutations:0,textUnchanged:true});
  const modes = await page.evaluate(async () => {
    const stage = document.querySelector('.spm-root');
    const dock = stage.querySelector('.spm-art-capsule');
    const modeChip = stage.querySelector('.spm-act-library');
    const snapshots = [];
    for (let n = 0; n < 2; n++) {
      modeChip.click();
      snapshots.push({
        mode:stage.dataset.mode,
        sameControl:stage.querySelectorAll('.spm-art-capsule').length === 1 && stage.querySelector('.spm-art-capsule') === dock,
        art:await window.changeFixtureArt(),
      });
    }
    return snapshots;
  });
  assert.deepEqual(modes, ['library','clean'].map(mode => ({
    mode, sameControl:true, art:{mode:'art',shown:[true],hidden:[false]},
  })),'library and lyrics must share the same control and show/hide genuine artwork updates');
  assert.deepEqual(errors,[]);
} finally { await browser.close(); }
