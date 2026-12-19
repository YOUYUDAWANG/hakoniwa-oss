'use strict';
// A page and its manifest advance in the same transaction. A stopped
// download is always a contiguous prefix, including after a process exit.
const downloads=new Map();
let disk,activeDownload;
const diskReady=new Promise((resolve,reject)=>{
  const req=indexedDB.open('hk.manga.offline',1);
  req.onupgradeneeded=()=>{
    req.result.createObjectStore('entries');
    req.result.createObjectStore('pages');
  };
  req.onerror=()=>reject(req.error);
  req.onsuccess=()=>{
    disk=req.result;
    const all=disk.transaction('entries').objectStore('entries').getAll();
    all.onerror=()=>reject(all.error);
    all.onsuccess=()=>{
      for (const entry of all.result) downloads.set(entry.key,entry);
      resolve();
    };
  };
}).catch(()=>{disk=null;});
function commit(entry,blob,remove=false) {
  return new Promise((resolve,reject)=>{
    const tx=disk.transaction(['entries','pages'],'readwrite');
    const entries=tx.objectStore('entries'),pages=tx.objectStore('pages');
    tx.onabort=()=>reject(tx.error);
    tx.oncomplete=()=>{
      if (remove) downloads.delete(entry.key);
      else downloads.set(entry.key,entry);
      resolve();
    };
    if (remove) {
      entries.delete(entry.key);
      pages.delete(IDBKeyRange.bound([entry.key,0],[entry.key,entry.count]));
    } else {
      entries.put(entry,entry.key);
      if (blob) pages.put(blob,[entry.key,entry.saved-1]);
    }
  });
}
function localImage(img,key,index) {
  const request=disk.transaction('pages').objectStore('pages').get([key,index]);
  request.onsuccess=()=>{
    if (!img.isConnected) return;
    if (!request.result) {img.dispatchEvent(new Event('error'));return;}
    const {bytes,type}=request.result;
    const url=URL.createObjectURL(new Blob([bytes],{type}));
    const release=()=>URL.revokeObjectURL(url);
    img.addEventListener('load',release,{once:true});
    img.addEventListener('error',release,{once:true});
    img.src=url;
  };
  request.onerror=()=>img.dispatchEvent(new Event('error'));
}
async function fetchPage(path,signal) {
  const r=await fetch(root+path,{signal});
  if (!r.ok) throw Error();
  const blob=await r.blob();
  const img=new Image();
  img.src=URL.createObjectURL(blob);
  try { await img.decode(); } finally { URL.revokeObjectURL(img.src); }
  return {bytes:await blob.arrayBuffer(),type:blob.type};
}
async function download(book,chapter) {
  const key=book.id+'/'+chapter.id;
  if (activeDownload) {
    if (activeDownload.key===key) activeDownload.controller.abort();
    else notice('请先暂停正在下载的章节');
    return;
  }
  const controller=new AbortController(),{signal}=controller;
  activeDownload={key,controller};
  redrawDownloads();
  try {
    let entry=downloads.get(key);
    if (!entry) {
      const {id,title,lang}=book;
      const {count}=await get(key,signal);
      if (!Number.isSafeInteger(count)||count<1) throw Error();
      entry={key,book:{id,title,lang},chapter,count,saved:0,size:0};
      await commit(entry);
    }
    while (entry.saved<entry.count) {
      const blob=await fetchPage(key+'/'+entry.saved,signal);
      signal.throwIfAborted();
      entry={...entry,saved:entry.saved+1,size:entry.size+blob.bytes.byteLength};
      await commit(entry,blob);
      redrawDownloads(key);
    }
    notice(chapter.title+' 已下载');
  } catch (err) {
    if (!signal.aborted) notice(err?.name==='QuotaExceededError'?'本机存储空间不足':'下载中断 · 请重试');
  } finally {
    activeDownload=null;
    redrawDownloads();
  }
}
function downloaded(book) {
  return [...downloads.values()].filter(e=>e.book.id===book.id&&e.saved===e.count);
}
let redrawDownloads=()=>{};
function showDownloads(book,chapters) {
  if (!disk) {notice('本机存储不可用');if(entry==='downloads') $('#exit').click();return;}
  const sheet=el('dialog','downloads');
  const list=el('div','files');
  const title=el('strong','',book?'下载章节':'本机下载');
  sheet.setAttribute('aria-label',title.textContent);
  sheet.append(el('header','',title,button('完成',()=>sheet.close(),'link')),list);
  document.body.append(sheet);
  sheet.onclose=()=>{
    redrawDownloads=()=>{};sheet.remove();
    if (entry==='downloads'&&!reader.open) $('#exit').click();
  };
  sheet.onclick=e=>{if(e.target===sheet) sheet.close();};
  function render(changedKey) {
    const rows=book?chapters.filter(c=>!c.locked).map(chapter=>({book,chapter})):[...downloads.values()];
    if (!rows.length) list.replaceChildren(el('div','empty',book?'暂无可下载章节':'还没有下载的漫画'));
    for (const {book:b,chapter:c} of rows) {
      const key=b.id+'/'+c.id;
      if (changedKey && key!==changedKey) continue;
      const file=downloads.get(key), running=activeDownload?.key===key;
      const ready=file&&file.saved===file.count;
      let row=list.querySelector('[data-key="'+key+'"]');
      if (!row) {
        row=el('div','file');
        row.dataset.key=key;
        list.append(row);
      }
      const state=[running,file?.saved].join('/');
      if (row.dataset.state===state) continue;
      row.dataset.state=state;
      const name=book?c.title:b.title+' · '+c.title;
      const info=el('div','fileName',el('strong','',name));
      if (file) info.append(el('small','',(ready?'已下载':(running?'下载中':'已暂停')+' '+file.saved+' / '+file.count)+' · '+(file.size/1048576).toFixed(1)+' MB'));
      row.replaceChildren(info);
      if (ready) {
        row.append(button('阅读',()=>{
          sheet.close();
          const item=books.get(b.id)||{...b};
          const series=downloaded(b).map(e=>e.chapter).sort((a,b)=>a.id-b.id);
          const page=item.progress?.chapter.id===c.id?item.progress.page:item.positions?.[c.id]?.[0]||0;
          openReader(item,series,c,page,()=>{
            if (entry==='downloads') showDownloads();
            else if (detail.open) showDetail(item);
            else if(onShelf) library(search.value.trim());
          });
        },'link'));
      } else {
        const action=button(running?'暂停':file?'继续':'下载',()=>download(b,c),'link',!running&&!file?'download':'');
        row.append(action);
      }
      if (file&&!running) row.append(button('移除下载',()=>{
        const cancel=button('取消',()=>{delete row.dataset.state;render();},'link');
        const remove=button('确认移除',async()=>{
          remove.disabled=true;
          try {await commit(file,null,true);row.remove();render();}
          catch {notice('移除失败');remove.disabled=false;}
        },'link remove');
        row.replaceChildren(info,cancel,remove);
        cancel.focus();
      },'iconOnly','trash'));
    }
  }
  redrawDownloads=render;
  render();
  sheet.showModal();
  if (book?.progress) list.querySelector('[data-key="'+book.id+'/'+book.progress.chapter.id+'"]')?.scrollIntoView({block:'center'});
}
