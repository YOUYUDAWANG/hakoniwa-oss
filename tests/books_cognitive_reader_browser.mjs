import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdir, readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';

const origin = 'http://127.0.0.1:42477';
const mime = { html: 'text/html', js: 'text/javascript', css: 'text/css', svg: 'image/svg+xml' };
const shotDir = '/tmp/hk-reading-shots';

const jaEpub = execFileSync('python3', ['-c', `import io, sys, zipfile
b = io.BytesIO()
with zipfile.ZipFile(b, 'w') as z:
    z.writestr('mimetype', 'application/epub+zip')
    z.writestr('META-INF/container.xml', '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
    z.writestr('OEBPS/content.opf',
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>金閣寺・実測抄</dc:title>'
        '<dc:identifier id="uid">urn:hk-test:ja-vert</dc:identifier><dc:language>ja</dc:language></metadata>'
        '<manifest>'
        '<item id="css" href="s.css" media-type="text/css"/>'
        '<item id="c0" href="ch0.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '</manifest>'
        '<spine page-progression-direction="rtl"><itemref idref="c0"/><itemref idref="c1"/></spine>'
        '</package>')
    z.writestr('OEBPS/s.css', 'html { writing-mode: vertical-rl; } body { line-height: 1.9; font-size: 1.05em; }')
    z.writestr('OEBPS/ch0.xhtml',
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>第一章 岬と金閣</title><link rel="stylesheet" href="s.css"/></head>'
        '<body>'
        '<p>幼時から父は、私に、よく<ruby>金<rt>きん</rt>閣<rt>かく</rt></ruby>のことを語った。<a epub:type="noteref" href="#fn1">※1</a></p>'
        '<p>しかし美しく見えるのは、権力者の媚びを帯びた微笑のせいではなく、上着を脱ぎ捨てた私の内面の<ruby>執<rt>しゅう</rt>着<rt>ちゃく</rt></ruby>が風景を異化しているということにほかならない。</p>'
        '<aside id="fn1" epub:type="footnote">金閣：鹿苑寺舎利殿の通称。本作における美的観念の中心。</aside>'
        '</body></html>')
    z.writestr('OEBPS/ch1.xhtml',
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第二章 縁起</title><link rel="stylesheet" href="s.css"/></head>'
        '<body><p>老師は無我と縁起について語った。</p></body></html>')
sys.stdout.buffer.write(b.getvalue())`]);

const txtEpub = execFileSync('.venv/bin/python', ['-c', `import sys
from hakoniwa.books import build_virtual_epub_from_txt
raw = "第一讲 先验认识条件\\n康德所谓的先验认识条件，使对象得以作为现象显现。\\n\\n第二讲 物自体\\n自在之物超出经验界限。".encode("utf-8")
sys.stdout.buffer.write(build_virtual_epub_from_txt(raw, title="先验哲学笔记", authors="Tester", language="zh"))`]);

const bookJa = { id: 7, title: '金閣寺・実測抄', readable: true, extension: 'epub', language: 'ja', sha256: 'ja7777', file_name: 'kinkakuji.epub' };
const bookTxt = { id: 8, title: '先验哲学笔记', readable: true, extension: 'txt', language: 'zh', sha256: 'zh8888', file_name: 'kant.txt' };

const enhancementJa = {
  ok: true,
  book_id: 7,
  chapter_index: 0,
  chapter_title: '第一章 岬と金閣',
  language: 'ja',
  genre: 'literature',
  inline_cues: [
    {
      id: 'cue:0:ja.genitive_agent_patient:gen1',
      kind: 'syntax_trap',
      p_idx: 1,
      surface: '権力者の媚び',
      sentence: 'しかし美しく見えるのは、権力者の媚びを帯びた微笑のせいではなく、上着を脱ぎ捨てた私の内面の執着が風景を異化しているということにほかならない。',
      pattern_key: 'ja.genitive_agent_patient',
      l1: '警惕「権力者の媚び」施受方向',
      l2: '日语「N1のN2」在此指施事侧「权力者流露出的谄笑」，切勿读反为「向权力者献媚」。',
      l3: '全句先否定表层审美归因，后借「異化」揭示主观执念对风景的扭曲。',
      l4: '第一人称不可靠叙述：主人公是否借审美执念回避现实张力？',
    },
    {
      id: 'cue:0:ja.double_neg_equivalence:dn1',
      kind: 'syntax_trap',
      p_idx: 1,
      surface: 'ということにほかならない',
      sentence: 'しかし美しく見えるのは、権力者の媚びを帯びた微笑のせいではなく、上着を脱ぎ捨てた私の内面の執着が風景を異化しているということにほかならない。',
      pattern_key: 'ja.double_neg_equivalence',
      l1: '双重否定强断言：＝「无非正是…」',
      l2: '否定前项后把原因锁死在後句。',
      l3: '',
      l4: '',
    },
  ],
  furigana_cues: [
    { surface: '脱ぎ捨て', lemma: '脱ぎ捨てる', reading: 'ぬぎすて', p_idx: 1, offset: 32, occurrences: [[1, 32]], meaning_known: true },
    { surface: '異化', lemma: '異化', reading: 'いか', p_idx: 1, offset: 50, occurrences: [[1, 50]], meaning_known: true },
  ],
  lookup: {
    '権力者の媚び': {
      target_kind: 'grammar',
      target_key: 'ja.genitive_agent_patient',
      lang: 'ja',
      surface: '権力者の媚び',
      reading: 'けんりょくしゃのこび',
      l1: 'kenryokusha no kobi · 权力者（施事）流露的媚态',
      l2: '日语「N1のN2」在此指施事侧「权力者流露出的谄笑」，切勿读反为「向权力者献媚」。',
      l3: '全句先否定表层审美归因，后借「異化」揭示主观执念对风景的扭曲。',
      l4: '第一人称不可靠叙述：主人公是否借审美执念回避现实张力？',
    },
  },
  concepts: [],
  compile: { status: 'ready', chapter_count: 2 },
};

const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/space/space-books.css">
<style>[hidden]{display:none!important}body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Hiragino Sans","Noto Sans CJK JP",sans-serif}#host{position:relative;height:100vh;display:flex}</style>
<div id="toast-host" popover="manual"></div><div id="host" class="hk-space-root"></div>
<script type="module">
import {createBooksView} from '/static/space/books-view.js';
window.askPayloads = [];
window.shelf = createBooksView({
  onAskNijika: (p) => { window.askPayloads.push(p); },
});
document.querySelector('#host').append(window.shelf.root);
window.addEventListener('keydown', (e) => { if (window.shelf.key(e)) e.preventDefault(); });
</script>`;

await mkdir(shotDir, { recursive: true });
const browser = await launchChromium();
try {
  for (const [width, height] of [[390, 844], [1280, 860]]) {
    const page = await browser.newPage({
      viewport: { width, height },
      reducedMotion: 'reduce',
      hasTouch: width < 640,
      isMobile: width < 640,
    });
    page.setDefaultTimeout(6000);
    const errors = [];
    const feedbackCalls = [];
    const compileCalls = [];
    let requestedTxtEbook = false;
    let requestedTxtRaw = false;
    let enhHttp500 = false;
    let served500Count = 0;
    let currentSpoilerMode = 'protect';
    const seenEnhQueries = [];
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => {
      if (m.type() === 'error') {
        if (enhHttp500 && m.text().includes('500')) return;
        errors.push(`console.error: ${m.text()}`);
      }
    });

    await page.route('**/*', async (route) => {
      const req = route.request();
      const u = new URL(req.url());
      if (u.origin !== origin) return route.abort();
      if (u.pathname === '/fixture') return route.fulfill({ contentType: 'text/html', body: html });
      if (u.pathname === '/api/books/library') return route.fulfill({ json: { books: [bookJa, bookTxt] } });

      if (u.pathname === '/api/books/7/reading' || u.pathname === '/api/books/8/reading') {
        if (req.method() === 'PUT') return route.fulfill({ json: { ok: true } });
        const id = Number(u.pathname.split('/')[3]);
        const book = id === 7 ? bookJa : bookTxt;
        return route.fulfill({
          json: {
            ok: true,
            book,
            state: {},
            highlights: [],
            bookmarks: [],
            cognition_enabled: true,
            spoiler_boundary: {
              book_id: id,
              current_chapter: 0,
              spoiler_mode: 'protect',
              reading_pattern: 'sequential',
              allowed_chapters: [0],
              chapter_count: 2,
              fence_active: true,
            },
          },
        });
      }

      if (u.pathname === '/api/books/7/file') return route.fulfill({ contentType: 'application/epub+zip', body: jaEpub });
      if (u.pathname === '/api/books/8/ebook') {
        requestedTxtEbook = true;
        return route.fulfill({ contentType: 'application/epub+zip', body: txtEpub });
      }
      if (u.pathname === '/api/books/8/file') {
        requestedTxtRaw = true;
        return route.abort();
      }

      if (u.pathname === '/api/books/7/enhancement') {
        seenEnhQueries.push(`${currentSpoilerMode}:${u.search}`);
        if (enhHttp500) { served500Count += 1; return route.fulfill({ status: 500, json: { error: 'boom' } }); }
        const ch = Number(u.searchParams.get('chapter') || '0');
        return route.fulfill({
          json: ch === 0
            ? { ...enhancementJa, spoiler_boundary: { book_id: 7, current_chapter: 0, spoiler_mode: currentSpoilerMode, fence_active: currentSpoilerMode !== 'unlocked' } }
            : { ok: true, book_id: 7, chapter_index: ch, inline_cues: [], furigana_cues: [], lookup: {}, spoiler_boundary: { book_id: 7, current_chapter: 0, spoiler_mode: currentSpoilerMode }, compile: { status: 'ready', chapter_count: 2 } },
        });
      }
      if (u.pathname === '/api/books/8/enhancement') {
        if (enhHttp500) { served500Count += 1; return route.fulfill({ status: 500, json: { error: 'boom' } }); }
        return route.fulfill({ json: { ok: true, book_id: 8, chapter_index: 0, inline_cues: [], furigana_cues: [], lookup: {}, compile: { status: 'ready', chapter_count: 2 } } });
      }
      if (u.pathname === '/api/books/cognition/feedback' && req.method() === 'POST') {
        feedbackCalls.push(req.postDataJSON());
        return route.fulfill({ json: { ok: true, epistemic_role: req.postDataJSON()?.epistemic_role || 'user_view' } });
      }
      if (u.pathname === '/api/books/7/compile' && req.method() === 'POST') {
        const body = req.postDataJSON();
        compileCalls.push(body);
        if (body?.action === 'set_spoiler_mode' && body?.spoiler_mode) currentSpoilerMode = body.spoiler_mode;
        return route.fulfill({ json: { ok: true, spoiler_boundary: { book_id: 7, current_chapter: 0, spoiler_mode: currentSpoilerMode, fence_active: currentSpoilerMode !== 'unlocked' } } });
      }
      if (u.pathname === '/api/books/7/explain' && req.method() === 'POST') {
        return route.fulfill({ json: { ok: true, entry: enhancementJa.lookup['権力者の媚び'] } });
      }
      if (u.pathname === '/api/books/7/lookup' && req.method() === 'POST') {
        const body = req.postDataJSON() || {};
        return route.fulfill({
          json: {
            ok: true,
            source: 'offline_dict',
            entry: {
              target_kind: 'lexicon',
              target_key: body.surface || '異化',
              lang: 'ja',
              surface: body.surface || '異化',
              reading: 'いか',
              pos: '名词',
              jlpt: 'N1',
              senses: ['陌生化，使熟悉之物显得异样疏离', '异化（美学/生物学用法）'],
              l1: 'いか · 陌生化，使熟悉之物显得异样疏离',
              l2: '文学美学语境重「陌生化」，社会哲学中的马克思异化在日语里多作「疎外」。',
              l3: '',
              l4: '',
            },
          },
        });
      }
      if (u.pathname === '/api/books/cognition/profile' && req.method() === 'GET') {
        return route.fulfill({
          json: {
            ok: true,
            dict_status: { ready: true, size_mb: 130.2, ja_entries: 217506, en_entries: 172528, zh_entries: 125565 },
            languages: {
              ja: { tracked_words: 39, kanji_known_reading_gap_count: 2, user_locked: [{ lemma: '初対面', note: '已熟知' }] },
              en: { measured: false, tracked_words: 0, note: '尚未采集足够真实英文阅读样本' },
              zh: { tracked_words: 3 },
            },
            concepts: [{ concept_key: 'kant', label: '康德先验认识论', domain: 'philosophy', tier: 'core_known_nuance_needed' }],
            calibration: [{
              target_kind: 'lexicon',
              lang: 'ja',
              lemma: '権力者',
              reading: 'けんりょくしゃ',
              question: '「権力者」（けんりょくしゃ）读音需要继续轻注音吗？',
              choices: [{ action: 'known_reading', label: '读音记住了' }],
            }],
          },
        });
      }

      if (!u.pathname.startsWith('/static/') || req.method() !== 'GET') return route.abort();
      const ext = u.pathname.split('.').at(-1);
      try {
        return await route.fulfill({
          contentType: mime[ext] || 'application/octet-stream',
          body: await readFile(new URL('../hakoniwa' + u.pathname, import.meta.url)),
        });
      } catch {
        return route.abort();
      }
    });

    await page.goto(`${origin}/fixture#/space/books`);
    await page.getByRole('button', { name: '开始读', exact: true }).waitFor();

    // 1. 打开竖排日语《金閣寺》并验证真原生 <ruby data-hk-furi> + 送り仮名拆分 + 0 CFI 漂移 / 0 页数改变 / 不重复注音
    await page.evaluate(() => { void window.shelf.openBook(7); });
    await page.locator('.bk-loading').waitFor({ state: 'detached' });
    await page.waitForFunction(() => {
      const contents = document.querySelector('foliate-view')?.renderer?.getContents?.() || [];
      const doc = contents[0]?.doc;
      const svg = contents[0]?.overlayer?.element;
      return Boolean(
        svg && svg.querySelectorAll('line').length >= 1
        && doc && doc.querySelectorAll('ruby[data-hk-furi="1"]').length >= 2,
      );
    });

    const beforeMetrics = await page.evaluate(() => {
      const v = document.querySelector('foliate-view');
      const contents = v?.renderer?.getContents?.() || [];
      const doc = contents[0]?.doc;
      const ov = contents[0]?.overlayer;
      const svg = ov?.element;
      const lines = svg ? Array.from(svg.querySelectorAll('line')) : [];
      const hkRubies = doc ? Array.from(doc.querySelectorAll('ruby[data-hk-furi="1"]')) : [];
      const rubyByWord = new Map();
      for (const r of hkRubies) {
        const w = r.getAttribute('data-hk-word') || '';
        const rts = Array.from(r.querySelectorAll('rt')).map((t) => t.textContent);
        const base = Array.from(r.childNodes).filter((n) => n.nodeType === 3).map((n) => n.nodeValue).join('');
        if (!rubyByWord.has(w)) rubyByWord.set(w, { bases: [], rts: [] });
        rubyByWord.get(w).bases.push(base);
        rubyByWord.get(w).rts.push(...rts);
      }
      const rubyWords = Array.from(rubyByWord.entries()).map(([word, info]) => ({ word, ...info }));
      const allRtTexts = hkRubies.flatMap((r) => Array.from(r.querySelectorAll('rt')).map((t) => t.textContent));
      // 验证竖排虚点线严格在字符左侧（不与右侧原书/智能 <ruby> 撞车）
      let cueOnLeft = false;
      if (doc && lines.length) {
        const l0 = lines[0];
        const x1 = parseFloat(l0.getAttribute('x1') || '0');
        const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
        let n;
        while ((n = walker.nextNode())) {
          const i = (n.nodeValue || '').indexOf('権力者の媚び');
          if (i >= 0) {
            const r = doc.createRange();
            r.setStart(n, i); r.setEnd(n, i + 6);
            const br = r.getBoundingClientRect();
            cueOnLeft = x1 < br.left;
            break;
          }
        }
      }
      return {
        vertical: document.querySelector('.bk-reader')?.dataset.vertical,
        cfi: v?.lastLocation?.cfi || '',
        total: v?.lastLocation?.location?.total || 0,
        lines: lines.length,
        hkRubyCount: hkRubies.length,
        rubyWords,
        allRtTexts,
        hasOldSvgFuri: Boolean(svg?.querySelector('g.hk-furi-layer')),
        cueOnLeft,
      };
    });
    assert.equal(beforeMetrics.vertical, '1', `${width}px vertical-rl dataset.vertical=1`);
    assert.ok(beforeMetrics.lines >= 1, `${width}px SVG dotted cue rendered`);
    assert.equal(beforeMetrics.hasOldSvgFuri, false, `${width}px legacy SVG furigana layer must NOT exist`);
    assert.equal(beforeMetrics.hkRubyCount, 3, `${width}px native <ruby data-hk-furi> mounted (脱 + 捨 + 異化)`);
    assert.equal(beforeMetrics.cueOnLeft, true, `${width}px vertical-rl dotted cue must be drawn on LEFT of characters`);
    const okuriRuby = beforeMetrics.rubyWords.find((w) => w.word === '脱ぎ捨て');
    assert.deepEqual(okuriRuby?.bases, ['脱', '捨'], `${width}px okurigana ぎ/て must stay unwrapped outside <ruby>`);
    assert.deepEqual(okuriRuby?.rts, ['ぬ', 'す'], `${width}px okurigana split must ONLY annotate kanji (脱[ぬ]ぎ捨[す]て)`);
    assert.ok(beforeMetrics.allRtTexts.includes('いか'), `${width}px native <rt> いか rendered`);
    assert.ok(!beforeMetrics.allRtTexts.includes('きん') && !beforeMetrics.allRtTexts.includes('きんかく'),
      `${width}px publisher ruby 金閣 must not duplicate`);
    await page.screenshot({ path: `${shotDir}/${width}-ja-vert.png` });

    // 2. 划选 `権力者の媚び` -> 秒开渐进理解卡片 + 逐级展开 L1-L4 + 检查 talkContext()
    const selectRes = await page.evaluate(() => {
      const contents = document.querySelector('foliate-view')?.renderer?.getContents?.() || [];
      const doc = contents[0]?.doc;
      if (!doc) return { ok: false };
      const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT, {
        acceptNode(n) {
          return n.parentElement?.closest('rt, rp') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
        },
      });
      let full = '';
      const segs = [];
      let n;
      while ((n = walker.nextNode())) {
        const s = n.nodeValue || '';
        segs.push({ n, start: full.length, end: full.length + s.length });
        full += s;
      }
      const q = '権力者の媚び';
      const idx = full.indexOf(q);
      if (idx < 0) return { ok: false, full };
      const end = idx + q.length;
      const range = doc.createRange();
      for (const s of segs) {
        if (s.start <= idx && idx < s.end) range.setStart(s.n, idx - s.start);
        if (s.start < end && end <= s.end) { range.setEnd(s.n, end - s.start); break; }
      }
      const sel = doc.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      doc.dispatchEvent(new PointerEvent('pointerup', { bubbles: true }));
      return { ok: true };
    });
    assert.equal(selectRes.ok, true, `${width}px text selection created`);

    const card = page.locator('.bk-cog-card');
    await card.waitFor({ state: 'visible' });
    await card.getByText('权力者（施事）流露的媚态').waitFor();
    await card.getByRole('button', { name: '句法/避坑' }).click();
    await card.getByText('切勿读反为「向权力者献媚」').waitFor();
    await card.getByRole('button', { name: '背景/概念' }).click();
    await card.getByText('揭示主观执念对风景的扭曲').waitFor();
    await card.getByRole('button', { name: '深思' }).click();
    await card.getByText('第一人称不可靠叙述').waitFor();

    const cardBox = await card.boundingBox();
    assert.ok(cardBox && cardBox.x >= 8 && cardBox.x + cardBox.width <= width - 8,
      `${width}px cog-card fits inside viewport: ${JSON.stringify(cardBox)}`);
    assert.ok(!(await card.textContent())?.includes('null'), `${width}px cog-card must not render literal null`);

    const talkCtx = await page.evaluate(() => window.shelf.getTalkContext());
    assert.equal(talkCtx.scope?.area, 'books');
    assert.equal(talkCtx.scope?.object, '7');
    assert.ok((talkCtx.focus_context?.summary || '').includes('権力者の媚び'));
    await page.screenshot({ path: `${shotDir}/${width}-cog-card.png` });

    // 3. 交互反馈：懂了 / 纠正 AI / 记思考（带认识论标签）
    await card.getByRole('button', { name: '懂了（少标）' }).click();
    await card.getByRole('button', { name: '纠正 AI' }).click();
    await card.locator('.bk-cog-inp').fill('我看懂了施事方向');
    await card.getByRole('button', { name: '锁定纠偏' }).click();
    await card.getByRole('button', { name: '记思考' }).click();
    await card.locator('.bk-cog-sel').selectOption('character_view');
    await card.locator('textarea.bk-cog-inp').fill('主角自我美化的说辞');
    await card.getByRole('button', { name: '存进灵感琥珀' }).click();
    await page.waitForFunction(() => true);
    assert.equal(feedbackCalls.length, 3);
    assert.equal(feedbackCalls[0].kind, 'mastered_less');
    assert.equal(feedbackCalls[1].kind, 'correct_ai');
    assert.equal(feedbackCalls[2].kind, 'save_thought');
    assert.equal(feedbackCalls[2].epistemic_role, 'character_view');

    // 关闭卡片再清选区，测直接单击原生 <ruby data-hk-furi> 0ms 弹出查词卡
    await card.getByRole('button', { name: '关闭解析卡片' }).click();
    await card.waitFor({ state: 'hidden' });
    await page.evaluate(() => {
      const doc = document.querySelector('foliate-view')?.renderer?.getContents?.()[0]?.doc;
      doc?.getSelection()?.removeAllRanges();
      const rubyEl = doc?.querySelector('ruby[data-hk-furi="1"][data-hk-word="異化"]');
      rubyEl?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    await card.waitFor({ state: 'visible' });
    await card.locator('.bk-cog-l1').getByText('陌生化，使熟悉之物显得异样疏离').waitFor();
    await card.getByRole('button', { name: '读音我会' }).click();
    await card.getByRole('button', { name: '纠正 AI' }).click();
    await card.getByRole('button', { name: '这条解释讲错了' }).click();
    await card.locator('.bk-cog-inp').fill('这条语境译法偏了');
    await card.getByRole('button', { name: '提交释义纠错' }).click();
    await page.waitForFunction(() => true);
    assert.equal(feedbackCalls.at(-2)?.kind, 'known_reading');
    assert.equal(feedbackCalls.at(-1)?.kind, 'correct_ai');
    assert.equal(feedbackCalls.at(-1)?.correction_kind, 'wrong_explanation');
    await card.getByRole('button', { name: '关闭解析卡片' }).click();
    await card.waitFor({ state: 'hidden' });

    // 打开目录抽屉 -> 切到第 4 页签「认知」验证个人画像与离线词典状态
    await page.getByRole('button', { name: '目录', exact: true }).click();
    await page.locator('.bk-drawer').waitFor({ state: 'visible' });
    await page.locator('.bk-drawer').getByRole('tab', { name: '认知' }).click();
    await page.locator('.bk-drawer').getByText('离线三语词典底座').waitFor();
    await page.locator('.bk-drawer').getByText('康德先验认识论').waitFor();
    await page.screenshot({ path: `${shotDir}/${width}-cognition-drawer.png` });
    await page.locator('.bk-scrim').click({ position: { x: 20, y: 20 } });
    await page.locator('.bk-drawer').waitFor({ state: 'hidden' });

    // 测文内脚注原地气泡
    await page.evaluate(() => {
      const doc = document.querySelector('foliate-view')?.renderer?.getContents?.()[0]?.doc;
      doc?.getSelection()?.removeAllRanges();
      doc?.querySelector('a[href="#fn1"]')?.click();
    });
    const fnPop = page.locator('.bk-footnote-pop');
    await fnPop.waitFor({ state: 'visible' });
    await fnPop.getByText('鹿苑寺舎利殿の通称').waitFor();

    // 4. 一键纯原文（Aa -> 测试融色/动效切换 -> 纯原文 + Alt+A 切换），校验 0 <ruby data-hk-furi> + 0 CFI/页数漂移
    if (await page.locator('.bk-panel').isHidden()) {
      await page.getByRole('button', { name: '排版与主题' }).click();
    }
    await page.locator('.bk-panel').waitFor({ state: 'visible' });
    await page.locator('.bk-panel').getByRole('button', { name: '轻淡' }).click();
    await page.locator('.bk-panel').getByRole('button', { name: '淡入' }).click();
    await page.locator('.bk-panel').getByRole('button', { name: '平推' }).click();
    await page.locator('.bk-panel').getByRole('button', { name: '同原书' }).click();
    await page.locator('.bk-panel').getByRole('button', { name: '纯原文' }).click();
    await page.waitForFunction(() => {
      const c = document.querySelector('foliate-view')?.renderer?.getContents?.()[0];
      const svg = c?.overlayer?.element;
      const doc = c?.doc;
      return Boolean(
        svg && svg.querySelectorAll('line').length === 0
        && doc && doc.querySelectorAll('ruby[data-hk-furi="1"]').length === 0,
      );
    });
    const pureMetrics = await page.evaluate(() => {
      const v = document.querySelector('foliate-view');
      return {
        cfi: v?.lastLocation?.cfi || '',
        total: v?.lastLocation?.location?.total || 0,
      };
    });
    assert.equal(pureMetrics.cfi, beforeMetrics.cfi, `${width}px CFI must be byte-identical in pure mode`);
    assert.equal(pureMetrics.total, beforeMetrics.total, `${width}px page count must be unchanged in pure mode`);

    // Alt+A 切回轻助读，再验证切换防剧透模式后不误吃旧模式缓存
    await page.keyboard.press('Alt+a');
    await page.waitForFunction(() => {
      const c = document.querySelector('foliate-view')?.renderer?.getContents?.()[0];
      return Boolean(c?.overlayer?.element?.querySelectorAll('line').length >= 1 && c?.doc?.querySelectorAll('ruby[data-hk-furi="1"]').length >= 2);
    });
    if (await page.locator('.bk-panel').isHidden()) {
      await page.getByRole('button', { name: '排版与主题' }).click();
    }
    await page.locator('.bk-panel').waitFor({ state: 'visible' });
    await Promise.all([
      page.waitForResponse((r) => r.url().includes('/api/books/7/enhancement?chapter=0')),
      page.locator('.bk-panel').getByRole('button', { name: '允许剧透' }).click(),
    ]);
    await Promise.all([
      page.waitForResponse((r) => r.url().includes('/api/books/7/enhancement?chapter=0')),
      page.locator('.bk-panel').getByRole('button', { name: '防剧透' }).click(),
    ]);
    assert.ok(seenEnhQueries.some((x) => x.startsWith('unlocked:')), `${width}px unlocked spoiler query recorded`);
    assert.ok(seenEnhQueries.filter((x) => x.startsWith('protect:')).length >= 2, `${width}px switching back to protect re-fetches cleanly`);

    // 5. 返回书架 -> 模拟认知增强接口返回 500 时，打开 TXT 书、翻页与选字仍正常阅读不崩溃
    assert.deepEqual(errors, [], `${width}px zero page/console errors before 500 test: ${errors.join('; ')}`);
    await page.getByRole('button', { name: '回到书架' }).click();
    await page.locator('.bk-reader').waitFor({ state: 'detached' });
    enhHttp500 = true;
    const wait500 = page.waitForResponse((r) => r.url().includes('/api/books/8/enhancement') && r.status() === 500);
    await page.evaluate(() => { void window.shelf.openBook(8); });
    await page.locator('.bk-loading').waitFor({ state: 'detached' });
    await page.waitForFunction(() => {
      const doc = document.querySelector('foliate-view')?.renderer?.getContents?.()[0]?.doc;
      return Boolean(doc?.body?.textContent?.includes('先验认识条件'));
    });
    await wait500;
    // 认知接口 500 时仍能翻页及触发普通选区工具条
    await page.keyboard.press('ArrowRight');
    assert.equal(requestedTxtEbook, true, `${width}px TXT book must request /ebook`);
    assert.equal(requestedTxtRaw, false, `${width}px TXT book must not request raw /file for reading`);
    assert.ok(served500Count >= 1, `${width}px expected simulated 500 response on enhancement endpoint`);

    assert.deepEqual(errors, [], `${width}px zero unexpected page/console errors: ${errors.join('; ')}`);
    await page.close();
  }
} finally {
  await browser.close();
}
console.log('books_cognitive_reader_browser OK');
