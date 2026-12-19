import assert from 'node:assert/strict';
import {createSegmentController} from '../hakoniwa/static/space/music-segment-controller.js';
class LocalAudio extends EventTarget {
  time=0; readyState=4; paused=true; seeking=false;
  get currentTime(){return this.time;}
  set currentTime(t){this.time=t;this.dispatchEvent(new Event('seeking'));}
}
const a=new LocalAudio(), scheduled=new Map();
let id=1, rev=1;
const c=createSegmentController({
  audio:a, revision:()=>rev, duration:()=>4,
  frame:fn=>{const next=id++;scheduled.set(next,fn);return next;},
  cancelFrame:key=>scheduled.delete(key),
});
const fire=event=>a.dispatchEvent(new Event(event));
assert.equal(c.state,null);
a.time=.3;assert.equal(c.markA(),true);
a.time=.5;assert.equal(c.markB(),false,'ignore accidental very short clips');
a.time=3.85;assert.equal(c.markB(),false,'do not race the natural end');
a.time=.95;assert.equal(c.markB(),true);
assert.equal(scheduled.size,0);
a.paused=false;fire('playing');assert.equal(scheduled.size,1);
a.time=.99;fire('timeupdate');assert.equal(a.time,.3);
fire('seeked');a.currentTime=2;assert.equal(c.state,null,'respect a seek out of the range');
assert.equal(scheduled.size,0);
a.time=1;c.markA();a.time=2;c.markB();rev=2;
fire('timeupdate');assert.equal(c.state,null,'never carry old range onto another track occurrence');
a.time=1;c.markA();a.time=2;c.markB();a.paused=true;fire('pause');
assert.deepEqual(c.state,{a:1,b:2},'pausing retains the marks');assert.equal(scheduled.size,0);
c.dispose();
console.log('segment controller: looping, clear, no EOF overlap, seek, track change and pause OK');
