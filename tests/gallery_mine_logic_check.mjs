import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { getAllWallpapers, WALL_THEMES, themeOfWallpaper } from '../hakoniwa/static/space/wallpaper-data.js';
import {
  MINE_ALL, MINE_WALLS, MINE_WORKS, MINE_SONG_ART, TRASH_CAT, MINE_CATS, MINE_RENDER_BATCH,
  buildMineItems, countWallsByTheme, mergeMineWorks, wallItem, removeMineItemFromState, permanentDeleteMineItem,
  createMineLoader, describeMineStatus, loadMineGridContent, mineViewNotes,
} from '../hakoniwa/static/space/gallery-mine.js';

// 1. 313 张早期壁纸（含补录的 32 张）完整无缺、ID 唯一、7 大主题全覆盖
const allWalls = getAllWallpapers();
assert.equal(allWalls.length, 313, `预期 313 张早期壁纸，实际 ${allWalls.length}`);
assert.equal(new Set(allWalls.map((w) => w.id)).size, 313, '壁纸 ID 存在重复');
assert.ok(allWalls.some((w) => w.id === 'nijika_mama_v2_01'));
assert.ok(allWalls.some((w) => w.id === 'nijika_maryjane_01'));
assert.ok(allWalls.some((w) => w.id === 'real_autumn_ginkgo'));
assert.equal(WALL_THEMES.length, 7);
const themeIds = new Set(WALL_THEMES.map((t) => t.id));
for (const w of allWalls) {
  assert.ok(themeIds.has(themeOfWallpaper(w)), `壁纸 ${w.id} 归类主题无效`);
}
const { total, counts } = countWallsByTheme(allWalls, new Set());
assert.equal(total, 313);
assert.equal([...counts.values()].reduce((a, b) => a + b, 0), 313);

// 2. 顶栏固定 4 个短标签
assert.deepEqual(MINE_CATS.map((c) => c.label), ['全部', '壁纸', '画作', '曲绘']);

// 3. 画作去重：已并入画桌的 nijika_drawings 不重复展示
const worksImages = [
  { id: 101, url: '/api/atelier/images/101/image', thumb_url: '/api/atelier/images/101/image?w=600', title: '夕阳下北泽', author: 'nijika', work_id: 1, version_id: 1 },
  { id: 102, url: '/api/atelier/images/102/image', thumb_url: '/api/atelier/images/102/image?w=600', title: '海边手绘', author: 'owner', work_id: 2, version_id: 2 },
];
const drawings = [
  { id: 1, url: '/api/nijika/drawings/1/image', note: '夕阳下北泽', atelier_image_id: 101 },
  { id: 2, url: '/api/nijika/drawings/2/image', note: '未并入旧画', atelier_image_id: null },
];
const renders = [
  { run: 'r1', name: 'demo.mp4', kind: 'video', url: '/api/compute/outputs/r1/demo.mp4' },
];
const merged = mergeMineWorks(worksImages, drawings, renders, new Set());
assert.equal(merged.length, 4, '应保留 2 张画桌 + 1 张未并入旧画 + 1 段视频，跳过重复的 drawing#1');
assert.ok(!merged.some((it) => it.kind === 'draw' && it.id === 1));
assert.ok(merged.some((it) => it.kind === 'draw' && it.id === 2));

// 4. 「全部」混排：壁纸与画作为主，穿插精选曲绘，随机逛逛换序
const featuredSongArt = [
  { id: 201, url: '/api/atelier/images/201/image', title: '曲绘 · ギターと孤独と蒼い惑星', author: 'song_art', starred_at: '2026-11-29T00:00:00Z' },
  { id: 202, url: '/api/atelier/images/202/image', title: '曲绘 · 星座になれたら', author: 'song_art', starred_at: null },
];
const baseArgs = {
  activeCat: MINE_ALL, mineQ: '', wallTheme: '', shuffleSeed: 0,
  allWalls, galleryUrls: new Map(), worksImages, drawings, renders,
  featuredSongArt, songArtImages: featuredSongArt, mineSearchSongArt: [], trashed: new Set(),
};
const allDefault = buildMineItems(baseArgs);
assert.equal(allDefault.length, 313 + 4 + 2);
assert.equal(allDefault[0].kind, 'atelier', '默认「全部」最前面优先露最新画作');
assert.equal(allDefault[4].kind, 'wall', '画作后自然接早期壁纸');
assert.equal(allDefault[7].isSongArt, true, '每 3 张壁纸穿插 1 张精选曲绘');
const firstFiveWallThemes = allDefault.filter((x) => x.kind === 'wall').slice(0, 5).map((x) => x.themeId);
assert.ok(new Set(firstFiveWallThemes).size >= 4, '早期壁纸应按主题均衡打散，而非连刷同一批次');

const shuffled1 = buildMineItems({ ...baseArgs, shuffleSeed: 12345 });
const shuffled2 = buildMineItems({ ...baseArgs, shuffleSeed: 67890 });
assert.notDeepEqual(shuffled1.slice(0, 12).map((x) => x.src), allDefault.slice(0, 12).map((x) => x.src));
assert.notDeepEqual(shuffled1.slice(0, 12).map((x) => x.src), shuffled2.slice(0, 12).map((x) => x.src));

// 5. 「壁纸」主题筛选
const mutsumiWalls = buildMineItems({ ...baseArgs, activeCat: MINE_WALLS, wallTheme: 'mutsumi' });
assert.equal(mutsumiWalls.length, 12);
assert.ok(mutsumiWalls.every((w) => w.themeId === 'mutsumi'));

// 6. 「我的图」全库跨类搜索（壁纸 + 画作 + 曲绘）
const searchHits = buildMineItems({
  ...baseArgs,
  activeCat: MINE_WALLS,
  mineQ: '若叶睦',
  mineSearchSongArt: [
    { id: 301, url: '/api/atelier/images/301/image', title: '曲绘 · 若叶睦演奏', author: 'song_art' },
  ],
});
assert.ok(searchHits.some((it) => it.kind === 'wall' && it.themeId === 'mutsumi'));
assert.ok(searchHits.some((it) => it.kind === 'atelier' && it.id === 301));

// 7. 回收站隔离
const trashed = new Set(['wall:mutsumi_01']);
const afterTrash = buildMineItems({ ...baseArgs, activeCat: MINE_WALLS, wallTheme: 'mutsumi', trashed });
assert.equal(afterTrash.length, 11);
const inTrash = buildMineItems({ ...baseArgs, activeCat: TRASH_CAT, trashed });
assert.equal(inTrash.length, 1);
assert.equal(inTrash[0].localKey, 'mutsumi_01');

// 8. 曲绘独立视图
const songArtView = buildMineItems({ ...baseArgs, activeCat: MINE_SONG_ART });
assert.equal(songArtView.length, 2);
assert.ok(songArtView.every((it) => it.isSongArt));

// 9. 性能优化：未迁相册的站内 2K 壁纸在网格走 600px 静态缩略图接口，已拿谷歌直链则优先直连并保留 OCI 兜底
assert.equal(MINE_RENDER_BATCH, 24);
const unmigratedWall = wallItem(allWalls.find((w) => w.id === 'nijika_mama_v2_01'), new Map());
assert.ok(unmigratedWall.thumb.startsWith('/api/gallery/static-thumb?src='), `预期走静态缩略图接口，实际 ${unmigratedWall.thumb}`);
assert.ok(unmigratedWall.src.startsWith('/static/nijika/'), '原图路径不应被改写');
const directWall = wallItem(
  allWalls.find((w) => w.id === 'sekki_10'),
  new Map([['sekki_10', '/api/gallery/media/115/image']]),
  new Map([['sekki_10', 'https://lh3.googleusercontent.com/lr/demo']]),
);
assert.equal(directWall.thumb, 'https://lh3.googleusercontent.com/lr/demo=w600');
assert.equal(directWall.thumbFallback, '/api/gallery/media/115/image?w=600');
assert.equal(directWall.full, 'https://lh3.googleusercontent.com/lr/demo=w2400');
assert.equal(directWall.regular, '/api/gallery/media/115/image');

// 10. 永久删除曲绘/画作状态同步与提示文案
const st = {
  worksImages: [...worksImages],
  featuredSongArt: [...featuredSongArt],
  songArtImages: [...featuredSongArt],
  mineSearchSongArt: [...featuredSongArt],
  drawings: [...drawings],
  songArtTotal: 2,
};
const called = [];
const msg1 = await permanentDeleteMineItem(async (url, opts) => {
  called.push([url, opts?.method]);
  return { ok: true, deleted: true, gphotos_removed: true };
}, { kind: 'atelier', id: 201, isSongArt: true });
assert.deepEqual(called, [['/api/atelier/images/201/delete', 'POST']]);
assert.ok(msg1.includes('谷歌相册「箱庭」移出'));
removeMineItemFromState(st, { kind: 'atelier', id: 201, isSongArt: true });
assert.equal(st.songArtTotal, 1);
assert.ok(!st.songArtImages.some((x) => x.id === 201));

console.log('gallery_mine_logic_check OK');

const requests = [];
const loader = createMineLoader((path) => new Promise((resolve, reject) => {
  requests.push({ q: new URL(path,'https://example.invalid').searchParams.get('q'), resolve, reject });
}));
const pass = (idx, id) => requests[idx].resolve({ images:[{ id }] });
const current = () => loader.st.mineSearchSongArt.map((x) => x.id);
const search = async (word) => {
  const wait=loader.loadMineSearch(word);
  await Promise.resolve();
  return { wait };
};

const {wait: oldA} = await search('雨');
const {wait: middle} = await search('晴');
const {wait: newA} = await search('雨');
assert.deepEqual(requests.map(r => r.q), ['雨','晴','雨']);
pass(2, 103);
await newA;
pass(1, 102);
await middle;
pass(0, 101);
await oldA;
assert.deepEqual(current(), [103], 'a stale same-word response cannot overwrite the latest search');

const {wait: failed} = await search('雪');
const {wait: joined} = await search('雪');
assert.equal(requests.length, 4, 'pending identical searches share the underlying request');
assert.deepEqual(current(), [], 'a new search never displays the old result list');
const status = () => describeMineStatus({
  activeCat: MINE_ALL, mineQ:'雪', wallTheme:'', shuffleSeed:0,
  items:[{kind:'wall'}], aliveWallCount:1, st:loader.st
});
assert.match(status().count, /曲绘搜索中/);
requests[3].reject(Error('simulated upstream error'));
await Promise.all([failed, joined]);
assert.equal(status().retry, true, 'local results do not hide a remote partial error');
assert.match(status().count, /曲绘未查全/);

const {wait: retried} = await search('雪');
assert.equal(requests.length, 5, 'same word retries after failure');
pass(4, 301);
await retried;
assert.deepEqual(current(), [301]);

const {wait: pending} = await search('风');
await loader.loadMineSearch('');
pass(5, 401);
await pending;
assert.deepEqual(current(), [], 'clearing the input invalidates the old request');
console.log('gallery mine search: generation, partial state, retry and clear controls OK');

// Exercise the actual view functions with a controlled network/display seam.
const pickerCode = readFileSync(new URL('../hakoniwa/static/space/wallpaper-picker.js', import.meta.url), 'utf8');
const pickerStart = pickerCode.indexOf('  let gridRenderEpoch = 0;');
const pickerEnd = pickerCode.indexOf('\n  // 瀑布流',pickerStart);
assert.ok(pickerStart >= 0 && pickerEnd > pickerStart);
const viewRequests = [];
const realMine = createMineLoader((url) => new Promise((resolve, reject) => {
  const q = new URL(url,'https://example.invalid').searchParams.get('q');
  viewRequests.push({ q, resolve, reject });
}));
const have = () => Promise.resolve();
const viewMine = { st: realMine.st, loadMineSearch: realMine.loadMineSearch, loadWorks: have,
  ensureDrawings: have, loadRenders: have };
const makeView = new Function('mine', 'loadMineGridContent', 'mineViewNotes', 'MINE_RENDER_BATCH', 'MINE_SONG_ART',
  'MINE_ALL', 'MINE_WORKS', 'TRASH_CAT', `
  let source='mine', mineQ='', activeCat='all', wallTheme='', shuffleSeed=0,
      items=[], tiles=[], layoutCols=0;
  const countNote={textContent:''}, moreNote={}, empty={}, all=[], trashed=new Set(), layoutPasses=[];
  const cancelRemote=()=>{}, loadSongArt=async()=>{}, recheckMore=()=>{};
  const mineTile=(item)=>item.id;
  const buildItems=()=>{items=[{id:1},...mine.st.mineSearchSongArt];};
  const layoutGrid=()=>layoutPasses.push(tiles.slice());
  const appendTiles=()=>layoutPasses.push(tiles.slice());
  const renderGalleryEmptyState=(container,message='',options={})=>Object.assign(container,{message,retry:false,actionLabel:'',...options});
  const setEmptyState=(message,options)=>renderGalleryEmptyState(empty,message,options);
  ${pickerCode.slice(pickerStart,pickerEnd)}
  return { search(word){mineQ=word; return renderGrid();}, all(){mineQ='';activeCat=MINE_ALL;return renderGrid();},
    moreNote, countNote, layoutPasses };
`);
const view = makeView(viewMine, loadMineGridContent, mineViewNotes, MINE_RENDER_BATCH, MINE_SONG_ART, MINE_ALL, MINE_WORKS, TRASH_CAT);
const viewOld = view.search('昼');
await Promise.resolve();
const viewNew = view.search('夜');
await Promise.resolve();
assert.match(view.countNote.textContent, /曲绘搜索中/);
const sampled = view.layoutPasses.length;
viewRequests[0].resolve({images:[{id:1001}]});
await viewOld;
assert.equal(view.layoutPasses.length, sampled, 'a stale render cannot touch the current grid');
assert.match(view.countNote.textContent, /曲绘搜索中/);
viewRequests[1].reject(Error('service unavailable'));
await viewNew;
assert.match(view.countNote.textContent, /曲绘未查全/);
assert.equal(view.moreNote.retry,true,'partial error supplies an actual reattempt action');
view.moreNote.onRetry();
await Promise.resolve();
assert.deepEqual(viewRequests.map(x=>x.q),['昼','夜','夜']);
viewRequests[2].resolve({images:[{id:2002}]});
await realMine.loadMineSearch('夜');
await new Promise(setImmediate);
assert.deepEqual(view.layoutPasses.at(-1),[1,2002]);
assert.equal(Boolean(view.moreNote.retry),false);
console.log('actual gallery paint path: stale render ignored, partial results kept, retry recovers');

const sourceRequests = [];
const media = createMineLoader((url) => new Promise((resolve, reject) => {
  sourceRequests.push({ url, resolve, reject });
}));
const startSource = async (force = false) => {
  const wait=media.loadWorks({force});
  await Promise.resolve();
  return {wait};
};
const {wait: seedWorks} = await startSource();
let joinedDone=false;
const {wait: joinedWorks} = await startSource();
void joinedWorks.then(()=>{joinedDone=true});
await Promise.resolve();
assert.equal(sourceRequests.length,1);
assert.equal(joinedDone,false,'awaiting another renderer must wait for the shared snapshot');
sourceRequests[0].resolve({images:[{id:1}]});
await Promise.all([seedWorks,joinedWorks]);
assert.deepEqual(media.st.worksImages.map(x=>x.id),[1]);

const {wait: aWorks} = await startSource(true);
const {wait: bWorks} = await startSource(true);
sourceRequests[2].resolve({images:[{id:3}]});
await bWorks;
sourceRequests[1].resolve({images:[{id:2}]});
await aWorks;
assert.deepEqual(media.st.worksImages.map(x=>x.id),[3],'a stale force refresh cannot overwrite a newer snapshot');
const {wait: failedWorks} = await startSource(true);
sourceRequests[3].reject(Error('transient upstream fixture'));
await failedWorks;
assert.deepEqual(media.st.worksImages.map(x=>x.id),[3],'temporary failure preserves the last complete snapshot');
for (const cat of [MINE_ALL,MINE_WORKS]) {
  const partial = describeMineStatus({activeCat:cat,items:[{id:3}],st:media.st});
  assert.equal(partial.retry,true);
  assert.match(partial.count,/部分来源未刷新/);
}
await media.loadWorks();
assert.equal(sourceRequests.length,4,'ordinary repaint does not loop an errored refresh');
const {wait: retryWorks} = await startSource(true);
sourceRequests[4].resolve({images:[{id:4}]});
await retryWorks;
assert.deepEqual(media.st.worksImages.map(x=>x.id),[4]);
assert.equal(media.st.worksError,'');
console.log('gallery local sources: shared freshness, latest response and useful stale snapshot verified');

const attempted = [];
const localState = { worksError:'temporary fixture', mineSearchSongArt:[] };
const allView = makeView({
  st: localState,
  loadMineSearch: have,
  loadWorks: ({force}) => { attempted.push(['works',force]); if (force) localState.worksError=''; return have(); },
  ensureDrawings: ({force}) => { attempted.push(['drawings',force]);return have(); },
  loadRenders: ({force}) => { attempted.push(['renders',force]);return have(); },
  loadFeaturedSongArt: ({force}) => { attempted.push(['featured',force]);return have(); },
}, loadMineGridContent, mineViewNotes, MINE_RENDER_BATCH, MINE_SONG_ART, MINE_ALL, MINE_WORKS, TRASH_CAT);
await allView.all();
assert.match(allView.countNote.textContent,/部分来源未刷新/);
assert.equal(allView.moreNote.retry,true);
attempted.length=0;
allView.moreNote.onRetry();
await new Promise(setImmediate);
assert.deepEqual(attempted,[['works',true],['drawings',false],['renders',false],['featured',false]]);
assert.equal(Boolean(allView.moreNote.retry),false);
console.log('gallery partial-source retry refreshes only failed sources');

const pageRequests = [];
const paged = createMineLoader((path) => new Promise((resolve, reject) => {
  pageRequests.push({ params:new URL(path,'https://example.invalid').searchParams, resolve, reject });
}));
const page = async (word, options) => {
  const wait=paged.loadMineSearch(word,options);
  await Promise.resolve();
  return { wait };
};
const {wait: page1} = await page('雨');
pageRequests[0].resolve({images:[{id:20},{id:19}],has_more:true,next_before_id:19});
await page1;
assert.equal(paged.st.mineSearchNext,19,'a valid search cursor enables more matching songs');
const {wait: page2} = await page('雨',{more:true});
assert.equal(pageRequests[1].params.get('q'),'雨');
assert.equal(pageRequests[1].params.get('before_id'),'19');
pageRequests[1].resolve({images:[{id:'19'},{id:18}],has_more:true,next_before_id:18});
await page2;
assert.deepEqual(paged.st.mineSearchSongArt.map(x=>x.id),[20,19,18]);

const {wait: pageFailed} = await page('雨',{more:true});
pageRequests[2].reject(Error('provider temporary fixture'));
await pageFailed;
assert.equal(paged.st.mineSearchNext,18,'failed continuation keeps a valid retry cursor');
assert.deepEqual(paged.st.mineSearchSongArt.map(x=>x.id),[20,19,18]);
const {wait: pageRetry} = await page('雨',{more:true});
pageRequests[3].resolve({images:[{id:17}],has_more:true,next_before_id:18});
await pageRetry;
assert.equal(paged.st.mineSearchNext,null,'non-progressing cursor cannot be fetched repeatedly');
assert.equal(paged.st.mineSearchIncomplete,true);
assert.deepEqual(paged.st.mineSearchSongArt.map(x=>x.id),[20,19,18,17]);
const pageStatus=describeMineStatus({activeCat:MINE_ALL,mineQ:'雨',items:paged.st.mineSearchSongArt,st:paged.st});
assert.match(pageStatus.count,/曲绘未查全/);
assert.equal(pageStatus.retry,false);
console.log('gallery search cursor: exact query, preserved pages, retry and no stalled pagination');

const viewPages=[];
const viewPaged=createMineLoader(path=>new Promise(resolve=>{
  viewPages.push({params:new URL(path,'https://example.invalid').searchParams,resolve});
}));
const pagingView=makeView({st:viewPaged.st, loadMineSearch:viewPaged.loadMineSearch, loadWorks:have,
  ensureDrawings:have, loadRenders:have},loadMineGridContent,mineViewNotes,MINE_RENDER_BATCH,MINE_SONG_ART,MINE_ALL,MINE_WORKS,TRASH_CAT);
const activeQuery=pagingView.search('雨');
await Promise.resolve();
viewPages[0].resolve({images:[{id:20},{id:19}],has_more:true,next_before_id:19});
await activeQuery;
assert.equal(pagingView.moreNote.actionLabel,'加载更多曲绘');
assert.deepEqual(pagingView.layoutPasses.at(-1),[1,20,19]);
pagingView.moreNote.onAction();
await Promise.resolve();
assert.equal(viewPages[1].params.get('before_id'),'19');
viewPages[1].resolve({images:[{id:18}],has_more:false});
await new Promise(setImmediate);
assert.deepEqual(pagingView.layoutPasses.at(-1),[1,20,19,18]);
assert.equal(pagingView.moreNote.actionLabel,'');
console.log('gallery more button: the exact picker appends matches after the original local and remote rows');

const songPages = [
  {images:[{id:36},{id:35}],total:4,has_more:true,next_before_id:35},
  {images:[{id:34}],total:4,has_more:true,next_before_id:'35'},
  {images:[{id:'35'},{id:34},{id:34}],total:4,has_more:true,next_before_id:34},
  {unexpected:true},
  {images:[{id:36}],total:1,has_more:false},
];
const artPages=createMineLoader(async()=>songPages.shift());
await artPages.loadSongArtPage();
assert.ok((await artPages.loadSongArtPage({more:true})).error,'同一游标不前进应提示失败，不让自动分页空转');
assert.deepEqual(artPages.st.songArtImages.map(x=>x.id),[36,35]);
assert.equal(artPages.st.songArtNext,35);
await artPages.loadSongArtPage({more:true});
assert.deepEqual(artPages.st.songArtImages.map(x=>x.id),[36,35,34],'按统一后的 ID 去重');
await artPages.loadSongArtPage();
assert.deepEqual(artPages.st.songArtImages.map(x=>x.id),[36,35,34],'错误响应不能变成空的成功结果');
assert.equal(artPages.st.songArtNext,34);
await artPages.loadSongArtPage();
assert.deepEqual(artPages.st.songArtImages.map(x=>x.id),[36],'正常首屏刷新可显示和旧快照相同的 ID');
assert.equal(artPages.st.songArtError,'');
