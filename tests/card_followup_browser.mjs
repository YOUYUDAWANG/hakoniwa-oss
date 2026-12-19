// Synthetic, network-denied desktop card and narrow "等你定" flows. No real chat or tasks.
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import { launchChromium } from './_playwright_helper.mjs';
const root = path.resolve('hakoniwa/static'), base = 'http://127.0.0.1:31316';
const manifest = JSON.parse(fs.readFileSync(path.join(root, 'dist/manifest.json')));
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="${manifest.bootCss}"><link rel="stylesheet" href="${manifest.bootClearCss}" data-hk-space-clear-css="1">
<script id="hk-dist-manifest" type="application/json">${JSON.stringify(manifest)}</script>
<div id="toast-host" popover="manual"></div><nav id="tabs"></nav><main id="page"></main><script type="module" src="/static/app.js"></script>`;
// --live <live.json> consumes the exact synthetic ASGI captures emitted by test_card_live_before_answer_finishes.
const live = process.argv[2] === '--live' ? JSON.parse(fs.readFileSync(process.argv[3])) : null;
const item = { id: live?.reply.item.id ?? 71, key: 'ask:synth', kind: '叩问', status: 'open', title: '只做一张封面，选哪张？',
  options: [{label: '纸月', does: 'answer', then: '只做一张纸月封面'}], action: {type:'inquire', options:['纸月']} };
const desk = {version:1, actor:'nijika', manifest:{lead_compass:{
  id:'lead-compass', title:item.title, why_now:'上次的封面', action_payload: {kind:'butler_item',item_id:item.id}}, curated_cards:[]}};
const running = {card_followup:{item_id:71,line:'已接手，还没收到结果。'}};
const wait = {items:[{id:88,run_id:235,status:'open',title:'允许把成图发给对方吗？'}],inline_cards:[{type:'approval',item_id:88}]};
const cases = [
  ['cold', running, /已接手/],
  ['continue', running, /已接手/],
  ['switch', running, /已接手/],
  ['other-draft', running, /已接手/],
  ['other-branch', running, /已接手/],
  ...['archived','other-role','other-owner'].map(name => [name,running,/已接手/]),
  ['desk', running, /已接手，还没收到结果/],
  ['decide', {...running,...wait}, /已接手.*等你确认：允许把成图发给对方吗/],
  ['rejected', {...running,...wait,items:[{...wait.items[0],status:'rejected'}]}, /已接手/],
  ['normal', {answer:'另一件事，想用哪种纸？',card_followup:{item_id:72,line:'已接手'}}, /小夏回复：另一件事/],
  ['failed', {status:'failed'}, /回答已保存/],
  ['cancel', {status:'cancelled'}, /已停止/],
  ['missing', {answer:''}, /回答已保存/],
];
const browser = await launchChromium({args:['--disable-background-networking','--disable-component-update']});
try {
  const missing = [];
  for (const [name,patch,re] of live ? [['page'], ['bubble']] : cases) {
    let subscribed, attaches = 0;
    const subscription = new Promise(resolve => { subscribed = resolve; });
    const denied = ['archived','other-role','other-owner'].includes(name);
    const cold = name === 'cold';
    const continued = cold || denied || ['continue','switch','other-draft','other-branch'].includes(name);
    if (process.argv.includes('--continue') && !continued) continue;
    if (process.argv.includes('--history') && name !== 'desk') continue;
    const historical = '请到主对话再说一遍。';
    let status = running.card_followup.line, checks = 0, lookups = 0;
    const panel = cold || name === 'decide';
    const context = await browser.newContext({viewport:{width:panel ? 390 : 1280,height:860},serviceWorkers:'block',reducedMotion:'reduce'});
    const page = await context.newPage(), posts = [], errors = [];
    page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(6000);
    let approvals = [], uploads = 0, reads = 0;
    await page.exposeFunction('ready', () => {
      if (panel) approvals = [{...wait.items[0],key:'approval:synth',kind:'确认',action:{type:'dispatch'}}];
    });
    if (!live) await page.addInitScript((patch)=>{
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          if (url.endsWith('/235/events')) setTimeout(async()=>{ await window.ready(); this.dispatchEvent(new MessageEvent('run', {data:JSON.stringify({
            id:235,status:'done',answer:'请到主对话再说一遍。', ...patch})})); }, 100);
        }
        close() {}
      };
    },patch);
    if (continued && !cold) await page.addInitScript(() => {
      localStorage.setItem('hk.ask.thread','87');
      localStorage.setItem('hk.ask.drafts',JSON.stringify([['t87','还没发送']]));
    });
    await context.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url()), p=url.pathname;
      if (url.origin!==base) return route.abort();
      if (p==='/') return route.fulfill({contentType:'text/html',body:html});
      if (p.startsWith('/static/')) {
        const file = path.resolve(root,p.slice(8));
        if (file.startsWith(root+path.sep)&&fs.existsSync(file)&&fs.statSync(file).isFile()) return route.fulfill({path:file});
        return route.fulfill({status:404});
      }
      const send=json=>route.fulfill({json});
      if (p==='/api/space/bootstrap') return send({auth:{logged_in:true, device:'fixture'},desk});
      if (p==='/api/space/desk') return send(desk);
      if (p==='/api/space/decide') return send({pending:posts.length?approvals:[item],cards:[],promises:[],drafts:[],mail_todo:[],portrait:[]});
      if (p==='/api/chat/files' && req.method()==='POST') {
        uploads++;
        return send({file:{id:'synth',name:'score.txt',mime:'text/plain',size:4}});
      }
      if (req.method()==='POST' && /^\/api\/(chat|butler|space\/desk)/.test(p)) posts.push([p,req.postDataJSON()]);
      if (live) {
        const {reply, initial, stream, events}=live, {thread,messages}=initial;
        const sse=body=>route.fulfill({contentType:'text/event-stream',body});
        if (p===`/api/butler/items/${item.id}/reply`) return send(reply);
        if (p===`/api/butler/runs/${reply.run}/events`) return subscription.then(()=>sse(events));
        if (p==='/api/chat/current') return send({thread,fresh:true});
        if (p==='/api/chat/threads') return send({pinned:[],threads:[thread]});
        if (p===`/api/chat/threads/${thread.id}`) return attaches ? route.abort() : send(initial);
        if (p===`/api/chat/messages/${messages.at(-1).id}/events`) {
          attaches++; subscribed(); return sse(stream);
        }
        return send({});
      }
      if (p==='/api/butler/items/71/reply') return send({item:{...item,status:'accepted',
        action:{...item.action,answer:'纸月'}},run:235,thread:name==='other-draft'?91:87,processing:'started',...(continued?{message_id:name==='switch'?103:102}:{})});
      if (p==='/api/butler/runs/235') {
        checks++;
        return send({id:235,status:'done',answer:historical,card_followup:status ? {item_id:71,line:status}:null});
      }
      if (p==='/api/chat/threads/87/messages/101/progress') {
        lookups++;
        return send({line:status,reply:'纸月初版已交回原对话。',files:[]});
      }
      if (p==='/api/chat/current') return send({thread:{id:87,title:'封面原对话'},fresh:true});
      // 首次进对话时，会话列表先于原对话详情返回；不能让默认的主聊再开一次覆盖显式引用。
      if (cold && p==='/api/chat/threads') return send({pinned:[{id:87,pin:'main',title:'封面原对话'}],threads:[]});
      if (cold && p==='/api/chat/threads/87') { reads++; await new Promise(resolve => setTimeout(resolve,100)); }
      if (p==='/api/chat/threads') return send({pinned:[],threads:[{id:91,title:'其他对话'},{id:87,title:'封面原对话'}]});
      if (p==='/api/chat/threads/87') return send({thread:{id:87,title:'封面原对话',archived:name==='archived'},messages:[
        {id:101,role:'user',speaker:name==='other-owner'?'other':'user',status:'done',parts:[{type:'text',text:'纸月'}]},
        ...(name==='switch'?[{id:102,parent_id:101,role:'assistant',speaker:'nijika',status:'done',parts:[{type:'text',text:'原分支'}]}]:[]),
        {id:name==='switch'?103:102,parent_id:101,role:'assistant',speaker:name==='other-role'?'other':'nijika',status:'done',card_followup:name==='desk'?status:undefined,parts:[{type:'text',text:historical}]},
        ...(name==='other-branch'?[{id:103,parent_id:101,role:'assistant',speaker:'nijika',status:'done',parts:[{type:'text',text:'另一条分支'}]}]:[])]});
      if (p==='/api/chat/models') return send({models:[]});
      return send({});
    });
    await page.goto(base+'/#/space');
    if (panel) await page.locator('.sp-decide-pill').first().click();
    const card=page.locator(panel?'dialog[open] .say-board':'.sp-compass-card').first();
    await card.getByRole('button',{name:'纸月',exact:true}).click();
    if (live) {
      await card.getByText('她在办……').waitFor();
      const bubble=name==='bubble';
      await (bubble?page.locator('.sp-chat-toggle').first():card.getByRole('button',{name:'去聊天看全文'})).click();
      const answer=page.locator(bubble?'.sp-chat-bubble':`.ask-answer[data-msg-id="${live.initial.messages.at(-1).id}"]`);
      await answer.getByText(historical,{exact:true}).first().waitFor();
      const text=await answer.innerText();
      console.log(name, text);
      if (!text.includes(running.card_followup.line)) missing.push(name);
      assert.equal(attaches,1);
      assert.deepEqual(posts,[[`/api/butler/items/${item.id}/reply`,{answer:'纸月'}]]);
      assert.deepEqual(errors,[]);
      await context.close();
      continue;
    }
    await card.locator('.say-follow.is-bad,.say-follow.is-done').waitFor();
    const text=await card.locator('.say-done').innerText();
    console.log(name,text);
    assert.match(text,re);
    assert.match(text,/只做一张纸月封面/);
    assert.doesNotMatch(text,/再说一遍|办好了|去对话里看/);
    if (name==='rejected') assert.doesNotMatch(text,/等你确认|允许把成图/);
    if (name==='normal') assert.doesNotMatch(text,/已接手/);
    if (panel && !cold) {
      await page.locator('dialog[open] .sp-dialog-titles .sp-pill-tag',{hasText:'1 件'}).waitFor();
      await card.getByText(wait.items[0].title,{exact:true}).first().waitFor();
    }
    const next = card.getByRole('button',{name:'就这条接着聊'});
    assert.equal(await next.count(),continued ? 1 : 0);
    if (continued) {
      const withFile = name==='continue'||name==='other-draft';
      if (withFile) {
        if (name==='continue') await card.getByRole('button',{name:'去聊天看全文'}).click();
        else await page.goto(base+'/#/space/talk?thread=87');
        await page.locator('.ask-answer[data-msg-id="102"]').waitFor();
        assert.equal(await page.locator('.ask-topic').count(),0);
        const choose=page.waitForEvent('filechooser');
        await page.getByRole('button',{name:'添加图片或文件',exact:true}).click();
        await (await choose).setFiles({name:'score.txt',mimeType:'text/plain',buffer:Buffer.from('test')});
        await page.locator('.ask-draft:not([data-uploading]):not(.is-bad)').waitFor();
        await page.goBack();
      }
      await next.click();
      if (name==='other-draft') {
        await page.getByText('还有未发的草稿，先处理草稿再接着聊').waitFor();
        assert.equal(await card.isVisible(),true);
        await page.goto(base+'/#/space/talk');
      }
      if (withFile) {
        await page.locator('.ask-draft',{hasText:'score.txt'}).waitFor();
        assert.equal(uploads,1);
      }
      const topic = page.locator('.ask-topic');
      if (name==='continue'||cold) {
        if (cold) {
          await page.locator('.ask-answer[data-msg-id="102"]').waitFor();
          assert.equal(reads,1);
        }
        await topic.getByText('在看：台面 · 当时答：纸月 · '+item.title).waitFor();
        await topic.getByRole('button').click();
      } else if (name==='switch') {
        await topic.waitFor();
        await page.locator('.ask-branch button[aria-label="上一条"]').click();
        await page.getByText('原分支',{exact:true}).waitFor();
      } else if (denied) {
        await page.getByText('还没核对到这次回答的完整回复，未带上卡片').waitFor();
      } else if (name==='other-branch') {
        await page.getByText('这次回答不在当前分支，未带上卡片').waitFor();
        await page.locator('.ask-answer[data-msg-id="103"]').waitFor();
      }
      await topic.waitFor({state:'detached'});
      assert.equal(await page.locator('.ask-input').inputValue(),cold?'':'还没发送');
    }
    if (process.argv[2] && !process.argv[2].startsWith('--')) await page.screenshot({path:path.join(process.argv[2],name+'.png')});
    if (name==='desk'||name==='decide') {
      await card.getByRole('button',{name:'去聊天看全文'}).click();
      const answer=page.locator('.ask-answer[data-msg-id="102"]');
      await answer.getByText(historical,{exact:true}).first().waitFor();
      if (name==='desk') {
        async function verify() {
          await answer.getByText('当时的回复',{exact:true}).waitFor();
          await answer.getByText('上次核对：'+status).waitFor();
          assert.ok((await answer.innerText()).includes(historical));
          console.log('original answer + status:',await answer.innerText());
        }
        await verify();
        for (const next of ['已记录改口。已接手，还没收到结果。','已要求停止，还没收到停止回执。','改口没赶上，这次交回的还是旧版。']) {
          status=next;
          await page.goBack();
          await card.locator('.say-follow.is-done',{hasText:next}).waitFor();
          assert.match(await card.innerText(),/原计划：只做一张纸月封面/);
          if (checks===1) {
            await page.locator('.sp-chat-toggle').first().click();
            await page.locator('.sp-omni-idle-hint',{hasText:'封面原对话'}).click();
            const bubble=page.locator('.sp-chat-bubble');
            await bubble.getByText('以上是当时的回复。上次核对：'+next).waitFor();
            assert.ok((await bubble.innerText()).includes(historical));
            console.log('bubble:',await bubble.innerText());
            await page.keyboard.press('Escape');
          }
          await card.getByRole('button',{name:'去聊天看全文'}).click();
          await verify();
        }
        assert.equal(checks,3);
        assert.equal(lookups,0);
        await answer.getByRole('button',{name:'看回执'}).click();
        await page.getByText('纸月初版已交回原对话。',{exact:false}).first().waitFor();
        assert.equal(lookups,1);
        await page.keyboard.press('Escape');
        status='';
        await page.goBack();
        await card.locator('.say-follow.is-bad',{hasText:'暂时查不到进展'}).waitFor();
        assert.doesNotMatch(await card.innerText(),/已接手|还是旧版|再说一遍/);
        await card.getByRole('button',{name:'去聊天看全文'}).click();
        await answer.getByText(historical,{exact:true}).first().waitFor();
        await answer.getByText('当时的回复',{exact:true}).waitFor({state:'detached'});
        assert.equal(checks,4);
      }
    }
    assert.deepEqual(posts,[['/api/butler/items/71/reply',{answer:'纸月'}]]);
    assert.deepEqual(errors,[]);
    await context.close();
  }
  assert.deepEqual(missing,[]);
} finally { await browser.close(); }
