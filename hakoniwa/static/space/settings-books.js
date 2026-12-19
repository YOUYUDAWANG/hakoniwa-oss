// 设置 · 「数据与连接」里的电子书（Z-Library 与微信读书）绑定、扫码、搜书与书单面板
import { el, api, post, clock, toast, confirmDialog } from '../lib.js';

function formatBytes(n) {
  const num = Number(n || 0);
  if (!num) return '';
  if (num < 1024) return `${num} B`;
  if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
  return `${(num / (1024 * 1024)).toFixed(1)} MB`;
}

function wereadBadge(status) {
  if (status === 'sent') return el('span', { class: 'sp-set-tag is-ok' }, '已推微信读书');
  if (status === 'already_existed') return el('span', { class: 'sp-set-tag is-ok' }, '微信读书已有');
  if (status === 'failed') return el('span', { class: 'sp-set-tag is-bad' }, '微信读书未成');
  return el('span', { class: 'sp-set-tag' }, '仅本地');
}

function renderZlibBlock(st, reload) {
  const z = st.zlibrary || {};
  const quotaText = z.quota_known
    ? `今日剩余 ${z.daily_remaining ?? 0}/${z.daily_allowed ?? 0}`
    : (z.connected ? '配额暂不可读' : '');
  const subParts = z.connected
    ? [z.email || z.name || '已登录', z.domain, quotaText, z.error].filter(Boolean)
    : [z.error || '未登录 · 登录后可由小夏或本页直接搜书下载'];

  const acts = el('div', { class: 'sp-set-row-acts' });
  const checkBtn = el('button', {
    type: 'button',
    class: 'sp-set-pill-btn',
    onclick: async () => {
      checkBtn.disabled = true;
      const orig = checkBtn.textContent;
      checkBtn.textContent = '检测中…';
      try {
        const res = await api('/api/books/doctor');
        const list = res.domains || [];
        toast(list.length ? `可用镜像 ${list.length} 个（首个 ${list[0].domain}）` : '暂未探测到可用镜像', list.length ? 'ok' : 'error');
      } catch (err) {
        toast(err?.message || '检测失败', 'error');
      } finally {
        checkBtn.disabled = false;
        checkBtn.textContent = orig;
      }
    },
  }, '测镜像');
  acts.append(checkBtn);

  if (z.connected) {
    acts.append(el('button', {
      type: 'button',
      class: 'sp-set-pill-btn is-danger',
      onclick: async (e) => {
        if (!await confirmDialog('断开 Z-Library 登录？', { detail: '已下载的书会保留。', confirm: '断开', destructive: true })) return;
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          await post('/api/books/zlibrary/logout');
          toast('已断开 Z-Library');
          reload();
        } catch (err) {
          btn.disabled = false;
          toast(err?.message || '断开失败', 'error');
        }
      },
    }, '断开'));
  }

  const emailIn = el('input', { type: 'email', class: 'sp-set-input', placeholder: 'Z-Library 邮箱', autocomplete: 'username' });
  const passIn = el('input', { type: 'password', class: 'sp-set-input', placeholder: '密码（仅发往 Z-Library，不入库）', autocomplete: 'current-password' });
  const domainIn = el('input', { type: 'text', class: 'sp-set-input', placeholder: '镜像域名（留空自动选）', value: z.domain || '', autocomplete: 'off' });
  const msg = el('span', { class: 'sp-set-msg' });
  const loginBtn = el('button', { type: 'submit', class: 'btn quiet' }, '登录 Z-Library');
  const pwdForm = el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      if (loginBtn.disabled) return;
      loginBtn.disabled = true;
      msg.textContent = '登录中…';
      try {
        const res = await post('/api/books/zlibrary/login', {
          email: emailIn.value.trim(),
          password: passIn.value,
          domain: domainIn.value.trim(),
        });
        passIn.value = '';
        toast(`已连接 Z-Library${res.email ? `（${res.email}）` : ''}`);
        reload();
      } catch (err) {
        msg.textContent = err?.message || '登录失败';
      } finally {
        loginBtn.disabled = false;
      }
    },
  },
    el('div', { class: 'sp-set-grid-2' }, emailIn, passIn),
    domainIn,
    el('div', { class: 'sp-set-actions' }, loginBtn, msg));

  const ckIn = el('textarea', {
    class: 'sp-set-input sp-books-cookie',
    placeholder: '粘贴浏览器导出的 Netscape cookies.txt，或 remix_userid=...; remix_userkey=...',
  });
  const ckDom = el('input', { type: 'text', class: 'sp-set-input', placeholder: '对应镜像域名（留空自动选）', value: z.domain || '', autocomplete: 'off' });
  const ckMsg = el('span', { class: 'sp-set-msg' });
  const ckBtn = el('button', { type: 'submit', class: 'btn quiet' }, '导入 Cookie');
  const ckForm = el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      if (ckBtn.disabled) return;
      ckBtn.disabled = true;
      ckMsg.textContent = '导入验证中…';
      try {
        const res = await post('/api/books/zlibrary/login', {
          cookies: ckIn.value,
          domain: ckDom.value.trim(),
        });
        ckIn.value = '';
        toast(`已通过 Cookie 连接 Z-Library${res.email ? `（${res.email}）` : ''}`);
        reload();
      } catch (err) {
        ckMsg.textContent = err?.message || '导入失败';
      } finally {
        ckBtn.disabled = false;
      }
    },
  }, ckIn, ckDom, el('div', { class: 'sp-set-actions' }, ckBtn, ckMsg));

  return el('div', { class: 'sp-books-group' },
    el('div', { class: 'sp-set-row' },
      el('div', { class: 'sp-set-row-copy' },
        el('span', { class: 'sp-set-row-title' },
          'Z-Library',
          z.connected ? el('span', { class: 'sp-set-tag is-ok' }, '已连') : el('span', { class: 'sp-set-tag' }, '未连')),
        el('span', { class: 'sp-set-row-sub num' }, subParts.join(' · '))),
      acts),
    !z.connected ? el('div', { class: 'sp-set-folds' },
      el('details', { class: 'sp-set-fold', open: true },
        el('summary', {}, el('span', {}, '账号密码登录')),
        el('div', { class: 'sp-set-fold-body' }, pwdForm)),
      el('details', { class: 'sp-set-fold' },
        el('summary', {}, el('span', {}, '浏览器 Cookie 导入（密码接口受限时用）')),
        el('div', { class: 'sp-set-fold-body' }, ckForm))) : null);
}


function renderWeReadBlock(st, reload, host) {
  const w = st.weread || {};
  const qrArea = el('div', { hidden: true });
  let pollTimer = null;
  let activeSid = '';

  const stopPoll = () => {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  };

  const cancelLogin = async () => {
    stopPoll();
    const sid = activeSid;
    activeSid = '';
    qrArea.replaceChildren();
    qrArea.hidden = true;
    if (sid) {
      try { await post(`/api/books/weread/login/${encodeURIComponent(sid)}/cancel`); }
      catch { /* 忽略清理异常 */ }
    }
  };

  const startLogin = async (btn) => {
    await cancelLogin();
    if (btn) btn.disabled = true;
    qrArea.hidden = false;
    qrArea.replaceChildren(el('p', { class: 'sp-set-loading' }, '正在获取微信读书登录二维码…'));
    try {
      const res = await post('/api/books/weread/login');
      activeSid = res.session_id || '';
      const qrImg = el('img', {
        src: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(res.qr_svg || '')}`,
        alt: '微信读书登录二维码',
        width: '156',
        height: '156',
      });
      const hint = el('span', { class: 'sp-set-row-title' }, '用手机微信扫一扫');
      const sub = el('span', { class: 'sp-set-row-sub' }, '扫码并在手机确认后会自动完成绑定');
      const refreshBtn = el('button', { type: 'button', class: 'sp-set-pill-btn', onclick: () => void startLogin(refreshBtn) }, '换一张');
      const cancelBtn = el('button', { type: 'button', class: 'sp-set-pill-btn', onclick: () => void cancelLogin() }, '取消');
      qrArea.replaceChildren(el('div', { class: 'sp-books-qr-box' },
        el('div', { class: 'sp-books-qr-frame' }, qrImg),
        el('div', { class: 'sp-books-qr-meta' },
          hint,
          sub,
          el('div', { class: 'sp-set-actions' }, refreshBtn, cancelBtn))));

      const poll = async () => {
        if (!activeSid || !host.isConnected) {
          stopPoll();
          return;
        }
        try {
          const p = await api(`/api/books/weread/login/${encodeURIComponent(activeSid)}`);
          if (!activeSid) return;
          if (p.status === 'scanned') {
            hint.textContent = '已扫码，请在手机确认';
            sub.textContent = '在微信里点一下确认即可完成';
            pollTimer = setTimeout(poll, 1400);
          } else if (p.status === 'done') {
            stopPoll();
            activeSid = '';
            qrArea.replaceChildren();
            toast(`微信读书已登录${p.name ? `（${p.name}）` : ''}`);
            reload();
          } else if (p.status === 'waiting' || p.status === 'starting') {
            pollTimer = setTimeout(poll, 1600);
          } else {
            stopPoll();
            activeSid = '';
            hint.textContent = p.status === 'expired' ? '二维码已过期' : '扫码未完成';
            sub.textContent = p.error || '请点「换一张」重试';
          }
        } catch {
          pollTimer = setTimeout(poll, 2200);
        }
      };
      pollTimer = setTimeout(poll, 1500);
    } catch (err) {
      qrArea.replaceChildren(el('p', { class: 'sp-set-err' }, err?.message || '获取二维码失败'));
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  const acts = el('div', { class: 'sp-set-row-acts' });
  if (w.connected) {
    acts.append(el('button', {
      type: 'button',
      class: 'sp-set-pill-btn is-danger',
      onclick: async (e) => {
        if (!await confirmDialog('断开微信读书登录？', { detail: '之后推送需重新微信扫码。', confirm: '断开', destructive: true })) return;
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          await post('/api/books/weread/logout');
          toast('已断开微信读书');
          reload();
        } catch (err) {
          btn.disabled = false;
          toast(err?.message || '断开失败', 'error');
        }
      },
    }, '断开'));
  } else {
    const scanBtn = el('button', {
      type: 'button',
      class: 'sp-set-pill-btn is-accent',
      onclick: () => void startLogin(scanBtn),
    }, '扫码登录');
    acts.append(scanBtn);
  }

  const subText = w.connected
    ? [w.name ? `${w.name}${w.vid ? ` (${w.vid})` : ''}` : (w.vid || '已登录'), w.error].filter(Boolean).join(' · ')
    : (w.error || '未登录 · 扫码后下载的电子书自动推到微信读书书架');

  return el('div', { class: 'sp-books-group' },
    el('div', { class: 'sp-set-row' },
      el('div', { class: 'sp-set-row-copy' },
        el('span', { class: 'sp-set-row-title' },
          '微信读书',
          w.connected ? el('span', { class: 'sp-set-tag is-ok' }, '已连') : el('span', { class: 'sp-set-tag' }, '未连')),
        el('span', { class: 'sp-set-row-sub num' }, subText)),
      acts),
    qrArea);
}

function renderSearchAndLibraryFolds(st, reloadStatus) {
  const libBody = el('div', { class: 'sp-set-fold-body' }, el('p', { class: 'hint' }, '展开查看最近下载的电子书。'));
  let libLoaded = false;

  const loadLibrary = async () => {
    libLoaded = true;
    libBody.replaceChildren(el('p', { class: 'sp-set-loading' }, '读取书库…'));
    try {
      const data = await api('/api/books/library?limit=25');
      const items = data.books || [];
      if (!items.length) {
        libBody.replaceChildren(el('p', { class: 'hint' }, '还没有下载记录。可以直接跟小夏说想看的书，或从上方搜索。'));
        return;
      }
      libBody.replaceChildren(el('ul', { class: 'sp-set-list' }, ...items.map((b) => {
        const sub = [
          b.authors,
          b.extension ? b.extension.toUpperCase() : '',
          formatBytes(b.file_size),
          b.created_at ? clock(b.created_at) : '',
          b.weread_status === 'failed' && b.weread_error ? b.weread_error : '',
        ].filter(Boolean).join(' · ');
        const pushBtn = b.file_exists ? el('button', {
          type: 'button',
          class: 'sp-set-pill-btn',
          onclick: async () => {
            pushBtn.disabled = true;
            const orig = pushBtn.textContent;
            pushBtn.textContent = '推送中…';
            try {
              const isRepush = b.weread_status === 'sent' || b.weread_status === 'already_existed';
              await post(`/api/books/${b.id}/weread`, isRepush ? { force: true } : {});
              toast(`已推到微信读书：${b.title}`);
              void loadLibrary();
            } catch (err) {
              pushBtn.disabled = false;
              pushBtn.textContent = orig;
              toast(err?.message || '推送失败', 'error');
            }
          },
        }, b.weread_status === 'sent' || b.weread_status === 'already_existed' ? '重推微信读书' : '推微信读书') : null;
        return el('li', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, b.title, wereadBadge(b.weread_status)),
            sub ? el('span', { class: 'sp-set-row-sub num' }, sub) : null),
          el('div', { class: 'sp-set-row-acts' },
            b.download_url ? el('a', { class: 'sp-set-pill-btn', href: b.download_url, download: b.file_name || '' }, '下载') : null,
            pushBtn));
      })));
    } catch (err) {
      libBody.replaceChildren(el('p', { class: 'sp-set-err' }, err?.message || '读取书库失败'));
    }
  };

  const libFold = el('details', {
    class: 'sp-set-fold',
    ontoggle: () => { if (libFold.open && !libLoaded) void loadLibrary(); },
  }, el('summary', {}, el('span', {}, '最近下载的书')), libBody);

  const qIn = el('input', { type: 'text', class: 'sp-set-input', placeholder: '书名、作者或 ISBN', autocomplete: 'off' });
  const extSel = el('select', { class: 'sp-set-input', 'aria-label': '电子书格式' },
    el('option', { value: 'epub' }, 'EPUB（微信读书首选）'),
    el('option', { value: '' }, '全部格式'),
    el('option', { value: 'pdf' }, 'PDF'),
    el('option', { value: 'mobi' }, 'MOBI'),
    el('option', { value: 'azw3' }, 'AZW3'),
    el('option', { value: 'txt' }, 'TXT'));
  const searchBtn = el('button', { type: 'submit', class: 'btn quiet' }, '搜索');
  const resultsBox = el('div', {});
  const searchForm = el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      const q = qIn.value.trim();
      if (!q || searchBtn.disabled) return;
      searchBtn.disabled = true;
      resultsBox.replaceChildren(el('p', { class: 'sp-set-loading' }, '正在 Z-Library 搜索…'));
      try {
        const res = await api(`/api/books/search?q=${encodeURIComponent(q)}&ext=${encodeURIComponent(extSel.value)}&count=10`);
        const list = res.books || [];
        if (!list.length) {
          resultsBox.replaceChildren(el('p', { class: 'hint' }, '没搜到匹配结果，可切换「全部格式」再试。'));
          return;
        }
        const runDl = async (book, sendWeRead, btn) => {
          btn.disabled = true;
          const orig = btn.textContent;
          btn.textContent = sendWeRead ? '下载并推送中…' : '下载中…';
          try {
            const dl = await post('/api/books/download', {
              ref: book.ref,
              send_to_weread: sendWeRead,
              title: book.title,
              authors: book.authors_text,
              extension: book.extension,
              year: book.year,
              language: book.language,
            });
            if (dl.partial) {
              toast(dl.warning || '书已下载，微信读书推送失败', 'error');
            } else {
              toast(sendWeRead ? `已下载并推到微信读书：${dl.book?.title || book.title}` : `已下载：${dl.book?.title || book.title}`);
            }
            if (libFold.open) void loadLibrary();
            else libLoaded = false;
            void reloadStatus();
          } catch (err) {
            toast(err?.message || '下载失败', 'error');
          } finally {
            btn.disabled = false;
            btn.textContent = orig;
          }
        };
        resultsBox.replaceChildren(el('ul', { class: 'sp-set-list' }, ...list.map((b) => {
          const meta = [b.authors_text, b.year, b.extension ? b.extension.toUpperCase() : '', b.size, b.language].filter(Boolean).join(' · ');
          const pushBtn = el('button', {
            type: 'button',
            class: 'sp-set-pill-btn is-accent',
            onclick: () => void runDl(b, true, pushBtn),
          }, '下并推微信读书');
          const dlOnlyBtn = el('button', {
            type: 'button',
            class: 'sp-set-pill-btn',
            onclick: () => void runDl(b, false, dlOnlyBtn),
          }, '仅下载');
          return el('li', { class: 'sp-set-row' },
            el('div', { class: 'sp-set-row-copy' },
              el('span', { class: 'sp-set-row-title' }, b.title),
              meta ? el('span', { class: 'sp-set-row-sub num' }, meta) : null),
            el('div', { class: 'sp-set-row-acts' }, b.weread_supported ? pushBtn : null, dlOnlyBtn));
        })));
      } catch (err) {
        resultsBox.replaceChildren(el('p', { class: 'sp-set-err' }, err?.message || '搜索失败'));
      } finally {
        searchBtn.disabled = false;
      }
    },
  }, el('div', { class: 'sp-set-grid-3' }, qIn, extSel, searchBtn), resultsBox);

  const searchFold = el('details', { class: 'sp-set-fold' },
    el('summary', {}, el('span', {}, '搜书并推送微信读书')),
    el('div', { class: 'sp-set-fold-body' }, searchForm));

  return el('div', { class: 'sp-set-folds' },
    st.zlibrary?.connected ? searchFold : null,
    libFold);
}

export function renderBooksSection() {
  const body = el('div', {}, el('p', { class: 'sp-set-loading' }, '读取电子书连接…'));
  const sec = el('section', { class: 'sp-set-sec', 'data-books-section': '1' },
    el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '电子书')),
    body);

  const reload = async () => {
    try {
      const st = await api('/api/books/status');
      if (!st.installed) {
        body.replaceChildren(el('p', { class: 'sp-set-err' }, st.error || '服务器未安装 zlib 客户端'));
        return;
      }
      body.replaceChildren(el('div', { class: 'sp-books-body' },
        renderZlibBlock(st, reload),
        renderWeReadBlock(st, reload, sec),
        renderSearchAndLibraryFolds(st, reload)));
    } catch (err) {
      body.replaceChildren(el('div', { class: 'sp-set-actions' },
        el('p', { class: 'sp-set-err' }, `读不到电子书状态：${err?.message || '网络异常'}`),
        el('button', { type: 'button', class: 'btn quiet', onclick: () => void reload() }, '重试')));
    }
  };
  void reload();
  return sec;
}
