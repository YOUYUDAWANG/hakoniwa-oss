import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30852';
const html=`<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
import {musicPlayer} from '/static/views/os-music.js';
const running=new WeakSet();
const pending=new WeakMap();
window.holdAudio=false;
Object.defineProperty(HTMLMediaElement.prototype,'paused',{get(){return !running.has(this);}});
Object.defineProperty(HTMLMediaElement.prototype,'src',{get(){return '';},set(){}});
HTMLMediaElement.prototype.play=function(){
  if (!running.has(this)) {
    running.add(this);
    if (this.tagName==='AUDIO' && window.holdAudio) {
      let accept, cancel;
      const wait=new Promise((resolve,reject)=>{accept=resolve;cancel=reject;});
      pending.set(this,{accept,cancel});
      return wait;
    }
    queueMicrotask(()=>this.dispatchEvent(new Event('play')));
  }
  return Promise.resolve();
};
HTMLMediaElement.prototype.pause=function(){
  const task = pending.get(this);
  if (task) {pending.delete(this);task.cancel(new DOMException('Interrupted','AbortError'));}
  if (running.delete(this)) queueMicrotask(()=>this.dispatchEvent(new Event('pause')));
};
const view=createCinemaView();
document.body.append(view.root);
view.reveal();
window.test={musicPlayer, open:()=>view.openTarget({play:'synthetic'}), endBuffering:()=>{
  window.holdAudio=false;
  const task=pending.get(musicPlayer.audio);
  if(task){pending.delete(musicPlayer.audio);task.accept();}
}};
</script>`;
const browser=await launchChromium({args:['--mute-audio']});
try {
  for(const kind of ['untouched','volume','different','explicit-pause','film-overtakes-loading-song','new-song-takes-control']){
    const page=await browser.newPage();
    const errors=[];
    page.on('pageerror',e=>errors.push(String(e)));
    await page.route('**/*',async route=>{
      const u=new URL(route.request().url());
      if(u.origin!==base)return route.abort();
      if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/api/cinema')return route.fulfill({json:{connected:true,continue:[],shelves:[]}});
      if(u.pathname==='/api/cinema/play/synthetic')return route.fulfill({json:{
        id:'synthetic',label:'合成片',source:'fixture',container:'mp4',playable:true,duration:240,
      }});
      if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(u.pathname.startsWith('/static/')&&f.startsWith(root)&&u.pathname.endsWith('.js')&&fs.existsSync(f))
        return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f)});
      return route.fulfill({status:404});
    });
    await page.goto(base);
    await page.waitForFunction(()=>Boolean(window.test));
    await page.evaluate(async kind=>{
      const a=[{id:'synth-a',title:'合成曲甲',duration:120}];
      if(kind==='film-overtakes-loading-song'){
        window.holdAudio=true;
        window.firstSong=test.musicPlayer.play(a);
      }else{
        await test.musicPlayer.play(a);
        if(!test.musicPlayer.playing()) throw new Error('Fixture music did not start');
      }
      test.open();
    },kind);
    const player=page.getByRole('dialog',{name:'播放器'});
    await player.getByText('合成片',{exact:true}).waitFor();
    await page.waitForFunction(()=>!document.querySelector('video.sp-cin-video')?.paused && !test.musicPlayer.playing());
    if(kind==='film-overtakes-loading-song'){
      await page.evaluate(async()=>{test.endBuffering();await window.firstSong;});
      assert.equal(await page.locator('video.sp-cin-video').evaluate(v=>v.paused),false);
      assert.equal(await page.evaluate(()=>test.musicPlayer.meta().status),'paused');
    }
    if(kind==='new-song-takes-control'){
      await page.evaluate(()=>test.musicPlayer.play([{id:'synth-b',title:'合成曲乙',duration:120}]));
      await page.waitForFunction(()=>document.querySelector('video.sp-cin-video')?.paused && test.musicPlayer.playing());
    }
    const pausedAt=await page.evaluate(()=>test.musicPlayer.controlVersion());
    await page.evaluate(async kind=>{
      if(kind==='volume') await test.musicPlayer.command('volume',{value:.36});
      if(kind==='different'){
        document.querySelector('video.sp-cin-video').pause();
        await test.musicPlayer.play([{id:'synth-b',title:'合成曲乙',duration:120}]);
        await test.musicPlayer.command('pause');
      }
      if(kind==='explicit-pause') await test.musicPlayer.command('pause');
    },kind);
    await player.getByRole('button',{name:'返回',exact:true}).click();
    await player.waitFor({state:'hidden'});
    const result=await page.evaluate(()=>({id:test.musicPlayer.current()?.id,status:test.musicPlayer.meta().status,version:test.musicPlayer.controlVersion()}));
    if(kind==='new-song-takes-control'){
      assert.equal(result.id,'synth-b');
      assert.equal(result.status,'playing');
      assert.equal(result.version,pausedAt,'cinema must not take control back from the newly selected song');
    }else if(kind==='untouched'||kind==='volume'||kind==='film-overtakes-loading-song'){
      assert.equal(result.id,'synth-a');
      assert.equal(result.status,'playing','closing an untouched film still restores the original track');
    }else{
      assert.equal(result.id,kind==='different'?'synth-b':'synth-a');
      assert.equal(result.status,'paused','closing a film may not reverse newer user transport intent: '+kind);
    }
    assert.ok(result.version>=pausedAt);
    assert.deepEqual(errors,[]);
    console.log(kind,result);
    await page.close();
  }
} finally {await browser.close();}
