import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const browser = await launchChromium();
const source = fs.readFileSync(new URL('../hakoniwa/static/space/music-art-intent.js', import.meta.url), 'utf8');
const owner = 'https://art-intent.test';
try {
  const page = await browser.newPage();
  let seq = 0;
  const requests = [];
  const held = [Promise.withResolvers(), Promise.withResolvers(), Promise.withResolvers()];
  await page.route(owner + '/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/intent.js') return route.fulfill({ contentType:'text/javascript', body:source });
    if (path === '/settings') {
      const idx = seq++;
      requests.push(route.request().postDataJSON());
      const ok = await held[idx].promise;
      return route.fulfill({ status:ok ? 200 : 503, json:{ok} });
    }
    if (path === '/batch') {
      requests.push({ batch: route.request().postDataJSON() });
      return route.fulfill({json:{ok:true}});
    }
    return route.fulfill({contentType:'text/html', body:'<button id="cast">选B</button><button id="draw">画</button>'});
  });
  await page.goto(owner);
  await page.evaluate(async () => {
    const {createArtSettings} = await import('/intent.js');
    const state = {subject:'cast', cast:{test:['A']}, castCount:'all', style:'preset', styleFixed:'film',
      stylePool:['film'], drawCount:2, moment:false};
    const api = (url, body) => fetch(url, {method:'POST', body:JSON.stringify(body)}).then(r => r.json());
    const settings = createArtSettings({read:()=>state, apply:patch=>Object.assign(state, patch), persist:body=>api('/settings', body)});
    window.fixture = {state, settings, done:false};
    document.querySelector('#cast').onclick = () => settings.save({cast:{test:['B']}});
    document.querySelector('#draw').onclick = async () => {
      window.fixture.done = false;
      const {snapshot, ready} = settings.capture();
      if (await ready) await api('/batch', snapshot);
      window.fixture.done = true;
    };
  });
  try {
    await page.locator('#cast').click();
    await page.locator('#draw').click();
    held[0].resolve(false);
    await page.waitForFunction(() => window.fixture.done);
    assert.deepEqual(requests, [{subject:'cast', cast:{test:['B']} }], 'old cast cannot be submitted after failed write');
    await page.evaluate(() => {
      window.fixture.settings.save({styleFixed:'movie'});
      window.fixture.settings.save({styleFixed:'cel90s'});
    });
    await page.locator('#draw').click();
    held[1].resolve(false);
    held[2].resolve(true);
    await page.waitForFunction(() => window.fixture.done);
    assert.deepEqual(requests.slice(1,3), [{style:'preset', style_fixed:'movie'}, {style:'preset', style_fixed:'cel90s'}]);
    assert.equal(requests[3].batch.styleFixed, 'cel90s', 'older failure cannot replace captured intent');
    assert.deepEqual(requests[3].batch.cast, {test:['A']}, 'only latest deliberate click can use confirmed state');
    console.log('music_art_intent_network OK');
  } finally { for (const gate of held) gate.resolve(false); }
} finally { await browser.close(); }
