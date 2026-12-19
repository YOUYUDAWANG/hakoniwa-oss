// Find a small, verifiable contrast from data already on this page.
// A missing location is not evidence of being somewhere else.
const placeNames = (night) => [...new Set((night?.places || []).map((place) =>
  typeof place?.name === 'string' ? place.name.trim() : '').filter(Boolean))];

export function findListeningEcho(night, nights) {
  const here = placeNames(night);
  const songs = new Map((night?.songs || [])
    .filter((song) => song?.song_key && song?.title).map((song) => [song.song_key, song.title]));
  if (!here.length || !songs.size) return null;
  const hereSet = new Set(here);
  const when = Date.parse(night.date);
  if (!Number.isFinite(when)) return null;
  let best = null;
  for (const other of nights || []) {
    if (night.date === other.date) continue;
    const gap = Math.abs(Date.parse(other.date) - when);
    if (!gap) continue;
    const there = placeNames(other);
    const thereSet = new Set(there);
    const hereOnly = here.filter((name) => !thereSet.has(name));
    const thereOnly = there.filter((name) => !hereSet.has(name));
    if (!hereOnly.length || !thereOnly.length) continue;
    const keys = new Set((other.songs || []).map((song) => song?.song_key));
    const shared = [...songs].filter(([key]) => keys.has(key)).map(([, title]) => title);
    if (!shared.length) continue;
    const pair = { date: other.date, here: hereOnly, there: thereOnly, shared, gap };
    if (!best || shared.length > best.shared.length
        || (shared.length === best.shared.length && gap > best.gap)) best = pair;
  }
  return best;
}
