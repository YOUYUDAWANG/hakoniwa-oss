import { getResolvedSpaceAppearance } from '../../space/space-appearance.js';

const $ = id => document.getElementById(id);
const library = $('library'), art = $('art'), prompt = $('prompt');
const retryButton = $('retry-image'), retryStatus = $('image-note-text');
const play = $('options').parentElement;
const oneColumn = matchMedia('(max-width: 720px)');
const unzoomedNarrow = () => oneColumn.matches && (window.visualViewport?.scale ?? 1) <= 1;
const hues = [
  ['#171d32','#8d5d67','#ebaa70'], ['#233738','#668f86','#e1dfbd'], ['#352338','#8a6076','#ebbfac'],
  ['#25283d','#476f8c','#d9dac4'], ['#202d31','#687256','#efcf8e'],
];
const scenery = (i, alternate=false) => {
  const [sky,hill,sun]=alternate?[hues[i][1],hues[i][0],hues[i][2]]:hues[i];
  const x=alternate?950-i*105:150+i*164;
  const shapes=[
    'M0 485 260 385 432 438 688 285 1100 470V690H0Z',
    'M0 448 145 300 307 365 530 308 684 434 1100 387V690H0Z',
    'M0 522 240 466 450 316 720 390 946 497 1100 381V690H0Z',
    'M0 437 302 505 524 437 752 478 1100 325V690H0Z',
    'M0 459 340 420 515 483 790 390 1100 447V690H0Z',
  ];
  const scene='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1100 690">'
    +'<rect width="1100" height="690" fill="'+sky+'"/>'
    +'<circle cx="'+x+'" cy="'+(140+(i%2)*64)+'" r="'+(49+i*8)+'" fill="'+sun+'"/>'
    +'<path d="'+shapes[i]+'" fill="'+hill+'"/>'
    +'<path d="M0 590Q283 638 548 561T1100 544V690H0Z" fill="'+sky+'"/>'
    +'<path d="M0 628Q288 650 556 601T1100 583" fill="none" stroke="'+sun+'" stroke-width="4" opacity=".65"/></svg>';
  return 'data:image/svg+xml,'+encodeURIComponent(scene);
};
const demo = ['雾过站台','沿河的午后','慢一点下雨','把灯留一盏','没有时钟的公园'].map((title,i)=>({
  key:'demo-'+i,title,artist:'虚构曲目',ratio:1100/690,images:[{url:scenery(i)},{url:scenery(i,true)}],
}));
const shuffle = (items) => {
  const out = [...items];
  for(let i=out.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[out[i],out[j]]=[out[j],out[i]];}
  return out;
};
const displayName = item => item.artist && item.artist!=='虚构曲目' ? item.title+' · '+item.artist : item.title;
const tokyoDay = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Tokyo',year:'numeric',month:'2-digit',day:'2-digit'});
function creationDay(raw) {
  const value=String(raw||'');
  if(/^\d{4}-\d{2}-\d{2}$/.test(value))return value;
  const date=new Date(value);
  return Number.isFinite(date.getTime())?tokyoDay.format(date):'';
}
function libraryDeck(rows) {
  const cards=new Map(), names=new Set(), images=new Set();
  for(const item of Array.isArray(rows)?rows:[]){
    if(!item?.song_id||!item.title||!Number.isSafeInteger(item.image_id)||item.image_id<=0||item.archived||images.has(item.image_id))continue;
    const name=displayName(item);
    const {work_id,version_id,width,height}=item;
    let card=cards.get(item.song_id);
    if(!card){
      if(names.has(name))continue;
      card={key:item.song_id,title:item.title,artist:item.artist,
        ratio:width>0&&height>0?Math.max(.5,Math.min(2.4,width/height)):1.6,images:[]};
      cards.set(card.key,card);names.add(name);
    }
    images.add(item.image_id);
    card.images.push({date:creationDay(item.created_at),
      url:`/api/atelier/images/${item.image_id}/image?thumb=1`,
      work:Number.isSafeInteger(work_id)&&work_id>0&&Number.isSafeInteger(version_id)&&version_id>0
        ?`/#/space/atelier?work=${work_id}&v=${version_id}`:''
    });
  }
  return [...cards.values()];
}
let deck=shuffle(demo), index=0, artIndex=0, real=false, revealed=false;
let roundAction=0, readyDeck=null, libraryReading=false;
let retryTimer=0;
function resetRetry(message='这幅图暂时读不到。'){
  clearTimeout(retryTimer);
  retryTimer=0;
  retryButton.removeAttribute('aria-disabled');
  if(retryStatus.textContent!==message)retryStatus.textContent=message;
}
function imageForRound(){return deck[index].images[artIndex];}
function showImage(){
  $('image-note').hidden=true;
  resetRetry();
  art.hidden=false;
  art.src=imageForRound().url;
}
function renderArtSelection(){
  const current=imageForRound(), count=deck[index].images.length;
  $('meta').textContent=real&&current.date?'作画日期 '+current.date:'';
  $('work').hidden=!current.work;
  if(current.work)$('work').href=current.work;
  else $('work').removeAttribute('href');
  $('another').hidden=count<2;
  $('another').textContent=`同曲换图 · ${artIndex+1}/${count}`;
}
function render({focus=false}={}) {
  const item=deck[index];
  revealed=false;
  artIndex=0;
  play.style.removeProperty('--choice-stage-height');
  $('next').disabled=deck.length<2;
  $('next').textContent=deck.length>1&&index===deck.length-1?'再玩一轮':'换一张';
  $('answer').hidden=true;
  $('options').hidden=false;
  $('flip').hidden=false;
  art.alt='等待揭晓歌名的曲绘';
  $('frame').style.setProperty('--image-ratio',String(item.ratio));
  showImage();
  $('number').textContent=`第 ${index+1} / ${deck.length} 张`;
  prompt.textContent='这张图是哪首歌？';
  const distractors=shuffle(deck.filter(other=>other.key!==item.key)).slice(0,2);
  const options=shuffle([item,...distractors]);
  $('options').replaceChildren(...(options.length>1?options.map(option=>{
    const button=document.createElement('button');
    button.textContent=displayName(option);
    button.onclick=()=>reveal(option.key===item.key);
    return button;
  }):[]));
  if(focus)prompt.focus({preventScroll:true});
}
function reveal(guess=null) {
  if(revealed)return;
  if(unzoomedNarrow() && window.scrollY>0){
    // A short answer replacing three wrapped choices must not yank the scrolled page.
    play.style.setProperty('--choice-stage-height',Math.ceil(play.getBoundingClientRect().height)+'px');
  }
  revealed=true;
  ++roundAction;
  const item=deck[index];
  prompt.textContent=displayName(item);
  art.alt=item.title+'的曲绘';
  $('options').hidden=true;
  $('options').replaceChildren();
  $('flip').hidden=true;
  $('answer').hidden=false;
  $('verdict').textContent=guess===true?'猜对了。':guess===false?'没猜中。':'翻到了这一首。';
  renderArtSelection();
  prompt.focus({preventScroll:true});
}
function next() {
  ++roundAction;
  if(index+1<deck.length)index++;
  else if(deck.length>1){
    const last=deck[index];
    deck=shuffle(deck);
    if(deck[0]===last){
      const swap=1+Math.floor(Math.random()*(deck.length-1));
      [deck[0],deck[swap]]=[deck[swap],deck[0]];
    }
    index=0;
  }
  render({focus:true});
  // A new round should bring the next image back after the user scrolled to the controls.
  const frame=$('frame');
  if(unzoomedNarrow() && frame.getBoundingClientRect().top < -8){
    frame.scrollIntoView({block:'start',behavior:'instant'});
  }
}
function useLibrary(choices, focus=true) {
  readyDeck=null;
  real=true;deck=shuffle(choices);index=0;
  $('mode').textContent='我的近期曲绘 · 仅这次浏览，不会记录猜测';
  library.textContent='回演示';
  $('status').textContent='';
  render({focus});
}
library.onclick=async()=>{
  if(real){real=false;deck=shuffle(demo);index=0;$('mode').textContent='演示 · 画与歌名均为虚构';library.textContent='用我的近期曲绘';$('status').textContent='';render({focus:true});return;}
  if(libraryReading)return;
  if(readyDeck){useLibrary(readyDeck);return;}
  const before=roundAction;
  const controller=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),8000);
  libraryReading=true;
  library.setAttribute('aria-disabled','true');
  $('library-login').hidden=true;
  $('status').textContent='正在读取你的近期曲绘…';
  try{
    const res=await fetch('/api/music/song-art/gallery?limit=32',{credentials:'same-origin',cache:'no-store',signal:controller.signal});
    if(res.status===401){
      $('status').textContent='登录箱庭后可以玩自己的曲绘。演示仍可继续。';
      $('library-login').hidden=false;
      return;
    }
    if(res.status===403){$('status').textContent='当前账号不能读取曲绘。演示仍可继续。';return;}
    if(!res.ok)throw new Error('gallery');
    const body=await res.json(), choices=libraryDeck(body.items);
    if(!choices.length){$('status').textContent='暂时没有带歌名的近期曲绘，先试演示也可以。';return;}
    const focused=document.activeElement;
    const focusingRound=$('options').contains(focused)||$('answer').contains(focused)||focused===$('flip')||focused===$('next');
    if(roundAction===before&&!focusingRound)useLibrary(choices,focused===library);
    else {
      readyDeck=choices;
      library.textContent='切到我的曲绘';
      $('status').textContent='曲绘已读好，可以继续这张，或切到我的曲绘。';
    }
  }catch{$('status').textContent='暂时读不到曲绘，可以再试；演示仍可继续。';}
  finally{
    clearTimeout(timeout);
    libraryReading=false;
    library.removeAttribute('aria-disabled');
  }
};
art.addEventListener('error',()=>{
  if(!art.complete||art.naturalWidth)return;
  resetRetry();
  art.hidden=true;$('image-note').hidden=false;
});
art.addEventListener('load',()=>{
  if(!art.naturalWidth)return;
  if(retryButton===document.activeElement)prompt.focus({preventScroll:true});
  art.hidden=false;$('image-note').hidden=true;
  resetRetry();
});
retryButton.onclick=()=>{
  if(retryTimer||$('image-note').hidden)return;
  retryButton.setAttribute('aria-disabled','true');
  retryStatus.textContent='正在重试这幅图…';
  retryTimer=setTimeout(()=>resetRetry('还没读到这幅图，可以再试。'),8000);
  art.removeAttribute('src');
  art.src=imageForRound().url;
};
$('another').onclick=()=>{
  if(!revealed)return;
  ++roundAction;
  artIndex=(artIndex+1)%deck[index].images.length;
  renderArtSelection();
  showImage();
};
$('flip').onclick=()=>reveal();
$('next').onclick=next;
function syncTheme(){document.documentElement.dataset.spaceAppearance=getResolvedSpaceAppearance();}
matchMedia('(prefers-color-scheme: dark)').addEventListener('change',syncTheme);
addEventListener('storage',syncTheme);
syncTheme();
render();
