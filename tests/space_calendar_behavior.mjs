// 新空间全景个人日历行为与无边界排版实测（2026-11-14）
// 用真无头 Chrome 跑通：快捷键 0 / 哈希直达、月历 42 格、过去日期个人收支与留痕、
// 新建/编辑/两步非位移删除日程、近 7 天议程、Apple CalDAV 密码查看与手机窄屏不溢出。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_CAL_SHOTS || '/tmp/hakoniwa-cal-shots';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭日历验证</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  const host = document.getElementById('host');
  try {
    await spaceView(host);
    document.documentElement.dataset.spaceReady = '1';
  } catch (err) {
    document.documentElement.dataset.spaceError = String(err && (err.stack || err));
  }
</script>`;

function safeFile(root, rel) {
  const file = path.resolve(root, rel);
  if (file !== root && !file.startsWith(root + path.sep)) return null;
  return file;
}

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/cal-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  let file = null;
  if (url.pathname.startsWith('/static/')) file = safeFile(STATIC, url.pathname.slice('/static/'.length));
  if (!file) { res.writeHead(404); res.end(); return; }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
    res.end(data);
  });
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
fs.mkdirSync(SHOTS, { recursive: true });
const browser = await launchChromium();
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 500)));

  // 1. 直接打开 #/space/calendar 路由，验证 42 格月历 + 今天详情
  await page.goto(`http://127.0.0.1:${port}/cal-harness.html?fixture=1#/space/calendar`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.waitForSelector('.sp-cal-grid .sp-cal-cell[data-cal-date="2026-11-14"]', { timeout: 10000 });

  const cellCount = await page.locator('.sp-cal-grid .sp-cal-cell').count();
  assert.equal(cellCount, 42, '月历网格固定 6 行 × 7 列 = 42 格');
  assert.equal(await page.locator('.sp-cal-month-title').textContent(), '2026年 11月');

  // 页面里绝不能出现 "null" 裸文本或工程黑话
  const bodyText0 = await page.locator('.sp-cal-posture').textContent();
  assert.equal(bodyText0.includes('null'), false, 'DOM 中不应出现 null 字符串');
  assert.equal(bodyText0.includes('没写下次扣款'), true, bodyText0);
  assert.equal(bodyText0.includes('So-net'), true);
  assert.equal(bodyText0.includes('谷歌 20X Ultra'), true);
  assert.equal(bodyText0.includes('¥8,470'), true);
  assert.equal(bodyText0.includes('RMB 420'), true);
  assert.equal(bodyText0.includes('及川研 ゼミ发表彩排'), true);
  assert.equal(bodyText0.includes('生协咖啡角'), true);
  assert.equal(bodyText0.includes('还没有安排'), false, '空日子不放占位说明');
  assert.equal(bodyText0.includes('还没有日程'), false);
  assert.equal(bodyText0.includes('还没有排定'), false);
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-month-today.png') });

  const sourceMarks = await page.evaluate(() => {
    const g = document.querySelector('.sp-cal-grid .sp-cal-dot.is-gcal');
    const l = document.querySelector('.sp-cal-grid .sp-cal-dot.is-local');
    const todayNum = document.querySelector('.sp-cal-cell.is-today .sp-cal-day-num');
    const otherNum = document.querySelector('.sp-cal-cell:not(.is-today):not(.is-outside) .sp-cal-day-num');
    const cell = document.querySelector('.sp-cal-cell');
    const vig = getComputedStyle(document.querySelector('.sp-bg-vignette'));
    return {
      gColor: g ? getComputedStyle(g).color : '',
      lColor: l ? getComputedStyle(l).color : '',
      todayWeight: todayNum ? getComputedStyle(todayNum).fontWeight : '',
      otherWeight: otherNum ? getComputedStyle(otherNum).fontWeight : '',
      todayBg: todayNum ? getComputedStyle(todayNum).backgroundColor : '',
      cellBorder: cell ? getComputedStyle(cell).borderRightWidth : '',
      vignetteOpacity: vig.opacity,
      vignetteImage: vig.backgroundImage,
    };
  });
  assert.equal(sourceMarks.gColor, sourceMarks.lColor, '本地和谷歌来源不用两套颜色');
  assert.ok(Number(sourceMarks.todayWeight) > Number(sourceMarks.otherWeight), '今天要比其他天更清楚');
  assert.equal(sourceMarks.cellBorder, '0px', '月历格子没有边');
  // 2026-11-14 用户当面：日历不好看清，要有暗纱遮罩（ref）；不是毛玻璃
  assert.ok(Number(sourceMarks.vignetteOpacity) > 0 && sourceMarks.vignetteImage !== 'none', '日历页要有护字暗纱');
  assert.ok(!sourceMarks.todayBg || sourceMarks.todayBg === 'rgba(0, 0, 0, 0)' || sourceMarks.todayBg === 'transparent', sourceMarks.todayBg);

  const probe = async (forcedBackground) => {
    const stress=forcedBackground&&await page.addStyleTag({content:
      '.sp-backdrop {background: #fff!important} .sp-bg-img{visibility:hidden!important}'
    });
    const data=await page.locator('.sp-cal-cell:not(.is-outside):not(.is-selected) .sp-cal-day-num').evaluateAll(nodes=>nodes.slice(0,18).map(el=>{
      const b=el.getBoundingClientRect(); const cs=getComputedStyle(el), c=document.createElement('canvas').getContext('2d',{willReadFrequently:true});
      c.canvas.width=1;c.canvas.height=1;c.fillStyle=cs.color;c.fillRect(0,0,1,1);
      return {label:el.textContent,fg:Array.from(c.getImageData(0,0,1,1).data),opacity:Number(cs.opacity),xy:[Math.floor(b.x+b.width/2),Math.floor(b.y+b.height/2)]};
    }));
    const image=(await page.screenshot({style:'.sp-cal-day-num{visibility:hidden!important}'})).toString('base64');
    const samples=await page.evaluate(async ({image,data})=>{
      const img=new Image();img.src='data:image/png;base64,'+image;await img.decode();
      const c=document.createElement('canvas').getContext('2d');c.canvas.width=img.width;c.canvas.height=img.height;c.drawImage(img,0,0);
      const l=color=>color.slice(0,3).map(n=>n/255).map(n=>n<=.04045?n/12.92:((n+.055)/1.055)**2.4).reduce((s,n,i)=>s+n*[.2126,.7152,.0722][i],0);
      return data.map(({fg,opacity,xy,label})=>{
        const bg=Array.from(c.getImageData(...xy,1,1).data), alpha=opacity*fg[3]/255;
        const f=l(fg.slice(0,3).map((n,i)=>n*alpha+bg[i]*(1-alpha))), b=l(bg);
        return {label,ratio:Number(((Math.max(f,b)+.05)/(Math.min(f,b)+.05)).toFixed(2)),bg:bg.slice(0,3),fg};
      });
    },{image,data});
    if(stress)await stress.evaluate(el=>el.remove());
    return Math.min(...samples.map(({ratio})=>ratio));
  };
  const standardContrast=await probe(false), whiteContrast=await probe(true);
  const appearance=page.locator('.hk-space-root');
  await appearance.evaluate(el=>el.setAttribute('data-light-stage',''));
  const lightContrast=await probe(true);
  await appearance.evaluate(el=>el.removeAttribute('data-light-stage'));
  console.log('calendar minimum contrast (fixture, white, light theme)', standardContrast, whiteContrast, lightContrast);
  assert.ok(Math.min(standardContrast,whiteContrast,lightContrast)>=4.5,'current-month dates remain readable on bright wallpaper in both themes');

  // 谷歌同步来的：点开能看时间、地点、备注，不能改、不能删
  await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '及川研' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open][data-cal-readonly="gcal"]');
  const gcalText = await page.locator('dialog.sp-cal-dialog[open]').textContent();
  assert.equal(gcalText.includes('15:00'), true, gcalText);
  assert.equal(gcalText.includes('16:30'), true, gcalText);
  assert.equal(gcalText.includes('西早稻田'), true, gcalText);
  assert.equal(gcalText.includes('核对 15 分钟'), true, gcalText);
  assert.equal(gcalText.includes('他人组织的谷歌日历邀请不能在这里改或删'), true, gcalText);
  assert.equal(await page.locator('dialog.sp-cal-dialog[open] .sp-cal-danger-btn').count(), 0);
  assert.equal(await page.locator('dialog.sp-cal-dialog[open] button[type="submit"]').count(), 0);
  assert.equal(await page.locator('.sp-cal-detail [data-cal-undo]').count(), 0, '谷歌来的没有撤销');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));

  // 本人组织的 Google 重复日程：只读说明，没有保存和删除。id 带日期后缀也不当成可改。
  await page.locator('.sp-cal-cell[data-cal-date="2026-11-18"]').click();
  await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '每周例会' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open][data-cal-readonly="gcal"]');
  const weeklyText = await page.locator('dialog.sp-cal-dialog[open]').textContent();
  assert.equal(weeklyText.includes('重复日程目前设为只读'), true, weeklyText);
  assert.equal(await page.locator('dialog.sp-cal-dialog[open] button[type="submit"]').count(), 0);
  assert.equal(await page.locator('dialog.sp-cal-dialog[open] .sp-cal-danger-btn').count(), 0);
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));

  // 本人组织的普通单次 Google 日程：可以打开编辑，不因为 id 后缀被锁住。
  await page.locator('.sp-cal-cell[data-cal-date="2026-11-19"]').click();
  await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '自己的单次会面' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] #sp-cal-event-form');
  assert.equal(await page.locator('dialog.sp-cal-dialog[open][data-cal-readonly="gcal"]').count(), 0);
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));

  // 翻到下一月、上一月，再回到今天
  await page.locator('.sp-cal-nav-btn[aria-label="下个月"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-cal-month-title')?.textContent === '2026年 12月');
  assert.equal(await page.locator('.sp-cal-grid .sp-cal-cell').count(), 42);
  await page.locator('.sp-cal-nav-btn[aria-label="上个月"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-cal-month-title')?.textContent === '2026年 11月');
  await page.locator('.sp-cal-nav-btn[aria-label="上个月"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-cal-month-title')?.textContent === '2026年 10月');
  const octoberText = await page.locator('.sp-cal-posture').textContent();
  assert.equal(octoberText.includes('还没有安排'), false);
  assert.equal(octoberText.includes('还没有日程'), false);
  await page.locator('.sp-cal-nav-btn[title="回到今天"]').click();
  await page.waitForSelector('.sp-cal-cell.is-today[data-cal-date="2026-11-14"]');
  assert.equal(await page.locator('.sp-cal-month-title').textContent(), '2026年 11月');

  // 2. 点选过去日期 2026-11-12：核对当日个人花销（¥2,230）与生活留痕（经历 + 日记）
  await page.locator('.sp-cal-cell[data-cal-date="2026-11-12"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-cal-detail-date')?.textContent === '11月12日');
  const detailText12 = await page.locator('.sp-cal-detail').textContent();
  assert.equal(detailText12.includes('支出 ¥2,230'), true, detailText12);
  assert.equal(detailText12.includes('下北泽 喫茶店'), true, detailText12);
  assert.equal(detailText12.includes('跑通声学特征基线实验'), true, detailText12);
  assert.equal(detailText12.includes('西早稻田散步'), true, detailText12);
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-past-detail.png') });

  // 2b. F19：日历当天收支就地打开编辑，改完金额后日历立刻刷新，不用绕去经济页
  await page.locator('.sp-cal-tx-row.is-editable', { hasText: '下北泽 喫茶店' }).click();
  await page.waitForSelector('dialog.sp-dialog[open] .sp-edit-form');
  await page.locator('dialog.sp-dialog[open] input[type="number"]').fill('1350');
  await page.locator('dialog.sp-dialog[open] .sp-edit-form button[type="submit"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-dialog[open]'));
  await page.waitForFunction(() => document.querySelector('.sp-cal-detail')?.textContent?.includes('支出 ¥2,330'));

  // 2c. 月历网格支持二维方向键移动选中日期（ArrowRight: 11-12 -> 11-13，ArrowLeft: 回到 11-12）
  await page.locator('.sp-cal-cell[data-cal-date="2026-11-12"]').focus();
  await page.keyboard.press('ArrowRight');
  await page.waitForFunction(() => document.querySelector('.sp-cal-detail-date')?.textContent === '11月13日');
  await page.keyboard.press('ArrowLeft');
  await page.waitForFunction(() => document.querySelector('.sp-cal-detail-date')?.textContent === '11月12日');

  // 3. 新建日程：点「记日程」打开原生 <dialog>（全天开关使用 role="switch"），填写并保存
  await page.locator('.sp-cal-action-btn.is-primary').click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] #sp-cal-event-form');
  assert.equal(await page.locator('dialog.sp-cal-dialog input.ui-switch[role="switch"]').count(), 1, '全天日程应使用拨动开关');
  await page.locator('dialog.sp-cal-dialog input[type="text"]').first().fill('下午茶读书会');
  await page.locator('dialog.sp-cal-dialog input[type="date"]').first().fill('2026-11-16');
  const timeInputs = page.locator('dialog.sp-cal-dialog input[type="time"]');
  await timeInputs.nth(0).fill('14:00');
  await timeInputs.nth(1).fill('15:30');
  await page.locator('dialog.sp-cal-dialog input[type="text"]').nth(1).fill('神保町古书街');
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-event-dialog.png') });

  await page.locator('dialog.sp-cal-dialog button[type="submit"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));
  await page.waitForFunction(() => document.querySelector('.sp-cal-detail')?.textContent?.includes('下午茶读书会'));

  // 4. 编辑与两步非位移删除确认
  await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '下午茶读书会' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] #sp-cal-event-form');
  await page.locator('dialog.sp-cal-dialog input[type="text"]').first().fill('神保町下午茶读书会');
  await page.locator('dialog.sp-cal-dialog button[type="submit"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));
  await page.waitForFunction(() => document.querySelector('.sp-cal-detail')?.textContent?.includes('神保町下午茶读书会'));

  // 再次打开执行删除，验证第一次点删除时保存按钮不发生位移
  await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '神保町下午茶读书会' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] .sp-cal-danger-btn');
  await page.evaluate(() => Promise.all(document.querySelector('dialog.sp-cal-dialog').getAnimations().map((a) => a.finished)));
  const saveRectBefore = await page.locator('dialog.sp-cal-dialog button[type="submit"]').boundingBox();
  await page.locator('dialog.sp-cal-dialog .sp-cal-danger-btn').click();
  const saveRectAfter = await page.locator('dialog.sp-cal-dialog button[type="submit"]').boundingBox();
  assert.equal(Math.round(saveRectBefore.x), Math.round(saveRectAfter.x), '确认提示不应挤动右侧保存按钮');
  assert.equal(await page.locator('dialog.sp-cal-dialog .sp-cal-danger-btn').textContent(), '确认删除');
  await page.locator('dialog.sp-cal-dialog .sp-cal-danger-btn').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));
  await page.waitForFunction(() => !document.querySelector('.sp-cal-detail')?.textContent?.includes('神保町下午茶读书会'));

  // 4b. 只填标题和日期（时间留空）的本地日程，出现在对应日期，撤销后消失
  await page.locator('.sp-cal-action-btn.is-primary').click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] #sp-cal-event-form');
  await page.locator('dialog.sp-cal-dialog input[type="text"]').first().fill('傍晚散步');
  await page.locator('dialog.sp-cal-dialog input[type="date"]').first().fill('2026-11-18');
  const blankTimes = page.locator('dialog.sp-cal-dialog input[type="time"]');
  await blankTimes.nth(0).fill('');
  await blankTimes.nth(1).fill('');
  await page.locator('dialog.sp-cal-dialog button[type="submit"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));
  await page.waitForFunction(() => document.querySelector('.sp-cal-cell[data-cal-date="2026-11-18"]')?.textContent?.includes('傍晚散步'));
  await page.waitForFunction(() => document.querySelector('.sp-cal-detail')?.textContent?.includes('傍晚散步'));
  assert.equal((await page.locator('.sp-cal-detail').textContent()).includes('全天'), true);
  await page.locator('.sp-cal-detail [data-cal-undo]').click();
  await page.waitForFunction(() => !document.querySelector('.sp-cal-detail')?.textContent?.includes('傍晚散步'));
  await page.waitForFunction(() => !document.querySelector('.sp-cal-cell[data-cal-date="2026-11-18"]')?.textContent?.includes('傍晚散步'));

  // 4c. 重复日程（功能缺口 F12）：每周的组会只建一次；改「这一次和以后的」只动后面几次；整串一步删掉
  const cellHas = (d, t) => page.evaluate(([d2, t2]) => Boolean(document.querySelector(`.sp-cal-cell[data-cal-date="${d2}"]`)?.textContent?.includes(t2)), [d, t]);
  await page.locator('.sp-cal-action-btn.is-primary').click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] #sp-cal-event-form');
  const repeatSel = page.locator('dialog.sp-cal-dialog select[aria-label="重复"]');
  assert.equal(await repeatSel.count(), 1, '新建日程里要有「重复」');
  await page.locator('dialog.sp-cal-dialog input[type="text"]').first().fill('研究室组会');
  await page.locator('dialog.sp-cal-dialog input[type="date"]').first().fill('2026-11-16');
  await page.locator('dialog.sp-cal-dialog input[type="time"]').nth(0).fill('13:00');
  await page.locator('dialog.sp-cal-dialog input[type="time"]').nth(1).fill('14:30');
  await repeatSel.selectOption('weekly');
  await page.locator('dialog.sp-cal-dialog input[aria-label="重复到哪天为止"]').fill('2026-11-30');
  await page.waitForFunction(() => /一共 3 次/.test(document.querySelector('dialog.sp-cal-dialog[open]')?.textContent || ''));
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-repeat-dialog.png') });
  await page.locator('dialog.sp-cal-dialog button[type="submit"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));
  for (const d of ['2026-11-16', '2026-11-23', '2026-11-30']) assert.equal(await cellHas(d, '研究室组会'), true, `每周的组会没排到 ${d}`);
  assert.equal(await cellHas('2026-11-09', '研究室组会'), false);
  await page.locator('.sp-cal-cell[data-cal-date="2026-11-23"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-cal-detail')?.textContent?.includes('研究室组会'));
  assert.equal((await page.locator('.sp-cal-detail').textContent()).includes('每周'), true, '一串里的那次要标「每周」');
  // 从 11-23 起改地点、改名：11-16 不动
  await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '研究室组会' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] select[aria-label="改动和删除作用于"]');
  await page.locator('dialog.sp-cal-dialog input[type="text"]').first().fill('研究室组会（新教室）');
  await page.locator('dialog.sp-cal-dialog select[aria-label="改动和删除作用于"]').selectOption('following');
  await page.locator('dialog.sp-cal-dialog button[type="submit"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));
  assert.equal(await cellHas('2026-11-16', '（新教室）'), false, '只改这次和以后的：前面那次不该变');
  assert.equal(await cellHas('2026-11-23', '（新教室）'), true);
  assert.equal(await cellHas('2026-11-30', '（新教室）'), true);
  // 整串删掉：两步确认
  await page.locator('.sp-cal-cell[data-cal-date="2026-11-16"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-cal-detail')?.textContent?.includes('研究室组会'));
  await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '研究室组会' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] select[aria-label="改动和删除作用于"]');
  await page.locator('dialog.sp-cal-dialog select[aria-label="改动和删除作用于"]').selectOption('all');
  await page.locator('dialog.sp-cal-dialog .sp-cal-danger-btn').click();
  await page.locator('dialog.sp-cal-dialog .sp-cal-danger-btn').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));
  for (const d of ['2026-11-16', '2026-11-23', '2026-11-30']) assert.equal(await cellHas(d, '研究室组会'), false, `整串删了 ${d} 还在`);

  // 5. 切换到「近 7 天」议程视图
  await page.getByRole('tab', { name: '近 7 天' }).click();
  await page.waitForSelector('.sp-cal-agenda .sp-cal-agenda-day');
  assert.equal(await page.locator('.sp-cal-agenda .sp-cal-agenda-day').count(), 7);
  const agendaText = await page.locator('.sp-cal-agenda').textContent();
  assert.equal(agendaText.includes('Anthropic 续费'), true, agendaText);
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-agenda-7d.png') });

  // 6. 打开外部日历双向同步弹层，验证 Apple CalDAV 专用密码查看、账号报错如实展示与设置深链直达
  await page.locator('.sp-cal-action-btn', { hasText: '同步' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] .sp-cal-sync-panel');
  const syncText = await page.locator('dialog.sp-cal-dialog .sp-cal-sync-panel').textContent();
  assert.equal(syncText.includes('未开通 Google 日历'), true, `未开通日历的账号不能假装双向读写已开启: ${syncText}`);
  assert.equal(syncText.includes('同步异常：日历 Holidays in Japan返回 404（远端不存在或已取消订阅）'), true, `404 同步异常应清理 JSON 后如实展示: ${syncText}`);
  assert.equal(syncText.includes('"errors"') || syncText.includes('"code": 404'), false, `同步弹窗不应裸露原始 JSON: ${syncText}`);
  await page.locator('dialog.sp-cal-dialog button', { hasText: '查看并复制密码' }).click();
  await page.waitForFunction(() => document.querySelector('dialog.sp-cal-dialog')?.textContent?.includes('hkcal_fixture_demo_8x92kLpQ'));
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-sync-dialog.png') });
  // 点击「前往账号与授权设置 →」应直接打开设置弹层的「数据与连接」分页且留在日历页不掉回台面
  await page.locator('dialog.sp-cal-dialog a', { hasText: '前往账号与授权设置' }).click();
  await page.waitForSelector('dialog.sp-settings[open]', { timeout: 5000 });
  const connTabSelected = await page.locator('dialog.sp-settings button[data-tab="connections"]').getAttribute('aria-selected');
  assert.equal(connTabSelected, 'true', '日历重新授权链接应直达设置「数据与连接」分页');
  assert.equal(await page.evaluate(() => location.hash), '#/space/calendar', '打开设置后地址应保留日历页不跳回台面');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-settings[open]'));

  // 6b. X05 回归：模态 <dialog> 开着时，数字键/左右键/⌘K 不得穿透到壳层切页或串输入；程序切页则自动收起旧弹层
  await page.locator('.sp-cal-action-btn.is-primary').click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] #sp-cal-event-form');
  await page.locator('dialog.sp-cal-dialog input[type="text"]').first().fill('防穿透日程');
  await page.locator('dialog.sp-cal-dialog input.ui-switch[role="switch"]').focus();
  await page.keyboard.press('1');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('Control+k');
  await page.keyboard.press('Meta+k');
  await page.waitForTimeout(120);
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'calendar', '模态弹层开着时数字键/左右键不得切走页面');
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('dialog.sp-cal-dialog[open]'))), true, '快捷键未关闭弹层时弹层应保持打开');
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('.hk-space-root.is-chat-summoned'))), false, '模态弹层开着时 ⌘K 不得在背后唤起说话栏');
  // 若经外部路由切换页面，残留的模态 <dialog> 必须随切页关闭，不能浮在新页面上
  await page.evaluate(() => { location.hash = '#/space/desk'; });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('dialog[open]'))), false, '切换到其他页时旧页模态弹层必须已关闭');
  await page.evaluate(() => { location.hash = '#/space/calendar'; });
  await page.waitForSelector('.sp-cal-posture .sp-cal-mode-switch');

  // 7. 切回月历并在手机窄屏 390×844 下检验无横向滚动条、无 41px 截字且首屏即可读当天详情（W02）
  await page.getByRole('tab', { name: '月历' }).click();
  await page.waitForSelector('.sp-cal-grid');
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  const desk = await page.locator('.sp-cal-posture').textContent();
  assert.equal(desk.includes('没写下次扣款'), true);
  assert.equal(desk.includes('So-net'), true);
  assert.equal(desk.includes('谷歌 20X Ultra'), true);
  await page.screenshot({ path: path.join(SHOTS, '1280-cal-undated.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  const overflowX = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowX <= 1, `手机窄屏不应出现横向溢出：${overflowX}px`);
  const mobileCal = await page.evaluate(() => {
    const chipTexts = [...document.querySelectorAll('.sp-cal-grid .sp-cal-chip-text')];
    const visibleChipTexts = chipTexts.filter((el) => getComputedStyle(el).display !== 'none');
    const visibleDots = [...document.querySelectorAll('.sp-cal-grid .sp-cal-dot')].filter((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    });
    const detailRect = document.querySelector('.sp-cal-detail')?.getBoundingClientRect();
    return {
      totalChipTexts: chipTexts.length,
      visibleChipTexts: visibleChipTexts.length,
      visibleDots: visibleDots.length,
      detailTop: detailRect ? Math.round(detailRect.top) : 9999,
      vh: window.innerHeight,
    };
  });
  assert.ok(mobileCal.totalChipTexts > 0, '夹具月历应有日程条目');
  assert.equal(mobileCal.visibleChipTexts, 0, `手机月历格内不应硬塞截断文字：${JSON.stringify(mobileCal)}`);
  assert.ok(mobileCal.visibleDots > 0, `手机月历有日程的日子应显示圆点指示：${JSON.stringify(mobileCal)}`);
  assert.ok(mobileCal.detailTop < mobileCal.vh - 120, `收紧凑后手机首屏应直接露出当天完整详情：${JSON.stringify(mobileCal)}`);
  const phone = await page.locator('.sp-cal-posture').textContent();
  assert.equal(phone.includes('没写下次扣款'), true);
  assert.equal(phone.includes('So-net'), true);
  assert.equal(phone.includes('谷歌 20X Ultra'), true);
  await page.screenshot({ path: path.join(SHOTS, '390-cal-mobile.png') });

  // 经济页：已排期总额不含没写扣款日的两笔；打开明细能看见这两笔。
  async function checkEconomy(width, height, shot) {
    await page.setViewportSize({ width, height });
    await page.evaluate(() => { location.hash = '#/space/economy'; });
    await page.waitForSelector('.sp-kpi-tile', { timeout: 10000 });
    const tile = page.locator('.sp-kpi-tile', { hasText: '个人固定订阅' });
    await tile.waitFor();
    const tileText = await tile.textContent();
    assert.equal(tileText.includes('¥79,045'), true, tileText);
    assert.equal(tileText.includes('没写下次扣款'), true, tileText);
    assert.equal(tileText.includes('97,540'), false, tileText);
    await tile.click();
    await page.waitForSelector('dialog.sp-dialog[open] .sp-sheet-list');
    const sheet = await page.locator('dialog.sp-dialog[open]').textContent();
    assert.equal(sheet.includes('So-net'), true, sheet);
    assert.equal(sheet.includes('谷歌 20X Ultra'), true, sheet);
    assert.equal(sheet.includes('没写下次扣款'), true, sheet);
    assert.equal(sheet.includes('下次 11/27'), true, sheet);
    assert.equal(sheet.includes('已停'), true, sheet);
    assert.equal(sheet.includes('97,540'), false, sheet);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    assert.ok(overflow <= 1, `${width} 宽经济页横向溢出 ${overflow}px`);
    await page.screenshot({ path: path.join(SHOTS, shot) });
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => !document.querySelector('dialog.sp-dialog[open]'));
  }
  await checkEconomy(1280, 800, '1280-economy-subs.png');
  await checkEconomy(390, 844, '390-economy-subs.png');

  assert.deepEqual(errors, []);
  console.log('ok calendar behavior & visual shots saved to ' + SHOTS);
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
