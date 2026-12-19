import assert from 'node:assert/strict';
import {
  CAST_LINEUPS_KEY, artCastEvidence, castForLineup, changedMemberSelection, drawCastTrial, isMemberPicked,
  makeCastTrial, readLineupShelf, resolveLineup, roleKey, trialWorkGroups,
} from '../hakoniwa/static/space/music-art-casts.js';

const units = [1, 2, 3, 4].map(n => ({
  key: `unit-${n}`, label: `团 ${n}`, members: [
    { name: '同名角色' }, { name: `成员-${n}` }, { name: `伙伴-${n}` },
  ],
}));
const groups = trialWorkGroups(units.map((unit, i) => ({ label: `作品 ${i}`, units: [unit] })));
const [a, b, c, d] = groups.map(row => row.roles[0]);
const full = { [a.team]: null };
assert.equal(isMemberPicked(full, a.team, a.name), true);
assert.equal(isMemberPicked(full, b.team, b.name), false, '同名不跨团队混同');
const change = changedMemberSelection(full, units[0], a.name);
assert.deepEqual(change, { names: ['成员-1', '伙伴-1'], added: false });
assert.deepEqual(full, { [a.team]: null }, '没有就地改全团状态');
assert.deepEqual(changedMemberSelection({ [a.team]: change.names }, units[0], a.name),
  { names: ['成员-1', '伙伴-1', a.name], added: true });
assert.equal(changedMemberSelection(full, units[0], '不存在'), null);
assert.deepEqual(changedMemberSelection({ lone:null }, { key:'lone', members:[{name:'单人'}] }, '单人'), { names:[], added:false });

const first = makeCastTrial({ groups, current: [], size: 4, rng: () => 0 });
assert.deepEqual(castForLineup(first), { [a.team]:[a.name], [b.team]:[b.name], [c.team]:[c.name], [d.team]:[d.name] });
const locked = first.map((role, i) => ({ ...role, locked: i !== 1 }));
assert.equal(makeCastTrial({ groups, current:locked, size: 2 }), null);
const rolled = makeCastTrial({ groups, current:locked, size: 4, rng: () => 0 });
for (const i of [0, 2, 3]) assert.deepEqual(rolled[i], locked[i]);
assert.notEqual(rolled[1].name, first[1].name);
const reduced = makeCastTrial({ groups, current:locked, size:3, rng: () => 0 });
assert.equal(reduced.length, 3);
assert.equal(reduced[1].team, first[3].team, '缩短时末尾已锁成员移动，不丢失');
assert.deepEqual(resolveLineup([a, groups[0].roles[1]], groups), [a, groups[0].roles[1]], '同团队的明确选择也能保存');
assert.equal(resolveLineup([a, a], groups), null, '不能收藏同一角色两次');
assert.equal(makeCastTrial({ groups, current:[a, groups[0].roles[1]].map(role => ({ ...role, locked:true })), size:3 }), null,
  '跨作试搭仍不允许锁住同个作品的两个角色');
assert.notEqual(roleKey(a), roleKey(b));

const image = (id, role, starred = false) => ({ image_id:id, idea_cast: { [role.team]: [role.name] }, starred });
const evidence = artCastEvidence([
  image(1, a, true), image(1, a, true), image(2, a),
  { image_id:3, cast_plan:{[a.team]:[a.name]}, starred:true },
  { ...image(4, a), archived:true },
]);
assert.equal(evidence.get(roleKey(a)), 3, '只读精确、非归档版本，收藏额外降低重复，不读旧 cast_plan');
const only = trialWorkGroups(units.slice(0,2).map((unit,i)=>({label:`作品 ${i}`, units:[unit]})));
const history = Array.from({length:12}, (_,i) => image(i+1, a, true));
const varied = makeCastTrial({groups:only,current:[],size:2,images:history,rng:() => 0.22});
const unweighted = makeCastTrial({groups:only,current:[],size:2,rng:() => 0.22});
assert.equal(unweighted[0].name, a.name);
assert.notEqual(varied[0].name, a.name, '已验证成图和收藏影响重复抽取');

const data = new Map();
const storage = { getItem:key=>data.get(key), setItem:(key,value)=>data.set(key,value) };
storage.setItem(CAST_LINEUPS_KEY, JSON.stringify([[a,b],[a,b,c],[a,b,c,d],[a,a],[a]]));
assert.deepEqual(readLineupShelf(storage).map(pair=>pair.length),[2,3,4]);
drawCastTrial({groups,current:[],size:4,storage});
assert.equal(JSON.parse(storage.getItem('hk.space.music.cast-exposure.v1')).length,4,'弹窗重开仍能读取本机已见角色');
assert.ok(drawCastTrial({groups,current:[],size:3,storage:{getItem(){throw Error('storage denied')},setItem(){throw Error('storage denied')}}}));
console.log('music-art-casts unit regression passed');
