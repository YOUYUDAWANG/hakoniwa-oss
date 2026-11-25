// 画桌阶段 2 的三件工具（2026-11-16，计划 docs/archive/atelier-20261116.md）：涂抹局部重绘的蒙版、两版对比、素材。
// 需求说明「接着做阶段 2」；下面的做法是 agent 定的，可以改。
import { api, el, post, toast } from '../lib.js';

/**
 * 涂抹蒙版。画布的像素尺寸就是底图的实际尺寸（网关回的图常和请求的尺寸不一样，蒙版必须和底图一样大），
 * 屏幕上按图的显示大小缩放。涂到的地方导出成透明（gpt-image 的约定：透明处重画），其余是不透明的黑。
 */
export function createMaskPainter() {
  const canvas = el('canvas', { class: 'atl-mask', 'aria-label': '涂出要重画的地方' });
  const ctx = canvas.getContext('2d');
  let size = 48;           // 画笔直径，屏幕像素
  let erase = false;
  let drawing = false;
  let last = null;
  let painted = false;

  const scale = () => (canvas.clientWidth ? canvas.width / canvas.clientWidth : 1);
  const point = (e) => {
    const r = canvas.getBoundingClientRect();
    const k = scale();
    return { x: (e.clientX - r.left) * k, y: (e.clientY - r.top) * k };
  };
  function stroke(a, b) {
    ctx.save();
    ctx.globalCompositeOperation = erase ? 'destination-out' : 'source-over';
    ctx.strokeStyle = 'rgba(255, 196, 120, 0.55)';
    ctx.fillStyle = 'rgba(255, 196, 120, 0.55)';
    ctx.lineWidth = size * scale();
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.stroke();
    ctx.restore();
    if (!erase) painted = true;
  }
  canvas.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    e.stopPropagation();
    canvas.setPointerCapture?.(e.pointerId);
    drawing = true;
    last = point(e);
    stroke(last, last);
  });
  canvas.addEventListener('pointermove', (e) => {
    if (!drawing) return;
    const p = point(e);
    stroke(last, p);
    last = p;
  });
  const end = () => { drawing = false; last = null; };
  canvas.addEventListener('pointerup', end);
  canvas.addEventListener('pointercancel', end);
  canvas.addEventListener('click', (e) => e.stopPropagation());   // 不要顺手打开全屏

  return {
    canvas,
    start(width, height) {
      canvas.width = Math.max(1, Math.round(width));
      canvas.height = Math.max(1, Math.round(height));
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      painted = false;
      erase = false;
    },
    clear() { ctx.clearRect(0, 0, canvas.width, canvas.height); painted = false; },
    setSize(px) { size = Math.max(6, Math.min(240, Number(px) || 48)); },
    setErase(on) { erase = Boolean(on); },
    get erasing() { return erase; },
    get painted() {
      if (!painted) return false;
      // 涂了又全擦掉的不算
      const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
      for (let i = 3; i < data.length; i += 4 * 16) if (data[i] > 0) return true;
      return false;
    },
    /** 导出蒙版 PNG：和底图一样大，涂到的地方透明，其余不透明。 */
    toBlob() {
      const out = document.createElement('canvas');
      out.width = canvas.width;
      out.height = canvas.height;
      const o = out.getContext('2d');
      o.fillStyle = '#000';
      o.fillRect(0, 0, out.width, out.height);
      o.globalCompositeOperation = 'destination-out';
      o.drawImage(canvas, 0, 0);
      return new Promise((resolve, reject) => out.toBlob((b) => (b ? resolve(b) : reject(new Error('蒙版做不出来'))), 'image/png'));
    },
  };
}

/** 两版对比：默认叠在一起拖分界线看，也能并排。a 是左边 / 分界线左侧那一版。 */
export function createCompare({ onClose }) {
  const imgA = el('img', { class: 'atl-cmp-a', alt: '' });
  const imgB = el('img', { class: 'atl-cmp-b', alt: '' });
  const handle = el('span', { class: 'atl-cmp-handle', 'aria-hidden': 'true' });
  const slider = el('div', { class: 'atl-cmp-slide' }, imgB, imgA, handle);
  const sideA = el('img', { alt: '' });
  const sideB = el('img', { alt: '' });
  const side = el('div', { class: 'atl-cmp-side' }, el('figure', {}, sideA), el('figure', {}, sideB));
  const labelA = el('span', { class: 'atl-cmp-label' });
  const labelB = el('span', { class: 'atl-cmp-label' });
  const modeSlide = el('button', { type: 'button', class: 'atl-segbtn', 'aria-pressed': 'true', onclick: () => setMode('slide') }, '叠着拖');
  const modeSide = el('button', { type: 'button', class: 'atl-segbtn', 'aria-pressed': 'false', onclick: () => setMode('side') }, '并排');
  const close = el('button', { type: 'button', class: 'atl-chip', onclick: () => onClose?.() }, '不比了');
  const bar = el('div', { class: 'atl-cmp-bar' }, labelA, el('span', { class: 'atl-segmented' }, modeSlide, modeSide), labelB, close);
  const hint = el('p', { class: 'atl-cmp-hint' }, '点左边版本栏换另一版');
  const root = el('div', { class: 'atl-compare', hidden: true }, bar, slider, side, hint);
  let pos = 50;

  function setPos(pct) {
    pos = Math.max(0, Math.min(100, pct));
    imgA.style.clipPath = `inset(0 ${100 - pos}% 0 0)`;
    handle.style.left = `${pos}%`;
  }
  function setMode(mode) {
    root.dataset.mode = mode;
    modeSlide.setAttribute('aria-pressed', String(mode === 'slide'));
    modeSide.setAttribute('aria-pressed', String(mode === 'side'));
  }
  let dragging = false;
  const move = (e) => {
    const r = slider.getBoundingClientRect();
    if (r.width) setPos(((e.clientX - r.left) / r.width) * 100);
  };
  slider.addEventListener('pointerdown', (e) => { dragging = true; slider.setPointerCapture?.(e.pointerId); move(e); });
  slider.addEventListener('pointermove', (e) => { if (dragging) move(e); });
  slider.addEventListener('pointerup', () => { dragging = false; });
  slider.addEventListener('pointercancel', () => { dragging = false; });
  setMode('slide');
  setPos(50);

  return {
    root,
    show(a, b) {
      // a / b：{ url, label }
      imgA.src = a.url; sideA.src = a.url;
      imgB.src = b.url; sideB.src = b.url;
      labelA.textContent = a.label;
      labelB.textContent = b.label;
      root.hidden = false;
    },
    hide() { root.hidden = true; },
    get open() { return !root.hidden; },
  };
}

/** 素材：每段旁边一个「素材」，点开列出这一段的预置和自己存的，点一条插进去；也能把这一段存成素材。 */
export function createMaterialPicker({ onInsert }) {
  const list = el('div', { class: 'atl-mat-list', role: 'listbox' });
  const nameInput = el('input', { class: 'atl-mat-name', placeholder: '起个名字', maxlength: '40', 'aria-label': '素材名' });
  const saveBtn = el('button', { type: 'button', class: 'atl-chip', onclick: () => saveCurrent() }, '把这一段存成素材');
  const pop = el('div', { class: 'atl-mat-pop', hidden: true, role: 'dialog', 'aria-label': '素材' },
    list, el('div', { class: 'atl-mat-save' }, nameInput, saveBtn));
  let materials = null;
  let segment = '';
  let getText = () => '';

  async function load(force = false) {
    if (materials && !force) return materials;
    try {
      materials = (await api('/api/atelier/materials')).materials || [];
    } catch (err) {
      materials = [];
      toast(err?.message || '素材读不到', 'error');
    }
    return materials;
  }

  function paint() {
    const mine = (materials || []).filter((m) => m.segment === segment);
    list.replaceChildren(...(mine.length ? mine.map((m) => el('div', { class: 'atl-mat-item', role: 'option' },
      el('button', { type: 'button', class: 'atl-mat-pick', title: m.body, onclick: () => pick(m) },
        el('b', {}, m.name), m.preset ? el('small', {}, '预置') : null, el('span', {}, m.body)),
      m.preset ? null : el('button', { type: 'button', class: 'atl-ref-x', 'aria-label': '删掉这条素材', onclick: () => remove(m) }, '×')))
      : [el('p', { class: 'atl-mat-empty' }, '这一段还没有素材')]));
  }

  function pick(m) {
    onInsert?.(segment, m.body);
    if (!m.preset) void post(`/api/atelier/materials/${m.id}/used`, {}).catch(() => {});
    close();
  }

  async function remove(m) {
    try {
      await api(`/api/atelier/materials/${m.id}`, { method: 'DELETE' });
      materials = materials.filter((x) => x !== m);
      paint();
    } catch (err) {
      toast(err?.message || '没删掉', 'error');
    }
  }

  async function saveCurrent() {
    const body = getText().trim();
    if (!body) { toast('这一段是空的', 'error'); return; }
    try {
      const saved = await post('/api/atelier/materials', { segment, name: nameInput.value.trim(), body });
      materials = [...(materials || []), saved];
      nameInput.value = '';
      paint();
      toast('存好了');
    } catch (err) {
      toast(err?.message || '没存上', 'error');
    }
  }

  function close() { pop.hidden = true; }

  document.addEventListener('pointerdown', (e) => {
    if (pop.hidden) return;
    if (pop.contains(e.target) || e.target.closest?.('.atl-mat-btn')) return;
    // 点说话钮时别先关弹层，交给外壳护稿（）
    if (e.target.closest?.('.sp-chat-toggle')) return;
    close();
  });

  return {
    pop,
    async openFor(seg, anchor, textGetter) {
      if (!pop.hidden && segment === seg) { close(); return; }
      segment = seg;
      getText = textGetter;
      await load();
      paint();
      anchor.after(pop);
      pop.hidden = false;
    },
    /** 夹具：打开素材弹层并填名（） */
    forceNameForTest(name = '夹具素材名') {
      nameInput.value = String(name || '夹具素材名');
      if (!pop.isConnected) document.body.append(pop);
      pop.hidden = false;
      nameInput.focus();
      nameInput.select?.();
    },
    nameValueForTest: () => nameInput.value || '',
    close,
    get open() { return !pop.hidden; },
  };
}
