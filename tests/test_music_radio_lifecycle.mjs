import test from 'node:test';
import assert from 'node:assert/strict';
import {createMusicEngine} from '../hakoniwa/static/views/music-engine.js';
import {createMusicRadio} from '../hakoniwa/static/space/music-radio.js';
class Media extends EventTarget {
 paused=true; currentTime=0; duration=100; volume=1; src=''; readyState=4;
 async play(){this.paused=false;this.dispatchEvent(new Event('playing'));}
 pause(){this.paused=true;this.dispatchEvent(new Event('pause'));}
 load(){} removeAttribute(){this.src='';}
}
const song=id=>({id,title:id,duration:100});
const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
function setup(){
 const requests=[],toasts=[];let radio;
 const engine=createMusicEngine({audio:new Media(),saveDebounceMs:0,emit:()=>radio?.sync()});
 radio=createMusicRadio({engine,storage:null,showToast:message=>toasts.push(message),request:(path,body)=>new Promise((resolve,reject)=>requests.push({path,body,resolve,reject}))});
 return {engine,radio,requests,toasts};
}
async function startStation(f,id){
 const pending=f.radio.start(id); f.requests.at(-1).resolve({station:{id,title:id},songs:Array.from({length:7},(_,i)=>song(`${id}-${i}`))});
 assert.equal(await pending,true);return pending;
}
for(const action of ['start','tune']){
 test(`late radio ${action} must not replace a newer manual queue`,async()=>{
  const f=setup();await f.engine.command('play',{songs:[song('initial')]});
  const pending=action==='start'?f.radio.start('old'):f.radio.tune('draft mood');
  await f.engine.command('play',{songs:[song('manual'),song('manual-next')]});
  f.requests[0].resolve({station:{id:'old',title:'old'},songs:[song('obsolete')]});
  assert.equal(await pending,false);
  assert.deepEqual(f.engine.snapshot().queue.map(s=>s.id),['manual','manual-next']);
  assert.equal(f.radio.state().active,false);assert.deepEqual(f.toasts,[]);
 });
}
test('pausing while a radio start is pending must keep the current song paused',async()=>{
 const f=setup();await f.engine.command('play',{songs:[song('initial')]});
 const pending=f.radio.start('old');await f.engine.command('pause');
 f.requests[0].resolve({songs:[song('obsolete')]});await pending;
 assert.equal(f.engine.current().id,'initial');assert.equal(f.engine.meta().status,'paused');
});
test('late radio refresh must not delete songs from a replacement queue',async()=>{
 const f=setup();await startStation(f,'old');const pending=f.radio.refreshUpcoming();
 await f.engine.command('play',{songs:[song('manual'),song('manual-next')]});
 f.requests[1].resolve({songs:[song('obsolete')]});assert.equal(await pending,false);
 assert.deepEqual(f.engine.snapshot().queue.map(s=>s.id),['manual','manual-next']);
});
test('old station refill cannot enter a new station or clear its active refill',async()=>{
 const f=setup();await startStation(f,'old');const oldRefill=f.radio.refill(true);
 await startStation(f,'new');const newRefill=f.radio.refill(true);
 assert.equal(f.requests.length,4,'new station must not wait for obsolete refill');
 f.requests[1].resolve({songs:[song('obsolete')]});assert.equal(await oldRefill,false);
 assert.equal(f.radio.state().refilling,true,'old completion must not clear new owner');
 f.requests[3].resolve({songs:[song('fresh')]});assert.equal(await newRefill,true);
 assert.equal(f.engine.snapshot().queue.some(s=>s.id==='obsolete'),false);
 assert.equal(f.engine.snapshot().queue.at(-1).id,'fresh');
});
test('old dislike feedback must not rewrite a newer station',async()=>{
 const f=setup();await startStation(f,'old');const pending=f.radio.dislikeCurrent();await tick();
 const feedback=f.requests.find(r=>r.path.endsWith('/feedback'));assert.ok(feedback);
 await startStation(f,'new');feedback.resolve({songs:[song('obsolete')]});await pending;
 assert.equal(f.engine.snapshot().queue.some(s=>s.id==='obsolete'),false);
 assert.ok(f.engine.snapshot().queue.every(s=>s.id.startsWith('new-')));
});
for(const change of ['volume','enqueue','automatic-next']) {
 test(`radio start remains valid across ${change}`,async()=>{
  const f=setup();await f.engine.command('play',{songs:[song('initial'),song('second')]});
  const pending=f.radio.start('draft');
  if(change==='volume')await f.engine.command('volume',{value:.4});
  else if(change==='enqueue')await f.engine.command('enqueue',{song:song('manual-tail')});
  else await f.engine.command('next',{}, {by:'auto'});
  f.requests[0].resolve({station:{id:'draft',title:'draft'},songs:[song('chosen')]});
  assert.equal(await pending,true);assert.equal(f.engine.current().id,'chosen');
 });
}

for(const action of ['enqueue','play_next']) {
 for(const tagged of [false,true]) {
  test(`radio refresh preserves explicit ${action}, copied radio marker=${tagged}`,async()=>{
   const f=setup();await startStation(f,'draft');const pending=f.radio.refreshUpcoming();
   await f.engine.command(action,{song:{...song('manual-choice'),...(tagged?{radioStation:'draft'}:{})}});
   f.requests.at(-1).resolve({songs:[song('fresh'),song('manual-choice')]});
   assert.equal(await pending,true);
   assert.deepEqual(f.engine.snapshot().queue.map(s=>s.id),['draft-0','manual-choice','fresh']);
   assert.equal(f.engine.snapshot().queue[1].radioStation,undefined);
   assert.equal(f.engine.snapshot().queue[2].radioStation,'draft');
  });
 }
}
test('refresh removal follows entry identity when queue ordering changes between commands',async()=>{
 const f=setup();await startStation(f,'draft');await f.engine.command('play_next',{song:song('manual-choice')});
 const command=f.engine.command;let moved=false;
 f.engine.command=async(action,args,options)=>{
  const result=await command(action,args,options);
  if(action==='remove'&&!moved){moved=true;await command('move',{from:1,to:f.engine.snapshot().queue.length-1});}
  return result;
 };
 const pending=f.radio.refreshUpcoming();f.requests.at(-1).resolve({songs:[song('fresh')]});await pending;
 assert.deepEqual(f.engine.snapshot().queue.map(s=>s.id),['draft-0','manual-choice','fresh']);
});
test('refresh must preserve the playing entry when advancement occurs during removals',async()=>{
 const f=setup();await startStation(f,'draft');const command=f.engine.command;let advanced=false;
 f.engine.command=async(action,args,options)=>{
  const result=await command(action,args,options);
  if(action==='remove'&&!advanced){advanced=true;await command('next',{}, {by:'auto'});}
  return result;
 };
 const pending=f.radio.refreshUpcoming();f.requests.at(-1).resolve({songs:[song('fresh')]});await pending;
 assert.equal(f.engine.current().id,'draft-1');assert.equal(f.engine.meta().status,'playing');
 assert.deepEqual(f.engine.snapshot().queue.map(s=>s.id),['draft-0','draft-1','fresh']);
});
