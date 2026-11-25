// 对话里点开她发的图，在本页放大看（2026-11-16 需求说明：「现在对话里点开图 放大看就退不出去了 设计有点不合理」）。
// 以前图包在新标签页链接里：装到桌面或手机主屏的箱庭里，新开的那一页没有返回，看完回不来。
// 现在放大只是一层浮层：Esc、点任何地方、右上角的关闭都能退回原处；不离开这一页。保存用「下载」，同样不跳走。
// 样子和整页对话的看图层同一套（frontend/src/ask.css 的 .ask-lightbox）：一层暗纱，图浮在上面，没有框。

let current = null;

export function closeImageViewer() {
  if (current?.open) current.close();
}

export function openImageViewer(src, alt = '') {
  if (!src) return null;
  closeImageViewer();
  const dlg = document.createElement('dialog');
  dlg.className = 'hk-image-viewer';
  dlg.setAttribute('aria-label', alt || '图片');
  const img = document.createElement('img');
  img.src = src;
  img.alt = alt;
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'hk-image-viewer-x';
  close.setAttribute('aria-label', '关闭');
  close.textContent = '×';
  const save = document.createElement('a');
  save.className = 'hk-image-viewer-save';
  save.href = src;
  save.setAttribute('download', '');
  save.textContent = '下载';
  // 点哪里都退出（看图层上没有别的要点的东西）；只有「下载」不关
  dlg.addEventListener('click', (e) => { if (e.target !== save) dlg.close(); });
  dlg.addEventListener('close', () => { dlg.remove(); if (current === dlg) current = null; });
  dlg.append(img, close, save);
  document.body.append(dlg);
  current = dlg;
  if (typeof dlg.showModal === 'function') dlg.showModal();
  else dlg.setAttribute('open', '');
  return dlg;
}
