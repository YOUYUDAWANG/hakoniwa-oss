import test from 'node:test';
import assert from 'node:assert/strict';
import {createMusicEngine} from '../hakoniwa/static/views/music-engine.js';
class Media extends EventTarget {
 paused=true;currentTime=0;duration=300;volume=1;src='';
 async play(){this.paused=false;this.dispatchEvent(new Event('playing'));}
 pause(){this.paused=true;this.dispatchEvent(new Event('pause'));}
 load(){}removeAttribute(){this.src='';}
}
const tick=()=>new Promise(r=>setTimeout(r,0));
function setup(sync, asyncValue, position=null){
 const values=new Map([['hakoniwa.music.v1',JSON.stringify(sync)],['hakoniwa.music.v1.pos',JSON.stringify(position)]]);
 const storage={getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v)};
 const saves=[];let release;
 const queueStore={load:()=>new Promise(r=>{release=()=>r(asyncValue)}),save:async v=>saves.push(v)};
 const audio=new Media(),engine=createMusicEngine({audio,storage,queueStore,saveDebounceMs:0});
 return {audio,engine,saves,release};
}
for (const songs of [[],[{id:'fresh'}]]) {
 test(`newer ${songs.length?'short':'empty'} local snapshot beats an older longer database snapshot`,async()=>{
  const {engine,release}=setup({queue:songs,index:0,savedAt:20},{queue:[{id:'old1'},{id:'old2'}],index:1,savedAt:10});
  release();await tick();assert.deepEqual(engine.snapshot().queue.map(s=>s.id),songs.map(s=>s.id));
 });
}
test('newer explicitly empty database snapshot clears the older local queue',async()=>{
 const {engine,release,audio}=setup({queue:[{id:'old'}],index:0,savedAt:10},{queue:[],index:-1,savedAt:20});
 release();await tick();assert.equal(engine.current(),null);assert.equal(audio.src,'');
});
test('zero progress sidecar wins over the older nonzero queue snapshot',()=>{
 const {engine,audio}=setup({queue:[{id:'a'}],index:0,position:60,savedAt:10},null,{index:0,id:'a',position:0});
 audio.dispatchEvent(new Event('loadedmetadata'));assert.equal(audio.currentTime,0);assert.equal(engine.meta().position,0);
});
test('hydrating local state does not write it over a still-loading database snapshot',async()=>{
 const {engine,release,saves}=setup({queue:[{id:'old'}],index:0,savedAt:10},{queue:[{id:'new'}],index:0,savedAt:20});
 assert.equal(saves.length,0);
 release();await tick();assert.equal(engine.current().id,'new');assert.equal(saves.length,0);
});
test('a user action still wins over late hydration',async()=>{
 const {engine,release}=setup({queue:[{id:'old'}],index:0,savedAt:10},{queue:[{id:'new'}],index:0,savedAt:20});
 await engine.command('play',{songs:[{id:'chosen'}]});release();await tick();assert.equal(engine.current().id,'chosen');
});

test('metadata events during hydration cannot write an older restored snapshot',async()=>{
 const {engine,audio,release,saves}=setup({queue:[{id:'old'}],index:0,position:30,savedAt:10},{queue:[{id:'new'}],index:0,savedAt:20});
 audio.dispatchEvent(new Event('loadedmetadata'));audio.dispatchEvent(new Event('timeupdate'));
 await tick();assert.equal(saves.length,0);
 release();await tick();assert.equal(engine.current().id,'new');
});
test('an older timestamped progress sidecar cannot override a newer queue snapshot',()=>{
 const {audio}=setup({queue:[{id:'a'}],index:0,position:90,savedAt:20},null,{index:0,id:'a',position:30,savedAt:10});
 audio.dispatchEvent(new Event('loadedmetadata'));assert.equal(audio.currentTime,90);
});

const queueKey='hakoniwa.music.v1';
const longQueue=()=>Array.from({length:250},(_,index)=>({id:`draft-${index}`,duration:300}));
function persistenceRig(save, initial={queue:[{id:'old'}],index:0,savedAt:1}) {
 const values=new Map([[queueKey,JSON.stringify(initial)]]);
 const storage={getItem:key=>values.get(key),setItem:(key,value)=>values.set(key,value),removeItem:key=>values.delete(key)};
 const audio=new Media();
 const engine=createMusicEngine({audio,storage,queueStore:{load:async()=>null,save},saveDebounceMs:0});
 return {engine,audio,values,storage};
}
test('an IndexedDB failure falls back without losing a queue longer than 200 songs',async()=>{
 const {engine,values}=persistenceRig(async()=>{throw new Error('draft quota exhausted');});
 await engine.command('play',{songs:longQueue()});await tick();
 assert.equal(JSON.parse(values.get(queueKey)||'null')?.queue.length,250,'failed IDB must not remove the only queue snapshot');
});
test('a pending database write keeps the previous snapshot and flush saves a synchronous fallback',async()=>{
 const completions=[];
 const {engine,audio,values}=persistenceRig(()=>new Promise(resolve=>completions.push(resolve)));
 await engine.command('play',{songs:longQueue()});
 assert.equal(JSON.parse(values.get(queueKey)||'null')?.queue[0].id,'old','delete only after durable acknowledgement');
 audio.currentTime=37;engine.flushSave();
 const backup=JSON.parse(values.get(queueKey)||'null');
 assert.equal(backup?.queue.length,250);assert.equal(backup.position,37);
 for(const complete of completions)complete();await tick();
 assert.equal(values.has(queueKey),false,'successful IDB can release the large local backup');
});
for(const outcome of ['resolve','reject']) {
 test(`a stale large-queue save ${outcome} cannot erase or overwrite the new short queue`,async()=>{
  const old=[];
  const {engine,values}=persistenceRig(value=>value.queue.length>200?new Promise((resolve,reject)=>old.push({resolve,reject})):Promise.resolve());
  await engine.command('play',{songs:longQueue()});
  await engine.command('play',{songs:[{id:'latest'}]});await tick();
  for(const pending of old)pending[outcome](new Error('old save failed'));
  await tick();
  assert.deepEqual(JSON.parse(values.get(queueKey)).queue.map(song=>song.id),['latest']);
 });
}

test('unavailable database and local storage report one actionable failure until recovery',async()=>{
 let writable=false,warnings=0;
 const values=new Map();
 const storage={getItem:key=>values.get(key),setItem:(key,value)=>{if(!writable)throw new Error('draft quota');values.set(key,value);}};
 const engine=createMusicEngine({audio:new Media(),storage,queueStore:{load:async()=>null,save:async()=>{throw new Error('draft IDB unavailable');}},saveDebounceMs:0,onPersistenceError:()=>warnings++});
 await engine.command('play',{songs:longQueue()});await tick();
 assert.equal(warnings,1);
 await engine.command('volume',{value:.4});await tick();assert.equal(warnings,1);
 writable=true;await engine.command('volume',{value:.5});await tick();
 assert.equal(JSON.parse(values.get(queueKey)).queue.length,250);
 writable=false;await engine.command('volume',{value:.6});await tick();assert.equal(warnings,2);
});
