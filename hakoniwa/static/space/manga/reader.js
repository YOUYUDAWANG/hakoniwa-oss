'use strict';
// One session owns the page viewport, its image requests and playback position.
function openReader(book,series,chapter,target,refresh) {
  const life=new AbortController();
  const modeKey='hk.manga.layout.'+book.id;
  const settings=loadLocal(modeKey,{layout:/条漫|タテスク/.test(book.title)?'strip':'single',rtl:book.lang==='ja'||book.lang==='copy',coverSingle:true,brightness:1});
  if (settings.coverSingle===undefined) settings.coverSingle=true;
  if (!Number.isFinite(settings.brightness)) settings.brightness=1;
  const wide=matchMedia('(min-width: 850px) and (orientation: landscape)');
  const speed=matchMedia('(prefers-reduced-motion: reduce)').matches?0:160;
  let index=series.indexOf(chapter), count=0, page=target, swiper, layout, loading, stripZoom=1;
  let idle, tap, pending, scrollTimer, wheelTime=0, lastSaved=book.progress?book.progress.chapter.id+'-'+book.progress.page:'', changedAt=Date.now(), previewTimer;
  const stage=el('div','stage'), panel=el('aside','options');
  const bar=el('div','readBar'), dock=el('div','dock');
  const title=el('div','readTitle'), caption=el('small');
  const label=el('output'), slider=el('input'), preview=el('div','preview');
  const unit=chapterGroup(chapter)==='单行本'?'卷':'话';
  const prev=button('上一'+unit,()=>change(-1),'neighbor','back');
  const next=button('下一'+unit,()=>change(1),'neighbor','next');
  const mark=button('添加书签',toggleMark,'iconOnly bookmark','mark');
  const options=button('阅读选项',()=>menu('layout'),'iconOnly','controls');
  const toc=button('本书目录',()=>menu('chapters'),'iconOnly','toc');
  const zoom=button('放大或还原',()=>swiper?.zoom.toggle(),'iconOnly','zoom');
  const close=button('返回作品',()=>reader.close(),'iconOnly','back');
  bar.append(close,el('div','readInfo',title,caption),toc,mark,zoom,options);
  slider.type='range';slider.min='0';slider.setAttribute('aria-label','跳转到第几页');
  dock.append(prev,slider,label,next);
  panel.hidden=preview.hidden=true;
  reader.replaceChildren(stage,bar,dock,panel,preview);
  reader.className='';
  reader.showModal();
  stage.tabIndex=0;
  stage.focus();
  const listen=(node,event,fn,opts={})=>node.addEventListener(event,fn,{...opts,signal:life.signal});
  function setPage(img,p) {
    const key=book.id+'/'+chapter.id;
    const file=downloads.get(key);
    if (file?.saved>p && file.chapter.title===chapter.title) localImage(img,key,p);
    else img.src=root+key+'/'+p;
  }
  const spread=()=>settings.layout==='double'&&wide.matches;
  const first=i=>spread() ? (settings.coverSingle ? (i===0?0:i*2-1) : i*2) : i;
  const slide=p=>spread()?(settings.coverSingle?Math.ceil(p/2):Math.floor(p/2)):p;
  const pair=p=>spread() && (!settings.coverSingle || p>0) && first(slide(p))+1<count;
  function visible(value=true) {
    clearTimeout(idle);
    reader.classList.toggle('quiet',!value);
    bar.inert=dock.inert=!value;
    if (value&&count&&panel.hidden) idle=setTimeout(()=>{
      if (!reader.matches(':has(button:focus-visible, input:focus-visible)') && preview.hidden) visible(false);
    },2800);
  }
  function closePanel() {
    panel.hidden=true;
    panel.replaceChildren();
    options.setAttribute('aria-expanded','false');
    toc.setAttribute('aria-expanded','false');
    visible();
    stage.focus({preventScroll:true});
  }
  function update() {
    if (!count) return;
    const left=first(slide(page));
    const text=(left+1)+(pair(page)?'–'+(left+2):'')+' / '+count;
    label.textContent=text;
    slider.value=page;
    slider.setAttribute('aria-valuetext',text);
    const flagged=!!book.marks?.[chapter.id+'-'+page];
    pressed(mark,flagged);
    mark.setAttribute('aria-label',flagged?'移除书签':'添加书签');
    prev.disabled=!series[index-1]||series[index-1].locked;
    next.disabled=!series[index+1]||series[index+1].locked;
  }
  function position() {
    return {chapter:{id:chapter.id,title:chapter.title},page,count,at:Date.now()};
  }
  function toggleMark() {
    if (!count) return;
    const key=chapter.id+'-'+page;
    const marks=book.marks??={};
    const enabled=!marks[key], pos=position();
    if (enabled) marks[key]=pos; else delete marks[key];
    save(book,'mark',{...pos,enabled});
    update();visible();
    notice(enabled?'已标记第 '+(page+1)+' 页':'书签已移除');
  }
  function persist() {
    clearTimeout(pending);
    if (!count || lastSaved===chapter.id+'-'+page) return;
    const img=stage.querySelector('img[data-page="'+page+'"]');
    if (!img?.naturalWidth) return;
    lastSaved=chapter.id+'-'+page;
    const pos={...position(),at:changedAt};
    book.progress=pos;
    (book.positions??={})[chapter.id]=[page,count];
    save(book,'read',pos);
  }
  function moved(p) {
    if (page!==p) changedAt=Date.now();
    page=p;update();
    clearTimeout(pending);
    pending=setTimeout(persist,300);
  }
  function menu(kind) {
    if (!panel.hidden && panel.dataset.kind===kind) {closePanel();return;}
    panel.dataset.kind=kind;
    panel.hidden=false;
    visible();
    options.setAttribute('aria-expanded',String(kind==='layout'));
    toc.setAttribute('aria-expanded',String(kind==='chapters'));
    panel.replaceChildren(el('div','heading',el('strong','',kind==='layout'?'阅读选项':'目录'),
      button('收起',closePanel,'iconOnly','close')));
    if (kind==='layout') {
      const group=(name,key,choices)=>{
        const row=el('div','choices');
        for (const [value,text] of choices) {
          const btn=pressed(button(text,()=>{
            settings[key]=value;
            remember(modeKey,settings);
            closePanel();render();
          }),settings[key]===value);
          row.append(btn);
        }
        panel.append(el('small','',name),row);
      };
      group('版式','layout',[['single','单页'],...(wide.matches?[['double','双页']]:[]),['strip','连续滚动']]);
      if (settings.layout!=='strip') group('翻页方向','rtl',[[true,'从右向左'],[false,'从左向右']]);
      if (settings.layout==='double'&&wide.matches) group('跨页纠偏','coverSingle',[[true,'首页单页'],[false,'首页双页']]);
      const dim=el('input','dimRange');
      dim.type='range';dim.min='0.45';dim.max='1';dim.step='0.05';dim.value=String(settings.brightness??1);
      dim.setAttribute('aria-label','护眼亮度');
      dim.oninput=()=>{settings.brightness=Number(dim.value)||1;stage.style.filter=settings.brightness<0.999?`brightness(${settings.brightness})`:'';remember(modeKey,settings);};
      panel.append(el('small','','护眼亮度'),dim);
    } else {
      const list=el('div','tocList');
      for (const c of series) {
        const btn=button(c.title,()=>{
          closePanel();
          if (chapter!==c) load(c,book.positions?.[c.id]?.[0]||0);
        },'chapter');
        if (c===chapter) btn.setAttribute('aria-current','true');
        btn.disabled=c.locked;
        list.append(btn);
      }
      panel.append(list);
      list.querySelector('[aria-current]')?.scrollIntoView({block:'center'});
    }
  }
  function change(delta) {
    const to=series[index+delta];
    if (to&&!to.locked) load(to,0);
    else {visible();notice(delta<0?'已到开头':to?.locked?'下一话暂未开放':'已读到最后一页');}
  }
  function step(delta) {
    if (!swiper) {
      const sc=stage.querySelector('.continuous');
      sc?.scrollBy({top:delta*Math.round((sc.clientHeight||innerHeight)*0.82),behavior:speed?'smooth':'auto'});
      return;
    }
    if (swiper.zoom.scale>1) return;
    if (delta>0&&swiper.isEnd || delta<0&&swiper.isBeginning) change(delta);
    else { visible(false);swiper.slideTo(swiper.activeIndex+delta,speed); }
  }
  function jump(p) {
    const to=Math.min(count-1,Math.max(0,p));
    if (!count) return;
    if (swiper) {
      swiper.zoom.out();
      swiper.slideTo(slide(to),0);
      moved(to);
    } else {
      persist();changedAt=Date.now();page=to;render();
    }
  }
  function reset() {
    clearTimeout(scrollTimer);
    clearTimeout(tap);
    clearTimeout(previewTimer);
    preview.hidden=true;
    layout?.abort();
    swiper?.destroy();
    swiper=null;
    stage.replaceChildren();
  }
  function imageAt(p,onReady) {
    const image=el('img');
    image.alt='第 '+(p+1)+' 页';
    image.draggable=false;
    image.dataset.page=p;
    image.decoding='async';
    const {signal}=layout;
    image.onload=()=>{
      if (signal.aborted || !image.isConnected) return;
      image.parentElement.classList.add('ready');
      if (spread() && image.naturalWidth > image.naturalHeight * 1.15) {
        image.closest('.spread')?.classList.remove('paired');
        for (const s of image.closest('.spread')?.children || []) if (!s.contains(image)) s.hidden=true;
      }
      onReady?.();
      if (p===page) moved(p);
    };
    image.onerror=()=>{
      if (signal.aborted||!image.isConnected) return;
      const b=button('第 '+(p+1)+' 页加载失败 · 重试',()=>{
        b.remove();setPage(image,p);
      },'reload');
      image.after(b);
    };
    setPage(image,p);
    return image;
  }
  function pages() {
    const wrapper=el('div','swiper-wrapper');
    const rail=el('div','swiper',wrapper);
    rail.dir=settings.rtl?'rtl':'ltr';
    stage.append(rail);
    const slides=[];
    for (let i=0;i<=slide(count-1);i++) {
      const s=el('div','swiper-slide');
      slides.push(s);wrapper.append(s);
    }
    const mounted=new Set();
    function mount(center) {
      for (const i of mounted) {
        if (Math.abs(i-center)>2) {slides[i].replaceChildren();mounted.delete(i);}
      }
      for (const i of [center,center+1,center-1,center+2]) {
        if (!slides[i]||mounted.has(i)) continue;
        const p=first(i);
        const frame=el('div','swiper-zoom-target spread'+(pair(p)?' paired':''));
        for(const j of pair(p)?[p,p+1]:[p]) {
          const img=imageAt(j);
          img.fetchPriority=i===center?'high':'low';
          frame.append(el('div','leaf',img));
        }
        slides[i].append(el('div','swiper-zoom-container',frame));
        mounted.add(i);
      }
    }
    mount(slide(page));
    // Swiper counts any preceding pointer-up, including a drag, toward a
    // double tap. Only a pair of taps on the same page should zoom.
    let tappedSlide=null;
    swiper=new Swiper(rail,{
      initialSlide:slide(page),speed,zoom:{maxRatio:4,toggle:false},watchOverflow:false,
      preventClicks:true,threshold:5,allowTouchMove:true,runCallbacksOnInit:false,
      on:{
        slideChange(s) {mount(s.activeIndex);moved(first(s.activeIndex));},
        sliderFirstMove(){clearTimeout(tap);tappedSlide=null;visible(false);},
        tap(s,e) {
          if (e.target.closest('button')) return;
          if (!panel.hidden) { closePanel();return; }
          clearTimeout(tap);
          if (tappedSlide===s.activeIndex) {
            tappedSlide=null;
            s.zoom.toggle(e);
            visible(false);
            return;
          }
          tappedSlide=s.activeIndex;
          const x=(e.changedTouches?.[0] ?? e).clientX/innerWidth;
          tap=setTimeout(()=>{
            tappedSlide=null;
            if (s.destroyed) return;
            if (s.zoom.scale>1) {visible(reader.classList.contains('quiet'));return;}
            if (x<.28||x>.72) step((x<.28?-1:1)*(settings.rtl?-1:1));
            else visible(reader.classList.contains('quiet'));
          },250);
        },
      },
    });
  }
  function strip() {
    const scroller=el('div','continuous');
    const column=el('div','column');
    scroller.append(column);stage.append(scroller);
    const {signal}=layout;
    let head=page,tail=page;
    function add(p,above) {
      const frame=el('div','slice');
      frame.dataset.index=p;
      const img=imageAt(p,()=>{
        const height=frame.offsetHeight;
        frame.style.aspectRatio=img.naturalWidth+' / '+img.naturalHeight;
        if (frame.offsetTop+height<=scroller.scrollTop+1) scroller.scrollTop+=frame.offsetHeight-height;
        schedule();
      });
      frame.append(img);
      if (above) { column.prepend(frame);scroller.scrollTop+=frame.offsetHeight; }
      else column.append(frame);
    }
    function measure() {
      if (signal.aborted) return;
      const top=scroller.scrollTop,h=scroller.clientHeight;
      const anchor=document.elementFromPoint(innerWidth/2,h*.35)?.closest('.slice');
      if (anchor && Number(anchor.dataset.index)!==page) moved(Number(anchor.dataset.index));
      if (head>0 && top<h) add(--head,true);
      if (tail<count-1 && scroller.scrollHeight-top<2.4*h) add(++tail,false);
      while (page-head>5 && column.firstChild.offsetHeight+2*h<scroller.scrollTop) {
        const height=column.firstChild.offsetHeight;
        column.firstChild.remove();head++;
        scroller.scrollTop-=height;
      }
      while (tail-page>6 && column.lastChild.offsetTop>scroller.scrollTop+3*h) {
        column.lastChild.remove();tail--;
      }
      if (tail===count-1 && scroller.scrollHeight>h && scroller.scrollHeight-scroller.scrollTop-h<3) {
        if (page!==tail) moved(tail);
        visible();
      }
    }
    function schedule() {
      clearTimeout(scrollTimer);
      scrollTimer=setTimeout(measure,45);
    }
    add(page,false);
    if (page>0) add(--head,true);
    schedule();
    scroller.addEventListener('scroll',()=>{ if(panel.hidden) visible(false);schedule(); },{signal,passive:true});
    const nextTo=series[index+1];
    if (nextTo && !nextTo.locked) {
      const cta=button('下一'+unit+' · '+nextTo.title,()=>change(1),'stripNext');
      column.after(cta);
    }
    let lastStripTap=0;
    scroller.addEventListener('click',e=>{
      if (e.target.closest('button')) return;
      const now=performance.now();
      if (now-lastStripTap<260) {
        stripZoom=stripZoom>1.05?1:1.65;
        column.style.transform=stripZoom>1.05?`scale(${stripZoom})`:'';
        lastStripTap=0;
        return;
      }
      lastStripTap=now;
      if (!panel.hidden) closePanel();else visible(reader.classList.contains('quiet'));
    },{signal});
  }
  function render() {
    reset();
    layout=new AbortController();
    const continuous=settings.layout==='strip';
    stripZoom=1;
    stage.style.filter=(settings.brightness??1)<0.999?`brightness(${settings.brightness})`:'';
    zoom.hidden=false;
    zoom.onclick=()=>{ if(swiper){ swiper.zoom.toggle(); } else { const col=stage.querySelector('.column'); stripZoom=stripZoom>1.05?1:1.65; if(col) col.style.transform=stripZoom>1.05?`scale(${stripZoom})`:''; } };
    slider.dir=!continuous&&settings.rtl?'rtl':'ltr';
    if (continuous) strip(); else pages();
    update();visible();
  }
  async function load(c,p) {
    persist();
    loading?.abort();
    loading=new AbortController();
    const {signal}=loading;
    count=0;
    changedAt=Date.now();
    chapter=c; index=series.indexOf(c);
    title.textContent=book.title;
    caption.textContent=c.title;
    bar.hidden=false;
    dock.hidden=mark.hidden=zoom.hidden=options.hidden=true;
    closePanel();
    reset();
    stage.append(el('div','loading','正在打开 '+c.title+'…'));
    try {
      const key=book.id+'/'+c.id;
      const file=downloads.get(key);
      const result=file&&file.saved===file.count&&file.chapter.title===c.title?file:await get(key,signal);
      if (signal.aborted) return;
      if (!Number.isSafeInteger(result.count)||result.count<=0) throw Error();
      count=result.count;
      page=Math.min(p,count-1);
      slider.max=count-1;
      dock.hidden=mark.hidden=options.hidden=false;
      render();
    } catch {
      if (!signal.aborted) {visible();retry(stage,()=>load(c,p),'这一话暂时打不开');}
    }
  }
  listen(wide,'change',()=>{if(count&&settings.layout==='double')render();});
  listen(slider,'input',()=>{
    clearTimeout(idle);
    clearTimeout(previewTimer);
    const to=Number(slider.value);
    label.textContent=(to+1)+' / '+count;
    preview.hidden=false;
    preview.replaceChildren(el('span','', '第 '+(to+1)+' 页'));
    previewTimer=setTimeout(()=>{
      const img=el('img');
      img.alt='';setPage(img,to);preview.prepend(img);
    },135);
  });
  listen(slider,'change',()=>{clearTimeout(previewTimer);preview.hidden=true;jump(Number(slider.value));visible();});
  listen(stage,'wheel',e=>{
    if (!swiper||swiper.zoom.scale>1||e.ctrlKey) return;
    const sideways=Math.abs(e.deltaX)>Math.abs(e.deltaY);
    const delta=sideways?e.deltaX*(settings.rtl?-1:1):e.deltaY;
    const now=performance.now(), gap=now-wheelTime;
    wheelTime=now;
    if (gap>155&&Math.abs(delta)>1) step(Math.sign(delta));
  },{passive:true});
  listen(reader,'pointermove',e=>{
    if (e.pointerType==='mouse' && (e.clientY<76||innerHeight-e.clientY<84)) visible();
  });
  listen(reader,'cancel',e=>{
    if (!panel.hidden) {e.preventDefault();closePanel();}
    else if (swiper?.zoom.scale>1) { e.preventDefault();swiper.zoom.out();visible(); }
  });
  listen(document,'keydown',e=>{
    if (e.isComposing||e.metaKey||e.ctrlKey||e.altKey) return;
    if (e.key==='Tab') {visible();return;}
    if (e.target===slider || (e.key===' '&&e.target.closest('button'))) return;
    if (!count) return;
    const dir=settings.rtl?-1:1;
    const actions={ArrowLeft:()=>step(-dir),ArrowRight:()=>step(dir),Home:()=>jump(0),End:()=>jump(count-1),
      b:toggleMark,t:()=>menu('chapters'),'+':()=>swiper?.zoom.in(),'-':()=>swiper?.zoom.out(),
      ' ':()=>step(e.shiftKey?-1:1),PageDown:()=>step(1),PageUp:()=>step(-1)};
    if (!swiper && ['ArrowLeft','ArrowRight'].includes(e.key)) return;
    if (Object.hasOwn(actions,e.key)) {e.preventDefault();actions[e.key]();}
  });
  listen(document,'visibilitychange',()=>{if(document.hidden)persist();});
  listen(window,'pagehide',persist);
  reader.onclose=()=>{
    persist();life.abort();loading?.abort();clearTimeout(idle);
    reset();reader.replaceChildren();$('#notice').hidePopover();refresh();
  };
  load(chapter,target);
}
