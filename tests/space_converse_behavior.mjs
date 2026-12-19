import assert from 'node:assert/strict';
class Node {
  constructor(tag = '') { this.style = {}; this.tag = tag; this.children = []; this.listeners = {}; this.attrs = {}; this.nodeType = 1; this.value = ''; this.classList = {toggle(){}, add(){}, remove(){}}; }
  setAttribute(k,v) { this.attrs[k] = v; if (k === 'class') this.className = v; }
  addEventListener(k,fn) { this.listeners[k] = fn; }
  append(...nodes) { this.children.push(...nodes); }
  get firstElementChild() { return this.children[0] ?? null; }
  get nextElementSibling() {
    const siblings = this.parentNode?.children ?? [];
    return siblings[siblings.indexOf(this) + 1] ?? null;
  }
  remove() {
    if (!this.parentNode) return;
    const siblings = this.parentNode.children;
    siblings.splice(siblings.indexOf(this), 1);
    this.parentNode = null;
  }
  insertBefore(node, cursor) {
    node.remove();
    node.parentNode = this;
    this.children.splice(cursor ? this.children.indexOf(cursor) : this.children.length, 0, node);
    return node;
  }
  replaceChildren(...nodes) { this.children = nodes; }
  closest() { return null; }
  focus() {} setSelectionRange() {}
  get textContent() { return this._text ?? this.children.map(c => c.textContent || '').join(''); }
  set textContent(v) { this._text = v; }
}
globalThis.document = {querySelector:()=>null, documentElement:{dataset:{}}, createElement: t => new Node(t), createElementNS: (_,t) => new Node(t), createTextNode: t => ({nodeType:3,textContent:t}), getElementById: () => null};
globalThis.window = {location: {search: '', hash: ''}};
globalThis.location = window.location;
globalThis.sessionStorage = {getItem: () => null};
globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
// 气泡和整页对话是同一份（计划阶段 2.2）：历史读 /api/chat/threads，说话走 /api/chat/bubble（事件流）
let posts = 0;const requests=[];
let resumeReply;
const enc = new TextEncoder();
const sse = (events) => ({ ok: true, status: 200, body: { getReader() {
  const chunks = events.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`);
  let i = 0;
  return { read: async () => (i < chunks.length ? { value: enc.encode(chunks[i++]), done: false } : { done: true }) };
} } });
globalThis.fetch = async (url, opts = {}) => {
  if (url.startsWith('/api/chat/current')) return {ok:true,json:async () => ({thread: null, spoken_at: null, fresh: false})};   // 「当前这一段」（2026-11-22）：还没有
  if (url === '/api/chat/bubble') {
    posts++; requests.push(JSON.parse(opts.body));
    if (requests.at(-1).text === '说说歌曲B') await new Promise(resolve => { resumeReply = resolve; });
    await new Promise(r => setTimeout(r, 50));
    return sse([
      ['start', { thread: { id: 7, title: '' }, user: { id: 1 }, assistant: { id: 2 } }],
      ['nijika', { message_id: 2, steers: ['流中补充'], text: '真实中间回复', said: '', status: '', steps: [], ops: [] }],
      ['done', { message: { id: 2, status: 'done', parts: [
        {type:'steer',text:'只留清晨版。'}, {type:'steer',text:'不要转发。',missed:true},
        {type:'text',text:'虹夏的真实最终回复'}] } }],
    ]);
  }
  throw Error(`unexpected ${url}`);
};
const {createOmniConverse} = await import('../hakoniwa/static/space/omni-converse.js');
const {normalizeObservatory} = await import('../hakoniwa/static/space/space-api.js');
const ui = createOmniConverse();
ui.input.value = '你好';
ui.input.listeners.keydown({key:'Enter',preventDefault(){}});
ui.input.listeners.keydown({key:'Enter',preventDefault(){}});
await new Promise(resolve => setTimeout(resolve, 800));
assert.equal(posts,1);
assert.ok(ui.root.textContent.includes('虹夏的真实最终回复'), ui.root.textContent);
assert.ok(!ui.root.textContent.includes('已经替你办妥'));
assert.match(ui.root.textContent, /你补充只留清晨版。你补充 · 未确认这轮收到不要转发。虹夏的真实最终回复/);
assert.doesNotMatch(ui.root.textContent, /流中补充/);
const normalized = normalizeObservatory({rhythm_telemetry:{hourly_spectrum:[{hour:9,minutes:20,label:'enc:v1:opaque'}]}});
assert.ok(!JSON.stringify(normalized.rhythm).includes('enc:v1:'));
assert.equal(normalized.rhythm.hourly[0].label, '屏幕活跃 20 分钟');
console.log('space behavior ok');


// On an open connection the POST can be slow before the application acknowledges it.
{
  const originalFetch = globalThis.fetch;
  let accept, respond, writes = 0;
  globalThis.fetch = async (url, opts) => {
    if (url !== '/api/chat/bubble') return originalFetch(url, opts);
    writes++;
    await new Promise(r => { accept = r; });
    return {ok: true, status: 200, body: {getReader() {
      let i = 0;
      return {read: async () => {
        if (i++ === 0) return {value: enc.encode('event: start\ndata: {"thread":{"id":6},"user":{"id":9},"assistant":{"id":10}}\n\n'), done:false};
        if (i === 2) {
          await new Promise(r => { respond = r; });
          return {value: enc.encode('event: done\ndata: {"message":{"id":10,"status":"done","parts":[{"type":"text","text":"两只钟并不同时响。"}]}}\n\n'), done:false};
        }
        return {done:true};
      }};
    }}};
  };
  const spin = async fn => { for (let i=0;i<80&&!fn();i++) await new Promise(r=>setTimeout(r,10)); assert.ok(fn()); };
  const bubble=createOmniConverse();
  try {
    bubble.input.value='两只钟是同时响的吗？';
    bubble.input.listeners.keydown({key:'Enter',preventDefault(){}});
    await spin(()=>accept);
    assert.match(bubble.root.textContent,/正在发送/);
    assert.doesNotMatch(bubble.root.textContent,/正在想|已送达/);
    accept();
    await spin(()=>respond);
    assert.match(bubble.root.textContent,/已送达，等回复/);
    respond();
    await spin(()=>bubble.root.textContent.includes('两只钟并不同时响。'));
    assert.doesNotMatch(bubble.root.textContent,/正在发送|已送达，等回复/);
    assert.equal(writes,1);
  } finally { accept?.(); respond?.(); bubble.dispose(); globalThis.fetch=originalFetch; }
}


// A 请求已交出但还没收到编号，此时停下并发 B。A 迟到只能停 A，不得夺走 B 的停止目标。
{
  const base = globalThis.fetch, stops = [], streams = [];
  const tick = () => new Promise(r => setImmediate(r));
  const gate = () => {
    let next;
    const response = {ok: true, body: {getReader: () => ({read: () => new Promise(r => { next = r; })})}};
    return {response, async frame(id) {
      await tick();
      const resume = next;
      next = null;
      assert.ok(resume);
      resume(id === undefined ? {done:true} : {done:false, value:enc.encode(
        'event: start\ndata: ' + JSON.stringify({thread:{id:7},assistant:{id}}) + '\n\n')});
      await tick();
    }};
  };
  globalThis.fetch = async (path, opts) => {
    if (path === '/api/chat/bubble') {
      const stream = gate();
      streams.push(stream);
      return stream.response;
    }
    if (path.endsWith('/stop')) { stops.push(path); return {ok:true,json:async()=>({})}; }
    if (path.includes('/events?')) return sse([]);
    return base(path, opts);
  };
  const bubble = createOmniConverse();
  const say = async text => {
    bubble.input.value = text;
    bubble.input.listeners.keydown({key:'Enter',preventDefault(){}});
    await tick();
    return streams.at(-1);
  };
  try {
    const a = await say('甲');
    await bubble.stopSending();
    assert.match(bubble.root.textContent, /未确认停止/);
    const b = await say('乙');
    for (const invalid of [0,-1,1.5,'14',Number.MAX_SAFE_INTEGER+1]) await b.frame(invalid);
    assert.doesNotMatch(bubble.root.textContent, /已送达/);
    await b.frame(14);
    await a.frame(10);
    await a.frame(18);
    await a.frame();
    assert.deepEqual(stops, ['/api/chat/messages/10/stop']);
    assert.equal(bubble.isSending(), true);
    await bubble.stopSending();
    assert.deepEqual(stops, ['/api/chat/messages/10/stop','/api/chat/messages/14/stop']);
    await b.frame();
    assert.match(bubble.root.textContent, /回复未收全/);
    const c = await say('未确认的原稿');
    await c.frame();
    assert.equal(bubble.input.value, '未确认的原稿');
    assert.match(bubble.root.textContent, /无法确认是否送达/);
    assert.doesNotMatch(bubble.root.textContent, /再发一次|已送达/);
    assert.equal(streams.length, 3);
  } finally { bubble.dispose(); globalThis.fetch = base; }
}


// 没有编号的 200 读错/网关失败不是明确拒绝；同一气泡保留后写的字和原稿，不自动查别段或重发。
{
  const originalFetch = globalThis.fetch, byId = document.getElementById;
  try {
    for (const status of [200, 408, 499, 503, 403]) {
      const toast = new Node(), calls = [];
      toast.dataset = {};
      document.getElementById = id => id === 'toast-host' ? toast : null;
      const bubble = createOmniConverse();
      let release;
      globalThis.fetch = async (path, opts) => {
        calls.push(path);
        if (path.startsWith('/api/chat/current')) return originalFetch(path, opts);
        assert.equal(path, '/api/chat/bubble');
        await new Promise(r => { release = r; });
        return {status, ok:status===200, json:async()=>({error:'rejected'}),
          body:{getReader:()=>({read:async()=>{throw new TypeError('connection lost');}})}};
      };
      bubble.input.value = '已按发送的原话';
      bubble.input.listeners.keydown({key:'Enter',preventDefault(){}});
      await new Promise(r=>setImmediate(r));
      bubble.input.value = '后来补写';
      bubble.input.listeners.input();
      release();
      await new Promise(r=>setImmediate(r));
      assert.deepEqual(calls, ['/api/chat/current?main=1','/api/chat/bubble']);
      assert.equal(bubble.input.value, '已按发送的原话\n后来补写');
      if (status === 403) assert.match(bubble.root.textContent, /没送到/);
      else {
        for (const text of [bubble.root.textContent, toast.textContent]) {
          assert.match(text, /无法确认是否送达/);
          assert.doesNotMatch(text, /没送到|重试|再发一次|已送达/);
        }
      }
      bubble.dispose();
    }
  } finally { globalThis.fetch = originalFetch; document.getElementById = byId; }
}

// 两个输入入口共享文字、附件、在途上传锁；失败恢复也不能盖掉新草稿。
const {createConversationDraft, createDraftComposer} = await import('../hakoniwa/static/space/conversation-draft.js');
const draft = createConversationDraft();
const a = createDraftComposer(draft, {compact:true, onSend(){}});
const b = createDraftComposer(draft, {onSend(){}});
a.input.value = '第一行\n第二行'; a.input.listeners.input();
assert.equal(b.input.value, a.input.value);
draft.update({files:[{id:'a',name:'小票.png'}]});
assert.ok(a.tray.textContent.includes('小票.png') && b.tray.textContent.includes('小票.png'));
const snap = draft.take(); assert.equal(a.input.value,''); assert.equal(b.input.value,'');
draft.update({text:'新写的'}); draft.restore(snap);
assert.equal(b.input.value,'第一行\n第二行\n新写的');
draft.update({busy:true}); assert.ok(a.sendBtn.disabled && b.sendBtn.disabled);
draft.update({busy:false,uploading:1}); assert.ok(a.sendBtn.disabled && b.sendBtn.disabled);
draft.update({uploading:0}); assert.equal(a.sendBtn.disabled,false);
console.log('shared draft behavior ok');

// 气泡和整页是同一段（2026-11-16 需求：「同一段，那句照旧隔离」）：换了页面话题也接着同一段，
// 但每一句都带着当时的页面话题（scope），她那一轮照旧只围绕这一页。
let scene={area:'同听音乐',title:'歌曲A',scope:{area:'music',object:'a'},focus:{title:'歌曲A',subtitle:'歌手A'}};
const musicDraft=createConversationDraft();
const scoped=createOmniConverse({draft:musicDraft,getSceneContext:()=>scene});
async function say(text){scoped.input.value=text;scoped.input.listeners.keydown({key:'Enter',preventDefault(){}});await new Promise(r=>setTimeout(r,800));}
await say('歌词错了');assert.equal(requests.at(-1).thread_id,undefined);assert.equal(requests.at(-1).focus.title,'歌曲A');assert.equal(requests.at(-1).scope.area,'music');
await say('这句呢');assert.equal(requests.at(-1).thread_id,7);
scene={area:'同听音乐',title:'歌曲B',scope:{area:'music',object:'b'},focus:{title:'歌曲B'}};
await say('这首呢');assert.equal(requests.at(-1).thread_id,7);assert.equal(requests.at(-1).scope.object,'b');
// 同名不同版：点选非正在播放的版本后，空白重开取播放器；未发送的草稿仍归原版。
const {songTalkContext} = await import('../hakoniwa/static/space/space-stay.js');
const songFocus = id => songTalkContext({id, title:'同曲异版', artist:'同一歌手'});
scene = songFocus('b');
scoped.askWithContext(songFocus('a'));
await scoped.prime({reopened:true});
await say('现在这版呢');
assert.equal(requests.at(-1).scope.object, 'b');
assert.equal(requests.at(-1).focus.id, 'b');
scoped.askWithContext(songFocus('a'));
musicDraft.update({text:'前奏那一拍'});
await scoped.prime({reopened:true});
assert.equal(scoped.input.value, '前奏那一拍');
await say(scoped.input.value);
assert.equal(requests.at(-1).focus.id, 'a');
await scoped.prime({reopened:false});
await say('接着上句');
assert.equal(requests.at(-1).scope.object, 'a');
scoped.askWithContext({ ...scene, prompt: '说说歌曲B' });
scoped.input.listeners.keydown({key:'Enter', preventDefault(){}});
while (!resumeReply) await new Promise(resolve => setTimeout(resolve, 0));
assert.ok(scoped.isSending());
scene = {area:'台面', title:'台面', scope:{area:'desk', object:''}};
scoped.setPresence('同看 · 台面');
(scoped.setSceneContext ?? scoped.syncContext)();
assert.equal(requests.at(-1).scope.object, 'b');
resumeReply();
await new Promise(r => setTimeout(r, 100));
await say('台面上还有什么');
assert.equal(requests.at(-1).thread_id, 7);
assert.equal(requests.at(-1).scope.area, 'desk');
assert.equal(requests.at(-1).focus.title, '台面');
scene={area:'日历',title:'日历',scope:{area:'calendar',object:''}};
await say('今天的安排');assert.equal(requests.at(-1).thread_id,7);assert.equal(requests.at(-1).scope.area,'calendar');
console.log('bubble keeps one conversation, each line keeps its page scope ok');

// 2026-12-01 线上真实事故（run 1014/1015）：从页面按钮点「带去对话」后留在同一页追问第 2 句，
// 1) ctx.context 必须保留进 focus.summary；2) 同一场景下连续追问保持相同 scope/focus 不断链；
// 3) 一旦底层场景切到另一封邮件，自动切回新场景，不卡在旧邮件上；4) 字符串参数不丢字。
scene = {
  area: '邮箱', title: 'eBay identity verification',
  context: '当前正在看邮件会话 thread=t1（最新 id=1a22f813c9430ce8）',
  scope: { area: 'mail', object: 'mail:1a22f813c9430ce8' },
  focus: { app_label: '邮箱', collection: 'mail', id: '1a22f813c9430ce8', title: 'eBay identity verification' },
};
scoped.askWithContext({
  area: '来信', title: 'eBay identity verification',
  context: '当前正在看邮件会话 thread=t1（最新 id=1a22f813c9430ce8）',
  prompt: '帮我看看这封信',
});
await say('帮我看看这封信');
const turn1Req = requests.at(-1);
assert.equal(turn1Req.focus.summary, '当前正在看邮件会话 thread=t1（最新 id=1a22f813c9430ce8）');
await say('这个里面需要补交什么东西呢');
const turn2Req = requests.at(-1);
assert.deepEqual(turn2Req.scope, turn1Req.scope, '留在同一封信追问时 scope 必须与第 1 句一致，防止后端断链重开会话');
scene = {
  area: '邮箱', title: '另一封新邮件',
  scope: { area: 'mail', object: 'mail:other999' },
  focus: { app_label: '邮箱', collection: 'mail', id: 'other999', title: '另一封新邮件' },
};
await say('这封呢');
const turn3Req = requests.at(-1);
assert.equal(turn3Req.scope.object, 'mail:other999', '底层切换到另一封邮件后自动切到新场景');
assert.equal(turn3Req.focus.id, 'other999');
scoped.askWithContext('直接传字符串也不丢内容');
assert.equal(scoped.input.value, '直接传字符串也不丢内容');
console.log('bubble follow-up keeps scope chain, forwards context summary, and tracks item switch ok');

// 2026-11-16 本地实测的毛病：还没说话就点气泡的「整页」，那时没取过最近那段，整页开的是新对话，
// 而发出去的话会接进最近那段，两边对不上。现在点「整页」先取最近那段，整页打开的就是它。
{
  const recentFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts) => {
    if (url.startsWith('/api/chat/current')) return {ok:true,status:200,json:async () => ({thread:{id:9,title:'中期发表的准备'},spoken_at:new Date().toISOString(),fresh:true})};
    if (url.startsWith('/api/chat/threads/9')) return {ok:true,status:200,json:async () => ({thread:{id:9,title:'中期发表的准备'},messages:[{id:1,parent_id:null,role:'user',parts:[{type:'text',text:'组会改时间了吗'}]}]})};
    return recentFetch(url, opts);
  };
  const pageDraft = createConversationDraft();
  let openedWith;
  const ui2 = createOmniConverse({draft:pageDraft,getSceneContext:()=>({area:'日历',title:'日历',scope:{area:'calendar',object:''}}),onOpenPage:()=>{openedWith=pageDraft.state.chatThread;}});
  const findBtn = (n, label) => n?.attrs?.['aria-label'] === label || n?.attrs?.title === label ? n : (n?.children || []).map(c => findBtn(c, label)).find(Boolean);
  const pageBtn = findBtn(ui2.root, '整页对话');
  assert.ok(pageBtn, '气泡上有「整页」');
  await pageBtn.listeners.click();
  await new Promise(r => setTimeout(r, 50));
  assert.equal(openedWith, 9, '点「整页」打开的是气泡接着的那一段，不是新对话');
  pageDraft.update({ topic: { area: '台面', title: '台面 · 学生证补办' } });
  const topicChipText = ui2.root.textContent;
  assert.ok(topicChipText.includes('台面 · 学生证补办') && !topicChipText.includes('台面 · 台面 · '), `话题签不得重复前缀: ${topicChipText}`);
  globalThis.fetch = recentFetch;
  console.log('bubble full page opens the conversation it continues ok');
}

// 拉最新页会清未读：把「说话」栏留在台面但收起记录，不是看过回报。
{
  const previous = { fetch, setTimeout };
  let tick, reads = 0;
  globalThis.setTimeout = (fn, ms, ...args) => {
    if (ms !== 2500) return previous.setTimeout(fn, ms, ...args);
    tick = fn; return 0;
  };
  const reply = text => ({id:2,role:'assistant',status:'done',parts:[{type:'text',text}]});
  globalThis.fetch = async (url, opts) => {
    if (url === '/api/chat/bubble') return sse([
      ['start',{thread:{id:8},assistant:{id:2}}],
      ['done',{message:reply('在核对'),pending_followup:true}],
    ]);
    if (url.startsWith('/api/chat/threads/8?')) {
      reads++;
      return {ok:true,json:async () => ({thread:{id:8},messages:[reply('原话题的追发')]})};
    }
    return previous.fetch(url, opts);
  };
  try {
    const bubble = createOmniConverse();
    await bubble.askWithContext({prompt:'核对一下',autoSend:true});
    assert.ok(bubble.closeDrawer());
    tick();   // 模拟已排入事件循环、来不及取消的旧回调。
    bubble.refreshIfIdle();
    assert.equal(reads, 0);
    assert.equal(bubble.isDrawerOpen(), false);
    const hint = bubble.root.children.find(n => n.className === 'sp-omni-idle-hint');
    hint.listeners.click();
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(reads, 1);
    assert.ok(bubble.root.textContent.includes('原话题的追发'));
    bubble.dispose();
  } finally { Object.assign(globalThis, previous); }
}

// 首次预取「接着哪一段」期间已收起或切到后台，不许让慢回包再去读掉刚到的结果。
{
  const originalFetch = fetch;
  let release, reads = 0, summoned = true;
  globalThis.fetch = async url => {
    if (url.startsWith('/api/chat/current')) {
      await new Promise(resolve => { release = resolve; });
      return {ok:true,json:async () => ({main_thread:{id:11}})};
    }
    assert.ok(url.startsWith('/api/chat/threads/11?'));
    reads++;
    return {ok:true,json:async () => ({thread:{id:11},messages:[]})};
  };
  const bubble = createOmniConverse();
  bubble.root.closest = () => ({classList:{contains:k => k === 'is-chat-summoned' && summoned, toggle() {} }});
  try {
    const first = bubble.prime();
    summoned = false;
    bubble.closeDrawer();
    release();
    await first;
    assert.equal(reads, 0);
    summoned = true;
    const reopened = bubble.prime();
    release();
    await reopened;
    assert.equal(reads, 1);
    assert.equal(bubble.thread(), 11);
  } finally { globalThis.fetch = originalFetch; bubble.dispose(); }
}

// 从整页接回一段已在后台查办的历史：即使错过推送，重新展开时也须看见回执。
{
  const original = globalThis.fetch;
  const reads = [];
  let pending = true;
  globalThis.fetch = async url => {
    assert.equal(url, '/api/chat/threads/71?limit=40');
    reads.push(url);
    const text = pending ? '正在查办' : '甲已完成';
    return {ok:true,json:async () => ({thread:{id:71},pending_followup:pending,
      messages:[{id:pending?2:3,role:'assistant',status:'done',parts:[{type:'text',text}]}]})};
  };
  const bubble = createOmniConverse();
  try {
    const hint = bubble.root.children.find(n => n.className === 'sp-omni-idle-hint');
    await bubble.openThread(71);
    assert.ok(bubble.closeDrawer());
    pending = false;
    await bubble.prime({reopened:true});
    assert.equal(reads.length,1,'只呼出输入框不清未读');
    hint.listeners.click();
    await new Promise(resolve => setTimeout(resolve,0));
    assert.equal(reads.length,2);
    assert.ok(bubble.root.textContent.includes('甲已完成'));
    bubble.closeDrawer();
    hint.listeners.click();
    await new Promise(resolve => setTimeout(resolve,0));
    assert.equal(reads.length,2,'已经接到结果的不重复读');
  } finally { bubble.dispose(); globalThis.fetch = original; }
}

// 空稿点掉引用后再写或加附件：同页刷新、整页交接与实际提交都不应重新带上旧来源。
{
  const {topicOf} = await import('../hakoniwa/static/space/ask-view.js');
  const {createBubbleHandoff} = await import('../hakoniwa/static/space/bubble-handoff.js');
  const chip = n => n.className === 'sp-omni-topic-chip' ? n : (n.children || []).map(chip).find(Boolean);
  const book = {area:'阅读', title:'合成书', context:'只属于原段', scope:{area:'books',object:'7'}};
  for (const origin of [book, songFocus('a')]) {
    let scene = origin;
    const draft = createConversationDraft();
    const bar = createOmniConverse({draft, getSceneContext:()=>scene});
    for (const file of [false,true]) {
      bar.askWithContext(origin);
      chip(bar.root).listeners.click();
      bar.refreshSceneContext();
      draft.update({chatThread:7});
      if (file) {
        draft.update({uploading:1});
        draft.update({uploading:0, files:[{id:'fixture',name:'稿.txt'}]});
      } else draft.update({text:'另外一件事'});
      assert.equal(topicOf(draft.state),null);
      assert.ok(chip(bar.root).hidden);
      const n = posts;
      bar.input.listeners.keydown({key:'Enter',preventDefault(){}});
      for (let i=0;i<100 && bar.isSending();i++) await new Promise(r=>setTimeout(r,10));
      assert.equal(posts,n+1);
      assert.equal(requests.at(-1).scope,undefined);
      assert.equal(requests.at(-1).focus,undefined);
      assert.deepEqual(requests.at(-1).file_ids,file?['fixture']:[]);
      draft.update({text:'下一句'});
      assert.deepEqual(draft.state.scope, origin.scope);
      draft.update({text:''});
    }
    chip(bar.root).listeners.click();
    bar.askWithContext(origin);
    assert.deepEqual(draft.state.scope,origin.scope);
    chip(bar.root).listeners.click();
    const pageDraft = createConversationDraft();
    const ask = {currentThread:()=>null,takeDraft:()=>({text:'在整页才写',files:[],sourceTopic:topicOf(pageDraft.state)})};
    const handoff = createBubbleHandoff({omni:bar,sceneDraft:draft,conversationDraft:pageDraft,getAsk:()=>ask,
      getPosture:()=>scene.scope.area, summonChat:()=>{},
      switchPosture:()=>{scene={scope:{area:'talk',object:''}}; bar.setSceneContext();}});
    handoff.toPage();
    assert.equal(topicOf(pageDraft.state),null);
    scene=origin;
    bar.setSceneContext();
    handoff.switched('talk',origin.scope.area,true,false);
    assert.equal(draft.state.text,'在整页才写');
    assert.equal(topicOf(draft.state),null);
    draft.update({text:''});
    bar.setSceneContext();
    chip(bar.root).listeners.click();
    scene = songFocus('b');
    bar.setSceneContext();
    draft.update({text:'只聊新版'});
    assert.deepEqual(draft.state.scope,scene.scope);
    // 只有本人显式选另一版才将现稿挂过去，和原有音乐入口一致。
    bar.askWithContext(songFocus('a'));
    assert.equal(draft.state.text,'只聊新版');
    assert.equal(topicOf(draft.state).scope.object,'a');
    draft.update({text:''});
    chip(bar.root).listeners.click();
    bar.dispose();
    const fresh = createConversationDraft();
    const next = createOmniConverse({draft:fresh,getSceneContext:()=>scene});
    fresh.update({text:'新的一句'});
    assert.equal(fresh.state.scope.object,'b');
    next.dispose();
  }
}
