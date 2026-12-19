import assert from 'node:assert/strict';
import {createMusicEngine} from '../hakoniwa/static/views/music-engine.js';
class Audio extends EventTarget {
 paused=true;currentTime=0;duration=100;volume=1;src='';
 async play(){this.paused=false;this.dispatchEvent(new Event('playing'));}
 pause(){this.paused=true;this.dispatchEvent(new Event('pause'));}
 load(){} removeAttribute(){this.src='';}
}
const storage={value:{},getItem(k){return this.value[k]??null},setItem(k,v){this.value[k]=v}};   // 和 localStorage 一样按键存
const audio=new Audio(), e=createMusicEngine({audio,storage});
await e.command('play',{songs:[{id:'a',title:'A'},{id:'b',title:'B'}]});
const rev=e.snapshot().revision;
await e.command('pause');
assert.equal((await e.command('resume',{}, {expectedRevision:rev})).reason,'superseded');
assert.equal(audio.paused,true);
audio.dispatchEvent(new Event('error'));
assert.equal(e.current().id,'a');assert.equal(e.snapshot().status,'error');
await e.command('retry');assert.equal(e.snapshot().status,'playing');
await e.command('play_next',{song:{id:'c'}});assert.deepEqual(e.snapshot().queue.map(s=>s.id),['a','c','b']);
await e.command('next');assert.equal(e.current().id,'c');
await e.command('play',{songs:[{id:'z'}]});await e.command('undo');assert.equal(e.current().id,'c');assert.equal(audio.paused,true);
await e.command('seek',{seconds:35});await e.command('pause');e.flushSave();
const restored=createMusicEngine({audio:new Audio(),storage});assert.equal(restored.current().id,'c');assert.equal(restored.audio.paused,true);
restored.audio.dispatchEvent(new Event('loadedmetadata'));assert.equal(restored.audio.currentTime,35);
await e.command('clear');assert.equal(e.current(),null);assert.equal(audio.src,'');
let release;const slow=new Audio();slow.play=()=>new Promise(r=>{release=r;});const race=createMusicEngine({audio:slow});
const pending=race.command('play',{songs:[{id:'a'}]});await race.command('pause');release();await pending;assert.equal(race.snapshot().status,'paused');
console.log('music engine: restoration, takeover, queue undo, failure and async race passed');

const stuck=new Audio();stuck.play=()=>new Promise(()=>{});const timeout=createMusicEngine({audio:stuck,playTimeout:5});
assert.equal((await timeout.command('play',{songs:[{id:'timeout'}]})).ok,false);
assert.equal(timeout.snapshot().status,'error');assert.equal(stuck.paused,true);
const version=e.snapshot().revision;assert.equal((await e.command('play',{songs:{}})).ok,false);assert.equal(e.snapshot().revision,version);

// 听歌历史（2026-11-10）：一次播放结束时报一条，带实际播放秒数、谁排的、怎么开始的
{
  const reports=[]; let n=0; const a=new Audio(), store={value:{},getItem(k){return this.value[k]??null},setItem(k,v){this.value[k]=v}};
  const h=createMusicEngine({audio:a,storage:store,report:r=>reports.push(r),uid:()=>`p${++n}`});
  const listen=(seconds)=>{a.currentTime=0;a.dispatchEvent(new Event('timeupdate'));for(let t=1;t<=seconds;t++){a.currentTime=t;a.dispatchEvent(new Event('timeupdate'));}};
  await h.command('play',{songs:[{id:'a',title:'A',artist:'X',duration:100,by:'nijika'},{id:'b',duration:100}]});
  assert.equal(h.snapshot().queue[0].by,undefined);                       // 用户自己点的歌，带着标记进来也不算她排的
  listen(20);await h.command('next');
  assert.deepEqual({...reports[0],started_ms:0},{play_id:reports[0].play_id,song:{id:'a',title:'A',artist:'X',album:undefined,albumId:undefined,duration:100},
    listened:20,position:20,duration:100,reason:'changed',resumed:false,queued_by:'user',started_by:'user',started_ms:0,
    play_source:'',rec_batch:''});                                      // 没说是从哪儿点开的：留空，不猜
  assert.ok(reports[0].started_ms>0);
  listen(95);a.dispatchEvent(new Event('ended'));
  assert.equal(reports.length,2);assert.equal(reports[1].reason,'ended');assert.equal(reports[1].position,95);assert.equal(reports[1].listened,95);
  assert.equal(a.paused,true);                                           // 队列放完，停下
  await h.command('enqueue',{song:{id:'c',duration:100}},{by:'nijika'});h.flushSave();
  assert.equal(h.snapshot().queue[2].by,'nijika');                        // 她排的带标记
  const kept=createMusicEngine({audio:new Audio(),storage:store});assert.equal(kept.snapshot().queue[2].by,'nijika');   // 刷新页面标记还在
  await h.command('resume');listen(5);a.dispatchEvent(new Event('ended'));  // 放完后又点了播放：算新的一次
  assert.equal(reports.length,3);assert.equal(reports[2].song.id,'b');assert.equal(reports[2].listened,5);
  assert.equal(h.current().id,'c');listen(3);h.flush();h.flush();
  assert.equal(reports.length,4);
  assert.deepEqual([reports[3].song.id,reports[3].reason,reports[3].queued_by,reports[3].started_by,reports[3].listened],['c','closed','nijika','auto',3]);
  assert.equal(new Set(reports.map(r=>r.play_id)).size,4);
  // 重试同一首不算新的一次；没真正放出声的不报
  const r2=[];const b=new Audio(),g=createMusicEngine({audio:b,report:r=>r2.push(r)});
  await g.command('enqueue',{song:{id:'q'}});await g.command('clear');assert.equal(r2.length,0);
  await g.command('play',{songs:[{id:'x',duration:100},{id:'y'}]});
  b.currentTime=0;b.dispatchEvent(new Event('timeupdate'));b.currentTime=1;b.dispatchEvent(new Event('timeupdate'));
  b.dispatchEvent(new Event('error'));await g.command('retry');assert.equal(r2.length,0);
  await g.command('next');assert.equal(r2.length,1);assert.equal(r2[0].listened,1);
  // 回归（2026-11-10 线上）：音频已经停在结尾、却由换歌来收尾时，记成放完，不记成换歌
  const r3=[];const c=new Audio(),k=createMusicEngine({audio:c,report:r=>r3.push(r)});
  await k.command('play',{songs:[{id:'m',duration:100},{id:'n',duration:100}]});
  c.currentTime=0;c.dispatchEvent(new Event('timeupdate'));c.currentTime=1;c.dispatchEvent(new Event('timeupdate'));
  c.currentTime=100;c.ended=true;await k.command('next');
  assert.equal(r3[0].reason,'ended');assert.equal(r3[0].position,100);
  // 恢复到结尾的歌再点播放是从头放，不算从中间接着放
  const st={value:JSON.stringify({queue:[{id:'e',duration:100}],index:0,position:100})};const d=new Audio(),r4=[];
  const z=createMusicEngine({audio:d,storage:{getItem:()=>st.value,setItem(){}} ,report:r=>r4.push(r)});
  d.currentTime=0;await z.command('resume');z.flush();assert.equal(r4[0].resumed,false);
  d.currentTime=40;await z.command('resume');z.flush();assert.equal(r4[1].resumed,true);
  console.log('music engine: play history reports passed');

// 这一听是从哪儿来的、属于她哪一批（迁移 208）：跟着歌进队列、存进本地、放完报上去
{
  const reports=[]; let n=0; const store={value:{},getItem(k){return this.value[k]??null},setItem(k,v){this.value[k]=v}};
  const e=createMusicEngine({audio:new Audio(),storage:store,report:r=>reports.push(r),uid:()=>`p${++n}`});
  // 电台推来的：服务端在歌上写了批次和来处，没说从哪一页点开 → 按来处算
  await e.command('play',{songs:[{id:'r1',title:'R',duration:100,radioStation:'radar',recBatch:'b-radio',recSurface:'radio'},{id:'r2',duration:100,radioStation:'radar',recBatch:'b-radio',recSurface:'radio'}]});
  assert.equal(e.snapshot().queue[0].playSource,'radio');
  // 在电台里给一首在线歌换了音源：还是电台推来的这一首，来处和批次要留着，不然这次收听就对不上那批推荐
  await e.command('replace_song',{targetId:'r2',song:{id:'r2-other-source',title:'R2',duration:101}});
  const swapped=e.snapshot().queue.find(s=>s.id==='r2-other-source');
  assert.deepEqual([swapped.playSource,swapped.recBatch,swapped.recSurface],['radio','b-radio','radio']);
  assert.deepEqual([e.snapshot().queue[0].recBatch,e.snapshot().queue[0].recSurface],['b-radio','radio']);
  // 页面点开的：页面标了来处就按页面的；标记留在队列里，刷新恢复后还在
  await e.command('play',{songs:[{id:'l1',duration:100,playSource:'library'},{id:'s1',duration:100,playSource:'search',recBatch:'b-old',recSurface:'foryou_daily'}]});
  assert.deepEqual(e.snapshot().queue.map(s=>s.playSource),['library','search']);   // 页面说了从哪儿点开的，就听页面的
  assert.equal(e.snapshot().queue[1].recBatch,'b-old');                           // 批次照样带着，按批次对账不受影响
  e.flushSave();
  const restored=createMusicEngine({audio:new Audio(),storage:store,report:()=>{}});
  assert.deepEqual(restored.snapshot().queue.map(s=>s.playSource),['library','search']);
  // 她排进来接着放的（快放完时她续的，来处记的是 pick）：算她排的
  await e.command('append_picks',{songs:[{id:'n1',duration:100,recBatch:'b-pick',recSurface:'pick'},{id:'n2',duration:100,recBatch:'b-nj',recSurface:'nijika'}]},{by:'nijika'});
  assert.deepEqual(e.snapshot().queue.slice(-2).map(s=>s.playSource),['nijika','nijika']);
  // 来路不对的值不进队列：不是文字、太长都收掉
  await e.command('enqueue',{song:{id:'x1',duration:100,recBatch:{bad:1},recSurface:42,playSource:['no']}});
  const bad=e.snapshot().queue.find(s=>s.id==='x1');
  assert.equal(bad.recBatch,undefined);assert.equal(bad.recSurface,undefined);assert.equal(bad.playSource,undefined);
  // 切歌时报上去：来处和批次原样带回（正在放的 l1 是从曲库点开的）
  const a=e.audio;a.currentTime=0;a.dispatchEvent(new Event('timeupdate'));
  for(let t=1;t<=30;t++){a.currentTime=t;a.dispatchEvent(new Event('timeupdate'));}
  await e.command('next');
  const last=reports[reports.length-1];
  assert.equal(last.song.id,'l1');
  assert.deepEqual([last.play_source,last.rec_batch],['library','']);
  // 老版本存下的队列里没有这些标记：照常能放，报上去的是空串
  const old=[];const o=createMusicEngine({audio:new Audio(),storage:{getItem:(k)=>k==='hakoniwa.music.v1'?JSON.stringify({queue:[{id:'o1',title:'O',duration:100}],index:0,position:0}):null,setItem(){}},report:r=>old.push(r),uid:()=>'p-old'});
  assert.equal(o.current().id,'o1');
  await o.command('resume');                                            // 刷新后是停着的，像平时一样点一下播放
  const b=o.audio;b.currentTime=0;b.dispatchEvent(new Event('timeupdate'));
  for(let t=1;t<=30;t++){b.currentTime=t;b.dispatchEvent(new Event('timeupdate'));}
  o.flush();                                                            // 听了一会儿关掉页面
  assert.equal(old.length,1);
  assert.deepEqual([old[0].play_source,old[0].rec_batch],['','']);       // 老队列里没有这些标记：报空串，后端照样收
}
}

// 虹夏接着排歌（2026-11-10）：空队列时也可正常排队待播（不自动起播）；区分 user 与 nijika 标记，单次不截断 20 首
{
  const a=new Audio(),h=createMusicEngine({audio:a});
  const emptyRes=await h.command('append_picks',{songs:[{id:'p0'}]},{by:'nijika'});
  assert.equal(emptyRes.ok,true);assert.equal(h.current().id,'p0');assert.equal(a.paused,true);   // 空队列排队待播，不强行自动起播
  await h.command('play',{songs:[{id:'u1'},{id:'u2'}],index:1});
  const rev=h.snapshot().revision;
  const r=await h.command('append_picks',{songs:[{id:'p1'},{id:'u1'},{id:'p2'},{id:'bad id'}]},{expectedRevision:rev,by:'nijika'});
  assert.deepEqual(h.snapshot().queue.map(s=>[s.id,s.by]),[['u1',undefined],['u2',undefined],['p1','nijika'],['p2','nijika']]);   // 队列里已有的不重复加
  assert.deepEqual(r.added.map(s=>s.id),['p1','p2']);assert.equal(h.current().id,'u2');assert.equal(a.paused,false);       // 正在放的不动
  assert.equal((await h.command('append_picks',{songs:[{id:'p3'}]},{expectedRevision:rev,by:'nijika'})).reason,'superseded'); // 状态变过了，旧安排不执行
  // 单次排歌不设 20 首截断；用户排入（by:'user'）不被 undo_picks 误删
  const big=Array.from({length:25},(_,i)=>({id:`alb${i}`}));
  const rBig=await h.command('append_picks',{songs:big,next:true},{by:'user'});
  assert.equal(rBig.added.length,25);
  assert.equal(h.snapshot().queue.filter(s=>s.by==='nijika').length,2);
  const u0=await h.command('undo_picks');
  assert.deepEqual(u0.removed.map(s=>s.id),['p1','p2']);
  assert.equal(h.snapshot().queue.filter(s=>s.id.startsWith('alb')).length,25);                                              // 用户排的整张专辑完好保留
  await h.command('play',{songs:[{id:'u1'},{id:'u2'}],index:1});
  await h.command('append_picks',{songs:[{id:'p1'},{id:'p2'}]},{by:'nijika'});
  await h.command('enqueue',{song:{id:'u3'}});
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['u1','u2','u3','p1','p2']);                                              // 用户加到最后：排在她接的前面
  await h.command('next');assert.equal(h.current().id,'u3');await h.command('next');                                          // 放到 p1
  const u=await h.command('undo_picks');
  assert.deepEqual(u.removed.map(s=>s.id),['p2']);                                                                           // 正在放的那首不撤，用户排的不撤
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['u1','u2','u3','p1']);assert.equal(h.current().id,'p1');
  // 异步 queueStore（IndexedDB）持久化：几百首队列可完整保存与异步恢复
  let savedBlob=null;
  const qStore={async save(v){savedBlob=structuredClone(v);},async load(){return savedBlob;}};
  const a2=new Audio(),eSave=createMusicEngine({audio:a2,queueStore:qStore});
  const longList=Array.from({length:320},(_,i)=>({id:`long${i}`,title:`歌${i}`}));
  await eSave.command('play',{songs:longList,index:42});
  eSave.flushSave();
  await new Promise(ok=>setTimeout(ok,5));
  assert.equal(savedBlob.queue.length,320);assert.equal(savedBlob.index,42);
  const a3=new Audio(),eLoad=createMusicEngine({audio:a3,queueStore:qStore});
  await new Promise(ok=>setTimeout(ok,5));
  assert.equal(eLoad.snapshot().queue.length,320);assert.equal(eLoad.current().id,'long42');
  // 缺 coverArt 时按 albumId 或歌曲 id 自动补齐 al-/mf- 前缀，多碟冒号编号原样保留
  await h.command('play',{songs:[{id:'s1',albumId:'alb9'},{id:'s2'},{id:'s3',coverArt:'dc-3gSYEit2Bo8Jfkgu7RjzmO:1_0'}]});
  assert.deepEqual(h.snapshot().queue.map(s=>s.coverArt),['al-alb9','mf-s2','dc-3gSYEit2Bo8Jfkgu7RjzmO:1_0']);
  console.log('music engine: nijika picks append-only and undo passed');
}

// 对话里挑的歌默认是「下一首」：插在正在放的后面，排在旧队列（比如《7 Senses》）前面；tail 才落到队尾。
{
  const a=new Audio(),h=createMusicEngine({audio:a});
  await h.command('play',{songs:[{id:'now',title:'正在放'},{id:'7senses',title:'7 Senses'},{id:'old',title:'更后面'}]});
  const rev=h.snapshot().revision;
  const r=await h.command('append_picks',{songs:[
    {id:'pick1',title:'新的一',why:'像刚才那首'},
    {id:'pick2',title:'新的二'},
    {id:'7senses',title:'7 Senses'},
    {id:'bad id'},
  ],next:true},{by:'nijika'});
  assert.deepEqual(r.added.map(s=>s.id),['pick1','pick2']);
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['now','pick1','pick2','7senses','old']);
  const up=h.snapshot().queue.slice(h.snapshot().index+1,h.snapshot().index+4);
  assert.equal(up[0].id,'pick1');
  assert.equal(up[0].by,'nijika');
  assert.equal(up[0].why,'像刚才那首');
  assert.equal(h.current().id,'now');
  assert.equal(a.paused,false);
  assert.notEqual(h.snapshot().revision,rev);          // 版本号变了，但歌还在放
  await h.command('append_picks',{songs:[{id:'tail1',title:'队尾'}],next:false},{by:'nijika'});
  assert.equal(h.snapshot().queue.at(-1).id,'tail1');
  assert.equal(h.snapshot().queue[h.snapshot().index+1].id,'pick1');   // 加到队尾不把「下一首」换掉
  console.log('music engine: pick inserts as next, not behind the old queue');
}

// 2026-11-18：队列不设首数上限；切到队列里别的歌（下一首、点队列里的某首）不剪掉前面放过的；她挑好的那批不因为暂停、切歌作废；队列放完时等外面接歌
{
  const a=new Audio(),store={value:{},getItem(k){return this.value[k]??null},setItem(k,v){this.value[k]=v;this.writes=(this.writes||0)+(k==='hakoniwa.music.v1'?1:0)}};
  const h=createMusicEngine({audio:a,storage:store});
  await h.command('play',{songs:Array.from({length:3000},(_,i)=>({id:`s${i}`}))});
  assert.equal(h.snapshot().queue.length,3000);                                                              // 原来截成 2000
  for(let i=0;i<6;i++)await h.command('next');
  await h.command('jump',{index:2500});
  assert.equal(h.current().id,'s2500');assert.equal(h.snapshot().queue.length,3000);assert.equal(h.snapshot().index,2500);   // 原来前面只留 20 首
  await h.command('jump',{index:1});assert.equal(h.current().id,'s1');                                        // 放过的还在，能跳回去
  await h.command('previous');assert.equal(h.current().id,'s0');h.flushSave();
  // 放的时候每 2 秒只写进度，不把三千首的队列再写一遍；刷新后回到同一首、同一个进度
  const before=store.writes;
  a.currentTime=42;a.paused=false;let t=Date.now;Date.now=()=>t()+5000;a.dispatchEvent(new Event('timeupdate'));Date.now=t;
  assert.equal(store.writes,before);assert.equal(JSON.parse(store.value['hakoniwa.music.v1.pos']).position,42);
  const back=createMusicEngine({audio:new Audio(),storage:store});
  assert.equal(back.snapshot().queue.length,3000);assert.equal(back.current().id,'s0');
  back.audio.dispatchEvent(new Event('loadedmetadata'));assert.equal(back.audio.currentTime,42);
  // 刷新页面恢复出来的旧长队列原样保留
  const old={queue:Array.from({length:155},(_,i)=>({id:`o${i}`,...(i>29?{by:'nijika'}:{})})),index:154,position:0};
  const k=createMusicEngine({audio:new Audio(),storage:{getItem:(key)=>key==='hakoniwa.music.v1'?JSON.stringify(old):null,setItem(){}}});
  assert.equal(k.snapshot().queue.length,155);assert.equal(k.current().id,'o154');assert.equal(k.snapshot().index,154);
}
{
  // 分页取的长单子（云端歌单、曲库全部歌曲）：先放已取到的，后面的页取到了接到队尾。原来点播放只把取到的 100 首交给队列（2026-11-18）
  const a=new Audio(),h=createMusicEngine({audio:a});
  await h.command('play',{songs:Array.from({length:100},(_,i)=>({id:`p${i}`}))});
  const ep=h.snapshot().epoch;
  await h.command('append_picks',{songs:[{id:'her1'}]},{by:'nijika'});
  assert.equal((await h.command('extend',{songs:Array.from({length:150},(_,i)=>({id:`q${i}`}))},{expectedEpoch:ep})).ok,true);
  const ids=h.snapshot().queue.map(s=>s.id);
  assert.equal(ids.length,251);assert.equal(ids[100],'q0');assert.equal(ids.at(-1),'her1');            // 接在用户排的后面、她接的前面
  assert.equal(h.current().id,'p0');                                                                     // 不打断正在放的
  // 随机放的单子：后来的歌随机插进还没放的部分，不会插到已经放过的前面
  await h.command('next');await h.command('next');
  const ep2=h.snapshot().epoch;
  await h.command('extend',{songs:Array.from({length:50},(_,i)=>({id:`r${i}`})),scatter:true},{expectedEpoch:ep2});
  const after=h.snapshot();
  assert.equal(after.queue.length,301);assert.deepEqual(after.queue.slice(0,3).map(s=>s.id),['p0','p1','p2']);assert.equal(after.index,2);
  assert.equal(after.queue.filter(s=>s.id.startsWith('r')).length,50);
  // 中途换了别的单子：前一张后面取到的不再接进来
  await h.command('play',{songs:[{id:'x'}]});
  assert.equal((await h.command('extend',{songs:[{id:'late'}]},{expectedEpoch:ep2})).reason,'superseded');
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['x']);
}
{
  // epoch：暂停、切歌、拖进度、调音量不变；换掉整个队列、清空、撤销、撤她排的会变。她挑好的那批只看 epoch。
  const a=new Audio(),h=createMusicEngine({audio:a});
  await h.command('play',{songs:[{id:'u1'},{id:'u2'},{id:'u3'}]});
  const e0=h.snapshot().epoch;
  await h.command('pause');await h.command('resume');await h.command('seek',{seconds:9});await h.command('volume',{value:0.5});await h.command('next');
  await h.command('enqueue',{song:{id:'u4'}});await h.command('repeat',{mode:'all'});await h.command('repeat',{mode:'off'});
  assert.equal(h.snapshot().epoch,e0);
  const ok=await h.command('append_picks',{songs:[{id:'p1'}]},{expectedEpoch:e0,by:'nijika'});
  assert.deepEqual(ok.added.map(s=>s.id),['p1']);assert.equal(h.current().id,'u2');
  await h.command('undo_picks');assert.notEqual(h.snapshot().epoch,e0);
  assert.equal((await h.command('append_picks',{songs:[{id:'p2'}]},{expectedEpoch:e0,by:'nijika'})).reason,'superseded');
  const e1=h.snapshot().epoch;await h.command('play',{songs:[{id:'n1'}]});assert.notEqual(h.snapshot().epoch,e1);
  const e2=h.snapshot().epoch;await h.command('undo');assert.notEqual(h.snapshot().epoch,e2);
  const e3=h.snapshot().epoch;await h.command('clear');assert.notEqual(h.snapshot().epoch,e3);
  // 她加歌不打断正在进行的切歌：切歌还在等音频出声时她的歌到了，切歌照样完成
  let release;const slow=new Audio();const g=createMusicEngine({audio:slow});
  await g.command('play',{songs:[{id:'a'},{id:'b'}]});
  slow.play=()=>new Promise(r=>{release=()=>{slow.paused=false;slow.dispatchEvent(new Event('playing'));r();};});
  const going=g.command('next');
  await g.command('append_picks',{songs:[{id:'p'}]},{by:'nijika'});
  release();assert.equal((await going).ok,true);assert.equal(g.current().id,'b');assert.equal(g.snapshot().status,'playing');
}
{
  // 队列放完：问 more。接上了就接着放（记成自动接的），没接上就停在原地；等的时候用户又动了就听用户的
  const reports=[];let answer=true,asked=0,hold=null;const a=new Audio();let h;
  h=createMusicEngine({audio:a,report:r=>reports.push(r),more:async()=>{asked++;if(hold)await hold;if(answer)await h.command('append_picks',{songs:[{id:`m${asked}`,duration:100}]},{by:'nijika'});return answer;}});
  const listen=(seconds)=>{a.currentTime=0;a.dispatchEvent(new Event('timeupdate'));for(let t=1;t<=seconds;t++){a.currentTime=t;a.dispatchEvent(new Event('timeupdate'));}};
  await h.command('play',{songs:[{id:'u1',duration:100}]});listen(96);
  a.dispatchEvent(new Event('ended'));await new Promise(r=>setTimeout(r,5));
  assert.equal(asked,1);assert.equal(h.current().id,'m1');assert.equal(a.paused,false);assert.equal(h.snapshot().extending,false);
  listen(3);await h.command('next');                                         // 用户在最后一首按下一首：也等她接
  assert.equal(asked,2);assert.equal(h.current().id,'m2');
  assert.deepEqual(reports.map(r=>[r.song.id,r.reason,r.started_by]),[['u1','ended','user'],['m1','changed','auto']]);
  answer=false;listen(2);const r=await h.command('next');
  assert.equal(asked,3);assert.equal(h.current().id,'m2');assert.equal(a.paused,true);assert.equal(r.state.status,'paused');   // 没接上：停在这首
  let open;hold=new Promise(r=>{open=r;});answer=true;
  const waiting=h.command('next');await new Promise(r=>setTimeout(r,2));
  assert.equal(h.snapshot().extending,true);
  await h.command('resume');open();                                          // 等她的时候用户点了播放：接着听这首，她的歌留在后面
  assert.equal((await waiting).reason,'superseded');assert.equal(h.current().id,'m2');assert.equal(a.paused,false);
  assert.deepEqual(h.snapshot().queue.map(s=>s.id).slice(-2),['m2','m4']);assert.equal(h.snapshot().extending,false);
  // 开着列表循环时不问
  const n0=asked;await h.command('repeat',{mode:'all'});await h.command('jump',{index:h.snapshot().queue.length-1});await h.command('next');assert.equal(asked,n0);
  console.log('music engine: unlimited queue, no trimming on jump, epoch, quiet append and waiting for more passed');
}

{
  // 播放列表里拖拽调顺序：谁排的标记跟着歌走，跨当前播放位置挪动时自动同步当前播放索引不打断播放
  const a=new Audio(),h=createMusicEngine({audio:a});
  await h.command('play',{songs:[{id:'u1'},{id:'u2'},{id:'u3'},{id:'u4'}],index:1});
  await h.command('append_picks',{songs:[{id:'p1'}]},{by:'nijika'});
  await h.command('move',{from:4,to:2});
  assert.deepEqual(h.snapshot().queue.map(s=>s.id+(s.by?'*':'')),['u1','u2','p1*','u3','u4']);assert.equal(h.current().id,'u2');
  await h.command('move',{from:2,to:4});
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['u1','u2','u3','u4','p1']);
  // 把前面放过的 u1 挪到 u2 后面：正在放的 u2 索引从 1 变成 0，播放不中断
  await h.command('move',{from:0,to:2});
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['u2','u3','u1','u4','p1']);assert.equal(h.current().id,'u2');assert.equal(h.snapshot().index,0);
  await h.command('move',{from:2,to:0});
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['u1','u2','u3','u4','p1']);assert.equal(h.current().id,'u2');assert.equal(h.snapshot().index,1);
  for(const bad of [{from:-1,to:2},{from:9,to:2},{from:2,to:2},{from:'x',to:3}])await h.command('move',bad);
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['u1','u2','u3','u4','p1']);assert.equal(h.current().id,'u2');assert.equal(a.paused,false);
  console.log('music engine: queue reorder passed');
}

// 2026-11-26：有状态的随机播放开关（开启打乱后续、关闭原地恢复原专辑/列表顺序且不打断当前歌）、play_now 插队不清空列表、replace_song 原地换源、previous 一键回上一首
{
  const a = new Audio();
  const h = createMusicEngine({ audio: a });
  const album = ['a1', 'a2', 'a3', 'a4', 'a5', 'a6'].map((id) => ({
    id, title: id, artistId: 'ar-1', onlineAlbumId: 'qq:alb1', onlineCover: 'online:qq:alb1', duration: 180,
  }));
  await h.command('play', { songs: album, index: 1 });
  assert.equal(h.current().artistId, 'ar-1');
  assert.equal(h.current().onlineAlbumId, 'qq:alb1');
  assert.equal(h.current().onlineCover, 'online:qq:alb1');
  assert.equal(h.meta().shuffled, false);

  // 开启随机播放：当前歌及已放过的保持原位，状态变为 shuffled=true；切一首再关闭随机，立即恢复原列表顺序且不重新 load 当前歌
  await h.command('shuffle');
  assert.equal(h.meta().shuffled, true);
  assert.equal(h.current().id, 'a2');
  await h.command('next');
  const playingBeforeUnshuffle = h.current().id;
  let loads = 0;
  const origLoad = a.load.bind(a);
  a.load = () => { loads++; origLoad(); };
  await h.command('shuffle');
  assert.equal(h.meta().shuffled, false);
  assert.equal(h.current().id, playingBeforeUnshuffle, '关闭随机播放不得打断当前正在放的歌');
  assert.equal(loads, 0, '关闭随机播放不得触发音频重载');
  assert.deepEqual(h.snapshot().queue.map((s) => s.id), ['a1', 'a2', 'a3', 'a4', 'a5', 'a6'], '关闭随机播放后完整恢复原专辑曲序');

  // 点击专辑「随机」直接带 shuffled=true + unshuffledSongs 入队，关闭随机同样恢复原专辑顺序
  await h.command('play', { songs: [...album].reverse(), shuffled: true, unshuffledSongs: album, index: 0 });
  assert.equal(h.meta().shuffled, true);
  assert.equal(h.current().id, 'a6');
  await h.command('shuffle');
  assert.equal(h.meta().shuffled, false);
  assert.deepEqual(h.snapshot().queue.map((s) => s.id), ['a1', 'a2', 'a3', 'a4', 'a5', 'a6']);
  assert.equal(h.current().id, 'a6');
  assert.equal(h.snapshot().index, 5);

  // 搜索点单首 play_now：插到当前播放位置后立即播放，绝不清空原有播放列表
  await h.command('jump', { index: 1 }); // 当前 a2
  await h.command('play_now', { song: { id: 'online:qq:new1', title: '搜到的新歌' } });
  assert.equal(h.current().id, 'online:qq:new1');
  assert.deepEqual(h.snapshot().queue.map((s) => s.id), ['a1', 'a2', 'online:qq:new1', 'a3', 'a4', 'a5', 'a6']);

  // 切源 replace_song：原地替换目标曲目版本，不清空播放列表
  await h.command('replace_song', { targetId: 'online:qq:new1', song: { id: 'online:kuwo:new1', title: '搜到的新歌（酷我源）' } });
  assert.equal(h.current().id, 'online:kuwo:new1');
  assert.deepEqual(h.snapshot().queue.map((s) => s.id), ['a1', 'a2', 'online:kuwo:new1', 'a3', 'a4', 'a5', 'a6']);

  // previous：哪怕已经播放超过 3 秒，只要前面有上一首，点一下直接回上一首（不再卡在当前歌开头）
  a.currentTime = 42;
  await h.command('previous');
  assert.equal(h.current().id, 'a2');
  console.log('music engine: stateful shuffle, play_now, replace_song and direct previous passed');
}

{
  // 2026-11-12 睡眠定时：到点停；「放完这首就停」放完不接下一首；可以取消；设定时不打断播放
  let clock=1_000_000;const a=new Audio(),h=createMusicEngine({audio:a,now:()=>clock});
  await h.command('play',{songs:[{id:'a',duration:100},{id:'b',duration:100},{id:'c',duration:100}]});
  await h.command('sleep',{minutes:15});
  assert.equal(h.snapshot().sleep.at,1_000_000+15*60000);assert.equal(a.paused,false);
  clock+=14*60000;a.currentTime=5;a.dispatchEvent(new Event('timeupdate'));assert.equal(a.paused,false);
  clock+=2*60000;a.currentTime=6;a.dispatchEvent(new Event('timeupdate'));
  assert.equal(a.paused,true);assert.equal(h.snapshot().sleep,null);assert.equal(h.snapshot().status,'paused');assert.equal(h.current().id,'a');
  await h.command('resume');await h.command('sleep',{afterSong:true});assert.deepEqual(h.snapshot().sleep,{afterSong:true});
  a.dispatchEvent(new Event('ended'));
  assert.equal(h.current().id,'a');assert.equal(h.snapshot().sleep,null);assert.equal(h.snapshot().status,'paused');   // 没有接下一首
  await h.command('sleep',{minutes:30});await h.command('sleep',{});assert.equal(h.snapshot().sleep,null);              // 取消
  await h.command('sleep',{minutes:-3});assert.equal(h.snapshot().sleep,null);
  // 用户点了「让虹夏挑着放」：歌带她的标记，播放算用户点的
  const reports=[];const b=new Audio(),g=createMusicEngine({audio:b,report:r=>reports.push(r)});
  await g.command('play',{songs:[{id:'p1',duration:100,why:'开场'},{id:'p2',duration:100}],mark:'nijika'});
  assert.deepEqual(g.snapshot().queue.map(s=>[s.id,s.by,s.why]),[['p1','nijika','开场'],['p2','nijika',undefined]]);
  b.currentTime=0;b.dispatchEvent(new Event('timeupdate'));b.currentTime=1;b.dispatchEvent(new Event('timeupdate'));await g.command('next');
  assert.deepEqual([reports[0].queued_by,reports[0].started_by],['nijika','user']);
  console.log('music engine: sleep timer and marked play passed');
}

// 看 MV（2026-11-16）：音频暂停、改看 MV 时，看了的秒数记到这首这一次播放上；看完了换歌时记成放完
{
  const reports=[], scrobbled=[]; const a=new Audio();
  const m=createMusicEngine({audio:a,report:r=>reports.push(r),scrobble:s=>scrobbled.push(s.id)});
  await m.command('play',{songs:[{id:'v',duration:200},{id:'w',duration:200},{id:'z',duration:200}]});
  a.currentTime=0;a.dispatchEvent(new Event('timeupdate'));for(let t=1;t<=10;t++){a.currentTime=t;a.dispatchEvent(new Event('timeupdate'));}
  await m.command('pause');
  m.credit(150,true);
  assert.deepEqual(scrobbled,['v']);                                       // 加起来过了一半：照常记进曲库的播放次数
  await m.command('next',{}, {by:'auto'});
  assert.equal(reports.length,1);
  assert.deepEqual([reports[0].song.id,reports[0].reason,reports[0].listened,reports[0].position],['v','ended',160,200]);
  // 没看完就回来：秒数照记，原因还是换歌
  m.credit(30);await m.command('next');
  assert.deepEqual([reports[1].song.id,reports[1].reason,reports[1].listened],['w','changed',30]);
  // 还没出过声就去看 MV（刷新后暂停着）：也算这首的一次
  const r2=[];const b=new Audio(),n=createMusicEngine({audio:b,report:r=>r2.push(r)});
  await n.command('enqueue',{song:{id:'x',duration:100}});
  n.credit(100,true);n.flush();
  assert.deepEqual([r2.length,r2[0].song.id,r2[0].reason,r2[0].listened],[1,'x','ended',100]);
  console.log('music engine: MV watch time credited to the play');
}

// 本地歌目录时长过期时，不能在半途被在线流的补偿逻辑切掉。
for (const suffix of ['flac','mp3','m4a']) {
  const a = new Audio(), h = createMusicEngine({audio:a});
  await h.command('play',{songs:[{id:'edit',duration:100,suffix},{id:'next'}]});
  a.duration=200;
  assert.equal(h.snapshot().duration,200);
  await h.command('seek',{seconds:140});
  a.dispatchEvent(new Event('timeupdate')); a.dispatchEvent(new Event('waiting'));
  assert.equal(a.currentTime,140); assert.equal(h.current().id,'edit');
  a.dispatchEvent(new Event('ended')); assert.equal(h.current().id,'next');
}
// Reproduce a FLAC reporting ~4:53 at the end of a ~4:42 song.
{
  const a = new Audio(), reports = [];
  a.duration = 282.293333;
  const h = createMusicEngine({audio: a, report: (r) => reports.push(r)});
  await h.command('play', {songs: [{id: 'flac-late-clock', duration: 282.29, suffix: 'flac'}]});
  a.currentTime = 293.04;
  a.dispatchEvent(new Event('timeupdate'));
  assert.equal(h.progress().time, a.duration);
  assert.equal(h.progress().position, a.duration);
  assert.equal(h.snapshot().position, a.duration);
  assert.equal(h.snapshot().duration, a.duration);
  a.dispatchEvent(new Event('ended'));
  assert.equal(reports.at(-1).position, 293.04); // Keep diagnostic end position.
}

// Safari 估错 Ogg 时长时用曲库秒数，并回调催 WebM（ref）
{
  const suspects=[]; const a=new Audio(); a.duration=266;
  const h=createMusicEngine({audio:a,onSuspectDuration:(song,got,want)=>suspects.push({id:song.id,got,want})});
  await h.command('play',{songs:[{id:'ogg1',title:'O',duration:303}]});
  a.dispatchEvent(new Event('loadedmetadata'));
  assert.equal(h.snapshot().duration,303);
  assert.deepEqual(suspects,[{id:'ogg1',got:266,want:303}]);
  // 差得不多：信 audio
  const b=new Audio(); b.duration=302.5;
  const g=createMusicEngine({audio:b,onSuspectDuration:()=>{throw new Error('should not');}});
  await g.command('play',{songs:[{id:'ogg2',duration:303}]});
  b.dispatchEvent(new Event('loadedmetadata'));
  assert.equal(g.snapshot().duration,302.5);
  console.log('music engine: catalog duration preferred when Safari estimate drifts');
}

// 在线歌曲：放不了自动跳下一首、连续跳满就停、超时单独放宽、出声后预取下一首；曲库歌曲照旧停在原地
{
  const on=(n)=>({id:`online:netease:${n}`,title:`在线${n}`});
  // 1) 在线歌 play() 失败：跳到下一首，并通知外面
  const a=new Audio();const bad=new Set(['online:netease:1']);const skipped=[];
  a.play=async function(){const id=decodeURIComponent(this.src.split('/').pop());if(bad.has(id))throw new Error('NotSupportedError');this.paused=false;this.dispatchEvent(new Event('playing'));};
  const s=createMusicEngine({audio:a,onSkipped:(song,n)=>skipped.push([song.id,n])});
  await s.command('play',{songs:[on(1),on(2),on(3)]});
  await new Promise(r=>setTimeout(r,5));
  assert.equal(s.current().id,'online:netease:2');assert.equal(s.snapshot().status,'playing');
  assert.deepEqual(skipped,[['online:netease:1',1]]);
  // 2) 连续放不了：跳满 3 首后停下并说明，不会把整个队列扫完
  const b=new Audio();b.play=async()=>{throw new Error('NotSupportedError');};const skips=[];
  const t=createMusicEngine({audio:b,onSkipped:(song)=>skips.push(song.id)});
  await t.command('play',{songs:[on(1),on(2),on(3),on(4),on(5),on(6)]});
  await new Promise(r=>setTimeout(r,10));
  assert.equal(skips.length,3);assert.equal(t.current().id,'online:netease:4');
  assert.equal(t.snapshot().status,'error');assert.match(t.snapshot().error,/连续 3 首/);
  // 3) 曲库里的歌放不了：不跳，停在这首等用户重试（原来的行为）
  const c=new Audio();c.play=async()=>{throw new Error('NotSupportedError');};
  const l=createMusicEngine({audio:c});
  await l.command('play',{songs:[{id:'a'},{id:'b'}]});
  assert.equal(l.current().id,'a');assert.equal(l.snapshot().status,'error');
  // 4) 加载中来了 error 事件（没等到 play() 报错）：在线歌同样跳，且只跳一次
  const d=new Audio();let rejectPlay;const once=[];
  d.play=function(){if(this.src.endsWith(encodeURIComponent('online:qq:x')))return new Promise((_,rej)=>{rejectPlay=rej;});this.paused=false;this.dispatchEvent(new Event('playing'));return Promise.resolve();};
  const ev=createMusicEngine({audio:d,onSkipped:(song)=>once.push(song.id)});
  const pend=ev.command('play',{songs:[{id:'online:qq:x'},{id:'online:qq:y'},{id:'online:qq:z'}]});
  await new Promise(r=>setTimeout(r,2));
  d.dispatchEvent(new Event('error'));rejectPlay(new Error('NotSupportedError'));
  await pend;await new Promise(r=>setTimeout(r,5));
  assert.deepEqual(once,['online:qq:x']);assert.equal(ev.current().id,'online:qq:y');assert.equal(ev.snapshot().status,'playing');
  // 5) 超时：在线歌用 onlineTimeout，曲库歌用 playTimeout
  const slowA=new Audio();slowA.play=function(){return new Promise(r=>setTimeout(()=>{this.paused=false;this.dispatchEvent(new Event('playing'));r();},30));};
  const tol=createMusicEngine({audio:slowA,playTimeout:5,onlineTimeout:200});
  assert.equal((await tol.command('play',{songs:[on(9)]})).ok,true);assert.equal(tol.snapshot().status,'playing');
  const slowB=new Audio();slowB.play=function(){return new Promise(r=>setTimeout(r,30));};
  const strict=createMusicEngine({audio:slowB,playTimeout:5,onlineTimeout:200});
  assert.equal((await strict.command('play',{songs:[{id:'local'}]})).ok,false);
  // 6) 出声后预取下一首在线歌；下一首是曲库的歌就不取；同一首只取一次
  const warm=[];const w=new Audio();const pw=createMusicEngine({audio:w,prewarm:(song)=>warm.push(song.id)});
  await pw.command('play',{songs:[on(1),on(2),{id:'local'},on(4)]});
  w.dispatchEvent(new Event('playing'));
  assert.deepEqual(warm,['online:netease:2']);
  await pw.command('next');assert.deepEqual(warm,['online:netease:2']);
  await pw.command('next');assert.deepEqual(warm,['online:netease:2','online:netease:4']);
  console.log('music engine: online skip, skip cap, timeout split and prewarm passed');
}

{
  // 回归（2026-11-18）：视频网站来的歌放完了不切下一首。浏览器把总时长估成两倍，ended 不来；曲目自带时长可信时按它收尾
  const reports=[];const a=new Audio();const h=createMusicEngine({audio:a,report:r=>reports.push(r)});
  await h.command('play',{songs:[{id:'online:youtube:aaaaaaaaaaa',duration:100},{id:'online:youtube:bbbbbbbbbbb',duration:100},{id:'online:youtube:ccccccccccc',duration:200},{id:'d',duration:100}]});
  a.duration=200;                                                          // 估成了两倍
  for(const t of [10,50,99]){a.currentTime=t;a.dispatchEvent(new Event('timeupdate'));}
  assert.equal(h.current().id,'online:youtube:aaaaaaaaaaa');
  a.currentTime=99.9;a.dispatchEvent(new Event('timeupdate'));await new Promise(r=>setTimeout(r,5));
  assert.equal(h.current().id,'online:youtube:bbbbbbbbbbb');assert.equal(reports.at(-1).reason,'ended');
  a.duration=130;a.currentTime=60;a.dispatchEvent(new Event('waiting'));   // 中途缓冲：不是放完
  assert.equal(h.current().id,'online:youtube:bbbbbbbbbbb');
  a.currentTime=99.2;a.dispatchEvent(new Event('timeupdate'));              // 估长了但不是两倍：光凭时间不收尾
  assert.equal(h.current().id,'online:youtube:bbbbbbbbbbb');
  a.dispatchEvent(new Event('waiting'));await new Promise(r=>setTimeout(r,5));   // 流断了、又已经到自带时长的末尾：算放完
  assert.equal(h.current().id,'online:youtube:ccccccccccc');
  a.duration=200;a.currentTime=199.9;a.dispatchEvent(new Event('timeupdate'));a.dispatchEvent(new Event('waiting'));   // 时长对得上的：只听浏览器的 ended
  assert.equal(h.current().id,'online:youtube:ccccccccccc');
  a.dispatchEvent(new Event('ended'));await new Promise(r=>setTimeout(r,5));
  assert.equal(h.current().id,'d');
  console.log('music engine: songs with over-estimated duration still advance passed');
}

// 性能回归（2026-11-23）：
// 1. timeupdate 只触发 onProgress，绝不触发 emit（nijika-music-change）
// 2. snapshot().queue 共享浅冻结数组引用，零深拷贝；meta()/progress() 不带大队列
// 3. volume/pause/resume/seek/repeat/sleep 不递增 queueVersion；仅队列内容变动才递增
// 4. save() 400ms 防抖合并切歌 5-6 次状态变更为 1 次 IndexedDB 写入
{
  let emits = 0, progs = 0, idbWrites = 0;
  const a = new Audio();
  const qStore = { async save() { idbWrites++; }, async load() { return null; } };
  const e = createMusicEngine({
    audio: a,
    queueStore: qStore,
    saveDebounceMs: 30,
    emit: () => { emits++; },
    onProgress: () => { progs++; },
  });
  const big = Array.from({ length: 2000 }, (_, i) => ({ id: `p${i}`, title: `T${i}`, duration: 180 }));
  await e.command('play', { songs: big });
  const s1 = e.snapshot();
  const s2 = e.snapshot();
  assert.equal(s1.queue, s2.queue, 'snapshot() 必须共享队列数组引用，零深拷贝');
  assert.equal(Object.isFrozen(s1.queue), true, '共享队列数组浅冻结防止意外原地修改');
  const m = e.meta();
  assert.equal('queue' in m, false, 'meta() 不携带大队列数组');
  assert.equal(m.queueLength, 2000);
  const p = e.progress();
  assert.equal('queue' in p, false, 'progress() 不携带大队列数组');
  assert.equal(p.songId, 'p0');

  // timeupdate 绝不触发 emit，只触发 onProgress
  const emitsBefore = emits;
  for (let t = 1; t <= 10; t++) {
    a.currentTime = t;
    a.dispatchEvent(new Event('timeupdate'));
  }
  assert.equal(emits, emitsBefore, 'timeupdate 不得触发 emit / nijika-music-change');
  assert.equal(progs, 10, 'timeupdate 应触发 onProgress');

  // volume / pause / resume / seek / repeat / sleep 不递增 queueVersion
  const qv0 = e.meta().queueVersion;
  const rev0 = e.meta().revision;
  await e.command('volume', { value: 0.4 });
  await e.command('seek', { seconds: 25 });
  await e.command('pause');
  await e.command('resume');
  await e.command('repeat', { mode: 'all' });
  await e.command('sleep', { minutes: 15 });
  assert.equal(e.meta().queueVersion, qv0, '音量/暂停/seek/循环/定时不递增 queueVersion');
  assert.ok(e.meta().revision > rev0);
  assert.equal(e.snapshot().queue, s1.queue, '队列未变时数组引用保持不变');

  // 队列真变（enqueue / move / remove）才递增 queueVersion 并生成新数组引用
  await e.command('enqueue', { song: { id: 'extra' } });
  assert.equal(e.meta().queueVersion, qv0 + 1);
  assert.notEqual(e.snapshot().queue, s1.queue);

  // 防抖：切歌连发多次状态变化，合并为单次 IDB 写入
  await new Promise((ok) => setTimeout(ok, 50));
  const writesBefore = idbWrites;
  await e.command('next');
  a.dispatchEvent(new Event('loadedmetadata'));
  assert.equal(idbWrites, writesBefore, '防抖窗口内不立即写 IDB');
  await new Promise((ok) => setTimeout(ok, 50));
  assert.equal(idbWrites, writesBefore + 1, '一次切歌合并为单次 IDB 写入');
  console.log('music engine: progress/change split, zero-copy snapshot, queueVersion and save debounce passed');
}

// music-session 心跳防击穿回归：timeupdate 与调音量绝不触发 kick() POST
{
  const { connectMusicSession } = await import('../hakoniwa/static/views/music-session.js');
  const prevWin = globalThis.window, prevDoc = globalThis.document, prevSess = globalThis.sessionStorage, prevLoc = globalThis.localStorage;
  const win = new EventTarget();
  const doc = Object.assign(new EventTarget(), { hidden: false });
  const kv = () => ({ m: new Map(), getItem(k) { return this.m.get(k) ?? null; }, setItem(k, v) { this.m.set(k, String(v)); } });
  globalThis.window = win;
  globalThis.document = doc;
  globalThis.sessionStorage = kv();
  globalThis.localStorage = kv();
  try {
    const posts = [];
    const a = new Audio();
    const eng = createMusicEngine({
      audio: a,
      emit: () => win.dispatchEvent(new CustomEvent('nijika-music-change')),
      onProgress: (p) => win.dispatchEvent(new CustomEvent('nijika-music-progress', { detail: p })),
    });
    const sess = connectMusicSession(eng, async (url, body) => { posts.push({ url, body }); return { commands: [] }; }, () => {});
    await new Promise((ok) => setTimeout(ok, 10));
    await eng.command('play', { songs: [{ id: 's1', title: 'S1', duration: 200 }, { id: 's2', title: 'S2', duration: 200 }] });
    await new Promise((ok) => setTimeout(ok, 10));
    const afterPlay = posts.filter((p) => p.url.startsWith('/api/music/sessions/')).length;
    // 连续 20 次 timeupdate + 5 次调音量：零额外心跳 POST
    for (let t = 1; t <= 20; t++) { a.currentTime = t; a.dispatchEvent(new Event('timeupdate')); }
    for (const v of [0.8, 0.6, 0.4, 0.2, 0.9]) await eng.command('volume', { value: v });
    await new Promise((ok) => setTimeout(ok, 10));
    const afterVolAndProg = posts.filter((p) => p.url.startsWith('/api/music/sessions/')).length;
    assert.equal(afterVolAndProg, afterPlay, 'timeupdate 与调音量不得击穿心跳节拍');
    // 切歌必须触发一次立即心跳
    await eng.command('next');
    await new Promise((ok) => setTimeout(ok, 10));
    const afterNext = posts.filter((p) => p.url.startsWith('/api/music/sessions/')).length;
    assert.ok(afterNext > afterVolAndProg, '切歌应立即心跳一次');
    sess.dispose();
    console.log('music session: heartbeat immune to timeupdate and volume passed');
  } finally {
    if (prevWin === undefined) delete globalThis.window; else globalThis.window = prevWin;
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
    if (prevSess === undefined) delete globalThis.sessionStorage; else globalThis.sessionStorage = prevSess;
    if (prevLoc === undefined) delete globalThis.localStorage; else globalThis.localStorage = prevLoc;
  }
}

// 整专顺播保留 MC，开启随机时把 MC 从后续队列踢掉；关闭随机后恢复完整专辑顺序
{
  const { isNonSongTrack } = await import('../hakoniwa/static/space/music-library-list.js');
  const a = new Audio();
  const eng = createMusicEngine({ audio: a, shouldExcludeOnShuffle: isNonSongTrack });
  const album = [
    { id: 's1', title: 'シリウスの心臓', duration: 299 },
    { id: 'mc1', title: 'MC1', duration: 126 },
    { id: 's2', title: '霞がついてくる', duration: 240 },
    { id: 'mc2', title: 'MC12I SCREAM LIVE', duration: 264 },
    { id: 's3', title: 'ラピスのお人形', duration: 250 },
  ];
  await eng.command('play', { songs: album, index: 0 });
  assert.deepEqual(eng.snapshot().queue.map((s) => s.id), ['s1', 'mc1', 's2', 'mc2', 's3'], '整专顺序播放保留 MC');

  await eng.command('shuffle');
  const shufIds = eng.snapshot().queue.map((s) => s.id);
  assert.equal(shufIds[0], 's1');
  assert.deepEqual(shufIds.slice(1).sort(), ['s2', 's3'], '开启随机后后续队列踢掉 MC');

  // 随机状态下续加载分页也过滤掉 MC
  await eng.command('extend', {
    songs: [{ id: 'mc3', title: 'MC3', duration: 90 }, { id: 's4', title: '帰り路', duration: 260 }],
    scatter: true,
  });
  assert.equal(eng.snapshot().queue.some((s) => s.id === 'mc3'), false, '随机续加不得混入 MC');
  assert.equal(eng.snapshot().queue.some((s) => s.id === 's4'), true);

  // 关闭随机恢复完整专辑顺序（MC 回到原位）
  await eng.command('shuffle');
  const restoredIds = eng.snapshot().queue.map((s) => s.id);
  assert.deepEqual(restoredIds.slice(0, 5), ['s1', 'mc1', 's2', 'mc2', 's3'], '关闭随机恢复整专顺序含 MC');
  console.log('music engine: shuffle excludes MC/non-songs while preserving sequential album order passed');
}

// A large browser estimate or stale queue duration must never replace verified
// source samples, and the reply for the previous song can't change this song.
{
 const a = new Audio(), probes = new Map(), suspects = [];
 const h = createMusicEngine({audio:a, sourceDurationFor: s => new Promise(resolve => probes.set(s.id, resolve)),
   onSuspectDuration:(s,got,expected)=>suspects.push([s.id,got,expected])});
 await h.command('play', {songs:[{id:'previous',suffix:'flac',duration:99},{id:'opus-source',suffix:'opus',duration:0}]});
 await h.command('next');
 a.duration=1695.42;
 probes.get('previous')({seconds:99,source:'audio_stream'});
 await new Promise(r=>setTimeout(r,0));
 assert.equal(h.snapshot().duration,1695.42);
 probes.get('opus-source')({seconds:320.329,source:'audio_stream'});
 await new Promise(r=>setTimeout(r,0));
 assert.equal(h.snapshot().duration,320.329);
 assert.deepEqual(suspects,[['opus-source',1695.42,320.329]]);
}

// An explicit Play Next stays next when toggling shuffle off, even after reload.
{
  const store={value:{},getItem(k){return this.value[k]??null},setItem(k,v){this.value[k]=v}};
  const engine=createMusicEngine({audio:new Audio(),storage:store});
  await engine.command('play',{songs:['a','b','c'].map(id=>({id}))});
  await engine.command('shuffle');
  await engine.command('play_next',{song:{id:'picked'}});
  assert.equal(engine.snapshot().queue[1].id,'picked');
  await engine.command('enqueue',{song:{id:'tail'}});
  engine.flushSave();
  const restored=createMusicEngine({audio:new Audio(),storage:store});
  await restored.command('play_next',{song:{id:'last-pick'}});
  await restored.command('shuffle');
  assert.deepEqual(restored.snapshot().queue.map(song=>song.id),['a','last-pick','picked','b','c','tail']);
  assert.equal(restored.current().id,'a');
  await restored.command('next');
  assert.equal(restored.current().id,'last-pick');
}
