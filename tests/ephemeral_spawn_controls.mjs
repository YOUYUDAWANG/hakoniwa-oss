import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
const live=process.argv.includes('--live');
const base='https://hakoniwa.example.com';
const asset='/static/lab/ephemeral/';
const known=new Set(['index.html','ephemeral.css','ephemeral.js','templates.js']);
const browser=await launchChromium();
try{
 for(const width of [320,390,1280]){
  const page=await browser.newPage({viewport:{width,height:850},hasTouch:width<500});
  page.setDefaultTimeout(4500);
  const errors=[], apis=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname.startsWith('/api/')){
    apis.push([req.method(),u.pathname]);
    if(u.pathname==='/api/sanctuary/ephemeral'&&req.method()==='GET')return route.fulfill({status:401,json:{}});
    return route.abort();
   }
   const name=u.pathname.startsWith(asset)?u.pathname.slice(asset.length):'';
   if(req.method()!=='GET'||!known.has(name))return route.abort();
   if(live)return route.continue();
   const contentType=name.endsWith('.js')?'text/javascript':name.endsWith('.css')?'text/css':'text/html';
   return route.fulfill({contentType,body:await readFile(new URL('../hakoniwa/static/lab/ephemeral/'+name,import.meta.url))});
  });
  await page.goto(base+asset+'index.html');
  await page.locator('#stage-head').waitFor();
  await page.locator('#spawn-open').click();
  const radios=page.getByRole('radiogroup',{name:'器物形态'}).getByRole('radio');
  const activeRadio=()=>radios.evaluateAll(items=>items.flatMap((e,i)=>e.tabIndex===0?[i]:[]));
  const selected=()=>radios.evaluateAll(items=>items.flatMap((e,i)=>e.getAttribute('aria-checked')==='true'?[i]:[]));
  assert.ok(await radios.count()>1);
  assert.deepEqual(await activeRadio(),[0],'one Tab stop for the instrument choices');
  await radios.first().focus();
  await page.keyboard.press('ArrowRight');
  assert.deepEqual(await selected(),[1]);
  assert.deepEqual(await activeRadio(),[1]);
  assert.ok(await radios.nth(1).evaluate(e=>e===document.activeElement));
  await page.keyboard.press('ArrowLeft');
  assert.deepEqual(await selected(),[0]);
  const field=page.locator('#spawn-name');
  await field.fill('保留这个合成草稿');
  await radios.first().press('Space');
  assert.equal(await field.inputValue(),'保留这个合成草稿','activating the same selected type must not reset the draft');
  assert.ok(await radios.first().evaluate(e=>e===document.activeElement));
  const presets=page.locator('#spawn-presets').getByRole('button');
  assert.ok(await presets.count()>1);
  await presets.nth(1).press('Enter');
  assert.equal(await presets.nth(1).getAttribute('aria-pressed'),'true');
  assert.ok(await presets.nth(1).evaluate(e=>e===document.activeElement));
  await field.fill('预设选完之后的新标题');
  await presets.nth(1).press('Enter');
  assert.equal(await field.inputValue(),'预设选完之后的新标题');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  assert.deepEqual(apis,[['GET','/api/sanctuary/ephemeral']]);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('INSTRUMENT_SPAWN_CONTROLS',width);
 }
}finally{await browser.close();}
