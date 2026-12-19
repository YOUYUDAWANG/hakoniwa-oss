import { useCallback, useEffect, useRef, useState } from 'react';
import { Icon } from './ask-icons';
import type { AskStore } from './ask-store';

type Work = {id:number; slug:string; version:number; title:string; user_heart?:number; shelf_area?:string; is_kit?:boolean; is_sample?:boolean; preview?:boolean};
type Dispose = (() => void) & {sync?: () => void};
export type WorkHost = {
  openCreation?: (slug:string) => void;
  embedCreation?: (slug:string, el:HTMLElement, options?:{previous?:boolean; onDetail?:(item:Work)=>void}) => Dispose;
  fetchSavedCreations?: () => Promise<Work[]>;
  saveCreation?: (id:number, heart:number, area?:string) => Promise<Work>;
};
type Actions = {host:WorkHost; store:AskStore; toast:(text:string,kind?:string)=>void};

function useFrame(host:WorkHost, slug:string, open:boolean, previous=false, syncedTurn?:string) {
  const box = useRef<HTMLDivElement>(null);
  const view = useRef<Dispose | null>(null);
  const [detail,setDetail] = useState<Work>();
  useEffect(() => {
    if (!open || !box.current || !host.embedCreation) return;
    const dispose = host.embedCreation(slug,box.current,{previous,onDetail:item=>{
      // 只把宿主需要的元数据交给外层。不让页面正文或脚本参与渲染和发送。
      const {id,slug,version,title,user_heart,shelf_area,is_kit,is_sample}=item;
      setDetail({id,slug,version,title,user_heart,shelf_area,is_kit,is_sample,preview:previous});
    }});
    view.current=dispose;
    return () => { view.current=null; dispose(); };
  },[host,slug,open,previous]);
  const lastTurn = useRef(syncedTurn);
  useEffect(() => {
    if (syncedTurn && syncedTurn !== lastTurn.current && !previous) {
      lastTurn.current=syncedTurn;
      view.current?.sync?.();
    }
  },[syncedTurn,previous]);
  return {box,detail:detail?.slug===slug ? detail : undefined,setDetail};
}

function bringToChat(store:AskStore,item:Work) {
  const prior = store.getSnapshot().topic;
  const scope = {area:'sanctuary', object:'slug:'+item.slug};
  const same = prior?.scope.area===scope.area && prior.scope.object===scope.object;
  store.setTopic({label:item.title,scope,focus:{title:item.title},working:true,
    readKitSnapshot:same ? prior.readKitSnapshot : undefined});
}

export function InlineWork({slug,caption,initial,working,host,store}: Actions & {
  slug:string; caption?:string; initial:boolean; working?:string;
}) {
  const [open,setOpen]=useState(initial);
  const here=working===slug;
  const {box,detail}=useFrame(host,slug,open && !here);
  const editable=detail && !detail.is_kit && !detail.is_sample;
  return <div className="ask-work" role="group" aria-label={caption || '互动内容'}>
    <div className="ask-op is-links">
      {(caption || detail) && <span className="ask-work-title">{caption || detail?.title}</span>}
      {here ? <button type="button" className="ask-link" onClick={()=>document.getElementById('ask-work-pane')?.focus()}>正在一起改</button>
        : <>
          {editable && <button type="button" className="ask-link ask-edit-work" onClick={()=>bringToChat(store,detail)}>
            <Icon name="panel"/>边聊边改</button>}
          <button type="button" className="ask-link" aria-expanded={open} onClick={()=>setOpen(v=>!v)}>{open?'收起':'展开互动'}</button>
          {host.openCreation && <button type="button" className="ask-link" title={slug} onClick={()=>host.openCreation?.(slug)}>大窗打开 ↗</button>}
        </>}
    </div>
    {open && !here && <div ref={box} className="ask-work-frame" />}
  </div>;
}

const areas = [['','只在收藏中'],['economy','经济'],['books','阅读'],['music','听歌'],['calendar','日历']];

export function WorkPane({slug,title,host,store,toast,syncedTurn}:Actions & {slug:string;title:string;syncedTurn?:string}) {
  const [previous,setPrevious]=useState(false);
  const [expanded,setExpanded]=useState(false);
  const [busy,setBusy]=useState(false);
  const {box,detail}=useFrame(host,slug,true,previous,syncedTurn);
  const [current,setCurrent]=useState<Work>();
  const pane=useRef<HTMLElement>(null);
  useEffect(()=>{pane.current?.focus({preventScroll:true});},[]);
  useEffect(()=>{
    if (!detail || previous || detail.preview) return;
    setCurrent(detail);
    const topic=store.getSnapshot().topic;
    if (!topic?.working || topic.scope.object!=='slug:'+slug) return;
    const v=(topic.readKitSnapshot?.() as {version?:number} | undefined)?.version;
    if (topic.label!==detail.title || (v && v!==detail.version)) {
      store.setTopic({...topic,label:detail.title,focus:{title:detail.title},
        readKitSnapshot:v===detail.version?topic.readKitSnapshot:undefined});
    }
  },[detail,store,slug]);
  const saved=Boolean(current?.user_heart);
  const save=async(heart:boolean,area?:string)=>{
    if (busy || !current || !host.saveCreation) return;
    setBusy(true);
    try {
      const result=await host.saveCreation(current.id,heart?1:0,area);
      setCurrent(prev=>prev && {...prev,user_heart:result.user_heart,shelf_area:result.shelf_area});
      toast(!heart?'已取消收藏':result.shelf_area?'已放到'+areas.find(([id])=>id===result.shelf_area)?.[1]+'页':'已收进对话列表里的收藏');
    } catch {toast('没能保存，稍后再试','error');} finally {setBusy(false);}
  };
  const close=()=>{store.setTopic(null);requestAnimationFrame(()=>document.querySelector<HTMLTextAreaElement>('.ask-input')?.focus({preventScroll:true}));};
  return <aside ref={pane} id="ask-work-pane" className="ask-work-pane" tabIndex={-1} aria-label="一起修改" onKeyDown={e=>{
      if(e.key==='Escape' && e.target===pane.current){e.stopPropagation();close();}
    }}>
    <div className="ask-work-top">
      <strong title={current?.title||title}>{current?.title||title}</strong>
      {current && current.version>1 && <button type="button" className="ask-link" aria-pressed={previous}
         onClick={()=>setPrevious(v=>!v)}>{previous?'回到新版':'看上一版'}</button>}
      <button type="button" className="ask-tool ask-work-zoom" aria-expanded={expanded}
        aria-label={expanded?'恢复分屏':'放大作品'} onClick={()=>setExpanded(v=>!v)}><Icon name="down"/></button>
      {current && host.saveCreation && <button type="button" disabled={busy || previous} className="ask-tool" aria-label={saved?'取消收藏':'收藏作品'}
        title={saved?'取消收藏':'收藏作品'} aria-pressed={saved} onClick={()=>void save(!saved)}><Icon name="bookmark"/></button>}
      <button type="button" className="ask-tool" aria-label="回到正文" title="回到正文" onClick={close}><Icon name="close"/></button>
    </div>
    {(saved || previous || current) && <div className="ask-work-sub">
      <span role="status">{previous?'上一版 · 试用不会保存':current?'第 '+current.version+' 版':''}</span>
      {current && host.saveCreation && !previous && <select aria-label="收藏到页面" value={saved?current.shelf_area||'':'-'} disabled={busy}
          onChange={e=>void save(true,e.target.value)}>
        {!saved && <option disabled value="-">放到…</option>}
        {areas.map(([id,label])=><option key={id} value={id}>{label}</option>)}
      </select>}
    </div>}
    <div className="ask-work-scroll"><div className="ask-work-frame" ref={box}/></div>
  </aside>;
}

export function SavedWorks({host,store,onPicked}:Actions & {onPicked?:()=>void}) {
  const [open,setOpen]=useState(false);
  const [items,setItems]=useState<Work[]>();
  const [failed,setFailed]=useState(false);
  const [rev,refresh]=useState(0);
  const reload=useCallback(()=>refresh(n=>n+1),[]);
  useEffect(()=>{
    if (!open || !host.fetchSavedCreations) return;
    let stale=false;
    setFailed(false);
    host.fetchSavedCreations().then(rows=>{if(!stale)setItems(rows);}).catch(()=>{if(!stale)setFailed(true);});
    window.addEventListener('hakoniwa:shelf-change',reload);
    return ()=>{stale=true;window.removeEventListener('hakoniwa:shelf-change',reload);};
  },[open,host,rev,reload]);
  if (!host.fetchSavedCreations) return null;
  return <div className="ask-saved">
    <button type="button" className="ask-new" aria-expanded={open} onClick={()=>setOpen(!open)}>
      <Icon name="bookmark"/>收藏的作品<Icon name={open?'down':'right'}/>
    </button>
    {open && <div className="ask-saved-list">
      {failed ? <button type="button" className="ask-link" onClick={reload}>重新加载收藏</button> :
       !items ? <span>正在打开…</span> : items.length===0 ? <span>在「边聊边改」里点收藏，之后就能从这里打开。</span> :
       items.map(item=><button type="button" className="ask-row-main" key={item.id} title={item.title}
        onClick={()=>{if(item.is_kit || item.is_sample) host.openCreation?.(item.slug); else bringToChat(store,item); onPicked?.();}}>
         <span className="ask-row-title">{item.title}</span></button>)}
    </div>}
  </div>;
}
