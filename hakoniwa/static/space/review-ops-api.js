/**
 * 录音复盘统一整理与场次编辑接口（R3-1 / R2-2 / R2-3）。
 * 独立于 space-api.js 以避免单文件膨胀。
 */
import { post } from '../lib.js';

function isFixture() {
  try {
    return new URLSearchParams(window.location.search).get('fixture') === '1';
  } catch {
    return false;
  }
}

export async function organizeReviewSession(sessionId, { force = false, note = '', rescue = false } = {}) {
  if (isFixture()) {
    return { ok: true, _fixture_organized: true, session_id: Number(sessionId), force, note, rescue };
  }
  const body = { force: Boolean(force), rescue: Boolean(rescue) };
  if (note && String(note).trim()) body.note = String(note).trim();
  return post(`/api/space/review/sessions/${encodeURIComponent(sessionId)}/organize`, body);
}

export async function mergeReviewSessions(sessionIds, { autoOrganize = false } = {}) {
  const ids = (Array.isArray(sessionIds) ? sessionIds : []).map((x) => Number(x)).filter(Number.isFinite);
  if (isFixture()) {
    return { ok: true, _fixture_merged: true, merged_session_id: ids[0] || 0, session_ids: ids };
  }
  return post('/api/space/review/sessions/merge', {
    session_ids: ids,
    auto_organize: Boolean(autoOrganize),
  });
}

export async function splitReviewSession(sessionId, splitChunkId) {
  if (isFixture()) {
    return { ok: true, _fixture_split: true, session_id: Number(sessionId), split_chunk_id: String(splitChunkId || '') };
  }
  return post(`/api/space/review/sessions/${encodeURIComponent(sessionId)}/split`, {
    split_chunk_id: String(splitChunkId || ''),
  });
}

export async function renameReviewSession(sessionId, title) {
  if (isFixture()) {
    return { ok: true, _fixture_renamed: true, session_id: Number(sessionId), title: String(title || '').trim() };
  }
  return post(`/api/space/review/sessions/${encodeURIComponent(sessionId)}/rename`, {
    title: String(title || '').trim(),
  });
}
