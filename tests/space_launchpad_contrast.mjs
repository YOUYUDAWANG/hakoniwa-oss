import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
const pathname=process.env.STYLE_FILE||'/static/space/space-launchpad.css';
const css=process.argv.includes('--live')
  ? await fetch('https://hakoniwa.example.com'+pathname).then(r=>{assert.ok(r.ok);return r.text();})
  : await readFile('hakoniwa'+pathname,'utf8');
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
 const page=await browser.newPage({viewport:{width,height:780},reducedMotion:'reduce'});
 await page.setContent(`<style>html,body{margin:0}body{background:#fff}${css}</style><div class="hk-space-root"><div class="sp-launchpad is-open"><div class="sp-launch-inner"><input placeholder="找一页" class="sp-launch-search"><h3 class="sp-launch-head">看与做</h3><p class="sp-launch-empty">没有这一页</p><button class="sp-launch-tile"><span class="sp-launch-name">看图</span></button></div></div></div>`);
 const probe=()=>page.evaluate(()=>{
  const parse=s=>(s.match(/[\d.]+/g)||[]).map(Number);
  const blend=([r,g,b,a=1],bg)=>[r,g,b].map((v,i)=>v*a+bg[i]*(1-a));
  const l=rgb=>rgb.map(v=>v/255).map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4).reduce((v,x,i)=>v+x*[.2126,.7152,.0722][i],0);
  const cr=(a,b)=>{const ls=[l(a),l(b)].sort((x,y)=>y-x);return +((ls[0]+.05)/(ls[1]+.05)).toFixed(2);};
  const scan=(sel,pseudo,layer)=>{const el=document.querySelector(sel);const style=getComputedStyle(el,pseudo);
    const bg=layer?blend(parse(getComputedStyle(el).backgroundColor),veil):veil;
    return cr(blend(parse(style.color),bg),bg);};
  const veil=blend(parse(getComputedStyle(document.querySelector('.sp-launchpad')).backgroundColor),parse(getComputedStyle(document.body).backgroundColor));
  return {head:scan('.sp-launch-head'),empty:scan('.sp-launch-empty'),placeholder:scan('.sp-launch-search','::placeholder',true),label:scan('.sp-launch-name')};
 });
 await page.keyboard.press('Tab');
 assert.equal(await page.locator('.sp-launch-search').evaluate(el=>el.matches(':focus-visible')),true);
 for(const theme of ['dark','light']){
  await page.locator('.hk-space-root').evaluate((el,theme)=>el.dataset.appearance=theme,theme);
  for(const bg of ['#ffffff','#000000']){
   await page.locator('body').evaluate((el,bg)=>el.style.background=bg,bg);
   const values=await probe();
   console.log('LAUNCHPAD_TEXT_CONTRAST',width,theme,bg,JSON.stringify(values));
   for(const value of Object.values(values))assert.ok(value>=4.5,JSON.stringify(values));
   if(process.env.DOT_CONTRAST_SHOTS)await page.screenshot({path:`${process.env.DOT_CONTRAST_SHOTS}/${width}-${theme}-${bg.slice(1)}.png`});
  }
 }
 await page.close();
 }
}finally{await browser.close();}
