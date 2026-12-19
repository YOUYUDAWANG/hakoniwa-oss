// 设置 · 「模型与定时」分页（原生新空间版：轻量读 GET /api/butler/config，不再拉 500KB 对话历史）
import { el, api, post, toast } from '../lib.js';
import { combo } from '../ui/combo.js';
import { renderHerRoutines } from './her-routines.js';

const IMAGE_MODEL_RE = /image|imagen|flux|seedream|recraft|dall/i;

function imageGroups(names) {
  return [
    { label: '生图模型', items: names.filter((m) => IMAGE_MODEL_RE.test(m)) },
    { label: '其他模型', items: names.filter((m) => !IMAGE_MODEL_RE.test(m)) },
  ];
}

function schedulePlanHint(plan) {
  const items = (Array.isArray(plan) ? plan : []).filter((p) => p && p.label && p.when).map((p) => `${p.label} ${p.when}`);
  return items.length ? `到点自动跑：${items.join('；')}` : '';
}

function switchRow(label, input, hint = '') {
  return el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' }, label),
      hint ? el('span', { class: 'sp-set-row-sub' }, hint) : null),
    input);
}

function cleanErrorText(raw) {
  const text = String(raw || '').trim();
  if (!text) return '连接或调用异常';
  if (/<!doctype html|<html\b/i.test(text)) {
    const code = text.match(/\b(4\d\d|5\d\d)\b/);
    return code ? `网关返回 ${code[1]} 超时或异常` : '网关返回异常页面';
  }
  const oneLine = text.replace(/\s+/g, ' ').trim();
  return oneLine.length > 96 ? `${oneLine.slice(0, 95)}…` : oneLine;
}

function renderModelSection(data, reload) {
  const c = data.config || {};
  const prefs = data.prefs || {};
  const faults = Array.isArray(data.faults) ? data.faults : [];
  const insight = data.insight || null;
  const recentFailures = Array.isArray(data.recent_failures) ? data.recent_failures : [];

  const kind = el('select', { name: 'kind', class: 'sp-set-input' },
    el('option', { value: 'openai' }, 'OpenAI 兼容（CPA、Sub2API）'),
    el('option', { value: 'anthropic' }, 'Anthropic 原生'));
  kind.value = c.kind || 'openai';

  const url = el('input', { name: 'base_url', type: 'url', class: 'sp-set-input', value: c.base_url || '', placeholder: 'https://api.example.com/v1', autocomplete: 'off' });
  const key = el('input', { name: 'api_key', type: 'password', class: 'sp-set-input', autocomplete: 'new-password', placeholder: c.has_key ? `已存（尾号 ${c.key_tail}），不改留空` : '粘贴网关 Key' });
  const deep = el('input', { name: 'model_deep', class: 'sp-set-input', value: c.model_deep || '', placeholder: '深度思考模型', autocomplete: 'off', spellcheck: 'false' });
  const fast = el('input', { name: 'model_fast', class: 'sp-set-input', value: c.model_fast || '', placeholder: '留空同深想模型', autocomplete: 'off', spellcheck: 'false' });
  const chat = el('input', { name: 'model_chat', class: 'sp-set-input', value: c.model_chat || '', placeholder: '留空跟深想模型', autocomplete: 'off', spellcheck: 'false' });
  const review = el('input', { name: 'model_review', class: 'sp-set-input', value: c.model_review || '', placeholder: '留空同深想模型', autocomplete: 'off', spellcheck: 'false' });
  const songArt = el('input', { name: 'model_song_art', class: 'sp-set-input', value: c.model_song_art || '', placeholder: '留空同深想模型', autocomplete: 'off', spellcheck: 'false' });
  const image = el('input', { name: 'model_image', class: 'sp-set-input', value: String(c.model_image || '').trim(), placeholder: '未选择', autocomplete: 'off', spellcheck: 'false' });

  const pick = { listLabel: '模型', loadingNote: '还没取到模型列表，可以直接填名字' };
  const deepPick = combo(deep, pick);
  const fastPick = combo(fast, { ...pick, emptyLabel: '同深想模型' });
  const chatPick = combo(chat, { ...pick, emptyLabel: '用默认挡位' });
  const reviewPick = combo(review, { ...pick, emptyLabel: '同深想模型' });
  const songArtPick = combo(songArt, { ...pick, emptyLabel: '同深想模型' });
  const imagePick = combo(image, { ...pick, emptyLabel: '未选择' });

  const on = el('input', { type: 'checkbox', role: 'switch', class: 'ui-switch', name: 'enabled', 'aria-label': '启用云端辅助模型' });
  on.checked = Boolean(c.enabled);
  const sched = el('input', { type: 'checkbox', role: 'switch', class: 'ui-switch', name: 'schedule', 'aria-label': '启用定时调度' });
  sched.checked = Boolean(prefs.schedule);
  const tell = el('input', { type: 'checkbox', role: 'switch', class: 'ui-switch', name: 'tell_morning', disabled: !data.loop, 'aria-label': '早报推送至私聊' });
  tell.checked = Boolean(prefs.tell_morning);

  const badge = el('span', { class: `sp-set-badge${c.ready ? ' is-ok' : ' is-warn'}` }, c.ready ? '已就绪' : '未配置');
  const alertsBox = el('div', { class: 'sp-set-alerts', hidden: true });
  const fieldWarns = {
    chat: el('span', { class: 'sp-set-field-warn', hidden: true }),
    image: el('span', { class: 'sp-set-field-warn', hidden: true }),
    deep: el('span', { class: 'sp-set-field-warn', hidden: true }),
    fast: el('span', { class: 'sp-set-field-warn', hidden: true }),
    review: el('span', { class: 'sp-set-field-warn', hidden: true }),
    songArt: el('span', { class: 'sp-set-field-warn', hidden: true }),
  };

  let gatewayModels = null;
  let gatewayListError = '';

  const refreshHealth = () => {
    const issues = [];
    for (const f of faults) {
      issues.push({
        tone: 'bad',
        tag: f.label || f.key || '模型故障',
        text: cleanErrorText(f.last_error),
      });
    }
    if (insight?.enabled && insight?.env_managed && insight.in_sync === false) {
      const drifted = Array.isArray(insight.drifted) && insight.drifted.length ? `（${insight.drifted.join('、')}）` : '';
      issues.push({
        tone: 'warn',
        tag: '思考层未同步',
        text: `运行中的模型与当前设置不一致${drifted}，点下方「保存配置」即可同步`,
      });
    }
    if (gatewayListError) {
      issues.push({
        tone: 'bad',
        tag: '模型网关',
        text: `拉取可用模型失败：${cleanErrorText(gatewayListError)}`,
      });
    }
    const missingConfigured = [];
    const checkList = [
      { key: 'chat', label: '主对话模型', input: chat },
      { key: 'image', label: '生图模型', input: image },
      { key: 'deep', label: '深想模型', input: deep },
      { key: 'fast', label: '日常模型', input: fast },
      { key: 'review', label: '录音清洗与整理模型', input: review },
      { key: 'songArt', label: '曲绘分镜模型', input: songArt },
    ];
    for (const item of checkList) {
      const val = item.input.value.trim();
      const warnEl = fieldWarns[item.key];
      const missing = Boolean(gatewayModels && val && !gatewayModels.has(val));
      warnEl.hidden = !missing;
      warnEl.textContent = missing ? `网关里找不到「${val}」，请重新选择` : '';
      if (missing) missingConfigured.push(`${item.label}（${val}）`);
    }
    if (missingConfigured.length) {
      issues.push({
        tone: 'bad',
        tag: '模型已下线',
        text: `${missingConfigured.join('、')} 不在当前网关可用列表中`,
      });
    }
    if (gatewayModels && insight?.enabled && insight?.runtime) {
      const rtMissing = [...new Set([insight.runtime.extract, insight.runtime.reflect, insight.runtime.refresh].filter((m) => m && !gatewayModels.has(m)))];
      if (rtMissing.length) {
        issues.push({
          tone: 'bad',
          tag: '思考层模型不可用',
          text: `思考层仍在请求网关已下线的 ${rtMissing.join('、')}，保存配置即可同步切换`,
        });
      }
    }
    const openFaultKeys = new Set(faults.map((f) => f.key));
    for (const rf of recentFailures) {
      if (!rf || Number(rf.fails) < 3) continue;
      if (openFaultKeys.has('model') || openFaultKeys.has('image')) continue;
      issues.push({
        tone: 'warn',
        tag: '近期报错',
        text: `${rf.model} 近 24 小时失败 ${rf.fails} 次：${cleanErrorText(rf.last_error)}`,
      });
    }

    if (issues.length) {
      alertsBox.replaceChildren(...issues.map((it) => el('div', { class: 'sp-set-alert-row' },
        el('span', { class: `sp-set-tag is-${it.tone}` }, it.tag),
        el('span', { class: 'sp-set-alert-text' }, it.text))));
      alertsBox.hidden = false;
    } else {
      alertsBox.replaceChildren();
      alertsBox.hidden = true;
    }

    const hasBad = issues.some((it) => it.tone === 'bad');
    const hasWarn = issues.length > 0;
    if (!c.ready) {
      badge.className = 'sp-set-badge is-warn';
      badge.textContent = '未配置';
    } else if (hasBad) {
      badge.className = 'sp-set-badge is-bad';
      badge.textContent = '存在异常';
    } else if (hasWarn) {
      badge.className = 'sp-set-badge is-warn';
      badge.textContent = '需注意';
    } else {
      badge.className = 'sp-set-badge is-ok';
      badge.textContent = '已就绪';
    }
  };

  for (const inp of [chat, image, deep, fast, review, songArt]) {
    inp.addEventListener('input', refreshHealth);
    inp.addEventListener('change', refreshHealth);
  }
  refreshHealth();

  const msg = el('span', { class: 'sp-set-msg' });
  const fetchBtn = el('button', { class: 'btn quiet', type: 'button' }, '拉取模型列表');

  const applyModels = (models) => {
    const names = [...new Set((models || []).map((m) => String(m || '').trim()).filter(Boolean))];
    gatewayModels = names.length ? new Set(names) : null;
    gatewayListError = '';
    for (const p of [deepPick, fastPick, chatPick, reviewPick, songArtPick]) p.setOptions(names);
    imagePick.setOptions(imageGroups(names));
    refreshHealth();
  };

  const pullModels = async ({ silent } = {}) => {
    fetchBtn.disabled = true;
    if (!silent) msg.textContent = '拉取模型列表中…';
    try {
      const r = await post('/api/butler/models', {
        kind: kind.value,
        base_url: url.value.trim(),
        api_key: silent ? '' : key.value.trim(),
      });
      applyModels(r.models || []);
      if (!silent) {
        msg.textContent = `已加载 ${(r.models || []).length} 个可选模型`;
        toast(`已加载 ${(r.models || []).length} 个模型`);
      }
    } catch (e) {
      gatewayListError = e?.message || '拉取失败';
      refreshHealth();
      if (!silent) msg.textContent = gatewayListError;
    } finally {
      fetchBtn.disabled = false;
    }
  };
  fetchBtn.addEventListener('click', () => pullModels({ silent: false }));
  if (c.has_key) pullModels({ silent: true });

  const fld = (label, ctrl, hint = '', warnNode = null) => el('label', { class: 'sp-set-field' },
    el('span', { class: 'sp-set-label' }, label),
    ctrl,
    warnNode,
    hint ? el('span', { class: 'sp-set-field-hint' }, hint) : null);

  const gwSummary = [c.ready ? '已就绪' : '未配置', c.base_url ? c.base_url.replace(/^https?:\/\//, '') : ''].filter(Boolean).join(' · ');
  const gatewayFold = el('details', { class: 'sp-set-fold', open: (!c.has_key || !c.base_url) || null },
    el('summary', {},
      el('span', {}, '网关与总开关'),
      el('span', { class: 'sp-set-fold-meta num' }, gwSummary)),
    el('div', { class: 'sp-set-fold-body' },
      el('div', { class: 'sp-set-grid-2' },
        fld('接口协议', kind),
        fld('网关地址', url),
        fld('API Key', key)),
      el('div', { class: 'sp-set-list sp-set-sublist' },
        switchRow('启用云端辅助模型', on, '控制箱庭云端辅助任务（邮件抽取、复盘、曲绘、生图），不影响本地小夏主对话'),
        switchRow('启用定时调度', sched, schedulePlanHint(data.schedule_plan)),
        switchRow('早报推送至私聊', tell, data.loop ? '' : '未连接中台私聊通道'))));

  const hgSlots = (data.hg_slots && typeof data.hg_slots === 'object') ? data.hg_slots : {};
  const hgConsoleUrl = String(data.hg_console_url || '').trim();
  const isHgManaged = [c.model_chat, c.model_deep, c.model_fast, c.model_image, c.model_review, c.model_song_art].some((m) => String(m || '').trim().startsWith('slot/'));
  const reviewSlotResolved = String(c.model_review || '').trim().startsWith('slot/')
    ? (hgSlots[String(c.model_review || '').trim()]?.model || '')
    : '';
  const reviewHint = reviewSlotResolved
    ? `当前槽位解析：${reviewSlotResolved}；留空同深想模型`
    : '切场、对话精洗与复盘剖析共用，留空同深想模型';
  const reviewField = fld('录音清洗与整理模型', reviewPick.node, reviewHint, fieldWarns.review);

  const songArtSlotResolved = String(c.model_song_art || '').trim().startsWith('slot/')
    ? (hgSlots[String(c.model_song_art || '').trim()]?.model || '')
    : '';
  const songArtHint = songArtSlotResolved
    ? `当前槽位解析：${songArtSlotResolved}；留空同深想模型`
    : '听歌曲绘的查歌、立绘查找与分镜设计，留空同深想模型';
  const songArtField = fld('曲绘分镜模型', songArtPick.node, songArtHint, fieldWarns.songArt);

  const manualFields = el('div', { class: 'sp-set-grid-2' },
    fld('主对话模型', chatPick.node, '小夏全部对话与后台回合，留空跟深想模型', fieldWarns.chat),
    fld('生图模型（壁纸/配图）', imagePick.node, '壁纸、曲绘、画桌与小夏画图', fieldWarns.image),
    fld('深想模型（云端）', deepPick.node, '邮件、复盘、音乐、思考层洞察与兜底', fieldWarns.deep),
    fld('日常模型（云端）', fastPick.node, '轻量整理与思考层抽取，留空跟深想模型', fieldWarns.fast),
    reviewField,
    songArtField);

  let managedNode = null;
  let fieldsArea = manualFields;
  if (isHgManaged) {
    const chatSid = String(c.model_chat || '').trim();
    const deepSid = String(c.model_deep || '').trim();
    const fastSid = String(c.model_fast || '').trim();
    const defaultDeepSlot = hgSlots['slot/hakoniwa-deep'] ? 'slot/hakoniwa-deep' : 'slot/hakoniwa-chat';
    const defaultFastSlot = hgSlots['slot/hakoniwa-fast'] ? 'slot/hakoniwa-fast' : 'slot/hakoniwa-chat';
    const slotDefs = [
      { key: 'model_chat', title: '主对话（含小夏）', sid: chatSid, defaultSlot: 'slot/hakoniwa-chat', inheritDeep: false, input: chat },
      { key: 'model_image', title: '生图（壁纸/曲绘/画桌）', sid: String(c.model_image || '').trim(), defaultSlot: 'slot/hakoniwa-image', inheritDeep: false, input: image },
      { key: 'model_deep', title: '深想与思考层洞察', sid: deepSid, defaultSlot: defaultDeepSlot, inheritDeep: false, input: deep },
      { key: 'model_fast', title: '轻量快任务与抽取', sid: fastSid, defaultSlot: defaultFastSlot, inheritDeep: true, input: fast },
      { key: 'model_review', title: '录音清洗与整理', sid: String(c.model_review || '').trim(), defaultSlot: 'slot/hakoniwa-review', inheritDeep: true, input: review },
      { key: 'model_song_art', title: '曲绘分镜', sid: String(c.model_song_art || '').trim(), defaultSlot: 'slot/hakoniwa-song-art', inheritDeep: true, input: songArt },
    ];
    const mergedCoreText = chatSid.startsWith('slot/')
      && (deepSid === chatSid || !deepSid)
      && (fastSid === chatSid || !fastSid);
    const displayDefs = mergedCoreText
      ? [
        { key: 'model_chat', title: '主对话 / 深想 / 快任务（三合一）', sid: chatSid, inheritDeep: false },
        ...slotDefs.filter((d) => !['model_chat', 'model_deep', 'model_fast'].includes(d.key)),
      ]
      : slotDefs;
    const hasDriftedSlot = slotDefs.some(({ sid, inheritDeep }) => {
      if (!sid) return !inheritDeep || !deepSid.startsWith('slot/');
      return !sid.startsWith('slot/');
    });
    const restoreBtn = hasDriftedSlot
      ? el('button', {
        class: 'btn quiet',
        type: 'button',
        onclick: () => {
          for (const def of slotDefs) {
            if (!def.sid.startsWith('slot/')) {
              const targetSlot = (!def.inheritDeep || hgSlots[def.defaultSlot]) ? def.defaultSlot : '';
              def.input.value = targetSlot;
            }
          }
          refreshHealth();
          form.requestSubmit();
        },
      }, '一键恢复 HG 托管')
      : null;

    managedNode = el('div', { class: 'sp-set-hg-slots' },
      el('div', { class: 'sp-set-hg-head' },
        el('div', { class: 'sp-set-hg-copy' },
          el('span', { class: 'sp-set-row-title' }, '已由 HG 统一托管'),
          el('span', { class: 'sp-set-row-sub' }, '全部模型与兜底顺位统一在 HG 控制台管理，修改即时生效')),
        el('div', { class: 'sp-set-hg-actions' },
          restoreBtn,
          hgConsoleUrl
            ? el('a', { class: 'btn', href: hgConsoleUrl, target: '_blank', rel: 'noopener noreferrer' }, '去 HG 管理模型 ↗')
            : null)),
      el('div', { class: 'sp-set-list' }, ...displayDefs.map(({ title, sid, inheritDeep }) => {
        const effectiveSid = sid || (inheritDeep ? deepSid : '');
        const isSlot = effectiveSid.startsWith('slot/');
        const isManualOverride = Boolean(sid) && !sid.startsWith('slot/');
        const info = isSlot ? (hgSlots[effectiveSid] || null) : null;
        const resolved = info?.model || '';
        const fallbacks = Array.isArray(info?.fallbacks) && info.fallbacks.length ? `备：${info.fallbacks.join(' → ')}` : '';
        const subText = isManualOverride
          ? `手动覆盖 · ${sid}`
          : (!sid && inheritDeep && deepSid ? `跟随深想 · ${deepSid}` : (effectiveSid || '未绑定'));
        const rightPrimary = isManualOverride
          ? sid
          : (resolved || (effectiveSid ? '网关在线解析' : '—'));
        const rightSub = isManualOverride ? '未走 HG 兜底顺位' : fallbacks;
        return el('div', { class: `sp-set-row sp-set-hg-row${isManualOverride ? ' is-override' : ''}` },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, title),
            el('span', { class: `sp-set-row-sub num${isManualOverride ? ' is-warn' : ''}` }, subText)),
          el('div', { class: 'sp-set-hg-target' },
            el('span', { class: 'sp-set-hg-model num' }, rightPrimary),
            rightSub ? el('span', { class: `sp-set-row-sub num${isManualOverride ? ' is-warn' : ''}` }, rightSub) : null));
      })));
    fieldsArea = el('details', { class: 'sp-set-fold' },
      el('summary', {},
        el('span', {}, '高级：槽位绑定与手动覆盖'),
        el('span', { class: 'sp-set-fold-meta' }, hasDriftedSlot ? '存在手动覆盖，可点上方一键恢复' : '一般无需修改')),
      el('div', { class: 'sp-set-fold-body' }, manualFields));
  }

  const saveBtn = el('button', { class: 'btn', type: 'submit' }, '保存配置');
  const form = el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      saveBtn.disabled = true;
      msg.textContent = '保存中…';
      try {
        const res = await post('/api/butler/config', {
          kind: kind.value,
          base_url: url.value.trim(),
          api_key: key.value.trim(),
          model_deep: deep.value.trim(),
          model_fast: fast.value.trim(),
          model_chat: chat.value.trim(),
          model_review: review.value.trim(),
          model_song_art: songArt.value.trim(),
          model_image: image.value.trim(),
          enabled: on.checked,
          prefs: {
            schedule: sched.checked,
            tell_morning: tell.checked,
          },
        });
        const sync = res?.insight_sync;
        if (sync && sync.ok === false) {
          const note = `配置已保存，思考层同步未完成：${cleanErrorText(sync.error)}`;
          toast(note);
          msg.textContent = note;
        } else if (sync && sync.changed && sync.restarted) {
          toast('模型配置已保存，思考层已同步更新');
          msg.textContent = '已保存并同步思考层';
        } else {
          toast('模型配置已保存');
          msg.textContent = '已保存';
        }
        setTimeout(reload, 250);
      } catch (err) {
        msg.textContent = err?.message || '保存失败';
        saveBtn.disabled = false;
      }
    },
  },
    alertsBox,
    managedNode,
    fieldsArea,
    gatewayFold,
    el('div', { class: 'sp-set-actions' }, saveBtn, fetchBtn, msg));

  return el('section', { class: 'sp-set-sec' },
    el('div', { class: 'sp-set-sec-head' },
      el('h2', {}, '模型'),
      badge),
    form);
}

export function createModelsPanel({ routinesNode = null } = {}) {
  const host = el('div', { class: 'sp-set-stack' });
  const modelWrap = el('div', { class: 'sp-set-model-wrap' }, el('p', { class: 'sp-set-loading' }, '读取模型配置…'));
  const routinesWrap = el('section', { class: 'sp-set-sec' }, routinesNode || renderHerRoutines());
  host.append(modelWrap, routinesWrap);

  const loadModels = async () => {
    try {
      const data = await api('/api/butler/config');
      modelWrap.replaceChildren(renderModelSection(data, loadModels));
    } catch (err) {
      modelWrap.replaceChildren(
        el('p', { class: 'sp-set-err' }, `模型配置读不到：${err?.message || '网络异常'}`),
        el('button', { type: 'button', class: 'btn quiet', onclick: loadModels }, '重试'),
      );
    }
  };

  return { node: host, load: loadModels };
}
