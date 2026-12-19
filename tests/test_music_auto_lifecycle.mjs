import test from 'node:test';
import assert from 'node:assert/strict';
import {createMusicEngine} from '../hakoniwa/static/views/music-engine.js';
import {createMusicAuto} from '../hakoniwa/static/views/music-auto.js';
class Media extends EventTarget {
 paused=true;currentTime=0;duration=100;volume=1;src='';readyState=4;
 async play(){this.paused=false;this.dispatchEvent(new Event('playing'));}
 pause(){this.paused=true;this.dispatchEvent(new Event('pause'));}
 load(){}removeAttribute(){this.src='';}
}
const tick=()=>new Promise(r=>setTimeout(r,0));
for(const outcome of ['songs','disabled','failed']){
 test(`a replaced queue starts its own continuation while the old request is ${outcome}`,async()=>{
  const requests=[];let auto;
  const engine=createMusicEngine({audio:new Media(),emit:()=>auto?.check(),more:()=>auto.more()});
  auto=createMusicAuto({engine,moreTimeout:100,request:body=>new Promise((resolve,reject)=>requests.push({body,resolve,reject}))});
  await engine.command('play',{songs:[{id:'old'}]});
  const oldNext=engine.command('next');
  await engine.command('play',{songs:[{id:'new'}]});
  assert.equal(requests.length,2,'new queue must not wait behind obsolete recommendations');
  assert.equal(requests[1].body.now.id,'new');
  const newNext=engine.command('next');
  if(outcome==='failed')requests[0].reject(new Error('old request failed'));
  else requests[0].resolve({on:outcome!=='disabled',songs:outcome==='songs'?[{id:'obsolete'}]:[]});
  await oldNext;await tick();
  assert.equal(auto.state().on,true);
  assert.equal(auto.state().busy,true,'old completion must not clear the current busy flag');
  assert.equal(auto.state().result,'正在选曲…','old completion must not replace the new waiting message');
  assert.deepEqual(engine.snapshot().queue.map(s=>s.id),['new']);
  requests[1].resolve({on:true,songs:[{id:'fresh'},{id:'fresh2'},{id:'fresh3'}]});
  await newNext;
  assert.equal(engine.current().id,'fresh');assert.equal(engine.meta().status,'playing');
  assert.equal(auto.state().busy,false);
 });
}
