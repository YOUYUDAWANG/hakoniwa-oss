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
    listened:20,position:20,duration:100,reason:'changed',resumed:false,queued_by:'user',started_by:'user',started_ms:0});
  assert.ok(reports[0].started_ms>0);
  listen(95);a.dispatchEvent(new Event('ended'));
  assert.equal(reports.length,2);assert.equal(reports[1].reason,'ended');assert.equal(reports[1].position,100);assert.equal(reports[1].listened,95);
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
}

// 助手接着排歌（2026-11-10）：空队列时也可正常排队待播（不自动起播）；区分 user 与 nijika 标记，单次不截断 20 首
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
  // 2026-11-12 队列里调顺序：只动还没放的，谁排的标记跟着歌走；放过的、正在放的挪不动
  const a=new Audio(),h=createMusicEngine({audio:a});
  await h.command('play',{songs:[{id:'u1'},{id:'u2'},{id:'u3'},{id:'u4'}],index:1});
  await h.command('append_picks',{songs:[{id:'p1'}]},{by:'nijika'});
  await h.command('move',{from:4,to:2});
  assert.deepEqual(h.snapshot().queue.map(s=>s.id+(s.by?'*':'')),['u1','u2','p1*','u3','u4']);assert.equal(h.current().id,'u2');
  await h.command('move',{from:2,to:4});
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['u1','u2','u3','u4','p1']);
  for(const bad of [{from:0,to:3},{from:3,to:1},{from:1,to:3},{from:9,to:2},{from:2,to:2},{from:'x',to:3}])await h.command('move',bad);
  assert.deepEqual(h.snapshot().queue.map(s=>s.id),['u1','u2','u3','u4','p1']);assert.equal(h.current().id,'u2');assert.equal(a.paused,false);
  console.log('music engine: queue reorder passed');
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
  // 用户点了「让助手挑着放」：歌带她的标记，播放算用户点的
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
  const m=createMusicEngine({audio:a,report:r=>reports.push(r),scrobble:id=>scrobbled.push(id)});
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

// Safari 估错 Ogg 时长时用曲库秒数，并回调催 WebM（）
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
