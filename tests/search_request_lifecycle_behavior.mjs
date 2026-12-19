import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const staticDir = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30721';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import { openCellarSearch } from '/static/space/cellar-dialog.js';
window.askCount = 0;
openCellarSearch({onAskNijika: () => window.askCount++});
</script>`;
const browser = await launchChromium();
try {
  for (const width of [390, 1280]) {
    const page = await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
    page.setDefaultTimeout(4500);
    const queries=[], failed=[], pending=[], pageErrors=[];
    page.on('requestfailed', req=>{const q=new URL(req.url()).searchParams.get('q'); if(q) failed.push(q);});
    page.on('pageerror', err=>pageErrors.push(err.message));
    await page.route('**/*', async route=>{
      const u=new URL(route.request().url());
      if(u.origin!==base) return route.abort();
      if(u.pathname==='/') return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/api/cellar/search'){
        const q=u.searchParams.get('q');
        queries.push(q);
        if(q==='断网合成词' && queries.filter(x=>x===q).length===1) return route.fulfill({status:503,json:{error:'fixture_down'}});
        if(q==='断网合成词') return route.fulfill({json:{items:[{id:'result',kind:'record',title:'合成重试结果'}]}});
        await new Promise(resolve=>pending.push(resolve));
        return route.fulfill({json:{items:[]}}).catch(()=>{});
      }
      if(u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
      if(u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')){
        const file=path.resolve(staticDir,u.pathname.slice('/static/'.length));
        if(file.startsWith(staticDir)&&fs.existsSync(file))return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(file)});
      }
      return route.fulfill({status:404});
    });
    await page.goto(base);
    const box=page.getByRole('combobox',{name:'搜索底册档案'});
    const query = q=>page.waitForRequest(r=>new URL(r.url()).pathname==='/api/cellar/search'&&new URL(r.url()).searchParams.get('q')===q);
    await box.fill('断网合成词');
    const retry=page.getByRole('button',{name:'再试一次',exact:true});
    await retry.waitFor();
    assert.equal(queries.filter(x=>x==='断网合成词').length,1);
    const failedState = {
      expanded: await box.getAttribute('aria-expanded'),
      popup: await page.getByRole('listbox',{name:'搜索结果'}).isVisible(),
    };
    await retry.focus();
    await retry.press('Enter');
    const restoredFocus = await box.evaluate(el => document.activeElement === el);
    assert.deepEqual({ ...failedState, restoredFocus }, {
      expanded:'false', popup:false, restoredFocus:true,
    },'failure status is not an open result list, and keyboard retry restores focus');
    assert.equal(await box.inputValue(),'断网合成词');
    await page.getByRole('option',{name:/合成重试结果/}).waitFor();
    assert.equal(queries.filter(x=>x==='断网合成词').length,2);
    assert.equal(await box.getAttribute('aria-expanded'),'true');
    queries.length=0;
    let started=query('旧合成搜词');
    await box.fill('旧合成搜词'); await started;
    await box.press('Enter'); await box.press('Enter');
    await page.waitForTimeout(380);
    assert.deepEqual(queries,['旧合成搜词'],'Enter must not duplicate a request that is already running');
    await page.getByText('正在搜索底册…',{exact:true}).waitFor();
    started=query('新合成搜词');
    await box.fill('新合成搜词'); await started;
    assert.deepEqual(failed,['旧合成搜词'],'editing a term aborts the old browser request');
    await page.getByRole('button',{name:'关闭弹层',exact:true}).click();
    await page.getByRole('dialog').waitFor({state:'hidden'});
    await page.waitForTimeout(160);
    assert.deepEqual(failed,['旧合成搜词','新合成搜词'],'closing search releases the pending request');
    pending.splice(0).forEach(resolve=>resolve());
    assert.deepEqual(pageErrors,[]);
    assert.equal(await page.evaluate(()=>window.askCount),0);
    console.log('search_request_lifecycle_behavior OK',width);
    await page.close();
  }
} finally {await browser.close();}
