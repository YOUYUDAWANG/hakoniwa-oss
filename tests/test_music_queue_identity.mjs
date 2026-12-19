import test from 'node:test';
import assert from 'node:assert/strict';
import {createMusicEngine} from '../hakoniwa/static/views/music-engine.js';
class Media extends EventTarget {
 paused=true;currentTime=0;duration=120;volume=1;readyState=4;src='';loads=0;
 async play(){this.paused=false;this.dispatchEvent(new Event('playing'));}
 pause(){this.paused=true;this.dispatchEvent(new Event('pause'));}
 load(){this.loads++;}removeAttribute(){this.src='';}
}
for(const restored of [false,true]){
 test(`unshuffle keeps the current occurrence of a repeated song (${restored?'restored':'live'})`,async()=>{
  const values=new Map(),storage={getItem:key=>values.get(key),setItem:(key,value)=>values.set(key,value)};
  let audio=new Media(),engine=createMusicEngine({audio,storage,saveDebounceMs:0});
  await engine.command('play',{songs:[{id:'repeat',title:'earlier occurrence'},{id:'between'},{id:'repeat',title:'current occurrence'},{id:'after'}],index:2});
  audio.currentTime=37;
  await engine.command('shuffle');
  if(restored){audio=new Media();engine=createMusicEngine({audio,storage,saveDebounceMs:0});audio.dispatchEvent(new Event('loadedmetadata'));}
  const current=engine.current(),loads=audio.loads;
  await engine.command('shuffle');
  assert.equal(engine.meta().index,2);
  assert.equal(engine.current(),current);
  assert.equal(engine.current().title,'current occurrence');
  assert.equal(audio.currentTime,37);assert.equal(audio.loads,loads);
  await engine.command('next');assert.equal(engine.current().id,'after');
 });
}
