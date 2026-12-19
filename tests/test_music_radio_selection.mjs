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
async function startStation(f,id,prefix=id){
 const pending=f.radio.start(id); f.requests.at(-1).resolve({station:{id,title:id},songs:Array.from({length:7},(_,i)=>song(`${prefix}-${i}`))});
 assert.equal(await pending,true);return pending;
}

test('obsolete refill cannot undo a completed same-station refresh',async()=>{
 const f=setup();await startStation(f,'draft');const refill=f.radio.refill(true);
 const refresh=f.radio.refreshUpcoming();f.requests.at(-1).resolve({songs:Array.from({length:7},(_,i)=>song('fresh-'+i))});await refresh;
 f.requests[1].resolve({songs:[song('obsolete-refill')]});assert.equal(await refill,false);
 assert.equal(f.engine.snapshot().queue.some(s=>s.id==='obsolete-refill'),false);
});
test('old dislike feedback cannot undo a newer manual refresh',async()=>{
 const f=setup();await startStation(f,'draft');const dislike=f.radio.dislikeCurrent();await tick();
 const feedback=f.requests.find(r=>r.path.endsWith('/feedback'));
 const refresh=f.radio.refreshUpcoming();f.requests.at(-1).resolve({songs:Array.from({length:7},(_,i)=>song('fresh-'+i))});await refresh;
 feedback.resolve({songs:[song('obsolete-feedback')]});await dislike;
 assert.equal(f.engine.snapshot().queue.some(s=>s.id==='obsolete-feedback'),false);
 assert.ok(f.engine.snapshot().queue.some(s=>s.id==='fresh-0'));
});
test('rapid dislike commands remove their own entry, not an index shifted by another removal',async()=>{
 const f=setup();await startStation(f,'draft');const first=f.radio.dislikeCurrent();const second=f.radio.dislikeCurrent();await tick();
 for(const request of f.requests.filter(r=>r.path.endsWith('/feedback')))request.resolve({songs:[]});
 await Promise.all([first,second]);
 assert.equal(f.engine.current().id,'draft-2');
 assert.deepEqual(f.engine.snapshot().queue.map(s=>s.id),['draft-2','draft-3','draft-4','draft-5','draft-6']);
});

test('legacy auto continuation never takes ownership of an ordinary queue, even on reload', async () => {
 const f=setup();
 const old={...song('old'),radioStation:'auto',recSurface:'pick',by:'nijika'};
 await f.engine.command('play',{songs:[song('manual'),old]});
 assert.equal(f.radio.state().active,false);
 await f.engine.command('next');
 assert.equal(f.radio.restoreFromQueue(),false);
 assert.equal(f.requests.length,0);
});

test('feedback replaces upcoming once, without refilling in the middle or losing a manual entry', async () => {
 const f=setup(); await startStation(f,'personal','online:youtube:personal');
 await f.engine.command('next');
 await f.engine.command('enqueue',{song:song('manual')});
 const dislike=f.radio.dislikeCurrent(); await tick();
 const feedback=f.requests.find(r=>r.path.endsWith('/feedback'));
 assert.equal(feedback.body.anchor.id,'online:youtube:personal-0');
 assert.ok(feedback.body.exclude_songs.some(s=>s.id==='online:youtube:personal-6'));
 assert.equal(feedback.body.exclude.includes('online:youtube:personal-1'),false);
 feedback.resolve({songs:Array.from({length:7},(_,i)=>song('new-'+i))});
 await dislike; await tick();
 assert.deepEqual(f.requests.map(r=>r.path),['/api/music/radio/next','/api/music/radio/feedback']);
 assert.deepEqual(f.engine.snapshot().queue.map(s=>s.id),['online:youtube:personal-0','online:youtube:personal-2','manual',...Array.from({length:7},(_,i)=>'new-'+i)]);
});

test('restoring an unsynced station asks for the saved server preference on first refill',async()=>{
 const f=setup();
 await f.engine.command('play',{songs:[{...song('current'),radioStation:'mix'}]});
 assert.equal(f.requests.length,1);
 assert.equal(f.requests[0].body.style,undefined);
 f.requests[0].resolve({style:'explore',songs:Array.from({length:7},(_,i)=>song('new-'+i))});
 await tick();
 assert.equal(f.radio.state().style,'explore');
});

test('ordinary feedback at queue end is saved before asking for more and cannot advance a replacement',async()=>{
 const f=setup();
 await f.engine.command('play',{songs:[song('last')]});
 const pending=f.radio.dislikeCurrent(); await tick();
 assert.equal(f.requests.length,1);
 assert.equal(f.requests[0].body.feedback_only,true);
 assert.equal(f.engine.meta().status,'paused');
 await f.engine.command('play',{songs:[song('replacement'),song('next')]});
 f.requests[0].resolve({songs:[]}); await pending;
 assert.equal(f.engine.current().id,'replacement');
 assert.equal(f.radio.state().active,false);
});
