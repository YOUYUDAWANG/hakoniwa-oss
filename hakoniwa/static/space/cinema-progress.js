// The newest local intent wins (including a deliberate seek backwards). Keep an
// unconfirmed checkpoint in this view until Emby acknowledges it or it is replaced.
export function cinemaProgress(write, warn, synced) {
  const pending = new Map();
  let tail = Promise.resolve();
  function send(entry, keepalive = false) {
    const { body } = entry;
    entry.failed = false;
    tail = tail.then(async () => {
      if (pending.get(body.id) !== entry && !body.watch) return;
      try {
        const response = await write(body, keepalive);
        if (!response.ok || !(await response.json()).ok) throw new Error('unconfirmed');
        if (pending.get(body.id) === entry) pending.delete(body.id);
      } catch {
        if (pending.get(body.id) === entry) {
          entry.failed = true;
          if (!keepalive) warn(retry);
        }
      }
    });
    return tail;
  }
  function retry() {
    const failed = [...pending.values()].filter(x => x.failed);
    for (const entry of failed) send(entry);
    if (failed.length) void tail.then(() => {
      if (failed.every(e => !pending.has(e.body.id))) synced();
    });
  }
  function apply(item) {
    const entry = item && pending.get(item.id);
    if (!entry) return;
    const { body, duration } = entry;
    const position = body.finished ? 0 : body.seconds;
    item.progress = { ...item.progress, played: body.finished, position, duration,
      percent: duration ? position / duration * 100 : 0 };
  }
  return {
    save(body, duration, keepalive) {
      const entry = { body, duration };
      pending.set(body.id, entry);
      return send(entry, keepalive);
    },
    current: () => tail,
    start: id => {
      const body = pending.get(id)?.body;
      return body?.finished ? 0 : body?.seconds;
    },
    forget: id => pending.delete(id),
    retry, apply,
    notify() { if ([...pending.values()].some(e => e.failed)) warn(retry); },
  };
}
