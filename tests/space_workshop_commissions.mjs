import assert from 'node:assert/strict';
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';

const items = [
  ['decision','音栖切歌复测','等待你的答复'], ['queue','核对遗漏委托','等待接单'],
  ['active','图书阅读位置','已接单'], ['results','看图列表回位','验收通过 · 未发布'],
].map(([group,title,status], index) => ({
  group,title,status,thread_id:'demo-'+index,environment_id:'kettu-studio',project:'箱庭',
  source:'Mac Studio · Kettu',steps:[],goal:'示例数据 · 检查切换前后的位置',chat:123,
  updated:'2026-12-14T01:21:00Z',started:'2026-12-14T01:00:00Z',
  phase:index===3?'done':'develop',session:index===1?'':'session-'+index,
}));
const html = `<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>工坊 · 示例数据</title><link rel=stylesheet href=/space/space-t3.css>
<body style="background:linear-gradient(120deg,#211c21,#514748);font-family:system-ui;min-height:100vh">箱庭 · 工坊交互测试（示例数据）
<script type=module>
import {createCommissions} from '/space/workshop-commissions.js';
const view = createCommissions({ask:ctx=>window.asked=ctx,chat:id=>window.originId=id,desk:opts=>window.sessionTarget=opts,records:x=>window.record=x.name});
document.body.append(view.root);
view.update([{name:'箱庭',milestone:'核对委托回执',nextPreview:'真机验证'},{name:'音栖',milestone:'切歌复测'}],'刚刚更新');
view.show();
</script>`;
let failed = false;
const server = http.createServer(async (req,res) => {
  const path = new URL(req.url,'http://localhost').pathname;
  if (path === '/') return res.end(html);
  if (path === '/api/t3/threads/session-0') return res.end(JSON.stringify({
    meta:{environment_id:'kettu-studio',thread_id:'session-0'},messages:[{role:'assistant',text:'已检查播放进度'}],
  }));
  if (path === '/api/t3/commissions') {
    if (failed) res.statusCode=500;
    return res.end(JSON.stringify(failed ? {error:'offline'} : {items,online:true,sampled_at:new Date()}));
  }
  if (/^\/[a-zA-Z0-9_./-]+\.(js|css)$/.test(path)) {
    try {
      const file = await readFile(new URL('../hakoniwa/static'+path, import.meta.url));
      res.setHeader('Content-Type',path.endsWith('.js')?'text/javascript':'text/css');
      return res.end(file);
    } catch {}
  }
  res.writeHead(404).end('{}');
});
const preview = process.argv.includes('--preview');
await new Promise(r=>server.listen(preview?18749:0,'127.0.0.1',r));
const url='http://127.0.0.1:'+server.address().port;
console.log(url);
if (!preview) {
  const browser=await launchChromium();
  try {
    for (const width of [1280,390]) {
      const page=await browser.newPage({viewport:{width,height:850}});
      page.setDefaultTimeout(5000);
      page.on('pageerror',e=>console.error(e));
      await page.goto(url);
      await page.getByRole('button',{name:'音栖',exact:true}).click();
      await page.getByText('计划',{exact:true}).click();
      assert.equal(await page.locator('.wc-row').count(),0);
      await page.getByRole('button',{name:/箱庭/}).click();
      await page.getByText('计划',{exact:true}).click();
      await page.getByText('真机验证').waitFor();
      await page.locator('.wc-tabs button').nth(2).click();
      await page.waitForSelector('.wc-row');
      assert.equal(await page.locator('.wc-row').count(),4);
      await page.getByText('音栖切歌复测').click();
      await page.getByText('读取最近回复').click();
      await page.getByText('已检查播放进度').waitFor();
      await page.getByText('和虹夏继续聊').click();
      assert.match(await page.evaluate(()=>window.asked.context), /已检查播放进度/);
      assert.equal(await page.evaluate(()=>window.asked.scope.object),'kettu-studio:session-0');
      await page.getByText('原对话').click();
      assert.equal(await page.evaluate(()=>window.originId),123);
      assert(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
      await page.screenshot({path:'/tmp/commission-'+width+'.png'});
      await page.getByText('返回列表').click();
      await page.getByLabel('未解决').check();
      assert.equal(await page.locator('.wc-row').count(),3);
      await page.getByRole('searchbox').fill('遗漏');
      assert.equal(await page.locator('.wc-row').count(),1);
      failed=true;
      await page.getByText('核对进度').click();
      await page.getByText(/同步失败/).waitFor();
      assert.equal(await page.locator('.wc-row').count(),1);
      failed=false;
      await page.getByText('工作台',{exact:true}).click();
      assert.deepEqual(await page.evaluate(()=>window.sessionTarget),{mode:'desk',project:'箱庭'});
      await page.getByText('成果',{exact:true}).click();
      await page.getByText(/历史成果与对比/).click();
      assert.equal(await page.evaluate(()=>window.record),'箱庭');
      await page.close();
    }
    console.log('commissions ok');
  } finally { await browser.close(); server.close(); }
}
