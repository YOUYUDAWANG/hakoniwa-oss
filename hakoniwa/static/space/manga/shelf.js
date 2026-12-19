'use strict';
const $ = s => document.querySelector(s);
const main = $('main'), detail = $('#detail'), reader = $('#reader'), search = $('input');
const route=new URLSearchParams(location.search);
const entry=document.body.dataset.entry||route.get('entry');
if(route.get('theme')==='dark') document.documentElement.style.colorScheme='dark';
const sources = {copy:'拷贝漫画', zh:'哔哩哔哩漫画', ja:'カドコミ'};
const root = '/api/books/manga/';
const paths = {
  download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  trash:'M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
  back:'M15 5l-7 7 7 7', next:'M9 5l7 7-7 7', close:'M6 6l12 12M6 18L18 6',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
  plus:'M5 12h14M12 5v14', check:'M4 12l5 5 11-11',
  toc:'M8 6h13M8 12h13M8 18h13M3 6h.5M3 12h.5M3 18h.5',
  mark:'M6 21V5q0-2 2-2h8q2 0 2 2v16l-6-4z',
  controls:'M3 7h5m4 0h9M3 17h9m4 0h5M8 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M12 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  zoom:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6M6.5 10h7M10 6.5v7',
  book:'M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
  sort:'M7 4v16m-4-4 4 4 4-4M17 20V4m-4 4 4-4 4 4',
  grid:'M3 3h7v8H3zM14 3h7v8h-7zM3 15h7v6H3zM14 15h7v6h-7z',
};
function icon(key) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 24 24');
  svg.setAttribute('aria-hidden','true');
  const path = document.createElementNS(svg.namespaceURI,'path');
  path.setAttribute('d',paths[key]);
  svg.append(path);
  return svg;
}
function el(tag,cls,...children) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.append(...children.filter(x=>x!=null));
  return e;
}
function button(label,action,cls='',symbol='') {
  const e=el('button',cls);
  if (symbol) e.append(icon(symbol));
  if (!cls.includes('iconOnly')) e.append(label);
  e.setAttribute('aria-label',label);
  e.onclick=action;
  return e;
}
function pressed(btn,value) { btn.setAttribute('aria-pressed',String(value)); return btn; }
let timeout;
function notice(text) {
  const n=$('#notice');
  n.textContent=text;
  n.showPopover();
  clearTimeout(timeout);
  timeout=setTimeout(()=>n.hidePopover(),2200);
}
function loadLocal(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
function remember(key,value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private window */ }
}
async function get(path,signal) {
  const r=await fetch(root+path,{signal,cache:path==='shelf'?'no-store':'default'});
  if (!r.ok) throw Error('读取失败');
  return r.json();
}
function retry(box,action,text='暂时无法加载') {
  box.replaceChildren(el('div','empty',text,button('重试',action,'link')));
}
const books = new Map();
const localKey='hk.manga.library.v2';
for (const b of loadLocal(localKey,[])) books.set(b.id,b);
const old=loadLocal('hk.manga.last',null);
if (!books.size && old?.book && old.chapter) {
  books.set(old.book.id,{...old.book,lang:old.lang,progress:{chapter:old.chapter,page:old.page,at:1}});
}
function storeBooks() { remember(localKey,Array.from(books.values())); }
const queueKey='hk.manga.pending.v1';
const queue=new Map(loadLocal(queueKey,[]));
let sending,revision=0;
function save(book,action,values) {
  const {id,title,lang}=book;
  books.set(id,book);
  storeBooks();
  const key=id+'/'+action+(action==='mark'?'/'+values.chapter.id+'/'+values.page:'');
  queue.set(key,{id,title,lang,action,...values});
  remember(queueKey,[...queue]);
  revision++;
  flush();
}
function flush() {
  if (sending) return sending;
  if (!queue.size || !navigator.onLine) return;
  const bridge=window.webkit?.messageHandlers?.saveManga;
  sending=(async()=>{
    while (queue.size) {
      const [key,data]=queue.entries().next().value;
      if (bridge) await bridge.postMessage(data);
      else {
        const response=await fetch(root+'shelf/'+data.id,{
          method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data),keepalive:true,
          signal:AbortSignal.timeout(8000),
        });
        if (!response.ok) throw Error();
      }
      if (queue.get(key)===data) queue.delete(key);
      remember(queueKey,[...queue]);
    }
  })().catch(()=>notice('已保存在本机 · 联网后同步')).finally(()=>{sending=null;});
  return sending;
}
let syncing;
function syncShelf() {
  if (!navigator.onLine) return;
  if (syncing) return syncing;
  syncing=(async()=>{
    await flush();
    const version=revision;
    const {items}=await get('shelf',AbortSignal.timeout(3500));
    if (version!==revision) return;
    for (const b of items) {
      const local=books.get(b.id);
      if (!local) {books.set(b.id,b);continue;}
      if ((local.progress?.at||0)>(b.progress?.at||0)) {
        b.progress=local.progress; b.positions={...b.positions,...local.positions};
      }
      for (const op of queue.values()) {
        if (op.id!==b.id) continue;
        if (op.action==='pin') b.pinned=op.enabled;
        if (op.action==='mark') {
          const key=op.chapter.id+'-'+op.page;
          if (op.enabled) (b.marks??={})[key]=local.marks[key];
          else delete b.marks?.[key];
        }
      }
      Object.assign(local,b);
    }
    storeBooks();
    return true;
  })().catch(()=>false).finally(()=>{syncing=null;});
  return syncing;
}
function cover(book) {
  const img=el('img');
  img.alt=''; img.loading='lazy'; img.decoding='async';
  img.onerror=()=>img.remove();
  img.src=root+book.id+'/cover';
  return el('span','cover',el('span','fallback',book.title),img);
}
function pct(pos) { return pos?.count ? Math.min(100,Math.round(100*(pos.page+1)/pos.count)) : 0; }
function positionText(p) {
  return p.chapter.title+' · '+(p.page+1)+(p.count?' / '+p.count:'')+' 页';
}
function card(b) {
  const p=b.progress;
  const c=button(b.title,()=>showDetail(b),'card');
  c.dataset.book=b.id;
  c.replaceChildren(cover(b),el('strong','',b.title));
  if (p) c.append(el('small','',positionText(p)));
  return c;
}
let source=loadLocal('hk.manga.source',old?.lang);
if (!Object.hasOwn(sources,source)) source='copy';
let onShelf=false, catalogController, lastQuery='', detailController;
function screen(shelf) {
  catalogController?.abort();
  onShelf=shelf;
  pressed($('#library'),shelf); pressed($('#discover'),!shelf);
  search.placeholder=shelf?'搜索书架':'搜索漫画';
  main.scrollTop=0;
  const body=el('section','inner');
  main.replaceChildren(body);
  return body;
}
function recentBooks() {
  return [...books.values()].filter(b=>b.progress).sort((a,b)=>b.progress.at-a.progress.at);
}
function library(query='') {
  const body=screen(true);
  const recent=recentBooks(), current=recent[0];
  const pinned=[...books.values()].filter(b=>b.pinned);
  const group=(title,list)=>{
    if (list.length) body.append(el('h2','',title),el('div','grid',...list.map(card)));
  };
  if (query) {
    const results=[...books.values()].filter(b=>b.title.toLowerCase().includes(query.toLowerCase()));
    group('搜索结果',results);
    body.append(button('在图源中搜索「'+query+'」',()=>discover(query),'link'));
    return;
  }
  if (current) {
    const pos=current.progress;
    const bar=el('progress');bar.max=100;bar.value=pct(pos);
    const thumb=button(current.title,()=>showDetail(current),'heroCover');
    thumb.replaceChildren(cover(current));
    const hero=el('div','hero featured',thumb,el('div','lead',
      el('small','eyebrow',current.pinned?'已收藏 · 正在读':'正在读'),el('h1','',current.title),
      el('small','',positionText(pos)),bar,
      el('div','row',button('继续阅读',()=>showDetail(current,true),'primary','book'),
        button('目录',()=>showDetail(current),'soft','toc'))));
    hero.style.setProperty('--cover','url("'+root+current.id+'/cover")');
    body.append(hero);
  }
  group('已收藏',pinned.filter(b=>b!==current));
  group('最近阅读',recent.filter(b=>b!==current&&!b.pinned));
  if (!pinned.some(b=>b!==current) && recent.length<=1) {
    body.append(el('div','empty',current?null:icon('book'),current?null:'书架还没有漫画',button('发现漫画',()=>discover(),'link','next')));
  }
}
function discover(query='') {
  lastQuery=query;
  search.value=query;
  const body=screen(false);
  const tabs=el('nav','sources');
  for (const [key,name] of Object.entries(sources)) {
    tabs.append(pressed(button(name,()=>{
      source=key;remember('hk.manga.source',key);discover(query);
    }),source===key));
  }
  const grid=el('div','grid'), foot=el('div','foot');
  body.append(el('div','heading',el('h1','',query?'搜索结果':'发现'),tabs),grid,foot);
  catalogController=new AbortController();
  const {signal}=catalogController;
  async function load(page) {
    foot.replaceChildren(el('span','loading','加载中…'));
    try {
      const data=await get('catalog/'+source+'/'+page+'?q='+encodeURIComponent(query),signal);
      if (signal.aborted) return;
      for (const item of data.items) grid.append(card(books.get(item.id) || {...item,lang:source}));
      foot.replaceChildren();
      if (!grid.childElementCount) foot.append('没有找到作品，试试其他图源或书名');
      if (data.more && data.items.length) foot.append(button('显示更多',()=>load(page+1),'soft'));
    } catch { if (!signal.aborted) retry(foot,()=>load(page)); }
  }
  load(1);
}
function chapterGroup(c) {
  if (/^(其他系列|番外|特典)|附[錄录]|附圖|附图|特典/.test(c.title)) return '番外';
  if (/单行本|單行本|第?\d+\s*卷/.test(c.title)) return '单行本';
  return '连载';
}
function showDetail(book,resume=false) {
  detailController?.abort();
  detailController=new AbortController();
  const {signal}=detailController;
  const pin=button('',()=>{
    book.pinned=!book.pinned;
    save(book,'pin',{enabled:book.pinned});
    if (entry) notice(book.pinned?'已加入书架':'已从书架移除');
    renderPin();
  },'soft');
  function renderPin() {
    const label=entry?(book.pinned?'已在书架':'加入书架'):(book.pinned?'已收藏':'收藏');
    pin.replaceChildren(icon(book.pinned?'check':'plus'),label);
    pin.setAttribute('aria-label',label);
    pressed(pin,!!book.pinned);
  }
  renderPin();
  const start=button('开始阅读',null,'primary','book');
  start.disabled=true;
  const info=el('small','',sources[book.lang]);
  const author=el('small','author'), description=el('p','synopsis');
  get(book.id+'/info',signal).then(meta=>{
    author.textContent=[meta.author,({COMPLETED:'已完结',ONGOING:'连载中'})[meta.status]].filter(Boolean).join(' · ');
    description.textContent=meta.description?.trim()||'';
  }).catch(()=>{});
  const body=el('section','inner detailBody');
  const close=button('返回',()=>detail.close(),'link','back');
  const status=el('div','foot','正在获取目录…');
  body.append(el('div','hero',cover(book),el('div','lead',info,el('h1','',book.title),author,el('div','row',start,pin))),description,status);
  const getFiles=button('下载',null,'link download','download');
  getFiles.disabled=true;
  detail.replaceChildren(el('header','detailBar',close,getFiles),body);
  function expandStore(expand) {
    if (entry!=='store') return;
    if (window.webkit?.messageHandlers?.mangaDetail) window.webkit.messageHandlers.mangaDetail.postMessage(expand);
    else parent.postMessage(expand?'manga-detail':'manga-catalog',location.origin);
  }
  if (!detail.open) detail.showModal();
  expandStore(true);
  detail.scrollTop=0;
  detail.onclose=()=>{
    $('#notice').hidePopover();
    detailController.abort();
    expandStore(false);
    if (entry==='book') {$('#exit').click();return;}
    if (onShelf) {const top=main.scrollTop;library(search.value.trim());main.scrollTop=top;}
    else {
      const previous=main.querySelectorAll('.card');
      for (const c of previous) if (Number(c.dataset.book)===book.id) c.replaceWith(card(book));
    }
  };
  async function load() {
    status.replaceChildren('正在获取目录…');
    let items;
    const local=downloaded(book);
    try {
      if (!navigator.onLine && local.length) throw Error();
      [{items}]=await Promise.all([get(book.id+'/chapters',signal),syncShelf()]);
    } catch {
      if (signal.aborted) return;
      if (!local.length) {retry(status,load,'目录暂时无法加载');return;}
      items=local.map(e=>e.chapter).sort((a,b)=>a.id-b.id);
      notice('当前仅显示已下载章节');
    }
    getFiles.disabled=false;
    getFiles.onclick=()=>showDownloads(book,items);
    if (signal.aborted) return;
    if (books.has(book.id)) book=books.get(book.id);
    renderPin();
    if (!items.length) { status.textContent='暂无可读章节';return; }
    const groups=new Map();
    for(const name of ['单行本','连载','番外']) {
      const list=items.filter(c=>chapterGroup(c)===name);
      if (list.length) groups.set(name,list);
    }
    const primary=[...groups.values()].flat().find(c=>!c.locked);
    let reversed=false;
    let selected=chapterGroup(items.find(c=>c.id===book.progress?.chapter.id)||primary||items[0]);
    const tabs=el('nav','sources'), list=el('div','chapters');
    const sort=button('倒序排列',()=>{reversed=!reversed;render();},'iconOnly','sort');
    status.replaceWith(el('div','chapterBar',tabs,sort),list);
    function open(chapter,page) {
      if (!chapter || chapter.locked) return;
      const series=groups.get(chapterGroup(chapter));
      const last=book.positions?.[chapter.id];
      const target=page ?? (book.progress?.chapter.id===chapter.id ? book.progress.page : last && last[0]+1<last[1]?last[0]:0);
      openReader(book,series,chapter,target,()=>{
        if (selected!=='书签') selected=chapterGroup(book.progress?.chapter||chapter);
        render();
      });
    }
    function continueBook() {
      open(items.find(c=>c.id===book.progress?.chapter.id&&!c.locked)||primary);
    }
    function render() {
      const marks=Object.values(book.marks||{}).sort((a,b)=>b.at-a.at);
      const pos=book.progress;
      info.textContent=sources[book.lang]+' · '+(pos?positionText(pos):items.length+' 个章节');
      start.disabled=!primary;
      start.onclick=async()=>{
        start.disabled=true;
        await syncShelf();
        if (signal.aborted) return;
        start.disabled=false;
        if (!reader.open) continueBook();
      };
      const label=pos?'继续阅读':'开始阅读';
      start.replaceChildren(icon('book'),label);
      start.setAttribute('aria-label',label);
      pressed(sort,reversed);
      sort.setAttribute('aria-label',reversed?'正序排列':'倒序排列');
      tabs.replaceChildren();
      for (const name of [...groups.keys(),'书签']) tabs.append(pressed(button(name,()=>{selected=name;render();}),name===selected));
      list.replaceChildren();
      list.classList.toggle('marks',selected==='书签');
      if (selected==='书签') {
        if (!marks.length) list.append(el('small','empty','阅读时点书签，可在这里回到那一页'));
        for (const m of marks) {
          const b=button(positionText(m),()=>open(items.find(c=>c.id===m.chapter.id),m.page),'chapter','mark');
          b.disabled=!items.some(c=>c.id===m.chapter.id&&!c.locked);
          list.append(b);
        }
        return;
      }
      const chapters=[...groups.get(selected)];
      if (reversed) chapters.reverse();
      for (const c of chapters) {
        const b=button(c.title.replace(/^(?:单行本|單行本|其他系列)[：:]\s*/,''),()=>open(c),'chapter');
        const prev=book.positions?.[c.id];
        if (prev) b.append(el('small','',prev[0]+1===prev[1]?'已读':(prev[0]+1)+' / '+prev[1]));
        if (c.id===pos?.chapter.id) b.setAttribute('aria-current','true');
        b.disabled=c.locked;
        list.append(b);
      }
    }
    render();
    if (resume) continueBook();
  }
  load();
}
const localButton=button('本机下载',()=>showDownloads(),'iconOnly','download');
localButton.id='local';
$('#tabs').after(localButton);
$('#exit').prepend(icon('back'));
$('#exit').onclick=()=>{
  if (window.webkit?.messageHandlers?.closeManga) window.webkit.messageHandlers.closeManga.postMessage(null);
  else parent.postMessage('close-manga',location.origin);
};
async function refreshLibrary() {
  if (await syncShelf() && onShelf && !detail.open && !reader.open) {
    const top=main.scrollTop;
    library(search.value.trim());main.scrollTop=top;
  }
}
$('#library').onclick=()=>{search.value='';library();refreshLibrary();};
window.addEventListener('online',refreshLibrary);
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!reader.open) refreshLibrary();});
$('#discover').onclick=()=>discover(lastQuery);
$('form').prepend(icon('search'));
$('form').onsubmit=e=>{
  e.preventDefault();
  const q=search.value.trim();
  if (onShelf) library(q); else discover(q);
  search.blur();
};
search.oninput=e=>{
  if (e.isComposing) return;
  if (onShelf) library(search.value.trim());
  else if (!search.value && lastQuery) discover();
};
document.addEventListener('keydown',e=>{
  if (e.isComposing||reader.open||detail.open) return;
  if (e.key==='Escape' && document.activeElement!==search) $('#exit').click();
  if ((e.key==='/'||((e.ctrlKey||e.metaKey)&&e.key==='f')) && document.activeElement!==search) {
    e.preventDefault();search.focus();search.select();
  }
});
async function init() {
  main.replaceChildren(el('div','empty','正在打开书架…'));
  if (entry) {
    document.body.classList.add('embedded');
    $('#tabs').hidden=true;
    $('#exit').hidden=true;
    localButton.hidden=true;
  }
  $('.libraryBar').hidden=!!entry&&entry!=='store';
  const sync=syncShelf();
  await diskReady;
  if (entry==='downloads') {
    showDownloads();
    main.replaceChildren();
    return;
  }
  if (entry==='book') {
    const id=Number(route.get('id'));
    const book=books.get(id)||{id,title:route.get('title'),lang:route.get('lang')};
    showDetail(book,route.has('resume'));
    return;
  }
  if (entry==='store') {
    if (!main.querySelector('.inner')) discover(search.value.trim()||route.get('q')||'');
    return;
  }
  if (downloads.size && !main.querySelector('.inner')) library();
  if (!await sync) notice('正在使用本机书架');
  else if (onShelf&&!detail.open&&!reader.open) library(search.value.trim());
  if (main.querySelector('.inner')) return;
  if (recentBooks().length || [...books.values()].some(b=>b.pinned)) library();
  else discover(search.value.trim());
}
init();
