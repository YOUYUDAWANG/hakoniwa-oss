import test from 'node:test';
import assert from 'node:assert/strict';
import {createMusicEngine} from '../hakoniwa/static/views/music-engine.js';
class Media extends EventTarget {
 paused=true;currentTime=0;duration=120;volume=1;readyState=1;src='';error=null;ended=false;pending=[];
 play(){this.paused=false;return new Promise((resolve,reject)=>this.pending.push({resolve,reject}));}
 pause(){this.paused=true;this.dispatchEvent(new Event('pause'));}
 load(){}removeAttribute(){this.src='';}
}
for(const [action,args] of [['volume',{value:.5}],['repeat',{mode:'all'}],['seek',{seconds:10}],['enqueue',{song:{id:'c'}}],['move',{from:1,to:0}],['shuffle',{}]]){
 test(`pending play failure remains visible after ${action}`,async()=>{
  const audio=new Media(),engine=createMusicEngine({audio,playTimeout:500});
  const loading=engine.command('play',{songs:[{id:'a'},{id:'b'}]});
  await engine.command(action,args);
  audio.pending[0].reject(new Error('network failure'));
  await loading;
  assert.equal(engine.meta().status,'error');assert.equal(audio.paused,true);
 });
}
test('a queued playing event after explicit pause cannot revive playback',async()=>{
 const audio=new Media(),engine=createMusicEngine({audio,playTimeout:100,onlineTimeout:100});
 const loading=engine.command('play',{songs:[{id:'a'}]});
 await engine.command('pause');
 audio.dispatchEvent(new Event('playing'));audio.pending[0].resolve();await loading;
 assert.equal(engine.meta().status,'paused');assert.equal(audio.paused,true);
});
test('an old play rejection cannot fail a newer resume on the same song',async()=>{
 const audio=new Media(),engine=createMusicEngine({audio,playTimeout:100,onlineTimeout:100});
 const old=engine.command('play',{songs:[{id:'a'}]});
 await engine.command('pause');const resumed=engine.command('resume');
 audio.pending[0].reject(new Error('aborted old play'));await old;
 assert.equal(engine.meta().status,'loading');
 audio.pending[1].resolve();await resumed;assert.equal(engine.meta().status,'playing');
});
test('old ended/error events queued before changing src do not skip the new song',async()=>{
 const audio=new Media(),engine=createMusicEngine({audio,playTimeout:100,onlineTimeout:100});
 const first=engine.command('play',{songs:[{id:'a'},{id:'online:qq:b'},{id:'c'}]});audio.pending[0].resolve();await first;
 const next=engine.command('next');
 audio.dispatchEvent(new Event('ended'));audio.dispatchEvent(new Event('error'));
 assert.equal(engine.current().id,'online:qq:b');
 audio.pending[1].resolve();await next;assert.equal(engine.meta().status,'playing');
});
for (const action of ['toggle','resume','play_now']) {
 test(`normal ${action} retries a failed source instead of replaying the terminal MediaError`,async()=>{
  const audio=new Media();let source='',loads=0;
  Object.defineProperty(audio,'src',{get:()=>source,set:value=>{source=value;loads++;audio.error=null;}});
  audio.play=function(){if(this.error)return Promise.reject(new Error('source remains failed'));this.paused=false;return Promise.resolve();};
  const engine=createMusicEngine({audio});
  await engine.command('play',{songs:[{id:'a'}]});audio.currentTime=37;
  audio.error={code:2};audio.paused=true;audio.dispatchEvent(new Event('error'));
  assert.equal(engine.meta().status,'error');
  await engine.command(action,action==='play_now'?{song:{id:'a'}}:{});
  assert.equal(loads,2);assert.equal(engine.meta().status,'playing');
  audio.dispatchEvent(new Event('loadedmetadata'));assert.equal(audio.currentTime,37);
 });
}
for (const [action,args] of [['volume',{value:.3}],['repeat',{mode:'all'}],['shuffle',{}],['enqueue',{song:{id:'user-next'}}],['move',{from:0,to:1}],['remove',{index:0}]]) {
 test(`${action} does not silently cancel an already requested queue continuation`,async()=>{
  const audio=new Media();audio.play=async()=>{audio.paused=false;audio.dispatchEvent(new Event('playing'));};
  let release,engine;
  engine=createMusicEngine({audio,more:async()=>{await new Promise(r=>{release=r});await engine.command('append_picks',{songs:[{id:'automatic-next'}]},{by:'nijika'});return true;}});
  await engine.command('play',{songs:[{id:'past'},{id:'last'}],index:1});
  const waiting=engine.command('next',{}, {by:'auto'});
  assert.equal(engine.meta().extending,true);
  await engine.command(action,args);release();
  assert.equal((await waiting).ok,true);assert.equal(engine.meta().status,'playing');assert.notEqual(engine.current().id,'last');
 });
}

test('late waiting on an already buffered song does not leave it loading',async()=>{
 const audio=new Media();audio.play=async()=>{audio.paused=false;audio.readyState=4;};
 const engine=createMusicEngine({audio});await engine.command('play',{songs:[{id:'a'}]});
 audio.dispatchEvent(new Event('waiting'));
 assert.equal(engine.meta().status,'playing');
});
test('late playing from the previous source cannot start an unloaded new song',async()=>{
 const audio=new Media(),engine=createMusicEngine({audio,playTimeout:100});
 const first=engine.command('play',{songs:[{id:'a'},{id:'b'}]});audio.pending[0].resolve();await first;
 const next=engine.command('next');audio.readyState=0;
 audio.dispatchEvent(new Event('playing'));
 assert.equal(engine.meta().status,'loading');
 audio.pending[1].resolve();await next;
});

for (const event of ['timeupdate','waiting','stalled']) {
 test(`finish-current sleep stops native audio at an inferred stream ending (${event})`,async()=>{
  const audio=new Media();audio.readyState=4;
  audio.play=async()=>{audio.paused=false;audio.dispatchEvent(new Event('playing'));};
  const reports=[];
  const engine=createMusicEngine({audio,report:report=>reports.push(report)});
  await engine.command('play',{songs:[{id:'online:qq:draft-sleep',duration:100},{id:'next'}]});
  await engine.command('sleep',{afterSong:true});
  audio.duration=event==='timeupdate'?200:150;
  audio.currentTime=100;audio.readyState=2;
  audio.dispatchEvent(new Event(event));
  assert.equal(engine.meta().status,'paused');
  assert.equal(audio.paused,true,'the native media must stop, not only the displayed status');
  assert.equal(engine.meta().sleep,null);
  assert.equal(engine.current().id,'online:qq:draft-sleep');
  assert.equal(reports.length,1);assert.equal(reports[0].reason,'ended');
  audio.dispatchEvent(new Event('playing'));
  assert.equal(engine.meta().status,'paused');
 });
}

test('resume after an inferred ending restarts the completed song',async()=>{
 const audio=new Media();audio.readyState=4;
 audio.play=async()=>{audio.paused=false;audio.dispatchEvent(new Event('playing'));};
 const engine=createMusicEngine({audio});
 await engine.command('play',{songs:[{id:'online:qq:draft-end',duration:100}]});
 audio.duration=200;audio.currentTime=100;audio.dispatchEvent(new Event('timeupdate'));
 assert.equal(audio.paused,true);
 await engine.command('resume');
 assert.equal(audio.currentTime,0,'resume must not restart in the silent estimated tail');
 assert.equal(engine.meta().status,'playing');
});

test('an explicit seek after completion keeps its position when resuming',async()=>{
 const audio=new Media();audio.readyState=4;
 audio.play=async()=>{audio.paused=false;audio.dispatchEvent(new Event('playing'));};
 const engine=createMusicEngine({audio});
 await engine.command('play',{songs:[{id:'online:qq:draft-replay',duration:100}]});
 audio.duration=200;audio.currentTime=100;audio.dispatchEvent(new Event('timeupdate'));
 await engine.command('seek',{seconds:40});await engine.command('resume');
 assert.equal(audio.currentTime,40);assert.equal(audio.paused,false);
});

test('switching and clearing cancel obsolete source-duration work',async()=>{
 const audio=new Media();audio.play=async()=>{audio.paused=false;audio.readyState=4;};
 const probes=[];
 const engine=createMusicEngine({audio,sourceDurationFor:(song,options)=>new Promise(resolve=>probes.push({id:song.id,signal:options?.signal,resolve}))});
 await engine.command('play',{songs:[{id:'source-a',suffix:'flac'},{id:'source-b',suffix:'flac'}]});
 await engine.command('next');
 assert.equal(probes[0].signal?.aborted,true,'old fetch must stop consuming a connection after Next');
 assert.equal(probes[1].signal?.aborted,false);
 probes[0].resolve({seconds:700,source:'audio_stream'});
 await Promise.resolve();assert.notEqual(engine.meta().duration,700);
 await engine.command('clear');
 assert.equal(probes[1].signal?.aborted,true);
 probes[1].resolve(null);
});

test('a superseded duration probe is not started from a stale microtask',async()=>{
 const audio=new Media();audio.play=async()=>{audio.paused=false;};
 const calls=[];
 const engine=createMusicEngine({audio,sourceDurationFor:async(song)=>{calls.push(song.id);return null;}});
 const first=engine.command('play',{songs:[{id:'source-old',suffix:'flac'},{id:'source-new',suffix:'flac'}]});
 const next=engine.command('next');
 await Promise.all([first,next]);
 assert.deepEqual(calls,['source-new']);
});
