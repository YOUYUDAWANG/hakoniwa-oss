/**
 * 录音复盘左栏手账化分析渲染模块（R3-4：场景自适应 + 隐藏空维度 + 思路独白/待决问题 + 轻边框排版）。
 * 从 review-view.js 外拆，避免单文件膨胀。
 */

export function renderAudioAnalysisBody({
  el,
  toast,
  session,
  turns,
  appliedMap,
  focusTranscriptTurn,
  renderAnchorJumpChip,
  renderActionToggleButton,
  renderPendingActionsBlock,
  speakerStatsShown = 5,
}) {
  const s = session;
  const analysis = s.analysis || {};
  const fd = analysis.four_dimensions || {};
  const myExpr = fd.my_expression || {};
  const myGaps = fd.my_gaps?.items || [];
  const cpGaps = fd.counterparty_gaps?.items || [];
  const infoA = fd.info_analysis || {};
  const promises = Array.isArray(analysis.promises) ? analysis.promises : [];
  const peopleIncs = Array.isArray(analysis.people_increments) ? analysis.people_increments : [];
  const conclusions = Array.isArray(analysis.conclusions) ? analysis.conclusions : [];
  const monoOutline = Array.isArray(analysis.monologue_outline) ? analysis.monologue_outline : [];
  const openQuestions = Array.isArray(analysis.open_questions) ? analysis.open_questions : [];
  const speakerStats = Array.isArray(s.speaker_stats) ? s.speaker_stats : [];
  const isLlm = analysis.source === 'llm_verified';

  if (s.session_kind === 'noise' && !isLlm) {
    return [
      el('div', { class: 'sp-rev-noise-banner' },
        el('p', { class: 'sp-rev-quiet-line' }, '当前归为环境碎片段。若右侧原话里有重要内容，点上方「捞回并整理」即可拉回主列表并完成复盘。'),
      ),
    ];
  }

  if (!isLlm) {
    const topStats = speakerStats.slice(0, speakerStatsShown);
    const restStats = speakerStats.slice(speakerStatsShown);
    const restPct = restStats.reduce((a, st) => a + (Number(st.share_pct) || 0), 0);
    const summaryTxt = String(s.summary || '').trim();
    return [
      summaryTxt ? el('section', { class: 'sp-rev-dim-sec' },
        el('h3', { class: 'sp-rev-dim-title' }, '对话摘要'),
        el('p', { class: 'sp-rev-summary-lead' }, summaryTxt),
      ) : null,
      conclusions.length ? el('section', { class: 'sp-rev-dim-sec' },
        el('h3', { class: 'sp-rev-dim-title' }, '原话摘录'),
        el('ul', { class: 'sp-rev-conc-list' },
          ...conclusions.map((c) => el('li', {
            class: 'sp-rev-conc-item',
            onclick: () => focusTranscriptTurn(c.turn_idx, c.quote_anchor),
          },
            el('span', { class: 'sp-rev-conc-text' }, c.text),
            renderAnchorJumpChip(c.turn_idx, c.quote_anchor, turns),
          )),
        ),
      ) : null,
      topStats.length ? el('section', { class: 'sp-rev-dim-sec' },
        el('h3', { class: 'sp-rev-dim-title' }, '谁说得多'),
        el('div', { class: 'sp-rev-spk-stats' },
          ...topStats.map((st) => el('div', { class: 'sp-rev-spk-stat-row' },
            el('div', { class: 'sp-rev-spk-stat-meta' },
              el('strong', {}, st.speaker_label),
              el('span', { class: 'num' }, `${st.share_pct}% · ${st.turn_count} 轮`),
            ),
            el('div', { class: 'sp-rev-spk-meter' },
              el('span', {
                class: `sp-rev-spk-meter-fill${st.is_self ? ' is-self' : ''}`,
                style: `width:${Math.max(4, st.share_pct)}%`,
              }),
            ),
          )),
          restStats.length ? el('p', { class: 'sp-rev-spk-rest num' }, `其余 ${restStats.length} 位共 ${Math.round(restPct)}%`) : null,
        ),
      ) : null,
      renderPendingActionsBlock(s, promises, peopleIncs, appliedMap, turns),
    ].filter(Boolean);
  }

  const nodes = [];

  if (analysis.self_inferred) {
    nodes.push(el('p', { class: 'sp-rev-inferred-note' }, '按语境推断本人发言，点右侧名字可随时校正'));
  }

  // 1. 核心结论
  if (conclusions.length) {
    nodes.push(el('section', { class: 'sp-rev-dim-sec' },
      el('h3', { class: 'sp-rev-dim-title' }, '核心结论'),
      el('ul', { class: 'sp-rev-conc-list' },
        ...conclusions.map((c) => el('li', {
          class: 'sp-rev-conc-item',
          onclick: () => focusTranscriptTurn(c.turn_idx, c.quote_anchor),
        },
          el('span', { class: 'sp-rev-conc-text' }, c.text),
          renderAnchorJumpChip(c.turn_idx, c.quote_anchor, turns),
        )),
      ),
    ));
  }

  // 2. 思路独白专属：思路脉络 + 待决问题（其余场景若模型有产出亦自然呈现）
  if (monoOutline.length) {
    nodes.push(el('section', { class: 'sp-rev-dim-sec' },
      el('h3', { class: 'sp-rev-dim-title' }, '思路脉络'),
      ...monoOutline.map((item) => el('div', {
        class: 'sp-rev-critique-row',
        onclick: () => focusTranscriptTurn(item.turn_idx, item.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('strong', { class: 'sp-rev-outline-topic' }, item.topic),
          renderAnchorJumpChip(item.turn_idx, item.quote_anchor, turns),
        ),
        Array.isArray(item.points) && item.points.length
          ? el('ul', { class: 'sp-rev-outline-pts' }, ...item.points.map((pt) => el('li', {}, pt)))
          : null,
      )),
    ));
  }

  if (openQuestions.length) {
    nodes.push(el('section', { class: 'sp-rev-dim-sec' },
      el('h3', { class: 'sp-rev-dim-title' }, '待决问题'),
      ...openQuestions.map((oq) => el('div', {
        class: 'sp-rev-critique-row',
        onclick: () => focusTranscriptTurn(oq.turn_idx, oq.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('span', { class: 'sp-rev-tag is-warn' }, '待验证'),
          renderAnchorJumpChip(oq.turn_idx, oq.quote_anchor, turns),
        ),
        el('p', {}, oq.question),
        oq.why ? el('p', { class: 'sp-rev-quiet-line' }, oq.why) : null,
      )),
    ));
  }

  // 3. 我的表达（完全省略空板块，不写占位客套话）
  const hasMyExpr = Boolean(
    myExpr.conclusion_first
    || (myExpr.hedging_and_fillers || []).length
    || (myExpr.ja_corrections || []).length,
  );
  if (hasMyExpr) {
    nodes.push(el('section', { class: 'sp-rev-dim-sec' },
      el('h3', { class: 'sp-rev-dim-title' }, '我的表达'),
      myExpr.conclusion_first
        ? el('div', {
          class: 'sp-rev-critique-row',
          onclick: () => focusTranscriptTurn(myExpr.conclusion_first.turn_idx, myExpr.conclusion_first.quote_anchor),
        },
          el('div', { class: 'sp-rev-row-top' },
            el('span', { class: 'sp-rev-tag is-warn' }, '结论先行度'),
            renderAnchorJumpChip(myExpr.conclusion_first.turn_idx, myExpr.conclusion_first.quote_anchor, turns),
          ),
          el('p', {}, myExpr.conclusion_first.verdict),
          myExpr.conclusion_first.opening_rewrite
            ? el('p', { class: 'sp-rev-rewrite' }, `重来第一句：${myExpr.conclusion_first.opening_rewrite}`)
            : null,
        )
        : null,
      ...(myExpr.hedging_and_fillers || []).map((hf) => el('div', {
        class: 'sp-rev-critique-row',
        onclick: () => focusTranscriptTurn(hf.turn_idx, hf.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('span', { class: 'sp-rev-tag' }, '气势与措辞'),
          renderAnchorJumpChip(hf.turn_idx, hf.quote_anchor, turns),
        ),
        el('p', {}, hf.issue),
        hf.better ? el('p', { class: 'sp-rev-rewrite' }, `更利落说法：${hf.better}`) : null,
      )),
      ...(myExpr.ja_corrections || []).map((jc) => el('details', {
        class: 'sp-rev-ja-fold',
        'data-ja-correction': jc.item_key,
      },
        el('summary', {},
          el('span', { class: 'sp-rev-tag is-ja' }, '日语订正 · 先自己想'),
          el('span', { class: 'sp-rev-ja-hint' }, jc.hint),
          renderAnchorJumpChip(jc.turn_idx, jc.quote_anchor, turns),
        ),
        el('div', { class: 'sp-rev-ja-body' },
          el('p', { class: 'sp-rev-ja-orig' }, `原句：${jc.original}`),
          el('p', { class: 'sp-rev-ja-nat' }, `地道表达：${jc.natural_ja}`),
          jc.why ? el('p', { class: 'sp-rev-ja-why' }, jc.why) : null,
          renderActionToggleButton({
            scope: 'session',
            session_id: s.id,
            on_date: s.on_date,
            item_key: jc.item_key,
            kind: 'ja_excerpt',
            original: jc.original,
            natural_ja: jc.natural_ja,
            why: jc.why,
            quote_anchor: jc.quote_anchor,
          }, appliedMap[jc.item_key], { label: '收藏地道表达', doneLabel: '已收藏 · 撤销', compact: true }),
        ),
      )),
    ));
  }

  // 4. 我的漏洞（空时直接隐藏）
  if (myGaps.length) {
    nodes.push(el('section', { class: 'sp-rev-dim-sec' },
      el('h3', { class: 'sp-rev-dim-title' }, '我的漏洞'),
      ...myGaps.map((mg) => el('div', {
        class: 'sp-rev-critique-row',
        onclick: () => focusTranscriptTurn(mg.turn_idx, mg.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('span', { class: 'sp-rev-tag is-danger' }, mg.category || '表达破绽'),
          renderAnchorJumpChip(mg.turn_idx, mg.quote_anchor, turns),
        ),
        el('p', {}, mg.point),
        mg.remedy ? el('p', { class: 'sp-rev-rewrite' }, `补救策略：${mg.remedy}`) : null,
        mg.followup_draft ? el('div', { class: 'sp-rev-draft-box' },
          el('span', { class: 'sp-rev-draft-text' }, mg.followup_draft),
          el('button', {
            type: 'button',
            class: 'sp-rev-act-btn is-compact',
            onclick: async (ev) => {
              ev.stopPropagation();
              try {
                await navigator.clipboard.writeText(mg.followup_draft);
                toast('已复制追问草稿');
              } catch {
                toast('请手动选中复制追问句');
              }
            },
          }, '复制追问'),
        ) : null,
      )),
    ));
  }

  // 5. 对方的漏洞与跨期矛盾（空时直接隐藏）
  if (cpGaps.length) {
    nodes.push(el('section', { class: 'sp-rev-dim-sec' },
      el('h3', { class: 'sp-rev-dim-title' }, '对方的漏洞与跨期矛盾'),
      ...cpGaps.map((cg) => el('div', {
        class: 'sp-rev-critique-row',
        'data-cp-gap': cg.item_key,
        onclick: () => focusTranscriptTurn(cg.turn_idx, cg.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('span', { class: 'sp-rev-tag is-amber' }, `${cg.speaker ? `${cg.speaker} · ` : ''}${cg.category}`),
          renderAnchorJumpChip(cg.turn_idx, cg.quote_anchor, turns),
        ),
        el('p', {}, cg.point),
        cg.history_label ? el('div', { class: 'sp-rev-history-contra' },
          el('strong', {}, `⇄ 跨期比对：${cg.history_label}`),
          el('p', {}, cg.history_excerpt),
        ) : null,
      )),
    ));
  }

  // 6. 信息分析与有效增量（空时隐藏）
  const hasInfo = Boolean(
    infoA.delta?.summary
    || (infoA.facts || []).length
    || (infoA.verify || []).length
    || (infoA.subtext || []).length,
  );
  if (hasInfo) {
    nodes.push(el('section', { class: 'sp-rev-dim-sec' },
      el('h3', { class: 'sp-rev-dim-title' }, '信息与有效增量'),
      infoA.delta?.summary ? el('div', { class: `sp-rev-delta is-${infoA.delta.score || 'high'}` },
        el('span', { class: 'sp-rev-delta-badge' },
          infoA.delta.score === 'zero' ? '零增量警示' : (infoA.delta.score === 'low' ? '低增量' : '高有效增量')),
        el('p', {}, infoA.delta.summary),
      ) : null,
      ...(infoA.facts || []).map((f) => el('div', {
        class: 'sp-rev-critique-row',
        onclick: () => focusTranscriptTurn(f.turn_idx, f.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('span', { class: 'sp-rev-tag is-ok' }, `硬事实 · ${f.domain}`),
          renderAnchorJumpChip(f.turn_idx, f.quote_anchor, turns),
          renderActionToggleButton({
            scope: 'session',
            session_id: s.id,
            on_date: s.on_date,
            item_key: f.item_key,
            kind: 'conclusion',
            domain: f.domain,
            text: f.text,
            quote_anchor: f.quote_anchor,
          }, appliedMap[f.item_key], { label: '沉淀结论', doneLabel: '已沉淀 · 撤销', compact: true }),
        ),
        el('p', {}, f.text),
      )),
      ...(infoA.verify || []).map((v) => el('div', {
        class: 'sp-rev-critique-row',
        onclick: () => focusTranscriptTurn(v.turn_idx, v.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('span', { class: 'sp-rev-tag is-warn' }, '待核实单方说法'),
          renderAnchorJumpChip(v.turn_idx, v.quote_anchor, turns),
        ),
        el('p', {}, v.text),
      )),
      ...(infoA.subtext || []).map((st) => el('div', {
        class: 'sp-rev-critique-row',
        onclick: () => focusTranscriptTurn(st.turn_idx, st.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('span', { class: 'sp-rev-tag' }, '弦外之音'),
          renderAnchorJumpChip(st.turn_idx, st.quote_anchor, turns),
        ),
        el('p', {}, st.text),
      )),
    ));
  }

  const pendingBlock = renderPendingActionsBlock(s, promises, peopleIncs, appliedMap, turns);
  if (pendingBlock) nodes.push(pendingBlock);
  return nodes;
}
