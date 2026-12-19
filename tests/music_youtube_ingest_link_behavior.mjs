import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30726';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createIngestController, ingestWorkbenchPage} from '/static/space/music-ingest.js';
const view = await ingestWorkbenchPage({controller:createIngestController(), isActiveView:()=>true});
document.body.append(...view);
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(6000);
  const link = id => 'https://www.youtube.com/watch?v=' + id;
  let releaseSlow, startedSlow;
  const slow = new Promise(resolve => { releaseSlow = resolve; });
  const started = new Promise(resolve => { startedSlow = resolve; });
  let releaseSubmit, startedSubmit;
  const queued = new Promise(resolve => { releaseSubmit = resolve; });
  const submitStarted = new Promise(resolve => { startedSubmit = resolve; });
  const submissions = [];
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (u.pathname === '/api/music/ingest/jobs') return route.fulfill({json:{available:true,jobs:[],summary:{}}});
    if (u.pathname === '/api/music/ingest/youtube-plan') {
      const id = new URL(u.searchParams.get('url')).searchParams.get('v');
      if (id === 'slow') { startedSlow(); await slow; }
      return route.fulfill({json:{plan:{name:id,artist:'合成歌手'},alreadyInLibrary:id==='first'}});
    }
    if (u.pathname === '/api/music/ingest/submit') {
      submissions.push(route.request().postDataJSON());
      if (submissions.length === 1) { startedSubmit(); await queued; }
      return route.fulfill({json:{ok:true}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  const input = page.getByRole('textbox',{name:'YouTube 链接',exact:true});
  const title = page.getByRole('textbox',{name:'歌名',exact:true});
  const parse = () => page.getByRole('button',{name:'解析链接',exact:true}).click();
  await page.goto(base);
  await input.fill(link('first'));
  await parse();
  await page.getByRole('button',{name:'曲库已有 · 仍提交入库',exact:true}).waitFor();
  await input.fill(link('slow'));
  assert.equal(await title.count(),0,'替换链接后，旧链接的标签及确认应消失');
  await parse();
  await started;
  await input.fill(link('latest'));
  await parse();
  await page.waitForFunction(() => document.querySelector('[aria-label="歌名"]')?.value === 'latest');
  const late = page.waitForResponse(r => new URL(r.url()).searchParams.get('url') === link('slow'));
  releaseSlow();
  await late;
  await page.waitForTimeout(150);
  assert.equal(await title.inputValue(),'latest','较迟返回的旧解析不能替换最新预览');
  await title.fill('用户编辑');
  await page.getByRole('button',{name:'提交入库',exact:true}).click();
  await submitStarted;
  await input.fill(link('next'));
  await parse();
  await page.waitForFunction(() => document.querySelector('[aria-label="歌名"]')?.value === 'next');
  releaseSubmit();
  await page.getByText('《用户编辑》已送入入库队列',{exact:true}).waitFor();
  assert.equal(await input.inputValue(),link('next'),'旧提交回执不能清空新表单');
  assert.equal(await title.inputValue(),'next');
  await page.getByRole('button',{name:'提交入库',exact:true}).click();
  await page.waitForFunction(() => document.querySelector('[aria-label="YouTube 链接"]')?.value === '');
  assert.deepEqual(submissions.map(x=>[x.youtube_url,x.force,x.labels.title]),[
    [link('latest'),false,'用户编辑'], [link('next'),false,'next'],
  ]);
  console.log('music_youtube_ingest_link_behavior OK');
} finally {
  await browser.close();
}
