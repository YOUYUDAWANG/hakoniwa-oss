import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml' };

// Exercise the same browser checks with the deployed-style code-split asset, not only source imports.
const bundle = process.env.MATTER_BUNDLE;
const modulePath = bundle ? '/static/dist/c/' + bundle : '/static/space/cellar-dialog.js';
const cssPaths = bundle
  ? (() => {
      const mf = JSON.parse(fs.readFileSync(path.join(STATIC, 'dist/manifest.json'), 'utf8'));
      return [mf.bootCss, mf.bootClearCss].filter(Boolean);
    })()
  : ['/static/ui/tokens.css', '/static/ui/components.css', '/static/space/space.css'];

const HTML = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Batch 2 事项中枢验收</title>${cssPaths.map(href => '<link rel="stylesheet" href="' + href + '">').join('')}</head>
<body><div id="toast-host" popover="manual"></div><button id="open-btn" type="button">打开搜索</button>
<script type="module">
  import { openCellarSearch } from '${modulePath}';
  window.__asked = [];
  window.__opened = [];
  document.getElementById('open-btn').addEventListener('click', () => {
    openCellarSearch({
      onAskNijika: (ctx) => window.__asked.push(ctx),
      onOpenHit: (it) => { window.__opened.push(it); return true; },
    });
  });
  document.documentElement.dataset.ready = '1';
</script></body></html>`;

const matterRequests = [];
const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  const json = (obj, status = 200) => { res.writeHead(status, { 'content-type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(obj)); };
  if (url.pathname === '/matter-harness.html') { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }); res.end(HTML); return; }
  if (url.pathname === '/api/cellar/search') {
    return json({
      ok: true, unavailable: [],
      items: [
        { id: '7', kind: 'person', kind_label: '人脉', title: '及川教授', subtitle: '导师', at: '2026-12-06T08:00:00Z' },
        { id: 'm1', kind: 'mail', kind_label: '邮件', title: '学会注册费', subtitle: '来信', at: '2026-12-06T09:00:00Z' },
      ],
    });
  }
  if (url.pathname === '/api/space/matter') {
    const track = url.searchParams.get('finance_track') || 'all';
    matterRequests.push({ kind: url.searchParams.get('kind') || '', id: url.searchParams.get('id') || '', q: url.searchParams.get('q') || '', track });
    const allVerified = [
      { kind: 'mail', kind_label: '邮件', id: 'm1', title: '学会注册费发票', subtitle: 'oikawa@waseda.example.jp', at: '2026-12-06T08:00:00Z', relation_tier: 'verified', basis_code: 'exact_email', basis_label: '同邮箱地址来信' },
      { kind: 'personal_finance', kind_label: '个人账本', id: '101', title: '学会注册', subtitle: '个人收支 · 学业科研', at: '2026-12-06', relation_tier: 'verified', basis_code: 'person_fk', basis_label: '同人脉关联账单', finance_track: '个人收支', finance_owner: '个人' },
      { kind: 'company_finance', kind_label: '公司账本', id: '202', title: '卡牌进货', subtitle: '合伙卡牌 · 公司经营', at: '2026-12-06', relation_tier: 'verified', basis_code: 'person_fk', basis_label: '同人脉关联账单', finance_track: '合伙卡牌', finance_owner: '公司' },
    ];
    const verified = track === 'personal' ? allVerified.filter((x) => x.kind !== 'company_finance')
      : track === 'business' ? allVerified.filter((x) => x.kind !== 'personal_finance')
      : allVerified;
    return json({
      ok: true,
      anchor: { kind: 'person', kind_label: '人脉', id: '7', title: '及川教授', subtitle: '导师', relation_tier: 'verified', basis_code: 'anchor', basis_label: '当前事项锚点' },
      verified_links: verified,
      text_mentions: [
        { kind: 'calendar_event', kind_label: '日程', id: 'ev9', title: '提到及川教授的杂记', subtitle: '2026-12-10', at: '2026-12-10T03:00:00Z', relation_tier: 'keyword_mention', basis_code: 'keyword_match', basis_label: '同词提及（非正式关联）' },
      ],
      finance_track: track,
      omitted_scopes: [],
    });
  }
  const rel = url.pathname.startsWith('/static/') ? path.resolve(STATIC, url.pathname.slice(8)) : null;
  if (!rel || (rel !== STATIC && !rel.startsWith(STATIC + path.sep))) { res.writeHead(404); res.end(); return; }
  fs.readFile(rel, (e, d) => { if (e) { res.writeHead(404); res.end(); return; } res.writeHead(200, { 'content-type': TYPES[path.extname(rel)] || 'application/octet-stream' }); res.end(d); });
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
const browser = await launchChromium();
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: Number(process.env.MATTER_VIEWPORT || 1280), height: 800 } });
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.goto(`http://127.0.0.1:${port}/matter-harness.html`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.ready === '1');
  await page.locator('#open-btn').click();
  await page.waitForSelector('dialog.sp-search-dialog[open]');

  // 搜索并从结果点击「脉络」展开
  await page.locator('.sp-search-input').fill('及川');
  await page.waitForSelector('.sp-hit-matter-btn');
  // The Back action belongs to the anchor, not just a successful result payload.
  let intercepted;
  await page.route('**/api/space/matter?**', route => { intercepted = route; }, { times: 1 });
  await page.locator('.sp-hit-matter-btn').first().press('Enter');
  await page.waitForFunction(() => document.querySelector('.sp-search-status')?.textContent.includes('正在聚合'));
  const back = page.getByRole('button', { name: /返回搜索列表/ });
  assert.equal(await back.count(), 1, 'a pending anchored request already has a return path');
  assert.ok(await back.evaluate(el => document.activeElement === el), 'keyboard entry focuses the stable Back action');
  await intercepted.fulfill({ status: 503, json: { error: 'matter_unavailable' } });
  await page.getByRole('button', { name: '再试一次' }).waitFor();
  assert.ok(await back.isVisible(), 'failed anchored search still has a return path');
  await back.press('Enter');
  await page.locator('.sp-hit-matter-btn').first().waitFor();
  assert.equal(await page.locator('.sp-search-input').inputValue(), '及川');
  assert.equal(await back.count(), 0, 'ordinary search does not show the anchored return action');
  assert.ok(await page.locator('.sp-search-input').evaluate(el => document.activeElement === el));
  await page.route('**/api/space/matter?**', route => route.fulfill({ json: { anchor: null, verified_links: [], text_mentions: [] } }), { times: 1 });
  await page.locator('.sp-hit-matter-btn').first().press('Enter');
  await page.getByText(/未找到.*相关的事项脉络/).waitFor();
  assert.ok(await back.isVisible(), 'a successful empty response has the same return path');
  await back.press('Enter');
  await page.locator('.sp-hit-matter-btn').first().click();
  await page.waitForSelector('[data-matter-hub="1"]');

  // 严格区分已确认关联与同词提及
  const verifiedRows = await page.locator('[data-matter-tier="verified"] .sp-matter-row').count();
  const mentionRows = await page.locator('[data-matter-tier="keyword_mention"] .sp-matter-row').count();
  assert.equal(verifiedRows, 3);
  assert.equal(mentionRows, 1);

  // 切到「仅个人收支」轨道：必须过滤掉公司账单
  await page.locator('[data-finance-track="personal"]').click();
  await page.waitForFunction(() => document.querySelectorAll('[data-matter-tier="verified"] .sp-matter-row').length === 2);
  const vText = await page.locator('[data-matter-tier="verified"]').textContent();
  assert.ok(vText.includes('学会注册') && !vText.includes('卡牌进货'));

  // 点击「带脉络问虹夏」：prompt 必须显式区分已确认事实与同词提及
  await page.locator('button', { hasText: '带脉络问小夏' }).click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-search-dialog[open]'));
  const asked = await page.evaluate(() => window.__asked);
  assert.equal(asked.length, 1);
  assert.ok(asked[0].prompt.includes('【已确认关联'));
  assert.ok(asked[0].prompt.includes('【以下仅为同词提及'));
  assert.ok(matterRequests.some((r) => r.kind === 'person' && r.id === '7' && r.track === 'personal'));
  assert.deepEqual(errors, []);
  console.log('space_matter_hub_behavior OK');
} finally {
  await browser.close();
  server.close();
}
