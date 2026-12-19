// 推荐首页双主舞台、主题混音电台网格与统一无限流「电台」驾驶舱（2026-11-27）。
// 视觉遵循箱庭无边界语言：不套重框，封面与取色为主角，强调色只留琥珀播放键，主题电台整面网格铺开不横滑。
import { el, api, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { createImeTracker } from './overlay-primitives.js';
import { musicPlayer, musicAuto, musicRadio, musicSession, coverUrl, mmss, reportRecPresented } from '../views/os-music.js';
import { chip, iconBtn, coverImg, toggleStar, setSongMoment } from './music-parts.js';

const STYLES_DEFAULT = [
  { id: 'familiar', label: '熟悉' },
  { id: 'balanced', label: '平衡' },
  { id: 'explore', label: '探索' },
];

function coverMosaic(covers = [], size = 180) {
  const list = (covers || []).filter(Boolean).slice(0, 4);
  if (list.length >= 4) {
    return el('span', { class: 'spm-cover spm-mosaic' }, ...list.map((c) => coverImg(c, size, '', '')));
  }
  return el('span', { class: 'spm-cover' }, coverImg(list[0] || null, size * 2, '', ''));
}

function styleSegment(curStyle, stylesList, onPick) {
  const items = stylesList?.length ? stylesList : STYLES_DEFAULT;
  return el('div', { class: 'sp-seg spm-radio-seg', role: 'group', 'aria-label': '探索程度' },
    ...items.map((x) => el('button', {
      type: 'button',
      class: `sp-seg-btn${x.id === curStyle ? ' is-active' : ''}`,
      'aria-pressed': String(x.id === curStyle),
      onclick: (e) => { e.stopPropagation(); void onPick(x.id); },
    }, x.label)));
}

// A radio can still own the queue while a manually selected song is playing.
const onStation = (rs, id) => Boolean(rs.active && rs.station?.id === id && musicPlayer.current()?.radioStation === id);
const returnToStation = (id, style) => {
  const { queue, index } = musicPlayer.snapshot();
  const next = queue.findIndex((song, i) => i > index && song.radioStation === id);
  const target = next >= 0 ? next : queue.findIndex(song => song.radioStation === id);
  return target >= 0 ? musicPlayer.jump(target) : musicRadio.start(id, { style });
};

/** 主题混音电台磁贴网格（整面铺开，点哪张秒开无限流） */
export function buildStationGrid(stations, { onStarted = null, title = '专属主题电台' } = {}) {
  const themes = (stations || []).filter((s) => s.kind === 'theme');
  if (!themes.length) return null;
  const rs = musicRadio.state();
  const grid = el('div', { class: 'spm-st-grid' }, ...themes.map((st) => {
    const isNow = onStation(rs, st.id);
    const playBtn = el('span', { class: 'spm-st-play', 'aria-hidden': 'true' }, spIcon('play'));
    return el('button', {
      type: 'button',
      class: `spm-st-tile${isNow ? ' is-live' : ''}`,
      'data-radio-station': st.id,
      onclick: async () => {
        const ok = await musicRadio.start(st.id, { title: st.title });
        if (ok) onStarted?.(st);
      },
    },
      el('div', { class: 'spm-st-art' }, coverMosaic(st.covers, 180), playBtn, el('span', { class: 'spm-st-live', hidden: !isNow }, '收听中')),
      el('strong', {}, st.title),
      el('small', {}, st.tag || '无限流电台'));
  }));
  return el('section', { class: 'spm-sect' },
    title ? el('h2', {}, title) : null,
    grid);
}

function paintHomePersonalRadio(stage, rs) {
  if (!stage) return;
  const selected = rs.active && rs.station?.id === 'personal';
  const personal = onStation(rs, 'personal');
  const status = musicPlayer.meta().status;
  const running = personal && ['playing', 'loading'].includes(status);
  const mode = personal ? (running ? 'pause' : 'resume') : rs.busy ? 'starting' : selected ? 'return' : 'play';
  const button = stage.querySelector('.spm-stage-fab');
  if (button && button.dataset.radioTransport !== mode) {
    button.dataset.radioTransport = mode;
    button.setAttribute('aria-label', { pause: '暂停私人电台', resume: '继续私人电台', return: '回到私人电台', play: '播放私人电台', starting: '正在开启电台' }[mode]);
    button.setAttribute('aria-disabled', String(mode === 'starting'));
    button.replaceChildren(spIcon(running ? 'pause' : 'play'));
  }
  stage.classList.toggle('is-live', personal);
  const kicker = stage.querySelector('.spm-stage-kicker .spm-radio-label');
  const title = stage.querySelector('h2');
  const nextKicker = selected && !personal ? '私人电台 · 队列保留'
    : !personal ? '私人电台 · 无限流'
      : status === 'loading' ? '私人电台 · 正在缓冲'
      : running ? '私人电台 · 收听中' : status === 'error' ? '私人电台 · 播放失败' : '私人电台 · 已暂停';
  const nextTitle = selected ? (rs.station.title || '私人电台') : '打开就一直听';
  if (kicker && kicker.textContent !== nextKicker) kicker.textContent = nextKicker;
  if (title && title.textContent !== nextTitle) title.textContent = nextTitle;
}

/** Existing Home controls follow transport state without tearing down the page or moving focus. */
export function syncHomeRadioStage(root, rs = musicRadio.state()) {
  paintHomePersonalRadio(root.querySelector('.spm-hero-stage.is-radio'), rs);
  for (const tile of root.querySelectorAll('.spm-st-tile[data-radio-station]')) {
    const current = onStation(rs, tile.dataset.radioStation);
    tile.classList.toggle('is-live', current);
    const badge = tile.querySelector('.spm-st-live');
    if (badge && badge.hidden === current) badge.hidden = !current;
  }
}

/** 「现在听」首页顶部：私人电台 + 今日精选双主舞台 + 专属主题电台网格 */
export function buildHomeRecStage({ stationsData, forYou, askDaily, loadForYou, navigate, rerender }) {
  const rs = musicRadio.state();
  const stations = stationsData?.stations || [];
  const primary = stations.find((s) => s.id === 'personal') || { id: 'personal', title: '私人电台', tag: '无限漫游', covers: [] };
  const styles = stationsData?.styles || forYou?.styles || STYLES_DEFAULT;
  const curStyle = rs.style || stationsData?.style || forYou?.style || 'balanced';
  const dailySongs = forYou?.daily?.songs || [];
  const freshSongs = forYou?.fresh?.songs || [];
  const radioPlay = el('button', {
    type: 'button',
    class: 'spm-stage-fab',
    onclick: async (e) => {
      e.stopPropagation();
      const current = musicRadio.state();
      if (onStation(current, 'personal')) await musicPlayer.toggle();
      else if (!current.busy && current.active && current.station?.id === 'personal') await returnToStation('personal', curStyle);
      else if (!current.busy) await musicRadio.start('personal', { style: curStyle });
    },
  });

  const radioStage = el('div', {
    class: 'spm-hero-stage is-radio',
    onclick: () => navigate('radio', null, { user: true }),
  },
    el('div', { class: 'spm-stage-art' }, coverMosaic(primary.covers, 180), radioPlay),
    el('div', { class: 'spm-stage-body' },
      el('span', { class: 'spm-stage-kicker' }, spIcon('radio'), el('span', { class: 'spm-radio-label' })),
      el('h2', {}),
      // 私人电台的歌由 YouTube Music 挑（2026-12-06），熟悉 / 探索那几档管不到它，这里不摆
      el('div', { class: 'spm-stage-row' },
        chip('驾驶舱', 'sliders', (e) => { e.stopPropagation(); navigate('radio', null, { user: true }); }))));
  paintHomePersonalRadio(radioStage, rs);

  const dailyCovers = dailySongs.slice(0, 4).map((x) => x.coverArt || x);
  const dailyPlay = el('button', {
    type: 'button',
    class: 'spm-stage-fab is-ghost',
    'aria-label': '播放今日精选',
    onclick: async (e) => {
      e.stopPropagation();
      if (dailySongs.length) {
        await musicPlayer.play(dailySongs, 0);
      } else {
        const control = musicPlayer.controlVersion();
        const r = await askDaily(false, true);
        // Keep the discovered list, but never override a newer playback action.
        if (musicPlayer.controlVersion() === control) {
          if (r?.daily?.songs?.length) await musicPlayer.play(r.daily.songs, 0);
          else toast(r?.reason || '暂时没取到今日精选，稍后再试。', 'error');
        }
        rerender();
      }
    },
  }, spIcon('play'));

  const dailyStage = el('div', {
    class: 'spm-hero-stage is-daily',
    onclick: () => navigate('foryou', 'daily', { user: true }),
  },
    el('div', { class: 'spm-stage-art' }, coverMosaic(dailyCovers, 180), dailyPlay),
    el('div', { class: 'spm-stage-body' },
      el('span', { class: 'spm-stage-kicker' }, spIcon('sun'), el('span', {}, dailySongs.length ? `今日精选 · ${dailySongs.length} 首` : '今日精选')),
      el('h2', {}, dailySongs.length ? `${dailySongs[0].title}` : '还没有今日精选'),
      el('div', { class: 'spm-stage-row' },
        chip('查看歌单', null, (e) => { e.stopPropagation(); navigate('foryou', 'daily', { user: true }); }),
        chip(freshSongs.length ? `新发现 · ${freshSongs.length}` : '新发现', 'sparkles', (e) => { e.stopPropagation(); navigate('foryou', 'fresh', { user: true }); }),
        iconBtn('refresh', '换一批今日精选', async (e) => {
          e.stopPropagation();
          toast('正在换一批今日精选…');
          await askDaily(true, true);
          await loadForYou(true);
          rerender();
        }))));

  return [
    el('div', { class: 'spm-dual-stage' }, radioStage, dailyStage),
    buildStationGrid(stations, { title: '专属主题电台' }),
  ].filter(Boolean);
}

/** 统一无限流「电台」驾驶舱页 */
export async function buildRadioCockpitPage({ navigate, rerender, openQueue, setAvoid, tuneDraft = { value: '', edits: 0 }, onTuneBlur }) {
  const [stData, avoidRes] = await Promise.all([
    musicRadio.loadStations(),
    api('/api/music/avoid').catch(() => ({ songs: [] })),
  ]);
  const rs = musicRadio.state();
  const snap = musicPlayer.snapshot();
  const cur = snap.song;
  const upcoming = rs.active && snap.index >= 0 ? snap.queue.slice(snap.index + 1, snap.index + 16) : [];
  const stations = stData?.stations || rs.stations || [];
  const styles = stData?.styles || rs.styles || STYLES_DEFAULT;
  const curStyle = rs.style || stData?.style || 'balanced';
  const avoided = avoidRes?.songs || [];

  // 一句话定调输入框
  const tuneButton = el('button', { type: 'submit', class: 'sp-chip-btn spm-chip-primary spm-tune-submit' });
  function paintTuneAction(button, pending, busy) {
    if (!button) return;
    button.setAttribute('aria-disabled', String(pending || busy));
    button.textContent = pending ? '定调中…' : '定调开播';
  }
  paintTuneAction(tuneButton, Boolean(tuneDraft.pending), rs.busy);
  const promptInput = el('input', {
    type: 'text',
    class: 'spm-tune-input',
    placeholder: '说一句此刻想听的氛围，例如：深夜安静的日系女声翻唱、别太吵…',
    'aria-label': '一句话定调电台',
    maxlength: '120',
    value: tuneDraft.value,
    oninput: (e) => { tuneDraft.value = e.currentTarget.value; tuneDraft.edits += 1; },
  });
  const tuneIme = createImeTracker(promptInput);
  promptInput.addEventListener('keydown', (e) => {
    // 候选刚确认时可能还跟着一次 Enter；让原生输入法完成，只有随后的明确确认才开播。
    if (e.key === 'Enter' && !tuneIme.isComposing() && tuneIme.isInGraceWindow()
      && !e.isComposing && e.keyCode !== 229 && e.which !== 229) e.preventDefault();
  });
  const tuneForm = el('form', {
    class: 'spm-tune-form',
    onfocusout: (e) => {
      if (!e.relatedTarget || !e.currentTarget.contains(e.relatedTarget)) onTuneBlur?.();
    },
    onsubmit: async (e) => {
      e.preventDefault();
      if (tuneIme.isComposing() || tuneDraft.pending || musicRadio.state().busy) return;
      const edits = tuneDraft.edits;
      const submitted = promptInput.value;
      const text = submitted.trim();
      if (!text) return;
      const surface = tuneForm.closest('.spm-page');
      tuneDraft.pending = true;
      paintTuneAction(tuneButton, true, false);
      try {
        const ok = await musicRadio.tune(text);
        if (ok && tuneDraft.edits === edits) {
          tuneDraft.value = '';
          const input = surface?.querySelector('.spm-tune-input') || promptInput;
          if (input.value === submitted) input.value = '';
        }
      } finally {
        tuneDraft.pending = false;
        // Playback notifications may have replaced the form while the request was in flight.
        const button = surface?.querySelector('.spm-tune-submit') || tuneButton;
        paintTuneAction(button, false, musicRadio.state().busy);
        rerender();
      }
    },
  }, spIcon('sparkles'), promptInput, tuneButton);

  // 当前播放驾驶舱卡片（无重框，以当前封面与实时调舵为核心）
  // 私人电台、单曲电台的歌由 YouTube Music 挑，熟悉 / 探索那几档对它们不起作用
  const sid = String(rs.station?.id || 'personal');
  const nativeYtm = sid === 'personal' || sid.startsWith('song:');
  const cockpitArt = cur ? coverImg(cur, 300, 'spm-cockpit-cover', cur.title || '') : coverMosaic(stations[0]?.covers || [], 180);
  const likeBtn = chip(cur?.starred ? '已喜欢' : '多来这类', cur?.starred ? 'heartFill' : 'heart', async () => {
    if (!cur) return;
    await toggleStar(cur);
    rerender();
  }, cur?.starred ? 'is-active' : '');
  const dislikeBtn = chip('不喜欢 · 立刻换路数', 'ban', async () => {
    if (!cur) return;
    await musicRadio.dislikeCurrent();
    rerender();
  });
  const stationId = rs.station?.id || 'personal';
  const stationTitle = rs.station?.title || '私人电台';
  const listening = onStation(rs, stationId);
  const running = ['playing', 'loading'].includes(snap.status);
  const mainAction = listening
    ? chip(running ? '暂停' : '继续听', running ? 'pause' : 'play', async () => { await musicPlayer.toggle(); rerender(); }, 'spm-chip-primary')
    : rs.active
      ? chip(`回到${stationTitle}`, 'play', async () => { await returnToStation(stationId, curStyle); rerender(); }, 'spm-chip-primary')
      : chip(rs.busy ? '开播中…' : '开启私人电台', 'play', async () => { await musicRadio.start('personal', { style: curStyle }); rerender(); }, 'spm-chip-primary');

  const cockpit = el('section', { class: 'spm-cockpit' },
    el('div', { class: 'spm-cockpit-top' },
      el('div', { class: 'spm-cockpit-art' }, cockpitArt),
      el('div', { class: 'spm-cockpit-main' },
        el('div', { class: 'spm-cockpit-kicker' },
          spIcon('radio'),
          el('span', {}, listening ? `${running ? '正在收听' : '已暂停'} · ${stationTitle}` : rs.active ? `队列保留 · ${stationTitle}` : '无限流电台就绪'),
          rs.station?.tag ? el('em', {}, rs.station.tag) : null),
        el('h1', {}, cur ? (cur.title || '未知曲目') : '私人电台'),
        el('p', { class: 'spm-cockpit-sub' }, cur ? [cur.artist, cur.reasonTag].filter(Boolean).join(' · ') : '点一下即刻开播，边听边按你的红心与跳过实时转向'),
        el('div', { class: 'spm-row spm-cockpit-acts' },
          mainAction,
          cur ? likeBtn : null,
          cur ? chip('暂时听腻了', 'moon', async () => { await setSongMoment(cur, 'cool'); rerender(); }, 'spm-moment') : null,
          cur ? chip('还想继续听', 'sparkles', async () => { await setSongMoment(cur, 'more'); rerender(); }, 'spm-moment') : null,
          listening && cur ? dislikeBtn : null,
          rs.active ? chip('换一批队列', 'refresh', async () => { await musicRadio.refreshUpcoming(); rerender(); }) : null))),
    el('div', { class: 'spm-cockpit-bar' },
      nativeYtm ? null : styleSegment(curStyle, styles, async (id) => {
        await musicRadio.setStyle(id);
        rerender();
      }),
      tuneForm));

  // 接下来待播列表预览（支持直接点播或单首踢出）；真实渲染出待播曲目行时上报呈现
  if (upcoming.length) reportRecPresented(upcoming);
  const upcomingSect = rs.active ? el('section', { class: 'spm-sect' },
    el('h2', {}, '接下来将播',
      el('small', {}, `${upcoming.length} 首缓冲 · 播完自动续流`),
      chip('完整队列', 'queue', openQueue)),
    upcoming.length
      ? el('div', { class: 'spm-tracks' }, ...upcoming.map((s, idx) => {
        const realIdx = snap.index + 1 + idx;
        const title = s.title || '未知曲目';
        return el('div', { class: 'spm-tr spm-radio-up', 'data-song-id': s.id },
          el('button', {
            type: 'button',
            class: 'spm-radio-up-play',
            'aria-label': s.artist ? `播放 ${title} · ${s.artist}` : `播放 ${title}`,
            onclick: () => musicPlayer.jump(realIdx),
          },
            coverImg(s, 80, 'spm-thumb'),
            el('span', { class: 'spm-t' }, el('span', {}, title)),
            el('span', { class: 'spm-a' }, s.artist || ''),
            el('span', { class: s.reasonTag ? 'spm-radio-up-reason spm-src-pill' : 'spm-radio-up-reason' }, s.reasonTag || ''),
            el('span', { class: 'spm-d num' }, s.duration ? mmss(s.duration) : '')),
          iconBtn('close', s.artist ? `从接下来移除 ${title} · ${s.artist}` : `从接下来移除 ${title}`, async () => {
            await musicPlayer.command('remove', { index: realIdx });
            rerender();
          }));
      }))
      : el('p', { class: 'spm-note' }, rs.refilling ? '正在后台补歌…' : '正在准备下一批曲目…')) : null;

  // 收拢的轻量设置与少放列表（默认折叠，不喧宾夺主）
  const a = musicAuto.state();
  const tog = (title, sub, get, set) => {
    const btn = el('button', {
      type: 'button', class: 'spm-tog', 'aria-pressed': String(Boolean(get())), 'aria-label': title,
      onclick: async () => {
        btn.disabled = true;
        try { await set(!get()); } catch { toast('没改成，稍后再试', 'error'); }
        btn.disabled = false;
        btn.setAttribute('aria-pressed', String(Boolean(get())));
      },
    });
    return el('div', { class: 'spm-switch' }, el('div', {}, el('strong', {}, title), el('small', {}, sub)), btn);
  };
  const settingsBox = el('details', { class: 'spm-sect spm-radio-settings' },
    el('summary', { class: 'spm-radio-settings-sum' }, spIcon('sliders'), el('span', {}, `电台偏好与少放列表（${avoided.length}）`)),
    el('div', { class: 'spm-radio-settings-body' },
      tog('普通歌单播完自动续播', '非电台队列放完时自动接歌', () => musicAuto.state().on, (v) => musicAuto.setOn(v)),
      tog('对话点歌', '允许在对话中替你点歌和排歌', () => musicSession.enabled(), (v) => musicSession.setEnabled(v)),
      a.bringAvailable ? tog('每日库外新歌', '每天自动从曲库外挑最多 5 首收进「库外新歌」', () => musicAuto.state().bringOn, (v) => musicAuto.setBring(v)) : null,
      el('div', { class: 'spm-avoid-wrap' },
        el('h3', {}, '少放的歌'),
        avoided.length
          ? el('div', { class: 'spm-tracks' }, ...avoided.map((s) => el('div', { class: 'spm-avoid' },
            el('span', { class: 'spm-t' }, el('span', {}, s.title || '未知曲目')),
            el('span', { class: 'spm-a' }, s.artist || ''),
            el('button', { type: 'button', class: 'spm-link', onclick: () => setAvoid(s, false) }, '恢复'))))
          : el('p', { class: 'spm-note' }, '还没有。点播放器红心旁的「跳过此类」就会收在这里。'))));

  return [
    cockpit,
    upcomingSect,
    buildStationGrid(stations, { onStarted: () => rerender(), title: '切换主题电台' }),
    settingsBox,
  ].filter(Boolean);
}
