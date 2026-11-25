import assert from 'node:assert/strict';
class Node {
  constructor(tag = '') { this.style = {}; this.tag = tag; this.children = []; this.listeners = {}; this.attrs = {}; this.nodeType = 1; this.value = ''; this.classList = {toggle(){}, add(){}, remove(){}}; }
  setAttribute(k,v) { this.attrs[k] = v; if (k === 'class') this.className = v; }
  addEventListener(k,fn) { this.listeners[k] = fn; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  closest() { return null; }
  focus() {} setSelectionRange() {}
  get textContent() { return this._text ?? this.children.map(c => c.textContent || '').join(''); }
  set textContent(v) { this._text = v; }
}
globalThis.document = {documentElement:{dataset:{}}, createElement: t => new Node(t), createElementNS: (_,t) => new Node(t), createTextNode: t => ({nodeType:3,textContent:t}), getElementById: () => null};
globalThis.window = {location: {search: '', hash: ''}};
globalThis.location = window.location;
globalThis.sessionStorage = {getItem: () => null};
// 气泡和整页对话是同一份（计划阶段 2.2）：历史读 /api/chat/threads，说话走 /api/chat/bubble（事件流）
let posts = 0;const requests=[];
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
    await new Promise(r => setTimeout(r, 50));
    return sse([
      ['start', { thread: { id: 7, title: '' }, user: { id: 1 }, assistant: { id: 2 } }],
      ['nijika', { message_id: 2, text: '真实中间回复', said: '', status: '', steps: [], ops: [] }],
      ['done', { message: { id: 2, status: 'done', parts: [{ type: 'text', text: '助手的真实最终回复' }] } }],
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
assert.ok(ui.root.textContent.includes('助手的真实最终回复'), ui.root.textContent);
assert.ok(!ui.root.textContent.includes('已经替你办妥'));
const normalized = normalizeObservatory({rhythm_telemetry:{hourly_spectrum:[{hour:9,minutes:20,label:'enc:v1:opaque'}]}});
assert.ok(!JSON.stringify(normalized.rhythm).includes('enc:v1:'));
assert.equal(normalized.rhythm.hourly[0].label, '屏幕活跃 20 分钟');
console.log('space behavior ok');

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

// 气泡和整页是同一段（2026-11-16 需求说明：「同一段，那句照旧隔离」）：换了页面话题也接着同一段，
// 但每一句都带着当时的页面话题（scope），她那一轮照旧只围绕这一页。
let scene={area:'同听音乐',title:'歌曲A',scope:{area:'music',object:'a'},focus:{title:'歌曲A',subtitle:'歌手A'}};
const musicDraft=createConversationDraft();
const scoped=createOmniConverse({draft:musicDraft,getSceneContext:()=>scene});
async function say(text){scoped.input.value=text;scoped.input.listeners.keydown({key:'Enter',preventDefault(){}});await new Promise(r=>setTimeout(r,800));}
await say('歌词错了');assert.equal(requests.at(-1).thread_id,undefined);assert.equal(requests.at(-1).focus.title,'歌曲A');assert.equal(requests.at(-1).scope.area,'music');
await say('这句呢');assert.equal(requests.at(-1).thread_id,7);
scene={area:'同听音乐',title:'歌曲B',scope:{area:'music',object:'b'},focus:{title:'歌曲B'}};
await say('这首呢');assert.equal(requests.at(-1).thread_id,7);assert.equal(requests.at(-1).scope.object,'b');
scene={area:'日历',title:'日历',scope:{area:'calendar',object:''}};
await say('今天的安排');assert.equal(requests.at(-1).thread_id,7);assert.equal(requests.at(-1).scope.area,'calendar');
console.log('bubble keeps one conversation, each line keeps its page scope ok');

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
  globalThis.fetch = recentFetch;
  console.log('bubble full page opens the conversation it continues ok');
}
