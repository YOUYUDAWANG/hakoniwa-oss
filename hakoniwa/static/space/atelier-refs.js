// 画桌参考图一次放几张。超过上限整批拒绝，不截成前几张。

export const REF_MAX = 16;

export function planRefAdds(existing, incoming, max = REF_MAX) {
  const have = Number.isFinite(existing) ? Math.max(0, existing) : 0;
  const add = Number.isFinite(incoming) ? Math.max(0, incoming) : 0;
  const room = Math.max(0, max - have);
  if (add < 1) return { ok: false, reason: 'empty' };
  if (add > room) {
    return {
      ok: false,
      reason: 'too_many',
      message: room > 0
        ? `只能再放 ${room} 张，少放几张再试`
        : `一次最多放 ${max} 张，少放几张再试`,
    };
  }
  return { ok: true, count: add, allRef: add > 1 };
}

export function splitRefText(raw) {
  const text = String(raw || '').trim();
  if (!text) return [];
  // 单独一条 https（问号里的逗号也算这一张）不拆开。两个地址用空格、逗号或顿号隔开才分开。
  if (!/[\s，、]/.test(text) && (text.match(/https?:\/\//gi) || []).length === 1) return [text];
  return text.split(/[\s,，、]+/).map((s) => s.trim()).filter(Boolean);
}
