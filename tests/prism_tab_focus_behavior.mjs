import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
import { launchChromium } from './_playwright_helper.mjs';

const localFocusKind = process.argv.includes('--questions') ? 'questions'
  : process.argv.includes('--evolution') ? 'evolution' : null;
const draftDuringRequest=process.argv.includes('--same-pane');
const baseline=process.argv.includes('--baseline');
const live=process.argv.includes('--live');
const site=live?'https://hakoniwa.example.com':'http://127.0.0.1:40733';
const root=new URL('../hakoniwa/static/',import.meta.url);
const observatory=process.env.OBSERVATORY_ENTRY;
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<div class="hk-space-root" id="host"></div><div id="toast-host" popover="manual"></div>
<script type="module">
const opt={onAskNijika: text=>{window.fakeQuestion=text;}};
${observatory
  ? `import {createObservatoryView} from ${JSON.stringify(observatory)};
     document.querySelector('#host').append(createObservatoryView({snapshot:{},initialBoard:'projects',...opt}).root);`
  : `import {createPrismStudioSection} from '/static/space/prism-studio.js';
     document.querySelector('#host').append(createPrismStudioSection(opt).root);`}
</script>`;
const browser=process.env.PRISM_WEBKIT
  ? await createRequire(import.meta.url)('playwright-core').webkit.launch()
  : await launchChromium();
try {
 for(const width of [390,1280]) {
  const page=await browser.newPage({viewport:{width,height:820}});
  const calls=[],errors=[];
  page.on('pageerror',err=>errors.push(err.message));
  let finish;
  const delayed=new Promise(resolve=>{finish=resolve;});
  await page.route('**/*', async route=>{
   const req=route.request(), url=new URL(req.url());
   if(url.origin!==site)return route.abort();
   if(url.pathname==='/synthetic-prism')return route.fulfill({contentType:'text/html',body:html});
   if(url.pathname==='/api/prism/explain'&&req.method()==='POST'){
    calls.push(req.postDataJSON());
    await delayed;
    return route.fulfill({json:{core_angle_body:'只在第一个页签出现的虚构结果'}});
   }
   if(localFocusKind && url.pathname==='/api/prism/'+localFocusKind && req.method()==='POST'){
    calls.push(req.postDataJSON());
    if(calls.length===1) await delayed;
    const title='合成结果'+calls.length;
    return route.fulfill({json:localFocusKind==='questions'
      ? {worth_surfacing:true,questions:[{question:title,grounded_evidence:['合成证据']}]}
      : {worth_surfacing:true,summary:title,timeline:[{summary:'合成节点'}]}});
   }
   if(url.pathname.startsWith('/api/'))return route.abort();
   if(req.method()==='GET'&&url.pathname.startsWith('/static/')){
    if(live)return route.continue();
    const f=new URL(url.pathname.slice(8),root);
    if(f.href.startsWith(root.href)&&fs.existsSync(f)&&fs.statSync(f).isFile())
      return route.fulfill({contentType:url.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
   }
   return route.abort();
  });
  await page.goto(site+'/synthetic-prism');
  if(localFocusKind){
   await page.getByRole('tab',{name:localFocusKind==='questions'?'值得问的新问题':'思想演进',exact:true}).click();
   const box=page.getByRole('tabpanel'), edit=box.getByRole('textbox').first();
   const go=box.locator('.sp-prism-primary');
   await edit.fill('合成旧主题');
   const request=page.waitForRequest(r=>r.url().endsWith('/api/prism/'+localFocusKind));
   await go.focus();
   await page.keyboard.press('Enter');
   await request;
   assert.ok(await go.evaluate(e=>e===document.activeElement), 'sending preserves the original button');
   await page.keyboard.press('Enter');
   await edit.fill('甲乙丙');
   await edit.focus();
   await edit.evaluate(e=>{window.probeInput=e; e.setSelectionRange(1,2);});
   finish();
   await box.getByText('合成结果1',{exact:true}).first().waitFor();
   assert.deepEqual(await edit.evaluate(e=>[e===window.probeInput,e===document.activeElement,e.selectionStart,e.selectionEnd]),[true,true,1,2]);
   assert.equal(calls.length,1);
   await go.click();
   await box.getByText('合成结果2',{exact:true}).first().waitFor();
   assert.deepEqual(calls.map(r=>r.topic||r.focus),['合成旧主题','甲乙丙']);
   assert.deepEqual(errors,[]);
   console.log(width,localFocusKind,'reply and repeat submission preserve the active draft');
   await page.close();
   continue;
  }
  const explain=page.getByRole('tab',{name:'给我讲透',exact:true});
  const questions=page.getByRole('tab',{name:'值得问的新问题',exact:true});
  const draft=page.getByPlaceholder(/输入单一科研/);
  await page.locator('.sp-prism-card textarea').fill('虚构纸鸢的机械结构');
  const request=page.waitForRequest(r=>r.url().endsWith('/api/prism/explain'));
  await page.getByRole('button',{name:'给我讲透',exact:true}).click();
  await request;
  if(draftDuringRequest) {
   const edit=page.getByPlaceholder(/粘贴任何/);
   await edit.fill('虚构纸鸢的新草稿');
   await edit.evaluate(el=>{
     el.setSelectionRange(3,5); window.probeInput=el;
   });
   // If the user presses the trigger twice while it is pending, keep just one request.
   await page.getByRole('button',{name:/透视拆解中/}).evaluate(node=>node.click());
   const response=page.waitForResponse(r=>r.url().endsWith('/api/prism/explain'));
   finish();
   await response;
   await page.getByText('只在第一个页签出现的虚构结果',{exact:true}).waitFor();
   assert.deepEqual(await edit.evaluate(el=>[el===window.probeInput,el===document.activeElement,el.selectionStart,el.selectionEnd,el.value]),
     [true,true,3,5,'虚构纸鸢的新草稿'], 'show earlier result without touching text selection in the current draft');
   assert.equal(await page.getByText('这次透视：虚构纸鸢的机械结构',{exact:true}).count(),1);
   await page.getByRole('button',{name:'带去问小夏',exact:true}).click();
   assert.match(await page.evaluate(()=>window.fakeQuestion),/虚构纸鸢的机械结构/);
   assert.doesNotMatch(await page.evaluate(()=>window.fakeQuestion),/新草稿/);
   assert.deepEqual(calls,[{topic:'虚构纸鸢的机械结构',question:'',mode:'auto'}]);
   assert.deepEqual(errors,[]);
   console.log(width,'same-pane reply does not replace or blur the draft');
   await page.close();
   continue;
  }
  if(baseline)await questions.press('Enter');
  else {
   await explain.focus();
   await page.keyboard.press(process.env.PRISM_WEBKIT ? 'Alt+Tab' : 'Tab');
   assert.equal(await questions.evaluate(e=>e===document.activeElement),true);
   await page.keyboard.press('Enter');
   assert.equal(await questions.getAttribute('aria-selected'),'true');
   assert.equal(await questions.evaluate(e=>e===document.activeElement),true);
  }
  await draft.fill('一个正在输入的草稿');
  await draft.evaluate(el=>{
   el.setSelectionRange(5,5);
   window.probeInput=el;
  });
  const response=page.waitForResponse(r=>r.url().endsWith('/api/prism/explain'));
  finish();
  await response;
  if(baseline) {
   await page.waitForFunction(()=>!window.probeInput.isConnected);
   assert.equal(await draft.evaluate(e=>e===document.activeElement),false);
   console.log(width,'late response removes active input and loses focus');
  } else {
   await page.waitForTimeout(80);
   assert.deepEqual(await draft.evaluate(el=>[el===window.probeInput,el===document.activeElement,el.selectionStart,el.value]),[true,true,5,'一个正在输入的草稿']);
   assert.equal(await page.getByRole('tabpanel',{name:'值得问的新问题'}).count(),1);
   await questions.focus();
   await page.keyboard.press(process.env.PRISM_WEBKIT ? 'Alt+Shift+Tab' : 'Shift+Tab');
   await page.keyboard.press('Enter');
   await page.getByText('只在第一个页签出现的虚构结果',{exact:true}).waitFor();
   assert.equal(await explain.evaluate(e=>e===document.activeElement),true);
   console.log(width,'late response kept the active input, and keyboard switching retains focus on the chosen tab');
  }
  assert.deepEqual(calls,[{topic:'虚构纸鸢的机械结构',question:'',mode:'auto'}]);
  assert.deepEqual(errors,[]);
  await page.close();
 }
} finally {await browser.close();}
