// 邮件或听歌 → 气泡 → 整页 → 同名另一项。所有请求在隔离浏览器中拦截。
import {launchChromium} from './_playwright_helper.mjs';
import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
const base='http://127.0.0.1:43175';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css"><link rel="stylesheet" href="/static/app.css">
<style>html,body{height:100%;margin:0}#root{height:100%}</style><div id="toast-host" popover="manual"></div><div id="root"></div>
<script type="module">
window.EventSource=class{addEventListener(){} close(){}};
import openSpace from '/static/space/space-shell.js';
import {musicPlayer} from '/static/views/os-music.js';
localStorage.setItem('hk.space.music.mode','clean');
musicPlayer.audio.muted=true;
await openSpace(document.getElementById('root'));
window.player=musicPlayer;
</script>`;
const secondId='fa0038fbcbd40ad434e3a17b33dc7288';
const fileId='0cc38fbcbd40ad434e3a17b33dc72881';
// 静音 PCM，全程不读曲库。
const wave=Buffer.alloc(44+60*8000*2);
wave.write('RIFF');wave.writeUInt32LE(wave.length-8,4);wave.write('WAVEfmt ',8);wave.writeUInt32LE(16,16);
wave.writeUInt16LE(1,20);wave.writeUInt16LE(1,22);wave.writeUInt32LE(8000,24);wave.writeUInt32LE(16000,28);
wave.writeUInt16LE(2,32);wave.writeUInt16LE(16,34);wave.write('data',36);wave.writeUInt32LE(wave.length-44,40);
const email='case@fixture.invalid',accounts=[{email,badge_label:'合成信箱'}];
const thread=key=>({subject:'同名见面',thread_key:key,account:email,date:'2026-12-05T00:00:00Z',unread:false,can_reply:true});
const main={id:71,title:'合成主聊',pin:'main',last_at:'2026-12-07T00:00:00Z'};
const browser=await launchChromium();
try{
 for(const width of [412,1024])for(const scenario of ['keep','remove','keep-slow','remove-slow','bubble','full','full-remove','full-duplicate','full-pending','full-failed']){
  const fullSong=scenario.startsWith('full');
  const pendingFile=scenario==='full-pending',failedFile=scenario==='full-failed';
  const cut=scenario.startsWith('remove'), slow=scenario.endsWith('-slow');
  const release=Promise.withResolvers();
  const page=await browser.newPage({viewport:{width,height:890},reducedMotion:'reduce'});
  const errors=[],uploads=[],sends=[];
  page.setDefaultTimeout(5000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url()),p=u.pathname;
   if(u.origin!==base)return route.abort();
   const ok=json=>route.fulfill({json});
   if(p==='/fixture')return route.fulfill({contentType:'text/html',body:html});
   if(p==='/api/mailbox/threads')return ok({account:email,accounts,view:"aggregate",threads:['a','b'].map(thread)});
   if(p.startsWith('/api/mailbox/threads/')){
    const key=p.split('/').at(-1);
    return ok({thread:thread(key),messages:[{id:'reply-'+key,account:email,direction:'inbound',from:'hello@fixture.invalid',date:'2026-12-05T00:00:00Z',body:key==='a'?'上午10点。':'下午3点。'}]});
   }
   if(p==='/api/chat/files'){
    uploads.push(p);
    const extra=uploads.length>1;
    if(extra && pendingFile)await release.promise;
    if(extra && failedFile)return route.fulfill({status:503,json:{error:'合成失败'}});
    const id=extra && scenario!=='full-duplicate'?secondId:fileId;
    return ok({file:{id,kind:'file',name:extra?'score.txt':'fixture.txt',size:4,mime:'text/plain'}});
   }
   if(p==='/api/chat/bubble'||p.endsWith('/messages')){
    sends.push(req.postDataJSON());
    if(slow && sends.length===1)await release.promise;
    if(slow && sends.length>1){
     const id=100+2*sends.length;
     const events=[['start',{thread:main,user:{id:id-1},assistant:{id}}],
      ['done',{message:{id,status:'done',parts:[{type:'text',text:'合成完成'}]}}]];
     return route.fulfill({contentType:'text/event-stream',body:events.map(([ev,d])=>'event: '+ev+'\ndata: '+JSON.stringify(d)+'\n\n').join('')});
    }
    return route.fulfill({status:503,json:{error:'blocked'}});
   }
   if(p==='/api/chat/threads')return ok({pinned:[main],threads:[main],more:false});
   if(p==='/api/chat/threads/71')return ok({thread:main,messages:[],has_more:false});
   if(p==='/api/chat/current')return ok({thread:main,main_thread:main,fresh:true});
   if(p==='/api/chat/models')return ok({models:['slot/chat'],default:'slot/chat'});
   if(p==='/api/sanctuary/creations')return ok([]);
   if(p.startsWith('/api/music/stream/'))return route.fulfill({contentType:'audio/wav',body:wave});
   if(p.startsWith('/api/music/lyrics/'))return ok({lines:[]});
   if(p==='/api/music/foryou')return ok(null);
   if(p.startsWith('/api/')){return ok({});}
   if(!p.startsWith('/static/'))return route.abort();
   const mime=p.endsWith('.css')?'text/css':p.endsWith('.js')?'text/javascript':'application/octet-stream';
   try{return await route.fulfill({contentType:mime,body:await readFile('hakoniwa'+p)});}catch{return route.abort();}
  });
  try{
   const input=page.locator('.sp-omni-input');
   const attach=async()=>{
    await page.locator('footer input[type=file]').first().setInputFiles({name:'fixture.txt',mimeType:'text/plain',buffer:Buffer.from('test')});
    await page.getByRole('button',{name:'不发 fixture.txt',exact:true}).waitFor();
   };
   const closeBubble=async()=>{
    // 失败回显可能展开抽屉；先合上抽屉、再收起气泡。
    for(let i=0;i<2 && await page.locator('.hk-space-root.is-chat-summoned').count();i++) await page.keyboard.press('Escape');
   };
   const send=async()=>{
    const sent=page.waitForResponse(r=>r.url().includes('/api/chat/bubble'));
    await page.locator('.sp-omni-send-btn').click();
    await sent;
    await page.locator('.sp-omni-send-btn:not(.is-stop)').waitFor();
    return sends.at(-1);
   };
   if(scenario==='bubble'||fullSong){
    await page.goto(base+'/fixture#/space/music');
    await page.waitForFunction(()=>window.player && document.querySelector('.spm-root'));
    await page.evaluate(()=>player.play(['first','second'].map(id=>({id,title:'相同歌名',artist:'合成歌手',duration:60,suffix:'wav'})),0));
    await page.waitForFunction(()=>player.audio.readyState>=2);
    const aboutSong=async()=>{
     await page.locator('.spm-pod-more:visible').first().click();
     await page.getByText('跟她聊这首',{exact:true}).first().click();
    };
    let text='前奏那一拍是怎么回事';
    await aboutSong();
    await input.fill(text);
    await attach();
    if(fullSong){
     await page.locator('.sp-omni-hist-btn').click();
     await page.locator('.ask-topic-x').waitFor();
     assert.equal(await page.locator('.ask-input').inputValue(),text);
     // 整页新增的附件与气泡带来的附件不在同一个托盘。
     if(scenario==='full-remove'){
      await page.getByRole('button',{name:'移除 fixture.txt'}).click();
      text='';
      await page.locator('.ask-input').fill(text);
     }
     const choose=page.waitForEvent('filechooser');
     await page.getByRole('button',{name:'添加图片或文件',exact:true}).click();
     await (await choose).setFiles({name:'score.txt',mimeType:'text/plain',buffer:Buffer.from('test')});
     const state=pendingFile?'[data-uploading]':failedFile?'.is-bad':':not([data-uploading]):not(.is-bad)';
     await page.locator('.ask-draft'+state).filter({hasText:'score.txt'}).waitFor();
     await page.locator('.ask-input').blur();
    }else await closeBubble();
    await page.locator('[aria-label="下一首"]:visible').first().click();
    await page.waitForFunction(()=>player.current()?.id==='second');
    if(fullSong){
     await page.keyboard.press('Escape');
     await page.locator('.hk-space-root[data-posture=music]').waitFor();
    }else await page.locator('.sp-chat-toggle').click();
    if(pendingFile||failedFile){
     try{
      await page.getByText(/草稿留在整页对话/).first().waitFor();
      assert.equal(await input.inputValue(),'');
      assert.equal(await page.locator('.hk-space-root.is-chat-summoned').count(),0);
     }finally{release.resolve();}
     await page.locator('#toast-host .toast-act').click();
     await page.locator('.ask-draft:not([data-uploading])').filter({hasText:'score.txt'}).waitFor();
     assert.equal(await page.locator('.ask-draft').count(),2);
     assert.equal(await page.locator('.ask-input').inputValue(),text);
     assert.equal(await page.locator('.ask-topic-x').count(),1);
     assert.equal(sends.length,0);
     assert.equal(uploads.length,2);
     assert.deepEqual(errors,[]);
     console.log(width,scenario,'whole draft stayed on the full page');
     continue;
    }
    const ids=scenario==='full'?[fileId,secondId]:scenario==='full-remove'?[secondId]:[fileId];
    for(const id of ['first','second']){
     // 切歌不等于改话题，手动再点「跟她聊这首」才转到乙。
     if(id==='second'){await closeBubble();await aboutSong();}
     await input.waitFor();
     assert.equal(await input.inputValue(),text);
     const body=await send();
     assert.equal(body.text,text);
     assert.equal(body.thread_id,71);
     assert.deepEqual(body.file_ids,ids);
     assert.deepEqual(body.scope,{area:'music',object:id});
     assert.equal(body.focus.id,id);
    }
    assert.equal(sends.length,2);
    assert.equal(uploads.length,fullSong?2:1);
    assert.deepEqual(errors,[]);
    console.log(width,scenario,'same-name next track and explicit switch passed');
    continue;
   }

   await page.goto(base+'/fixture#/space/mail');
   const row=key=>page.locator('.sp-mail-row[data-thread-key="'+key+'"]');
   const ask=page.getByRole('button',{name:'让小夏拟一句',exact:true});
   await row('a').click();await ask.click();
   await input.waitFor();
   assert.match(await input.inputValue(),/上午10点/);
   await input.fill('甲稿，留上午');
   await attach();
   await page.locator('.sp-omni-hist-btn').click();
   const full=page.locator('.ask-input');
   await full.waitFor();
   await page.locator('.ask-topic-x').waitFor();
   assert.equal(await full.inputValue(),'甲稿，留上午');
   assert.match(await page.locator('.ask-draft').innerText(),/fixture.txt/);
   if(cut)await page.locator('.ask-topic-x').click();
   await full.fill('甲稿，改到九点');await full.blur();
   await page.keyboard.press('Escape');
   await page.locator('.hk-space-root[data-posture=mail]').waitFor();
   await input.waitFor();
   const topic=page.locator('.sp-omni-topic-chip:visible');
   const file=page.getByRole('button',{name:'不发 fixture.txt',exact:true});
   let textAfter='甲稿，改到九点';
   const checkDraft=async()=>{
    assert.equal(await input.inputValue(),textAfter);
    assert.equal(await file.count(),1);
    assert.equal(await topic.count(),cut?0:1);
   };
   await checkDraft();
   await input.press('Escape');
   const back=page.locator('.sp-mail-back:visible');
   if(await back.count())await back.first().click();
   await row('b').click();
   await page.getByText('下午3点。',{exact:true}).first().waitFor();
   await ask.click();
   await input.waitFor();
   await checkDraft();

   // 首发 + 503 后手动重试。正文、附件不丢；明确移除的话题不可在失败恢复时复活。
   for(let n=1;n<=2;n++){
    const before=textAfter;
    const pending=slow && n===1 ? page.waitForRequest('**/api/chat/bubble') : null;
    const attempt=send();
    if(pending){
     await pending;
     try{await input.fill('还要提醒带伞');}finally{release.resolve();}
     textAfter+='\n还要提醒带伞';
    }
    const body=await attempt;
    assert.equal(sends.length,n);
    assert.equal(body.thread_id,71);
    assert.equal(body.text,before);
    assert.deepEqual(body.file_ids,[fileId]);
    if(cut){
     assert.equal(body.scope,undefined);
     assert.equal(body.focus,undefined);
    }else{
     assert.equal(body.scope.object,'mail:reply-a');
     assert.equal(body.focus.id,'reply-a');
    }
    if(!slow || n===1)await checkDraft();
   }
   if(slow){
    assert.equal(await input.inputValue(),'');
    assert.equal(await file.count(),0);
    await closeBubble();
    if(await back.count())await back.first().click();
    await row('a').click();
    await ask.click();
    await input.fill('再问一次甲的地址');
    const next=await send();
    assert.equal(next.scope.object,'mail:reply-a');
    assert.equal(next.focus.id,'reply-a');
    assert.equal(next.text,'再问一次甲的地址');
    assert.deepEqual(next.file_ids,[]);
    assert.equal(sends.length,3);
    assert.equal(uploads.length,1);
    assert.deepEqual(errors,[]);
    console.log(width,scenario,'late 503, edited draft, manual retry and fresh A passed');
    continue;
   }
   await input.fill('');
   await file.click();
   await closeBubble();
   await ask.click();
   await input.waitFor();
   assert.match(await input.inputValue(),/下午3点/);
   const second=await send();
   assert.equal(second.scope.object,'mail:reply-b');
   assert.equal(second.focus.id,'reply-b');
   assert.deepEqual(second.file_ids,[]);
   assert.equal(sends.length,3);
   assert.equal(uploads.length,1);
   assert.deepEqual(errors,[]);
   console.log(width,cut?'removed':'kept','503+explicit retry and new B passed');
  }finally{release.resolve();await page.close();}
 }
}finally{await browser.close();}
