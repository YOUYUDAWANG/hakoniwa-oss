// Curveart picker: keep catalogue identity, checked state and trial provenance in one place.
export const CAST_LINEUPS_KEY = 'hk.space.music.cast-lineups.v1';
export const CAST_RECENT_KEY = 'hk.space.music.cast-recent.v1';
const CAST_EXPOSURE_KEY = 'hk.space.music.cast-exposure.v1';
export const MIN_TRIAL_SIZE = 2;
export const MAX_TRIAL_SIZE = 4;

export const roleKey = ({ team, name }) => JSON.stringify([team, name]);
export const lineupKey = (roles) => JSON.stringify(roles.map(roleKey).sort());
export const roleRef = (role) => typeof role?.team === 'string' && typeof role?.name === 'string';
export const isMemberPicked = (cast, team, name) => cast?.[team] === null || Boolean(cast?.[team]?.includes(name));

export function readCastCache(key, storage) {
  try {
    const rows = JSON.parse((storage ?? globalThis.localStorage)?.getItem(key) || '[]');
    return Array.isArray(rows) ? rows : [];
  } catch { return []; }
}

export function readLineupShelf(storage) {
  return readCastCache(CAST_LINEUPS_KEY, storage).filter(row => Array.isArray(row) && row.length >= MIN_TRIAL_SIZE
    && row.length <= MAX_TRIAL_SIZE && row.every(roleRef) && new Set(row.map(roleKey)).size === row.length);
}

export function changedMemberSelection(cast, unit, name) {
  if (!unit?.members?.some(role => role.name === name)) return null;
  const key = unit.key;
  const names = cast?.[key] === null ? unit.members.map(role => role.name) : (cast?.[key] || []);
  const next = names.includes(name) ? names.filter(item => item !== name) : [...names, name];
  return { names: next, added: !names.includes(name) };
}

export function trialWorkGroups(catalog) {
  return (catalog || []).map(work => ({
    label: work.label,
    roles: work.units.flatMap(unit => unit.members.map(({ name }) => ({
      name, unit: unit.label, team: unit.key, work: work.label, locked: false,
    }))),
  })).filter(({ roles }) => roles.length);
}

export function resolveLineup(roles, groups) {
  const index = new Map(groups.flatMap(group => group.roles.map(role => [roleKey(role), role])));
  const resolved = roles.map(role => index.get(roleKey(role)));
  return roles.every(roleRef) && new Set(roles.map(roleKey)).size === roles.length && resolved.every(Boolean) ? resolved : null;
}

export function castForLineup(roles) {
  return roles.reduce((cast, { team, name }) => ({ ...cast, [team]: [...(cast[team] || []), name] }), {});
}

export function artCastEvidence(images = []) {
  const counts = new Map();
  const seen = new Set();
  for (const image of images) {
    if (!image?.image_id || image.archived || seen.has(image.image_id)) continue;
    seen.add(image.image_id);
    // Only a finished image's own version can establish its recorded cast.
    const recorded = image.idea_cast;
    if (!recorded || Array.isArray(recorded) || typeof recorded !== 'object') continue;
    for (const [team, names] of Object.entries(recorded)) {
      if (!Array.isArray(names)) continue;
      for (const name of new Set(names.filter(item => typeof item === 'string'))) {
        const key = roleKey({ team, name });
        counts.set(key, (counts.get(key) || 0) + (image.starred ? 2 : 1));
      }
    }
  }
  return counts;
}

function weighted(options, weight, rng) {
  const weights = options.map(weight);
  let draw = rng() * weights.reduce((sum, n) => sum + n, 0);
  return options.find((_, i) => (draw -= weights[i]) < 0) || options.at(-1);
}

export function makeCastTrial({ groups, current, size, exposure = [], images = [], rng = Math.random }) {
  if (!Number.isInteger(size) || size < MIN_TRIAL_SIZE || size > MAX_TRIAL_SIZE || groups.length < size) return null;
  const currentLocks = current.filter(role => role.locked);
  const locked = resolveLineup(currentLocks, groups);
  if (!locked || locked.length > size || new Set(locked.map(role => role.work)).size !== locked.length) return null;
  const next = Array(size).fill(null);
  // Keep each lock in its slot unless it lies beyond the new size, then move it to the first free slot.
  const moved = [];
  for (const [i, role] of current.entries()) {
    if (!role.locked) continue;
    const exact = locked.find(item => roleKey(item) === roleKey(role));
    const value = { ...exact, locked: true };
    if (i < size) next[i] = value;
    else moved.push(value);
  }
  for (const role of moved) next[next.indexOf(null)] = role;
  const used = new Set(next.filter(Boolean).map(role => role.work));
  const recent = new Set(current.map(roleKey));
  const known = artCastEvidence(images);
  const local = new Map();
  for (const item of exposure) if (roleRef(item)) {
    const key = roleKey(item);
    local.set(key, (local.get(key) || 0) + 1);
  }
  const weight = (role) => 1 / (1 + 0.6 * (local.get(roleKey(role)) || 0) + 0.7 * (known.get(roleKey(role)) || 0));
  for (const index of next.keys()) {
    if (next[index]) continue;
    const available = groups.filter(group => !used.has(group.label));
    const fresh = available.filter(group => group.roles.some(item => !recent.has(roleKey(item))));
    const group = weighted(fresh.length ? fresh : available, entry => Math.max(...entry.roles.map(weight)), rng);
    const freshRoles = group.roles.filter(item => !recent.has(roleKey(item)));
    const role = weighted(freshRoles.length ? freshRoles : group.roles, weight, rng);
    next[index] = role;
    used.add(role.work);
  }
  return next;
}

export function drawCastTrial({ groups, current, size, images, storage }) {
  const exposure = readCastCache(CAST_EXPOSURE_KEY, storage).slice(0, 60);
  const next = makeCastTrial({ groups, current, size, exposure, images });
  if (next) {
    const refs = next.filter(role => !role.locked).map(({ team, name }) => ({ team, name }));
    try { (storage ?? globalThis.localStorage)?.setItem(CAST_EXPOSURE_KEY, JSON.stringify([...refs, ...exposure].slice(0, 60))); }
    catch { /* private/blocked storage only disables learned exposure */ }
  }
  return next;
}
