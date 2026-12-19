/**
 * 录音复盘统一整理与场次编辑接口（R3-1 / R2-2 / R2-3）。
 * 独立于 space-api.js 以避免单文件膨胀。
 */
import { api, post } from '../lib.js';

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

export async function saveReviewPlaceAnchor(payload = {}) {
  if (isFixture()) {
    const anchor = {
      id: payload.id || (payload.is_home ? 'home' : 'place-fixture'),
      name: String(payload.name || '').trim() || '家',
      lat: Number(payload.lat || 0),
      lon: Number(payload.lon || 0),
      radius_m: Number(payload.radius_m || 65),
      is_home: Boolean(payload.is_home),
      address: String(payload.address || '').trim(),
      aliases: Array.isArray(payload.aliases) ? payload.aliases : [],
    };
    return { ok: true, anchor, anchors: [anchor] };
  }
  return post('/api/space/review/place-anchors', payload);
}

export async function deleteReviewPlaceAnchor(anchorId) {
  if (isFixture()) {
    return { ok: true, deleted: true, anchors: [] };
  }
  return api(`/api/space/review/place-anchors/${encodeURIComponent(String(anchorId || ''))}`, {
    method: 'DELETE',
  });
}

let fixtureTechoStore = null;
let fixtureCalibrationRules = [
  {
    date: '2026-11-13',
    target_id: 'ch-2',
    time: '02:00–06:00',
    old_guess: '播了一百多首歌，感觉你心里挺焦虑的。',
    truth: '只是挂着自动连播当背景音，没焦虑。',
    at: '2026-11-13T10:20:00+09:00',
  },
];

export function getFixtureDayTecho(dateStr = '2026-11-15') {
  if (fixtureTechoStore && fixtureTechoStore.date === dateStr) return fixtureTechoStore;
  return {
    schema: 1,
    date: dateStr,
    lead: '上午埋头把实验数据理顺，傍晚出门走了一圈回来改完了复盘。',
    chapters: [
      {
        id: 'ch-1',
        time: '09:10–12:30',
        title: '啃论文实验',
        doing: '一上午没挪窝，电脑连续三个钟头停在实验脚本和论文草稿上，提交了两次数据整理。',
        guess: '估计是想趁早上安静先把最硌手的一块啃完，免得下午老惦记着。',
        clues: ['Mac · 185m', '2 次提交'],
        artifacts: [
          { kind: 'song', song_id: 'fixture-song-1', title: 'Wish Song', artist: 'Liella!', plays: 4, mode: '单曲循环集中' },
        ],
      },
      {
        id: 'ch-2',
        time: '18:15–19:40',
        title: '高田马场散步与改复盘',
        doing: '傍晚沿着高田马场走了一圈，边走边录了一段关于复盘双栏排版的独白，回来直接把上线单推了。',
        guess: '在屋里盯屏幕久了容易烦，出门走走脑子反而清楚，回来下手就特别快。',
        clues: ['高田马场步道', '录音 14m'],
      },
    ],
    overall_guess: '今天推进得挺顺，晚上累也是干完正事那种踏实累。',
  };
}

export async function fetchDayTechoInsights(dateStr = '') {
  const d = String(dateStr || '').trim();
  if (isFixture()) {
    return {
      ok: true,
      date: d || '2026-11-15',
      calibration: {
        window_days: 30,
        spot_on: 4,
        off_mark: fixtureCalibrationRules.length,
        total: 4 + fixtureCalibrationRules.length,
        hit_rate: Math.round((4 / Math.max(1, 4 + fixtureCalibrationRules.length)) * 100) / 100,
        rules: fixtureCalibrationRules.slice(),
      },
      patterns: [
        {
          id: 'steps_bedtime',
          text: '出门走动超过 5000 步的日子，当晚入睡中位数比宅家日早约 1小时15分。',
          evidence: '对比 7 个出门日 vs 9 个宅家日',
        },
        {
          id: 'music_bg',
          text: '近 30 天听歌大多是挂着自动连播当背景音，播得最多的是《Wish Song》（18 次）。',
          evidence: '共 240 次播放，78% 为自动接播',
        },
      ],
    };
  }
  const q = d ? `?date=${encodeURIComponent(d)}` : '';
  return api(`/api/day-page/techo/insights${q}`);
}

export async function generateDayTecho(dateStr) {
  const d = String(dateStr || '').trim();
  if (isFixture()) {
    const t = getFixtureDayTecho(d || '2026-11-15');
    fixtureTechoStore = t;
    return { ok: true, techo: t, day_page: { frozen: false, date: t.date, page: { date: t.date, techo: t, words: [], journal: [] } } };
  }
  return post('/api/day-page/techo/generate', { date: d });
}

export async function submitDayTechoFeedback({ date, targetId, verdict, note = '' } = {}) {
  const d = String(date || '').trim();
  const tid = String(targetId || '').trim();
  const v = String(verdict || '').trim();
  const n = String(note || '').trim();
  if (isFixture()) {
    if (v === 'clear') {
      fixtureCalibrationRules = fixtureCalibrationRules.filter((r) => !(r.date === d && r.target_id === tid));
    } else if (v === 'off_mark' && n) {
      fixtureCalibrationRules = [
        { date: d || '2026-11-15', target_id: tid, time: tid, old_guess: '', truth: n, at: new Date().toISOString() },
        ...fixtureCalibrationRules.filter((r) => !(r.date === (d || '2026-11-15') && r.target_id === tid)),
      ];
    }
    const cur = JSON.parse(JSON.stringify(getFixtureDayTecho(d || '2026-11-15')));
    const fb = v === 'clear' ? null : { verdict: v, note: n, at: new Date().toISOString() };
    if (tid === 'overall') {
      if (fb) cur.overall_feedback = fb;
      else delete cur.overall_feedback;
    } else {
      const hit = (cur.chapters || []).find((c) => c.id === tid);
      if (hit) {
        if (fb) hit.feedback = fb;
        else delete hit.feedback;
      }
    }
    fixtureTechoStore = cur;
    return { ok: true, techo: cur, notified_nijika: v === 'off_mark', day_page: { frozen: false, date: cur.date, page: { date: cur.date, techo: cur, words: [], journal: [] } } };
  }
  return post('/api/day-page/techo/feedback', { date: d, target_id: tid, verdict: v, note: n });
}
