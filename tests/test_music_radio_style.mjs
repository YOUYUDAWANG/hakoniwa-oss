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
 radio=createMusicRadio({engine,storage:null,showToast:message=>toasts.push(message),request:(path,body,options={})=>new Promise((resolve,reject)=>{requests.push({path,body,resolve,reject,signal:options.signal});options.signal?.addEventListener('abort',()=>reject(new DOMException('Aborted','AbortError')),{once:true});})});
 return {engine,radio,requests,toasts};
}
async function startStation(f,id){
 const pending=f.radio.start(id); f.requests.at(-1).resolve({station:{id,title:id},songs:Array.from({length:7},(_,i)=>song(`${id}-${i}`))});
 assert.equal(await pending,true);return pending;
}


test('a rapid choice back to the current style must undo the pending earlier choice',async()=>{
 const f=setup();
 const first=f.radio.setStyle('explore');
 const second=f.radio.setStyle('balanced');
 await tick();
 for(let i=0;i<8;i++){
  for(const request of f.requests.splice(0))request.resolve({});
  await tick();
 }
 await Promise.all([first,second]);
 assert.equal(f.radio.state().style,'balanced');
});
test('style persistence requests must stay ordered across rapid choices',async()=>{
 const f=setup();
 const first=f.radio.setStyle('explore');await tick();
 const second=f.radio.setStyle('familiar');await tick();
 assert.equal(f.requests.length,1,'do not let an older preference write commit after the new one');
 f.requests[0].resolve({});await tick();
 assert.equal(f.requests.length,2);assert.equal(f.requests[1].body.style,'familiar');
 f.requests[1].resolve({});await Promise.all([first,second]);
 assert.equal(f.radio.state().style,'familiar');
});

test('new style cancels obsolete song selection but preserves ordered preference writes',async()=>{
 const f=setup();await startStation(f,'draft');
 const first=f.radio.setStyle('explore');await tick();f.requests.at(-1).resolve({});await tick();
 const oldSelection=f.requests.at(-1);assert.equal(oldSelection.path,'/api/music/radio/next');
 const second=f.radio.setStyle('familiar');await tick();
 assert.equal(oldSelection.signal.aborted,true);
 const preference=f.requests.at(-1);assert.equal(preference.path,'/api/music/rec-style');assert.equal(preference.body.style,'familiar');
 preference.resolve({});await tick();f.requests.at(-1).resolve({songs:Array.from({length:7},(_,i)=>song('latest-'+i))});
 assert.deepEqual(await Promise.all([first,second]),[false,true]);
 assert.equal(f.radio.state().style,'familiar');
 assert.deepEqual(f.engine.snapshot().queue.map(s=>s.id),['draft-0',...Array.from({length:7},(_,i)=>'latest-'+i)]);
 assert.deepEqual(f.toasts.filter(s=>s.includes('没改成')),[]);
});
test('failed preference write does not block a later choice',async()=>{
 const f=setup();const first=f.radio.setStyle('explore');await tick();
 const second=f.radio.setStyle('familiar');f.requests[0].reject(new Error('offline'));await tick();
 f.requests[1].resolve({});assert.deepEqual(await Promise.all([first,second]),[false,true]);
 assert.equal(f.radio.state().style,'familiar');assert.deepEqual(f.toasts,[]);
});
