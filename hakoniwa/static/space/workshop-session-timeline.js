// 工坊会话消息窗口合并、时间线分轮与差量同步模块（workshop-session-timeline.js）

import { fastHash, isRunningStatus } from './workshop-session-render.js';

export function normalizeMessage(raw, idxFallback = 0) {
  if (!raw || typeof raw !== 'object') return null;
  const id = String(raw.id || '').trim() || `anon-${idxFallback}-${raw.created_at || ''}`;
  const role = String(raw.role || 'assistant').toLowerCase();
  const text = String(raw.text || '');
  const atts = Array.isArray(raw.attachments)
    ? raw.attachments.filter((a) => a && (a.id || a.name)).map((a) => ({
        id: String(a.id || ''),
        type: String(a.type || 'file'),
        name: String(a.name || '附件'),
        mime_type: String(a.mime_type || a.mimeType || ''),
        size_bytes: Number(a.size_bytes ?? a.sizeBytes ?? 0) || 0,
      }))
    : [];
  return {
    id,
    role,
    text,
    text_truncated: Boolean(raw.text_truncated),
    created_at: String(raw.created_at || ''),
    run_id: String(raw.run_id || ''),
    ordinal: Number.isInteger(raw.ordinal) ? raw.ordinal : -1,
    attachments: atts,
  };
}

function shouldKeepExistingFullText(existing, incoming) {
  if (!existing || existing.text_truncated || !incoming.text_truncated) return false;
  if (existing.text.length < incoming.text.length) return false;
  const prefix = incoming.text.slice(0, Math.min(80, incoming.text.length));
  return !prefix || existing.text.startsWith(prefix);
}

export function mergeSingleMessage(sess, incoming, { preferFull = false, upgradeOnly = false } = {}) {
  const prev = sess.messagesById.get(incoming.id);
  if (!prev) {
    sess.messagesById.set(incoming.id, incoming);
    return incoming;
  }
  if (upgradeOnly) {
    // 旧轮回填仅补充缺失/截断或更完整正文，绝不覆盖已流式更新的较新内容
    if (!prev.text_truncated) {
      if (incoming.text_truncated || incoming.text.length <= prev.text.length) {
        return prev;
      }
    } else if (incoming.text_truncated && incoming.text.length <= prev.text.length) {
      return prev;
    }
    sess.messagesById.set(incoming.id, incoming);
    return incoming;
  }
  if (preferFull && !incoming.text_truncated) {
    if (!prev.text_truncated && prev.text.length > incoming.text.length && prev.text.startsWith(incoming.text)) {
      return prev;
    }
    sess.messagesById.set(incoming.id, incoming);
    return incoming;
  }
  if (shouldKeepExistingFullText(prev, incoming)) {
    const merged = {
      ...incoming,
      text: prev.text,
      text_truncated: false,
    };
    sess.messagesById.set(incoming.id, merged);
    return merged;
  }
  if (!prev.text_truncated && !incoming.text_truncated && prev.text.length > incoming.text.length && prev.text.startsWith(incoming.text)) {
    return prev;
  }
  sess.messagesById.set(incoming.id, incoming);
  return incoming;
}

/**
 * 合并分页/实时/回填消息窗口：基于当前会话现存有序序列做稳定合并，
 * 保留更早的前翻历史与回填期间后追加的新消息，不引入乱序或重复。
 * 返回 { needFullTextIds: string[], hasNewTail: boolean, gapDetected: boolean }
 */
export function mergeMessagesWindow(sess, rawList, { mode = 'live', hasMore, nextBefore } = {}) {
  const incoming = [];
  const seen = new Set();
  for (let i = 0; i < (rawList || []).length; i += 1) {
    const nm = normalizeMessage(rawList[i], i);
    if (!nm || seen.has(nm.id)) continue;
    seen.add(nm.id);
    incoming.push(nm);
  }

  let hasNewTail = false;
  let gapDetected = false;
  const isBackfill = mode === 'backfill';

  if (mode === 'initial' || sess.messagesOrder.length === 0) {
    sess.messagesOrder = incoming.map((m) => m.id);
    for (const m of incoming) mergeSingleMessage(sess, m, { preferFull: mode === 'initial' });
    if (typeof hasMore === 'boolean') sess.hasMore = hasMore;
    if (typeof nextBefore === 'string') sess.nextBefore = nextBefore;
  } else if (mode === 'prepend') {
    const existingSet = new Set(sess.messagesOrder);
    const prependedIds = [];
    for (const m of incoming) {
      mergeSingleMessage(sess, m, { preferFull: true, upgradeOnly: true });
      if (!existingSet.has(m.id)) {
        existingSet.add(m.id);
        prependedIds.push(m.id);
      }
    }
    if (prependedIds.length) {
      sess.messagesOrder = [...prependedIds, ...sess.messagesOrder];
    }
    if (typeof hasMore === 'boolean') sess.hasMore = hasMore;
    if (typeof nextBefore === 'string') sess.nextBefore = nextBefore;
  } else {
    // live / backfill：保留所有更早的前翻历史，也保留已在 cur 中排在更后面的新追加消息
    const cur = sess.messagesOrder;
    const prevLastId = cur[cur.length - 1] || '';
    const prevLastTextLen = prevLastId ? (sess.messagesById.get(prevLastId)?.text?.length || 0) : 0;
    const idxMap = new Map(cur.map((id, idx) => [id, idx]));

    let firstCurIdx = -1;
    let firstIncIdx = -1;
    let lastCurIdx = -1;
    for (let j = 0; j < incoming.length; j += 1) {
      const idx = idxMap.get(incoming[j].id);
      if (idx !== undefined) {
        if (firstCurIdx < 0) {
          firstCurIdx = idx;
          firstIncIdx = j;
        }
        if (idx > lastCurIdx) {
          lastCurIdx = idx;
        }
      }
    }

    if (firstCurIdx >= 0) {
      const olderPrefix = cur.slice(0, firstCurIdx);
      const placed = new Set(olderPrefix);
      const incomingSet = new Set(incoming.map((m) => m.id));

      // 把重叠区里只存在于 cur 而不在 incoming 中的既有中间消息，按原来在 cur 中相对后续锚点的顺序稳定保留
      const orphanedBeforeAnchor = new Map();
      for (let k = firstCurIdx; k <= lastCurIdx; k += 1) {
        const id = cur[k];
        if (incomingSet.has(id)) continue;
        let nextMatchedId = '__end__';
        for (let k2 = k + 1; k2 <= lastCurIdx; k2 += 1) {
          if (incomingSet.has(cur[k2])) {
            nextMatchedId = cur[k2];
            break;
          }
        }
        if (!orphanedBeforeAnchor.has(nextMatchedId)) orphanedBeforeAnchor.set(nextMatchedId, []);
        orphanedBeforeAnchor.get(nextMatchedId).push(id);
      }

      const mergedBody = [];
      for (let j = 0; j < incoming.length; j += 1) {
        const m = incoming[j];
        mergeSingleMessage(sess, m, { preferFull: !m.text_truncated, upgradeOnly: isBackfill });
        const extras = orphanedBeforeAnchor.get(m.id);
        if (extras) {
          for (const exId of extras) {
            if (!placed.has(exId)) {
              placed.add(exId);
              mergedBody.push(exId);
            }
          }
        }
        if (!placed.has(m.id)) {
          placed.add(m.id);
          mergedBody.push(m.id);
        }
      }
      const tailExtras = orphanedBeforeAnchor.get('__end__');
      if (tailExtras) {
        for (const exId of tailExtras) {
          if (!placed.has(exId)) {
            placed.add(exId);
            mergedBody.push(exId);
          }
        }
      }
      // 保留已在 cur 尾部存在且比当前窗口更晚的新消息（如异步回填返回期间 SSE 新追加的 r176）
      const newerSuffix = [];
      for (let k = lastCurIdx + 1; k < cur.length; k += 1) {
        const id = cur[k];
        if (!placed.has(id)) {
          placed.add(id);
          newerSuffix.push(id);
        }
      }

      sess.messagesOrder = [...olderPrefix, ...mergedBody, ...newerSuffix];
      if (!isBackfill && firstCurIdx === 0 && firstIncIdx === 0 && newerSuffix.length === 0) {
        if (typeof hasMore === 'boolean') sess.hasMore = hasMore;
        if (typeof nextBefore === 'string') sess.nextBefore = nextBefore;
      }
    } else if (incoming.length > 0 && !isBackfill) {
      // 断线期间新消息超过一页（>60 条）时触发补缺；先临时拼在后面等待 bridgeGap 填补
      gapDetected = true;
      const existingSet = new Set(cur);
      for (const m of incoming) {
        mergeSingleMessage(sess, m, { preferFull: !m.text_truncated });
        if (!existingSet.has(m.id)) {
          existingSet.add(m.id);
          sess.messagesOrder.push(m.id);
        }
      }
    }
    const nextLastId = sess.messagesOrder[sess.messagesOrder.length - 1] || '';
    const nextLastTextLen = nextLastId ? (sess.messagesById.get(nextLastId)?.text?.length || 0) : 0;
    if (nextLastId !== prevLastId || nextLastTextLen > prevLastTextLen) {
      hasNewTail = true;
    }
  }

  const needFullTextIds = [];
  for (const id of sess.messagesOrder) {
    const m = sess.messagesById.get(id);
    if (m && m.text_truncated) {
      const sig = `${m.id}:${m.text.length}`;
      if (!sess.fullTextFetchedFor.has(sig)) needFullTextIds.push(m.id);
    }
  }
  return { needFullTextIds, hasNewTail, gapDetected };
}

/**
 * 将断线缺口补回的一段中间消息稳定插入当前最新的 messagesOrder（紧贴原重连窗口首位之前），
 * 保留回填期间所有向上翻页与后续 SSE 新追加的消息，零重复、零倒退覆盖。
 */
export function mergeBridgedMessages(sess, anchorIds, bridgedMsgs) {
  if (!sess || !Array.isArray(bridgedMsgs) || !bridgedMsgs.length) return false;
  const cur = sess.messagesOrder;
  const anchorSet = new Set(anchorIds || []);
  const anchorIdx = cur.findIndex((id) => anchorSet.has(id));
  if (anchorIdx < 0) return false;

  const beforeAnchor = cur.slice(0, anchorIdx);
  const fromAnchorOnward = cur.slice(anchorIdx);
  const curSet = new Set(cur);
  const insertedIds = [];
  for (const m of bridgedMsgs) {
    mergeSingleMessage(sess, m, { upgradeOnly: true });
    if (!curSet.has(m.id)) {
      curSet.add(m.id);
      insertedIds.push(m.id);
    }
  }
  sess.messagesOrder = [...beforeAnchor, ...insertedIds, ...fromAnchorOnward];
  return true;
}

export function mergeActivities(sess, rawActivities) {
  const list = Array.isArray(rawActivities) ? rawActivities : [];
  if (!list.length) return;
  for (const a of list) {
    if (!a || !a.id) continue;
    sess.activitiesById.set(String(a.id), a);
  }
  sess.activities = [...sess.activitiesById.values()];
}

export function buildTimelineItems(sess) {
  const msgs = sess.messagesOrder.map((id) => sess.messagesById.get(id)).filter(Boolean);
  const actsByRun = new Map();
  const orphanActs = [];
  for (const act of sess.activities || []) {
    const rid = String(act.run_id || '').trim();
    if (rid) {
      if (!actsByRun.has(rid)) actsByRun.set(rid, []);
      actsByRun.get(rid).push(act);
    } else {
      orphanActs.push(act);
    }
  }
  const plansByRun = new Map();
  const orphanPlans = [];
  for (const pl of sess.plans || []) {
    const rid = String(pl.run_id || '').trim();
    if (rid) {
      if (!plansByRun.has(rid)) plansByRun.set(rid, []);
      plansByRun.get(rid).push(pl);
    } else {
      orphanPlans.push(pl);
    }
  }
  const subsByRun = new Map();
  const orphanSubs = [];
  for (const sa of sess.subagents || []) {
    const rid = String(sa.run_id || '').trim();
    if (rid) {
      if (!subsByRun.has(rid)) subsByRun.set(rid, []);
      subsByRun.get(rid).push(sa);
    } else {
      orphanSubs.push(sa);
    }
  }

  const firstAsstByRun = new Map();
  const lastAsstByRun = new Map();
  const lastUserByRun = new Map();
  for (let i = 0; i < msgs.length; i += 1) {
    const m = msgs[i];
    if (!m.run_id) continue;
    if (m.role === 'user') lastUserByRun.set(m.run_id, m.id);
    else {
      if (!firstAsstByRun.has(m.run_id)) firstAsstByRun.set(m.run_id, m.id);
      lastAsstByRun.set(m.run_id, m.id);
    }
  }

  const items = [];
  const emittedRunMeta = new Set();
  const emittedRunFooter = new Set();
  const status = String(sess.meta?.status || sess.threadMeta?.status || '').toLowerCase();
  const activeRunId = String(sess.meta?.active_run_id || '');
  const isLive = isRunningStatus(status);

  const emitRunSteps = (rid) => {
    if (!rid || emittedRunMeta.has(rid)) return;
    const acts = actsByRun.get(rid) || [];
    const plans = plansByRun.get(rid) || [];
    const subs = subsByRun.get(rid) || [];
    if (acts.length) {
      emittedRunMeta.add(rid);
      const runObj = sess.runsById.get(rid) || null;
      items.push({
        key: `steps:${rid}`,
        kind: 'steps',
        runId: rid,
        run: runObj,
        activities: acts,
        isLiveTurn: isLive && activeRunId === rid,
      });
    } else {
      emittedRunMeta.add(rid);
    }
    for (const p of plans) {
      items.push({ key: `plan:${p.id || rid}`, kind: 'plan', plan: p });
    }
    for (const sa of subs) {
      items.push({ key: `sub:${sa.id || sa.thread_id}`, kind: 'subagent', subagent: sa });
    }
  };

  const emitRunFiles = (rid) => {
    if (!rid || emittedRunFooter.has(rid)) return;
    emittedRunFooter.add(rid);
    const turnObj = sess.turnsByRunId.get(rid);
    if (turnObj && turnObj.file_count > 0 && Number.isSafeInteger(turnObj.turn) && turnObj.turn > 0) {
      items.push({ key: `files:${rid}`, kind: 'turn_files', turn: turnObj });
    }
  };

  for (const m of msgs) {
    if (m.role === 'user') {
      items.push({ key: `msg:${m.id}`, kind: 'user', msg: m });
      if (m.run_id && !firstAsstByRun.has(m.run_id) && lastUserByRun.get(m.run_id) === m.id) {
        emitRunSteps(m.run_id);
        emitRunFiles(m.run_id);
      }
    } else {
      if (m.run_id && firstAsstByRun.get(m.run_id) === m.id) {
        emitRunSteps(m.run_id);
      }
      items.push({ key: `msg:${m.id}`, kind: 'assistant', msg: m });
      if (m.run_id && lastAsstByRun.get(m.run_id) === m.id) {
        emitRunFiles(m.run_id);
      }
    }
  }

  for (const rid of actsByRun.keys()) {
    if (!emittedRunMeta.has(rid)) emitRunSteps(rid);
  }
  for (const rid of plansByRun.keys()) {
    if (!emittedRunMeta.has(rid)) emitRunSteps(rid);
  }
  for (const rid of subsByRun.keys()) {
    if (!emittedRunMeta.has(rid)) emitRunSteps(rid);
  }
  if (orphanActs.length) {
    items.push({
      key: 'steps:orphan',
      kind: 'steps',
      runId: '',
      run: null,
      activities: orphanActs,
      isLiveTurn: isLive && !activeRunId,
    });
  }
  for (const p of orphanPlans) {
    items.push({ key: `plan:${p.id}`, kind: 'plan', plan: p });
  }
  for (const sa of orphanSubs) {
    items.push({ key: `sub:${sa.id || sa.thread_id}`, kind: 'subagent', subagent: sa });
  }

  return items;
}

export function computeItemSignature(sess, item, readOnly) {
  switch (item.kind) {
    case 'user': {
      const m = item.msg;
      const attSig = (m.attachments || []).map((a) => `${a.id}:${a.name}`).join(',');
      return `u|${fastHash(m.text)}|${m.text_truncated ? 1 : 0}|${attSig}`;
    }
    case 'assistant': {
      const m = item.msg;
      const attSig = (m.attachments || []).map((a) => `${a.id}:${a.name}`).join(',');
      return `a|${m.role}|${fastHash(m.text)}|${m.text_truncated ? 1 : 0}|${attSig}`;
    }
    case 'steps': {
      const actSig = item.activities.map((a) => `${a.id}:${a.status}:${a.title}:${sess.expandedActDetails.has(a.id) ? 1 : 0}`).join(';');
      const open = sess.expandedSteps.has(item.runId || 'orphan') ? 1 : 0;
      return `s|${item.isLiveTurn ? 1 : 0}|${open}|${item.run?.completed_at || ''}|${fastHash(actSig)}`;
    }
    case 'plan':
      return `p|${item.plan.id}|${item.plan.status}|${fastHash(item.plan.markdown || '')}|${(item.plan.steps || []).map((s) => s.status).join(',')}|${sess.expandedPlans.has(String(item.plan.id || item.key)) ? 1 : 0}`;
    case 'subagent':
      return `sa|${item.subagent.id}|${item.subagent.status}|${item.subagent.title}`;
    case 'turn_files':
      return `tf|${item.turn.run_id}|${item.turn.turn}|${item.turn.file_count}`;
    case 'request': {
      const rk = `${item.req.request_id}:${item.req.request_version || ''}`;
      return `r|${rk}|${sess.requestBusy.has(rk) ? 1 : 0}|${readOnly ? 1 : 0}`;
    }
    case 'queue': {
      const qSig = (sess.queuedMessages || []).map((q) => `${q.run_id}:${q.text}`).join(';');
      return `q|${sess.meta?.active_run_id || ''}|${fastHash(qSig)}|${readOnly ? 1 : 0}`;
    }
    default:
      return item.key;
  }
}

export function syncChildren(parent, desired) {
  if (!parent || !parent.children || typeof parent.insertBefore !== 'function') {
    parent?.replaceChildren?.(...desired);
    return;
  }
  const keep = new Set(desired);
  for (const child of [...parent.children]) {
    if (!keep.has(child)) child.remove();
  }
  for (let i = 0; i < desired.length; i += 1) {
    const node = desired[i];
    const cur = parent.children[i];
    if (cur !== node) parent.insertBefore(node, cur || null);
  }
}
