// version 是台面编排的版本，不是快照序号。做完、收起或跨日时，同一版可以有不同的卡。
export function createDeskSync({ current, signal, fetchDeskState, markDeskCard, apply }) {
  let epoch = 0;
  let cursor = null;

  async function read() {
    if (signal.aborted) return false;
    const ticket = ++epoch;
    const next = await fetchDeskState();
    if (signal.aborted || ticket !== epoch) return false;
    apply(next);
    return true;
  }

  async function mark(id, verdict, shown) {
    if (signal.aborted) return;
    const before = current();
    const next = await markDeskCard(id, verdict, shown);
    if (signal.aborted) return;
    if (before === current()) {
      ++epoch; // 连同标记过程中启动的旧读一起作废
      apply(next);
      return;
    }
    // 同时有另一张卡的确认、刷新或别端推送：POST 顺序不等于落库顺序。只重读，不重发。
    if (JSON.stringify(current()) !== JSON.stringify(next)) await read();
  }

  function patch(next, lastEventId, isSync, raw) {
    if (signal.aborted) return false;
    // streams.iter_space_sse 先发重连快照，再补历史。旧帧仍可表明连接活着，但不能重画台面。
    const id = /^(.*):(\d+)$/.exec(lastEventId || '');
    if (id) {
      const seq = Number(id[2]);
      if (!isSync && cursor?.gen === id[1] && seq <= cursor.seq) return false;
      cursor = { gen: id[1], seq };
    }
    const prev = current();
    // 409 后重读也失败时，手上没有可供比对的快照，不能用延迟的旧首包恢复按钮。
    if (prev?.unavailable) {
      void read();
      return false;
    }
    if (raw.version != null && !raw.rolled_back && next.version <= prev.version) {
      // 换版号、同版跨夜换展示戳（含切为 null）或旧卡重现：SSE 首包也可能早于刚读到的结果。
      const prior = new Set(cardKeys(prev));
      if (next.version < prev.version || next.updatedAt !== prev.updatedAt || cardKeys(next).some(k => !prior.has(k))) {
        void read();
        return false;
      }
    }
    ++epoch;
    apply(next);
    return true;
  }

  return { read, mark, patch };
}

function cardKeys(desk) {
  // 同一卷宗变更到期凭据时，卡号和台面展示戳都可能不变。
  const key = (role, c, id = c.id) => JSON.stringify([role, id, c.markToken]);
  return [
    ...(desk.leadCompass ? [key('lead', desk.leadCompass)] : []),
    ...desk.curatedCards.map(c => key('card', c)),
    ...desk.workshopItems.map(w => key('ws', w, w.deliverableId || w.id)),
  ];
}
