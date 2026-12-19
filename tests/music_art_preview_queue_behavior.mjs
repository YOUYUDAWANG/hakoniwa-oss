import assert from 'node:assert/strict';
import { createSongArt, loadSongArtImages } from '../hakoniwa/static/space/music-song-art.js';

let polls = 0;
let releasePoll;
let running = true;
const painted = [];
const nextTurn = () => new Promise(resolve => setImmediate(resolve));

const art = createSongArt({
  getSnap: () => ({}),
  showArt: url => painted.push(url),
  restore() {},
  target: new EventTarget(),
  sleep: () => new Promise(resolve => { releasePoll = resolve; }),
  get: async url => {
    if (!url.includes('/fixture/images?')) return {ok:true};
    if (!url.includes('include_archived=')) polls++;
    return running
      ? {ok:true, images:[], active_jobs:1, queue:[{id:'fixture-pending',count:1}]}
      : {ok:true, images:[{image_id:14,url:'/synthetic.svg',width:12,height:8}], active_jobs:0};
  },
});

try {
  const inspect = () => loadSongArtImages({songId:'fixture',includeArchived:true});
  await inspect();
  assert.equal(typeof releasePoll, 'function', '首次看到已存在的任务会接入轮询');
  await inspect();
  await nextTurn();
  assert.equal(polls, 0, '速览读取图片不能唤醒已在计时的轮询');
  running = false;
  releasePoll();
  await nextTurn();
  assert.equal(polls, 1, '到正常轮询时点仍会读取一次');
  assert.deepEqual(painted, ['/synthetic.svg'], '真正完成的图仍会显示');
  console.log('music_art_preview_queue_behavior OK');
} finally {
  art.dispose();
}
