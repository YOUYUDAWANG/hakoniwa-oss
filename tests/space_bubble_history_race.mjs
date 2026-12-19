// 点开立即发送：旧历史在 start 前或 done 后才回来。所有请求进浏览器内的夹具。
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const base = 'http://127.0.0.1:42591';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css"><link rel="stylesheet" href="/static/app.css">
<div id="toast-host" popover="manual"></div><div id="root"></div><script type="module">
window.EventSource=class{addEventListener(){} close(){}};
import openSpace from '/static/space/space-shell.js';
await openSpace(document.getElementById('root'));
</script>`;
const turn = (id, role, text, parent_id = null) => ({id, role, parent_id, status:'done', parts:[{type:'text', text}]});
const thread = {id:71, title:'上次的记录'};
const before = [turn(81,'user','旧话题'), turn(82,'assistant','旧答复',81)];
const browser = await launchChromium();
try {
  for (const order of ['before-start','after-done','other-thread','other-parent','normal','cancel-before-post','slow-title','lost-title','switched-title']) {
    const page = await browser.newPage({viewport:{width:390,height:844}, reducedMotion:'reduce'});
    page.setDefaultTimeout(4000);
    const errors = [], asks = [];
    page.on('pageerror',e=>errors.push(e.message));
    const old = Promise.withResolvers(), send = Promise.withResolvers();
    await page.route('**/*',async route=>{
      const req = route.request(), u = new URL(req.url());
      if (u.origin !== base) return route.abort();
      const reply = json => route.fulfill({json});
      if (u.pathname === '/fixture') return route.fulfill({contentType:'text/html', body:html});
      if (u.pathname === '/api/chat/current') return reply({thread,fresh:true});
      if (u.pathname === '/api/chat/threads/71') {
        await old.promise;
        return reply({thread,messages:before});
      }
      if (u.pathname === '/api/chat/files') return reply({file:{id:'demo-file',name:'样例.txt',kind:'text'}});
      if (u.pathname === '/api/chat/bubble') {
        asks.push(req.postDataJSON());
        await send.promise;
        const picked = order === 'other-thread' ? {id:99,title:'新段落'} : thread;
        const user = turn(83,'user','新问题',order === 'other-parent' ? 70 : 82);
        const her = turn(84,'assistant','新答复',83);
        const events = [['start',{thread:picked,user,assistant:{id:84}}],['done',{message:her}]];
        return route.fulfill({contentType:'text/event-stream',body:events.map(([ev,d])=>'event: '+ev+'\ndata: '+JSON.stringify(d)+'\n\n').join('')});
      }
      if (u.pathname === '/api/sanctuary/creations') return reply([]);
      if (u.pathname === '/api/music/foryou') return reply(null);
      if (u.pathname.startsWith('/api/')) return reply({});
      if (!u.pathname.startsWith('/static/')) return route.abort();
      const ct = u.pathname.endsWith('.css') ? 'text/css' : u.pathname.endsWith('.js') ? 'text/javascript' : 'application/octet-stream';
      try { return await route.fulfill({contentType:ct,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))}); }
      catch { return route.abort(); }
    });
    if (order.endsWith('-title')) await page.addInitScript(() => {
      const fetchBase = window.fetch;
      window.fetch = async (path,...opts) => {
        if (path !== '/api/chat/bubble') return fetchBase(path,...opts);
        return new Response(new ReadableStream({start(c) {
          window.frame = (ev,d) => c.enqueue(new TextEncoder().encode('event: '+ev+'\ndata: '+JSON.stringify(d)+'\n\n'));
          window.tail = lost => lost ? c.error(new Error('标题连接断开')) : c.close();
        }}), {headers:{'Content-Type':'text/event-stream'}});
      };
    });
    await page.goto(base+'/fixture#/space');
    const history = page.waitForRequest('**/api/chat/threads/71?limit=40');
    await page.locator('.sp-chat-toggle').click();
    const req = await history;
    const input = page.locator('.sp-omni-input'), bubble = page.locator('.sp-chat-bubble');
    const settle = () => page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    const releaseOld = async () => { old.resolve(); await (await req.response()).finished(); await settle(); };
    if (order.endsWith('-title')) {
      await releaseOld();
      await page.locator('.sp-omni-idle-hint').click();
      await page.locator('.sp-chat-thread-fresh').click();
      await input.fill('新问题');
      await input.press('Enter');
      await page.waitForFunction(() => !!window.frame);
      await page.evaluate(her => {
        window.frame('start',{thread:{id:99,title:''},assistant:{id:her.id}});
        window.frame('done',{message:her});
      },turn(84,'assistant','新答复',83));
      await bubble.getByText('新答复',{exact:true}).waitFor();  // 标题尚未返回，响应体未结束
      assert.doesNotMatch(await bubble.innerText(),/上次的记录/);
      if (order === 'switched-title') await page.locator('.sp-chat-thread-fresh').click();
      await input.fill('下一句草稿');
      await page.evaluate(lost => {
        if (!lost) window.frame('title',{thread_id:99,title:'新的标题'});
        window.tail(lost);
      },order === 'lost-title');
      await settle();
      if (order !== 'switched-title') assert.match(await bubble.innerText(),/新答复/);
      assert.equal(await page.locator('.sp-chat-thread-label').textContent() === '接着「新的标题」',order === 'slow-title');
      assert.equal(await input.inputValue(),'下一句草稿');
      assert.deepEqual(errors,[]);
      console.log(order,'ok');
      await page.close();
      continue;
    }
    if (order === 'normal') {
      await releaseOld();
      await page.locator('.sp-omni-idle-hint').click();
      assert.match(await bubble.innerText(), /旧答复/);
    }
    if (order === 'cancel-before-post') {
      await page.locator('.sp-omni-bar input[type=file]').setInputFiles({
        name:'样例.txt', mimeType:'text/plain', buffer:Buffer.from('local fixture'),
      });
      await page.locator('.sp-talk-file-name').filter({hasText:'样例.txt'}).waitFor();
      await page.evaluate(() => {const now = Date.now(); Date.now = () => now + 65_000;});
      const refreshed = page.waitForRequest(r => r !== req && new URL(r.url()).pathname === '/api/chat/threads/71');
      await input.fill('原来的草稿');
      await input.press('Enter');
      const oldSubmitRead = await refreshed;
      await input.fill('新写的下一句');
      await input.press('Escape');
      assert.deepEqual(asks,[]);
      assert.equal(await input.inputValue(),'原来的草稿\n新写的下一句');
      assert.equal(await page.locator('.sp-talk-file-name').innerText(),'样例.txt');
      const post = page.waitForRequest('**/api/chat/bubble');
      await input.press('Enter');  // 在旧等待读请求释放前重发，不能让旧继续发送或覆盖本轮
      await post;
      await releaseOld();
      await (await oldSubmitRead.response()).finished();
      send.resolve();
      await bubble.getByText('新答复',{exact:true}).waitFor();
      assert.deepEqual(asks.map(q=>[q.text,q.file_ids]),[['原来的草稿\n新写的下一句',['demo-file']]]);
      assert.deepEqual(errors,[]);
      console.log(order,'ok');
      await page.close();
      continue;
    }
    const post = page.waitForRequest('**/api/chat/bubble');
    await input.fill('新问题');
    await input.press('Enter');
    await post;
    await input.fill('下一句草稿');
    await input.press('Enter');   // 回答期间不能再发一遍
    if (order === 'before-start') await releaseOld();
    assert.match(await bubble.innerText(), /新问题/,order);
    send.resolve();
    await bubble.getByText('新答复',{exact:true}).waitFor();
    if (order !== 'normal' && order !== 'before-start') await releaseOld();
    assert.match(await bubble.innerText(), /新问题[\s\S]*新答复/,order);
    const older = bubble.locator('.sp-chat-thread-earlier');
    if (order.startsWith('other-')) assert.equal(await older.isVisible(),false);
    else {
      await older.click();
      assert.match(await bubble.innerText(), /旧话题[\s\S]*旧答复[\s\S]*新问题[\s\S]*新答复/,order);
    }
    assert.equal(await input.inputValue(),'下一句草稿');
    assert.deepEqual(asks.map(q=>q.text),['新问题']);
    assert.deepEqual(errors,[]);
    console.log(order,'ok');
    await page.close();
  }
} finally { await browser.close(); }
