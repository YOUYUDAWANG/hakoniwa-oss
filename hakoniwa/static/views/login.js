// 登录：用通行密钥（Touch ID、Face ID、手机解锁）。第一次用或换新设备时先输邀请码登记一把。
import { el, render } from '../lib.js';
import { supported, login, register, deviceName } from '../passkey.js';

export default function loginView(host, state, done) {
  const msg = el('p', { class: 'error', hidden: true });
  const fail = (e) => { msg.hidden = false; msg.textContent = e.name === 'NotAllowedError' ? '取消了，或者这台设备上没有「箱庭」的通行密钥。' : (e.message || String(e)); };
  const loginBtn = el('button', { class: 'btn', type: 'button', onclick: async () => {
    loginBtn.disabled = true; msg.hidden = true;
    try { await login(); done(); } catch (e) { fail(e); } finally { loginBtn.disabled = false; }
  } }, '用通行密钥登录');
  const code = el('input', { type: 'text', placeholder: '邀请码，比如 K7QM-4XPT', 'aria-label': '邀请码', autocomplete: 'one-time-code', autocapitalize: 'characters' });
  const name = el('input', { type: 'text', value: deviceName(), 'aria-label': '这台设备叫什么', maxlength: '40' });
  const regBtn = el('button', { class: state.has_passkeys ? 'btn quiet' : 'btn', type: 'submit' }, '登记这台设备');
  const form = el('form', { class: 'login-reg', onsubmit: async (e) => {
    e.preventDefault(); regBtn.disabled = true; msg.hidden = true;
    try { await register(code.value.trim(), name.value.trim()); done(); } catch (err) { fail(err); } finally { regBtn.disabled = false; }
  } }, el('label', {}, '邀请码', code), el('label', {}, '设备名', name), regBtn);

  render(host, el('section', { class: 'login' },
    el('div', { class: 'login-crest' },
      el('img', { src: '/static/icon.svg', alt: '', width: 72, height: 72, decoding: 'async' })),
    el('h1', {}, '箱庭 · Hakoniwa'),
    el('p', { class: 'lede' }, '个人数字空间，统一理顺日常、经历轨迹、长远目标、人脉与账本。仅已登记通行密钥的设备可进入。'),
    supported() ? null : el('p', { class: 'error' }, '这个浏览器不支持通行密钥，换 Safari、Chrome 或 Edge 试试。'),
    state.has_passkeys ? el('div', { class: 'login-main' }, loginBtn) : el('p', { class: 'hint' }, '还没有登记过任何设备。先在下面登记第一台。'),
    el('details', { class: 'more', open: !state.has_passkeys }, el('summary', {}, '第一次用，或者换了新设备'),
      el('p', { class: 'hint' }, '在已登录的设备上打开「设置 → 添加设备」拿一张邀请码；一台都没有时，在服务器上运行 hakoniwa invite。邀请码用一次就失效。'),
      form),
    msg));
  if (state.has_passkeys) loginBtn.focus(); else code.focus();
}
