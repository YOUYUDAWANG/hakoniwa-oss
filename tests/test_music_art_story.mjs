import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import { applyLocalBoardOrder, formatStoryMs, moveBoardScene, pickStoryFrameForTime } from '../hakoniwa/static/space/music-art-story.js';

test('music-stage-view onCreateStory captures artSettings instead of removed castSave', () => {
  const stageSrc = fs.readFileSync(new URL('../hakoniwa/static/space/music-stage-view.js', import.meta.url), 'utf8');
  assert.doesNotMatch(stageSrc, /\bcastSave\b/);
  const idx = stageSrc.indexOf('onCreateStory:');
  assert.ok(idx >= 0, 'expected onCreateStory handler in music-stage-view.js');
  const slice = stageSrc.slice(idx, idx + 500);
  assert.match(slice, /artSettings\.capture\(\)/);
});

test('pickStoryFrameForTime decouples scenes from playback time and honors explicit scene selection', () => {
  assert.equal(formatStoryMs(0), '0:00');
  assert.equal(formatStoryMs(65400), '1:05');

  const story = {
    scene_count: 4,
    scenes: [
      { scene_no: 1, start_ms: 0, end_ms: 20000, status: 'ready', url: '/img/1.png', transition: 'drift' },
      { scene_no: 2, start_ms: 20000, end_ms: 50000, status: 'pending', url: '', transition: 'cut' },
      { scene_no: 3, start_ms: 50000, end_ms: 90000, status: 'ready', url: '/img/3.png', transition: 'dissolve' },
      { scene_no: 4, start_ms: 90000, end_ms: 120000, status: 'ready', url: '/img/4.png', transition: 'breath' },
    ],
  };

  // 默认停留在首张已就绪幕并预载下一张已就绪幕，绝不随播放时间跳切
  const p1 = pickStoryFrameForTime(story, 12000);
  assert.equal(p1.targetScene.scene_no, 1);
  assert.equal(p1.displayScene.url, '/img/1.png');
  assert.equal(p1.nextReadyUrl, '/img/3.png');

  const pLate = pickStoryFrameForTime(story, 150000);
  assert.equal(pLate.targetScene.scene_no, 1);
  assert.equal(pLate.displayScene.url, '/img/1.png');

  // 手动切到第 2 幕（生成中）时承接前序已就绪幕不黑屏；切到第 4 幕时稳定停在第 4 幕
  const p2 = pickStoryFrameForTime(story, 0, 2);
  assert.equal(p2.targetScene.scene_no, 2);
  assert.equal(p2.displayScene.url, '/img/1.png');
  assert.equal(p2.nextReadyUrl, '/img/3.png');

  const p4 = pickStoryFrameForTime(story, 0, 4);
  assert.equal(p4.targetScene.scene_no, 4);
  assert.equal(p4.displayScene.url, '/img/4.png');
  assert.equal(p4.nextReadyUrl, '');
});

test('local storyboard collage keeps scene 1 anchored and reorders scenes 2..N safely', () => {
  const scenes = [
    { scene_no: 1, summary: '首幕锚点' },
    { scene_no: 2, summary: '第二幕' },
    { scene_no: 3, summary: '第三幕' },
    { scene_no: 4, summary: '第四幕' },
  ];
  // 拖拽非首幕：4 移到 2 位置
  const moved = moveBoardScene(scenes, 4, 2);
  assert.deepEqual(moved.map((s) => s.scene_no), [1, 4, 2, 3]);
  // 试图拖首幕或把别的幕拖到首幕位，均保持首幕钉住不动
  assert.deepEqual(moveBoardScene(scenes, 1, 3).map((s) => s.scene_no), [1, 2, 3, 4]);
  assert.deepEqual(moveBoardScene(scenes, 3, 1).map((s) => s.scene_no), [1, 2, 3, 4]);
  // 持久化恢复：兼容忽略失效编号并把新增幕排后，首幕永远在首位
  const restored = applyLocalBoardOrder(
    [...scenes, { scene_no: 5, summary: '新幕' }],
    [4, 99, 2, 1],
  );
  assert.deepEqual(restored.map((s) => s.scene_no), [1, 4, 2, 3, 5]);
});

test('music-art-story resets manualPinSceneNo across song/story transitions and handles empty failed stories cleanly', () => {
  const storyJs = fs.readFileSync(new URL('../hakoniwa/static/space/music-art-story.js', import.meta.url), 'utf8');
  const storyCss = fs.readFileSync(new URL('../hakoniwa/static/space/space-story.css', import.meta.url), 'utf8');

  // CSS must respect [hidden] on .hk-story-act so hidden Branch/Redraw/Retry actions never leak visually
  assert.match(storyCss, /\.hk-story-act\[hidden\]\s*\{\s*display:\s*none;/);

  // manualPinSceneNo must reset on song switch, story switch, and exit
  const syncIdx = storyJs.indexOf('function syncSong(');
  const playIdx = storyJs.indexOf('function playStory(');
  const stopIdx = storyJs.indexOf('function stop(');
  assert.ok(syncIdx >= 0 && playIdx >= 0 && stopIdx >= 0);
  assert.match(storyJs.slice(syncIdx, syncIdx + 650), /manualPinSceneNo\s*=\s*0/);
  assert.match(storyJs.slice(playIdx, playIdx + 650), /manualPinSceneNo\s*=\s*0/);
  assert.match(storyJs.slice(stopIdx, stopIdx + 400), /manualPinSceneNo\s*=\s*0/);

  // Failed story with 0 scenes must expose retry button instead of fake pending placeholders
  assert.match(storyJs, /isEmptyFailed/);
  assert.match(storyJs, /async function retryFailedStory/);
  assert.match(storyJs, /hk-sb-failed/);
});
