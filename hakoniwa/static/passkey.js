// 通行密钥（WebAuthn）的浏览器这一半：服务端给的 options 是 JSON（二进制字段是 base64url），交回去的凭据也转成 JSON。
import { api } from './lib.js';

const b64urlToBuf = (s) => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4)), (c) => c.charCodeAt(0)).buffer;
const bufToB64url = (b) => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

function creationOptions(o) {
  if (window.PublicKeyCredential?.parseCreationOptionsFromJSON) return PublicKeyCredential.parseCreationOptionsFromJSON(o);
  return { ...o, challenge: b64urlToBuf(o.challenge), user: { ...o.user, id: b64urlToBuf(o.user.id) },
    excludeCredentials: (o.excludeCredentials || []).map((c) => ({ ...c, id: b64urlToBuf(c.id) })) };
}
function requestOptions(o) {
  if (window.PublicKeyCredential?.parseRequestOptionsFromJSON) return PublicKeyCredential.parseRequestOptionsFromJSON(o);
  return { ...o, challenge: b64urlToBuf(o.challenge), allowCredentials: (o.allowCredentials || []).map((c) => ({ ...c, id: b64urlToBuf(c.id) })) };
}
function credentialJSON(c) {
  if (typeof c.toJSON === 'function') return c.toJSON();
  const r = c.response;
  const response = { clientDataJSON: bufToB64url(r.clientDataJSON) };
  if (r.attestationObject) { response.attestationObject = bufToB64url(r.attestationObject); response.transports = r.getTransports ? r.getTransports() : []; }
  if (r.authenticatorData) { response.authenticatorData = bufToB64url(r.authenticatorData); response.signature = bufToB64url(r.signature); if (r.userHandle) response.userHandle = bufToB64url(r.userHandle); }
  return { id: c.id, rawId: bufToB64url(c.rawId), type: c.type, response, clientExtensionResults: c.getClientExtensionResults ? c.getClientExtensionResults() : {}, authenticatorAttachment: c.authenticatorAttachment || null };
}

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

export const supported = () => !!window.PublicKeyCredential;

export async function register(invite, name) {
  const { challenge_id, options } = await post('/api/auth/register/options', invite ? { invite } : {});
  const cred = await navigator.credentials.create({ publicKey: creationOptions(options) });
  if (!cred) throw new Error('没有生成通行密钥');
  await post('/api/auth/register/verify', { challenge_id, credential: credentialJSON(cred), name });
}

export async function login() {
  const { challenge_id, options } = await post('/api/auth/login/options');
  const cred = await navigator.credentials.get({ publicKey: requestOptions(options) });
  if (!cred) throw new Error('没有选通行密钥');
  await post('/api/auth/login/verify', { challenge_id, credential: credentialJSON(cred) });
}

export const logout = () => post('/api/auth/logout');

export function deviceName() {
  const ua = navigator.userAgent;
  const os = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android' : /Mac/.test(ua) ? 'Mac' : /Windows/.test(ua) ? 'Windows' : '设备';
  const br = /Edg\//.test(ua) ? 'Edge' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : /Firefox\//.test(ua) ? 'Firefox' : '';
  return [os, br].filter(Boolean).join(' · ');
}
