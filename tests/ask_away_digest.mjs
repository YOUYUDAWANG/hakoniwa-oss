#!/usr/bin/env node
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa/static');
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/agent-ui/ask.css">
<style>html,body,#host{height:100%;margin:0}#host{display:flex}#host>.ask{flex:1 1 auto;min-height:0}</style><div id="host"></div>
<script type="module">const {mountAsk}=await import('/static/agent-ui/ask.js');mountAsk(document.getElementById('host'),{herSide:true,pins:true,toast(){}});</script>`;
const server = http.createServer((req, res) => {
  const p = new URL(req.url, 'http://x').pathname;
  if (p === '/talk') { res.writeHead(200, {'content-type': 'text/html; charset=utf-8'}); return res.end(html); }
  const f = path.join(STATIC, p.replace(/^\/static\//, ''));
  if (p.startsWith('/static/') && f.startsWith(STATIC) && fs.existsSync(f)) {
    res.writeHead(200, {'content-type': f.endsWith('.js') ? 'text/javascript' : f.endsWith('.css') ? 'text/css' : 'application/octet-stream'});
    return res.end(fs.readFileSync(f));
  }
  res.writeHead(404); res.end();
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const live=process.argv.includes('--live');
const url = live ? 'https://hakoniwa.example.com/__dot_away_test__' : `http://127.0.0.1:${server.address().port}/talk`;
const browser = await launchChromium();
const context = await browser.newContext({viewport:{width:1440,height:900}});
const page = await context.newPage();
const origin=new URL(url).origin;
await context.route('**/*', route => {
  const u=new URL(route.request().url());
  if(u.origin!==origin||route.request().method()!=='GET')return route.abort();
  if(live&&u.pathname==='/__dot_away_test__')return route.fulfill({contentType:'text/html',body:html});
  if(u.pathname==='/talk'||u.pathname.startsWith('/static/'))return route.continue();
  return route.abort();
});
const iso = seconds => new Date(Date.UTC(2026,11,1,0,0,seconds)).toISOString();
const row = (id, title, updated, more={}) => ({
  id, title, kind:'dispatch', kind_label:'派活', phase:'done', status_text:'已完成', detail:'勿显示原回报正文',
  progress:null, progress_label:'', updated_at:iso(updated), started_at:null, age_label:'', stale:false, here:true, ...more,
});
const threads = [7,8].map(id=>({id,title:'合成对话 '+id,pinned:true, archived:false, updated_at:iso(10)}));
let denied = false, pauseOther = false, time = 10, postMessages = 0, activeThread = 7, gone = false;
let tasks = [row('old','开启前已经完成',5)];
await context.route('**/api/**', async route => {
  const u = new URL(route.request().url());
  const p = u.pathname;
  if(u.origin!==origin)return route.abort();
  const json = data => route.fulfill({json:data});
  if (/\/messages$/.test(p) && route.request().method() === 'POST') { postMessages++; return json({}); }
  if (p === '/api/chat/side') {
    const id = Number(u.searchParams.get('thread'));
    activeThread = id;
    if (id === 8 && pauseOther) return; // 切回 7 时前端取消这次请求
    if (denied) return route.fulfill({status:401,json:{error:'fixture_signed_out'}});
    if (gone) return route.fulfill({status:503,json:{error:'fixture_offline'}});
    return json({topics:[],outline:[],memories:[],remembers:[],remembers_total:0,made:[],
      her:{online:true,ever:true,last_seen_at:null,busy:false,line:''},
      tasks_sampled_at:iso(time), tasks:id===7 ? tasks : [row('other','另一个对话的新事项',time-1)]});
  }
  if (p === '/api/chat/threads') return json({threads:[],more:false,pinned:threads});
  const m = p.match(/^\/api\/chat\/threads\/(7|8)$/);
  if (m) return json({thread:threads[Number(m[1])-7],has_more:false,earliest_id:1,messages:[
    {id:1,parent_id:null,role:'user',speaker:'user',parts:[{type:'text',text:'合成提示'}],status:'done',created_at:iso(1)},
  ]});
  if (p === '/api/chat/current') return json({thread:null,spoken_at:null,fresh:false});
  if (p === '/api/chat/models') return json({models:['虹夏'],default:'虹夏'});
  if (p === '/api/chat/her') return json({online:true,ever:true,last_seen_at:null,line:''});
  if (p.startsWith('/api/nijika/screen')) return json({configured:false,reachable:false});
  return json({});
});
const is = name => page.locator('[aria-label="你不在时"]').getByText(name,{exact:true});
const card = page.locator('[aria-label="你不在时"]');
const toggle = page.getByRole('checkbox',{name:'显示「你不在时」'});
const beforeAway = (tab=page) => tab.evaluate(() => {
  Object.defineProperty(document,'hidden',{configurable:true,value:true});
  document.dispatchEvent(new Event('visibilitychange'));
});
const comeBack = (tab=page) => tab.evaluate(() => {
  Object.defineProperty(document,'hidden',{configurable:true,value:false});
  document.dispatchEvent(new Event('visibilitychange'));
});
const seen = async id => page.evaluate(id => JSON.parse(localStorage.getItem('hakoniwa.ask.away.v1'))?.seen?.[id] ?? null,id);
const waitSeen = (id, seconds) => page.waitForFunction(([id,at]) => JSON.parse(localStorage.getItem('hakoniwa.ask.away.v1'))?.seen?.[id]===at,[id,Date.parse(iso(seconds))]);

try {
  await page.goto(url);
  await toggle.waitFor();
  assert.equal(await toggle.isChecked(),false,'默认关闭');
  assert.equal(await card.count(),0);
  await toggle.check();
  await waitSeen(7,10);
  assert.equal(await card.count(),0,'首次打开不能追报旧事项');
  await beforeAway();
  time = 20; gone = true;
  await comeBack();
  await page.getByText('连不上，下面可能不是最新的',{exact:true}).waitFor();
  assert.equal(await seen(7),Date.parse(iso(10)),'读不到新样本不推进水位');
  gone = false;
  tasks = [
    row('old','开启前已经完成',5),
    row('new','刚核验的本对话任务',17),
    row('busy','还没有结果的任务',18,{phase:'running'}),
    row('claimed','只有自述的回报',18,{phase:'waiting',status_text:'执行已结束，结果待核验'}),
    row('global','另一个对话的任务',18,{here:false}),
    row('unverified','只有待验收状态',18,{kind:'t3_watch'}),
    row('unknown','只合并未证明上线',18,{kind:'deliverable'}),
    row('future','时间不可信',25),
  ];
  await comeBack();
  await is('刚核验的本对话任务').waitFor();
  for (const name of ['开启前已经完成','还没有结果的任务','只有自述的回报','另一个对话的任务','只有待验收状态','只合并未证明上线','时间不可信','勿显示原回报正文']) {
    assert.equal(await is(name).count(),0,name);
  }
  await card.getByRole('button',{name:'标为已读'}).click();
  await card.waitFor({state:'hidden'});
  await waitSeen(7,20);
  // B 的侧栏还没加载就回 A，A 的旧快照不能让新完成直接被当作已读。
  pauseOther=true;
  const started=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/chat/side' && new URL(r.url()).searchParams.get('thread')==='8');
  await page.getByText('合成对话 8',{exact:true}).click();
  await started;
  time=22; tasks=[row('quick','刚切走就完成了',21)];
  await page.getByLabel('主对话',{exact:true}).getByText('合成对话 7',{exact:true}).click();
  pauseOther=false;
  await is('刚切走就完成了').waitFor({timeout:3500});
  assert.equal(await seen(7),Date.parse(iso(20)));
  denied=true;
  await page.evaluate(()=>window.dispatchEvent(new Event('online')));
  await page.getByText('这一栏没取到，过一会儿自己再试',{exact:true}).waitFor();
  assert.equal(await card.count(),0,'权限失效时不能保留摘要标题');
  assert.equal(await seen(7),Date.parse(iso(20)));
  denied=false;
  await page.evaluate(()=>window.dispatchEvent(new Event('online')));
  await is('刚切走就完成了').waitFor({timeout:3500});
  await card.getByRole('button',{name:'标为已读'}).click();
  await card.waitFor({state:'hidden'});
  await waitSeen(7,22);
  // Same response must not come back on reload or an unchanged sample.
  time=22;
  await page.reload();
  await toggle.waitFor();
  await waitSeen(7,22);
  assert.equal(await card.count(),0);
  await page.getByText('合成对话 8',{exact:true}).click();
  await waitSeen(8,22);
  assert.equal(activeThread,8);
  assert.equal(await card.count(),0,'另一段对话第一次只建基线');
  assert.equal(await seen(7),Date.parse(iso(22)));
  await page.getByLabel('主对话',{exact:true}).getByText('合成对话 7',{exact:true}).click();
  const second=await context.newPage();
  const otherToggle=second.getByRole('checkbox',{name:'显示「你不在时」'});
  await second.goto(url);
  await otherToggle.waitFor();
  assert.equal(await otherToggle.isChecked(),true);
  const otherCard=second.locator('[aria-label="你不在时"]');
  await beforeAway(); await beforeAway(second);
  time=24;
  tasks=[row('two-tabs','两个标签页都看到了这条新事项',23)];
  await comeBack(); await comeBack(second);
  await is('两个标签页都看到了这条新事项').waitFor();
  await otherCard.getByText('两个标签页都看到了这条新事项',{exact:true}).waitFor();
  await otherCard.getByRole('button',{name:'标为已读'}).click();
  await card.waitFor({state:'hidden'});
  await waitSeen(7,24);
  assert.equal(await seen(8),Date.parse(iso(22)),'secondary tab cannot lose another thread’s watermark');

  await beforeAway(); await beforeAway(second);
  time=27;
  tasks=[row('turned-off','关闭时应该消失的事项',26)];
  await comeBack(); await comeBack(second);
  await is('关闭时应该消失的事项').waitFor();
  await otherToggle.uncheck();
  await card.waitFor({state:'hidden'});
  await page.waitForFunction(() => ![...document.querySelectorAll('.ask-her-sec label')]
    .find(el=>el.textContent.includes('显示「你不在时」'))?.querySelector('input')?.checked,{},{timeout:2500});
  assert.equal(await toggle.isChecked(),false,'old tab mirrors the latest explicit off choice');
  time=30;
  await beforeAway();
  const lateSample=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/chat/side');
  await comeBack();
  await (await lateSample).finished();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.equal(await card.count(),0);
  assert.equal(await page.evaluate(()=>JSON.parse(localStorage.getItem('hakoniwa.ask.away.v1')).enabled),false);
  await page.reload();
  await toggle.waitFor();
  assert.equal(await toggle.isChecked(),false);
  assert.equal(await card.count(),0);
  await otherToggle.check();
  await page.waitForFunction(() => [...document.querySelectorAll('.ask-her-sec label')]
    .find(el=>el.textContent.includes('显示「你不在时」'))?.querySelector('input')?.checked,{},{timeout:2500});
  assert.equal(await card.count(),0,'opting in again cannot replay the pre-toggle activity');
  assert.equal(postMessages,0,'摘要不写聊天历史');
  console.log('ask_away_digest OK',live?'live':'local');
} finally {
  await browser.close();
  server.close();
}
