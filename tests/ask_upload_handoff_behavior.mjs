import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30799';
const html=[
  '<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div><main id="host" class="hk-space-root is-chat-summoned"></main>',
  '<script type="module">',
  "import {createAskView} from '/static/space/ask-view.js';",
  "import {createConversationDraft} from '/static/space/conversation-draft.js';",
  "import {createOmniConverse} from '/static/space/omni-converse.js';",
  "import {createBubbleHandoff} from '/static/space/bubble-handoff.js';",
  "const sceneDraft=createConversationDraft({upload:'chat'}), conversationDraft=createConversationDraft({upload:'chat'});",
  "const view=createAskView({draft:conversationDraft}), omni=createOmniConverse({draft:sceneDraft,onOpenPage:()=>handoff.toPage()});",
  "const main=document.querySelector('main');main.append(omni.root,view.root);",
  "const handoff=createBubbleHandoff({omni,sceneDraft,conversationDraft,getPosture:()=>window.switched?'talk':'desk',",
  "switchPosture:()=>{window.switched=true;view.reveal();},summonChat:show=>main.classList.toggle('is-chat-summoned',show),getAsk:()=>view});",
  "window.sceneDraft=sceneDraft;window.handoff=handoff;sceneDraft.update({text:'我的合成草稿'});",
  "window.started=sceneDraft.addFiles([new File(['isolated-only'], '合成附件.txt', {type:'text/plain'})]);",
  '</script>',
].join('');
const browser=await launchChromium();
let release, markRequest;
const uploadGate=new Promise(resolve=>{release=resolve;});
const requested=new Promise(resolve=>{markRequest=resolve;});
const sends=[];
try {
  const page=await browser.newPage({viewport:{width:1100,height:740}});
  await page.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if(u.origin!==base)return r.abort();
    if(u.pathname==='/')return r.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/api/chat/files'){
      markRequest();await uploadGate;return r.fulfill({json:{file:{id:'synthetic-file-1',kind:'file',name:'合成附件.txt',size:13,mime:'text/plain'}}});
    }
    if(u.pathname==='/api/chat/threads')return r.fulfill({json:{pinned:[],threads:[],more:false}});
    if(u.pathname==='/api/chat/models')return r.fulfill({json:{models:['slot/chat'],default:'slot/chat'}});
    if(u.pathname.startsWith('/api/')){
      if(r.request().method()!=='GET')sends.push(u.pathname);
      return r.fulfill({json:{}});
    }
    if(u.pathname.startsWith('/static/')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f)&&/\.(css|js)$/.test(f))return r.fulfill({
        contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f,'utf8'),
      });
    }
    return r.fulfill({status:404});
  });
  await page.goto(base);
  await requested;
  const full=page.getByRole('button',{name:'整页对话'});
  await full.click();
  await page.waitForFunction(()=>window.switched || document.querySelector('#toast-host')?.textContent.includes('附件还在上传'));
  assert.equal(await page.evaluate(()=>Boolean(window.switched)),false,'the real bubble action must stay put during upload');
  assert.equal(await page.evaluate(()=>window.handoff.toPage()),false,'the data handoff also defends against a late upload race');
  assert.equal(await page.evaluate(()=>window.sceneDraft.state.text),'我的合成草稿','do not consume original draft while waiting');
  release();
  await page.evaluate(()=>window.started);
  await full.click();
  await page.waitForFunction(()=>document.querySelector('.ask-input')?.value==='我的合成草稿',{},{timeout:8000});
  await page.getByText('合成附件.txt',{exact:true}).waitFor();
  assert.deepEqual(sends,[]);
  console.log('ask_upload_handoff_behavior OK');
} finally { release?.(); await browser.close(); }
