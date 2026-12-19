// 设置 · 「数据与连接」分页（邮箱连接 + 谷歌相册 + 数据源健康 + 折叠的额度采集 Key；彻底取代重复的「信息流」）
import { el, api, post, clock, toast, confirmDialog } from '../lib.js';
import { renderHerSources } from './her-sources.js';
import { renderBooksSection } from './settings-books.js';

function ageText(iso) {
  const m = Math.round((Date.now() - new Date(iso)) / 60000);
  return m < 1 ? '刚刚' : m < 60 ? `${m} 分钟前` : m < 1440 ? `${Math.round(m / 60)} 小时前` : `${Math.round(m / 1440)} 天前`;
}

const MAIL_COLOR_CHOICES = [
  { id: 'amber', label: '琥珀' },
  { id: 'sky', label: '天蓝' },
  { id: 'emerald', label: '翠绿' },
  { id: 'violet', label: '紫罗兰' },
  { id: 'rose', label: '玫瑰' },
  { id: 'teal', label: '青碧' },
];

function mailAccountRow(a, multi, reload) {
  const gaps = [];
  if (!a.can_send) gaps.push('只读');
  if (a.kind === 'gmail' && !a.can_modify) gaps.push('不能归档删除');
  if (a.kind === 'gmail' && !a.calendar) gaps.push('无日历权限');
  const needsReauth = a.kind === 'gmail' && (a.needs_reauth || !a.can_send || !a.can_modify || !a.calendar);

  const subParts = [
    a.provider,
    a.last_sync ? `同步于 ${clock(a.last_sync)}` : '待同步',
    `收了 ${a.messages} 封`,
    gaps.length ? `缺少：${gaps.join('、')}` : '',
  ].filter(Boolean);

  const labelIn = el('input', {
    type: 'text',
    class: 'sp-set-input',
    maxlength: '12',
    value: a.display_label || '',
    placeholder: a.badge_label || '短标签（如 学校 / 主）',
    'aria-label': `${a.email} 展示短标签`,
  });
  const colorSel = el('select', { class: 'sp-set-input', 'aria-label': `${a.email} 色标` },
    ...MAIL_COLOR_CHOICES.map((c) => el('option', { value: c.id }, c.label)));
  colorSel.value = a.color_tag || 'amber';
  const metaBtn = el('button', { type: 'submit', class: 'sp-set-pill-btn' }, '保存标签');
  const metaForm = el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      if (metaBtn.disabled) return;
      metaBtn.disabled = true;
      try {
        await post(`/api/mail/accounts/${encodeURIComponent(a.email)}/meta`, {
          display_label: labelIn.value.trim(),
          color_tag: colorSel.value,
        });
        toast('已更新账号标签与色标');
        reload();
      } catch (err) {
        metaBtn.disabled = false;
        toast(err?.message || '更新失败', 'error');
      }
    },
  }, el('div', { class: 'sp-set-grid-3' }, labelIn, colorSel, metaBtn));

  return el('li', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' },
        a.badge_label ? el('span', { class: 'sp-set-tag' }, a.badge_label) : null,
        a.email,
        multi && a.primary ? el('span', { class: 'sp-set-tag is-accent' }, '主邮箱') : null,
        a.needs_reauth ? el('span', { class: 'sp-set-tag is-bad' }, '授权失效') : null,
        a.last_error ? el('span', { class: 'sp-set-tag is-bad', title: a.last_error }, '同步异常') : null,
        !a.needs_reauth && gaps.length ? el('span', { class: 'sp-set-tag is-warn' }, '权限不全') : null),
      el('span', { class: 'sp-set-row-sub num' }, subParts.join(' · ')),
      el('details', { class: 'sp-set-fold' },
        el('summary', {}, el('span', {}, '短标签与色标')),
        el('div', { class: 'sp-set-fold-body' }, metaForm))),
    el('div', { class: 'sp-set-row-acts' },
      needsReauth ? el('a', { class: 'sp-set-pill-btn is-accent', href: '/api/connect/gmail/start' }, '重新连接') : null,
      multi && !a.primary ? el('button', {
        type: 'button', class: 'sp-set-pill-btn',
        onclick: async (e) => {
          const btn = e.currentTarget;
          btn.disabled = true;
          try { await post('/api/mail/primary', { email: a.email }); toast('已设为主邮箱'); reload(); }
          catch (err) { btn.disabled = false; toast(err?.message || '设置失败', 'error'); }
        },
      }, '设为主邮箱') : null,
      el('button', {
        type: 'button', class: 'sp-set-pill-btn is-danger',
        onclick: async (e) => {
          const btn = e.currentTarget;
          if (!await confirmDialog(`断开 ${a.email}？`, { detail: '已提取的扣费记录会保留。', confirm: '断开', destructive: true })) return;
          btn.disabled = true;
          try { await post(`/api/mail/accounts/${encodeURIComponent(a.email)}/delete`); toast('已断开邮箱'); reload(); }
          catch (err) { btn.disabled = false; toast(err?.message || '断开失败', 'error'); }
        },
      }, '断开')));
}

function renderImageTrustFold() {
  const body = el('div', { class: 'sp-set-fold-body' }, el('p', { class: 'hint' }, '展开查看自动显示外部图片的发件人名单。'));
  let loaded = false;
  const loadList = async () => {
    try {
      const data = await api('/api/mailbox/image-trust');
      const items = data.senders || [];
      if (!items.length) {
        body.replaceChildren(el('p', { class: 'hint' }, '暂无已信任发件人。默认所有外部邮件图片均经隐私拦截，阅读时可按需开启。'));
        return;
      }
      body.replaceChildren(el('ul', { class: 'sp-set-list' }, ...items.map((it) => el('li', { class: 'sp-set-row' },
        el('div', { class: 'sp-set-row-copy' },
          el('span', { class: 'sp-set-row-title' }, it.sender_key),
          it.created_at ? el('span', { class: 'sp-set-row-sub num' }, `添加于 ${clock(it.created_at)}`) : null),
        el('div', { class: 'sp-set-row-acts' },
          el('button', {
            type: 'button',
            class: 'sp-set-pill-btn is-danger',
            onclick: async (e) => {
              const btn = e.currentTarget;
              btn.disabled = true;
              try {
                await api(`/api/mailbox/image-trust?sender=${encodeURIComponent(it.sender_key)}`, { method: 'DELETE' });
                toast(`已取消信任 ${it.sender_key}`);
                void loadList();
              } catch (err) {
                btn.disabled = false;
                toast(err?.message || '撤销失败', 'error');
              }
            },
          }, '撤销'))))));
    } catch (err) {
      body.replaceChildren(el('p', { class: 'sp-set-err' }, err?.message || '读取失败'));
    }
  };
  const fold = el('details', {
    class: 'sp-set-fold',
    ontoggle: () => {
      if (fold.open && !loaded) { loaded = true; void loadList(); }
    },
  },
    el('summary', {}, el('span', {}, '已信任的外部图片发件人')),
    body);
  return fold;
}

function renderMailSection(j, reload) {
  const accounts = j.accounts || [];
  const multi = accounts.length >= 2;
  const m = j.messages || {};
  const receiptCount = (m.done || 0) + (m.skip || 0) + (m.new || 0) + (m.failed || 0);

  const cid = el('input', { type: 'text', class: 'sp-set-input', value: j.client_id || '', placeholder: 'xxx.apps.googleusercontent.com', autocomplete: 'off' });
  const sec = el('input', { type: 'password', class: 'sp-set-input', autocomplete: 'new-password', placeholder: j.has_secret ? '已存，不改留空' : '客户端密钥' });
  const omsg = el('span', { class: 'sp-set-msg' });
  const oauthSaveBtn = el('button', { class: 'btn quiet', type: 'submit' }, '保存凭证');
  const oauthForm = el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      if (oauthSaveBtn.disabled) return;
      oauthSaveBtn.disabled = true;
      omsg.textContent = '保存中…';
      try { await post('/api/mail/config', { client_id: cid.value, client_secret: sec.value }); toast('已保存凭证'); reload(); }
      catch (err) { omsg.textContent = err?.message || '保存失败'; }
      finally { oauthSaveBtn.disabled = false; }
    },
  },
    el('div', { class: 'sp-set-grid-2' },
      el('label', { class: 'sp-set-field' }, el('span', { class: 'sp-set-label' }, 'Google OAuth 客户端 ID'), cid),
      el('label', { class: 'sp-set-field' }, el('span', { class: 'sp-set-label' }, '客户端密钥'), sec)),
    el('p', { class: 'hint' }, '回调 URI：', el('code', {}, j.redirect_uri || '')),
    el('div', { class: 'sp-set-actions' }, oauthSaveBtn, omsg));

  const providers = j.imap_providers || [{ id: 'custom', label: '自定义 IMAP', how: '' }];
  const prov = el('select', { class: 'sp-set-input' }, ...providers.map((p) => el('option', { value: p.id }, p.label)));
  const how = el('p', { class: 'hint' }, providers[0]?.how || '');
  const addr = el('input', { type: 'email', class: 'sp-set-input', placeholder: '邮箱地址', autocomplete: 'off' });
  const code = el('input', { type: 'password', class: 'sp-set-input', placeholder: '授权码 / 应用专用密码', autocomplete: 'new-password' });
  const host = el('input', { type: 'text', class: 'sp-set-input', placeholder: 'imap.example.com', hidden: true });
  const port = el('input', { type: 'number', class: 'sp-set-input num', value: '993', hidden: true });
  prov.addEventListener('change', () => {
    const p = providers.find((x) => x.id === prov.value) || providers[0];
    how.textContent = p?.how || '';
    host.hidden = port.hidden = p?.id !== 'custom';
  });
  const imsg = el('span', { class: 'sp-set-msg' });
  const imapSubmitBtn = el('button', { class: 'btn quiet', type: 'submit' }, '添加邮箱');
  const imapForm = el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      if (imapSubmitBtn.disabled) return;
      imapSubmitBtn.disabled = true;
      imsg.textContent = '验证中…';
      try {
        const r = await post('/api/mail/imap', { provider: prov.value, email: addr.value, password: code.value, host: host.value, port: Number(port.value) || 993 });
        toast(`已连接 ${r.email}`);
        addr.value = '';
        code.value = '';
        reload();
      } catch (err) { imsg.textContent = err?.message || '连接失败'; }
      finally { imapSubmitBtn.disabled = false; }
    },
  },
    el('div', { class: 'sp-set-grid-3' }, prov, addr, code),
    el('div', { class: 'sp-set-grid-2' }, host, port),
    how,
    el('div', { class: 'sp-set-actions' }, imapSubmitBtn, imsg));

  return el('section', { class: 'sp-set-sec' },
    el('div', { class: 'sp-set-sec-head' },
      el('h2', {}, '邮箱连接'),
      accounts.length ? el('span', { class: 'sp-set-count num' }, `${accounts.length} 个`) : null),
    accounts.length
      ? el('ul', { class: 'sp-set-list' }, ...accounts.map((a) => mailAccountRow(a, multi, reload)))
      : el('p', { class: 'hint' }, '还没连邮箱。连上后可收发信并自动识别账单扣费。'),
    el('div', { class: 'sp-set-actions' },
      j.client_id && j.has_secret ? el('a', { class: 'btn', href: '/api/connect/gmail/start' }, accounts.length ? '添加 Gmail' : '连接 Gmail') : null,
      accounts.length ? el('button', {
        class: 'btn quiet', type: 'button',
        onclick: async (e) => {
          const b = e.currentTarget;
          b.disabled = true;
          b.textContent = '同步中…';
          try { await post('/api/mail/sync'); toast('已触发同步'); }
          catch (err) { toast(err?.message || '同步失败', 'error'); }
          finally { b.disabled = false; b.textContent = '立即同步'; }
        },
      }, '立即同步') : null,
      accounts.length ? el('span', { class: 'sp-set-msg num' }, `收据 ${receiptCount} 封 · 扣费 ${j.charges || 0} 笔`) : null),
    el('div', { class: 'sp-set-folds' },
      el('details', { class: 'sp-set-fold', open: !j.client_id || null },
        el('summary', {}, el('span', {}, 'Gmail OAuth 凭证')),
        el('div', { class: 'sp-set-fold-body' }, oauthForm)),
      el('details', { class: 'sp-set-fold' },
        el('summary', {}, el('span', {}, '添加其他邮箱（QQ、163、iCloud、IMAP）')),
        el('div', { class: 'sp-set-fold-body' }, imapForm)),
      renderImageTrustFold()));
}

function renderGphotosSection() {
  const status = el('span', { class: 'sp-set-row-sub' }, '读取中…');
  const acts = el('div', { class: 'sp-set-row-acts' });
  const refresh = async () => {
    try {
      const st = await api('/api/connect/gphotos');
      if (st.connected) {
        status.textContent = st.walls_migrated ? `已连 · 壁纸已迁 ${st.walls_migrated} 张` : '已连 · 尚未迁壁纸';
        acts.replaceChildren(el('button', {
          type: 'button', class: 'sp-set-pill-btn is-danger',
          onclick: async (e) => {
            if (!await confirmDialog('确定断开谷歌相册连接？断开后需重新授权才能同步壁纸。', { confirm: '断开', destructive: true })) return;
            const btn = e.currentTarget;
            btn.disabled = true;
            try { await api('/api/connect/gphotos', { method: 'DELETE' }); toast('已断开谷歌相册'); refresh(); }
            catch (err) { toast(err?.message || '没断开', 'error'); btn.disabled = false; }
          },
        }, '断开'));
      } else {
        status.textContent = '还没连 · 壁纸和生成画作可存进谷歌相册';
        acts.replaceChildren(el('a', { href: '/api/connect/gphotos/start', class: 'sp-set-pill-btn' }, '连接谷歌相册'));
      }
    } catch {
      status.textContent = '读不到连接状态';
      acts.replaceChildren(el('a', { href: '/api/connect/gphotos/start', class: 'sp-set-pill-btn' }, '连接谷歌相册'));
    }
  };
  refresh();
  return el('section', { class: 'sp-set-sec' },
    el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '图片存储')),
    el('div', { class: 'sp-set-row' },
      el('div', { class: 'sp-set-row-copy' }, el('span', { class: 'sp-set-row-title' }, '谷歌相册'), status),
      acts));
}

function renderQuotaFold(qdata, reload) {
  const needsKey = (qdata.sources || []).filter((s) => s.needs_key);
  const filled = needsKey.filter((s) => s.has_key).length;
  const rows = needsKey.map((s) => {
    const input = el('input', {
      type: 'password', class: 'sp-set-input', autocomplete: 'new-password',
      placeholder: s.has_key ? `已存（尾号 ${s.key_tail}），换新粘贴` : `粘贴 ${s.label} Key`,
    });
    const saveBtn = el('button', { class: 'sp-set-pill-btn', type: 'submit' }, '保存');
    const clearBtn = s.has_key ? el('button', {
      class: 'sp-set-pill-btn is-danger', type: 'button',
      onclick: async () => {
        if (!await confirmDialog(`删掉 ${s.label} 的余额查询 Key？`, { confirm: '删掉', destructive: true })) return;
        try { await post('/api/quotas/keys', { provider: s.source, clear: true }); toast('已删掉'); reload(); }
        catch (err) { toast(err?.message || '删不掉', 'error'); }
      },
    }, '删掉') : null;
    const sub = [
      s.where ? `在 ${s.where} 获取` : '',
      s.run ? (s.run.ok ? `上次 ${ageText(s.run.collected_at)} 采到 ${s.run.items} 项` : `上次失败：${s.run.error}`) : '',
    ].filter(Boolean).join(' · ');
    return el('form', {
      class: 'sp-set-quota-row',
      onsubmit: async (e) => {
        e.preventDefault();
        if (!input.value.trim()) { input.focus(); return; }
        saveBtn.disabled = true;
        try { await post('/api/quotas/keys', { provider: s.source, api_key: input.value.trim() }); toast(`已保存 ${s.label}`); reload(); }
        catch (err) { saveBtn.disabled = false; toast(err?.message || '保存失败', 'error'); }
      },
    },
      el('div', { class: 'sp-set-row-copy' },
        el('span', { class: 'sp-set-row-title' }, s.label, s.has_key ? el('span', { class: 'sp-set-tag is-ok' }, '已连') : null),
        sub ? el('span', { class: 'sp-set-row-sub num' }, sub) : null),
      el('div', { class: 'sp-set-quota-ctrl' }, input, saveBtn, clearBtn));
  });

  return el('details', { class: 'sp-set-fold' },
    el('summary', {},
      el('span', {}, '模型 API 余额采集 Key'),
      el('span', { class: 'sp-set-fold-meta num' }, `${filled}/${needsKey.length} 已填`)),
    el('div', { class: 'sp-set-fold-body' },
      el('p', { class: 'hint' }, '填了 Key 的每 30 分钟查一次余额，结果见「机器」页；建议单独建只查余额的 Key。订阅账号额度由 Mac mini 自动同步。'),
      rows.length ? el('div', { class: 'sp-set-quota-list' }, ...rows) : el('p', { class: 'hint' }, '暂无需要手工填 Key 的余额源。')));
}

function renderArchiveExportSection() {
  const status = el('span', { class: 'sp-set-row-sub' }, '含日页手账、原话、日记、经历、人与约定及个人流水，解压后双击即可离线翻阅');
  const exportBtn = el('button', {
    type: 'button',
    class: 'btn quiet',
    onclick: async (e) => {
      const btn = e.currentTarget;
      if (btn.disabled) return;
      btn.disabled = true;
      const orig = btn.textContent;
      btn.textContent = '打包中…';
      try {
        const resp = await fetch('/api/archive/export', { credentials: 'same-origin' });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || err.error || `导出未成功 (${resp.status})`);
        }
        const blob = await resp.blob();
        const disp = resp.headers.get('content-disposition') || '';
        const fname = (disp.match(/filename="([^"]+)"/) || [])[1] || 'hakoniwa-archive.zip';
        const url = URL.createObjectURL(blob);
        const a = el('a', { href: url, download: fname });
        document.body.append(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
        toast('离线归档包已开始下载');
      } catch (err) {
        toast(err?.message || '归档导出失败', 'error');
      } finally {
        btn.disabled = false;
        btn.textContent = orig;
      }
    },
  }, '导出离线归档包');

  return el('section', { class: 'sp-set-sec', 'data-archive-export': '1' },
    el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '个人记忆归档')),
    el('div', { class: 'sp-set-row' },
      el('div', { class: 'sp-set-row-copy' },
        el('span', { class: 'sp-set-row-title' }, '日页与记忆离线备份'),
        status),
      el('div', { class: 'sp-set-row-acts' }, exportBtn)));
}

export function createConnectionsPanel({ sourcesNode = null } = {}) {
  const host = el('div', { class: 'sp-set-stack' });
  const mailWrap = el('div', {}, el('p', { class: 'sp-set-loading' }, '读取邮箱连接…'));
  const gphotosSec = renderGphotosSection();
  const booksSec = renderBooksSection();
  const archiveSec = renderArchiveExportSection();
  const sourcesSec = el('section', { class: 'sp-set-sec' }, sourcesNode || renderHerSources({ heading: '数据源健康', collapseAfter: 6 }));
  const quotaWrap = el('div', {});
  host.append(mailWrap, gphotosSec, booksSec, archiveSec, sourcesSec, quotaWrap);

  const loadMail = async () => {
    try { mailWrap.replaceChildren(renderMailSection(await api('/api/mail'), loadMail)); }
    catch (err) {
      mailWrap.replaceChildren(
        el('div', { class: 'sp-set-actions' },
          el('p', { class: 'sp-set-err' }, `邮箱读不到：${err?.message || '网络异常'}`),
          el('button', { type: 'button', class: 'btn quiet', onclick: () => void loadMail() }, '重试')),
      );
    }
  };
  const loadQuotas = async () => {
    try { quotaWrap.replaceChildren(renderQuotaFold(await api('/api/quotas/keys'), loadQuotas)); }
    catch { quotaWrap.replaceChildren(); }
  };

  return {
    node: host,
    load: () => Promise.all([loadMail(), loadQuotas()]),
  };
}
