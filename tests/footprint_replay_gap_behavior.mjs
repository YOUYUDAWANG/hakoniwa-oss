import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const root=new URL('../hakoniwa/static/',import.meta.url);
const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:30805';
const sandboxPath='/__dot_synthetic_footprint_test__';
const entry=process.env.REVIEW_ENTRY||'';
assert(!entry||/^\/static\/dist\/c\/review-view-[A-Z0-9]+\.js$/.test(entry));
const x=[10,10.001,10.008,10.009], t=1796500000;
const pt=(i)=>[20,x[i],t+[0,100,300,400][i],5];
const makeRange=(i,j,extra={})=>({points:[pt(i),pt(j)],mode:'walking',...extra});
const dayData={
  has_gps:true,distance_display:'1 km', bounds:{center_lat:20,center_lon:10.004, min_lat:19.99,max_lat:20.01,min_lon:10,max_lon:10.01},
  segments:[makeRange(0,1),makeRange(1,2,{is_gap:true,inferred:true,mode:'transit'}),makeRange(2,3)],
  replay_points:x.map((lon,i)=>({lon,lat:20,t:pt(i)[2],time:'09:0'+i,mode:'walking',speed_kmh:5})),
};
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-review.css"><style>.sp-fp-map-stage{width:90vw;height:350px}</style>
<script type="module">
let draws=0;
const nativeArc=CanvasRenderingContext2D.prototype.arc;
CanvasRenderingContext2D.prototype.arc=function(...args){
  if(args[2]===6.2)draws++;
  return nativeArc.apply(this,args);
};
window.markerDraws=()=>draws;
${entry? `
const { createReviewView }=await import(${JSON.stringify(entry)});
const view=createReviewView({initialDate:'2026-12-06',initialTab:'map'});
document.body.append(view.root);
view.reveal();
`: `
const { createFootprintMap }=await import('/static/space/footprint-map.js');
const map=createFootprintMap({dayData:${JSON.stringify(dayData)}});
document.body.append(map.root);
`}</script>`;
const browser=await launchChromium();
try {
  for(const width of [320,360,390,568,1440]){
    const page=await browser.newPage({viewport:{width,height:844},reducedMotion:'reduce'});
    const errors=[], writes=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/*',async route=>{
      const request=route.request(),u=new URL(request.url());
      // The shared app imports the music session bootstrap even without a player.
      // It is not part of map input; handle it inside this test, never on the network.
      if(entry&&u.origin===origin&&request.method()==='POST'&&u.pathname.startsWith('/api/music/sessions/')){
        return route.fulfill({json:{ok:true}});
      }
      if(request.method()!=='GET'){writes.push(request.method()+' '+u.pathname);return route.abort();}
      if(u.origin!==origin)return route.abort();
      if(u.pathname==='/api/space/review/footprints'&&request.method()==='GET'){
        return route.fulfill({json:{date:'2026-12-06',today:'2026-12-06',selected_day:dayData}});
      }
      if(u.pathname===sandboxPath)return route.fulfill({contentType:'text/html',body:html});
      if(live&&u.pathname.startsWith('/static/'))return route.continue();
      if(u.pathname==='/static/space/space-review.css')return route.fulfill({contentType:'text/css',body:readFileSync(new URL('space/space-review.css',root))});
      if(u.pathname.startsWith('/static/')&&u.pathname.endsWith('.js')){
        const f=new URL(u.pathname.slice('/static/'.length),root);
        if(f.href.startsWith(root.href)&&existsSync(f))return route.fulfill({body:readFileSync(f),contentType:'text/javascript'});
      }
      return route.fulfill({status:404});
    });
    await page.goto(origin+sandboxPath);
    const slider=page.getByRole('slider',{name:/回放当日轨迹/});
    await slider.waitFor();
    const cancellation=await page.locator('.sp-fp-map-stage canvas[tabindex]').evaluate(canvas=>{
      canvas.focus();
      const key=(value,extras={})=>!canvas.dispatchEvent(new KeyboardEvent('keydown',{
        key:value,bubbles:true,cancelable:true,...extras,
      }));
      const wheel=(extras={})=>!canvas.dispatchEvent(new WheelEvent('wheel',{
        deltaY:-80,clientX:100,clientY:100,bubbles:true,cancelable:true,...extras,
      }));
      return {
        browserZoomIn:key('+',{metaKey:true,shiftKey:true}),
        browserZoomOut:key('-',{ctrlKey:true}),
        browserZoomReset:key('0',{metaKey:true}),
        browserHistory:key('ArrowLeft',{altKey:true}),
        composing:key('=',{isComposing:true}),
        browserPinch:wheel({ctrlKey:true}),
        browserModifiedWheel:wheel({metaKey:true}), browserHorizontalWheel:wheel({deltaX:100}),
        mapPlus:key('+',{shiftKey:true}), mapPan:key('ArrowRight'), mapWheel:wheel(),
      };
    });
    assert.deepEqual(cancellation,{
      browserZoomIn:false,browserZoomOut:false,browserZoomReset:false,browserHistory:false,
      composing:false,browserPinch:false,browserModifiedWheel:false,browserHorizontalWheel:false,
      mapPlus:true,mapPan:true,mapWheel:true,
    },'map shortcuts do not consume the browser zoom, navigation, or IME');
    const read=()=>page.locator('.sp-fp-scrub-time').textContent();
    const seek=position=>slider.evaluate(async(el,value)=>{
      el.value=value;
      el.dispatchEvent(new Event('input',{bubbles:true}));
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      return window.markerDraws();
    },position);
    const fixed=await slider.boundingBox();
    const stable=async()=>{
      const now=await slider.boundingBox();
      assert(fixed.width>=110,'scrubbing remains usable on a narrow touch screen');
      for(const key of ['x','y','width']){
        assert(Math.abs(fixed[key]-now[key])<2,`at ${width}px, the slider's ${key} moved from ${fixed[key]} to ${now[key]}`);
      }
    };
    const before=await seek(200);
    await stable();
    assert(before>0,JSON.stringify({before,errors,read:await read()}));
    assert.match(await read(),/步行/);
    const inGap=await seek(450);
    await stable();
    assert.equal(await read(),'定位中断 · 此时位置未知');
    assert.equal(await slider.getAttribute('aria-valuetext'),'定位中断 · 此时位置未知');
    assert.equal(inGap,before,'No fabricated precise marker during an inferred segment');
    const after=await seek(800);
    await stable();
    assert(after>inGap);
    assert.match(await read(),/步行/);
    assert((await seek(750))>after,'a confirmed endpoint keeps its marker');
    await seek(1000);
    await stable();
    assert.match(await read(),/09:00 – 09:03/);
    await page.getByRole('button',{name:/回放/}).press('Enter');
    assert.equal(await slider.inputValue(),'500');
    assert.equal(await read(),'定位中断 · 此时位置未知','reduced-motion replay uses the same semantics');
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    await page.close();
    console.log('FOOTPRINT_SHORTCUTS_AND_GAPS',live?'live':'local',entry?'review-bundle':'source',width);
  }
} finally { await browser.close(); }
