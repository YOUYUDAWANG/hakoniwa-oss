// 助手接着排歌（2026-11-10）：接下来不到 2 首时接 5 首，只往最后加；能撤、能撤销、能换一批；总开关。
// 2026-11-12：提前备歌；她想的时候用户暂停、切歌、自己加歌都不让这批作废，只有换掉整个队列或撤她排的才作废；队列放完时等她。
import assert from 'node:assert/strict';
import {createMusicEngine} from '../hakoniwa/static/views/music-engine.js';
import {createMusicAuto,openSongChat,songChatTarget} from '../hakoniwa/static/views/music-auto.js';
class Audio extends EventTarget {
 paused=true;currentTime=0;duration=100;volume=1;src='';
 async play(){this.paused=false;this.dispatchEvent(new Event('playing'));}
 pause(){this.paused=true;this.dispatchEvent(new Event('pause'));}
 load(){} removeAttribute(){this.src='';}
}
const OFFER={kind:'music.continue',line:'接了 2 首。',options:[{label:'换一批',action:'music.repick'},{label:'撤掉',action:'music.undo_picks'}]};
function setup(reply){
  const calls=[],audio=new Audio();let auto;
  const engine=createMusicEngine({audio,emit:()=>auto?.check()});
  auto=createMusicAuto({engine,request:async body=>{calls.push(body);return reply(body,calls.length);},saveSwitch:async on=>{calls.push({switch:on});}});
  return {engine,auto,calls,audio};
}
const settle=()=>new Promise(r=>setTimeout(r,5));
const ids=e=>e.snapshot().queue.map(s=>s.id+(s.by?'*':''));

{ // 后面还有两首时不接；只剩一首时就接（不等到最后一首），带标记，一句话和选项在
  const {engine,auto,calls}=setup((b,n)=>({on:true,songs:[{id:`p${n}a`},{id:`p${n}b`}],offer:OFFER}));
  await engine.command('play',{songs:[{id:'u1'},{id:'u2'},{id:'u3',title:'三'}]});await settle();
  assert.equal(calls.length,0);
  await engine.command('next');await settle();
  assert.deepEqual(ids(engine),['u1','u2','u3','p1a*','p1b*']);assert.deepEqual(calls[0],{queue:['u1','u2','u3'],exclude:[],rejected:[],now:{id:'u2',title:'',artist:''},ahead:[{title:'三',artist:''}],direction:''});
  assert.equal(engine.current().id,'u2');assert.equal(auto.state().offer.line,'接了 2 首。');assert.equal(auto.state().pending,2);
  assert.equal(auto.can('music.undo_picks'),true);assert.equal(auto.can('music.pause'),false);assert.equal(await auto.act('music.pause'),false);   // 没登记的动作不执行
  // 换一批：旧的撤掉，告诉服务端别再给这几首
  await auto.act('music.repick');
  assert.deepEqual(ids(engine),['u1','u2','u3','p2a*','p2b*']);assert.deepEqual(calls[1].exclude,['p1a','p1b']);assert.equal(calls[1].rejected.length,2);
  // 撤掉：只撤她排的；这首歌放完之前不再自动接；可以撤销
  await auto.act('music.undo_picks');await settle();
  assert.deepEqual(ids(engine),['u1','u2','u3']);assert.equal(auto.state().result,'撤掉了 2 首');assert.equal(auto.state().canRestore,true);assert.equal(calls.length,2);
  await engine.command('pause');await engine.command('resume');await settle();assert.equal(calls.length,2);
  await auto.restore();assert.deepEqual(ids(engine),['u1','u2','u3','p2a*','p2b*']);assert.equal(auto.state().canRestore,false);
  await engine.command('next');await settle();assert.equal(calls.length,2);       // 后面还有两首：不急着要
  // 放到她排的倒数第二首时接着接
  await engine.command('next');await settle();assert.equal(engine.current().id,'p2a');
  assert.equal(calls.length,3);assert.deepEqual(ids(engine).slice(-2),['p3a*','p3b*']);
}
{ // 她想的时候用户暂停、拖进度、调音量、自己加歌、切歌：这批照样加，排在用户加的后面
  let release;const {engine,auto,calls}=setup(()=>new Promise(r=>{release=()=>r({on:true,songs:[{id:'late'}],offer:OFFER});}));
  await engine.command('play',{songs:[{id:'u1'}]});await settle();assert.equal(calls.length,1);
  await engine.command('pause');await engine.command('resume');await engine.command('seek',{seconds:3});await engine.command('volume',{value:0.4});
  await engine.command('enqueue',{song:{id:'mine'}});await engine.command('next');release();await settle();
  assert.deepEqual(ids(engine),['u1','mine','late*']);assert.equal(engine.current().id,'mine');assert.equal(auto.state().offer.line,'接了 2 首。');
  await engine.command('enqueue',{song:{id:'mine2'}});assert.deepEqual(ids(engine),['u1','mine','mine2','late*']);          // 之后用户再加歌，还是排在她接的前面
}
{ // 她想的时候用户换掉了整个队列：这批不加
  let release;const {engine,auto,calls}=setup((b,n)=>n===1?new Promise(r=>{release=()=>r({on:true,songs:[{id:'late'}],offer:OFFER});}):{on:true,songs:[],offer:null});
  await engine.command('play',{songs:[{id:'u1'}]});await settle();assert.equal(calls.length,1);
  await engine.command('play',{songs:[{id:'n1'},{id:'n2'},{id:'n3'}]});release();await settle();
  assert.deepEqual(ids(engine),['n1','n2','n3']);assert.equal(auto.state().offer,null);
}
{ // 队列放完了她还没挑好：等她，挑好接着放；说一句「在挑」
  let release;const audio=new Audio();let auto;const calls=[];
  const engine=createMusicEngine({audio,emit:()=>auto?.check(),more:()=>auto.more()});
  auto=createMusicAuto({engine,request:async b=>{calls.push(b);return new Promise(r=>{release=()=>r({on:true,songs:[{id:'p1'},{id:'p2'}],offer:OFFER});});}});
  await engine.command('play',{songs:[{id:'u1'}]});await settle();assert.equal(calls.length,1);
  const going=engine.command('next');await settle();                       // 用户在最后一首按了下一首
  assert.equal(calls.length,1);assert.equal(engine.snapshot().extending,true);assert.equal(auto.state().result,'正在选曲…');assert.equal(audio.paused,true);
  release();await going;await settle();
  assert.equal(engine.current().id,'p1');assert.equal(audio.paused,false);assert.equal(auto.state().offer.line,'接了 2 首。');assert.deepEqual(ids(engine),['u1','p1*','p2*']);
}
{ // 等不到（超时或没挑成）：照实说，停在原地；再按一次下一首会重试。开关关着、或刚撤过她排的，就不等
  const audio=new Audio();let auto,n=0,mode='none';
  const engine=createMusicEngine({audio,emit:()=>auto?.check(),more:()=>auto.more()});
  auto=createMusicAuto({engine,moreTimeout:10,request:async()=>{n++;if(mode==='hang')return new Promise(()=>{});return mode==='ok'?{on:true,songs:[{id:`r${n}`}],offer:null}:{on:true,songs:[],offer:null};},saveSwitch:async()=>{}});
  await engine.command('play',{songs:[{id:'u1'}]});await settle();assert.equal(n,1);
  await engine.command('next');assert.equal(n,2);                          // 自动那次没挑成后有一分钟不再自己问，但用户按下一首会立刻再问
  assert.equal(engine.current().id,'u1');assert.equal(audio.paused,true);assert.equal(auto.state().result,'这会儿没接上，再按一次下一首重试');
  mode='ok';await engine.command('next');await settle();assert.equal(engine.current().id,'r3');assert.equal(audio.paused,false);
  await auto.act('music.undo_picks');mode='hang';
  await engine.command('jump',{index:engine.snapshot().queue.length-1});await settle();const before=n;
  await auto.setOn(false);await engine.command('next');assert.equal(n,before);assert.equal(audio.paused,true);                // 开关关着：不等
  await auto.setOn(true);await settle();
  const t0=Date.now();await engine.command('next');assert.ok(Date.now()-t0<500);assert.equal(audio.paused,true);              // 挂住了：到时间就不等了
}
{ // 总开关：服务端说关着就不再问；打开后恢复
  const {engine,auto,calls}=setup((b,n)=>n===1?{on:false,songs:[],offer:null}:{on:true,songs:[{id:'p'}],offer:OFFER});
  await engine.command('play',{songs:[{id:'u1'}]});await settle();
  await engine.command('pause');await engine.command('resume');await settle();
  assert.equal(calls.length,1);assert.equal(auto.state().on,false);assert.deepEqual(ids(engine),['u1']);
  await auto.setOn(true);await settle();
  assert.deepEqual(calls[1],{switch:true});assert.deepEqual(ids(engine),['u1','p*']);
}
{ // 单曲循环时不接；挑不出歌、接口出错时不反复问
  const {engine,auto,calls}=setup(()=>{throw new Error('down');});
  await engine.command('repeat',{mode:'one'});await engine.command('play',{songs:[{id:'u1'}]});await settle();assert.equal(calls.length,0);
  await engine.command('repeat',{mode:'off'});await settle();await engine.command('pause');await engine.command('resume');await settle();
  assert.equal(calls.length,1);assert.deepEqual(ids(engine),['u1']);
}
// ---- 第 3 步：她开口、选项的新动作、提议后来怎么样 ----
function setup2({offers={}, picks=()=>({on:true,songs:[],offer:null})}={}){
  const audio=new Audio(), log={ask:[],report:[],request:[],star:[]};let auto;
  const engine=createMusicEngine({audio,emit:()=>auto?.check(),onProgress:()=>auto?.checkProgress()});
  auto=createMusicAuto({engine,
    request:async b=>{log.request.push(b);return picks(b,log.request.length);},
    ask:async b=>{log.ask.push(b);return {offer:offers[b.trigger]?{...offers[b.trigger]}:null};},
    report:async(id,b)=>{log.report.push([id,b.outcome,b.action,b.arg||b.mute||'']);},
    album:async id=>({songs:[{id:'al-a'},{id:'u1'},{id:'al-b'}]}),
    star:async(id,on)=>{log.star.push([id,on]);}});
  const listen=sec=>{audio.currentTime=sec;audio.dispatchEvent(new Event('timeupdate'));};
  return {engine,auto,log,audio,listen};
}
const SKIPS={id:11,kind:'music.skips',mutable:true,line:'想换个方向吗？',options:[{label:'安静点',action:'music.steer',arg:'安静的女声'},{label:'来点许巍',action:'music.steer',arg:'再来几首许巍'}]};
const FIRST={id:12,kind:'music.first',mutable:true,line:'我印象里这是首翻唱。',options:[{label:'收藏',action:'music.star'},{label:'同专辑',action:'music.queue_album'}]};
const ABOUT={id:13,kind:'music.about',mutable:false,line:'这首的吉他很干净。',options:[]};
{ // 一首歌放满 20 秒问她一次；位置被占着时她主动想说的不问；用户点「说说这首」可以顶掉，被顶掉的算忽略
  const {engine,auto,log,listen}=setup2({offers:{song:FIRST,about:ABOUT}});
  await engine.command('play',{songs:[{id:'u1',title:'歌一',albumId:'al1'},{id:'u2'},{id:'u3'}]});
  listen(5);await settle();assert.equal(log.ask.length,0);
  listen(21);await settle();listen(25);await settle();
  assert.deepEqual(log.ask,[{trigger:'song',song_id:'u1'}]);assert.equal(auto.state().offer.line,'我印象里这是首翻唱。');
  await auto.say('about');await settle();
  assert.equal(auto.state().offer.id,13);assert.deepEqual(log.report,[]);
  // 收藏：点了就做，原地显示结果，能撤销；采纳记到被点的那条上
  await engine.command('next');listen(21);await settle();
  assert.equal(log.ask.length,2);                                   // 位置还被「说说这首」占着：第二首不问
  await auto.say('about');await settle();await engine.command('previous');
}
{ // 收藏和排同专辑
  const {engine,auto,log,listen}=setup2({offers:{song:FIRST}});
  await engine.command('play',{songs:[{id:'u1',title:'歌一',albumId:'al1'},{id:'u2'}]});listen(21);await settle();
  await auto.act('music.star');
  assert.deepEqual(log.star,[['u1',true]]);assert.equal(auto.state().result,'收藏了《歌一》');assert.equal(engine.current().starred,true);
  assert.deepEqual(log.report,[[12,'adopted','music.star','']]);
  await auto.restore();assert.deepEqual(log.star[1],['u1',false]);assert.equal(engine.current().starred,false);
  await auto.act('music.queue_album');
  // 用户点选「同专辑」标为 user（不带 *），可通过本次 restore 精确撤回
  assert.deepEqual(ids(engine),['u1','al-a','al-b','u2']);assert.equal(auto.state().result,'接了同专辑的 2 首');   // 接在正在放的这首后面，队列里已有的不重复
  await auto.restore();assert.deepEqual(ids(engine),['u1','u2']);
  // 再次排入同专辑后执行 undo_picks，不应误删用户手动排入的同专辑曲目
  await auto.act('music.queue_album');
  await auto.act('music.undo_picks');
  assert.deepEqual(ids(engine),['u1','al-a','al-b','u2']);
}
{ // 连切三首：服务端给了提示才问；点了方向 → 她排的没放到的先撤、带着方向重新要、接在正在放的后面
  const {engine,auto,log}=setup2({offers:{skips:SKIPS},picks:(b,n)=>({on:true,songs:[{id:`d${n}a`},{id:`d${n}b`}],offer:{id:20+n,kind:'music.continue',line:'换成安静的了。',options:[{label:'撤掉',action:'music.undo_picks'}]}})});
  await engine.command('play',{songs:[{id:'u1'},{id:'u2'},{id:'u3'}]});
  await engine.command('append_picks',{songs:[{id:'old'}]},{by:'nijika'});
  auto.hint('skips');await settle();
  assert.deepEqual(log.ask,[{trigger:'skips',song_id:'u1'}]);assert.deepEqual(auto.state().offer.options.map(o=>o.arg),['安静的女声','再来几首许巍']);
  await auto.act('music.steer','安静的女声');
  assert.equal(log.request[0].direction,'安静的女声');assert.deepEqual(log.request[0].exclude,['old']);
  assert.deepEqual(ids(engine),['u1','d1a*','d1b*','u2','u3']);assert.equal(engine.current().id,'u1');
  assert.deepEqual(log.report[0],[11,'adopted','music.steer','安静的女声']);assert.equal(auto.state().offer.line,'换成安静的了。');
  await auto.act('music.undo_picks');
  assert.deepEqual(log.report[1],[21,'rejected','music.undo_picks','']);assert.deepEqual(ids(engine),['u1','u2','u3']);
}
{ // 别再提这个：记成拒绝并带上 mute；这条收起
  const {engine,auto,log}=setup2({offers:{skips:SKIPS}});
  await engine.command('play',{songs:[{id:'u1'},{id:'u2'}]});auto.hint('skips');await settle();
  auto.mute();await settle();
  assert.deepEqual(log.report,[[11,'rejected','mute',true]]);assert.equal(auto.state().offer,null);assert.equal(auto.state().result,'好，这类不再提了');
}
// ---- 第 4 步：她从库外带歌 ----
{
  const audio=new Audio(), log=[];let auto, clock=Date.parse('2026-11-10T10:00:00');
  let status={on:true,available:true,ids:[],news:false};
  const engine=createMusicEngine({audio,emit:()=>auto?.check()});
  auto=createMusicAuto({engine,now:()=>clock,pollEvery:1000,request:async()=>({on:true,songs:[],offer:null}),report:async(id,b)=>{log.push(['report',id,b.outcome,b.action]);},
    bring:{start:async()=>{log.push(['start']);return {started:true};},status:async()=>{log.push(['status']);return status;},
      announce:async()=>{log.push(['announce']);return {offer:{id:31,kind:'music.brought',line:'给你带了两首许巍。',options:[{label:'听听看',action:'music.queue_brought'}],songs:[{id:'b1',title:'故乡'},{id:'b2',title:'旅行'}]}};},
      withdraw:async id=>{log.push(['withdraw',id]);return {ok:true,title:'故乡'};},approve:async id=>{log.push(['approve',id]);return {ok:true};},skip:async id=>{log.push(['skip',id]);return {ok:true};},
      setSwitch:async on=>{log.push(['switch',on]);}}});
  await engine.command('play',{songs:[{id:'u1'},{id:'u2'},{id:'u3'}]});await settle();
  await engine.command('pause');await engine.command('resume');await settle();
  assert.deepEqual(log.map(x=>x[0]),['start','status']);                       // 当天第一次听歌叫她跑一轮，只叫一次；没消息不去取
  status={on:true,available:true,ids:['b1','b2'],news:true};clock+=2000;
  await engine.command('pause');await engine.command('resume');await settle();
  assert.deepEqual(log.slice(2).map(x=>x[0]),['status','announce']);assert.equal(auto.state().offer.line,'给你带了两首许巍。');
  await auto.act('music.queue_brought');
  // 用户点选「听听看」标为 user（不带 *），不被 undo_picks / repick 误删
  assert.deepEqual(ids(engine),['u1','b1','b2','u2','u3']);assert.equal(auto.state().result,'接上了 2 首');assert.deepEqual(log.at(-1),['report',31,'adopted','music.queue_brought']);
  await auto.act('music.undo_picks');
  assert.deepEqual(ids(engine),['u1','b1','b2','u2','u3']);
  // 不要这首：只有正在放她带来的歌时才有；撤回后放下一首，这首从队列里拿掉
  assert.equal(auto.state().brought,false);assert.equal(await auto.unwant(),false);
  await engine.command('next');assert.equal(auto.state().brought,true);
  assert.equal(await auto.unwant(),true);
  assert.deepEqual(log.at(-1),['withdraw','b1']);assert.deepEqual(ids(engine),['u1','b2','u2','u3']);assert.equal(engine.current().id,'b2');assert.equal(auto.state().result,'撤回了《故乡》');
  await auto.act('music.bring_one','7');assert.deepEqual(log.at(-1),['approve',7]);
  await auto.act('music.bring_skip','8');assert.deepEqual(log.at(-1),['skip',8]);
  await auto.setBring(false);assert.deepEqual(log.at(-1),['switch',false]);assert.equal(auto.state().bringOn,false);
}
{ // 空间壳可直接 pollBrought：没在放也能把已到的歌说出来（说了就能看见）
  const audio=new Audio(), log=[];let auto;
  let status={on:true,available:true,ids:['b9'],news:true};
  const engine=createMusicEngine({audio,emit:()=>auto?.check()});
  auto=createMusicAuto({engine,request:async()=>({on:true,songs:[],offer:null}),
    bring:{start:async()=>{log.push('start');return {started:true};},status:async()=>{log.push('status');return status;},
      announce:async()=>{log.push('announce');return {offer:{id:99,kind:'music.brought',line:'到了。',options:[{label:'听听看',action:'music.queue_brought'}],songs:[{id:'b9'}]}};},
      withdraw:async()=>({}),approve:async()=>({}),skip:async()=>({}),setSwitch:async()=>{}}});
  await auto.pollBrought();await settle();
  assert.deepEqual(log,['status','announce']);
  assert.equal(auto.state().offer?.line,'到了。');
  assert.ok(!log.includes('start'));
}
{ // 「聊这首」：三处入口共用 openSongChat，派发 hakoniwa:chat-song，壳接住后才算打开了
  globalThis.window=new EventTarget();
  assert.equal(openSongChat(null),false);assert.equal(openSongChat({title:'  '}),false);assert.equal(songChatTarget({artist:'x'}),null);
  assert.equal(openSongChat({id:'s1',title:'青春コンプレックス',artist:'示例乐队'}),false);          // 没人接住：返回 false，不抛错
  const got=[];
  window.addEventListener('hakoniwa:chat-song',e=>{got.push(e.detail);e.detail.handled=true;});
  assert.equal(openSongChat({id:'s1',title:'青春コンプレックス',artist:'示例乐队',album:'示例乐队',path:'/secret'}),true);
  assert.deepEqual(got[0].song,{id:'s1',title:'青春コンプレックス',artist:'示例乐队',album:'示例乐队'});    // 只带歌的基本信息
  assert.deepEqual(got[0].target,{area:'音乐',title:'聊聊《青春コンプレックス》',context:'我正在听《青春コンプレックス》（示例乐队），想跟你聊聊这首歌。'});
  assert.equal(songChatTarget({title:'夜航星'}).context,'我正在听《夜航星》，想跟你聊聊这首歌。');
  delete globalThis.window;
}
{ // 她只是说一句的（服务端标了 remark）：不倒计时，过了平时的收起时间还在；换歌才收。要他点的照旧到时间就收
  const audio=new Audio(), log=[];let auto;
  const REMARK={id:41,kind:'music.many',remark:true,line:'这首是他们出道那年写的。',options:[]}, ASK={id:42,kind:'music.repeat',line:'要不要排同专辑？',options:[{label:'排上',action:'music.queue_album'}]};
  let which=REMARK;
  const engine=createMusicEngine({audio,emit:()=>auto?.check(),onProgress:()=>auto?.checkProgress()});
  auto=createMusicAuto({engine,hideAfter:20,request:async()=>({on:true,songs:[],offer:null}),ask:async()=>({offer:{...which}}),report:async(id,b)=>{log.push([id,b.outcome]);}});
  await engine.command('play',{songs:[{id:'u1'},{id:'u2'},{id:'u3'},{id:'u4'}]});
  audio.currentTime=21;audio.dispatchEvent(new Event('timeupdate'));await settle();
  assert.equal(auto.state().offer.id,41);
  await new Promise(r=>setTimeout(r,45));assert.equal(auto.state().offer?.id,41);assert.deepEqual(log,[]);       // 过了收起时间还在
  which=ASK;audio.currentTime=0;await engine.command('next');await settle();
  assert.equal(auto.state().offer,null);assert.deepEqual(log,[]);                                                      // 换歌了：安静收起，不伪造 ignored
  audio.currentTime=21;audio.dispatchEvent(new Event('timeupdate'));await settle();assert.equal(auto.state().offer.id,42);
  await new Promise(r=>setTimeout(r,45));assert.equal(auto.state().offer,null);assert.deepEqual(log,[]);              // 到时间自然淡出，不伪造 ignored
}
{ // 还没放歌时「让助手挑着放」：她挑的直接开始放，带她的标记；请求里说明是开场；没挑出来照实说
  const audio=new Audio();let auto,n=0;const calls=[];
  const engine=createMusicEngine({audio,emit:()=>auto?.check()});
  auto=createMusicAuto({engine,request:async b=>{calls.push(b);n++;return n===1?{on:true,songs:[],offer:null}:{on:true,songs:[{id:'r1'},{id:'r2'},{id:'r3'}],offer:OFFER};}});
  assert.equal(await auto.startRadio(),false);assert.equal(auto.state().result,'这会儿没挑出来，再试一次');assert.equal(engine.current(),null);
  assert.equal(await auto.startRadio(),true);
  assert.deepEqual(calls[1],{queue:[],exclude:[],rejected:[],now:null,ahead:[],direction:'',start:true});
  assert.deepEqual(ids(engine),['r1*','r2*','r3*']);assert.equal(engine.current().id,'r1');assert.equal(audio.paused,false);assert.equal(auto.state().offer.line,'接了 2 首。');
}
{ // loadSwitch 未返回前不乐观触发自动续播；服务端返回 off 时保持关闭，返回 on 后才开始接歌
  let resolveSw;
  const audio=new Audio(), calls=[]; let auto;
  const engine=createMusicEngine({audio,emit:()=>auto?.check()});
  auto=createMusicAuto({engine,loadSwitch:()=>new Promise(r=>{resolveSw=r;}),request:async b=>{calls.push(b);return {on:true,songs:[{id:'p1'}],offer:OFFER};}});
  await engine.command('play',{songs:[{id:'u1'}]});await settle();
  assert.equal(calls.length,0);
  resolveSw({on:false});await settle();
  assert.equal(calls.length,0);assert.equal(auto.state().on,false);
}
console.log('music auto: early top-up, marks, repick, undo, restore, survives user actions, dropped on replace, waits at end, switch, remarks, steer, star, album, mute, bring, song chat passed');
