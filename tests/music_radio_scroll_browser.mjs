// Actual library radio refresh at a scrolled queue over isolated synthetic media.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import {launchChromium} from './_playwright_helper.mjs';
const root=path.resolve('hakoniwa/static');
const server=http.createServer((req,res)=>{
 const url=new URL(req.url,'http://localhost');
 if(url.pathname==='/')return res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'}).end(`<!doctype html>
 <link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css">
 <link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/space/space.css">
 <link rel="stylesheet" href="/static/space/space-music.css">
 <style>body{margin:0;background:#27394c;color:white}.hk-space-root{height:100vh}.spm-root{height:100%}</style>
 <button id="outside">外层控制</button><main class="hk-space-root" data-posture="music"></main>
 <script type="module">
 import {createLibrary} from '/static/space/music-library.js';
 import {musicPlayer,musicRadio} from '/static/views/os-music.js';
 window.syntheticTunes=[];
 musicRadio.tune=(value)=>new Promise(resolve=>window.syntheticTunes.push({value,resolve}));
 const lib=createLibrary({});
 const root=document.createElement('div');root.className='spm-root';root.dataset.mode='library';
 root.append(lib.side,lib.main);document.querySelector('main').append(root);
 lib.main.querySelector('.spm-page').style.cssText='max-height:430px;overflow:auto';
 window.player=musicPlayer;window.lib=lib;
 window.bumpRadio=()=>lib.sync({song:musicPlayer.current(), playing:true,snap:musicPlayer.snapshot()});
 lib.reveal();
 lib.navigate('radio',null,{user:true});
 </script>`);
 if(url.pathname.startsWith('/api/'))return res.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({commands:[],lines:[],songs:[],albums:[],artists:[],items:[],enabled:false}));
 const relative=url.pathname.replace(/^\/static\//,'');const file=path.resolve(root,relative);
 if(!file.startsWith(root+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile())return res.writeHead(404).end();
 const overridden=process.env.HAKONIWA_TEST_STATIC_OVERRIDE_DIR&&path.resolve(process.env.HAKONIWA_TEST_STATIC_OVERRIDE_DIR,relative);
 const source=overridden&&fs.existsSync(overridden)?overridden:file;
 res.writeHead(200,{'Content-Type':file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'application/octet-stream'});fs.createReadStream(source).pipe(res);
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const browser=await launchChromium();
try {
 for(const width of [390,1280]) {
  const page=await browser.newPage({viewport:{width,height:750}});const errors=[];
  page.setDefaultTimeout(4500);
  page.on('pageerror',error=>errors.push(String(error)));
  await page.addInitScript(()=>localStorage.setItem('hakoniwa.music.v1',JSON.stringify({queue:Array.from({length:16},(_,i)=>
   ({id:'draft-'+i,title:'电台草稿'+i,suffix:'wav',duration:300,radioStation:'draft'})),index:0,position:0,savedAt:1})));
  await page.goto(`http://127.0.0.1:${server.address().port}/#/space/music`);
  const prompt=page.getByRole('textbox',{name:'一句话定调电台'});
  await prompt.fill('合成调频草稿');
  await prompt.evaluate(el=>{el.setSelectionRange(2,4);el.dataset.oldRadioRender='stale';});
  await page.evaluate(()=>bumpRadio());
  const duringDraft=await prompt.evaluate(el=>({current:el.dataset.oldRadioRender,focus:document.activeElement===el,range:[el.selectionStart,el.selectionEnd]}));
  assert.deepEqual(duringDraft,{current:'stale',focus:true,range:[2,4]},'typing should not get interrupted by queue refresh');
  await page.locator('#outside').focus();
  await page.waitForFunction(()=>!document.querySelector('[data-old-radio-render]'));
  assert.equal(await prompt.inputValue(),'合成调频草稿','queue refresh after focus leaves must not delete a radio draft');
  assert.ok(await page.locator('#outside').evaluate(el=>el===document.activeElement));
  await prompt.fill('更晚的合成草稿');
  await page.locator('#outside').focus();
  await prompt.evaluate(el=>el.dataset.oldRadioRender='stale');
  await page.evaluate(()=>bumpRadio());
  await page.waitForFunction(()=>!document.querySelector('[data-old-radio-render]'));
  assert.equal(await prompt.inputValue(),'更晚的合成草稿','later edits replace the earlier draft');
  await prompt.focus();
  await prompt.evaluate(el=>{
    el.dispatchEvent(new CompositionEvent('compositionstart'));
    el.form.requestSubmit();
    el.dispatchEvent(new CompositionEvent('compositionend'));
  });
  assert.equal(await page.evaluate(()=>syntheticTunes.length),0,'submitting in the middle of IME composition must not tune');
  await page.waitForTimeout(60); // The next deliberate Enter follows the 40 ms IME confirmation window.
  await prompt.press('Enter');
  await page.waitForFunction(()=>syntheticTunes.length===1);
  assert.equal(await page.evaluate(()=>syntheticTunes[0].value),'更晚的合成草稿');
  assert.ok(await prompt.evaluate(el=>!el.disabled && document.activeElement===el),
    'submitting a delayed tune must not disable the field or eject the keyboard');
  const action=page.locator('.spm-tune-form button');
  assert.equal(await action.getAttribute('aria-disabled'),'true');
  await prompt.fill('调频期间的下一句');
  await prompt.press('Enter');
  assert.equal(await page.evaluate(()=>syntheticTunes.length),1,'Enter must not send again before the reply');
  await page.evaluate(()=>syntheticTunes[0].resolve(false));
  await page.waitForFunction(()=>document.querySelector('.spm-tune-form button').getAttribute('aria-disabled')==='false');
  assert.equal(await prompt.inputValue(),'调频期间的下一句','failed tune keeps the latest draft for retry');
  await prompt.press('Enter');
  await page.waitForFunction(()=>syntheticTunes.length===2);
  await prompt.evaluate(el=>el.dataset.oldRadioRender='stale');
  await page.locator('#outside').focus();
  await page.evaluate(()=>bumpRadio());
  await page.waitForFunction(()=>!document.querySelector('[data-old-radio-render]'));
  assert.equal(await action.getAttribute('aria-disabled'),'true','pending state survives a page repaint');
  await prompt.fill('提交期间的新草稿');
  await prompt.fill('调频期间的下一句');
  await page.evaluate(()=>syntheticTunes[1].resolve(true));
  await page.waitForFunction(()=>document.querySelector('.spm-tune-form button').getAttribute('aria-disabled')==='false');
  assert.equal(await prompt.inputValue(),'调频期间的下一句','older success cannot erase fresh typing even when the text matches');
  await page.evaluate(()=>bumpRadio());
  await action.click();
  await page.waitForFunction(()=>syntheticTunes.length===3);
  assert.equal(await page.evaluate(()=>syntheticTunes[2].value),'调频期间的下一句');
  await action.evaluate(el=>el.dataset.beforeTuneResult='1');
  await page.evaluate(()=>syntheticTunes[2].resolve(true));
  await page.waitForFunction(()=>!document.querySelector('[data-before-tune-result]') &&
    document.querySelector('.spm-tune-input').value==='');
  assert.ok(await page.evaluate(()=>document.querySelector('.spm-tune-submit')===document.activeElement),'the pointer-submitted action retains focus when the result repaints');
  await page.locator('#outside').focus();
  const row=page.getByRole('button',{name:'播放 电台草稿10',exact:true});
  await row.focus();
  const surface=page.locator('.spm-page');
  const before=await surface.evaluate(el=>el.scrollTop);
  assert.ok(before>200,'fixture visibly reaches into the scrollable queue');
  await row.evaluate(el=>el.dataset.oldRadioRender='stale');
  await page.evaluate(()=>bumpRadio());
  await page.waitForFunction(()=>!document.querySelector('[data-old-radio-render]'));
  const after=await surface.evaluate(el=>el.scrollTop);
  assert.ok(Math.abs(before-after)<=1,`same radio view list jumped from ${before} to ${after}`);
  assert.ok(await row.evaluate(el=>el===document.activeElement),'same radio song retains focus across redraw');
  const outer=page.locator("#outside");
  await outer.focus();
  await row.evaluate(el=>el.dataset.oldRadioRender='stale');
  await page.evaluate(()=>bumpRadio());
  await page.waitForFunction(()=>!document.querySelector('[data-old-radio-render]'));
  assert.ok(await outer.evaluate(el=>el===document.activeElement),'background refresh cannot take focus from another surface');
  await page.evaluate(()=>lib.navigate('songs',null,{user:true}));
  await page.getByRole('heading',{name:/歌曲/}).waitFor();
  assert.equal(await surface.evaluate(el=>el.scrollTop),0,'explicit navigation still starts at the top');
  assert.deepEqual(errors,[]);
  console.log('RADIO_QUEUE_SCROLL',width,before,after);
  await page.close();
 }
} finally {await browser.close();server.closeAllConnections();await new Promise(resolve=>server.close(resolve));}
