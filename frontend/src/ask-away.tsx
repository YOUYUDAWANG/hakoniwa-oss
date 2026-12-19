import { useEffect, useRef, useState } from 'react';
import type { HerSide } from './ask-api';

const KEY = 'hakoniwa.ask.away.v1';
type Saved = {enabled: boolean; seen: Record<string, number>};
type Digest = {threadId: number; rows: {id: string; title: string; at: number}[]};
const disabled: Saved = {enabled: false, seen: {}};
const freshScope = (id: number | null) => ({id, sampled: 0, away: true, pendingUntil: 0});

function load(): Saved | null {
  let raw: string | null;
  try { raw = localStorage.getItem(KEY); } catch { return null; }
  try {
    const value = JSON.parse(raw || 'null');
    if (value?.enabled === true && value.seen && typeof value.seen === 'object') {
      const seen = Object.entries(value.seen).filter((e): e is [string, number] =>
        /^[1-9]\d*$/.test(e[0]) && typeof e[1] === 'number' && Number.isFinite(e[1]) && e[1] > 0);
      return {enabled: true, seen: Object.fromEntries(seen.slice(-60))};
    }
  } catch { /* 旧格式时默认关 */ }
  return disabled;
}

function save(value: Saved): boolean {
  try { localStorage.setItem(KEY, JSON.stringify(value)); return true; }
  catch { return false; /* 本次打开仍可使用 */ }
}

export function useAwayDigest(threadId: number | null, pageActive: boolean, side: HerSide | null, failed: boolean) {
  const saved = useRef<Saved | null>(null);
  if (!saved.current) saved.current = load() ?? disabled;
  const [enabled, setEnabled] = useState(() => saved.current!.enabled);
  const volatile = useRef(false);
  const scope = useRef(freshScope(null));
  const [digest, setDigest] = useState<Digest | null>(null);

  function adopt(next: Saved) {
    const changed = next.enabled !== saved.current!.enabled;
    saved.current = next;
    const here = scope.current;
    if (changed) {
      scope.current = freshScope(here.id);
      setDigest(null);
      setEnabled(next.enabled);
    } else if (next.enabled && here.id !== null && here.pendingUntil) {
      const seen = next.seen[here.id] || 0;
      if (seen >= here.pendingUntil) here.pendingUntil = 0;
      setDigest(prev => {
        if (!prev || prev.threadId !== here.id) return prev;
        const rows = prev.rows.filter(row => row.at > seen);
        return rows.length === prev.rows.length ? prev : rows.length ? {...prev, rows} : null;
      });
    }
  }

  function record(id: number, at: number) {
    // Another tab may have written before its storage event is delivered here.
    const disk = !volatile.current ? load() : null;
    if (disk) adopt(disk);
    const state = saved.current!;
    if (!state.enabled || (state.seen[id] || 0) >= at) return;
    const limited = Object.entries<number>({...state.seen, [id]: at})
      .sort((a, b) => b[1] - a[1]).slice(0, 60);
    const next = {enabled: true, seen: Object.fromEntries(limited)};
    saved.current = next;
    if (!volatile.current) volatile.current = !save(next);
  }

  useEffect(() => {
    const track = () => { if (document.hidden) scope.current.away = true; };
    const sync = (event: StorageEvent) => {
      if (volatile.current || (event.key !== KEY && event.key !== null)) return;
      const next = load();
      if (next) adopt(next);
    };
    document.addEventListener('visibilitychange', track);
    window.addEventListener('storage', sync);
    return () => {
      document.removeEventListener('visibilitychange', track);
      window.removeEventListener('storage', sync);
    };
  }, []);

  useEffect(() => {
    if (scope.current.id !== threadId) {
      scope.current = freshScope(threadId);
      setDigest(null);
    }
    const here = scope.current;
    if (!enabled || !saved.current!.enabled || threadId == null) return;
    if (!pageActive || document.hidden) { here.away = true; return; }
    // 访问失效时侧栏会清空。摘要也撤下；恢复后只从新获准读取的记录重算，不推进已读。
    if (failed && !side) {
      scope.current = freshScope(threadId);
      setDigest(null);
      return;
    }
    if (failed || !side) return;
    const at = Date.parse(side.tasks_sampled_at || '');
    if (!Number.isFinite(at) || at <= here.sampled) return;
    here.sampled = at;
    const seen = saved.current!.seen[threadId] || 0;
    if (here.away) {
      here.away = false;
      const rows = (side.tasks ?? [])
        .filter(t => t.here && t.kind === 'dispatch' && t.phase === 'done' && !t.stale && t.title)
        .map(t => ({id: t.id, title: t.title, at: Date.parse(t.updated_at || '')}))
        .filter(t => seen > 0 && t.at > seen && t.at <= at)
        .sort((a, b) => b.at - a.at).slice(0, 3);
      here.pendingUntil = rows[0]?.at ?? 0;
      setDigest(rows.length ? {threadId, rows} : null);
    }
    if (!here.pendingUntil && at > seen) record(threadId, at);
  }, [threadId, pageActive, side, failed, enabled]);

  return {
    visible: threadId != null,
    enabled,
    rows: enabled && side && digest?.threadId === threadId ? digest.rows : [],
    toggle(on: boolean) {
      const next = {enabled: on, seen: {}};
      volatile.current = !save(next);
      adopt(next);
    },
    dismiss() {
      if (threadId == null || scope.current.id !== threadId) return;
      const here = scope.current;
      if (here.sampled > 0) record(threadId, here.sampled);
      here.pendingUntil = 0;
      setDigest(null);
    }
  };
}

export function AwayDigest({digest}: {digest: ReturnType<typeof useAwayDigest>}) {
  if (!digest.visible) return null;
  return <section className="ask-her-sec" aria-label="离开时摘要设置">
    <label className="ask-her-row">
      <span className="ask-her-name">显示「你不在时」</span>
      <input type="checkbox" checked={digest.enabled} onChange={e => digest.toggle(e.currentTarget.checked)} />
    </label>
    {digest.rows.length > 0 && <div aria-label="你不在时">
      <h3 className="ask-her-h">你不在时</h3>
      <p className="ask-her-note">这段对话里最近核验过的工作</p>
      {digest.rows.map(row => <p className="ask-her-row" key={row.id}><span className="ask-her-name">{row.title}</span></p>)}
      <button type="button" className="ask-link" onClick={digest.dismiss}>标为已读</button>
    </div>}
  </section>;
}
