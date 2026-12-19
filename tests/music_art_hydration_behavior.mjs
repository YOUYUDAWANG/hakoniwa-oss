import assert from 'node:assert/strict';
import {applySongArtPrefs, createSongArt, songArtPrefs, toggleSongArt} from '../hakoniwa/static/space/music-song-art.js';

const startup = Promise.withResolvers();
let track = {id:'current',title:'合成样曲'};
const sent = [];
const art = createSongArt({
  getSnap: () => ({song:track}),
  target: new EventTarget(),
  post: async (path, body) => { sent.push([path, body]); return {ok:true,mode:'none'}; },
  showArt() { throw Error('the old startup pin must not be rendered'); },
  restore() {},
  loadSettings: () => startup.promise,
});
try {
  const cast = {kessoku:['山田リョウ'],mygo:['高松燈']};
  applySongArtPrefs({subject:'mix',cast,castCount:'all',style:'limited',stylePool:['film'],keep:false});
  startup.resolve({subject:'character',cast:{},count:'few',style:'preset',style_fixed:'movie',style_pool:['movie'],
    album_reuse:true,keep:true,pinned:{url:'/api/atelier/images/1/image',song_id:'old',orientation:'landscape'},
    cast_catalog:[{label:'fixture'}]});
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(songArtPrefs().cast,cast);
  assert.equal(songArtPrefs().subject,'mix');
  assert.equal(songArtPrefs().style,'limited');
  assert.deepEqual(songArtPrefs().stylePool,['film']);
  assert.equal(songArtPrefs().keep,false);
  assert.equal(songArtPrefs().albumReuse,true,'untouched account settings still hydrate');
  assert.equal(songArtPrefs().castCatalog[0].label,'fixture');
  const intent = {subject:'mix',cast,castCount:'all',style:'limited',styleFixed:'film',stylePool:['film']};
  sent.length = 0;
  assert.equal((await toggleSongArt({intent,ready:Promise.resolve(false)})).ok,false);
  assert.equal(sent.length,0);
  const ready=Promise.withResolvers();
  const waiting=toggleSongArt({intent,ready:ready.promise});
  track={id:'other'};
  ready.resolve(true);
  assert.equal((await waiting).stale,true);
  assert.equal(sent.length,0);
  await toggleSongArt({intent,ready:Promise.resolve(true),size:'852x1846'});
  assert.equal(sent.length,1);
  const [[path,body]]=sent;
  assert.equal(path,'/api/music/song-art');
  assert.equal(body.song_id,'other');
  assert.equal(body.size,'852x1846');
  assert.deepEqual(body.intent.cast,cast);
  console.log('music_art_hydration_behavior OK');
} finally { art.dispose(); }
