import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:31088';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-gallery.css">
<div id="toast-host" popover="manual"></div><script type="module">
import {createAtelierView} from '/static/space/atelier-view.js';
const view=createAtelierView(); document.body.append(view.root); view.reveal();
</script>`;
function pending() {
 let release,entered;
 const done=new Promise(r=>{release=r;}), started=new Promise(r=>{entered=r;});
 return {release,entered,done,started};
}
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
  page.setDefaultTimeout(4500);
  const errors=[], edits=[], reads=[], out=[];
  const titles={1:'合成旧画 A',2:'合成在读画 B'};
  const data={1:false,2:false};
  let hold=pending();
  const dossier=id=>({work:{id,title:titles[id],archived:data[id]},today:0,
    versions:[1,2].map(n=>({id:id*10+n,change:'版本 '+n,images:[],refs:[],segments:{subject:titles[id]+' 版 '+n}}))});
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(), u=new URL(req.url());
   if(u.origin!==base){out.push(u.href);return route.abort();}
   if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
   const match=u.pathname.match(/^\/api\/atelier\/works\/(1|2)$/), id=Number(match?.[1]);
   if(id && req.method()==='PATCH'){
    const payload=req.postDataJSON(); edits.push([id,payload]);
    if(hold){const h=hold;hold=null;h.entered();await h.done;}
    data[id]=payload.archived;return route.fulfill({json:dossier(id)});
   }
   if(req.method()!=='GET'){out.push(req.method()+' '+u.pathname);return route.abort();}
   if(u.pathname==='/api/atelier/works'){
    const archived=u.searchParams.get('archived')==='1';
    return route.fulfill({json:{works:[1,2].filter(id=>data[id]===archived).map(id=>({id,title:titles[id]}))}});
   }
   if(id){reads.push(id);return route.fulfill({json:dossier(id)});}
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')&&/\.(js|css)$/.test(u.pathname)){
    const f=path.resolve(root,u.pathname.slice('/static/'.length));
    if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
   }
   return route.fulfill({status:404});
  });
  const tile=id=>page.locator('.atl-tile').filter({hasText:titles[id]});
  const subject=page.getByRole('textbox',{name:'主体',exact:true});
  const check=async (id,ver=2)=>{await subject.waitFor();assert.equal(await subject.inputValue(),titles[id]+' 版 '+ver);};
  const back=()=>page.getByRole('button',{name:/作品/}).filter({visible:true}).first().click();
  const trash=()=>page.getByRole('tab',{name:'已删除',exact:true}).click();
  const all=()=>page.getByRole('tab',{name:'全部',exact:true}).click();
  const delayed=hold;
  await page.goto(base);
  await tile(1).click(); await check(1);
  await page.getByRole('button',{name:'删掉',exact:true}).click();
  await delayed.started;
  await back();
  await tile(2).click(); await check(2);
  const before=reads.length;
  delayed.release();
  await page.getByText('删掉了「合成旧画 A」',{exact:true}).waitFor();
  assert.equal(await subject.isVisible(),true,'late archive must not dismiss newer work');
  await check(2);
  assert.equal(reads.length,before);
  await back(); await trash(); await tile(1).click(); await check(1);
  const restoration=hold=pending();
  await page.getByRole('button',{name:'恢复',exact:true}).click();
  await restoration.started;
  await back(); await all(); await tile(2).click(); await check(2);
  restoration.release();
  await page.getByText('「合成旧画 A」恢复了',{exact:true}).waitFor();
  await check(2);
  await back(); await tile(1).click(); await check(1);
  await page.getByRole('button',{name:'删掉',exact:true}).click();
  await tile(2).waitFor();
  await trash(); await tile(1).click(); await check(1);
  // Restore while still viewing the old version: only the archive state changes.
  await page.locator('.atl-rail-item').filter({hasText:'版本 1'}).first().click();
  await check(1,1);
  await page.getByRole('button',{name:'恢复',exact:true}).click();
  await page.getByRole('button',{name:'删掉',exact:true}).waitFor();
  await check(1,1);
  await page.getByRole('button',{name:'删掉',exact:true}).click();
  await page.getByRole('button',{name:'撤销',exact:true}).last().click();
  await all(); await tile(1).waitFor();
  assert.deepEqual(edits,[true,false,true,false,true,false].map(archived=>[1,{archived}]));
  assert.deepEqual(errors,[]);assert.deepEqual(out,[]);
  console.log(width,'archive and restore keep the active work/version when old receipts arrive');
  await page.close();
 }
}finally{await browser.close();}
