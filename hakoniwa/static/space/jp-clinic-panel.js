// 日语「三档换挡与真实迁移」诊所（Wave 13 进化版）
// 原则：肯定通用表达的社交安全垫价值 -> 按对象/距离感三档换挡 -> 复述 -> 跨场景真实迁移回声。
// 不建独立学习平台、不做连续打卡、不打分催促。

import { api, el, toast } from '../lib.js';

const CLINIC_SEEDS = [
  {
    label: '婉拒聚餐但留余地',
    situation: '熟人约这周一起吃饭，但这周确实排满了，想自然婉拒又不想显得疏远',
    audience: '平辈熟人',
    placeholder: '例：ごめん、今週ちょっと忙しいから行けません。',
  },
  {
    label: '煤炉发货晚一天',
    situation: '煤炉刚成交一单，今天赶不上寄出，想提前跟买家说明改到明天傍晚发',
    audience: '煤炉买家',
    placeholder: '例：すみません、発送が少し遅れます。',
  },
  {
    label: '聊最近循环的一首歌',
    situation: '跟口味相近的朋友聊一首最近一直循环的歌，想说出打动自己的地方，不只是夸好听',
    audience: '同好朋友',
    placeholder: '例：この曲すごくいいです、好きです。',
  },
];

const TRANSFER_FOLLOWUPS = [
  { situation: '换个全新生活场景：不太熟的研究室前辈或同事临时拉你下班顺路吃饭，你想礼貌推掉但留好印象', audience: '半熟前辈/同事' },
  { situation: '换个全新生活场景：在线下二手店或市集里，老板热情推荐但你只想再逛逛，怎么接话既放松又礼貌', audience: '初次见面的店主' },
  { situation: '换个全新生活场景：朋友发来一条你挺有共鸣的歌单或影评，想自然顺着聊两句而不是只回个「いいね」', audience: '同好朋友' },
];

function localIsoDate(now = new Date()) {
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

export function isJapaneseOrLearningGoal(goal) {
  const blob = `${goal?.area || ''} ${goal?.title || ''} ${goal?.why || ''} ${goal?.measure || ''}`.toLowerCase();
  return goal?.area === '学习' || /日语|日本语|日文|n1|n2|口语|表达|jlpt|japanese/.test(blob);
}

/** 从本目标既往进展中提取最近一条日语练习，供无压力的「跨场景再迁移」回声卡使用。 */
export function extractTransferEcho(goalLogs = [], goalId = null) {
  const rows = (Array.isArray(goalLogs) ? goalLogs : [])
    .filter((l) => (goalId == null || Number(l.goal_id) === Number(goalId)) && String(l.note || '').includes('原句：'));
  if (!rows.length) return null;
  const latest = rows[0];
  const note = String(latest.note || '');
  const origMatch = note.match(/原句：([^\n]+)/);
  const retellMatch = note.match(/复述：([^\n]+)/);
  const phrase = (retellMatch?.[1] || origMatch?.[1] || '').trim();
  if (!phrase) return null;
  const pick = TRANSFER_FOLLOWUPS[rows.length % TRANSFER_FOLLOWUPS.length];
  return {
    date: String(latest.on_date || '').slice(0, 10),
    phrase: phrase.slice(0, 80),
    nextSituation: pick.situation,
    nextAudience: pick.audience,
  };
}

export function createJpClinicPanel({ goal, goalLogs = [], onLogSaved }) {
  const root = el('div', { class: 'sp-clinic-panel' });
  let situation = CLINIC_SEEDS[0].situation;
  let audience = CLINIC_SEEDS[0].audience;
  let draft = '';
  let retell = '';
  let transfer = '';
  let analysis = null;
  let loading = false;
  let saving = false;
  let echoDismissed = false;

  const echoHost = el('div', {});
  const sitInput = el('input', {
    class: 'sp-goal-input',
    type: 'text',
    value: situation,
    placeholder: '写一个你真实会遇到的场景（对象、关系、想达成的气氛）',
    oninput: (e) => { situation = e.target.value; },
  });

  const audInput = el('input', {
    class: 'sp-goal-input',
    type: 'text',
    value: audience,
    placeholder: '对方是谁？（如：熟人 / 煤炉买家 / 前辈）',
    oninput: (e) => { audience = e.target.value; },
  });

  const draftBox = el('textarea', {
    class: 'sp-goal-textarea',
    placeholder: CLINIC_SEEDS[0].placeholder,
    oninput: (e) => { draft = e.target.value; },
  });

  const analyzeBtn = el('button', {
    type: 'button',
    class: 'sp-goal-primary-btn',
    onclick: () => void runClinic(),
  }, '看看三档换挡对照');

  const resultHost = el('div', { class: 'sp-clinic-result' });

  function renderEcho() {
    echoHost.replaceChildren();
    if (echoDismissed) return;
    const echo = extractTransferEcho(goalLogs, goal?.id);
    if (!echo) return;
    echoHost.appendChild(el('div', { class: 'sp-clinic-echo' },
      el('div', { class: 'sp-clinic-echo-head' },
        el('span', { class: 'sp-chapter-tag', style: 'margin:0' }, `跨场迁移回声 · ${echo.date || '上次练习'}`),
        el('button', {
          type: 'button',
          class: 'sp-goal-ghost-btn',
          onclick: () => { echoDismissed = true; renderEcho(); },
        }, '先跳过'),
      ),
      el('p', { class: 'sp-chapter-text', style: 'margin:6px 0 4px' }, `上次练顺的一句：「${echo.phrase}」`),
      el('p', { class: 'sp-clinic-nuance' }, echo.nextSituation),
      el('div', { style: 'margin-top:8px' },
        el('button', {
          type: 'button',
          class: 'sp-clinic-seed',
          onclick: () => {
            situation = echo.nextSituation;
            audience = echo.nextAudience;
            draft = echo.phrase;
            sitInput.value = situation;
            audInput.value = audience;
            draftBox.value = draft;
            draftBox.focus();
          },
        }, '带着这句试一次新场景迁移'),
      ),
    ));
  }

  const seedRow = el('div', { class: 'sp-clinic-seeds' },
    ...CLINIC_SEEDS.map((seed) => el('button', {
      type: 'button',
      class: 'sp-clinic-seed',
      onclick: () => {
        situation = seed.situation;
        audience = seed.audience;
        sitInput.value = situation;
        audInput.value = audience;
        draftBox.placeholder = seed.placeholder;
        draftBox.focus();
      },
    }, seed.label)),
  );

  async function runClinic() {
    const cleanDraft = (draft || '').trim();
    if (!cleanDraft) {
      toast('先自己试着写一句日语，再看换挡对照更有感觉');
      draftBox.focus();
      return;
    }
    if (loading) return;
    loading = true;
    analyzeBtn.disabled = true;
    analyzeBtn.textContent = '对照中…';
    try {
      analysis = await api('/api/goals/jp-clinic', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          situation: (situation || '').trim(),
          audience: (audience || '').trim(),
          user_draft: cleanDraft,
          goal_title: goal?.title || '',
        }),
      });
      renderResult();
    } catch (err) {
      toast(err?.message || '这次对照没跑通，稍后再试');
    } finally {
      loading = false;
      analyzeBtn.disabled = false;
      analyzeBtn.textContent = '看看三档换挡对照';
    }
  }

  async function saveToGoalLog() {
    if (!goal?.id || saving) return;
    const parts = [
      `【日语表达迁移】情境：${(situation || '').trim() || '日常交流'}`,
      `原句：${(draft || '').trim()}`,
    ];
    if (retell.trim()) parts.push(`复述：${retell.trim()}`);
    if (transfer.trim()) parts.push(`换场迁移：${transfer.trim()}`);
    saving = true;
    try {
      await api('/api/c/goal_logs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          goal_id: goal.id,
          on_date: localIsoDate(),
          amount: 1,
          unit: '次',
          note: parts.join('\n'),
        }),
      });
      toast('已记进这个目标的人生章节');
      onLogSaved?.();
    } catch (err) {
      toast(err?.message || '记入进展失败');
    } finally {
      saving = false;
    }
  }

  function renderResult() {
    resultHost.replaceChildren();
    if (!analysis) return;

    if (analysis.keep_when) {
      resultHost.appendChild(el('div', { class: 'sp-clinic-keep' },
        el('strong', {}, '通用安全档（什么时候就该留着它）'),
        el('div', { style: 'margin-top:4px;opacity:.88' }, analysis.keep_when),
      ));
    }

    const spotLine = analysis.empty_seat
      ? `想换挡说透时，可调整这个通用位：「${analysis.empty_seat}」`
      : '这句话本身已带有清晰现场细节';
    resultHost.appendChild(el('div', { class: 'sp-clinic-spot' },
      el('strong', {}, spotLine),
      analysis.why ? el('div', { style: 'margin-top:4px;opacity:.86' }, analysis.why) : null,
    ));

    const contrasts = Array.isArray(analysis.contrasts) ? analysis.contrasts : [];
    if (contrasts.length) {
      resultHost.appendChild(el('div', { class: 'sp-clinic-contrasts' },
        ...contrasts.map((c) => el('div', { class: 'sp-clinic-contrast' },
          el('small', { class: 'sp-goal-area' }, [c.scene, c.audience].filter(Boolean).join(' · ')),
          el('div', { class: 'sp-clinic-jp' }, c.jp || ''),
          c.nuance ? el('p', { class: 'sp-clinic-nuance' }, c.nuance) : null,
        )),
      ));
    }

    const retellInput = el('textarea', {
      class: 'sp-goal-textarea',
      placeholder: analysis.retell_prompt || '挑一句更顺耳的，用自己的话复述一遍',
      value: retell,
      oninput: (e) => { retell = e.target.value; },
    });
    const transferInput = el('textarea', {
      class: 'sp-goal-textarea',
      placeholder: '试着把刚练顺的语气迁到这个全新生活场景里（不必追求标准答案）',
      value: transfer,
      oninput: (e) => { transfer = e.target.value; },
    });

    resultHost.appendChild(el('div', {},
      el('p', { class: 'sp-goal-section-label' }, '3. 选顺手的一档，用自己的话复述'),
      retellInput,
    ));
    resultHost.appendChild(el('div', {},
      el('p', { class: 'sp-goal-section-label' }, `4. 跨场景真实迁移 · ${analysis.transfer_scene || ''}`),
      transferInput,
    ));

    if (goal?.id) {
      resultHost.appendChild(el('div', { class: 'sp-goal-inline-form' },
        el('button', {
          type: 'button',
          class: 'sp-goal-ghost-btn',
          onclick: () => void saveToGoalLog(),
        }, '顺手记进本目标进展'),
      ));
    }
  }

  renderEcho();
  root.append(
    echoHost,
    el('div', {},
      el('p', { class: 'sp-goal-section-label' }, '1. 选一个真实场景，或改成你此刻想说的'),
      seedRow,
      el('div', { class: 'sp-goal-inline-form', style: 'margin-top:8px' }, sitInput, audInput),
    ),
    el('div', { style: 'margin-top:12px' },
      el('p', { class: 'sp-goal-section-label' }, '2. 先按你现在的想法写一句日语（通用句完全没问题）'),
      draftBox,
      el('div', { class: 'sp-goal-inline-form', style: 'margin-top:8px' }, analyzeBtn),
    ),
    resultHost,
  );

  return root;
}
