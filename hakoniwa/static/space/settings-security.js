// 设置 · 「设备与安全」分页（通行密钥与设备 + 两行对齐的 API Key 管理 + 折叠审计）
import { el, api, post, clock, toast, confirmDialog } from '../lib.js';
import { logout } from '../passkey.js';

function copyBtn(text, label = '复制') {
  return el('button', {
    class: 'sp-set-pill-btn', type: 'button',
    onclick: async () => {
      try { await navigator.clipboard.writeText(text); toast('已复制'); }
      catch { toast('请手动选中复制'); }
    },
  }, label);
}

function renderPasskeysSection(j, reload) {
  const passkeys = j.passkeys || [];
  const codeBox = el('div', { class: 'sp-set-secret-box', hidden: true });
  const inviteBtn = el('button', {
    class: 'btn', type: 'button',
    onclick: async () => {
      inviteBtn.disabled = true;
      try {
        const r = await post('/api/auth/invite');
        codeBox.hidden = false;
        codeBox.replaceChildren(
          el('div', { class: 'sp-set-secret-line' }, el('code', { class: 'num' }, r.code), copyBtn(r.code, '复制邀请码')),
          el('p', { class: 'hint' }, `${r.minutes} 分钟内有效，使用一次后失效。`),
        );
        toast('已生成邀请码');
      } catch (e) {
        codeBox.hidden = false;
        codeBox.textContent = e?.message || '生成失败';
      } finally {
        inviteBtn.disabled = false;
      }
    },
  }, '生成新设备邀请码');

  const rows = passkeys.map((p) => el('li', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' },
        p.name,
        p.this_device ? el('span', { class: 'sp-set-tag is-accent' }, '这台') : null,
        p.stale ? el('span', { class: 'sp-set-tag is-warn', title: '旧域名时登记，已无法使用' }, '旧域名已失效') : null),
      el('span', { class: 'sp-set-row-sub num' }, [
        `登记于 ${clock(p.created_at)}`,
        p.last_used_at ? `最近登录 ${clock(p.last_used_at)}` : '未登录过',
        `${p.sessions} 会话`,
      ].join(' · '))),
    el('div', { class: 'sp-set-row-acts' },
      passkeys.length > 1 ? el('button', {
        type: 'button', class: 'sp-set-pill-btn is-danger',
        onclick: async (e) => {
          const btn = e.currentTarget;
          if (!await confirmDialog(`移除设备「${p.name}」？`, { confirm: '移除', destructive: true })) return;
          btn.disabled = true;
          try { await post(`/api/auth/passkeys/${p.id}/delete`); toast('已移除设备'); reload(); }
          catch (err) { btn.disabled = false; toast(err?.message || '移除失败', 'error'); }
        },
      }, '移除') : null)));

  return el('section', { class: 'sp-set-sec' },
    el('div', { class: 'sp-set-sec-head' },
      el('h2', {}, '通行密钥与信任设备'),
      el('span', { class: 'sp-set-count num' }, `${passkeys.length} 台`)),
    el('ul', { class: 'sp-set-list' }, ...rows),
    el('div', { class: 'sp-set-actions' },
      inviteBtn,
      el('button', {
        class: 'btn quiet', type: 'button',
        onclick: async () => { await logout(); location.hash = '#/space'; location.reload(); },
      }, '退出当前设备')),
    codeBox);
}

function renderKeysSection(kdata, reload, secretState = { key: '' }) {
  const keys = kdata.keys || [];
  const audit = kdata.audit || [];
  const activeCount = keys.filter((k) => !k.revoked_at).length;

  const createBox = el('div', { class: 'sp-set-editor', hidden: true });
  const nameIn = el('input', { type: 'text', class: 'sp-set-input', placeholder: '名称，如 alice、shortcut', autocomplete: 'off' });
  const noteIn = el('input', { type: 'text', class: 'sp-set-input', placeholder: '用途备注（可选）', autocomplete: 'off' });
  const scopeState = { read: true, write: false, sealed: false, mail: false };
  const scopeLabels = [['read', '只读'], ['write', '写入'], ['sealed', '私密域'], ['mail', '邮箱与拟稿']];
  const scopeBar = el('div', { class: 'sp-set-scope-pills' }, ...scopeLabels.map(([k, label]) => {
    const b = el('button', {
      type: 'button',
      class: `sp-set-pill-btn${scopeState[k] ? ' is-accent' : ''}`,
      'aria-pressed': String(scopeState[k]),
      onclick: () => {
        scopeState[k] = !scopeState[k];
        b.classList.toggle('is-accent', scopeState[k]);
        b.setAttribute('aria-pressed', String(scopeState[k]));
      },
    }, label);
    return b;
  }));
  const outBox = el('div', { class: 'sp-set-secret-box', hidden: !secretState.key });
  if (secretState.key) {
    outBox.replaceChildren(
      el('div', { class: 'sp-set-secret-line' }, el('code', { class: 'num' }, secretState.key), copyBtn(secretState.key, '复制 Key')),
      el('p', { class: 'hint' }, '明文仅显示一次，请妥善保存。'),
    );
    createBox.hidden = false;
  }
  createBox.append(el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      const scopes = Object.entries(scopeState).filter(([, v]) => v).map(([k]) => k);
      try {
        const r = await post('/api/keys', { name: nameIn.value.trim(), scopes, note: noteIn.value.trim() });
        secretState.key = r.key || '';
        outBox.hidden = false;
        outBox.replaceChildren(
          el('div', { class: 'sp-set-secret-line' }, el('code', { class: 'num' }, r.key), copyBtn(r.key, '复制 Key')),
          el('p', { class: 'hint' }, '明文仅显示一次，请妥善保存。'),
        );
        toast('已签发新 Key');
        nameIn.value = '';
        noteIn.value = '';
        reload();
      } catch (err) {
        outBox.hidden = false;
        outBox.textContent = err?.message || '签发失败';
      }
    },
  },
    el('div', { class: 'sp-set-grid-2' }, nameIn, noteIn),
    scopeBar,
    el('div', { class: 'sp-set-actions' },
      el('button', { type: 'submit', class: 'btn quiet' }, '确认签发'),
      el('button', { type: 'button', class: 'btn quiet', onclick: () => { secretState.key = ''; createBox.hidden = true; } }, '收起')),
    outBox));

  const list = keys.length
    ? el('ul', { class: 'sp-set-list' }, ...keys.map((k) => {
      const hasMail = (k.scopes || []).includes('mail');
      const subParts = [
        k.note || '',
        k.revoked_at ? '已吊销' : clock(k.created_at),
      ].filter(Boolean);
      return el('li', { class: `sp-set-row${k.revoked_at ? ' is-revoked' : ''}` },
        el('div', { class: 'sp-set-row-copy' },
          el('span', { class: 'sp-set-row-title num' },
            `hk_${k.name}_…`,
            el('span', { class: 'sp-set-tag' }, (k.scopes || []).join(' + '))),
          el('span', { class: 'sp-set-row-sub' }, subParts.join(' · '))),
        !k.revoked_at ? el('div', { class: 'sp-set-row-acts' },
          el('button', {
            type: 'button', class: 'sp-set-pill-btn',
            onclick: async (e) => {
              const btn = e.currentTarget;
              if (!hasMail && !await confirmDialog(`允许 hk_${k.name}_… 看邮箱？`, { detail: '可读邮件并拟稿，发信仍需你点击发送。', confirm: '允许' })) return;
              btn.disabled = true;
              const scopes = hasMail ? k.scopes.filter((x) => x !== 'mail') : [...k.scopes, 'mail'];
              try { await post(`/api/keys/${k.id}/scopes`, { scopes }); toast(hasMail ? '已收回邮箱权限' : '已开启邮箱权限'); reload(); }
              catch (err) { btn.disabled = false; toast(err?.message || '操作失败', 'error'); }
            },
          }, hasMail ? '收回邮箱' : '允许邮箱'),
          el('button', {
            type: 'button', class: 'sp-set-pill-btn is-danger',
            onclick: async (e) => {
              const btn = e.currentTarget;
              if (!await confirmDialog(`吊销 hk_${k.name}_…？`, { confirm: '吊销', destructive: true })) return;
              btn.disabled = true;
              try {
                await post(`/api/keys/${k.id}/revoke`);
                toast('已吊销 Key');
                reload();
              } catch (err) {
                btn.disabled = false;
                toast(err?.message || '吊销失败', 'error');
              }
            },
          }, '吊销')) : null);
    }))
    : el('p', { class: 'hint' }, '暂无 API Key。');

  const auditFold = audit.length ? el('details', { class: 'sp-set-fold' },
    el('summary', {}, el('span', {}, '最近访问审计'), el('span', { class: 'sp-set-fold-meta num' }, `${audit.length} 条`)),
    el('div', { class: 'sp-set-fold-body' },
      el('ul', { class: 'sp-set-list' }, ...audit.map((a) => el('li', { class: 'sp-set-row' },
        el('span', { class: 'sp-set-row-title' },
          el('span', { class: 'sp-set-tag' }, a.actor),
          a.action,
          !a.ok ? el('span', { class: 'sp-set-tag is-bad' }, '失败') : null),
        el('span', { class: 'sp-set-row-sub num' }, clock(a.at))))))) : null;

  return el('section', { class: 'sp-set-sec' },
    el('div', { class: 'sp-set-sec-head' },
      el('h2', {}, 'API Key 与访问授权'),
      el('span', { class: 'sp-set-count num' }, `${activeCount} 把有效`),
      el('button', { type: 'button', class: 'sp-set-pill-btn sp-set-head-act', onclick: () => { createBox.hidden = !createBox.hidden; if (!createBox.hidden) nameIn.focus(); } }, '+ 签发新 Key')),
    createBox,
    list,
    auditFold);
}

function renderVaultSection(vdata, reload) {
  const items = vdata?.items || [];
  const createBox = el('div', { class: 'sp-set-editor', hidden: true });
  const nameIn = el('input', { type: 'text', class: 'sp-set-input num', placeholder: '标识，如 GITHUB_TOKEN', autocomplete: 'off', spellcheck: false });
  const labelIn = el('input', { type: 'text', class: 'sp-set-input', placeholder: '说明名称（可选），如 GitHub 令牌', autocomplete: 'off' });
  const valIn = el('input', {
    type: 'password', class: 'sp-set-input num', placeholder: '粘贴密钥明文（加密保存，之后不再展示）',
    autocomplete: 'new-password', spellcheck: false, 'data-1p-ignore': 'true', 'data-lpignore': 'true',
  });
  const errBox = el('p', { class: 'sp-set-err', hidden: true });
  createBox.append(el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      errBox.hidden = true;
      const name = nameIn.value.trim();
      const value = valIn.value.trim();
      if (!name || !value) {
        errBox.textContent = '请填好标识和密钥内容';
        errBox.hidden = false;
        return;
      }
      try {
        await post('/api/secrets/vault', { name, label: labelIn.value.trim(), value });
        toast(`已加密存入「${labelIn.value.trim() || name}」`);
        nameIn.value = '';
        labelIn.value = '';
        valIn.value = '';
        createBox.hidden = true;
        reload();
      } catch (err) {
        errBox.textContent = err?.message || '保存失败';
        errBox.hidden = false;
      }
    },
  },
    el('div', { class: 'sp-set-grid-2' }, nameIn, labelIn),
    valIn,
    errBox,
    el('div', { class: 'sp-set-actions' },
      el('button', { type: 'submit', class: 'btn quiet' }, '加密保存'),
      el('button', { type: 'button', class: 'btn quiet', onclick: () => { valIn.value = ''; createBox.hidden = true; } }, '收起'))));

  const list = items.length
    ? el('ul', { class: 'sp-set-list' }, ...items.map((it) => el('li', { class: 'sp-set-row' },
      el('div', { class: 'sp-set-row-copy' },
        el('span', { class: 'sp-set-row-title' },
          it.label || it.name,
          el('span', { class: 'sp-set-tag num' }, it.name)),
        el('span', { class: 'sp-set-row-sub num' }, it.updated_at ? `更新于 ${clock(it.updated_at)} · 密文封存` : '密文封存')),
      el('div', { class: 'sp-set-row-acts' },
        el('button', {
          type: 'button', class: 'sp-set-pill-btn',
          onclick: () => {
            createBox.hidden = false;
            nameIn.value = it.name;
            labelIn.value = it.label || '';
            valIn.value = '';
            valIn.focus();
          },
        }, '更换'),
        el('button', {
          type: 'button', class: 'sp-set-pill-btn is-danger',
          onclick: async (e) => {
            const btn = e.currentTarget;
            if (!await confirmDialog(`从保险箱删除「${it.label || it.name}」？`, { detail: '删除后不可恢复，下次对话需要重新填写。', confirm: '删除', destructive: true })) return;
            btn.disabled = true;
            try {
              await api(`/api/secrets/vault/${encodeURIComponent(it.name)}`, { method: 'DELETE' });
              toast('已从保险箱移除');
              reload();
            } catch (err) {
              btn.disabled = false;
              toast(err?.message || '删除失败', 'error');
            }
          },
        }, '删除')))))
    : el('p', { class: 'hint' }, '保险箱还是空的。在对话里点小锁递交密码时可按需勾选存入，或在这里直接新增。');

  return el('section', { class: 'sp-set-sec' },
    el('div', { class: 'sp-set-sec-head' },
      el('h2', {}, '加密保险箱'),
      el('span', { class: 'sp-set-count num' }, `${items.length} 项`),
      el('button', {
        type: 'button', class: 'sp-set-pill-btn sp-set-head-act',
        onclick: () => {
          createBox.hidden = !createBox.hidden;
          if (!createBox.hidden) nameIn.focus();
        },
      }, '+ 存入密钥')),
    el('p', { class: 'hint' }, '此处仅展示名称与更新时间，绝不回显明文；对话里勾选复用时以一次性临时文件直传，用完即焚。'),
    createBox,
    list);
}

export function createSecurityPanel() {
  const host = el('div', { class: 'sp-set-stack' }, el('p', { class: 'sp-set-loading' }, '读取设备与密钥…'));
  const secretState = { key: '' };

  const load = async () => {
    try {
      const [j, kdata, vdata] = await Promise.all([
        api('/api/auth/passkeys'),
        api('/api/keys').catch(() => ({ keys: [], audit: [] })),
        api('/api/secrets/vault').catch(() => ({ items: [] })),
      ]);
      host.replaceChildren(
        renderPasskeysSection(j, load),
        renderVaultSection(vdata, load),
        renderKeysSection(kdata, load, secretState),
      );
    } catch (err) {
      host.replaceChildren(
        el('p', { class: 'sp-set-err' }, `读不到：${err?.message || '网络异常'}`),
        el('button', { type: 'button', class: 'btn quiet', onclick: load }, '重试'),
      );
    }
  };

  return { node: host, load };
}
