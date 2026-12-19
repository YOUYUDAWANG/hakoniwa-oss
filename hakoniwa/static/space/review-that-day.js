// 箱庭新空间 · 复盘「那一天手账」模块（review-that-day.js，2026-11-28 升级）
// 主体：分时段轨迹还原（你在干什么）+ 虹夏读心猜测（她猜你在想什么）+ 就地纠偏闭环（猜中了 / 想歪了补记 + 顺便跟她聊聊）。
// 个人日记（非自动拼凑）独立保留；当日零碎原话统一收进折叠留痕，不再首屏刷屏。

import { el, api, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { openSharedArtViewer } from './music-art-lightbox.js';
import { musicPlayer } from '../views/os-music.js';
import {
  generateDayTecho,
  submitDayTechoFeedback,
  getFixtureDayTecho,
  fetchDayTechoInsights,
} from './review-ops-api.js';

function isFixtureMode() {
  try {
    return new URLSearchParams(window.location.search).get('fixture') === '1';
  } catch {
    return false;
  }
}

function splitDiaryBodyAndQuotes(raw) {
  const txt = String(raw || '').trim();
  if (!txt) return { prose: '', quotes: [] };
  const marker = '\n\n---原话依据---\n';
  if (txt.includes(marker)) {
    const [prose, qPart] = txt.split(marker);
    const quotes = qPart.split('\n').map((s) => s.trim()).filter(Boolean);
    return { prose: prose.trim(), quotes };
  }
  if (txt.startsWith('原话：\n') && txt.includes('\n\n整理：\n')) {
    const [qHead, prose] = txt.split('\n\n整理：\n');
    const quotes = qHead.replace(/^原话：\n/, '').split('\n').map((s) => s.trim()).filter(Boolean);
    return { prose: prose.trim(), quotes };
  }
  return { prose: txt, quotes: [] };
}

function renderWordQuote(w) {
  return el('li', { class: 'sp-rev-thatday-quote' },
    w.at ? el('span', { class: 'sp-rev-thatday-clock num' }, w.at) : null,
    el('span', { class: 'sp-rev-thatday-qtext' }, `「${w.text || ''}」`),
    w.where ? el('small', { class: 'sp-rev-thatday-where' }, w.where) : null,
  );
}

let musicIntent = 0;
async function playArtifactSong(art, trigger) {
  if (!art?.song_id) return;
  if (isFixtureMode()) {
    toast(`正在播放《${art.title || '这首歌'}》`);
    return;
  }
  const intent = ++musicIntent;
  const revision = musicPlayer.controlVersion();
  const stillHere = () => trigger.isConnected && intent === musicIntent;
  try {
    let track = null;
    if (String(art.song_id).startsWith('online:')) {
      track = { id: art.song_id, title: art.title || '未知曲目', artist: art.artist || '' };
    } else {
      const res = await api(`/api/music/song/${encodeURIComponent(art.song_id)}`).catch(() => null);
      track = res?.song || { id: art.song_id, title: art.title || '未知曲目', artist: art.artist || '' };
    }
    if (!stillHere() || musicPlayer.controlVersion() !== revision) return;
    const result = await musicPlayer.play([track], 0);
    if (!stillHere() || result?.reason === 'superseded') return;
    if (result?.ok === false) throw new Error('playback_failed');
    if (String(musicPlayer.current()?.id || '') === String(art.song_id)) toast(`正在播放《${art.title || '这首歌'}》`);
  } catch {
    if (stillHere()) toast('暂时没能播放这首歌', 'error');
  }
}

function buildArtifactsStrip(artifacts) {
  const list = Array.isArray(artifacts) ? artifacts.filter((a) => a && (a.kind === 'art' || a.kind === 'song')).slice(0, 2) : [];
  if (!list.length) return null;
  return el('div', { class: 'sp-rev-techo-artifacts', 'data-techo-artifacts': '1' },
    ...list.map((art) => {
      if (art.kind === 'art' && (art.thumb_url || art.image_url)) {
        const img = el('img', {
          class: 'sp-rev-techo-art-thumb',
          src: art.thumb_url || art.image_url,
          alt: art.title || '当日作品',
          loading: 'lazy',
        });
        img.addEventListener('error', () => {
          if (art.image_url && !img.dataset.fb) {
            img.dataset.fb = '1';
            img.src = art.image_url;
          }
        });
        return el('button', {
          type: 'button',
          class: 'sp-rev-techo-art-chip',
          onclick: () => openSharedArtViewer({
            items: [{ url: art.image_url || art.thumb_url, thumb_url: art.thumb_url, title: art.title || '当日作品' }],
            initialIndex: 0,
          }),
        },
          img,
          el('span', { class: 'sp-rev-techo-art-label' }, art.title || '画桌作品'),
        );
      }
      if (art.kind === 'song' && art.title) {
        const timesTxt = Number(art.plays) > 1 ? ` ×${Number(art.plays)}` : '';
        return el('button', {
          type: 'button',
          class: 'sp-rev-techo-song-chip',
          onclick: (e) => void playArtifactSong(art, e.currentTarget),
        },
          spIcon('play'),
          el('span', { class: 'sp-rev-techo-song-label' }, `《${art.title}》${timesTxt}`),
        );
      }
      return null;
    }),
  );
}

function buildGuessBlock({
  dateStr,
  targetId,
  slotLabel,
  doingText = '',
  guessText = '',
  feedback = null,
  kickerLabel = '她猜你当时在想',
  onAskNijika = null,
  onUpdated = null,
}) {
  if (!guessText) return null;
  const verdict = feedback?.verdict || '';
  const savedNote = String(feedback?.note || '').trim();

  const editorWrap = el('div', { class: 'sp-rev-techo-editor', hidden: true });
  const input = el('textarea', {
    class: 'sp-rev-input sp-rev-techo-textarea',
    rows: '2',
    placeholder: '其实我当时在想…（写一句就行，会留在手账里并告诉她）',
    'aria-label': '补充当时真实的想法',
  });
  input.value = savedNote;

  let editorOpener = null;
  function setEditorOpen(open, opener = null, restore = true) {
    editorWrap.hidden = !open;
    offBtn.setAttribute('aria-expanded', String(open));
    if (open) {
      editorOpener = opener;
      input.focus();
    } else {
      const target = opener || editorOpener;
      editorOpener = null;
      if (restore && target?.isConnected) target.focus({ preventScroll: true });
    }
  }

  let busy = false;
  const doSubmit = async (nextVerdict, nextNote = '') => {
    if (busy) return;
    busy = true;
    saveBtn.disabled = true;
    spotBtn.disabled = true;
    offBtn.disabled = true;
    try {
      const res = await submitDayTechoFeedback({
        date: dateStr,
        targetId,
        verdict: nextVerdict,
        note: nextNote,
      });
      setEditorOpen(false, null, false);
      if (nextVerdict === 'spot_on') toast('已记下：猜中了');
      else if (nextVerdict === 'off_mark') toast(nextNote ? '已记进手账，并转告小夏更新理解' : '已标记想歪了，并转告小夏');
      onUpdated?.(res.day_page || null, res.techo || null);
    } catch (err) {
      toast(err?.message || '保存没成功', 'error');
    } finally {
      busy = false;
      saveBtn.disabled = false;
      spotBtn.disabled = false;
      offBtn.disabled = false;
    }
  };

  input.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      setEditorOpen(false);
    } else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      void doSubmit('off_mark', input.value.trim());
    }
  });

  const openChatWithContext = (draftNote = '') => {
    if (!onAskNijika) return;
    const myPart = draftNote ? `其实我当时真实在想的是：「${draftNote}」。` : '但你这里猜歪了，我想跟你说说我当时真正在想什么：';
    onAskNijika({
      area: '那一天手账',
      title: `${dateStr} · ${slotLabel}`,
      prompt: `关于 ${dateStr} 手账里「${slotLabel}」这段（当时在做的事：${doingText || '整日状态'}），你猜我在想：「${guessText}」。${myPart}`,
      focusInput: true,
    });
  };

  const saveBtn = el('button', {
    type: 'button',
    class: 'sp-rev-techo-save-btn',
    onclick: () => void doSubmit('off_mark', input.value.trim()),
  }, '记下并告诉她');

  const chatFromEditorBtn = onAskNijika ? el('button', {
    type: 'button',
    class: 'sp-rev-techo-link-btn',
    onclick: () => openChatWithContext(input.value.trim()),
  }, '顺便跟她聊聊 →') : null;

  const cancelBtn = el('button', {
    type: 'button',
    class: 'sp-rev-techo-link-btn',
    onclick: () => setEditorOpen(false),
  }, '取消');

  editorWrap.append(
    input,
    el('div', { class: 'sp-rev-techo-editor-acts' }, saveBtn, chatFromEditorBtn, cancelBtn),
  );

  const spotBtn = el('button', {
    type: 'button',
    class: `sp-rev-techo-fb-btn${verdict === 'spot_on' ? ' is-spot-on' : ''}`,
    'aria-pressed': verdict === 'spot_on' ? 'true' : 'false',
    onclick: () => void doSubmit(verdict === 'spot_on' ? 'clear' : 'spot_on', ''),
  }, verdict === 'spot_on' ? '✓ 猜中了' : '猜中了');

  const offBtn = el('button', {
    type: 'button',
    class: `sp-rev-techo-fb-btn${verdict === 'off_mark' ? ' is-off-mark' : ''}`,
    'aria-expanded': 'false',
    onclick: (e) => setEditorOpen(editorWrap.hidden, e.currentTarget),
  }, verdict === 'off_mark' ? '想歪了 · 改' : '想歪了');

  const correctionBanner = verdict === 'off_mark'
    ? el('div', { class: 'sp-rev-techo-truth', 'data-techo-truth': targetId },
      el('span', { class: 'sp-rev-techo-truth-label' }, savedNote ? '你当时真实在想' : '已标为想歪了'),
      savedNote ? el('p', { class: 'sp-rev-techo-truth-text' }, savedNote) : null,
      el('div', { class: 'sp-rev-techo-truth-acts' },
        el('button', {
          type: 'button',
          class: 'sp-rev-techo-link-btn',
          onclick: (e) => setEditorOpen(true, e.currentTarget),
        }, savedNote ? '修改' : '补一句真实想法'),
        onAskNijika ? el('button', {
          type: 'button',
          class: 'sp-rev-techo-link-btn',
          onclick: () => openChatWithContext(savedNote),
        }, '顺便跟她聊聊 →') : null,
        el('button', {
          type: 'button',
          class: 'sp-rev-techo-link-btn is-muted',
          onclick: () => void doSubmit('clear', ''),
        }, '撤回标记'),
      ),
    )
    : null;

  return el('div', {
    class: `sp-rev-techo-guess${verdict ? ` has-${verdict}` : ''}`,
    'data-techo-target': targetId,
  },
    el('div', { class: 'sp-rev-techo-guess-head' },
      el('span', { class: 'sp-rev-techo-kicker' }, kickerLabel),
      el('div', { class: 'sp-rev-techo-fb-bar' }, spotBtn, offBtn),
    ),
    el('p', { class: 'sp-rev-techo-guess-text' }, guessText),
    correctionBanner,
    editorWrap,
  );
}

function foldedInstruments(creations) {
  const bySlug = new Map();
  for (const item of Array.isArray(creations) ? creations : []) {
    const slug = String(item?.slug || '').trim();
    if (item?.lifecycle !== 'folded' || !slug || slug.length > 120 || bySlug.has(slug)) continue;
    bySlug.set(slug, item);
  }
  if (!bySlug.size) return null;
  const rows = [...bySlug].map(([slug, item]) =>
    el('li', {},
      el('a', {
        class: 'sp-rev-ghost-btn',
        href: `/static/lab/ephemeral/?${new URLSearchParams({ slug, archived: '1' })}`,
        target: '_blank',
        rel: 'noopener',
      }, item.title || '封存器物'),
      item.chapter_note || item.state_summary
        ? el('p', { class: 'sp-rev-kept-text' }, item.chapter_note || item.state_summary)
        : null));
  return el('details', { class: 'sp-rev-noise-fold', 'data-day-page': 'folded-instruments' },
    el('summary', {}, `日页收录的器物 · ${rows.length} 件`), el('ul', { class: 'sp-rev-noise-list' }, ...rows));
}

export function buildThatDaySection(dayPage, {
  date = '',
  isToday = false,
  llmReady = true,
  diaryAction = null,
  onAskNijika = null,
  onDayPageUpdated = null,
} = {}) {
  const pObj = dayPage?.page || null;
  const dateStr = String(date || dayPage?.date || pObj?.date || '').trim();
  const keptWords = Array.isArray(pObj?.words) ? pObj.words : [];
  const allDiary = Array.isArray(pObj?.journal) ? pObj.journal.filter((j) => j && j.body) : [];
  const keptSongs = Array.isArray(pObj?.music?.top) ? pObj.music.top.slice(0, 5) : [];
  const keptPhotos = Number(pObj?.photos?.count) || 0;
  const keptDrawn = Array.isArray(pObj?.drawn) ? pObj.drawn : [];
  const keptPlaces = Array.isArray(pObj?.places) ? pObj.places : [];
  const keptEvents = Array.isArray(pObj?.events) ? pObj.events : [];
  const keptMade = Array.isArray(pObj?.made) ? pObj.made : [];
  const keptReading = Array.isArray(pObj?.reading?.books) ? pObj.reading.books : [];
  const keptHighlights = Array.isArray(pObj?.reading?.highlights) ? pObj.reading.highlights.filter((h) => h && h.quote) : [];
  const folded = foldedInstruments(pObj?.creations);

  const rawTecho = pObj?.techo || (isFixtureMode() && dateStr ? getFixtureDayTecho(dateStr) : null);
  const techo = rawTecho && Array.isArray(rawTecho.chapters) && rawTecho.chapters.length ? rawTecho : null;

  // 有了分时段手账后，旧机器自动拼凑的流水账退场；本人亲手写或采访整理的个人日记独立保留
  const personalDiary = techo
    ? allDiary.filter((j) => !(j.source === 'talk' && j.created_by === 'butler'))
    : allDiary;

  const keptAt = dayPage?.frozen_at ? new Date(dayPage.frozen_at) : null;
  const keptLabel = dayPage?.frozen
    ? (keptAt && !Number.isNaN(keptAt.getTime())
      ? `${keptAt.getMonth() + 1}月${keptAt.getDate()}日定稿封存${Number(dayPage.versions) > 1 ? ` · v${dayPage.version}` : ''}`
      : '已定稿封存')
    : (isToday ? '今日实时' : '实时汇集');

  const memoryPills = [
    keptSongs.length
      ? el('span', { class: 'sp-rev-thatday-pill' }, `在听 ${keptSongs.slice(0, 3).map((sg) => `《${sg.title}》${sg.times > 1 ? `×${sg.times}` : ''}`).join(' ')}`)
      : null,
    keptPlaces.length
      ? el('span', { class: 'sp-rev-thatday-pill' }, `到过 ${[...new Set(keptPlaces.map((pl) => pl.name).filter(Boolean))].slice(0, 3).join(' · ')}`)
      : null,
    keptPhotos > 0
      ? el('span', { class: 'sp-rev-thatday-pill num' }, `留下 ${keptPhotos} 张照片`)
      : null,
    keptReading.length
      ? el('a', { class: 'sp-rev-thatday-pill', href: `#/space/books?id=${keptReading[0].book_id}`, 'data-day-page': 'reading' },
        `读了 ${keptReading.slice(0, 2).map((b) => `《${b.title}》${b.minutes} 分钟${b.percent ? `（到 ${b.percent}%）` : ''}`).join(' ')}`)
      : null,
    (keptEvents.length + keptMade.length) > 0
      ? el('span', { class: 'sp-rev-thatday-pill' }, [
          keptEvents[0]?.title ? `经历：${keptEvents[0].title}` : '',
          keptMade.length ? `推进 ${keptMade.length} 项交付` : '',
        ].filter(Boolean).join(' · '))
      : null,
  ].filter(Boolean);

  const regenLabel = techo
    ? (isToday ? '更新至今' : '重新还原')
    : (isToday ? '还原今日至今' : '按轨迹还原这一天');

  const regenBtn = (llmReady && dateStr) ? el('button', {
    type: 'button',
    class: `sp-rev-ghost-btn sp-rev-techo-regen${!techo ? ' is-primary-hint' : ''}`,
    onclick: async () => {
      if (regenBtn.disabled) return;
      regenBtn.disabled = true;
      regenBtn.textContent = '正在还原…';
      try {
        const res = await generateDayTecho(dateStr);
        toast('已按全天轨迹生成手账');
        onDayPageUpdated?.(res.day_page || null, res.techo || null);
      } catch (err) {
        toast(err?.message || '手账生成失败', 'error');
      } finally {
        if (regenBtn.isConnected) {
          regenBtn.disabled = false;
          regenBtn.textContent = regenLabel;
        }
      }
    },
  }, regenLabel) : null;

  const techoNode = techo ? el('div', { class: 'sp-rev-techo', 'data-day-page': 'techo' },
    techo.lead ? el('p', { class: 'sp-rev-techo-lead' }, techo.lead) : null,
    el('div', { class: 'sp-rev-techo-list' },
      ...techo.chapters.map((ch, idx) => {
        const cid = String(ch.id || `ch-${idx + 1}`);
        const slotTitle = [ch.time, ch.title].filter(Boolean).join(' ');
        const clues = Array.isArray(ch.clues) ? ch.clues.filter(Boolean) : [];
        return el('article', { class: 'sp-rev-techo-row', 'data-techo-chapter': cid },
          el('div', { class: 'sp-rev-techo-slot' },
            ch.time ? el('span', { class: 'sp-rev-techo-clock num' }, ch.time) : null,
            ch.title ? el('span', { class: 'sp-rev-techo-ctitle' }, ch.title) : null,
          ),
          el('div', { class: 'sp-rev-techo-main' },
            ch.doing ? el('p', { class: 'sp-rev-techo-doing' }, ch.doing) : null,
            clues.length ? el('div', { class: 'sp-rev-techo-clues' },
              ...clues.map((c) => el('span', { class: 'sp-rev-techo-clue' }, c)),
            ) : null,
            buildArtifactsStrip(ch.artifacts),
            buildGuessBlock({
              dateStr,
              targetId: cid,
              slotLabel: slotTitle || `时段 ${idx + 1}`,
              doingText: ch.doing || '',
              guessText: ch.guess || '',
              feedback: ch.feedback || null,
              kickerLabel: '她猜你当时在想',
              onAskNijika,
              onUpdated: onDayPageUpdated,
            }),
          ),
        );
      }),
    ),
    techo.overall_guess ? el('div', { class: 'sp-rev-techo-overall' },
      buildGuessBlock({
        dateStr,
        targetId: 'overall',
        slotLabel: '整日整体状态',
        doingText: techo.lead || '',
        guessText: techo.overall_guess,
        feedback: techo.overall_feedback || null,
        kickerLabel: '整日下来她的感觉',
        onAskNijika,
        onUpdated: onDayPageUpdated,
      }),
    ) : null,
  ) : null;

  const readingFold = keptHighlights.length ? el('details', { class: 'sp-rev-noise-fold', 'data-day-page': 'highlights' },
    el('summary', {}, `当日划下的 ${keptHighlights.length} 句`),
    el('ul', { class: 'sp-rev-noise-list' }, ...keptHighlights.map((h) => el('li', {},
      el('span', {}, `「${h.quote}」`),
      el('span', { class: 'sp-rev-kept-text' }, ` ——《${h.title}》${h.chapter ? ` ${h.chapter}` : ''}`),
      h.note ? el('p', { class: 'sp-rev-kept-text' }, h.note) : null)))) : null;

  if (!regenBtn && !techo && !personalDiary.length && !keptWords.length && !keptDrawn.length && !memoryPills.length && !folded && !readingFold) return null;

  const calToggleSlot = el('span', { class: 'sp-rev-techo-cal-slot' });
  const calPanel = el('div', { class: 'sp-rev-techo-cal-panel', hidden: true, 'data-techo-calibration': '1' });
  const patternsSlot = el('div', { class: 'sp-rev-techo-patterns-slot', hidden: true, 'data-techo-patterns': '1' });

  const section = el('section', { class: `sp-rev-block sp-rev-thatday${techo ? '' : ' is-compact'}`, 'data-day-page': 'card' },
    el('div', { class: 'sp-rev-thatday-head' },
      el('div', { class: 'sp-rev-thatday-title-grp' },
        el('h2', { class: 'sp-rev-h2' }, '那一天手账'),
        el('span', { class: `sp-rev-thatday-badge${dayPage?.frozen ? ' is-frozen' : ''}` }, keptLabel),
        calToggleSlot,
      ),
      regenBtn || diaryAction ? el('div', { class: 'sp-rev-thatday-actions' }, regenBtn, diaryAction) : null,
    ),
    calPanel,
    techoNode,
    patternsSlot,
    personalDiary.length ? el('div', { class: 'sp-rev-thatday-diary', 'data-day-page': 'journal' },
      techo ? el('span', { class: 'sp-rev-techo-subhead' }, '你写的日记') : null,
      ...personalDiary.map((j) => {
        const { prose, quotes } = splitDiaryBodyAndQuotes(j.body);
        return el('div', { class: 'sp-rev-diary-entry' },
          prose ? el('p', { class: 'sp-rev-kept-text' }, prose) : null,
          quotes.length ? el('details', { class: 'sp-rev-noise-fold sp-rev-diary-quotes' },
            el('summary', {}, `日记原话依据（${quotes.length} 句）`),
            el('ul', { class: 'sp-rev-noise-list' }, ...quotes.map((q) => el('li', {}, q))),
          ) : null,
        );
      }),
    ) : null,
    keptDrawn.length ? el('div', { class: 'sp-rev-thatday-art' },
      ...keptDrawn.slice(0, 4).map((dr) => el('figure', { class: 'sp-rev-art-card' },
        dr.image_id ? el('img', {
          src: `/api/atelier/images/${dr.image_id}/image`,
          alt: dr.title || '当日画作',
          loading: 'lazy',
        }) : null,
        el('figcaption', {}, dr.title || dr.change || '画桌作品'),
      )),
    ) : null,
    memoryPills.length ? el('div', { class: 'sp-rev-thatday-pills' }, ...memoryPills) : null,
    folded,
    readingFold,
    keptWords.length ? el('details', { class: 'sp-rev-noise-fold sp-rev-words-fold', 'data-day-page': 'words' },
      el('summary', {}, `当日留下的 ${keptWords.length} 句原话`),
      el('ul', { class: 'sp-rev-thatday-quotes is-more' }, ...keptWords.map(renderWordQuote)),
    ) : null,
  );

  // 异步补载近 30 天误判校准备忘与纯统计跨天规律（不阻塞首屏，无数据时完全不占位）
  const renderInsights = (data) => {
    if (!section.isConnected && !isFixtureMode()) return;
    const cal = data?.calibration || null;
    const patterns = Array.isArray(data?.patterns) ? data.patterns.filter((p) => p && p.text) : [];

    calToggleSlot.replaceChildren();
    calPanel.replaceChildren();
    if (cal && Number(cal.total) > 0) {
      const rules = Array.isArray(cal.rules) ? cal.rules : [];
      const btnText = rules.length
        ? `已校准 ${rules.length} 条 · 命中 ${cal.spot_on}/${cal.total}`
        : `命中 ${cal.spot_on}/${cal.total}`;
      const toggleBtn = el('button', {
        type: 'button',
        class: 'sp-rev-techo-cal-btn num',
        'aria-expanded': calPanel.hidden ? 'false' : 'true',
        onclick: () => {
          calPanel.hidden = !calPanel.hidden;
          toggleBtn.setAttribute('aria-expanded', calPanel.hidden ? 'false' : 'true');
        },
      }, btnText);
      calToggleSlot.append(toggleBtn);

      const ratePct = cal.hit_rate != null ? `${Math.round(Number(cal.hit_rate) * 100)}%` : '—';
      calPanel.append(
        el('div', { class: 'sp-rev-techo-cal-head' },
          el('span', { class: 'sp-rev-techo-subhead' }, `近 ${cal.window_days || 30} 天理解校准 · 猜中 ${cal.spot_on}/${cal.total}（${ratePct}）`),
        ),
        rules.length
          ? el('ul', { class: 'sp-rev-techo-cal-list', role: 'list' },
              ...rules.map((r) => el('li', { class: 'sp-rev-techo-cal-item' },
                el('div', { class: 'sp-rev-techo-cal-body' },
                  el('span', { class: 'sp-rev-techo-cal-truth' }, r.truth),
                  el('span', { class: 'sp-rev-techo-cal-meta num' }, `${r.date} ${r.time || ''}`.trim() + (r.old_guess ? ` · 原猜：${r.old_guess}` : '')),
                ),
                el('button', {
                  type: 'button',
                  class: 'sp-rev-techo-link-btn is-muted',
                  onclick: async () => {
                    try {
                      await submitDayTechoFeedback({ date: r.date, targetId: r.target_id, verdict: 'clear' });
                      toast('已移除这条校准');
                      const next = await fetchDayTechoInsights(dateStr);
                      renderInsights(next);
                    } catch (err) {
                      toast(err?.message || '移除没成功', 'error');
                    }
                  },
                }, '移除'),
              )),
            )
          : el('p', { class: 'sp-rev-techo-cal-empty' }, '目前还没写过文字纠偏，碰到想歪的段落点「想歪了」写一句就会记在这里。'),
      );
    } else {
      calPanel.hidden = true;
    }

    patternsSlot.replaceChildren();
    if (patterns.length) {
      patternsSlot.hidden = false;
      patternsSlot.append(
        el('span', { class: 'sp-rev-techo-subhead' }, '近 30 天规律'),
        el('ul', { class: 'sp-rev-techo-pattern-list', role: 'list' },
          ...patterns.map((pt) => el('li', { class: 'sp-rev-techo-pattern-item' },
            el('span', { class: 'sp-rev-techo-pattern-text' }, pt.text),
            pt.evidence ? el('span', { class: 'sp-rev-techo-pattern-ev num' }, pt.evidence) : null,
          )),
        ),
      );
    } else {
      patternsSlot.hidden = true;
    }
  };

  if (dateStr) {
    fetchDayTechoInsights(dateStr).then((res) => {
      if (res?.ok) renderInsights(res);
    }).catch(() => {});
  }

  return section;
}
