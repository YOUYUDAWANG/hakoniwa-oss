import test from 'node:test';
import assert from 'node:assert/strict';

// 轻量 DOM 桩，给 lib.js 的 el() 和 music-lyrics.js 在 Node 下跑单元测试
class FakeNode {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.nodeType = this.tagName === '#TEXT' ? 3 : 1;
    this.children = [];
    this.parentNode = null;
    this.attributes = {};
    this.dataset = {};
    this.listeners = new Map();
    this.hidden = false;
    this.disabled = false;
    this._text = '';
    this.scrollTop = 0;
    this.clientHeight = 0;
    this.offsetTop = 0;
    this.scrollCalls = [];
    Object.defineProperty(this, 'textContent', {
      get: () => (this.tagName === '#TEXT' ? this._text : (this._text || this.children.map((c) => c.textContent).join(''))),
      set: (v) => { this._text = String(v ?? ''); this.children = []; },
    });
    const classes = new Set();
    this.classList = {
      add: (...xs) => xs.forEach((x) => x && classes.add(x)),
      remove: (...xs) => xs.forEach((x) => classes.delete(x)),
      toggle: (x, on) => {
        const want = on === undefined ? !classes.has(x) : Boolean(on);
        if (want) classes.add(x); else classes.delete(x);
        return want;
      },
      contains: (x) => classes.has(x),
    };
    Object.defineProperty(this, 'className', {
      get: () => [...classes].join(' '),
      set: (v) => { classes.clear(); String(v || '').split(/\s+/).filter(Boolean).forEach((x) => classes.add(x)); },
    });
  }
  setAttribute(k, v) {
    this.attributes[k] = String(v);
    if (k === 'class') this.className = v;
    else if (k === 'hidden') this.hidden = v !== 'false';
    else if (k === 'disabled') this.disabled = v !== 'false';
  }
  getAttribute(k) { return this.attributes[k] ?? null; }
  append(...kids) {
    for (const k of kids) {
      if (k == null) continue;
      const node = k instanceof FakeNode ? k : Object.assign(new FakeNode('#text'), { textContent: String(k) });
      node.parentNode = this;
      this.children.push(node);
    }
  }
  replaceChildren(...kids) {
    this.children = [];
    this.append(...kids);
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatch(type, event = {}) {
    for (const fn of this.listeners.get(type) || []) fn({ currentTarget: this, target: this, ...event });
  }
  click() { this.dispatch('click'); }
  scrollTo(opts) {
    this.scrollTop = opts.top;
    this.scrollCalls.push(opts);
  }
}

globalThis.Node = FakeNode;
globalThis.document = {
  createElement: (tag) => new FakeNode(tag),
  createTextNode: (txt) => Object.assign(new FakeNode('#text'), { textContent: String(txt) }),
};

const { createLyricsView } = await import('../hakoniwa/static/views/music-lyrics.js');

const SAMPLE_SYNCED = {
  synced: true,
  lines: [
    { t: 0, text: '第一句前奏' },
    { t: 5000, text: '第二句主歌' },
    { t: 12000, text: '第三句副歌' },
    { t: 20000, text: '第四句尾声' },
  ],
};

function layoutLines(scroller, boxH = 240, lineH = 40, gap = 8) {
  scroller.clientHeight = boxH;
  scroller.children.forEach((child, i) => {
    child.offsetTop = i * (lineH + gap);
    child.clientHeight = lineH;
  });
}

test('centers active synced lyric on load (even when paused) and advances smoothly', async () => {
  let pos = 13.2; // 暂停在 13.2 秒，应命中 index=2（12000ms）
  const view = createLyricsView({
    fetchLyrics: async () => SAMPLE_SYNCED,
    getPosition: () => pos,
    reducedMotion: () => false,
  });
  view.scroller.clientHeight = 240;
  // 首次 load 后设置各行几何高度并调 reveal/sync 验证居中数学
  await view.load({ id: 'so1', title: '青春コンプレックス' });
  layoutLines(view.scroller, 240, 40, 10); // index 2: offsetTop=100, lineH=40, boxH=240 -> 100 - 120 + 20 = 0; index 3: offsetTop=150 -> 150 - 120 + 20 = 50
  view.reveal();
  assert.equal(view.scroller.children[2].classList.contains('is-current'), true);
  assert.equal(view.scroller.children[1].classList.contains('is-past'), true);

  pos = 21.0;
  view.sync(pos);
  assert.equal(view.scroller.children[3].classList.contains('is-current'), true);
  assert.equal(view.scroller.scrollTop, 50);
  assert.equal(view.scroller.scrollCalls.at(-1).behavior, 'smooth');
  view.dispose();
});

test('ignores tiny wheel jitter, detaches on >=12px wheel, auto-resumes after inactivity, and resets on song change', async () => {
  let pos = 6.0;
  let seekedTo = null;
  const view = createLyricsView({
    fetchLyrics: async () => SAMPLE_SYNCED,
    getPosition: () => pos,
    onSeek: (s) => { seekedTo = s; },
    autoResumeMs: 40,
    wheelThreshold: 12,
    reducedMotion: () => true,
  });
  await view.load({ id: 'so1' });
  layoutLines(view.scroller, 200, 40, 20);
  view.reveal();
  assert.equal(view.isFollowing(), true);

  // 触控板微小抖动（deltaY=4）不应打断自动跟随
  view.scroller.dispatch('wheel', { deltaY: 4 });
  assert.equal(view.isFollowing(), true);

  // 明显手动滚动（deltaY=36）暂停跟随，出现「回到当前句」按钮
  view.scroller.dispatch('wheel', { deltaY: 36 });
  assert.equal(view.isFollowing(), false);
  const beforeTop = view.scroller.scrollTop;
  pos = 21.0;
  view.sync(pos);
  assert.equal(view.scroller.scrollTop, beforeTop); // 手动浏览时不抢滚动条

  // 停手超过 autoResumeMs 自动恢复跟随并滚到当前句（index 3: offsetTop=180, 180 - 100 + 20 = 100）
  await new Promise((r) => setTimeout(r, 65));
  assert.equal(view.isFollowing(), true);
  assert.equal(view.scroller.scrollTop, 100);

  // 再次手动滚走，然后点按某句跳秒 -> 立即恢复跟随并回调 onSeek
  view.scroller.dispatch('wheel', { deltaY: -40 });
  assert.equal(view.isFollowing(), false);
  view.scroller.children[1].click();
  assert.equal(seekedTo, 5);
  assert.equal(view.isFollowing(), true);

  // 换歌时必须重置 following = true
  view.scroller.dispatch('wheel', { deltaY: 50 });
  assert.equal(view.isFollowing(), false);
  await view.load({ id: 'so2' });
  assert.equal(view.isFollowing(), true);
  view.dispose();
});

test('re-centers active line when container expands height and renders plain lyrics crisply', async () => {
  let mode = 'synced';
  const view = createLyricsView({
    fetchLyrics: async () => (mode === 'synced' ? SAMPLE_SYNCED : { synced: false, lines: [{ t: null, text: '纯文本第一行' }, { t: null, text: '纯文本第二行' }] }),
    getPosition: () => 21.0,
    reducedMotion: () => true,
  });
  // 打开时容器先是隐藏态（clientHeight = 0），随后显露并展开高度
  await view.load({ id: 'so1' });
  assert.equal(view.scroller.scrollCalls.length, 0);
  layoutLines(view.scroller, 200, 40, 20);
  view.sync(21.0); // 容器刚变为可见（0 -> 200），自动补滚居中（180 - 100 + 20 = 100）
  assert.equal(view.scroller.scrollTop, 100);

  // 桌面歌词从常规高度展开到高面板（200 -> 440），同一句也立即按新高度重新居中
  view.scroller.clientHeight = 440; // 180 - 220 + 20 = -20 -> clamp 0
  view.sync(21.0);
  assert.equal(view.scroller.scrollTop, 0);

  // 纯文本歌词：不显示回当前句按钮，显示「纯文本歌词 · 暂无时间轴」说明，正文不置灰禁用
  mode = 'plain';
  await view.load({ id: 'so-plain' });
  assert.equal(view.isSynced(), false);
  assert.equal(view.root.children[0].hidden, false);
  assert.equal(view.scroller.children[0].children.length, 2);
  assert.equal(view.scroller.children[0].children[0].textContent, '纯文本第一行');
  view.dispose();
});

test('renders bilingual translation sub-lines cleanly when provided', async () => {
  const view = createLyricsView({
    fetchLyrics: async () => ({
      synced: true,
      lines: [
        { t: 0, text: '転がる岩、君に朝が降る', sub: '翻滚的岩石，晨光降临于你' },
        { t: 4500, text: '♪' },
      ],
    }),
    getPosition: () => 1.0,
    reducedMotion: () => true,
  });
  await view.load({ id: 'so-bilingual' });
  const first = view.scroller.children[0];
  assert.equal(first.children.length, 2);
  assert.equal(first.children[0].className, 'om-lyric-main');
  assert.equal(first.children[0].textContent, '転がる岩、君に朝が降る');
  assert.equal(first.children[1].className, 'om-lyric-sub');
  assert.equal(first.children[1].textContent, '翻滚的岩石，晨光降临于你');
  // 没有译文的行保持单层文本结构
  assert.equal(view.scroller.children[1].textContent, '♪');
  view.dispose();
});

test('skips blank LRC separator rows so mini player never renders ghost ♪ with duplicated translations', async () => {
  const view = createLyricsView({
    fetchLyrics: async () => ({
      synced: true,
      lines: [
        { t: 1000, text: '夜明けの月が靄の中', sub: '黎明的月光朦朦胧胧' },
        { t: 4800, text: '', sub: '凛冬的寒风让人怀念' },
        { t: 5000, text: '真冬の風が懐かしく', sub: '凛冬的寒风让人怀念' },
        { t: 9000, text: '   ' },
      ],
    }),
    getPosition: () => 5.2,
    reducedMotion: () => true,
  });
  await view.load({ id: 'so-gap-sub' });
  assert.equal(view.scroller.children.length, 2);
  assert.equal(view.scroller.children[0].children[0].textContent, '夜明けの月が靄の中');
  assert.equal(view.scroller.children[1].children[0].textContent, '真冬の風が懐かしく');
  assert.equal(view.scroller.children[1].classList.contains('is-current'), true);
  view.dispose();
});
