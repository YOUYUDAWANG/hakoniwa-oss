import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const origin='http://127.0.0.1:30758';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="/static/space/space-cinema.css">
<style>body{margin:0}.sp-cin-posture{height:100dvh}</style>
<script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
const view=createCinemaView(); document.body.append(view.root); view.reveal();
window.openFixtureTitle = () => view.openTarget({item:'contrast'});
</script>`;
const film={id:'contrast',type:'Movie',name:'合成高亮剧照',original:'A bright and airy film',year:2026,backdrop:'/white.svg',
  overview:'窗外是很明亮的雪原，窗框旁是一整圈被晨光照亮的墙壁。这个较长的合成简介足够延伸到手机屏幕右侧。'.repeat(3),
  people:['合成主演甲','合成主演乙','合成主演丙','合成主演丁','合成主演戊','合成主演己']};
const browser=await launchChromium();
try{
  const page=await browser.newPage({viewport:{width:390,height:844},reducedMotion:'reduce'});
  const errors=[]; page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{
    const u=new URL(route.request().url());
    if(u.origin!==origin)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/white.svg')return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="390" height="844"><rect width="100%" height="100%" fill="white"/></svg>'});
    if(u.pathname==='/api/cinema')return route.fulfill({json:{connected:true,continue:[],shelves:[]}});
    if(u.pathname==='/api/cinema/item/contrast')return route.fulfill({json:film});
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
    if(u.pathname.startsWith('/static/')){
      const f=path.resolve(root,u.pathname.slice(8));
      if(f.startsWith(root)&&fs.existsSync(f)&&/\.(js|css)$/.test(f))return route.fulfill({contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(origin);
  await page.waitForFunction(()=>typeof window.openFixtureTitle==='function');
  await page.evaluate(()=>window.openFixtureTitle());
  await page.getByRole('heading',{name:film.name}).waitFor();
  await page.waitForFunction(()=>{const pic=document.querySelector('.sp-cin-bgimg.is-on');return pic?.naturalWidth && getComputedStyle(pic).opacity==='1';});
  for(const width of [390,720,900]){
    await page.setViewportSize({width,height:844});
    const points=await page.evaluate(()=>['.sp-cin-ov','.sp-cin-people','.sp-cin-orig'].map(selector=>{
      const el=document.querySelector(selector), box=el.getBoundingClientRect();
      return {selector,color:getComputedStyle(el).color,xy:[.15,.5,.85].map(r=>[Math.floor(box.x+box.width*r),Math.floor(box.y+box.height/2)])};
    }));
    const back=await page.screenshot({style:'.sp-cin-hero.is-detail > *{visibility:hidden !important}'});
    const measured=await page.evaluate(async ({png,points})=>{
      const img=new Image(); img.src='data:image/png;base64,'+png; await img.decode();
      const canvas=document.createElement('canvas'); canvas.width=img.width; canvas.height=img.height;
      const ctx=canvas.getContext('2d');ctx.drawImage(img,0,0);
      const l=color=>color.slice(0,3).map(n=>n/255).map(n=>n<=.04045?n/12.92:((n+.055)/1.055)**2.4).reduce((s,n,i)=>s+n*[.2126,.7152,.0722][i],0);
      const art=ctx.getImageData(Math.floor(img.width*.68),38,1,1).data[0];
      return {art,text:points.map(({selector,color,xy})=>{
        const [r,g,b,a=1]=color.match(/[\d.]+/g).map(Number);
        const min=Math.min(...xy.map(([x,y])=>{const bg=Array.from(ctx.getImageData(x,y,1,1).data);const fg=[r,g,b].map((n,i)=>n*a+bg[i]*(1-a));const fgLight=l(fg), bgLight=l(bg);return(Math.max(fgLight,bgLight)+.05)/(Math.min(fgLight,bgLight)+.05);}));
        return {selector,min:Number(min.toFixed(2))};
      })};
    },{png:back.toString('base64'),points});
    console.log(width,measured);
    assert.ok(measured.text.every(x=>x.min>=4.5),'detail copy should have readable contrast even over a white backdrop');
    assert.ok(measured.art>=90,'the visible upper strip still shows the artwork, not a solid page');
  }
  assert.deepEqual(errors,[]);
} finally {await browser.close();}
