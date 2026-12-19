// 动态知识透视镜、问题发现、双轨跨界与思想演进（Wave 16）
// 1. 「给我讲透」：动态心智透镜 + 直觉雷区 + 先押判断再揭晓 + 事实/解释/假设分层
// 2. 「值得问的新问题」：跨领域真实对照 + 单域聚焦深挖（无焦点且无张力时诚实沉默）
// 3. 「事实与开放推演」：明确区分事实发现轨与开放推演轨（开放推演允许未验证假设自由组合，诚实标注非现实）
// 4. 「思想演进」：跨时间线识别判断标准变化 vs 事实更新、连接旧念头与新知识（不打分、不凭单次回答判掌握）

import { api, el, toast } from '../lib.js';
import { ensureCss } from './space-loader.js';

const EXPLAIN_MODES = [
  ['auto', '自动选最优'],
  ['predict_first', '先押判断再揭晓'],
  ['counterfactual', '反事实拆解'],
  ['contrast', '边界对照'],
  ['real_case', '真实案例'],
  ['analogy', '直觉类比'],
];

const SPARK_MODES = [
  ['auto', '事实发现混编'],
  ['speculate', '开放推演'],
  ['open_wild', '开放无框'],
  ['extreme_far', '极远距正交'],
  ['contradiction', '矛盾发现'],
  ['inversion', '反事实倒置'],
  ['far_analog', '远距桥接'],
  ['mechanism_transfer', '机制迁移'],
];

const EVOLUTION_SEEDS = ['早大声学实验', '煤炉与跨境卡牌分账', '日语高阶换挡', 'Prompt Cache'];

const EXPLAIN_SEEDS = [
  {
    label: '乐观锁防并发冲突',
    topic: '多个 Agent 或页面同时改同一条记录时，乐观锁靠版本号到底怎么防覆盖？和整表加锁怎么取舍？',
    question: '如果冲突很频繁，乐观锁反而会出什么问题？',
  },
  {
    label: 'Prompt Cache 冻结前缀',
    topic: '给 AI 对话冻结前面两万字前缀后，为什么硬省几百个静态 Token 在真实生产里收益反而很微弱？',
    question: '哪些常见改动会悄悄打碎前缀缓存？',
  },
  {
    label: '场景特异性 vs 稳定原则',
    topic: '记忆检索里，为什么按「场景特异性」过滤能清掉废话噪声，却会误杀长期稳定原则？',
    question: '怎么不建复杂路由系统就把两类记忆分开？',
  },
];

function ensurePrismStyles() {
  if (typeof document === 'undefined' || !document.head) return;
  void ensureCss('/static/space/space-prism.css', { marker: 'data-hk-prism-css' });
}

function localIsoDate(now = new Date()) {
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

let prismInstanceCount = 0;

export function createPrismStudioSection({ onAskNijika, onGoalLogSaved } = {}) {
  ensurePrismStyles();
  const root = el('section', { class: 'sp-glass-card sp-prism-card', 'aria-label': '知识透视镜与多机制跨界发现' });
  let tab = 'explain'; // 'explain' | 'questions' | 'sparks' | 'evolution'
  let explainMode = 'auto';
  let topic = '';
  let question = '';
  let explainRes = null;
  let explainContext = null;
  let explainForm = null;
  let explainBusy = false;
  let pickedOpt = -1;
  let revealSkipped = false;

  let sparkMode = 'auto';
  let sparkFocus = '';
  let sparksRes = null;
  let sparksContext = null;
  let sparkPane = null;
  let sparkSubmit = null;
  let sparkOutput = null;
  let sparkGoalSlots = [];
  let sparksBusy = false;
  let sparkBatchId = 0;
  let qFocus = '';
  let questionsRes = null;
  let questionsBusy = false;
  let questionBatchId = 0;
  let evoTopic = '';
  let evoRes = null;
  let evoBusy = false;
  let goalsCache = [];
  let goalsReading = null;
  const keptKeys = new Set();
  const keepingKeys = new Set();

  function sparkIdentity(sp, idx) {
    return `s:${sparkBatchId}:${idx}:${sp?.title || ''}:${String(sp?.hypothesis || '').slice(0, 60)}`;
  }

  function questionIdentity(q, idx) {
    return `q:${questionBatchId}:${idx}:${String(q?.question || '').slice(0, 60)}`;
  }

  function syncSparkGoalActions() {
    const goal = goalsCache[0];
    if (!goal) return;
    for (const [slot, spark] of sparkGoalSlots) {
      if (slot.firstChild) continue;
      slot.append(el('button', {
        type: 'button',
        class: 'sp-prism-ghost',
        onclick: () => void saveSparkToGoal(spark, goal.id),
      }, `记入「${goal.title.slice(0, 7)}」`));
    }
  }

  function readGoalsForSparkActions() {
    if (goalsCache.length || goalsReading) return;
    goalsReading = api('/api/c/goals?limit=20').then(res => {
      goalsCache = Array.isArray(res?.items) ? res.items.filter(g => g.status !== '放弃') : [];
      syncSparkGoalActions();
    }).catch(() => {}).finally(() => { goalsReading = null; });
  }

  async function runExplain() {
    const clean = topic.trim();
    if (!clean) {
      toast('先写一个你想真正听懂的概念、架构变化或论文片段');
      return;
    }
    if (explainBusy) return;
    const request = { topic: clean, question: question.trim(), mode: explainMode };
    explainBusy = true;
    syncExplainForm();
    try {
      const nextRes = await api('/api/prism/explain', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(request),
      });
      explainRes = nextRes;
      explainContext = request;
      pickedOpt = -1;
      revealSkipped = false;
    } catch (err) {
      toast(err?.message || '这次拆解没跑通，稍后再试');
    } finally {
      explainBusy = false;
      if (tab === 'explain') render();
    }
  }

  async function runSparks() {
    if (sparksBusy) return;
    const request = { focus: sparkFocus.trim(), mode: sparkMode };
    sparksBusy = true;
    syncSparkSubmit();
    try {
      const work = api('/api/prism/sparks', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(request),
      });
      readGoalsForSparkActions();
      const nextRes = await work;
      sparksRes = nextRes;
      sparksContext = request;
      sparkBatchId += 1;
      for (const k of [...keptKeys]) if (k.startsWith('s:')) keptKeys.delete(k);
    } catch (err) {
      toast(err?.message || '跨界发现暂时没跑通');
    } finally {
      sparksBusy = false;
      if (tab === 'sparks') render();
    }
  }

  async function runQuestions() {
    if (questionsBusy) return;
    questionsBusy = true;
    render();
    try {
      const nextRes = await api('/api/prism/questions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ focus: qFocus.trim() }),
      });
      questionsRes = nextRes;
      questionBatchId += 1;
      for (const k of [...keptKeys]) if (k.startsWith('q:')) keptKeys.delete(k);
    } catch (err) {
      toast(err?.message || '问题发现暂时没跑通');
    } finally {
      questionsBusy = false;
      if (tab === 'questions') render();
    }
  }

  async function runEvolution() {
    const clean = evoTopic.trim();
    if (!clean) {
      toast('先输入一个想回看理解变化与旧念头连线的主题');
      return;
    }
    if (evoBusy) return;
    evoBusy = true;
    render();
    try {
      const nextRes = await api('/api/prism/evolution', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ topic: clean }),
      });
      evoRes = nextRes;
    } catch (err) {
      toast(err?.message || '思想演进梳理暂时没跑通');
    } finally {
      evoBusy = false;
      if (tab === 'evolution') render();
    }
  }

  async function keepQuestionInAmber(q, idx) {
    const key = questionIdentity(q, idx);
    if (!key || keptKeys.has(key) || keepingKeys.has(key)) return;
    keepingKeys.add(key);
    render();
    try {
      await api('/api/prism/keep', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: q.question,
          hypothesis: [
            q.why_worth_asking ? `为何值得问：${q.why_worth_asking}` : '',
            q.epistemic_note ? `边界：${q.epistemic_note}` : '',
          ].filter(Boolean).join('\n'),
          epistemic_level: 'question',
          mechanism: q.kind_label || '问题发现',
          bridge_sources: (q.grounded_evidence || []).join('；').slice(0, 100),
        }),
      });
      keptKeys.add(key);
      toast('已收入灵感琥珀（标为未解之问，不立待办）');
    } catch (err) {
      toast(err?.message || '留存失败');
    } finally {
      keepingKeys.delete(key);
      if (tab === 'questions') render();
    }
  }

  async function keepSparkInAmber(spark, idx) {
    const key = sparkIdentity(spark, idx);
    if (!key || keptKeys.has(key) || keepingKeys.has(key)) return;
    keepingKeys.add(key);
    render();
    try {
      await api('/api/prism/keep', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: spark.title,
          hypothesis: [spark.hypothesis, spark.why_non_obvious ? `反直觉处：${spark.why_non_obvious}` : ''].filter(Boolean).join('\n'),
          epistemic_level: spark.epistemic_level || 'inspiration',
          mechanism: spark.mechanism_label || spark.mechanism || '',
          bridge_sources: spark.bridge_sources || '',
        }),
      });
      keptKeys.add(key);
      toast('已收入灵感琥珀（不立待办，日后可再次共振）');
    } catch (err) {
      toast(err?.message || '留存失败');
    } finally {
      keepingKeys.delete(key);
      if (tab === 'sparks') render();
    }
  }

  async function saveSparkToGoal(spark, goalId) {
    if (!goalId) { toast('还没有可写入的进行中目标'); return; }
    try {
      const note = [
        `【顿悟·${spark.mechanism_label || '跨界火花'}】${spark.title}`,
        `来源：${spark.bridge_sources || ''}`,
        `命题：${spark.hypothesis}`,
        spark.optional_probe ? `可选试玩：${spark.optional_probe}` : '',
      ].filter(Boolean).join('\n');
      await api('/api/c/goal_logs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ goal_id: Number(goalId), on_date: localIsoDate(), note }),
      });
      toast('已收进目标的人生章节');
      onGoalLogSaved?.();
    } catch (err) {
      toast(err?.message || '收进目标章节失败');
    }
  }

  function renderExplainPane() {
    if (explainForm) return explainForm.pane;
    const modeBtns = [];
    const syncModeBtns = () => {
      for (const { id, btn } of modeBtns) {
        btn.classList.toggle('is-active', explainMode === id);
        btn.setAttribute('aria-pressed', String(explainMode === id));
      }
    };
    const modeRow = el('div', { class: 'sp-prism-seeds', role: 'group', 'aria-label': '透视方式' },
      ...EXPLAIN_MODES.map(([id, lbl]) => {
        const btn = el('button', {
          type: 'button',
          class: `sp-prism-seed${explainMode === id ? ' is-active' : ''}`,
          'aria-pressed': String(explainMode === id),
          onclick: () => { explainMode = id; syncModeBtns(); },
        }, lbl);
        modeBtns.push({ id, btn });
        return btn;
      }),
    );

    const topicInput = el('textarea', {
      class: 'sp-prism-textarea',
      placeholder: '粘贴任何一段复杂工程架构、论文方法或决策分歧，按问题性质动态拆透（不再强套单一类比模板）',
      oninput: (e) => { topic = e.target.value; },
    }, topic);
    topicInput.value = topic;
    const qInput = el('input', {
      class: 'sp-prism-input',
      type: 'text',
      value: question,
      placeholder: '最卡壳的点是哪一句？（可留空）',
      oninput: (e) => { question = e.target.value; },
    });
    qInput.value = question;

    const submit = el('button', {
      type: 'button', class: 'sp-prism-primary', onclick: () => void runExplain(),
    });
    const output = el('div', { style: 'display:contents' });
    const pane = el('div', { class: 'sp-prism-pane' },
      modeRow,
      el('div', { class: 'sp-prism-seeds' },
        ...EXPLAIN_SEEDS.map((s) => el('button', {
          type: 'button',
          class: 'sp-prism-seed is-subtle',
          onclick: () => { topic = s.topic; question = s.question; render(); },
        }, `例：${s.label}`)),
      ),
      topicInput,
      el('div', { class: 'sp-prism-row' },
        el('div', { style: 'flex:1;min-width:180px' }, qInput),
        submit,
      ),
      output,
    );
    explainForm = { pane, topicInput, qInput, submit, output };
    return pane;
  }

  function syncExplainForm() {
    if (!explainForm) return;
    const { topicInput, qInput, submit } = explainForm;
    // Do not assign unchanged values: browsers may move the selection during composition.
    if (topicInput.value !== topic) topicInput.value = topic;
    if (qInput.value !== question) qInput.value = question;
    submit.setAttribute('aria-disabled', String(explainBusy));
    const label = explainBusy ? '透视拆解中…' : '给我讲透';
    if (submit.textContent !== label) submit.textContent = label;
  }

  function renderExplainOutput() {

    const outNodes = [];
    if (explainRes) {
      const mc = explainRes.mental_check || null;
      const opts = Array.isArray(mc?.options) ? mc.options : [];
      const answered = pickedOpt >= 0;
      const predictFirst = Boolean(opts.length && (explainRes.lens_used === 'predict_first' || mc?.prompt_style === 'predict_before_reveal'));
      const revealed = !predictFirst || answered || revealSkipped;
      const ep = explainRes.epistemic_notes || {};

      const checkBox = opts.length ? el('div', { class: `sp-prism-block${predictFirst && !answered ? ' is-accent' : ''}` },
        el('div', { class: 'sp-prism-row', style: 'justify-content:space-between' },
          el('span', { class: 'sp-prism-kicker' }, predictFirst ? '先押你的判断（原判固定，再揭晓证据链）' : '15 秒直觉自检（可选）'),
          predictFirst && !revealed ? el('button', {
            type: 'button', class: 'sp-prism-ghost', onclick: () => { revealSkipped = true; render(); },
          }, '跳过预测直接看') : null,
        ),
        el('p', { class: 'sp-prism-text' }, mc.question || ''),
        el('div', { class: 'sp-prism-check-opts' },
          ...opts.map((opt, idx) => {
            const isRight = revealed && idx === Number(mc.answer_index);
            const isWrongPick = answered && idx === pickedOpt && idx !== Number(mc.answer_index);
            const locked = predictFirst ? revealed : answered;
            return el('button', {
              type: 'button',
              class: `sp-prism-opt${isRight ? ' is-right' : ''}${isWrongPick ? ' is-picked-wrong' : ''}`,
              disabled: locked,
              onclick: () => { if (locked) return; pickedOpt = idx; render(); },
            }, opt);
          }),
        ),
        revealed && mc.why ? el('p', { class: 'sp-prism-text', style: 'margin-top:6px;color:var(--sp-accent,#d99b52)' },
          `${answered ? (pickedOpt === Number(mc.answer_index) ? '判断命中：' : '对照你刚才的预测：') : '关键因果：'}${mc.why}`) : null,
      ) : null;

      const bodyBlocks = revealed ? [
        el('div', { class: 'sp-prism-grid' },
          el('div', { class: 'sp-prism-block is-accent' },
            el('span', { class: 'sp-prism-kicker' }, explainRes.core_angle_title || explainRes.lens_label || '核心机制'),
            el('p', { class: 'sp-prism-text' }, explainRes.core_angle_body || explainRes.analogy || ''),
          ),
          el('div', { class: 'sp-prism-block' },
            el('span', { class: 'sp-prism-kicker' }, '反事实推演（删掉它会怎样？）'),
            el('p', { class: 'sp-prism-text' }, explainRes.counterfactual || ''),
          ),
        ),
        explainRes.seductive_misconception ? el('div', { class: 'sp-prism-block' },
          el('span', { class: 'sp-prism-kicker' }, '直觉雷区（最容易想错的地方）'),
          el('p', { class: 'sp-prism-text' }, explainRes.seductive_misconception),
        ) : null,
        (ep.facts?.length || ep.explanation || ep.open_hypothesis) ? el('div', { class: 'sp-prism-epistemic' },
          ep.facts?.length ? el('div', {}, el('strong', {}, '事实：'), ep.facts.join('；')) : null,
          ep.explanation ? el('div', {}, el('strong', {}, '解释：'), ep.explanation) : null,
          ep.open_hypothesis ? el('div', {}, el('strong', {}, '待判假设：'), ep.open_hypothesis) : null,
        ) : null,
        explainRes.personal_bridge ? el('div', { class: 'sp-prism-block' },
          el('span', { class: 'sp-prism-kicker' }, explainRes.gpu_used ? '和你的历史坐标系共振（5070 Ti 语义桥接）' : '和你的历史坐标系共振'),
          el('p', { class: 'sp-prism-text' }, explainRes.personal_bridge),
        ) : null,
      ].filter(Boolean) : [];

      outNodes.push(el('span', { class: 'sp-spark-meta', role: 'status' }, `这次透视：${explainContext.topic.slice(0, 90)}`));
      outNodes.push(el('div', { class: 'sp-prism-output' },
        el('div', { class: 'sp-prism-row', style: 'justify-content:space-between' },
          el('h3', { class: 'sp-prism-headline' }, explainRes.headline || ''),
          el('span', { class: 'sp-prism-badge' }, explainRes.lens_label || explainRes.lens_used || '透视'),
        ),
        ...(predictFirst ? [checkBox, ...bodyBlocks] : [...bodyBlocks, checkBox]).filter(Boolean),
        el('div', { class: 'sp-prism-row' },
          explainRes.next_probe ? el('button', {
            type: 'button',
            class: 'sp-prism-ghost',
            onclick: () => { if (explainBusy) return; topic = explainRes.next_probe; question = ''; void runExplain(); },
          }, `顺着深挖：${explainRes.next_probe}`) : null,
          typeof onAskNijika === 'function' ? el('button', {
            type: 'button',
            class: 'sp-prism-ghost',
            onclick: () => onAskNijika(`帮我顺着这个直觉继续聊透：「${explainRes.headline || explainContext.topic.slice(0, 30)}」\n刚才看到一个追问：${explainRes.next_probe || ''}`),
          }, '带去问小夏') : null,
        ),
      ));
    }

    explainForm.output.replaceChildren(...outNodes);
  }

  function renderSparksPane() {
    if (sparkPane) return sparkPane;
    const mechBtns = [];
    const syncMechBtns = () => {
      for (const { id, btn } of mechBtns) {
        btn.classList.toggle('is-active', sparkMode === id);
        btn.setAttribute('aria-pressed', String(sparkMode === id));
      }
    };
    const mechRow = el('div', { class: 'sp-prism-seeds', role: 'group', 'aria-label': '创造机制' },
      ...SPARK_MODES.map(([id, lbl]) => {
        const btn = el('button', {
          type: 'button',
          class: `sp-prism-seed${sparkMode === id ? ' is-active' : ''}`,
          'aria-pressed': String(sparkMode === id),
          onclick: () => { sparkMode = id; syncMechBtns(); },
        }, lbl);
        mechBtns.push({ id, btn });
        return btn;
      }),
    );

    const focusInput = el('input', {
      class: 'sp-prism-input',
      type: 'text',
      value: sparkFocus,
      placeholder: '可选：限定一个关注方向（留空则跨目标、摘抄、灵感琥珀与跨项目自由碰撞）',
      oninput: (e) => { sparkFocus = e.target.value; },
    });
    focusInput.value = sparkFocus;
    sparkSubmit = el('button', {
      type: 'button',
      class: 'sp-prism-primary',
      onclick: () => void runSparks(),
    });
    sparkOutput = el('div', { style: 'display:contents' });
    sparkPane = el('div', { class: 'sp-prism-pane' },
      mechRow,
      el('div', { class: 'sp-prism-row' },
        el('div', { style: 'flex:1;min-width:200px' }, focusInput),
        sparkSubmit,
      ),
      sparkOutput,
    );
    return sparkPane;
  }

  function syncSparkSubmit() {
    const hasSparks = Array.isArray(sparksRes?.sparks) && sparksRes.sparks.length > 0;
    sparkSubmit.setAttribute('aria-disabled', String(sparksBusy));
    sparkSubmit.textContent = sparksBusy ? '多机制碰撞中…' : (hasSparks ? '换一组发现' : '启动多机制跨界发现');
  }

  function renderSparkOutput() {
    const sparks = Array.isArray(sparksRes?.sparks) ? sparksRes.sparks : [];
    sparkGoalSlots = [];
    const content = [
      sparksContext ? el('span', { class: 'sp-spark-meta', role: 'status' },
        '这组来自：' + (SPARK_MODES.find(([key]) => key === sparksContext.mode)?.[1] || '') +
        (sparksContext.focus ? ' · ' + sparksContext.focus : ' · 未限定关注方向')) : null,
      sparksRes ? el('span', { class: 'sp-spark-meta' },
        sparksRes.worth_surfacing === false
          ? (sparksRes.silence_reason || '眼下没有足够锋利的新发现，宁缺毋滥。')
          : (sparksRes.epistemic_track === 'open_speculation'
            ? `开放推演轨产出 ${sparks.length} 条设想（允许组合未验证假设或单域深挖，非已核实现实，不强转待办）`
            : (sparksRes.gpu_used
              ? `基于 ${sparksRes.ground_truth_count || '若干'} 条真实记录 + 5070 Ti 跨领域配对产出 ${sparks.length} 条发现（来源分轨，不强转待办）`
              : `基于真实记录产出 ${sparks.length} 条发现（来源分轨，明示假设与未验证灵感，不强转待办）`))) : null,
      sparks.length ? el('div', { class: 'sp-spark-list' },
        ...sparks.map((sp, idx) => {
          const isInsp = sp.epistemic_level === 'inspiration';
          const sparkKey = sparkIdentity(sp, idx);
          const isKept = keptKeys.has(sparkKey);
          const isKeeping = keepingKeys.has(sparkKey);
          const mechHead = sp.move_name && sp.move_name !== sp.mechanism_label
            ? `${sp.mechanism_label || '跨界发现'} · ${sp.move_name}`
            : (sp.mechanism_label || '跨界发现');
          const goalSlot = el('span', { style: 'display:contents' });
          sparkGoalSlots.push([goalSlot, sp]);
          return el('article', { class: 'sp-spark-card' },
            el('div', { class: 'sp-prism-row', style: 'justify-content:space-between' },
              el('span', { class: 'sp-prism-kicker' }, mechHead),
              el('span', { class: `sp-prism-badge${isInsp ? ' is-insp' : ''}` }, isInsp ? '未验证灵感' : '待验假设'),
            ),
            el('h3', { class: 'sp-spark-title' }, sp.title || '跨界发现'),
            sp.bridge_sources ? el('span', { class: 'sp-spark-meta' }, sp.bridge_sources) : null,
            sp.provenance_note ? el('span', { class: 'sp-spark-meta' },
              sp.provenance_note.startsWith('开放推演')
                ? sp.provenance_note
                : `${sp.epistemic_track === 'open_speculation' ? '开放推演 · ' : (sp.awakened_amber ? '唤醒未验证旧灵感 · ' : '来源核对 · ')}${sp.provenance_note}`) : null,
            el('p', { class: 'sp-prism-text' }, sp.hypothesis || ''),
            sp.why_non_obvious ? el('p', { class: 'sp-spark-meta', style: 'margin:0' }, `为什么容易漏掉：${sp.why_non_obvious}`) : null,
            sp.optional_probe ? el('p', { class: 'sp-prism-text', style: 'opacity:.84' }, `可选试玩：${sp.optional_probe}`) : null,
            sp.falsifier ? el('p', { class: 'sp-spark-meta', style: 'margin:0' }, `证伪条件：${sp.falsifier}`) : null,
            el('div', { class: 'sp-spark-acts' },
              el('button', {
                type: 'button',
                class: 'sp-prism-ghost',
                disabled: isKept || isKeeping,
                onclick: () => void keepSparkInAmber(sp, idx),
              }, isKept ? '已入灵感琥珀' : (isKeeping ? '留存中…' : '留进灵感琥珀')),
              goalSlot,
              typeof onAskNijika === 'function' ? el('button', {
                type: 'button',
                class: 'sp-prism-ghost',
                onclick: () => onAskNijika(`这个${sp.epistemic_track === 'open_speculation' ? '开放推演设想' : (isInsp ? '灵感' : '假设')}挺有意思，帮我再往下推一步（先别立待办）：\n【${sp.title}】\n${sp.hypothesis}`),
              }, '找小夏深聊') : null,
            ),
          );
        }),
      ) : el('p', { class: 'sp-muted-note', style: 'margin:0' },
        sparksRes && sparksRes.worth_surfacing === false
          ? (sparksRes.silence_reason || '这次没有硬凑平庸卡片；可切换到「开放推演」组合未验证设想或单域深挖。')
          : '分清「事实发现」与「开放推演」双轨：事实发现严守真实记录；开放推演允许多个未验证假设自由组合并明示非现实结论。'),
    ];
    sparkOutput.replaceChildren(...content.filter(Boolean));
    syncSparkGoalActions();
  }

  let questionsForm, evolutionForm;

  function renderQuestionsPane() {
    if (questionsForm) return questionsForm.pane;
    const focusInput = el('input', {
      class: 'sp-prism-input',
      type: 'text',
      value: qFocus,
      placeholder: '可选：输入单一科研/商业/学习焦点深挖，或留空跨全部真实记录找盲区',
      oninput: (e) => { qFocus = e.target.value; },
    });
    focusInput.value = qFocus;
    const submit = el('button', {
      type: 'button', class: 'sp-prism-primary', onclick: () => void runQuestions(),
    });
    const output = el('div', { style: 'display:contents' });
    const pane = el('div', { class: 'sp-prism-pane' },
      el('div', { class: 'sp-prism-row' },
        el('div', { style: 'flex:1;min-width:200px' }, focusInput),
        submit,
      ),
      output,
    );
    questionsForm = { pane, focusInput, submit, output };
    return pane;
  }

  function syncQuestionsPane() {
    const { focusInput, submit, output } = questionsForm;
    if (focusInput.value !== qFocus) focusInput.value = qFocus;
    submit.setAttribute('aria-disabled', String(questionsBusy));
    const label = questionsBusy ? '审视证据与盲区中…' : (questionsRes ? '重新审视盲区' : '发现值得问的新问题');
    if (submit.textContent !== label) submit.textContent = label;
    const qs = Array.isArray(questionsRes?.questions) ? questionsRes.questions : [];
    const silent = Boolean(questionsRes && questionsRes.worth_surfacing === false);
    const isFocused = questionsRes?.epistemic_track === 'focused_inquiry';

    output.replaceChildren(...[
      silent ? el('div', { class: 'sp-prism-block' },
        el('span', { class: 'sp-prism-kicker' }, '此刻选择安静（宁缺毋滥）'),
        el('p', { class: 'sp-prism-text' }, questionsRes.silence_reason || '眼下没有足够真实的张力或焦点，不硬凑伪问题。'),
      ) : null,
      qs.length ? el('div', { class: 'sp-spark-list' },
        ...qs.map((q, idx) => {
          const qKey = questionIdentity(q, idx);
          const isKept = keptKeys.has(qKey);
          const isKeeping = keepingKeys.has(qKey);
          const ev = Array.isArray(q.grounded_evidence) ? q.grounded_evidence : [];
          const originBadge = ev.length ? (isFocused ? '聚焦单域 · 含真实记录' : '基于真实记录') : '聚焦单域推演';
          return el('article', { class: 'sp-spark-card' },
            el('div', { class: 'sp-prism-row', style: 'justify-content:space-between' },
              el('span', { class: 'sp-prism-kicker' }, q.kind_label || '新问题'),
              el('span', { class: 'sp-prism-badge is-insp' }, originBadge),
            ),
            el('h3', { class: 'sp-spark-title' }, q.question || ''),
            ev.length ? el('div', { class: 'sp-prism-epistemic' },
              ...ev.map((line) => el('div', {}, `· ${line}`)),
            ) : null,
            q.why_worth_asking ? el('p', { class: 'sp-prism-text' }, q.why_worth_asking) : null,
            q.epistemic_note ? el('p', { class: 'sp-spark-meta', style: 'margin:0' }, q.epistemic_note) : null,
            el('div', { class: 'sp-spark-acts' },
              el('button', {
                type: 'button',
                class: 'sp-prism-ghost',
                disabled: isKept || isKeeping,
                onclick: () => void keepQuestionInAmber(q, idx),
              }, isKept ? '已入灵感琥珀' : (isKeeping ? '留存中…' : '留进灵感琥珀')),
              typeof onAskNijika === 'function' ? el('button', {
                type: 'button',
                class: 'sp-prism-ghost',
                onclick: () => onAskNijika(`这个问题戳中我了，陪我一起顺着想一想（先别变待办，也不用出测验）：\n「${q.question}」`),
              }, '找小夏聊聊') : null,
            ),
          );
        }),
      ) : (!silent ? el('p', { class: 'sp-muted-note', style: 'margin:0' }, '支持跨领域真实对照，也支持输入单个真实科研/商业/学习焦点深挖解释盲区；无焦点且缺乏依据时会诚实保持安静。') : null),
    ].filter(Boolean));
  }

  function renderEvolutionPane() {
    if (evolutionForm) return evolutionForm.pane;
    const topicInput = el('input', {
      class: 'sp-prism-input',
      type: 'text',
      value: evoTopic,
      placeholder: '输入你想回看思想演变的主题（如：早大声学实验 / 煤炉分账 / 日语换挡）',
      oninput: (e) => { evoTopic = e.target.value; },
    });
    topicInput.value = evoTopic;
    const submit = el('button', {
      type: 'button', class: 'sp-prism-primary', onclick: () => void runEvolution(),
    });
    const output = el('div', { style: 'display:contents' });
    const pane = el('div', { class: 'sp-prism-pane' },
      el('div', { class: 'sp-prism-seeds' },
        ...EVOLUTION_SEEDS.map((lbl) => el('button', {
          type: 'button',
          class: 'sp-prism-seed is-subtle',
          onclick: () => { evoTopic = lbl; render(); },
        }, `例：${lbl}`)),
      ),
      el('div', { class: 'sp-prism-row' },
        el('div', { style: 'flex:1;min-width:200px' }, topicInput),
        submit,
      ),
      output,
    );
    evolutionForm = { pane, topicInput, submit, output };
    return pane;
  }

  function syncEvolutionPane() {
    const { topicInput, submit, output } = evolutionForm;
    if (topicInput.value !== evoTopic) topicInput.value = evoTopic;
    submit.setAttribute('aria-disabled', String(evoBusy));
    const label = evoBusy ? '梳理时间线中…' : '梳理思想演进';
    if (submit.textContent !== label) submit.textContent = label;
    const silent = Boolean(evoRes && evoRes.worth_surfacing === false);
    const shifts = Array.isArray(evoRes?.shifts) ? evoRes.shifts : [];
    const conns = Array.isArray(evoRes?.old_new_connections) ? evoRes.old_new_connections : [];
    const timeline = Array.isArray(evoRes?.timeline) ? evoRes.timeline : [];

    output.replaceChildren(...[
      silent ? el('div', { class: 'sp-prism-block' },
        el('span', { class: 'sp-prism-kicker' }, '跨节点记录尚不足（不硬编成长故事）'),
        el('p', { class: 'sp-prism-text' }, evoRes.silence_reason || '目前关于这个主题的跨时间记录还不够，暂不硬编演变。'),
      ) : null,
      evoRes && evoRes.worth_surfacing ? el('div', { class: 'sp-prism-output' },
        el('div', { class: 'sp-prism-row', style: 'justify-content:space-between' },
          el('h3', { class: 'sp-prism-headline' }, evoRes.summary || `「${evoRes.topic}」理解演进`),
          el('span', { class: 'sp-prism-badge is-insp' }, evoRes.mastery_warning || '不打分 · 不凭单次判掌握'),
        ),
        shifts.length ? el('div', { class: 'sp-spark-list' },
          ...shifts.map((sh) => el('article', { class: 'sp-spark-card' },
            el('span', { class: 'sp-prism-kicker' }, sh.shift_label || '理解变化'),
            sh.before ? el('p', { class: 'sp-spark-meta', style: 'margin:0' }, `早期：${sh.before}`) : null,
            sh.after ? el('p', { class: 'sp-prism-text' }, `较新：${sh.after}`) : null,
            sh.what_changed ? el('p', { class: 'sp-spark-meta', style: 'margin:0' }, sh.what_changed) : null,
          )),
        ) : null,
        conns.length ? el('div', { class: 'sp-prism-block' },
          el('span', { class: 'sp-prism-kicker' }, '前后节点与旧念头连线'),
          ...conns.map((cn) => el('div', { class: 'sp-prism-epistemic' },
            el('div', {}, el('strong', {}, '较早节点：'), cn.old_ref || ''),
            el('div', {}, el('strong', {}, '较新节点：'), cn.new_ref || ''),
            el('div', {}, cn.is_unverified_amber ? `（含未验证设想）${cn.connection || ''}` : (cn.connection || '')),
          )),
        ) : null,
        timeline.length ? el('div', { class: 'sp-prism-epistemic' },
          el('strong', {}, `时间线原始锚点（共 ${timeline.length} 条）`),
          ...timeline.map((t) => el('div', {},
            `· [${t.on_date || '未记日期'} · ${t.provenance === 'amber_seed' ? '灵感琥珀·未验证' : '真实记录'}] ${t.summary || ''}`)),
        ) : null,
        evoRes.transfer_practice ? el('div', { class: 'sp-prism-block is-accent' },
          el('span', { class: 'sp-prism-kicker' }, '真实迁移检验（非考试）'),
          el('p', { class: 'sp-prism-text' }, evoRes.transfer_practice),
        ) : null,
        typeof onAskNijika === 'function' ? el('div', { class: 'sp-prism-row' },
          el('button', {
            type: 'button',
            class: 'sp-prism-ghost',
            onclick: () => onAskNijika(`帮我顺着「${evoRes.topic}」的前后理解变化再聊透一点（不用打分也不用出考题）：\n${evoRes.summary || ''}`),
          }, '带去问小夏'),
        ) : null,
      ) : (!silent ? el('p', { class: 'sp-muted-note', style: 'margin:0' }, '按主题回看真实记录、目标章节与旧灵感之间的演变脉络：区分「换了判断标准」还是「补充了新事实」，绝不设虚假认知分数。') : null),
    ].filter(Boolean));
  }

  const prefix = `sp-prism-${++prismInstanceCount}`;
  const panel = el('div', { id: `${prefix}-panel`, role: 'tabpanel' });
  const tabButtons = new Map([
    ['explain', '给我讲透'],
    ['questions', '值得问的新问题'],
    ['sparks', '事实与开放推演'],
    ['evolution', '思想演进'],
  ].map(([id, label]) => [id, el('button', {
    id: `${prefix}-${id}`, type: 'button', role: 'tab',
    class: 'sp-prism-tab', 'aria-controls': panel.id,
    onclick: () => {
      if (tab === id) return;
      tab = id;
      render();
    },
  }, label)]));
  root.append(
    el('div', { class: 'sp-card-head-compact' },
      el('h2', { class: 'sp-card-h2' }, '知识透视、问题发现、开放推演与思想演进'),
      el('span', { class: 'sp-card-caption' }, '也可直接在对话里让小夏按需调起'),
    ),
    el('div', { class: 'sp-prism-tabs', role: 'tablist', 'aria-label': '知识透视工具' }, ...tabButtons.values()),
    panel,
  );

  function render() {
    for (const [id, button] of tabButtons) {
      button.classList.toggle('is-active', tab === id);
      button.setAttribute('aria-selected', String(tab === id));
    }
    panel.setAttribute('aria-labelledby', tabButtons.get(tab).id);
    if (tab === 'explain') {
      const pane = renderExplainPane();
      if (panel.firstChild !== pane) panel.replaceChildren(pane);
      syncExplainForm();
      renderExplainOutput();
    } else if (tab === 'sparks') {
      const pane = renderSparksPane();
      if (panel.firstChild !== pane) panel.replaceChildren(pane);
      syncSparkSubmit();
      renderSparkOutput();
    } else {
      const isQuestions = tab === 'questions';
      const pane = isQuestions ? renderQuestionsPane() : renderEvolutionPane();
      if (panel.firstChild !== pane) panel.replaceChildren(pane);
      if (isQuestions) syncQuestionsPane();
      else syncEvolutionPane();
    }
  }

  render();
  return { root };
}
