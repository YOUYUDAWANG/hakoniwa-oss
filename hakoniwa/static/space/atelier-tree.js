// 画桌版本栏的排法（atelier-view.js 用；单独一个文件，不碰页面，测试能直接 import）。

/** 按树的先序排版本：同一个父亲下老的在前；深度给缩进用。 */
export function orderVersions(versions) {
  const kids = new Map();
  for (const v of versions) {
    const key = v.parent_id ?? 0;
    if (!kids.has(key)) kids.set(key, []);
    kids.get(key).push(v);
  }
  for (const list of kids.values()) list.sort((a, b) => a.id - b.id);
  const out = [];
  const walk = (pid, depth) => {
    for (const v of kids.get(pid) || []) {
      out.push({ v, depth, siblings: (kids.get(pid) || []).length });
      walk(v.id, depth + 1);
    }
  };
  walk(0, 0);
  return out;
}
