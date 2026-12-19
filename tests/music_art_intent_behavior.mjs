import assert from 'node:assert/strict';
import { createArtSettings } from '../hakoniwa/static/space/music-art-intent.js';

const turns = () => new Promise(resolve => setImmediate(resolve));
function testSettings() {
  let state = { artForm:'classic', subject:'cast', cast:{ team:['A'] }, castCount:'all', style:'preset', styleFixed:'film',
    stylePool:['film', 'cel90s'], drawCount:2, moment:false };
  const requests = [], errors = [];
  const settings = createArtSettings({
    read: () => state,
    apply: patch => Object.assign(state, patch),
    persist: body => {
      const deferred = Promise.withResolvers();
      requests.push({ body, ...deferred });
      return deferred.promise;
    },
    onError: keys => errors.push(keys),
  });
  return { settings, requests, errors, state };
}
{
  const { settings, requests, state } = testSettings();
  const saving = settings.save({ artForm:'detail' });
  const pending = settings.capture();
  await turns();
  assert.deepEqual(requests[0].body, { art_form:'detail' });
  assert.equal(pending.snapshot.artForm, 'detail');
  requests[0].reject(new Error('offline'));
  assert.equal(await saving, false);
  assert.equal(await pending.ready, false);
  assert.equal(state.artForm, 'classic');
}
{
  const { settings, requests, state } = testSettings();
  const saved = settings.save({ cast:{ team:['B'] } });
  const click = settings.capture();
  await turns();
  requests[0].reject(new Error('network'));
  assert.equal(await saved, false);
  assert.equal(await click.ready, false, 'failed cast cannot release pending generation');
  assert.deepEqual(click.snapshot.cast, {team:['B']});
  assert.deepEqual(state.cast, {team:['A']});
}
{
  const { settings, requests, state } = testSettings();
  const old = settings.save({ styleFixed:'movie' });
  const fresh = settings.save({ styleFixed:'cel90s' });
  const click = settings.capture();
  const newCount = settings.save({ drawCount:5 });
  await turns();
  assert.equal(requests.length, 1, 'settings never reach server out of order');
  requests[0].resolve({ok:false});
  assert.equal(await old, false);
  await turns();
  assert.equal(state.styleFixed, 'cel90s', 'older failure cannot undo newer selection');
  requests[1].resolve({ok:true});
  assert.equal(await fresh, true);
  assert.equal(await click.ready, true, 'later edit does not delay or change a prior click');
  assert.equal(click.snapshot.drawCount, 2);
  assert.equal(click.snapshot.styleFixed, 'cel90s');
  await turns(); requests[2].resolve({ok:true});
  await newCount;
}
{
  const { settings, requests, state } = testSettings();
  const s1 = settings.save({ styleFixed:'movie' });
  const s2 = settings.save({ styleFixed:'cel90s' });
  const click = settings.capture();
  state.cast.team.push('unrelated mutation');
  await turns(); requests[0].reject(new Error('first'));
  await s1; await turns(); requests[1].reject(new Error('second'));
  await s2;
  assert.equal(await click.ready, false);
  assert.equal(state.styleFixed, 'film', 'consecutive failures return to confirmed baseline');
  assert.deepEqual(click.snapshot.cast, {team:['A']}, 'cast arrays are frozen by value at click');
}
{
  const { settings, requests } = testSettings();
  const first = settings.save({ cast:{team:['B']} });
  await turns();
  const edits = Array.from({length: 10}, (_, i) => settings.save({cast:{team:[`picked-${i}`]}}));
  const click = settings.capture();
  const after = settings.save({cast:{team:['next-picture']}});
  assert.equal(requests.length, 1);
  requests[0].resolve({ok:true});
  await first; await turns();
  assert.deepEqual(requests[1].body.cast, {team:['picked-9']}, 'burst converges to one pending saved roster');
  requests[1].resolve({ok:true});
  await Promise.all(edits);
  assert.equal(await click.ready, true);
  assert.deepEqual(click.snapshot.cast, {team:['picked-9']});
  await turns();
  assert.deepEqual(requests[2].body.cast, {team:['next-picture']}, 'the later roster crosses a new barrier');
  requests[2].resolve({ok:true});
  await after;
}
console.log('music_art_intent_behavior OK');

{
  const { settings, requests, state } = testSettings();
  state.formRotation = { enabled: false, pool: ['time'], stars: [] };
  const write = settings.save({artForm:'interpret', formRotation:{enabled:true, pool:['time','detail'], stars:['time']}});
  const click = settings.capture();
  await turns();
  assert.equal(requests[0].body.form_rotation.enabled, true);
  requests[0].reject(new Error('offline'));
  assert.equal(await write, false);
  assert.equal(await click.ready, false);
  assert.deepEqual(state.formRotation, {enabled:false,pool:['time'],stars:[]});
  assert.equal(state.artForm, 'classic');
}
