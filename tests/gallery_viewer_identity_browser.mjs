import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:36983';
const modulePath=process.env.GALLERY_ENTRY||'/static/space/wallpaper-picker.js';
const css=process.env.GALLERY_CSS||'/static/space/space-gallery.css';
const fixture='/gallery-identity-fixture';
const art=(key,name)=>({id:key,source:'pixiv',type:'illust',name,src:'/synthetic/t-'+key+'.svg',
 full:'/synthetic/'+key+'.svg',regular:'/synthetic/'+key+'.svg',tags:['合成标签'+key],pages:1});
const photos=[art('a','横幅合成图'),art('b','纵幅合成图'),art('c','方形合成图')];
const sizes={a:[60,40],b:[30,90],c:[80,80]};
const html=`<!doctype html><meta charset=utf-8><meta name="viewport" content="width=device-width">
<link rel=stylesheet href="${css}"><div id=toast-host popover=manual></div>
<script type=module>
import {createGalleryView} from '${modulePath}';
const view=createGalleryView();document.body.append(view.root);view.reveal();window.galleryFixture=view;
</script>`;
function gate(){let mark,release;return {seen:new Promise(r=>mark=r),held:new Promise(r=>release=r),mark,release};}
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:840},reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const b=gate(), c=gate(), errors=[], writes=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async r=>{
   const req=r.request(),u=new URL(req.url());
   if(u.origin!==origin)return r.abort();
   if(req.method()!=='GET'){writes.push(u.pathname);return r.abort();}
   if(u.pathname===fixture)return r.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/gallery/sources')return r.fulfill({json:{pixiv:{connected:true},pinterest:{connected:false}}});
   if(u.pathname==='/api/gallery/feed')return r.fulfill({json:{items:photos}});
   if(u.pathname==='/api/atelier/static-walls')return r.fulfill({json:{paths:[]}});
   if(u.pathname.startsWith('/api/'))return r.fulfill({json:{}});
   const match=u.pathname.match(/^\/synthetic\/(t-)?([abc])\.svg$/);
   if(match){
    const [,thumb,key]=match;
    if(!thumb&&key==='b'){b.mark();await b.held;}
    if(!thumb&&key==='c'){c.mark();await c.held;}
    const [w,h]=sizes[key];
    return r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="'+w+'" height="'+h+'"><rect width="100%" height="100%" fill="'+({a:'red',b:'green',c:'blue'}[key])+'"/></svg>'});
   }
   if(u.pathname.startsWith('/static/')){
    if(live)return r.continue();
    try{return r.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:await readFile('hakoniwa'+u.pathname)});}
    catch{return r.abort();}
   }
   return r.abort();
  });
  await page.goto(origin+fixture);
  await page.getByRole('button',{name:'pixiv',exact:true}).click();
  await page.getByRole('listitem',{name:'横幅合成图',exact:true}).click();
  const image=page.locator('.sp-gal-viewer-img');
  await image.waitFor();
  const loaded=key=>page.waitForFunction(k=>document.querySelector('.sp-gal-viewer-img').currentSrc.endsWith('/'+k+'.svg')&&document.querySelector('.sp-gal-viewer-img').complete,key);
  await loaded('a');
  await page.getByRole('button',{name:'信息（I）'}).click();
  const info=page.getByRole('complementary',{name:'作品信息'});
  await info.getByText('60 × 40',{exact:true}).waitFor();
  const next=()=>page.evaluate(()=>window.galleryFixture.command('next'));
  await next();await b.seen;
  assert.equal(await page.locator('.gx-vtitle').innerText(),'纵幅合成图');
  assert.equal(await image.evaluate(el=>el.currentSrc.endsWith('/a.svg')&&getComputedStyle(el).visibility==='visible'),false,
    'a new caption must not be paired with the previous decoded image');
  await info.getByRole('heading',{name:'纵幅合成图',exact:true}).waitFor();
  assert.equal(await info.getByText('60 × 40',{exact:true}).count(),0);
  const tag=info.getByRole('button',{name:'合成标签b',exact:true});
  await tag.focus();
  b.release();await loaded('b');
  await image.waitFor();
  await info.getByText('30 × 90',{exact:true}).waitFor();
  assert.ok(await tag.evaluate(el=>el===document.activeElement),'decoding only updates the dimensions, not the tag buttons');
  await next();await c.seen;
  await info.getByRole('heading',{name:'方形合成图',exact:true}).waitFor();
  assert.equal(await info.getByText('30 × 90',{exact:true}).count(),0);
  await page.evaluate(()=>window.galleryFixture.command('previous'));
  await loaded('b');
  c.release();
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert.equal(await page.locator('.gx-vtitle').innerText(),'纵幅合成图');
  assert.ok(await image.evaluate(el=>el.currentSrc.endsWith('/b.svg')));
  await info.getByText('30 × 90',{exact:true}).waitFor();
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('GALLERY_VIEWER_IDENTITY',live?'live':'local',width);
 }
}finally{await browser.close();}
