import assert from 'node:assert/strict';
import {build} from '../frontend/node_modules/esbuild/lib/main.js';
const output=await build({entryPoints:['frontend/src/ask-store.ts'],bundle:true,format:'esm',write:false});
const {createAskStore}=await import('data:text/javascript;base64,'+Buffer.from(output.outputFiles[0].text).toString('base64'));
const posts=[];
let createStarted=false;
let releaseCreate;
const createGate=new Promise(resolve=>{releaseCreate=resolve;});
globalThis.fetch=async (path, init)=>{
if(path==='/api/chat/threads'&&init.method==='POST') {createStarted=true; await createGate; return Response.json({thread:{id:41}});}
if(path==='/api/chat/threads/41/messages') {
 posts.push(JSON.parse(init.body));
 if(posts.length===1) throw new TypeError('simulated lost connection');
 return new Response('event: done\ndata: {}\n\n');
}
return Response.json({});
};
const store=createAskStore();
async function until(f){for(let i=0;i<100;i++){if(f())return; await new Promise(r=>setTimeout(r,10));}throw Error('timed out');}
try {
store.setTopic({label:'原页面',focus:{name:'a'},scope:{area:'project',object:'a'},readKitSnapshot:()=>({state:'before'})});
store.setModel('before-send');
store.send('继续这里',[{id:'f1',name:'附件',kind:'file'}]);
await until(()=>createStarted);
store.setModel('after-send');
releaseCreate();
await until(()=>!store.isBusy()&&store.getSnapshot().active.nodes.some(x=>x.retry==='resend'));
const failed=store.getSnapshot().active.nodes.find(x=>x.retry==='resend');
store.setTopic({label:'别的页面',focus:{name:'b'},scope:{area:'project',object:'b'},readKitSnapshot:()=>({state:'after'})});
store.retry(failed.key);
await until(()=>posts.length===2);
for(const k of ['text','file_ids','focus','scope','kit_snapshot'])assert.deepEqual(posts[1][k],posts[0][k],k);
assert.equal(posts[0].model,'before-send','model must be captured before thread creation awaits');
assert.equal(posts[1].model,'after-send','explicit retry can use the newly selected model');
assert.deepEqual(posts[1].kit_snapshot,{state:'before'});
console.log('PASS: resend preserves text, attachment and original page snapshot after switching page');
} finally {store.dispose();}

// 已编号的续流连响应头都没拿到。补核这条消息的 GET 可能已回 200，却卡在 JSON 正文。
// 在虚拟时间内检查重连次数与终态归属；不等待真实计时、不连服务。
import {mock} from 'node:test';
mock.timers.enable({apis: ['setTimeout']});
const tick = async ms => {
  mock.timers.tick(ms);
  await new Promise(resolve => setImmediate(resolve));
};
for (const mode of ['ready', 'reading', 'stalled-body', 'dispose', 'last-attempt',
                    '401', '403', '401-held', '403-held']) {
  const denied = Number.parseInt(mode, 10) || 0;
  const user = {id: 108, role: 'user', status: 'done', parts: []};
  const answer = {id: 109, parent_id: 108, role: 'assistant', parts: [], status: 'streaming'};
  const final = text => ({...answer, status: 'done', parts: [{type: 'text', text}]});
  const thread = message => ({thread: {id: 64, title: '合成'}, messages: [user, message]});
  let reads = 0, checks = 0, posts = 0, settled = 0, release, finishDenial;
  globalThis.fetch = async (path, init) => {
    if (init.method === 'POST') posts++;
    if (path === '/api/chat/messages/109/events?after=0') {
      reads++;
      if (mode === 'last-attempt' && reads < 4) return new Response('');
      if (reads === (mode === 'last-attempt' ? 4 : 1)) {
        return new Promise((_, reject) => init.signal.addEventListener('abort', () => reject(init.signal.reason)));
      }
      if (denied) {
        const detail = {detail: '已失权'};
        if (!mode.endsWith('-held')) return Response.json(detail, {status: denied});
        return new Response(new ReadableStream({start(ctl) {
          finishDenial = () => { ctl.enqueue(new TextEncoder().encode(JSON.stringify(detail))); ctl.close(); };
        }}), {status: denied});
      }
      return new Response('id: 1\nevent: done\ndata: ' + JSON.stringify({message: final('已核实')}) + '\n\n');
    }
    if (path.includes('before_id=110')) {
      checks++;
      if (denied || mode === 'stalled-body' || mode === 'dispose') {
        return new Response(new ReadableStream({start(ctl) {
          release = () => {
            ctl.enqueue(new TextEncoder().encode(JSON.stringify(thread(final('旧核对')))));
            ctl.close();
          };
        }}));
      }
      return Response.json(thread(mode === 'reading' ? answer : final('已核实')));
    }
    return Response.json(thread(answer));
  };
  const current = createAskStore({onRunFinished: () => { settled++; }});
  try {
    current.open(64);
    await tick(0);
    if (mode === 'last-attempt') for (const ms of [1000, 2000, 4000]) await tick(ms);
    await tick(10001);
    if (mode === 'dispose') current.dispose();
    await tick(1100);
    const text = () => current.getSnapshot().active.nodes.at(-1)?.parts[0]?.text;
    const expected = denied || mode === 'dispose' ? undefined : '已核实';
    assert.equal(text(), expected, mode);
    release?.();
    await tick(0);
    assert.equal(text(), expected, mode); // 401/403 头已到、正文未回，旧成功也不能抢先收尾。
    finishDenial?.();
    await tick(0);
    if (denied) {
      const node = current.getSnapshot().active.nodes.at(-1);
      assert.equal(node.status, 'failed', mode);
      assert.equal(node.retry, 'sync', mode);
      assert.match(node.error, denied === 401 ? /登录过期/ : /已失权/);
    }
    await tick(60000);
    assert.equal(text(), expected, mode);
    assert.equal(checks, 1, mode);
    assert.equal(reads, mode === 'last-attempt' ? 4 : denied || mode === 'reading' || mode === 'stalled-body' ? 2 : 1, mode);
    assert.equal(settled, denied || mode === 'dispose' ? 0 : 1, mode);
    assert.equal(posts, 0, mode);
    console.log('PASS', mode, {reads, checks, posts, settled});
  } finally {
    current.dispose();
  }
}

// 同名回执：切回前台查到的历史核验，只更新流式回答所在的父链，不动文字、旁支或当前流。
{
  const pending = '执行方交回了报告，结果还待核实。';
  const failed = '这笔委托此前程序核验未通过，仍需复核。';
  const passed = '这笔委托有程序核验通过的记录。';
  const msg = (id, parent_id, role) => ({id, parent_id, role, speaker: role === 'assistant' ? 'nijika' : 'user',
    status:'done', parts:[{type:'text', text:'同名回执'}]});
  const receipt = (id, parent) => ({...msg(id,parent,'assistant'), dispatch_check: pending});
  const messages = [msg(101,null,'user'), receipt(102,101), receipt(103,101), msg(104,102,'user'),
    receipt(105,104), msg(108,105,'user'), {...msg(109,108,'assistant'), status:'streaming', parts:[]}];
  let pages=0, reads=0, posts=0, settled=0, release, image;
  globalThis.fetch = async (path,init) => {
    if (init.method==='POST') posts++;
    if (path==='/api/chat/messages/109/events?after=0') {
      reads++;
      return new Promise((_,reject)=>init.signal.addEventListener('abort',()=>reject(init.signal.reason)));
    }
    if (path.includes('before_id=110')) {
      pages++;
      return new Promise(resolve => { release = () => resolve(Response.json(image)); });
    }
    return Response.json({thread:{id:64},messages});
  };
  const current=createAskStore({onRunFinished:()=>{settled++;}});
  const at=id=>current.getSnapshot().active.nodes.find(m=>m.id===id);
  const check=async (state, mutate=()=>{})=>{
    image={thread:{id:64},messages:structuredClone(messages)};
    image.messages[2].dispatch_check=passed; // 旁支
    const target=image.messages[4];
    target.parts[0].text='不得覆盖原回复';
    if (state) target.dispatch_check=state; else delete target.dispatch_check;
    mutate(image);
    current.setActive(false); current.setActive(true);
    const finish=release;
    return async()=>{finish(); await tick(0);};
  };
  try {
    current.open(64);
    await tick(0);
    assert.equal(at(105).dispatchCheck,pending);
    const old=await check(passed);
    await (await check(failed))();
    assert.equal(at(105).dispatchCheck,failed);
    await old();
    assert.equal(at(105).dispatchCheck,failed);
    for (const change of [p=>p.thread.id++,p=>p.messages[5].parent_id=103,p=>p.messages[4].parent_id=101]) {
      await (await check(passed,change))();
      assert.equal(at(105).dispatchCheck,failed);
    }
    await (await check(passed))();
    assert.equal(at(105).dispatchCheck,passed);
    await (await check(null))();
    assert.equal(at(105).dispatchCheck,undefined);
    assert.equal(at(105).parts[0].text,'同名回执');
    assert.equal(at(102).dispatchCheck,pending);
    assert.equal(at(103).dispatchCheck,pending);
    assert.equal(current.isBusy(),true);
    assert.deepEqual({pages,reads,posts,settled},{pages:7,reads:1,posts:0,settled:0});
    console.log('PASS exact receipt on existing foreground checks');
  } finally { current.dispose(); }
}

// 显式“就这条接着聊”：未核实原答时不借上一段发送；晚到的核对也不能附到下一句。
for (const mode of ['same', 'cold', 'other-draft', 'cancel', 'denied', 'switch']) {
  const calls = [];
  let release, typing = false;
  const page = id => ({thread: {id, archived:false}, messages:[
    {id:11, role:'user', speaker:'user', status:'done', parent_id:null, parts:[{type:'text',text:'留原色'}]},
    {id:12, role:'assistant', speaker:'nijika', status:'done', parent_id:11, parts:[{type:'text',text:'收到'}]},
  ]});
  let waiting = false;
  globalThis.fetch = async (path,init) => {
    if (init.method === 'POST') {
      calls.push([path, JSON.parse(init.body)]);
      return new Response('event: done\ndata: {}\n\n');
    }
    const id = Number(path.match(/threads\/(\d+)/)?.[1]);
    if (waiting) return new Promise(resolve => {
      release = () => resolve(mode === 'denied' ? Response.json({}, {status:403}) : Response.json(page(id)));
    });
    return Response.json(page(id));
  };
  const view = createAskStore();
  const state = () => view.getSnapshot();
  try {
    if (mode !== 'cold') { view.open(64); await tick(0); }
    waiting = true;
    const target = mode === 'same' || mode === 'denied' ? 64 : 65;
    const check = view.continueCard(target, {itemId:43, messageId:12, title:'海报', answer:'留原色'}, () => typing);
    assert.equal(state().cardCheck, 'pending');
    typing = mode !== 'cold';
    view.send('按这一条继续', []);
    assert.equal(calls.length,0);
    if (mode === 'cancel') view.cancelCardCheck();
    if (mode === 'switch') { waiting = false; view.open(88); await tick(0); }
    release();
    await check;
    assert.equal(calls.length,0);
    if (mode === 'denied' || mode === 'other-draft') {
      assert.equal(state().cardCheck, 'unresolved');
      view.send('按这一条继续', []);
      assert.equal(calls.length,0);
      view.cancelCardCheck();
    }
    const verified = mode === 'same' || mode === 'cold';
    assert.equal(state().cardCheck, undefined);
    assert.equal(state().topic?.scope.object, verified ? 'item:43' : undefined);
    const expected = mode === 'switch' ? 88 : verified ? target : 64;
    assert.equal(state().active.id,expected);
    view.send('按这一条继续', []);
    await tick(0);
    assert.equal(calls.length,1);
    const [[path,body]] = calls;
    assert.equal(path, '/api/chat/threads/'+expected+'/messages');
    assert.equal(body.scope?.object,verified ? 'item:43' : undefined);
    assert.equal(body.parent_id,12);
    console.log('PASS explicit card handoff',mode);
  } finally { view.dispose(); }
}

// 冷开空白输入框：默认主聊列表晚于接续结果时，不能把正写的草稿切走。
for (const mode of ['rejected-draft', 'cancel-draft', 'ordinary-pin']) {
  let resolveList, resolveCard, editing = false;
  globalThis.fetch = async (path,init) => {
    assert.notEqual(init.method,'POST');
    if (path.startsWith('/api/chat/threads?')) return new Promise(resolve => {
      resolveList = () => resolve(Response.json({threads:[], pinned:[{id:91,pin:'main'}]}));
    });
    if (path.startsWith('/api/chat/threads/87?')) return new Promise(resolve => {
      resolveCard = () => resolve(Response.json({thread:{id:87,archived:false},messages:[]}));
    });
    return Response.json({});
  };
  const view = createAskStore({pins:true});
  try {
    view.start();
    if (mode !== 'ordinary-pin') {
      const checking = view.continueCard(87,{itemId:43,messageId:12,title:'海报',answer:'留原色'},()=>editing);
      editing = true;
      if (mode === 'cancel-draft') view.cancelCardCheck(true);
      resolveCard();
      await checking;
    }
    resolveList();
    await tick(0);
    assert.equal(view.getSnapshot().active.id, mode === 'ordinary-pin' ? 91 : null);
    assert.equal(view.getSnapshot().cardCheck, mode === 'rejected-draft' ? 'unresolved' : undefined);
    console.log('PASS late main list',mode);
  } finally { view.dispose(); }
}
mock.timers.reset();
