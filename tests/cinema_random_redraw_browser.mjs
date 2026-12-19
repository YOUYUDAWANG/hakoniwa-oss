import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:31866';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/space/space-cinema.css"><style>.sp-cin-posture{height:100vh}</style>
<div id="toast-host" popover="manual"></div><script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
const view=createCinemaView(); document.body.append(view.root); view.reveal();
</script>`;
const item=(id,name)=>({id,type:'Movie',name});
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:830},reducedMotion:'reduce',hasTouch:width<700});
  page.setDefaultTimeout(3800);
  const errors=[], received=[];
  let ready, release, held;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base || route.request().method()!=='GET')return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/api/cinema')return route.fulfill({json:{connected:true,continue:[],shelves:[{id:'fixture',name:'合成片库'}]}});
    if(u.pathname==='/api/cinema/library/fixture/genres')return route.fulfill({json:{genres:['动画','纪录片']}});
    if(u.pathname==='/api/cinema/library/fixture'){
      const sort=u.searchParams.get('sort');
      if(sort==='random'){
        received.push(Object.fromEntries(u.searchParams));
        const i=received.length;
        if(i>=2){ready();await held;}
        if(i===2)return route.fulfill({status:503,json:{error:'mock outage'}});
        return route.fulfill({json:{total:1,items:[item('r'+i,'合成随机第'+i+'批')]}}).catch(err=>{
          if (!route.request().failure()) throw err;
        });
      }
      return route.fulfill({json:{total:1,items:[item('usual','普通排序')]}})
    }
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
    const f=path.resolve(root,u.pathname.slice('/static/'.length));
    if(u.pathname.startsWith('/static/') && f.startsWith(root) && /\.(js|css)$/.test(f) && fs.existsSync(f)){
      return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.getByRole('tab',{name:'合成片库',exact:true}).click();
  const grid=page.locator('.sp-cin-grid');
  await grid.getByText('普通排序',{exact:true}).waitFor();
  if(width<700){
    await page.getByText('筛选与排序',{exact:true}).click();
    await page.getByRole('combobox',{name:'观看状态'}).selectOption('unplayed');
    await page.getByRole('combobox',{name:'类型',exact:true}).selectOption('动画');
    await page.getByRole('combobox',{name:'排序',exact:true}).selectOption('random');
    await page.getByText('筛选与排序',{exact:true}).click();
  }else{
    await page.getByRole('button',{name:'未看',exact:true}).click();
    await page.getByRole('combobox',{name:'按类型筛选'}).selectOption('动画');
    await page.getByRole('button',{name:'随便看',exact:true}).click();
  }
  const first=grid.getByText('合成随机第1批',{exact:true});
  await first.waitFor();
  const old=await first.elementHandle();
  const draw=page.getByRole('button',{name:'换一批影片',exact:true});
  await draw.waitFor();
  for(const attempt of [2,3]){
    const entered=new Promise(resolve=>{ready=resolve;});
    held=new Promise(resolve=>{release=resolve;});
    await draw.focus();
    await page.keyboard.press('Enter');
    await entered;
    await page.keyboard.press('Enter');
    assert.equal(received.length,attempt,'same button must not start a duplicate in-flight redraw');
    assert.equal(await draw.getAttribute('aria-disabled'),'true');
    assert.equal(await old.evaluate(node=>node.isConnected),true,'slow redraw keeps the previous wall mounted');
    assert.deepEqual(received.at(-1),{sort:'random',offset:'0',size:'60',watched:'unplayed',genre:'动画'});
    release();
    if(attempt===2){
      await page.getByText('没换成，已保留这一批。',{exact:true}).waitFor();
      assert.equal(await old.evaluate(node=>node.isConnected),true,'failure cannot erase the wall');
    }else{
      await grid.getByText('合成随机第3批',{exact:true}).waitFor();
      assert.equal(await old.evaluate(node=>node.isConnected),false);
      assert.equal(await draw.evaluate(node=>node===document.activeElement),true);
    }
  }
  if(process.env.CIN_REROLL_SHOTS) await page.screenshot({path:path.join(process.env.CIN_REROLL_SHOTS,`random-${width}.png`)});
  const requestEntered=new Promise(resolve=>{ready=resolve;});
  held=new Promise(resolve=>{release=resolve;});
  await draw.click();
  await requestEntered;
  const discarded=page.waitForEvent('requestfailed',{predicate:req=>req.url().includes('sort=random')});
  if(width<700){
    await page.getByText('筛选与排序',{exact:true}).click();
    await page.getByRole('combobox',{name:'排序',exact:true}).selectOption('name');
  }else{
    await page.getByRole('button',{name:'名字',exact:true}).click();
  }
  await discarded;
  release();
  await grid.getByText('普通排序',{exact:true}).waitFor();
  assert.equal(await draw.count(),0,'switching sort discards the old redraw and its controls');
  assert.deepEqual(errors,[]);
  console.log(width,'mobile/desktop random rerolls keep scope, last good wall and keyboard target');
  await page.close();
 }
}finally{await browser.close();}
