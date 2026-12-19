// Exercise the real reader, browser audio clock and sentence timing without a speech provider.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
import {synthetic} from './_books_vertical_fixture.mjs';

function silence(seconds) {
  const size = seconds * 8000;
  const wav = Buffer.alloc(44 + size, 128);
  wav.write('RIFF'); wav.writeUInt32LE(size + 36, 4); wav.write('WAVEfmt ', 8);
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(8000, 28); wav.writeUInt16LE(1, 32);
  wav.writeUInt16LE(8, 34); wav.write('data', 36); wav.writeUInt32LE(size, 40);
  return wav;
}
const browser = await launchChromium();
try {
  const page = await browser.newPage({ viewport: {width: 1220, height: 780} });
  page.setDefaultTimeout(8000);
  const errors = [];
  const saved = [];
  const sample = { name:'静かな朗読', lang:'ja', reference_id:'12345678123456781234567812345678',
    tags:['calm','clear'], description:'朗読用のサンプル', sample_audio:'/sample.wav' };
  const searches = [];
  const spoken = [];
  page.on('pageerror', e => errors.push(e.message));
  const book = {id:7,title:'風の手紙',readable:true,extension:'epub',file_name:'test.epub'};
  await page.route('**/*', async route => {
    const req = route.request(), u = new URL(req.url()), path = u.pathname;
    if (u.protocol === 'blob:') return route.continue();
    if (u.hostname !== '127.0.0.1') return route.abort();
    if (path === '/') return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8">
      <link rel="stylesheet" href="/static/space/space-books.css">
      <style>[hidden]{display:none!important}</style>
      <div id="host" class="hk-space-root"></div><div id="hk-island">music</div>
      <script type="module">
        import {createBooksView} from '/static/space/books-view.js';
        host.append(createBooksView().root);
      </script>`});
    if (path.endsWith('/catalog')) {
      searches.push(u.search);
      return route.fulfill({json:{voices:[{...sample,name:'元気',reference_id:'12345678123456781234567812345679',tags:['friendly']},sample,sample]}});
    }
    if (path.endsWith('/voices')) {
      if (req.method()==='POST') saved.push(req.postDataJSON());
      return route.fulfill({json:{voices:saved}});
    }
    if (path.endsWith('/file')) return route.fulfill({body:synthetic(),contentType:'application/epub+zip'});
    if (path.endsWith('/script')) {
      const lines = req.postDataJSON().sentences || [];
      return route.fulfill({json:{mode:'prepared', uncertain:[1],
        assignments:Object.fromEntries(lines.map(s=>[s.id,s.id===1?'月子':'旁白'])),
        emotions:Object.fromEntries(lines.map(s=>[s.id,'soft']))}});
    }
    if (path.endsWith('/synthesize')) {
      spoken.push(req.postDataJSON().text);
      const timings = req.postDataJSON().sentences.map((_,i)=>[i*1000,(i+1)*1000]);
      return route.fulfill({contentType:'audio/wav',body:silence(timings.length),
        headers:{'X-TTS-Timings':JSON.stringify(timings)}});
    }
    if (path.startsWith('/api/')) return route.fulfill({json:{books:[book],book,state:{}}});
    if (!path.startsWith('/static/')) return route.abort();
    return route.fulfill({contentType:path.endsWith('.css')?'text/css':'text/javascript',body:await readFile('hakoniwa'+path)});
  });
  await page.goto('http://127.0.0.1:42079/');
  const click = name => page.getByRole('button',{name,exact:true}).click();
  await page.locator('.sp-bk-primary').click();
  await page.waitForFunction(()=>document.querySelector('foliate-view')?.lastLocation?.cfi);
  await click('排版与主题');
  await click('滚动');
  assert.doesNotMatch(await page.locator('.bk-panel').innerText(), /null/);
  assert.ok(await page.locator('#hk-island').isHidden());
  const bounds = s => page.locator(s).boundingBox();
  const view = await bounds('.bk-view');
  assert.ok(view.x+view.width <= (await bounds('.bk-panel')).x);
  assert.ok(view.y+view.height <= (await bounds('.bk-bottom')).y);
  if(process.env.BOOK_SHOT) await page.screenshot({path:process.env.BOOK_SHOT+'-panel.png'});
  await click('排版与主题');
  await click('多角色听书');
  await click('听书台本');
  await page.waitForFunction(() => document.querySelector('button[aria-label="听书台本"]') && !document.querySelector('.bk-tts-bar[aria-busy="true"]'));
  await click('暂停');
  assert.equal(await page.locator('.bk-tts-spk-tag').first().textContent(),'旁白');
  assert.equal(await page.locator('.bk-tts-spk-tag').nth(1).textContent(),'月子 · 存疑');
  const tabs = '.bk-tts-sheet-head .bk-cog-tabs';
  const tabOrigin = await bounds(tabs);
  const playOrigin = await bounds('.bk-tts-play');
  const albumOrigin = await bounds('.bk-tts-album strong');
  for (const name of ['角色','声线','播放','听书']) {
    await click(name);
    assert.deepEqual(await bounds(tabs), tabOrigin, name + ' keeps the navigation in place');
    assert.deepEqual(await bounds('.bk-tts-play'), playOrigin);
    assert.deepEqual(await bounds('.bk-tts-album strong'), albumOrigin);
  }
  await page.setViewportSize({width:940,height:440});
  await click('播放');
  const settings = page.locator('.bk-tts-sheet-body');
  const scroll = await settings.evaluate(b=>{ b.scrollTop=b.scrollHeight; return b.scrollTop; });
  assert.ok(scroll>0);
  await click('30 分钟');
  assert.equal(await settings.evaluate(b=>b.scrollTop), scroll, 'timer selection must not reset scroll');
  await page.getByRole('button',{name:'关闭',exact:true}).last().click();
  await page.setViewportSize({width:1220,height:780});
  await click('听书');
  assert.ok(spoken[0].startsWith('[soft] '));
  const row = page.locator('.bk-tts-line.is-active');
  const transcript = page.locator('.bk-tts-stage .bk-tts-sheet-body');
  await transcript.hover();
  await page.mouse.wheel(0, 1500);
  await page.waitForFunction(()=>document.querySelector('.bk-tts-stage .bk-tts-sheet-body').scrollTop > 500);
  await click('回到当前句');
  await row.waitFor({state:'visible'});
  assert.ok(await row.evaluate(r=>r.getBoundingClientRect().top < r.parentElement.getBoundingClientRect().bottom));
  await click('收起');
  await page.evaluate(()=>document.querySelector('foliate-view').renderer.getContents()[0].doc.dispatchEvent(new KeyboardEvent('keydown',{key:'PageDown'})));
  await page.waitForFunction(()=>document.querySelector('foliate-view').lastLocation.fraction > 0.001);
  await click('回到朗读处');
  await page.waitForFunction(()=>document.querySelector('foliate-view').lastLocation.fraction < 0.001);
  await page.waitForTimeout(400); // let the manual turn animation finish
  await page.locator('.bk-slider').evaluate(s=>{s.value='0.8';s.dispatchEvent(new Event('change'))});
  await page.waitForFunction(()=>document.querySelector('foliate-view').renderer.getContents()[0].index === 1);
  await click('回到朗读处');
  await page.waitForFunction(()=>{
    const c=document.querySelector('foliate-view').renderer.getContents()[0];
    return c.index===0 && c.overlayer?.element.querySelector('[data-sentence] > rect');
  });
  await click('听书台本');
  await row.evaluate(el=>window.first=el);
  await click('继续');
  await page.waitForFunction(() => {
    const layer = document.querySelector('foliate-view').renderer.getContents()[0].overlayer.element;
    return layer.querySelector('[data-sentence] > rect') && layer.querySelector('[data-spoken] > rect')
      && Number(document.querySelector('.bk-tts-line.is-active .bk-tts-line-txt').dataset.count) > 1;
  }, null, {timeout:5000});
  await page.waitForFunction(()=>!window.first.classList.contains('is-active'));
  assert.ok(await page.evaluate(()=>window.first.isConnected),'changing sentence keeps transcript nodes');
  if(process.env.BOOK_SHOT) await page.screenshot({path:process.env.BOOK_SHOT+'-listen.png'});
  await click('语速、循环与定时');
  const acting = name => page.getByRole('group',{name});
  const plain = page.waitForRequest(r=>r.url().endsWith('/synthesize') && !r.postDataJSON().text.includes('[soft]'));
  await acting('旁白演技').getByText('关闭').click();
  await plain;
  await acting('旁白演技').getByText('克制').click();
  await acting('对白演技').getByText('鲜活').click();
  await click('400 ms');
  assert.equal(await acting('旁白演技').getByText('克制').getAttribute('aria-pressed'),'true');
  assert.equal(await acting('对白演技').getByText('鲜活').getAttribute('aria-pressed'),'true');
  assert.equal(await page.getByText('400 ms').getAttribute('aria-pressed'),'true');
  if(process.env.BOOK_SHOT) await page.screenshot({path:process.env.BOOK_SHOT+'-acting.png'});
  await click('慢听本句');
  await click('单句循环');
  assert.deepEqual(await bounds('.bk-tts-play'), playOrigin);
  await click('听书');
  const line = await row.elementHandle();
  await page.waitForTimeout(1600);
  assert.ok(await line.evaluate(el=>el.classList.contains('is-active')));
  await click('播放');
  await click('本章结束');
  assert.equal(await page.getByRole('button',{name:'单句循环'}).getAttribute('aria-pressed'),'false');
  await click('收起');
  await click('角色与声线');
  await click('声线');
  const choices = page.locator('.bk-tts-voice-row');
  await choices.first().waitFor();
  assert.equal(await choices.count(),2);
  assert.doesNotMatch(await page.locator('.bk-tts-sheet').innerText(), /null/);
  assert.deepEqual(searches,['?lang=ja&tag=narration&limit=30']);
  assert.match(await choices.first().innerText(),/静かな朗読/);
  if(process.env.BOOK_SHOT) await page.screenshot({path:process.env.BOOK_SHOT+'-voices.png'});
  await choices.first().getByText('收藏').click();
  await page.locator('.bk-tts-sheet-body > .bk-tts-voice-row').waitFor();
  assert.equal(saved[0].reference_id,sample.reference_id);
  assert.equal(await page.locator('.bk-tts-voice-row.is-selected').count(),0);
  await choices.first().locator('strong').click();
  await page.locator('.bk-tts-voice-row.is-selected').waitFor();
  assert.equal(saved.length,2);
  await click('收起');
  await click('关闭听书');
  assert.ok(await page.locator('.bk-bottom').isVisible());
  assert.deepEqual(errors,[]);
  console.log('BOOKS_LISTENING OK');
} finally { await browser.close(); }
