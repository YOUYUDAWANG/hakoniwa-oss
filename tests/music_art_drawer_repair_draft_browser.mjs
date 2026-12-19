import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {launchChromium} from './_playwright_helper.mjs';

const root=path.resolve(process.argv[2] || 'hakoniwa/static');
const base='https://art.fixture.test';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/space/space-music.css"><div id="fixture-status" role="status"></div>
<button id="open">本曲曲绘抽屉</button><script type="module">
import {openSongArtMenu} from '/static/space/music-art-popover.js';
let imageId=1;
const images=[1,2].map(x=>({image_id:x,label:'合成画 '+x,url:'/art.svg?i='+x}));
const anchor=document.querySelector('#open');
anchor.onclick=()=>openSongArtMenu(anchor,()=>({
  shown:true,imageId,images,count:2,
  onSelectImage:async(id)=>{imageId=id;},
  onRepair:async(id,note)=>{
    const res=await fetch('/api/music/song-art/images/'+id+'/repair',{
      method:'POST',body:JSON.stringify({note,song_id:'fixture-song'})
    });
    const out=await res.json();
    if(out.ok)document.querySelector('#fixture-status').textContent='已排入局部修补';
    else document.querySelector('#fixture-status').textContent=out.error;
    return out;
  },
}),{mode:'see'});
</script>`;
const browser=await launchChromium();
let failed=false;
try {
 for (const width of [390,1280]) for (const scenario of ['same image new text','switch picture','composing','clean submit','failed submit']) {
  const page=await browser.newPage({viewport:{width,height:844}});
  const errors=[],unexpected=[],posts=[];
  page.setDefaultTimeout(5000);
  page.on('pageerror',e=>errors.push(e.message));
  let release;
  try {
   let entered;
   const hold=new Promise(r=>{release=r;});
   const at=new Promise(r=>{entered=r;});
   await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    const method=route.request().method();
    if(u.origin===base && u.pathname==='/' && method==='GET') return route.fulfill({contentType:'text/html',body:html});
    if(u.origin===base && u.pathname==='/art.svg' && method==='GET') return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="500"><rect width="800" height="500" fill="indigo"/></svg>'});
    if(u.origin===base && u.pathname==='/api/music/song-art/images/1/repair' && method==='POST'){
      posts.push([u.pathname,JSON.parse(route.request().postData())]);entered();
      await hold;
      return route.fulfill({json:scenario==='failed submit'?{ok:false,error:'合成提交失败'}:{ok:true}});
    }
    if(u.origin===base && /^\/api\/music\/sessions\/[a-f0-9-]{36}$/.test(u.pathname)) return route.fulfill({json:{}});
    if(u.origin===base && u.pathname==='/api/music/autocontinue' && method==='GET') return route.fulfill({json:{enabled:false}});
    if(u.origin===base && u.pathname==='/api/music/song-art/fixture-song/images' && method==='GET'){
      const orientation=u.searchParams.get('orientation');
      assert.ok(['portrait','landscape'].includes(orientation));
      return route.fulfill({json:{images:[1,2].map(x=>({image_id:x,label:'合成画 '+x,url:'/art.svg?i='+x,orientation}))}});
    }
    if(u.origin===base&&u.pathname.startsWith('/static/')&& /\.(js|css)$/.test(u.pathname)&&method==='GET'){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root+'/')&&fs.existsSync(f)) return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
    }
    unexpected.push([method,u.pathname]);return route.abort();
   });
   await page.goto(base);
   await page.getByRole('button',{name:'本曲曲绘抽屉',exact:true}).click();
   await page.locator('[data-more]').click();
   await page.locator('[data-repair]').click();
   const input=page.getByRole('textbox',{name:'局部修补说明'});
   const ready=page.getByRole('group',{name:'局部无痕修补'}).getByRole('button',{name:'修补',exact:true});
   await input.fill('测试旧草稿');
   await ready.click();
   await at;
   if(scenario==='switch picture'){
     await page.getByRole('button',{name:'合成画 2（单击铺上舞台）'}).click();
     assert.equal(await input.inputValue(),'','切到第二幅不继承第一幅的修补草稿');
     await input.fill('测试第二幅新草稿');
   } else if(scenario==='composing'){
     await input.evaluate(el=>{window.composingInput=el;el.focus();el.dispatchEvent(new CompositionEvent('compositionstart',{data:'に'}));});
   } else if(scenario==='same image new text') await input.fill('测试同图的新草稿');
   const response=page.waitForResponse(r=>r.url().includes('/1/repair'));
   release();
   await (await response).finished();
   await page.getByText(scenario==='failed submit'?'合成提交失败':/已排入局部修补/).waitFor({timeout:4500});
   assert.deepEqual(posts, [['/api/music/song-art/images/1/repair',{note:'测试旧草稿',song_id:'fixture-song'}]]);
   if(scenario==='clean submit'){
     await input.waitFor({state:'detached'});
   } else if(scenario==='failed submit'){
     assert.equal(await input.inputValue(),'测试旧草稿');
     assert.ok(await ready.isEnabled());
   } else if(scenario==='composing'){
     assert.equal(await input.evaluate(el=>window.composingInput===el),true,'IME 组合期间保留原输入节点');
     await input.evaluate(el=>{el.value='日本語';el.dispatchEvent(new CompositionEvent('compositionend',{data:'日本語'}));});
     await page.getByRole('button',{name:'合成画 2（单击铺上舞台）'}).click();
     await page.getByRole('button',{name:'合成画 1（单击铺上舞台）'}).click();
     assert.equal(await input.inputValue(),'日本語');
   } else {
     assert.equal(await input.inputValue({timeout:1500}),scenario==='switch picture'?'测试第二幅新草稿':'测试同图的新草稿');
     assert.ok(await ready.isEnabled());
   }
   assert.deepEqual(errors,[]);assert.deepEqual(unexpected,[]);
   console.log('PASS',width,scenario);
  } catch(e){failed=true;console.error('FAIL',width,scenario,e.message,errors,unexpected);}
  finally{release?.();await page.close();}
 }
}finally{await browser.close();}
if(failed) process.exitCode=1;
