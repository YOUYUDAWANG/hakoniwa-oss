import test from 'node:test';
import assert from 'node:assert/strict';
import {createMusicEngine} from '../hakoniwa/static/views/music-engine.js';

class Media extends EventTarget {
  paused = true; currentTime = 0; duration = NaN; readyState = 0; volume = 1;
  set src(value) { this.url = value; this.currentTime = 0; this.readyState = 0; this.duration = NaN; }
  get src() { return this.url; }
  play() { this.paused = false; this.dispatchEvent(new Event('playing')); return Promise.resolve(); }
  pause() { this.paused = true; this.dispatchEvent(new Event('pause')); }
  load() {} removeAttribute() { this.src = ''; }
  metadata(duration = 300) { this.duration = duration; this.readyState = 1; this.dispatchEvent(new Event('loadedmetadata')); }
}
function restored(position = 60) {
  const values = new Map([['hakoniwa.music.v1', JSON.stringify({queue:[{id:'a',duration:300,suffix:'flac'}],index:0,position})]]);
  const storage = {getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v)};
  const audio = new Media();
  return {audio, values, engine:createMusicEngine({audio,storage})};
}
test('a seek during restored metadata loading supersedes the saved position', async()=>{
  const {audio,engine} = restored();
  await engine.command('seek',{seconds:120});
  audio.metadata();
  assert.equal(audio.currentTime,120);
});
test('seeking to the start before metadata is retained across immediate refresh', async()=>{
  const {audio,engine,values} = restored();
  await engine.command('seek',{seconds:0}); engine.flushSave();
  assert.equal(JSON.parse(values.get('hakoniwa.music.v1')).position,0);
  audio.metadata(); assert.equal(audio.currentTime,0);
});
test('an unknown duration does not turn a valid pending seek into zero', async()=>{
  const audio = new Media(), engine = createMusicEngine({audio});
  await engine.command('enqueue',{song:{id:'unknown'}});
  await engine.command('seek',{seconds:45});
  audio.metadata(90); assert.equal(audio.currentTime,45);
});
test('retry while restoring keeps the pending resume point', async()=>{
  const {audio,engine} = restored();
  await engine.command('retry'); audio.metadata();
  assert.equal(audio.currentTime,60);
});
test('metadata clamps a pending seek and another track never inherits it', async()=>{
  const {audio,engine} = restored();
  await engine.command('seek',{seconds:250}); audio.metadata(100);
  assert.equal(audio.currentTime,100);
  await engine.command('play',{songs:[{id:'b',duration:80}]}); audio.metadata(80);
  assert.equal(audio.currentTime,0);
});
