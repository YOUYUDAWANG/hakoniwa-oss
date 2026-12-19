const FIELDS = {
  artForm: 'art_form', formRotation: 'form_rotation', subject: 'subject', cast: 'cast', castCount: 'count', castFavorites: 'favorites',
  style: 'style', styleFixed: 'style_fixed', stylePool: 'style_pool', drawCount: 'draw_count',
  albumReuse: 'album_reuse', moment: 'moment', autoFav: 'auto_favorites',
  autoAll: 'auto_all', everywhere: 'everywhere', keep: 'keep', autoAfter: 'auto_after',
};
const GROUPS = [
  ['artForm', 'formRotation'], ['subject', 'cast'], ['castCount'], ['castFavorites'],
  ['style', 'styleFixed'], ['stylePool'], ['drawCount'], ['autoAll', 'autoFav'],
  ['keep', 'everywhere'], ['autoAfter'], ['moment'], ['albumReuse'],
];
const DRAW_FIELDS = ['artForm', 'formRotation', 'subject', 'cast', 'castCount', 'style', 'styleFixed', 'stylePool', 'drawCount', 'moment'];
const pick = (value, keys) => Object.fromEntries(keys.map(key => [key, structuredClone(value[key])]));

/** Capture visible values and the saves they depend on before the first await. */
export function createArtSettings({ read, apply, persist, onError }) {
  let tail = Promise.resolve(), queued = null, outstanding = 0;
  const inflight = new Map();
  const saved = new Map();
  function save(patch) {
    const groups = GROUPS.filter(group => group.some(key => Object.hasOwn(patch, key)));
    if (!groups.length) return Promise.resolve(true);
    const before = read();
    for (const group of groups) if (!inflight.has(group)) saved.set(group, pick(before, group));
    const optimistic = apply(patch);
    let batch = queued;
    if (!batch) {
      batch = { values: new Map(), result: null };
      if (outstanding) queued = batch;
      outstanding += 1;
      batch.result = tail.then(async () => {
        if (queued === batch) queued = null;
        const next = [...batch.values];
        const keys = next.map(([group]) => group);
        try {
          const body = Object.fromEntries(next.flatMap(([, value]) =>
            Object.entries(value).filter(([, v]) => v !== undefined).map(([k, v]) => [FIELDS[k], v])));
          const result = await persist(body);
          if (result?.ok === false) throw new Error('settings rejected');
          for (const [group, value] of next) saved.set(group, value);
          return true;
        } catch {
          const rollback = keys.filter(group => inflight.get(group) === batch.result);
          if (rollback.length) {
            apply(Object.assign({}, ...rollback.map(group => saved.get(group))));
            onError?.(rollback.flat());
          }
          return false;
        } finally {
          outstanding -= 1;
          for (const group of keys) if (inflight.get(group) === batch.result) {
            inflight.delete(group);
            saved.delete(group);
          }
        }
      });
      tail = batch.result;
    }
    for (const group of groups) {
      batch.values.set(group, pick(optimistic, group));
      inflight.set(group, batch.result);
    }
    return batch.result;
  }
  function capture() {
    queued = null;  // Later edits must not merge into the exact write this draw is waiting for.
    const snapshot = pick(read(), DRAW_FIELDS);
    const waiting = new Set(GROUPS.filter(group => group.some(key => DRAW_FIELDS.includes(key)))
      .map(group => inflight.get(group)).filter(Boolean));
    return { snapshot, ready: Promise.all(waiting).then(flags => flags.every(Boolean)) };
  }
  return { save, capture };
}
