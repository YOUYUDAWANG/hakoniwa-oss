import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30849';
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space-music.css"><div id="toast-host" popover="manual"></div><input aria-label="独立输入"><main></main><script type="module">
import {unifiedSearchPage} from '/static/space/music-online.js';
document.querySelector('main').append(...await unifiedSearchPage('曲样本', {navigate(){}}));
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage({reducedMotion:'reduce'});
  page.setDefaultTimeout(5500);
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  let releaseProvider;
  let later;
  let slowSource;
  let releaseSlow;
  let requests;
  const track = (id,title,provider) => ({id,title,artist:'合成歌手',provider,duration:180});
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') {
      const wanted = u.searchParams.get('wanted') ? ", searchState:{src:'qq'}" : '';
      return route.fulfill({contentType:'text/html',body:html.replace('{navigate(){}}', '{navigate(){}' + wanted + '}')});
    }
    if (u.pathname === '/api/music/online/search') {
      if (u.searchParams.get('sources') === 'local') return route.fulfill({json:{local:{songs:[track('local-a','本地样本','local')]}}});
      if (u.searchParams.get('type') === 'song' && slowSource) {
        requests++;
        await slowSource;
        return route.fulfill({json:{online:{available:true,tracks:[track('online:netease:synthetic','迟到网易样本','netease')]}}});
      }
      if (slowSource) {
        requests++;
        await later;
        return route.fulfill({json:{online:{available:true,tracks:[track('online:qq:synthetic','QQ 样本','qq')],pending:['netease']}}});
      }
      await later;
      return route.fulfill({json:{online:{available:true,albums:[{id:'late',title:'迟到专辑'}],tracks:[track('online:netease:synthetic','迟到在线样本','netease')]}}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname === '/static/space/space-music.css') return route.fulfill({
      contentType:'text/css', body:fs.readFileSync(path.join(root,'space/space-music.css'))
    });
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  for (const kind of ['row', 'control', 'outside']) {
    later = new Promise(resolve => {releaseProvider = resolve;});
    await page.goto(base);
    const row = page.locator('.spm-search-page [data-song-id="local-a"]');
    await row.waitFor();
    const target = kind === 'row' ? row : (kind === 'control'
      ? row.getByRole('button',{name:'更多操作'}) : page.getByRole('textbox',{name:'独立输入'}));
    await target.focus();
    assert.equal(await target.evaluate(node => node === document.activeElement),true);
    const before = await row.boundingBox();
    releaseProvider();
    await page.locator('.spm-search-page [data-song-id="online:netease:synthetic"]').waitFor();
    assert.ok(Math.abs((await row.boundingBox()).y - before.y) <= 1, "在线专辑迟到时不能把本地歌曲挤走");
    assert.equal(await target.evaluate(node => node === document.activeElement),true,
      `迟到在线数据不得抢走 ${kind} 的焦点`);
  }
  for (const remembered of [false, true]) {
    requests = 0;
    later = new Promise(resolve => {releaseProvider = resolve;});
    slowSource = new Promise(resolve => {releaseSlow = resolve;});
    await page.goto(base + (remembered ? '/?wanted=qq' : '/'));
    await page.locator('[data-song-id="local-a"]').waitFor();
    releaseProvider();
    const qq = page.getByRole('tab',{name:/^QQ/});
    await qq.waitFor();
    const qqNode = await qq.elementHandle();
    if (remembered) {
      assert.equal(await qq.getAttribute('aria-selected'), 'true', '恢复到搜索页仍应该保留 QQ 筛选');
      await qq.focus();
    } else {
      await qq.focus();
      await page.keyboard.press('Enter');
      assert.equal(await qq.getAttribute('aria-selected'), 'true');
      assert.equal(await qqNode.evaluate(node => node === document.activeElement), true, '选择音源不应撤掉原按钮和键盘焦点');
    }
    releaseSlow();
    await page.getByRole('tab',{name:/^网易/}).waitFor();
    assert.equal(await qqNode.evaluate(node => node === document.activeElement),true,'晚到音源插到 QQ 前面也不应重建 QQ 筛选');
    assert.equal(await qq.getAttribute('aria-selected'),'true');
    assert.equal(await page.locator('[data-song-id="online:netease:synthetic"]').count(),0,'只看 QQ 时不能插入网易歌曲');
    const all = page.getByRole('tab',{name:'全部',exact:true});
    await all.click();
    const merge = page.getByRole('button',{name:'合并同曲'});
    const mergeNode = await merge.elementHandle();
    await merge.focus();
    await page.keyboard.press('Space');
    assert.equal(await merge.getAttribute('aria-pressed'),'false');
    assert.equal(await mergeNode.evaluate(node => node === document.activeElement),true,'合并开关得保留键盘焦点');
    assert.equal(requests, 2, '切音源/合并只应过滤现有结果，无额外请求');
  }
  assert.deepEqual(errors,[]);
} finally { await browser.close(); }
