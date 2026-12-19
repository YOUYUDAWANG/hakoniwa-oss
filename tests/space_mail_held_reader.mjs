import {readFile} from 'node:fs/promises';
import {createInterface} from 'node:readline';
import {launchChromium} from './_playwright_helper.mjs';
import assert from 'node:assert/strict';
const lines = createInterface({input: process.stdin})[Symbol.asyncIterator]();
const read = async () => JSON.parse((await lines.next()).value);
let snap = await read();
const base = 'http://127.0.0.1:30164';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div><div id="root"></div>
<script type="module">
import {createMailView} from '/static/space/mail-view.js';
import {createDecideCenter} from '/static/space/decide-sheet.js';
import {refreshLiveViews} from '/static/space/stage-bus.js';
const mail = window.mail = createMailView();
const decide = window.decide = createDecideCenter();
window.recheck = async (activePosture, detail) => {
  await refreshLiveViews({activePosture,detail,views:{mail},decide});
};
document.getElementById("root").append(mail.root,decide.pill);
mail.reveal();
await decide.refresh();
window.ready=true;
</script>`;
const browser = await launchChromium();
try {
  const open = async (width, writer=false) => {
    const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
    page.setDefaultTimeout(9000);
    await page.clock.setFixedTime(new Date()); // 保持在收信节流窗口内，避免执行速度左右用例。
    const queries=[];
    let delay,release;
    const seen = new Promise(r=>delay=r);
    const gate = new Promise(r=>release=r);
    const errors=[];
    let details=0;
    page.on('pageerror',err=>console.error(err.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url()),p=u.pathname;
      if(u.origin!==base) return route.abort();
      if(p==='/') return route.fulfill({contentType:'text/html',body:html});
      if(req.method()!=='GET'){
        if(!writer||p!=='/api/mail/info/done'){errors.push(p);return route.abort()}
        console.log(JSON.stringify({body:req.postDataJSON()}));
        snap=await read();
        return route.fulfill({json:snap.result});
      }
      if(p==='/api/mailbox/threads'){
        queries.push(Object.fromEntries(u.searchParams));
        const ref = req.headers()['x-hakoniwa-held-action'];
        if(!writer && snap.result && ref){
          assert.equal(u.searchParams.get('account'),'all');
          assert.deepEqual([...u.searchParams.keys()].sort(),['account','limit','tab']);
          console.log(JSON.stringify({query:queries.at(-1),ref}));
          const listing=await read();
          delay();
          await gate;
          return route.fulfill({json:listing});
        }
        return route.fulfill({json:snap.listing});
      }
      if(p==='/api/space/decide') return route.fulfill({json:snap.board});
      if(p.startsWith('/api/mailbox/threads/')){
        details++;
        return route.fulfill({json:snap.latest||snap.detail});
      }
      if(p.startsWith('/api/')) return route.fulfill({json:{}});
      if(!p.startsWith('/static/'))return route.abort();
      try {await route.fulfill({contentType:'text/javascript',body:await readFile('hakoniwa'+p)})} catch {await route.abort()}
    });
    await page.goto(base);
    await page.waitForFunction(()=>window.ready);
    await page.locator('.sp-mail-row[data-msg-id="first"]').first().click();
    await page.locator('.sp-mail-state-bar.is-action').waitFor();
    assert.equal(await page.locator('.sp-mail-summary-due').count(),1);
    if(!writer){
      await page.locator('.sp-mail-qr-collapsed').click();
      await page.locator('.sp-mail-qr-input').fill('还没有发的快回');
      await page.evaluate(()=>{window.held=document.querySelector('.sp-mail-qr-input')});
    }
    return {page,queries,errors,seen,release,get details(){return details}};
  };
  const a=await open(390,true);
  const live=await open(1200), away=await open(390), late=await open(1024);
  const response=a.page.waitForResponse(r=>r.url().endsWith('/info/done'));
  await a.page.getByRole('button',{name:'标为已处理',exact:true}).click();
  await response;
  const out=[];
  for(const view of [live,away,late]){
    const {page,queries,errors}=view;
    const before=queries.length;
    await page.evaluate(([active,event])=>window.recheck(active,event),[view===away?'desk':'mail',snap.event]);
    await page.waitForFunction(()=>decide.queue().some(e=>e.kind==='mail'&&e.data.id==='later'));
    if(view===away) await page.evaluate(()=>mail.reveal());
    await Promise.race([view.seen,new Promise((_,reject)=>setTimeout(()=>reject(Error('no local list refresh')),9000).unref())]);
    if(view===late){
      await page.locator('.sp-mail-row[data-msg-id="first"]').first().click();
      await page.locator('.sp-mail-state-bar.is-action',{hasText:'确认封面'}).waitFor();
    }
    view.release();
    await page.locator('.sp-mail-row[data-msg-id="later"]').first().waitFor();
    await page.locator('.sp-decide-pill').click();
    await page.locator('.sp-decide-dialog [data-obj="mail"]').waitFor();
    const board=await page.locator('.sp-decide-dialog [data-obj="mail"] .say-title').allInnerTexts();
    await page.keyboard.press('Escape');
    const state=await page.evaluate(()=>({
      text:document.querySelector('.sp-mail-state-bar.is-action span')?.textContent,
      summary:document.querySelector('.sp-mail-summary-text')?.textContent,
      old:document.querySelectorAll('.sp-mail-state-bar.is-action').length,
      due:document.querySelectorAll('.sp-mail-summary-due').length,
      same:window.held===document.querySelector('.sp-mail-qr-input'),
      draft:document.querySelector('.sp-mail-qr-input')?.value==='还没有发的快回',
      listing:document.querySelector('.sp-mail-row')?.dataset.msgId,
    }));
    assert.equal(view.details,view===late?2:1);
    assert.deepEqual(errors,[]);
    out.push({...state,board,queries:queries.slice(before)});
  }
  console.log(JSON.stringify(out));
} finally {await browser.close();process.stdin.destroy()}
