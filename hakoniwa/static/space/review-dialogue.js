/**
 * V3 录音正式对话实录视图 + 行内点击说话人名弹层 + 场次合并/拆分面板（R3-2 / R3-4）。
 * 从 review-view.js 外拆以保持单文件精简。
 */

export function turnNodeMatchesIdx(node, targetIdx) {
  if (node.dataset.turnIdx != null && Number(node.dataset.turnIdx) === targetIdx) return true;
  const list = node.dataset.turnIdxs;
  if (!list) return false;
  return list.split(',').some((x) => x !== '' && Number(x) === targetIdx);
}

export function renderCleanNoteBar({ el, open, value, savedNote, onInput, onSubmit }) {
  if (!open) return null;
  const input = el('input', {
    type: 'text',
    class: 'sp-rev-note-input',
    value: value || savedNote || '',
    placeholder: '补充背景，例如：这是我和唐延在西池袋吃烤串的对话',
    oninput: (ev) => onInput(ev.target.value),
    onkeydown: (ev) => {
      if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) {
        ev.preventDefault();
        onSubmit();
      }
    },
  });
  return el('div', { class: 'sp-rev-note-bar' },
    input,
    el('button', {
      type: 'button',
      class: 'sp-rev-clean-chip is-active',
      onclick: () => onSubmit(),
    }, '按此背景整理'),
  );
}

export function renderSpeakerQuickHints({ el, session, onQuickBind }) {
  const speakers = Array.isArray(session.speakers) ? session.speakers : [];
  if (!speakers.length) return null;
  const isUnboundSp = (sp) => Boolean(sp.unbound || session.speaker_map?.[sp.raw_speaker]?.unbound);
  const pills = [];

  const guessLabel = String(session.analysis?.self_speaker || '');
  const guess = !speakers.some((sp) => sp.is_self) && guessLabel
    ? speakers.find((sp) => (sp.speaker_label === guessLabel || sp.raw_speaker === guessLabel) && !isUnboundSp(sp))
    : null;
  if (guess) {
    pills.push(el('span', { class: 'sp-rev-spk-guess', 'data-spk-guess': guess.raw_speaker },
      `${guess.raw_speaker} 是你吗？`,
      el('button', {
        type: 'button',
        class: 'sp-rev-act-btn is-compact',
        'data-spk-action': 'confirm-self',
        onclick: (ev) => onQuickBind(ev, { raw_speaker: guess.raw_speaker, is_self: true }, '已标为本人'),
      }, '是我'),
      el('button', {
        type: 'button',
        class: 'sp-rev-act-btn is-compact is-applied',
        'data-spk-action': 'reject-self',
        onclick: (ev) => onQuickBind(ev, { raw_speaker: guess.raw_speaker, unbind: true }, '已标记为非本人', '操作失败'),
      }, '不是我'),
    ));
  }

  const hintSp = speakers.find((sp) => !sp.is_self && !sp.person_id && sp.hint_person_id && sp.hint_name && !isUnboundSp(sp));
  if (hintSp) {
    pills.push(el('span', { class: 'sp-rev-spk-guess', 'data-spk-hint': hintSp.raw_speaker },
      `「${hintSp.raw_speaker}」是 ${hintSp.hint_name} 吗？`,
      el('button', {
        type: 'button',
        class: 'sp-rev-act-btn is-compact',
        'data-spk-action': 'confirm-hint',
        onclick: (ev) => onQuickBind(ev, { raw_speaker: hintSp.raw_speaker, person_id: hintSp.hint_person_id }, `已标为 ${hintSp.hint_name}`),
      }, '是'),
      el('button', {
        type: 'button',
        class: 'sp-rev-act-btn is-compact is-applied',
        'data-spk-action': 'reject-hint',
        onclick: (ev) => onQuickBind(ev, { raw_speaker: hintSp.raw_speaker, unbind: true }, '已取消候选匹配', '操作失败'),
      }, '不是他'),
    ));
  }

  if (!pills.length) return null;
  return el('div', { class: 'sp-rev-inline-hint' }, ...pills);
}

export function renderInlineSpeakerPopover({
  el,
  toast,
  target,
  peopleList,
  hasAnalysis,
  onSubmit,
  onClose,
}) {
  if (!target) return null;
  const labelShown = target.displayName || target.dialogueSpeaker || target.rawSpeaker || '说话人';
  const personSelect = el('select', { class: 'sp-rev-select', 'aria-label': '选择已有人物档案' },
    el('option', { value: '' }, '选已有人物…'),
    ...peopleList.map((p) => el('option', {
      value: String(p.id),
      selected: target.personId && Number(target.personId) === Number(p.id),
    }, `${p.name}${p.relation ? `（${p.relation}）` : ''}`)),
  );
  const newNameInput = el('input', { type: 'text', class: 'sp-rev-input', placeholder: '或新建人物姓名' });
  const newRelInput = el('input', { type: 'text', class: 'sp-rev-input is-short', placeholder: '关系（可选）' });
  const rememberVoiceCb = target.voiceId
    ? el('input', { type: 'checkbox', checked: true })
    : null;
  const refreshAnalysisCb = hasAnalysis
    ? el('input', { type: 'checkbox', checked: false })
    : null;

  const extraFlags = () => ({
    ...(target.rawSpeaker ? { raw_speaker: target.rawSpeaker } : {}),
    ...(target.dialogueSpeaker ? { dialogue_speaker: target.dialogueSpeaker } : {}),
    ...(Array.isArray(target.turnIdxs) && target.turnIdxs.length ? { turn_idxs: target.turnIdxs } : {}),
    ...(target.voiceId && rememberVoiceCb?.checked ? { voice_id: target.voiceId, remember_voice: true } : {}),
    ...(refreshAnalysisCb?.checked ? { refresh_analysis: true } : {}),
  });

  const submitNamed = () => {
    const pid = personSelect.value ? Number(personSelect.value) : null;
    const nName = newNameInput.value.trim();
    if (!pid && !nName) {
      toast('请选择已有人物或输入新人物姓名');
      return;
    }
    onSubmit({
      ...extraFlags(),
      person_id: pid,
      new_person_name: nName,
      new_person_relation: newRelInput.value.trim(),
    });
  };
  newNameInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) {
      ev.preventDefault();
      submitNamed();
    }
  });

  return el('div', {
    class: 'sp-rev-spk-popover',
    'data-spk-popover': target.key,
    onclick: (ev) => ev.stopPropagation(),
  },
    el('div', { class: 'sp-rev-spk-pop-head' },
      el('span', { class: 'sp-rev-spk-editor-lbl' }, `将「${labelShown}」设为`),
      el('button', {
        type: 'button',
        class: 'sp-rev-spk-pop-close',
        'aria-label': '关闭认人面板',
        onclick: () => onClose(),
      }, '×'),
    ),
    el('div', { class: 'sp-rev-spk-pop-row' },
      el('button', {
        type: 'button',
        class: 'sp-rev-act-btn is-compact',
        'data-spk-action': 'set-self',
        onclick: () => onSubmit({ ...extraFlags(), is_self: true }),
      }, '标为我自己'),
      personSelect,
      newNameInput,
      newRelInput,
      el('button', {
        type: 'button',
        class: 'sp-rev-act-btn is-compact',
        'data-spk-action': 'save-bind',
        onclick: submitNamed,
      }, '保存绑定'),
      (target.isBound || target.isSelf) ? el('button', {
        type: 'button',
        class: 'sp-rev-act-btn is-compact is-applied',
        'data-spk-action': 'unbind',
        onclick: () => onSubmit({ ...extraFlags(), unbind: true }),
      }, '解除绑定') : null,
    ),
    (rememberVoiceCb || refreshAnalysisCb) ? el('div', { class: 'sp-rev-spk-pop-opts' },
      rememberVoiceCb ? el('label', { class: 'sp-rev-spk-opt' }, rememberVoiceCb, el('span', {}, '顺便记住这个声音')) : null,
      refreshAnalysisCb ? el('label', { class: 'sp-rev-spk-opt' }, refreshAnalysisCb, el('span', {}, '改完刷新复盘要点')) : null,
    ) : null,
  );
}

export function renderSessionSplitMergeBar({
  el,
  open,
  session,
  activeSessions,
  chapters,
  busy,
  onMerge,
  onSplit,
}) {
  if (!open) return null;
  const idx = activeSessions.findIndex((x) => Number(x.id) === Number(session.id));
  const prevSess = idx > 0 ? activeSessions[idx - 1] : null;
  const nextSess = idx >= 0 && idx < activeSessions.length - 1 ? activeSessions[idx + 1] : null;
  const splitChoices = (Array.isArray(chapters) ? chapters : []).slice(1).filter((ch) => ch.chunk_id);

  return el('div', { class: 'sp-rev-split-panel', 'data-split-merge-panel': '1' },
    (prevSess || nextSess) ? el('div', { class: 'sp-rev-split-row' },
      el('span', { class: 'sp-rev-spk-kicker' }, '合并相邻场次'),
      prevSess ? el('button', {
        type: 'button',
        class: 'sp-rev-clean-chip',
        disabled: busy,
        'data-merge-with': String(prevSess.id),
        onclick: () => onMerge([prevSess.id, session.id]),
      }, `与上一场合并（${prevSess.start_time} ${prevSess.title.slice(0, 12)}）`) : null,
      nextSess ? el('button', {
        type: 'button',
        class: 'sp-rev-clean-chip',
        disabled: busy,
        'data-merge-with': String(nextSess.id),
        onclick: () => onMerge([session.id, nextSess.id]),
      }, `与下一场合并（${nextSess.start_time} ${nextSess.title.slice(0, 12)}）`) : null,
    ) : null,
    splitChoices.length ? el('div', { class: 'sp-rev-split-row' },
      el('span', { class: 'sp-rev-spk-kicker' }, '从某一段起拆成两场'),
      ...splitChoices.map((ch) => el('button', {
        type: 'button',
        class: 'sp-rev-clean-chip num',
        disabled: busy,
        'data-split-chunk': String(ch.chunk_id),
        onclick: () => onSplit(ch.chunk_id),
      }, `从片段 ${ch.index}（${ch.label}）起拆开`)),
    ) : null,
    (!prevSess && !nextSess && !splitChoices.length)
      ? el('p', { class: 'sp-rev-quiet-line' }, '当天仅此一段录音，暂无可合并或可拆分的边界。')
      : null,
  );
}

export function buildDialogueRows({
  el,
  dialogueObj,
  turns,
  activeAnchorTurnIdx,
  activeAnchorQuote,
  anchoredTurnIndices,
  highlightTurnText,
  focusTranscriptTurn,
  activeSpeakerPopoverKey,
  onSpeakerClick,
  renderPopoverFor,
}) {
  const turnByIdx = new Map((Array.isArray(turns) ? turns : []).map((t) => [Number(t.idx), t]));
  const rows = [];
  for (let sIdx = 0; sIdx < dialogueObj.sections.length; sIdx += 1) {
    const sec = dialogueObj.sections[sIdx];
    const entries = Array.isArray(sec.entries) ? sec.entries : [];
    if (!entries.length) continue;
    const firstTime = entries[0]?.time || '';
    rows.push(el('div', { class: 'sp-rev-topic-head' },
      el('h4', { class: 'sp-rev-topic-title' }, sec.title || '对话记录'),
      firstTime ? el('span', { class: 'sp-rev-topic-time num' }, firstTime) : null,
    ));
    for (let eIdx = 0; eIdx < entries.length; eIdx += 1) {
      const e = entries[eIdx];
      const idxs = Array.isArray(e.idxs) ? e.idxs.map((x) => Number(x)).filter(Number.isFinite) : [];
      const headIdx = idxs.length ? idxs[0] : -1;
      const headTurn = headIdx >= 0 ? turnByIdx.get(headIdx) : null;
      const isFocused = activeAnchorTurnIdx != null && idxs.includes(activeAnchorTurnIdx);
      const isAnchored = idxs.some((i) => anchoredTurnIndices.has(i));
      const txt = String(e.text || '');
      const textSpan = el('span', { class: 'sp-rev-turn-text' },
        ...(isFocused ? highlightTurnText(txt, activeAnchorQuote) : [txt]),
      );
      const popKey = `dlg:${sIdx}:${eIdx}`;
      const rawSpeaker = headTurn?.has_explicit_speaker && idxs.every((i) => turnByIdx.get(i)?.raw_speaker === headTurn.raw_speaker)
        ? headTurn.raw_speaker
        : '';
      const spkTarget = e.speaker ? {
        key: popKey,
        rawSpeaker,
        dialogueSpeaker: String(e.speaker || ''),
        displayName: String(e.speaker || ''),
        turnIdxs: idxs,
        voiceId: headTurn?.voice_id || null,
        personId: headTurn?.person_id || null,
        isSelf: Boolean(e.is_self),
        isBound: Boolean(!e.inferred || headTurn?.person_id || e.is_self),
      } : null;

      const spkNode = spkTarget
        ? el('button', {
          type: 'button',
          class: `sp-rev-turn-spk sp-rev-turn-spk-btn${activeSpeakerPopoverKey === popKey ? ' is-open' : ''}`,
          'data-spk-btn': spkTarget.dialogueSpeaker,
          title: '点击改名或绑定人物',
          onclick: (ev) => {
            ev.stopPropagation();
            onSpeakerClick(spkTarget);
          },
        }, spkTarget.displayName)
        : null;

      const row = el('div', {
        class: `sp-rev-turn${isAnchored ? ' is-anchored' : ''}${isFocused ? ' is-focused' : ''}${e.is_self ? ' is-self' : ''}${e.inferred ? ' is-inferred' : ''}`,
        'data-turn-idx': headIdx >= 0 ? String(headIdx) : '',
        'data-turn-idxs': idxs.join(','),
        onclick: () => { if (headIdx >= 0) focusTranscriptTurn(headIdx, ''); },
      },
        el('div', { class: 'sp-rev-turn-meta' },
          e.time ? el('span', { class: 'sp-rev-turn-time num' }, e.time) : null,
          spkNode,
        ),
        textSpan,
        activeSpeakerPopoverKey === popKey && renderPopoverFor ? renderPopoverFor(spkTarget) : null,
      );
      row._rawUtter = txt;
      row._shownUtter = txt;
      row._isDialogueEntry = true;
      rows.push(row);
    }
  }
  const droppedSecs = Array.isArray(dialogueObj.dropped) ? dialogueObj.dropped : [];
  if (droppedSecs.length) {
    rows.push(el('details', { class: 'sp-rev-dropped-fold' },
      el('summary', {}, `已收起 ${droppedSecs.length} 段插曲与杂音`),
      el('ul', { class: 'sp-rev-dropped-list' },
        ...droppedSecs.map((ds) => el('li', {},
          el('button', {
            type: 'button',
            class: 'sp-rev-dropped-jump',
            onclick: () => focusTranscriptTurn(Number(ds.from ?? 0), ''),
          }, `${ds.label || '收起'} · ${ds.title || `第 ${ds.from}–${ds.to} 句`}`),
        )),
      ),
    ));
  }
  return rows;
}

export function renderPipelineStrip(el, pipeline) {
  if (!pipeline || typeof pipeline !== 'object') return null;
  const active = Number(pipeline.asr_active || 0);
  const pending = Number(pipeline.asr_pending || 0);
  const failed = Number(pipeline.asr_failed || 0);
  const org = Number(pipeline.pending_organize || 0);
  if (!active && !pending && !failed && !org) return null;
  const parts = [];
  if (active) parts.push(`${active} 段转写中`);
  if (pending) parts.push(`${pending} 段待转写`);
  if (org) parts.push(`${org} 场待自动整理`);
  if (failed) parts.push(`${failed} 段转写退避重试中`);
  return el('p', {
    class: `sp-rev-pipeline-strip num${failed ? ' is-warn' : ''}`,
    'data-rev-pipeline': '1',
  }, `后台处理中：${parts.join(' · ')}`);
}
