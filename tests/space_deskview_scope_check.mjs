// desk-view.js 里不能引用作用域外的局部变量（2026-11-12：renderCompassFolder 里写了 d.curatedBy，
// d 只在 render() 里声明，主卡折叠栏的默认标题去掉后整个新空间报 "d is not defined"）。
// 做法：把模块里的 import 换成桩，真的把主卡画一遍，带底稿、不带小标、不带折叠标题。
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const src = readFileSync(process.env.DESKVIEW_SRC || new URL('../hakoniwa/static/space/desk-view.js', import.meta.url), 'utf8');
globalThis.window = {addEventListener(){},removeEventListener(){},dispatchEvent(){ return true; }};
const stub = `
export const createSanctuaryView = () => ({root:mk("section"),dispose(){}});
export const createDeskKitWidget = () => ({root:mk("section"),dispose(){},slug:''});
export const isDeskKitCreation = (c) => Boolean(c && c.widget_type);
const mk = (tag, attrs, ...kids) => {
  const node = { tag, attrs: { ...(attrs || {}) }, kids: kids.flat().filter((k) => k != null && k !== false),
    replaceChildren(...k) { this.kids = k; }, setAttribute(k, v) { this.attrs[k] = v; }, addEventListener() {} };
  const names = () => new Set(String(node.attrs.class || '').split(/\\s+/).filter(Boolean));
  const write = (set) => { node.attrs.class = [...set].join(' '); };
  node.classList = {
    add(...xs) { const s = names(); xs.forEach((x) => x && s.add(x)); write(s); },
    remove(...xs) { const s = names(); xs.forEach((x) => s.delete(x)); write(s); },
    toggle(name, force) {
      const s = names();
      const on = force === undefined ? !s.has(name) : Boolean(force);
      if (on) s.add(name); else s.delete(name);
      write(s);
      return on;
    },
    contains(name) { return names().has(name); },
  };
  return node;
};
export const el = mk; export const toast = () => {}; export const api = async () => ({}); export const post = async () => ({});
export const spIcon = () => mk('i'); export const cleanSpaceCopy = (s) => String(s ?? '');
export const openCellarSheet = () => {}; export const openWorkshopDrawer = () => {}; export const rollbackDeskState = async () => ({});
export const formatWhen = (s) => s; export const isFixtureMode = () => false;
export const nameThen = (n, r) => (/[A-Za-z0-9]$/.test(String(n || '')) ? String(n) + ' ' + r : String(n || '') + r);
export const stagger = () => {};
`;
const dir = mkdtempSync(join(tmpdir(), 'deskview-'));
writeFileSync(join(dir, 'stub.js'), stub);
writeFileSync(join(dir, 'desk-view.mjs'), src.replace(/from '[^']+'/g, "from './stub.js'"));
const mod = await import(pathToFileURL(join(dir, 'desk-view.mjs')).href);
const create = mod.createDeskView || mod.default;
assert.equal(typeof create, 'function', 'desk-view.js 要导出 createDeskView');

const lead = { id: 'lead-compass', kicker: '', title: '把立牌寄掉', whyNow: '标了当日发货。', halfStepTitle: '', halfStep: '已核对三封通知信。', nextLabel: '看这单详情', evidenceRefs: [] };
const card = { id: 'card-1', kind: 'dossier', badge: '明早留意', title: '认证来电', summary: '明天白天再接。', actionLabel: '看脉络', evidenceRefs: [] };
const handoff = { id: 7, deliverableId: 7, project: '箱庭', title: '箱庭：处理那条记录 审查出的 #/space 明', taskTitle: '修复新空间底部对话丢真回复',
  stateWords: '改好了，还没有人复查，等你点头才上线', stateShort: '等你点头', stateFact: '还没有人复查过，也还没上线', awaiting: true, filesCount: 6, reviewed: false, summary: '已在独立副本完成改动并通过全部 117 项测试核对。', coderHand: 'Codex', testPassed: 117, testFailed: 0, checksText: '117 项检查通过', reviewWords: '没有人复查过' };

const texts = (node, out = []) => {
  if (node == null) return out;
  if (typeof node === 'string' || typeof node === 'number') { out.push(String(node)); return out; }
  if (node.attrs?.title) out.push(`[title=${node.attrs.title}]`);
  for (const k of node.kids || []) texts(k, out);
  return out;
};
const draw = (deskState) => {
  const marked = [];
  const view = create({ deskState, onMarkCard: (id, verdict) => marked.push([id, verdict]) });
  assert.ok(view && view.root, '要能画出来，不能抛 ReferenceError');
  return { all: texts(view.root).join(' | '), view, marked };
};

for (const curatedBy of ['nijika', 'system']) {
  draw({ curatedBy, reasonNote: '今晚只这一件', leadCompass: lead, curatedCards: [], workshopItems: [], shieldWhisper: { text: '' } });
}

// 每张卡都能「做完了 / 收起」；排布备注统一折进「台面记录」<details>，不再以绿点横条顶在首屏主卡上方
const hasClass = (node, cls) => {
  if (!node || typeof node !== 'object') return false;
  if (String(node.attrs?.class || '').split(/\s+/).includes(cls)) return true;
  return (node.kids || []).some((k) => hasClass(k, cls));
};
const findByClass = (node, cls) => {
  if (!node || typeof node !== 'object') return null;
  if (String(node.attrs?.class || '').split(/\s+/).includes(cls)) return node;
  for (const k of node.kids || []) {
    const hit = findByClass(k, cls);
    if (hit) return hit;
  }
  return null;
};
const full = draw({ curatedBy: 'nijika', reasonNote: '晚上七点半。他五点就到家了，研究室那趟放副卡，不拿来催。', leadCompass: lead, curatedCards: [card], workshopItems: [handoff], shieldWhisper: { text: '' } });
assert.ok(full.all.includes('[title=做完了]') && full.all.includes('[title=收起，先不看]') && full.all.includes('[title=台面记录]'), full.all);
assert.equal(hasClass(full.view.root, 'sp-desk-whisper-bar'), false, '排布备注不应再以顶部横条压在主卡上方');
const histNode = findByClass(full.view.root, 'sp-desk-history');
assert.ok(histNode && histNode.tag === 'details' && !histNode.attrs.open, '台面记录默认折叠在 details 里');
assert.ok(texts(histNode).join(' | ').includes('研究室那趟放副卡'), '排布备注保留在可展开的台面记录中');
// 空备注时不造「自动整理的台面 / 手动整理的台面」套话，也不画空的台面记录
const emptyNote = draw({ curatedBy: 'nijika', reasonNote: '', canRollback: false, leadCompass: lead, curatedCards: [], workshopItems: [], shieldWhisper: { text: '' } });
assert.ok(!emptyNote.all.includes('自动整理的台面') && !emptyNote.all.includes('手动整理的台面') && !emptyNote.all.includes('[title=台面记录]'), emptyNote.all);

// 「做完了」带字（只有一个 ✓ 看不出点了会怎样）；折叠栏写明是她做的，不和「做完了」撞意思
assert.ok(full.all.includes('做完了 |') && full.all.includes('已提前准备') && !full.all.includes('我已经做了的'), full.all);

// 交付卡每件事只说一遍：徽标说要不要他定，正文说事实，按钮说去哪儿定
assert.ok(full.all.includes('修复新空间底部对话丢真回复'), full.all);
// 2026-11-22：文件数、检查项数不上台面（他不看代码，点「去看看再定」里面有），只说检查过没过
assert.ok(full.all.includes('Codex 交回来的改动，检查都过了，还没有人复查过，也还没上线。'), full.all);
assert.equal(full.all.split('等你点头').length - 1, 1, `「等你点头」只该出现一次：${full.all}`);
assert.ok(!full.all.includes('117 项') && !full.all.includes('个文件'), `文件数和检查项数不该上台面：${full.all}`);
assert.ok(full.all.includes('去看看再定') && !full.all.includes('看它改了什么') && !full.all.includes('打回'), `等你定的卡只留一个入口，用的词和点开后的按钮是一套：${full.all}`);
assert.ok(!full.all.includes('它自己的说明'), '一句话的套话说明不上卡片');
assert.ok(!full.all.includes('处理那条记录'), '看不懂的原标题不该再当标题用');

// 她摆这张卡时写的话放在卡上；编程手写得长的说明才露出来，有她的话时不露
const longSaid = '把底部对话读回复的字段从 turns 改成 chat_turns，跑着的时候显示她正在写的字，跑完没有回复就照实说没有，不再显示写死的成功提示。';
const noted = draw({ curatedBy: 'nijika', reasonNote: '这件值得看', leadCompass: lead, curatedCards: [], shieldWhisper: { text: '' },
  workshopItems: [{ ...handoff, summary: longSaid, nijikaNote: '这份和下午已经上线的修复是同一件事，建议不要了。' }] });
assert.ok(noted.all.includes('这份和下午已经上线的修复是同一件事，建议不要了。') && !noted.all.includes('它自己的说明'), noted.all);
const longOnly = draw({ curatedBy: 'system', leadCompass: lead, curatedCards: [], shieldWhisper: { text: '' }, workshopItems: [{ ...handoff, summary: longSaid }] });
assert.ok(longOnly.all.includes(`它自己的说明：「${longSaid}」`), longOnly.all);

// 还在改的不给「去点头」；程序先放的那一版不放「退回上一版」
const busy = draw({ curatedBy: 'system', canRollback: true, leadCompass: lead, curatedCards: [], shieldWhisper: { text: '' },
  workshopItems: [{ ...handoff, stateShort: '还在改', stateFact: '', awaiting: false }] });
assert.ok(!busy.all.includes('去看看再定') && busy.all.includes('看它改了什么') && !busy.all.includes('[title=退回上一版台面]'), busy.all);
const hers = draw({ curatedBy: 'nijika', canRollback: true, reasonNote: '今晚只这一件', leadCompass: lead, curatedCards: [], workshopItems: [], shieldWhisper: { text: '' } });
assert.ok(hers.all.includes('[title=退回上一版台面]'), hers.all);

// 他把那句话收起了、卡都处理了：不画占位句，台面标成壁纸纯享
const done = draw({ curatedBy: 'nijika', reasonNote: '今晚只这一件', reasonHidden: true, cleared: true, leadCompass: null, curatedCards: [], workshopItems: [], shieldWhisper: { text: '' } });
assert.ok(!done.all.includes('这一版台面上的事你都处理了。') && !done.all.includes('今晚只这一件'), done.all);
assert.ok(done.view.root.classList.contains('is-pure-wallpaper') && done.view.root.classList.contains('is-empty-desk'), done.view.root.attrs.class);

// 他只把卡片点完了、顶句还没收：不再挂绿点横条和「都处理了」，护盾和自留地也不压在壁纸上；
// 原话和退回折进角落的台面记录。
const clearedWithNote = draw({ curatedBy: 'nijika', canRollback: true, reasonNote: '把下面这单当日发货办完就早点休息', reasonHidden: false, cleared: true, leadCompass: null, curatedCards: [], workshopItems: [], shieldWhisper: { text: '已静默挡下 2 条打扰' }, sanctuaryPeek: { title: '待看电影刮刮卡', slug: 'movie', unseenCount: 1 } });
assert.ok(!clearedWithNote.all.includes('这一版台面上的事你都处理了。'), clearedWithNote.all);
assert.ok(!clearedWithNote.all.includes('刚才她摆这一版时的留言'), clearedWithNote.all);
assert.ok(clearedWithNote.all.includes('[title=台面记录]') && clearedWithNote.all.includes('把下面这单当日发货办完就早点休息'), clearedWithNote.all);
assert.ok(!clearedWithNote.all.includes('已静默挡下') && !clearedWithNote.all.includes('待看电影刮刮卡'), clearedWithNote.all);
assert.ok(!clearedWithNote.all.includes('[title=收起这句话]') && clearedWithNote.all.includes('[title=退回上一版台面]'), clearedWithNote.all);
assert.ok(clearedWithNote.view.root.classList.contains('is-pure-wallpaper'), clearedWithNote.view.root.attrs.class);

// 有人复查过的：卡上点名是谁复查的（旧桌面点了名，这里原来没有）
const reviewedCard = draw({ curatedBy: 'system', leadCompass: lead, curatedCards: [], shieldWhisper: { text: '' },
  workshopItems: [{ ...handoff, stateFact: '还没上线', reviewed: true, reviewWords: 'Codex 复查通过', coderHand: 'Claude Code', checksText: '45 项检查通过', filesCount: 4 }] });
assert.ok(reviewedCard.all.includes('Claude Code 交回来的改动，检查都过了，Codex 复查通过，还没上线。'), reviewedCard.all);
// 程序自己排的台面：不摆「尚未整理 · 按待处理事项自动排列」这句系统状态
assert.ok(!reviewedCard.all.includes('尚未整理') && !reviewedCard.all.includes('自动排列'), reviewedCard.all);
// 检查没过的照原样说
assert.equal(mod.handoffFacts({ coderHand: 'Codex', checksText: '2 项检查没过', reviewed: false, stateFact: '还没上线' }), 'Codex 交回来的改动，2 项检查没过，还没上线');
// 编程手起的英文代号不当标题（线上出现过 non-retryable rejection exits done）；有中文的任务名照用
assert.equal(mod.handoffTitle({ taskTitle: 'non-retryable rejection exits done', project: '箱庭' }), '箱庭的一处改动');
assert.equal(mod.handoffTitle({ taskTitle: '修复新空间底部对话丢真回复', project: '箱庭' }), '修复新空间底部对话丢真回复');
const codeNamed = draw({ curatedBy: 'system', leadCompass: lead, curatedCards: [], shieldWhisper: { text: '' },
  workshopItems: [{ ...handoff, taskTitle: 'non-retryable rejection exits done', title: 'non-retryable rejection exits done' }] });
assert.ok(codeNamed.all.includes('箱庭的一处改动') && !codeNamed.all.includes('non-retryable'), codeNamed.all);

// 照着逐行改动写的两三句人话：卡片上最多放两条，这时不再贴它自己的那句说明；虹夏自己写了话就放她的
const withNotes = draw({ curatedBy: 'system', leadCompass: lead, curatedCards: [], shieldWhisper: { text: '' },
  workshopItems: [{ ...handoff, summary: longSaid, changeNotes: { changed: ['原来回的永远是一句写死的话，现在显示她真的回的话。', '第二条。', '第三条。'], notice: '打开新空间说一句话。' } }] });
assert.ok(withNotes.all.includes('原来回的永远是一句写死的话，现在显示她真的回的话。') && withNotes.all.includes('第二条。'), withNotes.all);
assert.ok(!withNotes.all.includes('第三条。') && !withNotes.all.includes('它自己的说明'), withNotes.all);
const herNote = draw({ curatedBy: 'nijika', reasonNote: '这件值得看', leadCompass: lead, curatedCards: [], shieldWhisper: { text: '' },
  workshopItems: [{ ...handoff, nijikaNote: '这份建议采纳。', changeNotes: { changed: ['程序整理的一条。'], notice: '' } }] });
assert.ok(herNote.all.includes('这份建议采纳。') && !herNote.all.includes('程序整理的一条。'), herNote.all);

// 有卡片时不标纯享：主位、精选、交付、护盾都还在，暗纱留给样式层
const occupied = draw({ curatedBy: 'nijika', reasonNote: '今晚只这一件', leadCompass: lead, curatedCards: [card], workshopItems: [], shieldWhisper: { text: '已静默挡下 2 条打扰' }, sanctuaryPeek: { title: '待看电影刮刮卡', slug: 'movie', unseenCount: 0 } });
assert.ok(!occupied.view.root.classList.contains('is-pure-wallpaper') && !occupied.view.root.classList.contains('is-empty-desk'), occupied.view.root.attrs.class);
assert.ok(occupied.all.includes('把立牌寄掉') && occupied.all.includes('认证来电') && occupied.all.includes('已静默挡下 2 条打扰') && !occupied.all.includes('自留地 · 待看电影刮刮卡'), occupied.all);
assert.ok(!String(occupied.view.root.kids[0].attrs.class).includes('is-pure-wallpaper'), occupied.view.root.kids[0].attrs.class);

// 只有程序塞的占位主卡（「现在没有等你定的事」）算空台面，不把这句话画出来
const placeholder = draw({ curatedBy: 'system', leadCompass: { id: 'empty', kicker: '台面是空的', title: '现在没有等你定的事', whyNow: '', nextLabel: '跟虹夏说说话' }, curatedCards: [], workshopItems: [], shieldWhisper: { text: '' } });
assert.ok(placeholder.view.root.classList.contains('is-pure-wallpaper'), placeholder.view.root.attrs.class);
assert.ok(!placeholder.all.includes('现在没有等你定的事') && !placeholder.all.includes('跟虹夏说说话') && !placeholder.all.includes('虹夏还没摆台面'), placeholder.all);
const calm = draw({ curatedBy: 'system', leadCompass: { id: 'calm-desk', title: '现在没有等你定的事', whyNow: '' }, curatedCards: [], workshopItems: [] });
assert.ok(calm.view.root.classList.contains('is-empty-desk') && !calm.all.includes('现在没有等你定的事'), calm.all);

// 占位主卡旁边还有精选卡或实时工坊会话卡：不算纯享（暗纱继续保证可读），但绝不把「台面是空的 · 现在没有等你定的事」画成一张带收起按钮的主卡，直接展开真实卡片
const beside = draw({ curatedBy: 'system', leadCompass: { id: 'empty', kicker: '台面是空的', title: '现在没有等你定的事', whyNow: '' }, curatedCards: [card], workshopItems: [], shieldWhisper: { text: '' } });
assert.ok(!beside.view.root.classList.contains('is-pure-wallpaper'), beside.view.root.attrs.class);
assert.ok(!beside.all.includes('现在没有等你定的事') && !beside.all.includes('台面是空的') && beside.all.includes('认证来电'), beside.all);
assert.equal(beside.view.getTalkContext().title, '台面', '占位主卡标题不得污染台面对话上下文');
const besideCardNode = findByClass(beside.view.root, 'sp-desk-row');
assert.ok(besideCardNode && !besideCardNode.classList.contains('is-folded'), '无真实主卡时第一张真实卡片应默认展开');

const liveThread = { id: 't3:71660d1b:thread-1', kind: 't3_thread', deliverableId: null, t3ThreadId: 'thread-1', environmentId: 'env-mac', environmentLabel: 'MacBook', project: '箱庭', title: '实机诊断会话', state: 'failed', stateShort: '出错了', stateWords: '出错了', summary: '连接已断开' };
const besideLive = draw({ curatedBy: 'system', leadCompass: { id: 'empty', kicker: '台面是空的', title: '现在没有等你定的事', whyNow: '' }, curatedCards: [], workshopItems: [liveThread], shieldWhisper: { text: '' } });
assert.ok(!besideLive.view.root.classList.contains('is-pure-wallpaper'), besideLive.view.root.attrs.class);
assert.ok(!besideLive.all.includes('现在没有等你定的事') && besideLive.all.includes('实机诊断会话'), besideLive.all);
const liveMarkBtn = findByClass(besideLive.view.root, 'sp-mark-btn');
assert.ok(liveMarkBtn && typeof liveMarkBtn.attrs.onclick === 'function', '实时工坊会话卡应保留收起按钮');
liveMarkBtn.attrs.onclick({ stopPropagation() {} });
assert.deepEqual(besideLive.marked, [['t3:71660d1b:thread-1', 'hide']], '收起实时工坊会话卡应传出 t3:... 标识');

const hanging = draw({ curatedBy: 'nijika', cleared: true, reasonNote: '今晚只这一件', leadCompass: null, curatedCards: [], workshopItems: [handoff], shieldWhisper: { text: '' } });
assert.ok(!hanging.view.root.classList.contains('is-pure-wallpaper') && hanging.all.includes('修复新空间底部对话丢真回复'), hanging.all);
assert.ok(!hanging.all.includes('这一版台面上的事你都处理了。'), hanging.all);

// 从有卡切到空台面，标记跟着更新；再摆回卡片，纯享标记撤掉
const flipping = create({ deskState: { curatedBy: 'nijika', reasonNote: '今晚只这一件', leadCompass: lead, curatedCards: [], workshopItems: [], shieldWhisper: { text: '已静默挡下 2 条打扰' } }, onMarkCard: () => {} });
assert.equal(flipping.root.classList.contains('is-pure-wallpaper'), false);
flipping.update({ curatedBy: 'nijika', cleared: true, leadCompass: null, curatedCards: [], workshopItems: [], shieldWhisper: { text: '已静默挡下 2 条打扰' }, sanctuaryPeek: { title: '待看电影刮刮卡', slug: 'movie' } });
assert.equal(flipping.root.classList.contains('is-pure-wallpaper'), true);
assert.equal(flipping.root.classList.contains('is-empty-desk'), true);
assert.ok(!texts(flipping.root).join(' | ').includes('已静默挡下') && !texts(flipping.root).join(' | ').includes('把立牌寄掉'), texts(flipping.root).join(' | '));
flipping.update({ curatedBy: 'nijika', cleared: false, reasonNote: '今晚只这一件', leadCompass: lead, curatedCards: [card], workshopItems: [], shieldWhisper: { text: '已静默挡下 2 条打扰' } });
assert.equal(flipping.root.classList.contains('is-pure-wallpaper'), false);
assert.ok(texts(flipping.root).join(' | ').includes('把立牌寄掉') && texts(flipping.root).join(' | ').includes('已静默挡下 2 条打扰'), texts(flipping.root).join(' | '));

assert.equal(mod.deskIsPureWallpaper({ leadCompass: null, curatedCards: [], workshopItems: [] }), true);
assert.equal(mod.deskIsPureWallpaper({ cleared: true, leadCompass: null, curatedCards: [], workshopItems: [] }), true);
assert.equal(mod.deskIsPureWallpaper({ leadCompass: { id: 'empty', title: '现在没有等你定的事' }, curatedCards: [], workshopItems: [] }), true);
assert.equal(mod.deskIsPureWallpaper({ leadCompass: { id: 'calm-desk', title: '现在没有等你定的事' }, curatedCards: [] }), true);
assert.equal(mod.deskIsPureWallpaper({ leadCompass: lead, curatedCards: [], workshopItems: [] }), false);
assert.equal(mod.deskIsPureWallpaper({ leadCompass: null, curatedCards: [card], workshopItems: [] }), false);
assert.equal(mod.deskIsPureWallpaper({ cleared: true, leadCompass: null, curatedCards: [], workshopItems: [handoff] }), false);
assert.equal(mod.deskIsPureWallpaper({ leadCompass: { id: 'empty', title: '现在没有等你定的事' }, curatedCards: [card], workshopItems: [] }), false);

// 空台面时暗纱程度归零并藏掉纱层；须写在默认 --sp-veil-* 之后，且只作用于当下台面
const css = readFileSync(new URL('../hakoniwa/static/space/space-clear.css', import.meta.url), 'utf8');
const baseAt = css.indexOf('--sp-veil-a: 0.84');
const pureRootAt = css.indexOf('[data-posture="desk"]:has(.is-pure-wallpaper) {');
const pureAt = css.indexOf(':has(.is-pure-wallpaper) .sp-bg-vignette');
assert.ok(baseAt >= 0 && pureRootAt > baseAt && pureAt > pureRootAt, '纯享规则要盖过默认暗纱程度');
assert.match(css.slice(pureRootAt, css.indexOf('}', pureRootAt)), /--sp-veil-a:\s*0/);
const pureRule = css.slice(pureAt);
assert.match(pureRule, /background:\s*transparent/);
assert.match(pureRule, /background-image:\s*none/);
assert.match(pureRule, /opacity:\s*0/);
assert.match(pureRule, /visibility:\s*hidden/);
assert.match(css, /:has\(\.is-pure-wallpaper\) \.sp-bg-img\.is-active\s*\{[^}]*opacity:\s*1/);
assert.match(css, /:has\(\.is-pure-wallpaper\) \.sp-bg-img\.is-active\s*\{[^}]*filter:\s*none/);
assert.ok(css.includes('[data-posture="desk"]:has(.is-pure-wallpaper)'), '纯享只在当下台面生效');
assert.ok(!/\[data-posture="observatory"\]:has\(\.is-pure-wallpaper\)/.test(css));
console.log('ok');


// 2026-11-15 需求：「点击拍板是去是留竟然是对话 我觉得这种就完全没有智能」
// 主卡关联了还在等你定的提案：选项就在卡上，「先做了的」写她查过的事；进对话的按钮写明会进对话，不再挂她起的「拍板……」
const linkedLead = { ...lead, title: 'ChatGPT 团队订阅明天到期，看你要不要留', nextLabel: '拍板留还是停', halfStep: '查过现有账号余量了。',
  actionPayload: { kind: 'butler_item', item_id: 264 } };
const pending = { id: 264, kind: '叩问', title: '明天到期的 ChatGPT 团队订阅还续吗', did: '查过网关现有账号余量了：另一份个人号本周额度还剩 53%',
  options: [{ label: '到期不续，改用现有个人号', does: 'answer' }, { label: '继续留着，我去后台续上', does: 'answer' }], action: { type: 'inquire' } };
const drawWith = (deskState, getPendingItem) => {
  // 外壳传进来的画定事卡函数：这里只画出折叠名、她做了什么和选项的字
  const renderDecision = (item, o) => ({ tag: 'div', attrs: { class: 'sp-decide-embed' }, kids: [o.foldTitle || '', item.did || '', ...(item.options || []).map((x) => x.label)] });
  const view = create({ deskState, onMarkCard: () => {}, onAskNijika: () => {}, getPendingItem, renderDecision });
  return texts(view.root).join(' | ');
};
const deskOf = (leadCompass, curatedCards = []) => ({ curatedBy: 'nijika', reasonNote: '', leadCompass, curatedCards, workshopItems: [], shieldWhisper: { text: '' } });
const deciding = drawWith(deskOf(linkedLead), (id) => (String(id) === '264' ? pending : null));
assert.ok(deciding.includes('到期不续，改用现有个人号') && deciding.includes('继续留着，我去后台续上'), deciding);
assert.ok(deciding.includes('已提前准备') && deciding.includes('另一份个人号本周额度还剩 53%'), deciding);
assert.ok(deciding.includes('到对话里聊这件事') && !deciding.includes('拍板留还是停'), `二选一的事不再做成「去聊天」：${deciding}`);
// 在别处（顶栏「等你定」）已经定过：照实说一句，不再摆选项
const elsewhere = drawWith(deskOf(linkedLead), () => null);
assert.ok(elsewhere.includes('这件你已经定过了') && !elsewhere.includes('到期不续，改用现有个人号') && !elsewhere.includes('拍板留还是停'), elsewhere);
// 还没取到「等你定」的数据：不先闪一个「去对话」的按钮
const loading = drawWith(deskOf(linkedLead), () => undefined);
assert.ok(!loading.includes('到对话里聊这件事') && !loading.includes('拍板留还是停'), loading);
// 没关联提案的卡：唯一的按钮照实写会进对话
const plain = drawWith(deskOf(lead), () => undefined);
assert.ok(plain.includes('到对话里聊这件事') && !plain.includes('看这单详情'), plain);
// 精选小卡关联了提案：一样就地给选项
const curatedDecide = drawWith(deskOf(lead, [{ ...card, id: 'item:264', kind: 'decision', itemId: 264, actionLabel: '去定夺' }]), (id) => (String(id) === '264' ? pending : null));
assert.ok(curatedDecide.includes('到期不续，改用现有个人号') && !curatedDecide.includes('去定夺'), curatedDecide);
// 无预设选项的提问卡（action.type === 'inquire', options: []）：依然嵌入定事卡（卡内自带就地输入框），不再退回纯文本卡
const openAskLead = { ...lead, id: 'item:432', title: '演示站的咨询表单，要不要真的发信', actionPayload: { kind: 'butler_item', item_id: 432 } };
const openAskItem = { id: 432, kind: '叩问', title: '演示站的咨询表单，要不要真的发信', did: '已核对演示站表单。', options: [], action: { type: 'inquire', options: [] } };
const openAskDeciding = drawWith(deskOf(openAskLead), (id) => (String(id) === '432' ? openAskItem : null));
assert.ok(openAskDeciding.includes('已提前准备') && openAskDeciding.includes('已核对演示站表单'), `无选项叩问应嵌入台面就地回答：${openAskDeciding}`);
// 聊天确认弹窗：/reply 传 answer 字段，且「以后再说」不被误路由到 /reply
const chatModalSrc = readFileSync(new URL('../hakoniwa/static/space/chat-interact-modal.js', import.meta.url), 'utf8');
assert.match(chatModalSrc,
  /opt\.does\s*===\s*'answer'\s*\?\s*await post\([^\n]*\/reply`,\s*\{\s*answer:\s*opt\.label,\s*\.\.\.\(detail\.revision\s*\?\s*\{\s*expected_revision:\s*detail\.revision\s*\}\s*:\s*\{\}\)\s*\}\)\s*:\s*await post\([^\n]*\/decide`,\s*\{\s*decision:\s*opt\.does\s*\}\)/,
  '只将 answer 送到 /reply；later 等任何决定由 /decide 接收');
console.log('deskview scope + decide ok');
