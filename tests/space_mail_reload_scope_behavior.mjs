import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30743';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createMailView} from '/static/space/mail-view.js';
import {createSpaceTalkController} from '/static/space/space-stay.js';
import {createOmniConverse} from '/static/space/omni-converse.js';
import {createConversationDraft} from '/static/space/conversation-draft.js';
import {resolveSceneContext} from '/static/space/stage-bus.js';
const draft=createConversationDraft({upload:'chat'});
const omni=createOmniConverse({draft,getSceneContext:()=>resolveSceneContext({activePosture:'mail',postures:[],views:{mail:view}})});
window.draft=draft;window.omni=omni;
const talk=createSpaceTalkController({getPosture:()=> 'mail',getHash:()=>location.hash,applySummon:()=>{},
  askWithContext(ctx){window.linked=ctx;window.lastAction=omni.askWithContext(ctx);}});
const view=createMailView({onAskNijika:talk.ask});
window.mail=view;
document.body.append(omni.root);
omni.input.id='mail-handoff-draft';
document.body.append(view.root);
view.reveal();
</script>`;
const email = 'b@fixture.invalid';
const accounts = [{email:'a@fixture.invalid',badge_label:'合成甲邮箱'},{email,badge_label:'合成乙邮箱'}];
const thread = (thread_key,subject,acct) => ({thread_key,subject,account:acct,date:'2026-12-05T00:00:00Z',unread:true});
const deferred = () => {
  let start, finish;
  const started = new Promise(resolve=>{start=resolve;});
  const pending = new Promise(resolve=>{finish=resolve;});
  return {start,finish,started,pending};
};
const delayB=deferred(), delayDetail=deferred();
const letters={
  b:{body:'候选一 10:00。'+'合成备注。'.repeat(57)+'更正：只保留候选二 16:00。'},
  short:{body:'已改为 16:00。'}, preview:{snippet:'已有摘要。'}, cut:{body:'上游已裁切。',truncated:true}, missing:{},
};
const browser=await launchChromium();
try {
  const page=await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const posts=[];
  let fail=false, readActions=0;
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/api/mailbox/threads'){
      const account=u.searchParams.get('account');
      if(fail)return route.fulfill({status:422,json:{detail:'合成收信失败'}});
      if(account===email){delayB.start();await delayB.pending;}
      return route.fulfill({json:{account,accounts,view:account===email?'account':'aggregate',
        threads:account===email?Object.keys(letters).map(k=>thread(k,k==='b'?'乙邮箱原信':k,email)):[thread('a','甲邮箱原信',accounts[0].email)]}});
    }
    const key=u.pathname.split('/').pop();
    if(u.pathname.startsWith('/api/mailbox/threads/') && Object.hasOwn(letters,key)){
      return route.fulfill({json:{thread:{...thread(key,'乙邮箱原信',email),can_reply:true},messages:[
        {id:'reply-'+key,account:email,direction:'inbound',from:'abc@fixture.invalid',date:'2026-12-05T00:00:00Z',...letters[key]},
      ]}});
    }
    if(u.pathname==='/api/mailbox/threads/a'){
      delayDetail.start();await delayDetail.pending;
      return route.fulfill({json:{thread:thread('a','迟到的甲邮箱正文',accounts[0].email),messages:[]}});
    }
    if(u.pathname==='/api/chat/files')return route.fulfill({json:{file:{id:809,name:'fixture.txt'}}});
    if(u.pathname==='/api/chat/bubble'){
      posts.push(route.request().postDataJSON());
      return route.fulfill({status:503,json:{detail:'合成拦截'}});
    }
    if(u.pathname.startsWith('/api/')){
      if(route.request().method()!=='GET')readActions++;
      return route.fulfill({json:{}});
    }
    if(u.pathname.startsWith('/static/')&&u.pathname.endsWith('.js')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const row=page.locator('.sp-mail-row[data-thread-key="a"]');
  await row.waitFor();
  const original=await row.elementHandle();
  fail=true;
  await page.locator('.sp-mail-rail').getByRole('button',{name:'刷新收信',exact:true}).click();
  await page.getByRole('alert').filter({hasText:'合成收信失败'}).waitFor();
  assert.ok(await row.count(),'same-view failure must not erase mail already on screen');
  assert.ok(await row.evaluate((node,old)=>node===old,original),'same-view failure should preserve the same DOM rows');
  fail=false;
  await page.getByRole('button',{name:'重试',exact:true}).click();
  await page.getByRole('alert').filter({hasText:'合成收信失败'}).waitFor({state:'hidden'});
  await row.click();
  await delayDetail.started;
  await page.getByRole('button',{name:'合成乙邮箱',exact:true}).click();
  await delayB.started;
  assert.equal(await row.count(),0,'while the new account loads, rows from the old account cannot still be interacted with');
  const old=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/mailbox/threads/a');
  delayDetail.finish();
  await old;
  await page.waitForTimeout(150);
  assert.equal(await page.getByText('迟到的甲邮箱正文',{exact:true}).count(),0,'late mail must not enter the new account reader');
  assert.equal(readActions,0,'no stale read-marking side effect after switching account');
  delayB.finish();
  await page.getByText('乙邮箱原信',{exact:true}).waitFor();
  for (const key of Object.keys(letters)){
    const loaded=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/mailbox/threads/'+key);
    await page.locator(`.sp-mail-row[data-thread-key="${key}"]`).click();
    await loaded;
    await page.getByRole('button',{name:'让小夏拟一句',exact:true}).click();
    const draft=await page.locator('#mail-handoff-draft').inputValue();
    assert.equal(await page.evaluate(()=>window.linked.scope.object),'mail:reply-'+key);
    if(key==='b'){
      assert.match(draft,/候选一 10:00/);
      assert.doesNotMatch(draft,/候选二 16:00/);
    }
    if(key==='short')assert.ok(draft.endsWith('：\n已改为 16:00。'));
    else if(key==='missing')assert.match(draft,/没有正文.*核对原信/);
    else assert.match(draft,/仅.*节选.*核对原信/);
  }
  assert.equal(readActions,0,'opening a draft never sends or changes the message');
  // 两封同名信，第一封已改稿。第二封的拟稿和日历快捷动作都不能接管旧稿或附件。
  await page.setViewportSize({width:390,height:844});
  const box=page.locator('#mail-handoff-draft');
  await box.fill('只聊第一封');
  await page.locator('footer input[type=file]').setInputFiles({name:'fixture.txt',mimeType:'text/plain',buffer:Buffer.from('test')});
  await page.waitForFunction(()=>window.draft.state.files[0]?.id===809);
  await page.locator('.sp-mail-row[data-thread-key="short"]').click();
  await page.waitForFunction(()=>window.mail.getTalkContext().scope.object==='mail:reply-short');
  await page.getByRole('button',{name:'让小夏拟一句',exact:true}).click();
  assert.equal(await box.inputValue(),'只聊第一封');
  async function schedule(){
    await page.getByRole('button',{name:'更多操作',exact:true}).click();
    await page.getByRole('menuitem',{name:'加入日历',exact:true}).click();
    await page.evaluate(()=>window.lastAction);
  }
  await schedule();
  assert.equal(posts.length,0);
  assert.equal(await box.inputValue(),'只聊第一封');
  const sending=page.waitForRequest('**/api/chat/bubble');
  await box.press('Enter');
  const own=(await sending).postDataJSON();
  assert.equal(own.scope.object,'mail:reply-missing');
  assert.equal(own.focus.id,'reply-missing');
  assert.deepEqual(own.file_ids,[809]);
  assert.equal(own.text,'只聊第一封');
  await page.waitForFunction(()=>!window.draft.state.busy);
  assert.equal(await box.inputValue(),'只聊第一封');
  assert.equal(await page.evaluate(()=>window.draft.state.scope?.object),'mail:reply-missing');
  await box.fill('');
  await schedule();
  assert.equal(posts.length,1,'file-only draft cannot be sent with a calendar action');
  await page.getByRole('button',{name:'不发 fixture.txt',exact:true}).click();
  await schedule();
  assert.equal(posts.length,2);
  assert.equal(posts[1].scope.object,'mail:reply-short');
  assert.deepEqual(posts[1].file_ids,[]);
  // 反向：空稿从第二封切回第一封，直接手写（没点拟稿），不能沿用旧页面的引用。
  await box.press('Escape');
  await box.fill('');
  await page.evaluate(()=>window.omni.setSceneContext());
  await page.locator('.sp-mail-row[data-thread-key="missing"]').click();
  await page.waitForFunction(()=>window.mail.getTalkContext().scope.object==='mail:reply-missing');
  await page.getByRole('button',{name:'让小夏拟一句',exact:true}).waitFor();
  await box.fill('重新手写');
  const manual=page.waitForRequest('**/api/chat/bubble');
  await box.press('Enter');
  assert.equal((await manual).postDataJSON().scope.object,'mail:reply-missing');
  assert.deepEqual(errors,[]);
  console.log('space_mail_reload_scope_behavior OK');
} finally { await browser.close(); }
