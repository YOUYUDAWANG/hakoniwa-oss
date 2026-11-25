// 对话里单个换行就是换行（remark 插件）。
// Markdown 本来的规矩是段落里的单个换行算空格，可她的回复是聊天：一行一句、一行一项。
// 2026-11-16 线上：她把清单写成「两个空格 + 一项」一行一项，整页对话把整段挤成一行连写
// （「作品名和角色名都写日文原名 前四个人的官方立绘一起当参考图…」）。
// 只改普通文字节点：代码块、行内代码不是 text 节点，原样不动；行首行尾多出来的空格顺手去掉。

/** @param {any} node */
function splitTextBreaks(node) {
  if (!node || !Array.isArray(node.children)) return;
  /** @type {any[]} */
  const out = [];
  for (const child of node.children) {
    if (child && child.type === 'text' && typeof child.value === 'string' && child.value.includes('\n')) {
      const lines = child.value.split(/\r?\n/);
      lines.forEach((line, i) => {
        let s = line;
        if (i > 0) { out.push({ type: 'break' }); s = s.replace(/^[ \t]+/, ''); }
        if (i < lines.length - 1) s = s.replace(/[ \t]+$/, '');
        if (s) out.push({ type: 'text', value: s });
      });
    } else {
      splitTextBreaks(child);
      out.push(child);
    }
  }
  node.children = out;
}

export function remarkSoftBreaks() {
  return (/** @type {any} */ tree) => { splitTextBreaks(tree); };
}
