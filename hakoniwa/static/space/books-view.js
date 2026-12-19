// 阅读（#/space/books，2026-12-07）：书架 + 全屏阅读器。
// 书架混排书库与漫画。书城只负责找书和加入，读者明确选择打开后再进相应阅读器。
// 每本书的动作（下载原文件 / 推微信读书 / 从书库删除）桌面悬停浮出，触屏收在「⋯」里。点书进 books-reader.js（foliate-js 内核）。
// 唯一的彩色是琥珀：继续读按钮与进度。直达 #/space/books?id=<book_id> 打开那本书。

import { el, api, post, toast, confirmDialog, sheet } from '../lib.js';

const fmtPct = (f) => `${Math.round(Math.max(0, Math.min(1, Number(f) || 0)) * 100)}%`;
const fmtDur = (secs) => {
  const m = Math.round((Number(secs) || 0) / 60);
  if (m < 1) return '';
  if (m < 60) return `${m} 分钟`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} 小时 ${m % 60} 分` : `${h} 小时`;
};
const hueOf = (s) => {
  let h = 0;
  for (const ch of String(s || '')) h = (h * 31 + ch.codePointAt(0)) % 360;
  return h;
};
const IMPORT_ACCEPT = '.epub,.mobi,.azw3,.fb2,.cbz,.pdf,.txt';
const IMPORT_EXTS = new Set(IMPORT_ACCEPT.split(',').map((x) => x.slice(1)));
const coverSrc = (b) => (b.cover_url ? `${b.cover_url}?v=${encodeURIComponent((b.sha256 || '').slice(0, 8) || b.id)}` : '');

function spine(b) {
  // 没封面的书：一块低饱和的纸色书脊，书名居中，作者在下（不造假封面）
  const h = hueOf(b.title);
  return el('div', { class: 'sp-bk-spine', style: `--bk-h:${h}` },
    el('span', { class: 'sp-bk-spine-title' }, b.title || '无题'),
    b.authors ? el('span', { class: 'sp-bk-spine-author' }, b.authors) : null);
}

function coverNode(b, cls = 'sp-bk-cover') {
  const src = coverSrc(b);
  const box = el('div', { class: cls });
  if (!src) { box.append(spine(b)); return box; }
  const img = el('img', { src, alt: '', loading: 'lazy', decoding: 'async', draggable: 'false' });
  img.addEventListener('error', () => { img.remove(); box.append(spine(b)); }, { once: true });
  box.append(img);
  return box;
}

export function createBooksView({ onAskNijika = null, onPresenceChange = () => {}, initialBookId = 0 } = {}) {
  let items = [];
  let sort = (() => { try { return localStorage.getItem('hk.books.sort') === 'added' ? 'added' : 'recent'; } catch { return 'recent'; } })();
  let shownSort = sort;
  const sortLabels = { recent: '最近读', added: '最新加入' };
  let loading = false;
  let loadSeq = 0;
  let disposed = false;
  let shown = true;
  let readVisit = null;
  let reader = null;            // { book, close(), key(e), hasLayer(), dismissLayer(), talkContext() }
  let pendingOpen = Number(initialBookId) || 0;
  let readingIntent = 0;
  let searchSeq = 0;
  let zlibConnected = null;

  const bgImg = el('img', { class: 'sp-bk-bgimg', alt: '', 'aria-hidden': 'true' });
  const stage = el('div', { class: 'sp-bk-stage', 'aria-hidden': 'true' }, bgImg, el('div', { class: 'sp-bk-veil' }));
  const hero = el('section', { class: 'sp-bk-hero', 'aria-label': '继续阅读' });
  const tabs = el('div', { class: 'sp-bk-tabs', role: 'tablist' });
  const searchInput = el('input', {
    class: 'sp-bk-search-input', type: 'search', placeholder: '书名、作者或 ISBN', 'aria-label': '搜索书城',
    enterkeyhint: 'search', autocomplete: 'off', oninput: () => { claimReading(); },
  });
  const searchBox = el('form', { class: 'sp-bk-search', role: 'search', onsubmit: (e) => { e.preventDefault(); void runSearch(); } }, searchInput);
  const fileInput = el('input', { type: 'file', accept: IMPORT_ACCEPT, multiple: true, hidden: true, 'aria-hidden': 'true', tabindex: '-1' });
  fileInput.addEventListener('change', () => { const files = [...fileInput.files]; fileInput.value = ''; void importFiles(files); });
  const importBtn = el('button', { type: 'button', class: 'sp-bk-ghost sp-bk-import', 'aria-label': '导入本地电子书', onclick: () => fileInput.click() }, '导入');
  let comics=[], section='shelf', kind='all', storeExt='all';
  function storeDetail(event) {
    if (event.origin!==location.origin || event.source!==storefront.querySelector('iframe')?.contentWindow) return;
    if (event.data==='manga-detail'||event.data==='manga-catalog') {
      storefront.classList.toggle('expanded',event.data==='manga-detail');
    }
  }
  window.addEventListener('message',storeDetail);
  const localSearch=el('input',{type:'search',class:'sp-bk-search-input',placeholder:'搜索书架','aria-label':'搜索书架',oninput:()=>renderGrid()});
  const library=el('button',{class:'sp-bk-tab',onclick:()=>select('shelf')},'书架');
  const shop=el('button',{class:'sp-bk-tab',onclick:()=>select('books')},'书城');
  const offline=el('button',{title:'本机漫画下载',class:'sp-bk-ghost sp-bk-import',onclick:()=>showComic()},'本机下载');
  const toolbar=el('div',{class:'sp-bk-bar sp-bk-nav'},el('nav',{class:'sp-bk-tabs'},library,shop),
    el('div',{class:'sp-bk-tools'},localSearch,offline,importBtn,fileInput));
  const filters=el('div',{class:'sp-bk-tabs'},...Object.entries({all:'全部',books:'图书',comics:'漫画'}).map(([id,label])=>
    el('button',{class:'sp-bk-tab','data-kind':id,onclick:()=>{kind=id;renderGrid();}},label)));
  let selectedSeries=null, shelfTop=0;
  const seriesInfo=el('span',{class:'sp-bk-hero-meta'});
  const backToShelf=el('button',{class:'sp-bk-tab',onclick:()=>enterSeries(null)},'‹ 返回书架');
  const seriesBar=el('div',{class:'sp-bk-bar sp-bk-nav',hidden:true},backToShelf,seriesInfo);
  function enterSeries(key) {
    if (key) shelfTop=scroller.scrollTop;
    const previous=selectedSeries;
    selectedSeries=key;
    renderHero();
    renderGrid();
    scroller.scrollTop=key?0:shelfTop;
    const target=key?backToShelf:[...grid.querySelectorAll('[data-series]')].find(b=>b.dataset.series===previous);
    target?.focus({preventScroll:true});
  }
  const shelfBar=el('div',{class:'sp-bk-bar'},filters,tabs);
  const storeTabs=el('nav',{class:'sp-bk-tabs'},...['books','comics'].map((id,i)=>
    el('button',{class:'sp-bk-tab','data-section':id,onclick:()=>select(id)},i?'漫画':'图书')));
  const storeExtTabs=el('div',{class:'sp-bk-tabs sp-bk-store-ext'},...[['all','全部'],['epub','EPUB'],['pdf','PDF']].map(([id,label])=>
    el('button',{type:'button',class:'sp-bk-tab','data-ext':id,'aria-pressed':String(id===storeExt),onclick:()=>{
      if(storeExt===id)return;storeExt=id;
      for(const btn of storeExtTabs.children)btn.setAttribute('aria-pressed',String(btn.dataset.ext===storeExt));
      if(searchInput.value.trim())void runSearch();
    }},label)));
  const storeBar=el('div',{class:'sp-bk-bar'},storeTabs,storeExtTabs,searchBox);
  const storefront=el('div',{class:'sp-bk-store'});
  function select(next) {
    const shelf=next==='shelf';
    if (section!==next) claimReading();
    section=next;
    library.setAttribute('aria-selected',String(shelf));
    shop.setAttribute('aria-selected',String(!shelf));
    for(const tab of storeTabs.children) tab.setAttribute('aria-selected',String(tab.dataset.section===next));
    toolbar.lastChild.hidden=hero.hidden=shelfBar.hidden=grid.hidden=!shelf;
    storeBar.hidden=storefront.hidden=shelf;
    storeExtTabs.hidden=searchBox.hidden=results.hidden=next!=='books';
    storefront.classList.remove('expanded');
    storefront.replaceChildren();
    if (next==='comics') {
      storefront.append(el('iframe',{title:'漫画书城',src:'/static/space/books-manga.html?entry=store&theme=dark'}));
    } else if (next==='books') {
      if (!results.childElementCount) suggestions();
      searchInput.focus();
    } else {
      if (root.isConnected) void loadComics();
      renderGrid();
    }
    more.hidden=!shelf||!nextOffset;
    if (!shelf) empty.hidden=true;
    scroller.scrollTop=0;
  }
  function showComic(book,resume=false) {
    const params=new URLSearchParams(book?{entry:'book',id:book.comic.id,title:book.title,lang:book.comic.lang}:{entry:'downloads'});
    if(resume) params.set('resume','1');
    const frame=el('iframe',{title:book?.title||'本机下载',src:'/static/space/books-manga.html?'+params});
    const dialog=el('dialog',{class:'sp-bk-comic'},frame);
    const close=e=>{
      if(e.source===frame.contentWindow&&e.origin===location.origin&&e.data==='close-manga') dialog.close();
    };
    window.addEventListener('message',close);
    dialog.onclose=()=>{window.removeEventListener('message',close);dialog.remove();void loadComics();};
    root.append(dialog);
    dialog.showModal();
  }
  let comicSeq=0;
  async function loadComics() {
    const seq=++comicSeq;
    try {
      const out=await api('/api/books/manga/shelf');
      if (disposed||seq!==comicSeq||!Array.isArray(out?.items)) return;
      comics=out.items.filter(c=>c.pinned??!!c.progress).map(c=>{
        const p=c.progress;
        return {id:'manga-'+c.id,comic:c,title:c.title,readable:true,cover_url:'/api/books/manga/'+c.id+'/cover',
          created_at:c.addedAt?new Date(c.addedAt).toISOString():null,reading:p?{last_read_at:new Date(p.at).toISOString(),fraction:(p.page+1)/p.count,chapter_title:p.chapter.title+' · '+(p.page+1)+' / '+p.count+' 页'}:{}};
      });
      renderHero();renderGrid();
    } catch { /* Keep the last visible shelf when disconnected. */ }
  }
  function combined() {
    if (!comics.length) return items;
    const metric=b=>Date.parse((shownSort==='recent'&&b.reading?.last_read_at)||b.created_at||b.reading?.last_read_at||'')||0;
    return [...comics,...items].sort((a,b)=>metric(b)-metric(a));
  }
  const results = el('div', { class: 'sp-bk-results', hidden: true });
  const grid = el('div', { class: 'sp-bk-grid', role: 'list' });
  let nextOffset = null;
  const more = el('button', { type: 'button', class: 'sp-bk-ghost sp-bk-load-more', hidden: true,
    onclick: () => { if (!loading && nextOffset) void load(nextOffset); } }, '加载更多');
  const empty = el('p', { class: 'sp-bk-empty', role: 'status', hidden: true });
  const scroller = el('div', { class: 'sp-bk-scroll' },
    toolbar,seriesBar,hero,shelfBar,storeBar,storefront,
    results,
    grid,
    more,
    empty);
  const dropHint = el('div', { class: 'sp-bk-drop', 'aria-hidden': 'true' }, el('span', {}, '松手导入书库'));
  const root = el('div', { class: 'sp-bk-posture' }, stage, scroller, dropHint);
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
  root.addEventListener('dragover', (e) => { if (!hasFiles(e) || readVisit) return; e.preventDefault(); root.classList.add('is-dropping'); });
  root.addEventListener('dragleave', (e) => { if (e.target === root || !root.contains(e.relatedTarget)) root.classList.remove('is-dropping'); });
  root.addEventListener('drop', (e) => {
    if (!hasFiles(e) || readVisit) return;
    e.preventDefault();
    root.classList.remove('is-dropping');
    void importFiles([...e.dataTransfer.files]);
  });

  function renderTabs() {
    if (!tabs.childElementCount) tabs.append(...Object.entries(sortLabels).map(([id, label]) => el('button', {
      type: 'button', role: 'tab', class: 'sp-bk-tab', 'data-sort': id,
      onclick: () => {
        if (sort === id) return;
        sort = id;
        void load();
      },
    }, label)));
    for (const tab of tabs.children) tab.setAttribute('aria-selected', String(tab.dataset.sort === shownSort));
  }

  function focusBook() {
    const pool=selectedSeries?items.filter(b=>b.series?.key===selectedSeries).sort(byVolume):combined();
    const read = pool.filter((b) => b.reading?.last_read_at && b.readable)
      .sort((a, b) => String(b.reading.last_read_at).localeCompare(String(a.reading.last_read_at)));
    if (read.length) return read[0];
    const newest=pool.find(b=>b.readable);
    if (!newest?.series) return newest || null;
    return pool.filter(b=>b.readable&&b.series?.key===newest.series.key).sort(byVolume)[0];
  }

  function renderHero() {
    const b = focusBook();
    if (!b) {
      bgImg.classList.remove('is-on');
      hero.replaceChildren(el('div', { class: 'sp-bk-hero-text' },
        el('h1', { class: 'sp-bk-hero-title' }, '书架还空着'),
        el('p', { class: 'sp-bk-hero-meta' }, '去书城找本书，或导入本机文件。')));
      return;
    }
    const r = b.reading || {};
    const started = Boolean(r.last_read_at);
    const src = coverSrc(b);
    if (src) {
      if (bgImg.getAttribute('src') !== src) {
        bgImg.classList.remove('is-on');
        bgImg.onload = () => bgImg.classList.add('is-on');
        bgImg.src = src;
      } else bgImg.classList.add('is-on');
    } else bgImg.classList.remove('is-on');
    const dur = fmtDur(r.total_seconds);
    hero.replaceChildren(
      el('button', { type: 'button', class: 'sp-bk-hero-cover', 'aria-label': `打开《${b.title}》`, onclick: () => b.comic?showComic(b):openBook(b.id) }, coverNode(b, 'sp-bk-cover is-hero')),
      el('div', { class: 'sp-bk-hero-text' },
        el('span', { class: 'sp-bk-kicker' }, selectedSeries ? seriesVolText(b.series) : started ? '继续阅读' : '最新加入'),
        el('h1', { class: 'sp-bk-hero-title' }, selectedSeries ? b.series.title : b.title || '无题'),
        b.authors ? el('p', { class: 'sp-bk-hero-author' }, b.authors) : null,
        started && r.chapter_title ? el('p', { class: 'sp-bk-hero-meta' }, `读到 · ${r.chapter_title}`) : null,
        started ? el('div', { class: 'sp-bk-hero-progress' },
          el('span', { class: 'sp-bk-meter' }, el('i', { style: `width:${fmtPct(r.fraction)}` })),
          el('span', { class: 'sp-bk-num' }, fmtPct(r.fraction)),
          dur ? el('span', { class: 'sp-bk-hero-dur' }, `累计 ${dur}`) : null,
          r.highlights_count ? el('span', { class: 'sp-bk-hero-dur' }, `${r.highlights_count} 条划线`) : null) : null,
        el('div', { class: 'sp-bk-hero-actions' },
          el('button', { type: 'button', class: 'sp-bk-primary', onclick: () => b.comic?showComic(b,started):openBook(b.id) }, started ? '继续读' : '开始读'))));
  }

  async function deleteBook(b) {
    const r = b.reading || {};
    const extra = [r.highlights_count ? `${r.highlights_count} 条划线` : '', r.last_read_at ? '阅读进度' : ''].filter(Boolean).join('、');
    const ok = await confirmDialog(`从书库删除《${b.title || '这本书'}》？`, {
      detail: `箱庭书库里的原文件会删掉${extra ? `，${extra}和书签一起删` : ''}。已推到微信读书的不受影响。`,
      confirm: '删除', destructive: true,
    });
    if (!ok) return;
    try {
      await api(`/api/books/${b.id}`, { method: 'DELETE' });
      items = items.filter((x) => x.id !== b.id);
      renderHero();
      renderGrid();
      toast(`已删除《${b.title || ''}》`);
      void load();
    } catch (err) { toast(err?.message || '没删掉', 'error'); }
  }

  function moreSheet(b) {
    let s = null;
    const act = (label, fn, cls = 'btn') => el('button', { type: 'button', class: cls, onclick: () => { s?.close(); fn(); } }, label);
    const acts = [];
    if (b.download_url) acts.push(act('下载原文件', () => window.open(b.download_url, '_blank', 'noopener')));
    if (b.file_exists) {
      const sent = b.weread_status === 'sent' || b.weread_status === 'already_existed';
      acts.push(act(sent ? '重推微信读书' : '推微信读书', () => void pushWeread(b, sent)));
    }
    acts.push(act('从书库删除', () => void deleteBook(b), 'btn danger'));
    s = sheet(`《${b.title || '无题'}》`, el('p', { class: 'sp-bk-sheet-meta' }, [b.authors, (b.extension || '').toUpperCase()].filter(Boolean).join(' · ')), { actions: acts });
  }

  async function pushWeread(b, sent, btn = null) {
    if (btn) btn.disabled = true;
    try {
      await post(`/api/books/${b.id}/weread`, sent ? { force: true } : {});
      toast('已推到微信读书书架');
      void load();
    } catch (err) {
      toast(err?.message || '推送微信读书没成', 'error');
    } finally { if (btn) btn.disabled = false; }
  }

  async function importFiles(files) {
    const list = (files || []).filter(Boolean);
    if (!list.length) return;
    const intent = claimReading();
    let lastReadable = null;
    for (const f of list) {
      const ext = String(f.name || '').split('.').pop().toLowerCase();
      if (!IMPORT_EXTS.has(ext)) { toast(`《${f.name}》不是电子书格式（EPUB / MOBI / AZW3 / FB2 / CBZ / PDF / TXT）`, 'error'); continue; }
      importBtn.disabled = true;
      importBtn.textContent = '导入中…';
      try {
        const form = new FormData();
        form.append('file', f, f.name);
        const r = await fetch('/api/books/upload', { method: 'POST', credentials: 'same-origin', body: form, headers: { Accept: 'application/json' } });
        let data = null;
        try { data = await r.json(); } catch { data = null; }
        if (!r.ok) throw new Error(r.status === 413 ? `《${f.name}》太大，传不上去` : (data?.detail || `导入没成（${r.status}）`));
        const book = data?.book || {};
        toast(data?.reused ? `书库里已有《${book.title || f.name}》` : `已导入《${book.title || f.name}》`);
        if (book.readable && Number(book.id)) lastReadable = book;
      } catch (err) {
        toast(err?.message || '导入没成', 'error');
      } finally {
        importBtn.disabled = false;
        importBtn.textContent = '导入';
      }
    }
    await finishAcquisition(list.length === 1 ? lastReadable : null, intent);
  }

  function bookActions(b) {
    const acts = [];
    if (b.download_url) {
      acts.push(el('a', { class: 'sp-bk-act', href: b.download_url, download: b.file_name || '', 'aria-label': '下载原文件', onclick: (e) => e.stopPropagation() }, '下载'));
    }
    if (b.file_exists) {
      const sent = b.weread_status === 'sent' || b.weread_status === 'already_existed';
      acts.push(el('button', {
        type: 'button', class: 'sp-bk-act', 'aria-label': sent ? '重推到微信读书' : '推到微信读书',
        onclick: (e) => { e.stopPropagation(); void pushWeread(b, sent, e.currentTarget); },
      }, sent ? '重推微信读书' : '推微信读书'));
    }
    acts.push(el('button', {
      type: 'button', class: 'sp-bk-act', 'aria-label': `从书库删除《${b.title || ''}》`,
      onclick: (e) => { e.stopPropagation(); void deleteBook(b); },
    }, '删除'));
    return el('div', { class: 'sp-bk-acts' }, ...acts);
  }

  const isComicBook = (b) => Boolean(b.comic || String(b.extension || '').toLowerCase() === 'cbz');
  const seriesVolOrder = (b) => {
    const n = Number(b?.series?.label);
    return Number.isFinite(n) ? n : (b?.series?.volume || 0);
  };
  const seriesVolText = (s) => s?.label ? (/^\d+(?:\.\d+)?$/.test(s.label) ? `第 ${s.label} 卷` : s.label) : `第 ${s?.volume || 1} 卷`;
  function byVolume(a,b) { return seriesVolOrder(a)-seriesVolOrder(b); }

  function seriesTile(volumes) {
    const {key,title}=volumes[0].series;
    const count=volumes.length;
    const stack=volumes.slice(0,3).map(b=>coverNode(b)).reverse();
    return el('article',{class:'sp-bk-item',role:'listitem'},
      el('button',{class:'sp-bk-item-open sp-bk-stack','data-series':key,
        'aria-label':'合集《'+title+'》，共 '+count+' 册',onclick:()=>enterSeries(key)},...stack),
      el('div',{class:'sp-bk-item-title'},title),
      el('div',{class:'sp-bk-item-meta'},'合集 · '+count+' 册'));
  }

  function renderGrid() {
    for (const tab of filters.children) tab.setAttribute('aria-selected',String(tab.dataset.kind===kind));
    const q=localSearch.value.trim().toLowerCase();
    const visible=combined().filter(b=>(kind==='all'||(kind==='comics')===isComicBook(b))&&
      (!q||[b.title,b.authors].join(' ').toLowerCase().includes(q)));
    const groups=new Map();
    for (const book of visible) {
      if (!book.series) continue;
      const key=book.series.key;
      if (!groups.has(key)) groups.set(key,[]);
      groups.get(key).push(book);
    }
    for (const [key,volumes] of groups) {
      if (new Set(volumes.map(v=>v.series.volume)).size<2) groups.delete(key);
      else volumes.sort(byVolume);
    }
    const volumes=groups.get(selectedSeries);
    if (selectedSeries&&!volumes) {selectedSeries=null;renderHero();}
    toolbar.hidden=!!volumes;
    seriesBar.hidden=!volumes;
    shelfBar.hidden=section!=='shelf'||!!volumes;
    more.hidden=section!=='shelf'||!!volumes||!nextOffset;
    if (volumes) seriesInfo.textContent='共 '+volumes.length+' 册';
    const seen=new Set();
    const rows=volumes||visible.filter(b=>{
      const key=b.series?.key;
      if (!groups.has(key)) return true;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    grid.replaceChildren(...rows.map((b) => {
      if (!volumes&&groups.has(b.series?.key)) return seriesTile(groups.get(b.series.key));
      const r = b.reading || {};
      const frac = Number(r.fraction) || 0;
      const meta = [];
      if (b.comic) meta.push(r.chapter_title||"漫画 · 未读");
      else if (!b.readable) meta.push(`${(b.extension || '').toUpperCase() || '文件'} · 下载后读`);
      else if (r.last_read_at) meta.push(fmtPct(frac));
      else meta.push('未读');
      if (r.highlights_count) meta.push(`${r.highlights_count} 划线`);
      const open = () => b.comic?showComic(b):(b.readable ? openBook(b.id) : (b.download_url ? window.open(b.download_url, '_blank', 'noopener') : toast('本地文件已不在了', 'error')));
      return el('article', { class: 'sp-bk-item', role: 'listitem', 'data-book-id': b.id },
        el('button', { type: 'button', class: 'sp-bk-item-open', 'aria-label': `打开《${b.title}》`, onclick: open },
          coverNode(b),
          frac > 0 ? el('span', { class: 'sp-bk-item-meter' }, el('i', { style: `width:${fmtPct(frac)}` })) : null),
        b.comic?null:bookActions(b),
        b.comic?null:el('button', { type: 'button', class: 'sp-bk-more', 'aria-label': `《${b.title || ''}》的更多操作`, onclick: (e) => { e.stopPropagation(); moreSheet(b); } }, '⋯'),
        el('div', { class: 'sp-bk-item-title' }, volumes?seriesVolText(b.series):b.title || '无题'),
        el('div', { class: 'sp-bk-item-meta' },
          !volumes&&b.authors ? el('span', { class: 'sp-bk-item-author' }, b.authors) : null,
          el('span', { class: 'sp-bk-num' }, meta.join(' · '))));
    }));
    empty.hidden = section!=='shelf'||visible.length>0||(!q&&kind==='all');
    empty.textContent='没有符合条件的作品';
  }

  async function load(offset = 0) {
    if (disposed) return;
    const seq = ++loadSeq;          // 后发的一次为准（下载完立刻重取时，不被前一次还在路上的结果盖掉）
    const requestedSort = sort;
    if (requestedSort !== shownSort) tabs.setAttribute('aria-busy', 'true');
    else tabs.removeAttribute('aria-busy');
    loading = true;
    more.disabled = true;
    try {
      const data = await api(`/api/books/library?sort=${requestedSort}&limit=200${offset ? `&offset=${offset}` : ''}`);
      if (seq !== loadSeq) return;
      if (!Array.isArray(data?.books)) throw new Error('书架没有返回可读取的列表');
      if (shownSort !== requestedSort) {
        shownSort = requestedSort;
        try { localStorage.setItem('hk.books.sort', shownSort); } catch { /* ignore */ }
        renderTabs();
      }
      nextOffset = data.next_offset;
      more.hidden = section!=='shelf'||!nextOffset;
      if (offset) {
        const seen = new Set(items.map(b => b.id));
        const additions = data.books.filter(b => !seen.has(b.id));
        items.push(...additions);
        renderGrid();
      } else {
        items = data.books;
        renderHero();
        renderGrid();
      }
      if (shown && pendingOpen) {
        const want = pendingOpen;
        pendingOpen = 0;
        void openBook(want);
      }
    } catch (err) {
      if (seq !== loadSeq) return;
      sort = shownSort;
      empty.hidden = false;
      empty.textContent = requestedSort !== shownSort && items.length
        ? `没换成，仍按「${sortLabels[shownSort]}」显示。可以再试一次。`
        : `书架读不到：${err?.message || '请求没成'}`;
    } finally {
      if (seq === loadSeq) {
        loading = false;
        more.disabled = false;
        tabs.removeAttribute('aria-busy');
      }
    }
  }

  // Books always arrive on the shelf. Opening a reader belongs to the
  // user's latest action, not to whichever transfer happened to finish.
  async function finishAcquisition(book, intent) {
    await load();
    if (book?.id && shown && !disposed && readingIntent === intent) void openBook(book.id, book);
  }

  function claimReading() {
    pendingOpen = 0;
    return ++readingIntent;
  }

  function suggestions() {
    results.replaceChildren(el('div',{class:'sp-bk-suggestions'},...['夏目漱石','鲁迅','芥川龙之介','中国文学','日本文学','艺术史','自然科学','哲学'].map(q=>
      el('button',{class:'sp-bk-ghost',onclick:()=>{searchInput.value=q;void runSearch();}},q))));
  }
  function closeSearch() {
    claimReading();
    searchSeq++;
    searchInput.value = '';
    suggestions();
  }

  const acquired = new Map();
  function searchResult(it) {
    const jacket=el('div',{class:'sp-bk-result-cover'},spine({title:it.title}));
    if (it.cover?.startsWith('https://')) {
      jacket.append(el('img',{src:it.cover,alt:'',loading:'lazy',referrerpolicy:'no-referrer',onerror:e=>e.target.remove()}));
    }
    return el('li', { class: 'sp-bk-result' },
      jacket,
      el('div', { class: 'sp-bk-result-main' },
        el('span', { class: 'sp-bk-result-title' }, it.title || '无题'),
        el('span', { class: 'sp-bk-result-meta' }, [it.authors_text, it.year, (it.extension || '').toUpperCase(), it.size].filter(Boolean).join(' · '))),
      el('button', {
        type: 'button', class: 'sp-bk-ghost',
        onclick: async (e) => {
          const btn = e.currentTarget;
          const downloaded=acquired.get(it.ref);
          if (downloaded) { void openBook(downloaded.id, downloaded); return; }
          claimReading();
          btn.disabled = true;
          btn.textContent = '下载中…';
          try {
            const out = await post('/api/books/download', {
              ref: it.ref, send_to_weread: false, title: it.title, authors: it.authors_text,
              extension: it.extension, year: it.year, language: it.language,
            });
            const book = out?.book;
            if (!Number(book?.id)) throw new Error('下载回执缺少书籍信息，可以重试。');
            acquired.set(it.ref,book);
            btn.textContent = '打开';
            btn.disabled = false;
            toast(out?.reused ? '书库里已有这本' : '已下载到箱庭书库');
            await load();
          } catch (err) {
            toast(err?.message || '下载没成', 'error');
            btn.disabled = false;
            btn.textContent = '加入书架';
          }
        },
      }, acquired.has(it.ref)?'打开':'加入书架'));
  }

  async function runSearch() {
    claimReading();
    const q = searchInput.value.trim();
    const seq = ++searchSeq;
    if (!q) { suggestions(); return; }
    results.hidden = false;
    results.replaceChildren(el('p', { class: 'sp-bk-results-note' }, '正在搜…'));
    if (zlibConnected === null) {
      try { zlibConnected = Boolean((await api('/api/books/status?live=0'))?.zlibrary?.connected); } catch { zlibConnected = null; }
    }
    try {
      const extParam = storeExt === 'all' ? '' : `&ext=${encodeURIComponent(storeExt)}`;
      const data = await api(`/api/books/search?q=${encodeURIComponent(q)}${extParam}&count=12`);
      if (seq !== searchSeq) return;
      const list = Array.isArray(data?.books) ? data.books : [];
      if (!list.length) { results.replaceChildren(el('p', { class: 'sp-bk-results-note' }, `没搜到${storeExt === 'all' ? '' : ` ${storeExt.toUpperCase()} 版本`}，换个书名或作者试试。`)); return; }
      results.replaceChildren(
        el('div', { class: 'sp-bk-results-head' },
          el('span', {}, `「${q}」· ${list.length} 本`),
          el('button', { type: 'button', class: 'sp-bk-link', onclick: closeSearch }, '收起')),
        el('ul', { class: 'sp-bk-results-list' }, ...list.map(searchResult)));
    } catch (err) {
      if (seq !== searchSeq) return;
      const needLogin = err?.status === 401 || zlibConnected === false;
      results.replaceChildren(el('p', { class: 'sp-bk-results-note' },
        needLogin ? '还没连上 Z-Library：' : `搜书没成：${err?.message || ''}`,
        needLogin ? el('a', { class: 'sp-bk-link', href: '#/space/settings?tab=connections' }, '去设置里登录') : null));
    }
  }

  function abandonReader() {
    const current = readVisit;
    const old = reader;
    readVisit = null;
    reader = null;
    current?.controller.abort();
    old?.close?.({ silent: true });
  }

  function returnToShelf(saved = null) {
    claimReading();
    abandonReader();
    syncHash(0);
    onPresenceChange({ label: '阅读' });
    if (saved) void saved.then(load, load);
    else void load();
  }

  async function openBook(id, acquired = null) {
    const bid = Number(id) || 0;
    if (disposed || !shown || !bid) return;
    claimReading();
    if (readVisit?.id === bid) return;
    abandonReader();
    const visit = { id: bid, controller: new AbortController() };
    readVisit = visit;
    const meta = items.find((b) => b.id === bid) || acquired || { id: bid, title: '' };
    syncHash(bid);
    try {
      const mod = await import('./books-reader.js');
      if (readVisit !== visit) return;
      const opened = await mod.openReader({
        book: meta,
        host: root.closest('.hk-space-root') || document.body,
        onAskNijika,
        onPresenceChange,
        signal: visit.controller.signal,
        onClose: (saved) => { if (readVisit === visit) returnToShelf(saved); },
        onOpenBook: (nextBook) => { if (nextBook?.id) void openBook(nextBook.id, nextBook); },
      });
      if (readVisit !== visit) {
        opened?.close?.({ silent: true });
        return;
      }
      reader = opened;
    } catch (err) {
      if (readVisit !== visit) return;
      returnToShelf();
      toast(err?.message || '这本书打不开', 'error');
    }
  }

  function syncHash(bid) {
    try {
      const h = bid ? `#/space/books?id=${bid}` : '#/space/books';
      if ((location.hash || '').startsWith('#/space/books') && location.hash !== h) history.replaceState(history.state, '', h);
    } catch { /* ignore */ }
  }

  renderTabs();
  select('shelf');
  void loadComics();
  void load();

  return {
    root,
    reveal(extra = {}) {
      shown = true;
      const want = Number(extra?.bookId || extra?.id || 0);
      if (want) {
        if (items.length) void openBook(want);
        else { claimReading(); pendingOpen = want; }
      }
      if (!readVisit) onPresenceChange({ label: '阅读' });
      if (!loading && items.length) void load();
      if (section==='shelf'&&!loading) void loadComics();
    },
    conceal() { shown = false; claimReading(); abandonReader(); },
    openBook,
    key(e) { return reader?.key?.(e) || false; },
    hasBackLayer() { return Boolean(readVisit || selectedSeries) || section!=='shelf'; },
    dismissBackLayer() {
      if (readVisit) {
        if (reader) { if (!reader.dismissLayer()) reader.close(); }
        else returnToShelf();
        return true;
      }
      if (selectedSeries) {enterSeries(null);return true;}
      if (section!=='shelf') { select('shelf'); return true; }
      return false;
    },
    getTalkContext() {
      const ctx = reader?.talkContext?.();
      if (ctx) return ctx;
      const b = focusBook();
      return b
        ? { area: '阅读', title: `《${b.title}》`, context: `书架；最近在读《${b.title}》${b.reading?.chapter_title ? `，读到「${b.reading.chapter_title}」` : ''}，进度 ${fmtPct(b.reading?.fraction)}`, scope: { area: 'books', object: String(b.id) } }
        : { area: '阅读', title: '阅读', scope: { area: 'books', object: '' } };
    },
    destroy() { window.removeEventListener('message',storeDetail); disposed = true; loadSeq += 1; searchSeq += 1; abandonReader(); },
  };
}
