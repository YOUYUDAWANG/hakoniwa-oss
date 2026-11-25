// 「箱庭 · Hakoniwa」多皮肤主题系统（默认手账 / 青松素笺 / 夜色舞台 / 京都唐纸）
// + 2.5D 动态光影画布 + 3D 磁吸视差卡片

// ============================================================================
// 0. 多皮肤注册表与偏好状态管理（SKINS Registry & Reactive Capabilities）
// ============================================================================
export const SKINS = {
  nijika: {
    id: 'nijika',
    name: '箱庭默认 · 晴窗书案',
    shortName: '默认',
    category: '默认主题 · 光学书案',
    badge: '默认',
    brandSub: 'HAKONIWA · 个人智能空间',
    butlerName: '箱庭助手',
    kicker: 'HAKONIWA · LIVING DESK',
    nameplate: '箱庭助手 · HAKONIWA ASSISTANT',
    desc: '箱庭开源版默认中性主题：暖纸书案配色、光学玻璃层次与简洁陪伴提示。支持自行扩展自定义人格与皮肤包。',
    swatches: ['#fbf7ef', '#f5b82e', '#d63a3a', '#3b6e45'],
    tags: ['晴窗书案', '光学玻璃', '中性默认', '可扩展皮肤'],
    defaults: { companion: false, rimWalker: false, canvas: false, tilt: false },
  },
  original: {
    id: 'original',
    name: '原皮 · 青松素笺',
    shortName: '原皮',
    category: '经典原皮 · 现代极简',
    badge: '素笺',
    brandSub: 'HAKONIWA · 个人智能中枢',
    butlerName: '管家',
    kicker: '',
    nameplate: '',
    desc: '克制工具美学：苍松墨绿与暖白素笺配色、纯粹排版、零装饰与零画布粒子开销，专注高密度信息阅读。',
    swatches: ['#f9f8f5', '#1d5948', '#225582', '#162024'],
    tags: ['极简排版', '苍松墨绿', '编辑部风格', '零粒子开销'],
    defaults: { companion: false, rimWalker: false, canvas: false, tilt: false },
  },
  starry: {
    id: 'starry',
    name: '夜色棱镜 · 暗房流光',
    shortName: '夜色',
    category: '主题皮肤 · 夜间光影',
    badge: '夜色',
    brandSub: 'HAKONIWA · NIGHT STUDIO',
    butlerName: '箱庭助手',
    kicker: 'HAKONIWA · NIGHT STUDIO',
    nameplate: '箱庭助手 · NIGHT MODE',
    desc: '夜间工作室特调：琥珀金、靛蓝与深炭高对比配色，适合深夜阅读、写作与听歌。',
    swatches: ['#f5b82e', '#3b82f6', '#ec4899', '#ef4444'],
    tags: ['夜间护眼', '琥珀与靛蓝', '微光画布', '3D 卡片'],
    defaults: { companion: false, rimWalker: false, canvas: true, tilt: true },
  },
  washi: {
    id: 'washi',
    name: '京都唐纸 · 金缮手账',
    shortName: '唐纸',
    category: '主题皮肤 · 人文和纸',
    badge: '唐纸',
    brandSub: 'HAKONIWA · 金缮手账',
    butlerName: '管家',
    kicker: '',
    nameplate: '',
    desc: '面向钟爱纸本手账的用户：亚麻和纸肌理、朱印绯红与苔绿配色，温润卡片质感。',
    swatches: ['#f5efe2', '#9e3b2b', '#c8963e', '#3f624d'],
    tags: ['人文无角色', '朱印与苔绿', '金砂微粒', '和纸肌理'],
    defaults: { companion: false, rimWalker: false, canvas: true, tilt: true },
  },
  terminal: {
    id: 'terminal',
    name: '精密终端 · 深色控制台',
    shortName: '精密终端',
    category: '主题皮肤 · 工业机能',
    badge: '终端',
    brandSub: 'HAKONIWA · TACTICAL HUB',
    butlerName: '中枢',
    kicker: 'HAKONIWA // TACTICAL HUB',
    nameplate: '系统总控中枢 · CORE',
    desc: '高对比琥珀警示黄、深色网格与清晰状态面板，适合高频监控与任务编排。',
    swatches: ['#121417', '#F5A524', '#38BDF8', '#272B33'],
    tags: ['高对比终端', '深色机能', '状态仪表', '任务编排'],
    defaults: { companion: false, rimWalker: false, canvas: false, tilt: false },
  },
  planner: {
    id: 'planner',
    name: '明快日程 · 企划看板',
    shortName: '日程看板',
    category: '主题皮肤 · 明快日程',
    badge: '企划',
    brandSub: 'HAKONIWA · PLANNER',
    butlerName: '日程助理',
    kicker: 'HAKONIWA // PLANNER',
    nameplate: '日程规划助理 · PLANNER',
    desc: '暖奶油底色与高对比主行动卡片，突出每日节奏与关键推进事项。',
    swatches: ['#FFF7EC', '#F39800', '#FF5A79', '#2B2523'],
    tags: ['暖奶油底色', '明快日程', '高对比卡片'],
    defaults: { companion: false, rimWalker: false, canvas: false, tilt: false },
  },
  macos: {
    id: 'macos',
    name: '玻璃桌面 · 多窗空间',
    shortName: '玻璃桌面',
    category: '经典桌面 · 多窗与快捷栏',
    badge: '桌面',
    brandSub: 'LIQUID GLASS · DESKTOP',
    butlerName: '箱庭助手',
    kicker: 'HAKONIWA // LIQUID GLASS',
    nameplate: '箱庭助手 · DESKTOP',
    desc: '半透明毛玻璃多窗口桌面体验：支持自由缩放、分屏与底部快捷栏。',
    swatches: ['#FFF8EE', '#F5A524', '#38BDF8', '#2A1D12'],
    tags: ['自由多窗口', '底部快捷栏', '毛玻璃质感'],
    defaults: { companion: false, rimWalker: false, canvas: false, tilt: false },
  },
};

export const SKIN_ORDER = ['nijika', 'terminal', 'planner', 'macos', 'starry', 'washi', 'original'];
export const GALLERY_SKINS = SKIN_ORDER.filter((id) => !['terminal', 'planner', 'macos'].includes(id));

// ============================================================================
// 0.2 网页形态系统（Webpage Form Modes）
// ============================================================================
export const FORM_MODES = {
  os: {
    id: 'os',
    name: '箱庭空间 · 桌面形态',
    shortName: '箱庭空间',
    desc: '现代光学空间与多视图流畅切换',
  },
  classic: {
    id: 'classic',
    name: '经典侧栏',
    shortName: '经典侧栏',
    desc: '经典左侧导航栏与高密度工作区',
  },
};
export const FORM_ORDER = ['os', 'classic'];
const RETIRED_FORMS = ['room', 'magazine', 'desk'];

export const CHIBI_ROSTER = [];

export function getActiveForm() {
  let saved = 'os';
  try { saved = localStorage.getItem('hk-form') || 'os'; } catch { /* ignore */ }
  if (RETIRED_FORMS.includes(saved)) return 'classic';
  return FORM_MODES[saved] ? saved : 'os';
}

export function setActiveForm(formId) {
  const target = FORM_MODES[formId] ? formId : 'os';
  try { localStorage.setItem('hk-form', target); } catch { /* ignore */ }
  const run = () => {
    document.documentElement.dataset.form = target;
    window.dispatchEvent(new CustomEvent('hk-form-change', { detail: { form: target } }));
  };
  if (typeof document.startViewTransition === 'function' && !reducedMotionMql?.matches) {
    try {
      const vt = document.startViewTransition(run);
      vt.finished.finally(() => {
        const h1 = document.querySelector('#page h1');
        if (h1) {
          if (!h1.hasAttribute('tabindex')) h1.setAttribute('tabindex', '-1');
          h1.focus({ preventScroll: true });
        }
      });
      return;
    } catch { /* fallback */ }
  }
  run();
}

export function getActiveSkin() {
  let saved = 'nijika';
  try { saved = localStorage.getItem('hk-skin') || 'nijika'; } catch { /* ignore */ }
  return SKINS[saved] ? saved : 'nijika';
}

export function getSkinConfig(skinId = getActiveSkin()) {
  return SKINS[skinId] || SKINS.nijika;
}

export function getSkinPrefs() {
  const fallback = { companion: 'auto', rimWalker: 'auto', canvas: 'auto', tilt: 'auto' };
  try {
    const raw = localStorage.getItem('hk-skin-prefs');
    if (!raw) return fallback;
    const parsed = JSON.parse(raw);
    return { ...fallback, ...(parsed && typeof parsed === 'object' ? parsed : {}) };
  } catch {
    return fallback;
  }
}

export function resolveSkinCapabilities(skinId = getActiveSkin()) {
  const skin = getSkinConfig(skinId);
  const prefs = getSkinPrefs();
  const resolveFlag = (key) => {
    if (prefs[key] === 'on') return true;
    if (prefs[key] === 'off') return false;
    return Boolean(skin.defaults[key]);
  };
  return {
    companion: resolveFlag('companion'),
    rimWalker: resolveFlag('rimWalker'),
    canvas: resolveFlag('canvas'),
    tilt: resolveFlag('tilt'),
  };
}

export function getButlerDisplayName() {
  const skin = getSkinConfig();
  const cap = resolveSkinCapabilities(skin.id);
  if (cap.companion && skin.butlerName === '管家') return '助手';
  return skin.butlerName || '助手';
}

function syncShellAndLiveDOM(skinId, cap) {
  const skin = getSkinConfig(skinId);
  const root = document.documentElement;
  root.dataset.skin = skin.id;
  root.dataset.form = getActiveForm();
  root.dataset.companion = cap.companion ? 'on' : 'none';
  root.dataset.rimWalker = cap.rimWalker ? 'on' : 'none';
  root.dataset.canvas = cap.canvas ? 'on' : 'none';
  root.dataset.tilt = cap.tilt ? 'on' : 'none';
  root.style.setProperty('--skin', skin.id);
  root.style.setProperty('--companion-ui', cap.companion ? 'visible' : 'none');

  const badgeEl = document.getElementById('brand-badge');
  if (badgeEl) badgeEl.textContent = skin.badge;
  const subEl = document.getElementById('brand-sub');
  if (subEl) subEl.textContent = skin.brandSub;
  const skinLbl = document.getElementById('skin-label');
  if (skinLbl) skinLbl.textContent = skin.shortName;

  // 同步主导航与手机底栏的对话入口文案
  const bName = getButlerDisplayName();
  for (const chatLink of document.querySelectorAll('#top a[data-page="chat"] span')) {
    const isNarrow = chatLink.closest('a')?.classList.contains('narrow-only');
    chatLink.textContent = isNarrow ? (bName === '助手' ? '助手' : '对话') : `${bName}对话`;
  }

  // 实时同步当前页面已渲染卡片中的称呼与名牌文案（无需整页刷新即可看到切换效果）
  for (const elNode of document.querySelectorAll('.bento-title-text')) {
    if (elNode.textContent.includes('向你确认')) elNode.textContent = `${bName}向你确认`;
    else if (elNode.textContent.includes('已帮你整理好')) elNode.textContent = `${bName}已帮你整理好`;
    else if (elNode.textContent.includes('正在整理')) elNode.textContent = `${bName}正在整理`;
    else if (elNode.textContent.includes('主动问你')) elNode.textContent = `${bName}主动问你`;
  }
  for (const kickerText of document.querySelectorAll('.nijika-hero-kicker span:nth-child(2)')) {
    kickerText.textContent = skin.kicker || 'HAKONIWA · LIVING DESK';
  }
  for (const plateText of document.querySelectorAll('.speech-nameplate span:nth-child(2)')) {
    plateText.textContent = skin.nameplate || '箱庭助手 · HAKONIWA ASSISTANT';
  }
  const inputEl = document.querySelector('.nijika-input-pill textarea, .nijika-input-pill input');
  if (inputEl && inputEl.placeholder) {
    inputEl.placeholder = inputEl.placeholder.replace(/助手|管家/g, bName);
  }

  // 若切换后关闭了 3D 倾斜，立即清理残留角度
  if (!cap.tilt && activeCard) {
    activeCard.style.removeProperty('--rx');
    activeCard.style.removeProperty('--ry');
    activeCard = null;
  }

  // 若切换后开启了画布且循环未运行，唤醒画布；若关闭了画布则清空
  if (cap.canvas) {
    if (!rafId && !reducedMotion && canvas) {
      rafId = requestAnimationFrame(tick);
    }
  } else if (ctx && width && height) {
    ctx.clearRect(0, 0, width, height);
  }
}

export function applySkinState() {
  const skinId = getActiveSkin();
  const cap = resolveSkinCapabilities(skinId);
  syncShellAndLiveDOM(skinId, cap);
  window.dispatchEvent(new CustomEvent('hk-skin-change', { detail: { skin: skinId, capabilities: cap } }));
}

export function setActiveSkin(skinId) {
  const target = SKINS[skinId] ? skinId : 'nijika';
  try { localStorage.setItem('hk-skin', target); } catch { /* ignore */ }
  const run = () => {
    applySkinState();
    if (width && height && resolveSkinCapabilities(target).canvas) {
      spawnCanvasParticles(width * 0.5, height * 0.24, 16);
    }
  };
  if (typeof document.startViewTransition === 'function' && !reducedMotionMql?.matches) {
    try {
      document.startViewTransition(run);
      return;
    } catch { /* fallback */ }
  }
  run();
}

export function setSkinPref(key, value) {
  const cur = getSkinPrefs();
  cur[key] = ['auto', 'on', 'off'].includes(value) ? value : 'auto';
  try { localStorage.setItem('hk-skin-prefs', JSON.stringify(cur)); } catch { /* ignore */ }
  applySkinState();
}

export function resetSkinPrefs() {
  try { localStorage.removeItem('hk-skin-prefs'); } catch { /* ignore */ }
  applySkinState();
}

// ============================================================================
// 0.5 悬浮「皮肤与主题工坊」快捷抽屉（Skin Studio Popover）
// ============================================================================
let activeSkinPopover = null;

export function closeSkinStudioPopover() {
  if (activeSkinPopover) {
    activeSkinPopover.remove();
    activeSkinPopover = null;
  }
}

export function toggleSkinStudioPopover(anchorEl) {
  if (activeSkinPopover) {
    closeSkinStudioPopover();
    return;
  }
  const pop = document.createElement('div');
  pop.id = 'skin-studio-popover';
  pop.className = 'skin-studio-popover';
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', '皮肤与主题切换工坊');

  const renderPopoverContent = () => {
    const curSkin = getActiveSkin();
    const prefs = getSkinPrefs();
    const cap = resolveSkinCapabilities(curSkin);

    const head = document.createElement('div');
    head.className = 'skin-pop-head';
    const titleWrap = document.createElement('div');
    titleWrap.innerHTML = '<strong>🎨 皮肤与主题系统</strong><span class="skin-pop-sub">一键切换原皮或主题皮肤</span>';
    const rightActs = document.createElement('div');
    rightActs.style.cssText = 'display:inline-flex;align-items:center;gap:6px;';
    const settingsLink = document.createElement('a');
    settingsLink.href = '#/settings';
    settingsLink.className = 'skin-pop-link';
    settingsLink.textContent = '外观设置 →';
    settingsLink.onclick = () => closeSkinStudioPopover();
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'skin-studio-close';
    closeBtn.setAttribute('aria-label', '关闭皮肤面板');
    closeBtn.textContent = '×';
    closeBtn.onclick = (e) => {
      e.stopPropagation();
      closeSkinStudioPopover();
    };
    rightActs.append(settingsLink, closeBtn);
    head.append(titleWrap, rightActs);

    const grid = document.createElement('div');
    grid.className = 'skin-pop-grid';

    for (const id of SKIN_ORDER) {
      const s = SKINS[id];
      const isAct = curSkin === id;
      const card = document.createElement('button');
      card.type = 'button';
      card.dataset.skinId = id;
      card.className = 'skin-pop-card skin-option-card' + (isAct ? ' is-active' : '');
      card.setAttribute('aria-pressed', isAct ? 'true' : 'false');
      card.onclick = (e) => {
        e.stopPropagation();
        setActiveSkin(id);
        renderPopoverContent();
      };

      const topRow = document.createElement('div');
      topRow.className = 'skin-pop-card-top';
      const swatches = document.createElement('span');
      swatches.className = 'skin-swatch-row';
      for (const hex of s.swatches) {
        const dot = document.createElement('i');
        dot.style.background = hex;
        swatches.appendChild(dot);
      }
      const statusBadge = document.createElement('span');
      statusBadge.className = 'skin-pop-status' + (isAct ? ' is-on' : '');
      statusBadge.textContent = isAct ? '✓ 使用中' : s.shortName;
      topRow.append(swatches, statusBadge);

      const nameEl = document.createElement('div');
      nameEl.className = 'skin-pop-name';
      nameEl.textContent = s.name;

      const catEl = document.createElement('div');
      catEl.className = 'skin-pop-cat';
      catEl.textContent = s.category;

      const tagsRow = document.createElement('div');
      tagsRow.className = 'skin-pop-tags';
      for (const t of s.tags.slice(0, 3)) {
        const pill = document.createElement('span');
        pill.textContent = t;
        tagsRow.appendChild(pill);
      }

      card.append(topRow, nameEl, catEl, tagsRow);
      grid.appendChild(card);
    }

    // 底部模块化微调开关（即使在原皮也能单独开小精灵，或在助手皮单独关粒子）
    const modBar = document.createElement('div');
    modBar.className = 'skin-pop-mods';
    const modTitle = document.createElement('span');
    modTitle.className = 'skin-mod-label';
    modTitle.textContent = '组件微调：';
    modBar.appendChild(modTitle);

    const modDefs = [
      { key: 'companion', label: '立绘陪伴', active: cap.companion },
      { key: 'rimWalker', label: '框沿小精灵', active: cap.rimWalker },
      { key: 'canvas', label: '2.5D 光影', active: cap.canvas },
    ];
    for (const m of modDefs) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'skin-mod-chip' + (m.active ? ' is-on' : '');
      const isOverridden = prefs[m.key] !== 'auto';
      btn.textContent = `${m.active ? '✓ ' : ''}${m.label}${isOverridden ? ' *' : ''}`;
      btn.title = '点击切换开启/关闭（星号表示已手动覆盖皮肤默认配置）';
      btn.onclick = (e) => {
        e.stopPropagation();
        const nextVal = m.active ? 'off' : 'on';
        setSkinPref(m.key, nextVal);
        renderPopoverContent();
      };
      modBar.appendChild(btn);
    }

    if (Object.values(prefs).some((v) => v !== 'auto')) {
      const resetBtn = document.createElement('button');
      resetBtn.type = 'button';
      resetBtn.className = 'skin-mod-reset';
      resetBtn.textContent = '恢复默认';
      resetBtn.onclick = (e) => {
        e.stopPropagation();
        resetSkinPrefs();
        renderPopoverContent();
      };
      modBar.appendChild(resetBtn);
    }

    // 网页形态大胆切换栏（箱庭漫游 / 画报跨页 / 手账拼贴桌 / 经典侧栏）
    const formBar = document.createElement('div');
    formBar.className = 'skin-pop-mods';
    const formTitle = document.createElement('span');
    formTitle.className = 'skin-mod-label';
    formTitle.textContent = '网页形态：';
    formBar.appendChild(formTitle);
    const curForm = getActiveForm();
    for (const fid of FORM_ORDER) {
      const fm = FORM_MODES[fid];
      const fbtn = document.createElement('button');
      fbtn.type = 'button';
      fbtn.className = 'skin-mod-chip' + (curForm === fid ? ' is-on' : '');
      fbtn.textContent = fm.name;
      fbtn.title = fm.desc;
      fbtn.onclick = (e) => {
        e.stopPropagation();
        setActiveForm(fid);
        renderPopoverContent();
      };
      formBar.appendChild(fbtn);
    }

    pop.replaceChildren(head, grid, formBar, modBar);
  };

  renderPopoverContent();
  document.body.appendChild(pop);
  activeSkinPopover = pop;

  if (anchorEl && typeof anchorEl.getBoundingClientRect === 'function') {
    const r = anchorEl.getBoundingClientRect();
    const popRect = pop.getBoundingClientRect();
    let left = r.left;
    let top = r.bottom + 8;
    // 若触发器在底部（如侧边栏底栏），向上弹出
    if (r.top > window.innerHeight * 0.62) {
      top = Math.max(12, r.top - popRect.height - 10);
    }
    if (left + popRect.width > window.innerWidth - 12) {
      left = window.innerWidth - popRect.width - 12;
    }
    if (left < 12) left = 12;
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  } else {
    pop.style.right = '18px';
    pop.style.top = '58px';
  }
}

const NIJIKA_REACTIONS = {
  morning: [
    { text: '早安呀！今天窗外的阳光超好，有什么零碎杂事尽管丢给我整理～ ♪', action: 'organize', actionLabel: '✦ 替我理顺桌面' },
    { text: '新的一天开始啦！先喝口水，我们挑最关键的一件事稳步推进就好！', action: 'ask', prompt: '助手，帮我看看今天最值得优先推进的一件事是什么？', actionLabel: '💡 帮我挑重点' },
    { text: '新的一天开始啦，需要记账或者整理邮件随时告诉我。', action: null },
  ],
  afternoon: [
    { text: '泡好洋甘菊茶啦 ☕ 下午要是觉得累了，先把脑子里的碎片记下来吧！', action: 'ask', prompt: '帮我把这几天的碎片待办梳理一下，哪些可以归档？', actionLabel: '🍵 梳理碎片' },
    { text: '午后阳光暖洋洋的～ 主线进度我已经帮你盯着啦，安心按你的节奏来！', action: null },
    { text: '要来一段轻快的下午茶节拍吗？点我可以随时换个心情哦 ♪', action: null },
  ],
  night: [
    { text: '今天也辛苦啦 🌙 睡前不用想太多，把明天要记的事交给我保管就好～', action: 'ask', prompt: '帮我做个简短温柔的晚间小结，看看今天完成了什么、明天注意什么。', actionLabel: '🌙 晚间小结' },
    { text: '夜深了，我把台灯调暗了一点，看着是不是没那么累眼啦？✨', action: null },
    { text: '夜色安静下来了，有什么心事或者想法都可以记下来聊聊。', action: 'mentor', actionLabel: '🌟 陪我理清思绪' },
  ],
  drum: [
    { text: '节拍校准完毕，今天的生活节奏也稳步推进。', action: 'organize', actionLabel: '✦ 一键整理全站' },
    { text: '不管是账单、邮件还是主线目标，都可以交给箱庭助手协助整理。', action: null },
  ],
  ask: [
    { text: '哪怕只有两三个字也没关系，点一下旁边的胶囊或者直接告诉我，剩下的归档交给我！', action: null },
    { text: '我不清楚的地方问清楚再记，才不会在你的手账里乱猜呀～ ✦', action: null },
  ],
  thumb: [
    { text: '嘿嘿，这些都是我顺手帮你归档好的记录！如果有不对的随时点「撤销」就行～ 👍', action: null },
    { text: '能替你省下整理表格的时间，就是我最开心的事啦！★', action: null },
  ],
};

let canvas = null;
let ctx = null;
let rafId = 0;
let width = 0;
let height = 0;
let dpr = 1;
let particles = [];
let bursts = [];
let ripples = [];
let pointer = { x: 0.5, y: 0.35, vx: 0, vy: 0, rawX: -999, rawY: -999, active: false };
let smoothPointer = { x: 0.5, y: 0.35 };
let currentMood = 'morning'; // 'morning' | 'afternoon' | 'night'
let manualMoodOverride = null;
let reducedMotion = false;
let activeCard = null;
let cardRect = null;

const reducedMotionMql = typeof window !== 'undefined' && window.matchMedia
  ? window.matchMedia('(prefers-reduced-motion: reduce)')
  : null;

export function getActiveMoodPeriod() {
  if (manualMoodOverride) return manualMoodOverride;
  // 按钟点算（2026-11-09 修：以前深色模式一律算「夜晚」，上午 10 点也问「晚上好」）；深浅色只管配色，不管时段
  const hr = new Date().getHours();
  if (hr >= 18 || hr < 5) return 'night';
  if (hr >= 12) return 'afternoon';
  return 'morning';
}

export function setManualMood(period) {
  manualMoodOverride = period;
  currentMood = getActiveMoodPeriod();
  document.documentElement.dataset.mood = currentMood;
  const metaScheme = document.querySelector('meta[name="color-scheme"]');
  const themeLbl = document.getElementById('theme-label');
  if (period === 'night') {
    document.documentElement.dataset.theme = 'dark';
    if (metaScheme) metaScheme.content = 'dark';
    if (themeLbl) themeLbl.textContent = '深色';
    try { localStorage.setItem('hk-theme', 'dark'); } catch { /* ignore */ }
  } else if (period === 'morning' || period === 'afternoon') {
    document.documentElement.dataset.theme = 'light';
    if (metaScheme) metaScheme.content = 'light';
    if (themeLbl) themeLbl.textContent = '浅色';
    try { localStorage.setItem('hk-theme', 'light'); } catch { /* ignore */ }
  }
  window.dispatchEvent(new CustomEvent('hk-mood-change', { detail: { mood: currentMood } }));
  window.dispatchEvent(new Event('hk-theme-change'));
  if (width && height && resolveSkinCapabilities().canvas) {
    spawnCanvasParticles(width * 0.72, height * 0.18, 14);
  }
}

// ============================================================================
// 1. aldegad/sprite-gen 精灵图集加载器（严格读取 manifest.json.frame_layout）
// ============================================================================
let atlasCachePromise = null;

export function loadNijikaAtlas() {
  return Promise.reject(new Error('No custom sprite atlas configured'));
}

export function createSpriteActor({ initialState = 'idle', size = 54, className = '' } = {}) {
  const actorCanvas = document.createElement('canvas');
  actorCanvas.className = ('nijika-sprite-canvas ' + className).trim();
  const actorDpr = Math.min(window.devicePixelRatio || 1, 2);
  actorCanvas.width = Math.round(size * actorDpr);
  actorCanvas.height = Math.round(size * actorDpr);
  actorCanvas.style.width = `${size}px`;
  actorCanvas.style.height = `${size}px`;
  actorCanvas.setAttribute('aria-hidden', 'true');

  const actorCtx = actorCanvas.getContext('2d');
  let state = initialState;
  let facing = 1;
  let frameIdx = 0;
  let elapsedMs = 0;
  let lastTs = 0;
  let actorRafId = 0;
  let isOffscreen = false;
  let destroyed = false;
  let atlasData = null;
  let tempStateTimer = null;

  const drawFrame = () => {
    if (!atlasData || !actorCtx) return;
    const { manifest, img } = atlasData;
    const rowsLayout = manifest?.frame_layout?.rows || {};
    const frames = rowsLayout[state] || rowsLayout.idle || [];
    if (!frames.length) return;
    const rect = frames[frameIdx % frames.length];
    actorCtx.clearRect(0, 0, actorCanvas.width, actorCanvas.height);
    actorCtx.save();
    if (facing < 0) {
      actorCtx.translate(actorCanvas.width, 0);
      actorCtx.scale(-1, 1);
    }
    actorCtx.drawImage(
      img,
      rect.x,
      rect.y,
      rect.w,
      rect.h,
      0,
      0,
      actorCanvas.width,
      actorCanvas.height,
    );
    actorCtx.restore();
  };

  const shouldAnimate = () => {
    if (destroyed || isOffscreen || !actorCanvas.isConnected) return false;
    if (document.visibilityState === 'hidden') return false;
    if (reducedMotionMql?.matches) return false;
    if (!resolveSkinCapabilities().rimWalker && !actorCanvas.classList.contains('cheer-pop-canvas')) return false;
    return true;
  };

  const tickActor = (ts) => {
    actorRafId = 0;
    if (!shouldAnimate()) return;
    if (!lastTs) lastTs = ts;
    const dt = Math.min(ts - lastTs, 120);
    lastTs = ts;

    if (atlasData) {
      const animMeta = atlasData.manifest?.animation?.rows?.[state]
        || atlasData.manifest?.animation?.rows?.idle
        || { frames: 4, durations_ms: [140, 140, 140, 140] };
      const durations = animMeta.durations_ms || [140, 140, 140, 140];
      const curDuration = durations[frameIdx % durations.length] || 140;
      elapsedMs += dt;
      if (elapsedMs >= curDuration) {
        elapsedMs %= curDuration;
        frameIdx = (frameIdx + 1) % (animMeta.frames || durations.length || 4);
        drawFrame();
      }
    }
    actorRafId = requestAnimationFrame(tickActor);
  };

  const ensureLoop = () => {
    if (!actorRafId && shouldAnimate()) {
      lastTs = 0;
      actorRafId = requestAnimationFrame(tickActor);
    }
  };

  const stopLoop = () => {
    if (actorRafId) {
      cancelAnimationFrame(actorRafId);
      actorRafId = 0;
    }
  };

  actorCanvas.addEventListener('contentvisibilityautostatechange', (e) => {
    isOffscreen = Boolean(e.skipped);
    if (isOffscreen) stopLoop();
    else {
      drawFrame();
      ensureLoop();
    }
  });

  let io = null;
  if (typeof IntersectionObserver !== 'undefined') {
    io = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        isOffscreen = !entry.isIntersecting;
        if (isOffscreen) stopLoop();
        else {
          drawFrame();
          ensureLoop();
        }
      }
    }, { threshold: 0.01 });
    io.observe(actorCanvas);
  }

  const onVisChange = () => {
    if (document.visibilityState === 'hidden') stopLoop();
    else ensureLoop();
  };
  const onSkinChange = () => {
    if (shouldAnimate()) {
      drawFrame();
      ensureLoop();
    } else {
      stopLoop();
    }
  };
  document.addEventListener('visibilitychange', onVisChange);
  window.addEventListener('hk-skin-change', onSkinChange);

  loadNijikaAtlas().then((data) => {
    if (destroyed) return;
    atlasData = data;
    drawFrame();
    ensureLoop();
  }).catch(() => {});

  return {
    el: actorCanvas,
    getState: () => state,
    setState(nextState, { durationMs = 0, returnState = 'idle' } = {}) {
      if (tempStateTimer) {
        clearTimeout(tempStateTimer);
        tempStateTimer = null;
      }
      if (state !== nextState) {
        state = nextState;
        frameIdx = 0;
        elapsedMs = 0;
        drawFrame();
      }
      ensureLoop();
      if (durationMs > 0) {
        tempStateTimer = setTimeout(() => {
          tempStateTimer = null;
          state = returnState;
          frameIdx = 0;
          elapsedMs = 0;
          drawFrame();
        }, durationMs);
      }
    },
    setFacing(dir) {
      const next = dir < 0 ? -1 : 1;
      if (facing !== next) {
        facing = next;
        drawFrame();
      }
    },
    destroy() {
      destroyed = true;
      stopLoop();
      if (tempStateTimer) clearTimeout(tempStateTimer);
      if (io) io.disconnect();
      document.removeEventListener('visibilitychange', onVisChange);
      window.removeEventListener('hk-skin-change', onSkinChange);
    },
  };
}

// ============================================================================
// 2. 输入框沿巡游与互动小助手（Composer Rim Chibi Walker）
// ============================================================================
const CHEER_LINES = [
  '交给我吧 ♪',
  '随时待命 🥁',
  '今日份元气 ▲',
  '记在手账上啦 ♪',
  '随时跟我说哦 ☀️',
];

export function mountComposerRimWalker(pillEl, inputEl, wrapEl) {
  if (!pillEl || pillEl.querySelector('.nijika-rim-walker')) return null;

  const stage = document.createElement('div');
  stage.className = 'nijika-rim-walker';
  stage.title = '点我打气 · 助手小精灵（sprite-gen 4 态实时动画）';
  stage.setAttribute('role', 'button');
  stage.setAttribute('tabindex', '0');
  stage.setAttribute('aria-label', '互动小助手精灵');

  const bubble = document.createElement('span');
  bubble.className = 'nijika-walker-bubble';
  bubble.hidden = true;

  const actor = createSpriteActor({ initialState: 'idle', size: 52, className: 'rim-walker-canvas' });
  stage.append(bubble, actor.el);
  pillEl.append(stage);

  const getBounds = () => {
    const w = pillEl.clientWidth || 520;
    const isNarrow = w < 520;
    if (isNarrow) {
      const minX = 148;
      const maxX = Math.max(162, w - 168);
      return { minX, maxX };
    }
    const minX = 360;
    const maxX = Math.max(410, w - 210);
    return { minX, maxX };
  };

  const initBounds = getBounds();
  let posX = Math.round(initBounds.minX + (initBounds.maxX - initBounds.minX) * 0.62);
  let targetX = posX;
  let walkRaf = 0;
  let patrolTimer = 0;
  let walkerBubbleTimer = 0;
  let cheerLineIdx = 0;

  const showBubble = (text, ms = 1800) => {
    if (!resolveSkinCapabilities().rimWalker) return;
    if (walkerBubbleTimer) clearTimeout(walkerBubbleTimer);
    bubble.textContent = text;
    bubble.hidden = false;
    walkerBubbleTimer = setTimeout(() => {
      bubble.hidden = true;
    }, ms);
  };

  const applyPos = () => {
    stage.style.transform = `translate3d(${posX.toFixed(1)}px, 0, 0)`;
  };

  let initializedLayout = false;
  const syncBoundsOnLayout = () => {
    if (!pillEl.clientWidth) return;
    const b = getBounds();
    if (!initializedLayout || posX < b.minX || posX > b.maxX) {
      initializedLayout = true;
      posX = Math.round(b.minX + (b.maxX - b.minX) * 0.62);
      targetX = posX;
      applyPos();
    }
  };
  applyPos();
  if (typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(() => syncBoundsOnLayout());
    ro.observe(pillEl);
  } else {
    setTimeout(syncBoundsOnLayout, 60);
  }

  const stepWalk = () => {
    walkRaf = 0;
    if (!stage.isConnected || !resolveSkinCapabilities().rimWalker) return;
    if (wrapEl?.dataset?.running === 'true') {
      actor.setState('drum');
      return;
    }
    const dx = targetX - posX;
    if (Math.abs(dx) <= 1.8) {
      posX = targetX;
      applyPos();
      if (actor.getState() === 'walk') actor.setState('idle');
      return;
    }
    actor.setFacing(dx >= 0 ? 1 : -1);
    if (actor.getState() !== 'cheer' && actor.getState() !== 'drum') {
      actor.setState('walk');
    }
    const speed = 1.65;
    posX += Math.sign(dx) * Math.min(Math.abs(dx), speed);
    applyPos();
    walkRaf = requestAnimationFrame(stepWalk);
  };

  const walkTo = (x) => {
    if (!resolveSkinCapabilities().rimWalker) return;
    const { minX, maxX } = getBounds();
    targetX = Math.max(minX, Math.min(maxX, x));
    if (!walkRaf && !reducedMotionMql?.matches) {
      walkRaf = requestAnimationFrame(stepWalk);
    } else if (reducedMotionMql?.matches) {
      posX = targetX;
      applyPos();
    }
  };

  const schedulePatrol = () => {
    patrolTimer = window.setTimeout(() => {
      if (!stage.isConnected) return;
      if (resolveSkinCapabilities().rimWalker && document.visibilityState === 'visible' && wrapEl?.dataset?.running !== 'true' && document.activeElement !== inputEl) {
        const { minX, maxX } = getBounds();
        if (maxX - minX > 28) {
          const nextSpot = minX + Math.random() * (maxX - minX);
          if (Math.abs(nextSpot - posX) > 20) walkTo(nextSpot);
        }
      }
      schedulePatrol();
    }, 5200 + Math.random() * 2800);
  };
  schedulePatrol();

  pillEl.addEventListener('pointermove', (e) => {
    if (!resolveSkinCapabilities().rimWalker || wrapEl?.dataset?.running === 'true') return;
    const rect = pillEl.getBoundingClientRect();
    const relY = e.clientY - rect.top;
    if (relY > 56) return;
    const relX = e.clientX - rect.left - 26;
    const { minX, maxX } = getBounds();
    if (relX >= minX - 10 && relX <= maxX + 10 && Math.abs(relX - targetX) > 18) {
      walkTo(relX);
    }
  }, { passive: true });

  let typingTimer = 0;
  if (inputEl) {
    inputEl.addEventListener('input', () => {
      if (!resolveSkinCapabilities().rimWalker || wrapEl?.dataset?.running === 'true') return;
      actor.setState('drum');
      if (typingTimer) clearTimeout(typingTimer);
      typingTimer = window.setTimeout(() => {
        if (wrapEl?.dataset?.running !== 'true') actor.setState('idle');
      }, 1300);
    });
  }

  const triggerCheer = (customLine = '') => {
    if (!resolveSkinCapabilities().rimWalker) return;
    const line = customLine || CHEER_LINES[cheerLineIdx++ % CHEER_LINES.length];
    actor.setState('cheer', { durationMs: 1600, returnState: wrapEl?.dataset?.running === 'true' ? 'drum' : 'idle' });
    showBubble(line, 1900);
    spawnMusicalNotes(stage, ['♪', '✦', '♫']);
    const r = stage.getBoundingClientRect();
    spawnCanvasParticles(r.left + r.width * 0.5, r.top + r.height * 0.4, 9);
  };

  stage.addEventListener('click', (e) => {
    e.stopPropagation();
    triggerCheer();
  });
  stage.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      triggerCheer();
    }
  });

  if (wrapEl && typeof MutationObserver !== 'undefined') {
    const mo = new MutationObserver(() => {
      if (!resolveSkinCapabilities().rimWalker) return;
      const running = wrapEl.dataset.running === 'true';
      if (running) {
        actor.setState('drum');
        showBubble('鼓点全开整理中 🥁', 2400);
      } else {
        actor.setState('cheer', { durationMs: 1500, returnState: 'idle' });
        showBubble('整理好啦 ✨', 1800);
      }
    });
    mo.observe(wrapEl, { attributes: true, attributeFilter: ['data-running'] });
  }

  return { actor, stage, triggerCheer, walkTo };
}

export function spawnMusicalNotes(anchorEl, symbols = ['♪', '✦', '♫']) {
  if (!anchorEl || reducedMotionMql?.matches) return;
  const rect = anchorEl.getBoundingClientRect();
  if (!rect.width && !rect.height) return;
  const cx = rect.left + rect.width * 0.5;
  const cy = rect.top + rect.height * 0.28;

  symbols.forEach((sym, i) => {
    const note = document.createElement('span');
    note.className = 'nijika-floating-note';
    note.textContent = sym;
    const dx = (i - 1) * 22 + (Math.random() * 10 - 5);
    const dy = -26 - i * 8;
    note.style.left = `${cx}px`;
    note.style.top = `${cy}px`;
    note.style.setProperty('--note-dx', `${dx.toFixed(1)}px`);
    note.style.setProperty('--note-dy', `${dy.toFixed(1)}px`);
    document.body.append(note);
    window.setTimeout(() => note.remove(), 950);
  });
}

// ============================================================================
// 3. STARRY 2.5D 动态光影画布（按活跃皮肤切换光谱与粒子形态）
// ============================================================================
function createParticle(randomY = true) {
  const z = 0.25 + Math.random() * 0.75;
  const kinds = ['mote', 'mote', 'star', 'note', 'bokeh'];
  const kind = kinds[Math.floor(Math.random() * kinds.length)];
  return {
    x: Math.random() * (width || window.innerWidth),
    y: randomY ? Math.random() * (height || window.innerHeight) : (height || window.innerHeight) + 20,
    z,
    vx: (Math.random() - 0.5) * 0.28 * z,
    vy: -(0.12 + Math.random() * 0.32) * z,
    size: (kind === 'bokeh' ? 14 + Math.random() * 22 : 3.5 + Math.random() * 4.5) * z,
    alpha: (kind === 'bokeh' ? 0.08 + Math.random() * 0.08 : 0.25 + Math.random() * 0.45),
    phase: Math.random() * Math.PI * 2,
    spin: (Math.random() - 0.5) * 0.015,
    angle: Math.random() * Math.PI * 2,
    kind,
  };
}

function spawnCanvasParticles(x, y, count = 10) {
  if (!width || !height || reducedMotion || !resolveSkinCapabilities().canvas) return;
  ripples.push({
    x,
    y,
    r: 6,
    maxR: 92 + Math.random() * 36,
    alpha: 0.55,
  });
  const skinId = getActiveSkin();
  const shapes = skinId === 'washi' ? ['mote', 'star', 'mote'] : ['star', 'note', 'mote'];
  for (let i = 0; i < count; i += 1) {
    const ang = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.4;
    const spd = 1.6 + Math.random() * 3.4;
    bursts.push({
      x,
      y,
      vx: Math.cos(ang) * spd,
      vy: Math.sin(ang) * spd - 1.2,
      size: 5 + Math.random() * 5,
      alpha: 0.95,
      angle: Math.random() * Math.PI * 2,
      spin: (Math.random() - 0.5) * 0.08,
      kind: shapes[i % shapes.length],
    });
  }
}

export function spawnBurst(xOrEl, y, countOrLabel = 10) {
  if (reducedMotion || reducedMotionMql?.matches) return;
  const cap = resolveSkinCapabilities();
  let px = window.innerWidth * 0.5;
  let py = window.innerHeight * 0.4;
  const isDomTrigger = Boolean(xOrEl && typeof xOrEl.getBoundingClientRect === 'function');

  if (isDomTrigger) {
    const r = xOrEl.getBoundingClientRect();
    px = r.left + r.width * 0.5;
    py = r.top;
  } else if (typeof xOrEl === 'number' && typeof y === 'number') {
    px = xOrEl;
    py = y;
  }

  const particleCount = typeof countOrLabel === 'number' ? countOrLabel : 12;
  if (cap.canvas) {
    spawnCanvasParticles(px, py, particleCount);
  }

  if (cap.rimWalker && (isDomTrigger || typeof countOrLabel === 'string')) {
    const pop = document.createElement('div');
    pop.className = 'nijika-cheer-pop';
    pop.style.left = `${Math.max(56, Math.min(window.innerWidth - 96, px))}px`;
    pop.style.top = `${Math.max(56, py)}px`;

    const actor = createSpriteActor({ initialState: 'cheer', size: 58, className: 'cheer-pop-canvas' });
    const tag = document.createElement('span');
    tag.className = 'nijika-cheer-pop-tag';
    tag.textContent = typeof countOrLabel === 'string' && !countOrLabel.startsWith('#')
      ? countOrLabel
      : '✓ 收到啦 ♪';

    pop.append(actor.el, tag);
    document.body.append(pop);

    window.setTimeout(() => {
      actor.destroy();
      pop.remove();
    }, 1150);
  }
}

function drawFourStar(c, x, y, r, rot) {
  c.save();
  c.translate(x, y);
  c.rotate(rot);
  c.beginPath();
  for (let i = 0; i < 4; i += 1) {
    const a = (i * Math.PI) / 2;
    const ox = Math.cos(a) * r;
    const oy = Math.sin(a) * r;
    const ia = a + Math.PI / 4;
    const ix = Math.cos(ia) * (r * 0.32);
    const iy = Math.sin(ia) * (r * 0.32);
    if (i === 0) c.moveTo(ox, oy);
    else c.lineTo(ox, oy);
    c.lineTo(ix, iy);
  }
  c.closePath();
  c.fill();
  c.restore();
}

function drawMusicNote(c, x, y, r, rot) {
  c.save();
  c.translate(x, y);
  c.rotate(rot * 0.35);
  c.beginPath();
  c.ellipse(-r * 0.25, r * 0.35, r * 0.46, r * 0.34, -0.35, 0, Math.PI * 2);
  c.fill();
  c.lineWidth = Math.max(1.3, r * 0.22);
  c.strokeStyle = c.fillStyle;
  c.beginPath();
  c.moveTo(r * 0.14, r * 0.3);
  c.lineTo(r * 0.14, -r * 0.75);
  c.quadraticCurveTo(r * 0.72, -r * 0.55, r * 0.58, -r * 0.12);
  c.stroke();
  c.restore();
}

function drawVolumetricBeams(c, t, mood, skinId) {
  c.save();
  if (skinId === 'starry') {
    // 示例乐队 四色舞台主题光影
    const g1 = c.createRadialGradient(width * 0.8, height * 0.12, 10, width * 0.8, height * 0.12, Math.max(width, height) * 0.55);
    g1.addColorStop(0, 'rgba(245, 184, 46, 0.12)');
    g1.addColorStop(0.4, 'rgba(59, 130, 246, 0.06)');
    g1.addColorStop(0.75, 'rgba(236, 72, 153, 0.04)');
    g1.addColorStop(1, 'rgba(0, 0, 0, 0)');
    c.fillStyle = g1;
    c.fillRect(0, 0, width, height);
    c.restore();
    return;
  }

  if (mood === 'night') {
    const g1 = c.createRadialGradient(width * 0.82, height * 0.14, 10, width * 0.82, height * 0.14, Math.max(width, height) * 0.55);
    g1.addColorStop(0, 'rgba(245, 176, 65, 0.11)');
    g1.addColorStop(0.45, 'rgba(186, 110, 32, 0.04)');
    g1.addColorStop(1, 'rgba(0, 0, 0, 0)');
    c.fillStyle = g1;
    c.fillRect(0, 0, width, height);
    c.restore();
    return;
  }

  const baseColor = skinId === 'washi'
    ? [208, 156, 68]
    : mood === 'afternoon' ? [244, 162, 58] : [252, 202, 76];
  const beamCount = skinId === 'washi' ? 2 : 3;
  for (let i = 0; i < beamCount; i += 1) {
    const sway = Math.sin(t * 0.0005 + i * 1.4) * 28;
    const originX = width * (0.62 + i * 0.14) + sway;
    const originY = -60;
    const angle = 0.62 + Math.sin(t * 0.00035 + i) * 0.03;
    const beamLen = Math.hypot(width, height) * 0.95;
    const beamW = 90 + i * 35;

    c.save();
    c.translate(originX, originY);
    c.rotate(angle);
    const grad = c.createLinearGradient(0, 0, beamLen, 0);
    const alphaPeak = (skinId === 'washi' ? 0.055 : mood === 'afternoon' ? 0.075 : 0.09) - i * 0.015;
    grad.addColorStop(0, `rgba(${baseColor[0]}, ${baseColor[1]}, ${baseColor[2]}, ${alphaPeak})`);
    grad.addColorStop(0.55, `rgba(${baseColor[0]}, ${baseColor[1]}, ${baseColor[2]}, ${alphaPeak * 0.45})`);
    grad.addColorStop(1, `rgba(${baseColor[0]}, ${baseColor[1]}, ${baseColor[2]}, 0)`);
    c.fillStyle = grad;
    c.beginPath();
    c.moveTo(0, -beamW * 0.35);
    c.lineTo(beamLen, -beamW * 1.15);
    c.lineTo(beamLen, beamW * 1.15);
    c.lineTo(0, beamW * 0.35);
    c.closePath();
    c.fill();
    c.restore();
  }
  c.restore();
}

function tick(t) {
  const cap = resolveSkinCapabilities();
  if (document.hidden || !cap.canvas) {
    rafId = 0;
    if (!cap.canvas && ctx && width && height) {
      ctx.clearRect(0, 0, width, height);
    }
    return;
  }
  smoothPointer.x += (pointer.x - smoothPointer.x) * 0.08;
  smoothPointer.y += (pointer.y - smoothPointer.y) * 0.08;
  pointer.vx *= 0.9;
  pointer.vy *= 0.9;

  const px = ((smoothPointer.x - 0.5) * 2).toFixed(3);
  const py = ((smoothPointer.y - 0.5) * 2).toFixed(3);
  if (document.documentElement.style.getPropertyValue('--mx') !== px) document.documentElement.style.setProperty('--mx', px);
  if (document.documentElement.style.getPropertyValue('--my') !== py) document.documentElement.style.setProperty('--my', py);

  if (ctx && width && height) {
    ctx.clearRect(0, 0, width, height);
    const mood = currentMood;
    const skinId = getActiveSkin();
    drawVolumetricBeams(ctx, t, mood, skinId);

    const palette = skinId === 'starry'
      ? { star: 'rgba(245, 184, 46, ', note: 'rgba(96, 165, 250, ', mote: 'rgba(244, 114, 182, ' }
      : skinId === 'washi'
        ? { star: 'rgba(196, 142, 54, ', note: 'rgba(158, 59, 43, ', mote: 'rgba(208, 162, 76, ' }
        : mood === 'night'
          ? { star: 'rgba(250, 204, 85, ', note: 'rgba(242, 166, 73, ', mote: 'rgba(255, 224, 150, ' }
          : mood === 'afternoon'
            ? { star: 'rgba(217, 119, 36, ', note: 'rgba(196, 102, 39, ', mote: 'rgba(235, 156, 52, ' }
            : { star: 'rgba(230, 148, 28, ', note: 'rgba(104, 159, 113, ', mote: 'rgba(242, 178, 56, ' };

    if (mood === 'night' || skinId === 'starry' || pointer.active) {
      ctx.save();
      ctx.lineWidth = 0.75;
      for (let i = 0; i < particles.length; i += 1) {
        const a = particles[i];
        if (a.kind === 'bokeh') continue;
        if (pointer.active) {
          const dxm = a.x - pointer.rawX;
          const dym = a.y - pointer.rawY;
          const dm = Math.hypot(dxm, dym);
          if (dm < 135) {
            const lineAlpha = (1 - dm / 135) * (mood === 'night' || skinId === 'starry' ? 0.24 : 0.14);
            ctx.strokeStyle = `${palette.star}${lineAlpha})`;
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(pointer.rawX, pointer.rawY);
            ctx.stroke();
          }
        }
        if (mood === 'night' || skinId === 'starry') {
          for (let j = i + 1; j < particles.length; j += 1) {
            const b = particles[j];
            if (b.kind === 'bokeh') continue;
            const d = Math.hypot(a.x - b.x, a.y - b.y);
            if (d < 110) {
              ctx.strokeStyle = `rgba(250, 204, 85, ${(1 - d / 110) * 0.12})`;
              ctx.beginPath();
              ctx.moveTo(a.x, a.y);
              ctx.lineTo(b.x, b.y);
              ctx.stroke();
            }
          }
        }
      }
      ctx.restore();
    }

    for (let i = 0; i < particles.length; i += 1) {
      const p = particles[i];
      if (!reducedMotion) {
        p.x += p.vx + Math.sin(t * 0.001 + p.phase) * 0.18 * p.z;
        p.y += p.vy;
        p.angle += p.spin;

        if (pointer.active) {
          const dx = p.x - pointer.rawX;
          const dy = p.y - pointer.rawY;
          const dist = Math.hypot(dx, dy);
          if (dist < 140 && dist > 1) {
            const force = ((140 - dist) / 140) * 0.45 * p.z;
            p.x += (dx / dist) * force + pointer.vx * 0.06 * p.z;
            p.y += (dy / dist) * force + pointer.vy * 0.06 * p.z;
          }
        }

        if (p.y < -30) {
          p.y = height + 25;
          p.x = Math.random() * width;
        }
        if (p.x < -30) p.x = width + 25;
        if (p.x > width + 30) p.x = -25;
      }

      const twinkle = 0.65 + 0.35 * Math.sin(t * 0.0022 + p.phase);
      const a = (p.alpha * twinkle).toFixed(3);
      if (p.kind === 'star') {
        ctx.fillStyle = `${palette.star}${a})`;
        drawFourStar(ctx, p.x, p.y, p.size, p.angle);
      } else if (p.kind === 'note' && skinId !== 'washi') {
        ctx.fillStyle = `${palette.note}${a})`;
        drawMusicNote(ctx, p.x, p.y, p.size * 1.05, p.angle);
      } else if (p.kind === 'bokeh') {
        const bg = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, p.size);
        bg.addColorStop(0, `${palette.mote}${a})`);
        bg.addColorStop(1, `${palette.mote}0)`);
        ctx.fillStyle = bg;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.size, 0, Math.PI * 2);
        ctx.fill();
      } else {
        ctx.fillStyle = `${palette.mote}${a})`;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.size * 0.55, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    for (let i = ripples.length - 1; i >= 0; i -= 1) {
      const rp = ripples[i];
      rp.r += (rp.maxR - rp.r) * 0.11;
      rp.alpha *= 0.91;
      if (rp.alpha < 0.02) {
        ripples.splice(i, 1);
        continue;
      }
      ctx.save();
      ctx.strokeStyle = `${palette.star}${rp.alpha.toFixed(3)})`;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.arc(rp.x, rp.y, rp.r, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }

    for (let i = bursts.length - 1; i >= 0; i -= 1) {
      const b = bursts[i];
      b.x += b.vx;
      b.y += b.vy;
      b.vy += 0.07;
      b.vx *= 0.97;
      b.angle += b.spin;
      b.alpha *= 0.94;
      if (b.alpha < 0.04) {
        bursts.splice(i, 1);
        continue;
      }
      const ba = b.alpha.toFixed(3);
      if (b.kind === 'note' && skinId !== 'washi') {
        ctx.fillStyle = `${palette.note}${ba})`;
        drawMusicNote(ctx, b.x, b.y, b.size, b.angle);
      } else {
        ctx.fillStyle = `${palette.star}${ba})`;
        drawFourStar(ctx, b.x, b.y, b.size, b.angle);
      }
    }
  }

  if (!reducedMotion) {
    rafId = requestAnimationFrame(tick);
  }
}

function resizeCanvas() {
  if (!canvas) return;
  width = window.innerWidth;
  height = window.innerHeight;
  dpr = Math.min(window.devicePixelRatio || 1, 1.5);
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  ctx = canvas.getContext('2d');
  if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const targetCount = width < 640 ? 18 : 32;
  while (particles.length < targetCount) particles.push(createParticle(true));
  if (particles.length > targetCount) particles.length = targetCount;
}

// ============================================================================
// 4. 戳一戳助手（点击任意助手立绘触发弹跳 + 音符星芒爆发 + 视觉小说名牌气泡）
// ============================================================================
let pokeIdx = 0;
function handleSpriteInteraction(spriteEl, e) {
  if (!resolveSkinCapabilities().companion) return;
  e.stopPropagation();
  const rect = spriteEl.getBoundingClientRect();
  const cx = rect.left + rect.width * 0.5;
  const cy = rect.top + rect.height * 0.38;
  spawnCanvasParticles(cx, cy, 12);
  spawnMusicalNotes(spriteEl, ['♪', '✦', '♫']);

  spriteEl.classList.remove('is-poked');
  void spriteEl.offsetWidth;
  spriteEl.classList.add('is-poked');

  let poolKey = currentMood;
  if (spriteEl.closest('.sidebar-mascot')) poolKey = 'drum';
  else if (spriteEl.closest('.nijika-ask-bento')) poolKey = 'ask';
  else if (spriteEl.closest('.nijika-organized-bento')) poolKey = 'thumb';

  const pool = NIJIKA_REACTIONS[poolKey] || NIJIKA_REACTIONS.morning;
  const item = pool[pokeIdx % pool.length];
  pokeIdx += 1;

  showPokeBubble(spriteEl, rect, item);
}

let activeBubble = null;
let bubbleTimer = 0;
function showPokeBubble(spriteEl, rect, item) {
  clearTimeout(bubbleTimer);
  if (activeBubble) activeBubble.remove();

  const pop = document.createElement('div');
  pop.className = 'nijika-poke-bubble';

  const nameplate = document.createElement('div');
  nameplate.className = 'speech-nameplate';
  const dorito = document.createElement('span');
  dorito.className = 'dorito-mark';
  dorito.textContent = '▲';
  const nameTxt = document.createElement('span');
  nameTxt.textContent = getSkinConfig().nameplate || '箱庭助手 · STARRY';
  const ribbonDot = document.createElement('span');
  ribbonDot.className = 'ribbon-dot';
  nameplate.append(dorito, nameTxt, ribbonDot);
  pop.appendChild(nameplate);

  const textSpan = document.createElement('span');
  textSpan.className = 'poke-bubble-text';
  textSpan.textContent = item.text;
  pop.appendChild(textSpan);

  if (item.action) {
    const actBtn = document.createElement('button');
    actBtn.type = 'button';
    actBtn.className = 'poke-bubble-act';
    actBtn.textContent = item.actionLabel || '立即试试 →';
    actBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      pop.remove();
      const askZone = document.querySelector('.nijika-peek-zone');
      if (askZone) {
        if (item.action === 'organize' && typeof askZone.runOrganize === 'function') {
          askZone.runOrganize();
        } else if (typeof askZone.runPrompt === 'function') {
          askZone.runPrompt(item.prompt || '帮我梳理一下眼前的思绪和重点。', item.action === 'mentor' ? 'mentor' : 'ask', 'deep');
        }
      }
    });
    pop.appendChild(actBtn);
  }

  document.body.appendChild(pop);
  activeBubble = pop;

  const popRect = pop.getBoundingClientRect();
  let left = rect.left + rect.width * 0.5 - popRect.width * 0.5;
  let top = rect.top - popRect.height - 10;
  if (left < 12) left = 12;
  if (left + popRect.width > window.innerWidth - 12) {
    left = window.innerWidth - popRect.width - 12;
  }
  if (top < 12) {
    top = rect.bottom + 8;
  }
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;

  bubbleTimer = window.setTimeout(() => {
    if (activeBubble === pop) {
      pop.classList.add('is-leaving');
      setTimeout(() => pop.remove(), 240);
      activeBubble = null;
    }
  }, 4600);
}

export function mountChibiCompanionDock() {
  if (document.getElementById('nijika-chibi-dock')) return;
  let curIdx = 0;
  try { curIdx = Number(localStorage.getItem('hk-chibi-idx') || 0) % CHIBI_ROSTER.length; } catch { /* ignore */ }

  const dock = document.createElement('aside');
  dock.id = 'nijika-chibi-dock';
  dock.className = 'nijika-chibi-dock companion-only';
  dock.setAttribute('aria-label', '助手 Q 版小人与网页形态小剧场');

  const bubbleEl = document.createElement('div');
  bubbleEl.className = 'chibi-dock-bubble';

  const stageBtn = document.createElement('button');
  stageBtn.type = 'button';
  stageBtn.className = 'chibi-dock-stage';
  stageBtn.title = '点击戳一戳 Q 版助手，或切换穿搭小人与手账贴纸 ♪';

  const stickerImg = document.createElement('img');
  stickerImg.className = 'chibi-dock-sticker';
  stickerImg.alt = '';
  stickerImg.width = 58;
  stickerImg.height = 46;

  const chibiImg = document.createElement('img');
  chibiImg.className = 'chibi-dock-actor';
  chibiImg.alt = '';
  chibiImg.width = 96;
  chibiImg.height = 128;

  stageBtn.append(stickerImg, chibiImg);

  const controls = document.createElement('div');
  controls.className = 'chibi-dock-controls';

  const nextChibiBtn = document.createElement('button');
  nextChibiBtn.type = 'button';
  nextChibiBtn.className = 'chibi-dock-pill';

  const nextFormBtn = document.createElement('button');
  nextFormBtn.type = 'button';
  nextFormBtn.className = 'chibi-dock-pill form-pill';

  const enterStageBtn = document.createElement('button');
  enterStageBtn.type = 'button';
  enterStageBtn.className = 'chibi-dock-pill stage-enter-pill';
  enterStageBtn.textContent = '🎮 游戏舞台';
  enterStageBtn.title = '一键进入 v2 游戏主舞台（手账舞台 / 3D 终端 / 偶像企划 / macOS 桌面）';

  controls.append(enterStageBtn, nextChibiBtn, nextFormBtn);
  dock.append(bubbleEl, stageBtn, controls);
  document.body.appendChild(dock);

  enterStageBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    setActiveForm('os');
    location.hash = '#/os';
  });

  let hideBubbleTimer = 0;
  const syncDock = (showSpeech = false) => {
    if (!CHIBI_ROSTER.length) return;
    const item = CHIBI_ROSTER[curIdx % CHIBI_ROSTER.length];
    const fm = FORM_MODES[getActiveForm()] || FORM_MODES.room;
    chibiImg.src = `/static/icon.svg`;
    stickerImg.src = `/static/icon.svg`;
    nextChibiBtn.textContent = `🎲 小人 ${curIdx + 1}/${CHIBI_ROSTER.length}`;
    nextChibiBtn.title = `当前：${item.name}（点击切换下一款 Q 版助手与贴纸）`;
    nextFormBtn.textContent = fm.name;
    nextFormBtn.title = `当前网页形态：${fm.name}（点击切换 箱庭漫游 / 画报跨页 / 手账拼贴桌 / 经典侧栏）`;
    bubbleEl.innerHTML = `<span class="chibi-bubble-tag">${item.name}</span><span class="chibi-bubble-line">${item.line}</span>`;
    if (showSpeech) {
      bubbleEl.classList.add('is-visible');
      clearTimeout(hideBubbleTimer);
      hideBubbleTimer = window.setTimeout(() => bubbleEl.classList.remove('is-visible'), 4200);
    }
  };

  const runDockScopedTransition = (fn) => {
    if ('startViewTransition' in Element.prototype && !reducedMotionMql?.matches) {
      try {
        const vt = stageBtn.startViewTransition(fn);
        vt.ready.catch(() => {});
        return;
      } catch { /* fallback */ }
    }
    fn();
  };

  nextChibiBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    curIdx = (curIdx + 1) % CHIBI_ROSTER.length;
    try { localStorage.setItem('hk-chibi-idx', String(curIdx)); } catch { /* ignore */ }
    runDockScopedTransition(() => syncDock(true));
    spawnMusicalNotes(stageBtn, ['♪', '✦', '♫']);
  });

  nextFormBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    const cur = getActiveForm();
    const next = FORM_ORDER[(FORM_ORDER.indexOf(cur) + 1) % FORM_ORDER.length];
    setActiveForm(next);
    syncDock(true);
  });

  stageBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    stageBtn.classList.remove('is-bouncing');
    void stageBtn.offsetWidth;
    stageBtn.classList.add('is-bouncing');
    syncDock(true);
    spawnMusicalNotes(stageBtn, ['♪', '★', '♫']);
    const r = stageBtn.getBoundingClientRect();
    spawnCanvasParticles(r.left + r.width * 0.5, r.top + r.height * 0.4, 10);
  });

  window.addEventListener('hk-form-change', () => syncDock(false));
  syncDock(false);
}

export function initSpatialEngine() {
  if (canvas) return;
  reducedMotion = Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);
  currentMood = getActiveMoodPeriod();
  document.documentElement.dataset.mood = currentMood;
  document.documentElement.dataset.form = getActiveForm();

  canvas = document.createElement('canvas');
  canvas.id = 'starry-canvas';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.prepend(canvas);

  resizeCanvas();
  window.addEventListener('resize', resizeCanvas, { passive: true });

  // 初始化当前皮肤状态与顶栏/底栏皮肤按钮事件
  applySkinState();
  const bindSkinBtn = (id) => {
    const btn = document.getElementById(id);
    if (btn && !btn.dataset.boundSkin) {
      btn.dataset.boundSkin = '1';
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        toggleSkinStudioPopover(btn);
      });
    }
  };
  bindSkinBtn('skin-btn');
  bindSkinBtn('skin-btn-mob');

  // 默认环境节奏盒
  const STARRY_TRACKS = [
    { title: '♪ Morning Breeze', bpm: 112, ms: 535, quote: '「把清晰稳定的节奏带进今天的安排。」' },
    { title: '♪ Clear Horizon', bpm: 120, ms: 500, quote: '「把大目标拆成可落地的小步骤，一步步完成。」' },
    { title: '♪ Deep Focus', bpm: 128, ms: 468, quote: '「保持专注，逐项推进手头最重要的事。」' },
    { title: '♪ Afternoon Tea', bpm: 92, ms: 652, quote: '「累了就稍作休息，切换成舒缓的 92 BPM。」' },
  ];
  let trackIdx = 0;

  const spawnFloatingDomNotes = (cx, cy, count = 8) => {
    if (reducedMotion || !resolveSkinCapabilities().companion) return;
    const symbols = ['♪', '♫', '✦', '▲', '★', '🥁'];
    for (let i = 0; i < count; i++) {
      const note = document.createElement('span');
      note.className = 'nijika-floating-note';
      note.textContent = symbols[i % symbols.length];
      const angle = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.4;
      const dist = 36 + Math.random() * 58;
      const tx = Math.cos(angle) * dist;
      const ty = -Math.abs(Math.sin(angle) * dist) - 24 - Math.random() * 32;
      note.style.left = `${Math.round(cx)}px`;
      note.style.top = `${Math.round(cy)}px`;
      note.style.setProperty('--tx', `${tx.toFixed(1)}px`);
      note.style.setProperty('--ty', `${ty.toFixed(1)}px`);
      note.style.setProperty('--rot', `${((Math.random() - 0.5) * 45).toFixed(1)}deg`);
      document.body.appendChild(note);
      setTimeout(() => note.remove(), 950);
    }
  };

  const vinylBtn = document.getElementById('starry-vinyl-btn');
  const stageInfoEl = document.querySelector('.starry-stage-info');
  const cycleTrack = (e) => {
    e?.stopPropagation();
    trackIdx = (trackIdx + 1) % STARRY_TRACKS.length;
    const tr = STARRY_TRACKS[trackIdx];
    const titleEl = document.getElementById('starry-track-title');
    const bpmEl = document.getElementById('starry-track-bpm');
    if (titleEl) titleEl.textContent = tr.title;
    if (bpmEl) bpmEl.textContent = `${tr.bpm} BPM · 切歌 ↻`;
    document.documentElement.style.setProperty('--starry-bpm-ms', `${tr.ms}ms`);
    const rect = (vinylBtn || document.body).getBoundingClientRect();
    spawnFloatingDomNotes(rect.left + rect.width * 0.5, rect.top + rect.height * 0.5, 6);
    if (resolveSkinCapabilities().canvas) {
      spawnCanvasParticles(rect.left + rect.width * 0.5, rect.top + rect.height * 0.5, 10);
    }
  };
  vinylBtn?.addEventListener('click', cycleTrack);
  stageInfoEl?.addEventListener('click', cycleTrack);

  const drumHitBtn = document.getElementById('starry-drum-hit-btn');
  drumHitBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    const djChibi = document.getElementById('sidebar-dj-chibi');
    if (djChibi) {
      djChibi.src = '/static/icon.svg';
      djChibi.classList.add('is-drumming-burst');
      clearTimeout(djChibi._drumTimer);
      djChibi._drumTimer = setTimeout(() => {
        djChibi.src = '/static/icon.svg';
        djChibi.classList.remove('is-drumming-burst');
      }, 3200);
    }
    const rect = drumHitBtn.getBoundingClientRect();
    spawnFloatingDomNotes(rect.left + rect.width * 0.5, rect.top, 10);
    if (resolveSkinCapabilities().canvas) {
      spawnCanvasParticles(rect.left + rect.width * 0.5, rect.top, 20);
      spawnCanvasParticles(window.innerWidth * 0.5, window.innerHeight * 0.25, 24);
    }
    if (djChibi) {
      handleSpriteInteraction(djChibi, e);
    }
  });

  // 跨标签页同步皮肤与主题设置
  window.addEventListener('storage', (e) => {
    if (e.key === 'hk-skin' || e.key === 'hk-skin-prefs') {
      applySkinState();
    }
  });

  loadNijikaAtlas().catch(() => {});

  window.addEventListener('pointermove', (e) => {
    const nx = e.clientX / (width || window.innerWidth);
    const ny = e.clientY / (height || window.innerHeight);
    pointer.vx = e.clientX - (pointer.rawX < 0 ? e.clientX : pointer.rawX);
    pointer.vy = e.clientY - (pointer.rawY < 0 ? e.clientY : pointer.rawY);
    pointer.x = nx;
    pointer.y = ny;
    pointer.rawX = e.clientX;
    pointer.rawY = e.clientY;
    pointer.active = true;

    if (!resolveSkinCapabilities().tilt) return;

    const card = e.target.closest?.('.bento-card, .mcard, .nijika-brief-card, .tile, .spatial-card-grid > li.q-item');
    if (card !== activeCard) {
      if (activeCard) {
        activeCard.style.removeProperty('--rx');
        activeCard.style.removeProperty('--ry');
      }
      activeCard = card;
      cardRect = card ? card.getBoundingClientRect() : null;
    }
    if (activeCard && cardRect && !reducedMotion) {
      const cx = (e.clientX - cardRect.left) / Math.max(1, cardRect.width);
      const cy = (e.clientY - cardRect.top) / Math.max(1, cardRect.height);
      const rx = ((0.5 - cy) * 4.2).toFixed(2);
      const ry = ((cx - 0.5) * 4.8).toFixed(2);
      activeCard.style.setProperty('--rx', `${rx}deg`);
      activeCard.style.setProperty('--ry', `${ry}deg`);
      activeCard.style.setProperty('--gx', `${(cx * 100).toFixed(1)}%`);
      activeCard.style.setProperty('--gy', `${(cy * 100).toFixed(1)}%`);
    }
  }, { passive: true });

  window.addEventListener('pointerleave', () => {
    pointer.active = false;
    if (activeCard) {
      activeCard.style.removeProperty('--rx');
      activeCard.style.removeProperty('--ry');
      activeCard = null;
    }
  }, { passive: true });

  document.addEventListener('click', (e) => {
    const stageLink = e.target.closest?.('.enter-game-stage-link');
    if (stageLink) {
      setActiveForm('os');
    }
    if (activeSkinPopover && !e.target.closest?.('.skin-studio-popover, #skin-btn, #skin-btn-mob, .skin-pill-trigger')) {
      closeSkinStudioPopover();
    }
    const sprite = e.target.closest?.('.nijika-peek-sprite, .bento-ask-illust img, .bento-corner-chibi, .bento-empty-figure img, .sidebar-mascot img, .companion-sprite, .chibi-card-perch, .chibi-card-peek, .nijika-sticker-badge');
    if (sprite) {
      handleSpriteInteraction(sprite, e);
      return;
    }
    if (activeBubble && !e.target.closest?.('.nijika-poke-bubble')) {
      activeBubble.remove();
      activeBubble = null;
    }
    const interactive = e.target.closest?.('.bento-q-chip, .pill-chip-btn, .pill-send-btn, .btn, .mood-switch-btn');
    if (interactive && resolveSkinCapabilities().canvas) {
      spawnCanvasParticles(e.clientX, e.clientY, 7);
    }
  });

  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && activeSkinPopover) {
      closeSkinStudioPopover();
    }
  });

  window.addEventListener('hk-theme-change', () => {
    currentMood = getActiveMoodPeriod();
    document.documentElement.dataset.mood = currentMood;
    if (reducedMotion) tick(performance.now());
  });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !rafId && !reducedMotion && resolveSkinCapabilities().canvas) {
      rafId = requestAnimationFrame(tick);
    }
  });

  // 右下角小人小剧场不再挂（2026-11-09 苹果化第 3 批：小人只出现在空状态和伴随舱，不浮在控件上）
  tick(performance.now());
}
