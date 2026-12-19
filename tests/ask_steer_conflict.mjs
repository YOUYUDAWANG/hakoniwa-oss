// A delayed conflict can arrive after the original SSE has ended. A queue refusal
// must not silently turn the interjection into a new commission.
import assert from 'node:assert/strict';
import path from 'node:path';
import {launchChromium} from './_playwright_helper.mjs';

const base = 'http://127.0.0.1:31348';
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/agent-ui/ask.css">
<style>html,body,#host{height:100%;margin:0}#host{display:flex}#host>.ask{flex:1;min-height:0}</style>
<div id="host"></div><script type="module">
import {mountAsk} from '/static/agent-ui/ask.js';
localStorage.setItem('hk.ask.thread','1');
window.notices = [];
window.ask = mountAsk(document.querySelector('#host'), {herSide:true,pins:true,toast(text){ notices.push(text); }});
</script>`;
const thread = {id:1, title:'虹夏', pin:'main', updated_at:'2026-12-01T08:00:00Z'};
const original = {id:1, role:'user', parent_id:null, parts:[{type:'text',text:'核对海报'}], status:'done'};
const answer = {id:2, role:'assistant', parent_id:1, parts:[], status:'streaming'};
const done = {...answer, parts:[{type:'text', text:'只核对了标题。'}], status:'done'};
const browser = await launchChromium();
try {
  for (const error of ['not_running','steer_unconfirmed','reply_finished','switch','edited','lost','repeated','accepted']) {
    const page = await browser.newPage();
    page.setDefaultTimeout(3500);
    const writes = [];
    const text = ['accepted','reply_finished','repeated','lost'].includes(error) ? '再核对副标题' : '仅'.repeat(4001);
    const first = error === 'repeated' ? {...answer, parts:[{type:'steer',text}]} : answer;
    let events, conflict, final, revoked;
    await page.route('**/*', route => {
      const req = route.request(), url = new URL(req.url()), p = url.pathname;
      if (url.origin !== base) return route.abort();
      if (p === '/') return route.fulfill({contentType:'text/html',body:html});
      if (p.startsWith('/static/agent-ui/')) return route.fulfill({path:path.resolve(import.meta.dirname,'../hakoniwa'+p)});
      if (req.method() !== 'GET') {
        writes.push(p);
        if (p === '/api/chat/messages/2/steer') { conflict = route; return; }
        return route.fulfill({status:400,json:{error:'unexpected'}});
      }
      if (p === '/api/chat/messages/2/events') { events = route; return; }
      if (p === '/api/chat/threads') return route.fulfill({json:{pinned:[thread],threads:[],more:false}});
      if (p === '/api/chat/threads/3') return route.fulfill({json:{thread:{...thread,id:3,pin:null,title:'另一个话题'},messages:[],has_more:false}});
      if (p === '/api/chat/threads/1') {
        if (revoked) return route.fulfill({status:401, json:{error:'unauthorized'}});
        return route.fulfill({json:{thread,messages:[original,final || first],has_more:false}});
      }
      if (p === '/api/chat/models') return route.fulfill({json:{models:['slot/chat'],default:'slot/chat'}});
      return route.fulfill({json:{}});
    });
    await page.goto(base);
    const box = page.locator('.ask-input');
    await page.getByPlaceholder('插一句').waitFor();
    if (error === 'repeated') await page.locator('.ask-steer').waitFor();
    await box.fill(text);
    const submitted = page.waitForRequest(req => req.url().endsWith('/steer'));
    await box.press('Enter');
    assert.equal((await submitted).postDataJSON().text, text);
    await box.press('Enter');
    if (error === 'switch') {
      assert.deepEqual(await page.evaluate(()=>window.ask.takeComposerDraft()), {held:true});
      await page.evaluate(()=>window.ask.openThread(3));
      await page.getByPlaceholder('说点什么…').waitFor();
      await box.fill('另一页的草稿');
    }
    if (error === 'accepted') {
      await conflict.fulfill({json:{ok:true, steers:[text]}});
      await page.waitForFunction(() => !document.querySelector('.ask-input').value);
      assert.deepEqual(writes, ['/api/chat/messages/2/steer']);
      await page.close();
      continue;
    }
    final = ['lost','repeated'].includes(error) ? {...done, parts:[{type:'steer',text}, ...done.parts]} : done;
    await events.fulfill({contentType:'text/event-stream',body:'id: 1\nevent: done\ndata: '+JSON.stringify({message:final})+'\n\n'});
    if (error !== 'switch') {
      await page.getByText('只核对了标题。').waitFor();
      await box.press('Enter');
      if (['edited','lost','repeated'].includes(error)) await box.fill('新写的草稿');
    }
    if (error === 'lost') await conflict.abort('failed');
    else await conflict.fulfill({status:409,json:{error: ['switch','edited'].includes(error)?'not_running':error}});
    if (error !== 'switch') await page.waitForFunction(() => window.notices.length || document.querySelectorAll('.ask-answer').length > 1, null, {timeout:3200});
    console.log(error, writes, (await box.inputValue()).length, await page.evaluate(()=>window.notices));
    assert.deepEqual(writes, ['/api/chat/messages/2/steer']);
    if (error === 'switch') {
      assert.equal(await box.inputValue(), '另一页的草稿');
      await page.evaluate(()=>window.ask.openThread(1));
      await page.waitForFunction(() => document.querySelector('.ask-input')?.value.length === 4001);
    }
    assert.equal(await box.inputValue(), ['edited','lost','repeated'].includes(error) ? '新写的草稿' : text);
    const recovery = page.locator('.ask-steer-recovery');
    if (error === 'edited' || error === 'repeated') {
      if (error === 'repeated') assert.equal(await page.locator('.ask-steer').count(), 1);
      await page.evaluate(() => window.ask.openThread(3));
      await page.waitForFunction(() => window.ask.currentThread() === 3 && !document.querySelector('.ask-input').value);
      assert.equal(await recovery.count(), 0);
      await page.evaluate(() => window.ask.openThread(1));
      await recovery.locator('summary').click();
      assert.equal(await recovery.locator('p').textContent(), text);
      assert.equal(await box.inputValue(), '新写的草稿');
      assert.equal(await page.evaluate(t => (JSON.stringify(localStorage)+JSON.stringify(sessionStorage)).includes(t),text), false);
      assert.deepEqual(writes, ['/api/chat/messages/2/steer']);
      revoked = true;
      await page.evaluate(() => window.ask.refresh());
      await recovery.waitFor({state:'detached'});
      revoked = false;
      await page.evaluate(() => window.ask.refresh());
      await page.getByText('只核对了标题。').waitFor();
      assert.equal(await recovery.count(), 0);
    } else assert.equal(await recovery.count(), 0);
    if (error === 'lost') assert.equal(await page.locator('.ask-steer').count(), 1);
    if (error !== 'switch') assert.match(await page.evaluate(()=>window.notices.at(-1)), error === 'reply_finished' ? /这轮已答完/ : /未确认这轮收到/);
    await page.close();
  }
} finally { await browser.close(); }
