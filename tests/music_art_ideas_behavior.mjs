import assert from 'node:assert/strict';
import { createArtIdeaSession } from '../hakoniwa/static/space/music-art-ideas.js';
const catalog = [
  { label:'甲', units:[{ key:'aa',label:'甲组',members:[{name:'甲一'},{name:'甲二'}] }] },
  { label:'乙', units:[{ key:'bb',label:'乙组',members:[{name:'乙一'},{name:'乙二'}] }] },
  { label:'丙', units:[{ key:'cc',label:'丙组',members:[{name:'丙一'}] }] },
];
const styles = [['film','胶片'],['cel90s','赛璐珞'],['movie','剧场']];
const draw = createArtIdeaSession(() => 0.1);
const first = draw({mode:'encounter',songId:'song-a',catalog,styles});
assert.equal(first.roles.length,3);
assert.equal(new Set(first.roles.map(x=>x.work)).size,3);
assert.equal(Object.values(first.cast).flat().length,3);
const second = draw({mode:'encounter',songId:'song-a',catalog,styles,locked:[first.roles[0]]});
assert.equal(second.roles[0].name,first.roles[0].name);
assert.notEqual(second.style[0],first.style[0]);
assert.notEqual(second.name,first.name);
assert.equal(draw({mode:'encounter',songId:'song-a',catalog:catalog.slice(0,1),styles}),null);
assert.equal(draw({mode:'encounter',songId:'',catalog,styles}),null);
const alt = draw({mode:'parallel',songId:'song-a',catalog,styles,carry:{aa:['甲二']}});
assert.equal(alt.roles[0].name,'甲二');
const blind=draw({mode:'mystery',songId:'song-b',catalog,styles});
assert.equal(blind.blind,true);
assert.equal(blind.songId,'song-b');
console.log('music_art_ideas_behavior OK');
