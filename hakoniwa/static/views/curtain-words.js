// 派活进度的说法（纯逻辑，不碰 DOM，node 可以直接测）。
// 2026-11-12：进度条在没有任何进度回报时自己补了一句「已派发至本机隔离副本，正在拉起编码环境…」，
// 三件在电脑上早就失败的派活在「今天」里一直显示「正在推进」。
// 这里只照事件说话：没有回音就说没有回音，失败就说失败在哪一步，没人复查就说没人复查。

import { describeRunStep } from '../words.js';

// 每一步怎么说只有一张表（static/words.js 的 RUN_STEP_WORDS，从 hakoniwa/words.py 生成）。
// 这里原来自己写了一份，新空间的交付抽屉又写了一份，同一步两边说法不一样。
/** 一条进度事件说成一句话。返回 {tone, pill, text}；tone 是 'waiting' | 'running' | 'done' | 'failed' | 'silent'。 */
export function describeCurtainEvent(ev, coderName = '编程手') {
  const r = describeRunStep(ev, { hand: coderName });
  return { tone: r.tone, pill: r.pill, text: r.now };   // 进度条说的是「现在在做什么」
}

/** 还没收到任何进度事件时该怎么说：有失败记录说失败，派出两小时没回音说没回音，否则只说已派出。 */
export function initialCurtainState(item, nowMs = Date.now()) {
  const fail = item?.exec?.run_failure;
  if (fail && typeof fail === 'object') return describeCurtainEvent({ step: 'failed', status: 'failed', detail: fail });
  const created = Date.parse(item?.created_at || '');
  const hours = Number.isFinite(created) ? (nowMs - created) / 3600000 : null;
  if (hours !== null && hours >= 2) {
    return { tone: 'silent', pill: '没有回音', text: `派出 ${Math.floor(hours)} 小时了，电脑那边一条进度都没有回报，多半没在跑。` };
  }
  return { tone: 'waiting', pill: '已派出', text: '已经派出去，还没有回音。' };
}
