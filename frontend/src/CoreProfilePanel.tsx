import { useEffect, useRef, useState } from 'react';
import {
  type CoreProfileCategory,
  type CoreProfileData,
  type CoreProfileItem,
  type Fetcher,
  RevisionConflictError,
  deleteCoreProfileItem,
  fetchCoreProfile,
  upsertCoreProfileItem,
} from './profile-insights-api';

const CATEGORY_ORDER: readonly CoreProfileCategory[] = [
  'preferences',
  'habits',
  'style',
  'rules',
  'other',
];

const CATEGORY_LABELS: Record<CoreProfileCategory, string> = {
  preferences: '偏好',
  habits: '习惯',
  style: '风格',
  rules: '规则与经验',
  other: '其他备忘',
};

const QUICK_PREFIXES = ['pref:', 'habit:', 'style:', 'rule:'] as const;

function formatTime(iso: string): string {
  if (!iso) return '—';
  if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('zh-CN', {
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

function toDateInputHint(iso: string): string {
  if (!iso) return '';
  if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso;
  return iso.slice(0, 10);
}

export interface CoreProfilePanelProps {
  fetcher: Fetcher;
  toast?: (message: string, kind?: 'info' | 'error') => void;
  refreshSignal: number;
}

interface ConflictBanner {
  key: string;
  expectedRevision: number | null;
  actualRevision: number | null;
  detail: string;
}

export function CoreProfilePanel({ fetcher, toast, refreshSignal }: CoreProfilePanelProps) {
  const [data, setData] = useState<CoreProfileData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeCategory, setActiveCategory] = useState<CoreProfileCategory | 'all'>('all');

  // 新增表单状态
  const [adding, setAdding] = useState(false);
  const [newKey, setNewKey] = useState('pref:');
  const [newValue, setNewValue] = useState('');
  const [newEffectiveAt, setNewEffectiveAt] = useState('');
  const [newProject, setNewProject] = useState('');
  const [savingKey, setSavingKey] = useState<string | null>(null);

  // 行内编辑状态
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [editValue, setEditValue] = useState('');
  const [editEffectiveAt, setEditEffectiveAt] = useState('');
  const [editProject, setEditProject] = useState('');
  const [editRevision, setEditRevision] = useState<number>(1);

  // 内联删除确认
  const [confirmDeleteKey, setConfirmDeleteKey] = useState<string | null>(null);

  // 乐观锁 409 冲突提示
  const [conflict, setConflict] = useState<ConflictBanner | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);

  const loadProfile = async (opts: { clearEditors?: boolean } = {}) => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setLoading(true);
    setError(null);
    try {
      const next = await fetchCoreProfile(fetcher, ctrl.signal);
      if (ctrl.signal.aborted) return;
      setData(next);
      if (opts.clearEditors) {
        setEditingKey(null);
        setConfirmDeleteKey(null);
        setConflict(null);
        setActionError(null);
      }
    } catch (err) {
      if (ctrl.signal.aborted) return;
      setError(err instanceof Error ? err.message : '暂时读不到分层画像。');
    } finally {
      if (!ctrl.signal.aborted) setLoading(false);
    }
  };

  useEffect(() => {
    void loadProfile();
    return () => {
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshSignal]);

  const startEdit = (item: CoreProfileItem) => {
    setConflict(null);
    setActionError(null);
    setConfirmDeleteKey(null);
    setEditingKey(item.key);
    setEditValue(item.value);
    setEditEffectiveAt(item.effective_at !== item.observed_at ? toDateInputHint(item.effective_at) : '');
    setEditProject(item.project ?? '');
    setEditRevision(item.revision);
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedKey = newKey.trim();
    const trimmedVal = newValue.trim();
    if (!trimmedKey || !trimmedVal) {
      setActionError('请填写 key 与正文内容。');
      return;
    }
    setSavingKey('__new__');
    setActionError(null);
    setConflict(null);
    try {
      await upsertCoreProfileItem(
        trimmedKey,
        {
          value: trimmedVal,
          project: newProject.trim() || null,
          effective_at: newEffectiveAt.trim() || null,
        },
        fetcher,
      );
      setAdding(false);
      setNewKey('pref:');
      setNewValue('');
      setNewEffectiveAt('');
      setNewProject('');
      toast?.('已写入分层画像');
      await loadProfile({ clearEditors: true });
    } catch (err) {
      if (err instanceof RevisionConflictError) {
        setConflict({
          key: err.key || trimmedKey,
          expectedRevision: err.expectedRevision,
          actualRevision: err.actualRevision,
          detail: err.message,
        });
      } else {
        setActionError(err instanceof Error ? err.message : '保存失败');
      }
    } finally {
      setSavingKey(null);
    }
  };

  const handleSaveEdit = async (item: CoreProfileItem) => {
    const trimmedVal = editValue.trim();
    if (!trimmedVal) {
      setActionError('正文不能为空；不需要这条请点删除。');
      return;
    }
    setSavingKey(item.key);
    setActionError(null);
    setConflict(null);
    try {
      await upsertCoreProfileItem(
        item.key,
        {
          value: trimmedVal,
          project: editProject.trim() || null,
          expected_revision: editRevision,
          effective_at: editEffectiveAt.trim() || null,
        },
        fetcher,
      );
      toast?.('已更新画像条目');
      await loadProfile({ clearEditors: true });
    } catch (err) {
      if (err instanceof RevisionConflictError) {
        setConflict({
          key: err.key || item.key,
          expectedRevision: err.expectedRevision,
          actualRevision: err.actualRevision,
          detail: err.message,
        });
      } else {
        setActionError(err instanceof Error ? err.message : '保存失败');
      }
    } finally {
      setSavingKey(null);
    }
  };

  const handleDelete = async (item: CoreProfileItem) => {
    setSavingKey(item.key);
    setActionError(null);
    setConflict(null);
    try {
      await deleteCoreProfileItem(item.key, item.revision, fetcher);
      toast?.('已删除画像条目');
      await loadProfile({ clearEditors: true });
    } catch (err) {
      if (err instanceof RevisionConflictError) {
        setConflict({
          key: err.key || item.key,
          expectedRevision: err.expectedRevision,
          actualRevision: err.actualRevision,
          detail: err.message,
        });
      } else {
        setActionError(err instanceof Error ? err.message : '删除失败');
      }
    } finally {
      setSavingKey(null);
    }
  };

  const visibleItems: CoreProfileItem[] = data
    ? activeCategory === 'all'
      ? data.items
      : data.categories[activeCategory] || []
    : [];

  return (
    <div className="sp-pi-panel" data-pi-panel="profile">
      <div className="sp-pi-bar">
        <div className="sp-pi-meta">
          {data ? (
            <span className="sp-growth-fainter num">
              共 {data.total_items} 条 · 本人写入 {data.user_authored} 条 · 可共享年轮 {data.shareable_count} 条
            </span>
          ) : (
            <span className="sp-growth-fainter">真源在 butler_notes，乐观锁安全编辑</span>
          )}
        </div>
        <div className="sp-pi-actions">
          <button
            type="button"
            className={`sp-growth-act${adding ? ' is-primary' : ''}`}
            onClick={() => {
              setAdding((v) => !v);
              setActionError(null);
              setConflict(null);
            }}
          >
            {adding ? '收起新增' : '新增一条'}
          </button>
          <button
            type="button"
            className="sp-growth-act"
            disabled={loading}
            onClick={() => void loadProfile()}
          >
            刷新
          </button>
        </div>
      </div>

      {conflict && (
        <div className="sp-pi-notice is-conflict" role="alert">
          <p>
            <strong>版本冲突（HTTP 409）</strong>：{conflict.detail}
            {conflict.expectedRevision != null && conflict.actualRevision != null
              ? `（你的编辑基于 v${conflict.expectedRevision}，最新已是 v${conflict.actualRevision}，未覆盖任何内容）`
              : ''}
          </p>
          <button
            type="button"
            className="sp-growth-act is-primary"
            onClick={() => void loadProfile({ clearEditors: true })}
          >
            刷新最新状态
          </button>
        </div>
      )}

      {actionError && (
        <p className="sp-pi-notice is-error">{actionError}</p>
      )}

      {error && (
        <div className="sp-pi-notice is-error">
          <p>{error}</p>
          <button type="button" className="sp-growth-act" onClick={() => void loadProfile()}>
            重试
          </button>
        </div>
      )}

      {adding && (
        <form className="sp-pi-form" onSubmit={handleCreate}>
          <div className="sp-pi-prefix-row">
            <span className="sp-growth-fainter">常用前缀</span>
            {QUICK_PREFIXES.map((px) => (
              <button
                key={px}
                type="button"
                className="sp-growth-act"
                onClick={() => setNewKey((cur) => (cur.includes(':') ? px + cur.split(':').slice(1).join(':') : px + cur))}
              >
                {px}
              </button>
            ))}
          </div>
          <div className="sp-pi-form-grid">
            <label className="sp-pi-field">
              <span className="sp-growth-fainter">键名（3~61 字符，小写无空格）</span>
              <input
                type="text"
                className="sp-pi-input"
                value={newKey}
                onChange={(e) => setNewKey(e.target.value)}
                placeholder="例如 pref:morning_brief"
                required
              />
            </label>
            <label className="sp-pi-field">
              <span className="sp-growth-fainter">生效日期（可选，默认记录时间）</span>
              <input
                type="text"
                className="sp-pi-input"
                value={newEffectiveAt}
                onChange={(e) => setNewEffectiveAt(e.target.value)}
                placeholder="YYYY-MM-DD"
              />
            </label>
            <label className="sp-pi-field">
              <span className="sp-growth-fainter">归属标签（可选）</span>
              <input
                type="text"
                className="sp-pi-input"
                value={newProject}
                onChange={(e) => setNewProject(e.target.value)}
                placeholder="如 日常作息"
              />
            </label>
          </div>
          <label className="sp-pi-field">
            <span className="sp-growth-fainter">内容（写入后标记为本人确认，管家不会覆盖）</span>
            <textarea
              className="sp-pi-textarea"
              rows={2}
              value={newValue}
              onChange={(e) => setNewValue(e.target.value)}
              placeholder="写下你的长期偏好、习惯或规则…"
              required
            />
          </label>
          <div className="sp-pi-actions">
            <button
              type="submit"
              className="sp-growth-act is-primary"
              disabled={savingKey === '__new__'}
            >
              {savingKey === '__new__' ? '保存中…' : '保存新条目'}
            </button>
            <button
              type="button"
              className="sp-growth-act"
              onClick={() => setAdding(false)}
            >
              取消
            </button>
          </div>
        </form>
      )}

      {/* 分区一：可编辑私人事实/偏好层 */}
      <div className="sp-pi-section" data-source-layer="private_editable">
        <div className="sp-pi-section-head">
          <h3 className="sp-pi-subh">可编辑私人偏好 · 习惯 · 规则</h3>
          <span className="sp-growth-fainter">private_editable · butler_notes</span>
        </div>

        {data && (
          <div className="sp-pi-filter-row" role="group" aria-label="按分类筛选画像条目">
            <button
              type="button"
              className={`sp-growth-act${activeCategory === 'all' ? ' is-primary' : ''}`}
              onClick={() => setActiveCategory('all')}
            >
              全部 ({data.total_items})
            </button>
            {CATEGORY_ORDER.map((cat) => {
              const cnt = data.stats.by_category[cat] ?? 0;
              return (
                <button
                  key={cat}
                  type="button"
                  className={`sp-growth-act${activeCategory === cat ? ' is-primary' : ''}`}
                  onClick={() => setActiveCategory(cat)}
                >
                  {CATEGORY_LABELS[cat]} ({cnt})
                </button>
              );
            })}
          </div>
        )}

        {loading && !data ? (
          <p className="sp-growth-faint">正在读取分层画像…</p>
        ) : visibleItems.length === 0 ? (
          <p className="sp-growth-faint">当前分类下还没有条目。</p>
        ) : (
          <div className="sp-growth-rows">
            {visibleItems.map((item) => {
              const isEditing = editingKey === item.key;
              const isConfirmingDel = confirmDeleteKey === item.key;
              const isBusy = savingKey === item.key;
              return (
                <div key={item.key} className="sp-pi-row" data-profile-key={item.key}>
                  <div className="sp-growth-evo-head">
                    <code className="sp-pi-key">{item.key}</code>
                    <span className="sp-pi-tag num">v{item.revision}</span>
                    <span className={`sp-pi-tag${item.by_user ? ' is-user' : ''}`}>
                      {item.by_user ? '本人' : '管家'}
                    </span>
                    <span className={`sp-pi-tag${item.shareable_to_nenrin ? ' is-shareable' : ''}`}>
                      {item.shareable_to_nenrin ? '可共享年轮' : '仅本地'}
                    </span>
                    {item.project && <span className="sp-pi-tag">{item.project}</span>}
                    <span className="sp-pi-row-spacer" />
                    {!isEditing && !isConfirmingDel && (
                      <>
                        <button
                          type="button"
                          className="sp-growth-act"
                          onClick={() => startEdit(item)}
                        >
                          编辑
                        </button>
                        <button
                          type="button"
                          className="sp-growth-act is-warn"
                          onClick={() => {
                            setEditingKey(null);
                            setConfirmDeleteKey(item.key);
                            setConflict(null);
                            setActionError(null);
                          }}
                        >
                          删除
                        </button>
                      </>
                    )}
                    {isConfirmingDel && (
                      <>
                        <button
                          type="button"
                          className="sp-growth-act is-warn"
                          disabled={isBusy}
                          onClick={() => void handleDelete(item)}
                        >
                          {isBusy ? '删除中…' : '确认删除'}
                        </button>
                        <button
                          type="button"
                          className="sp-growth-act"
                          disabled={isBusy}
                          onClick={() => setConfirmDeleteKey(null)}
                        >
                          取消
                        </button>
                      </>
                    )}
                  </div>

                  {isEditing ? (
                    <div className="sp-pi-edit-box">
                      <textarea
                        className="sp-pi-textarea"
                        rows={2}
                        aria-label={`编辑 ${item.key} 正文`}
                        value={editValue}
                        onChange={(e) => setEditValue(e.target.value)}
                      />
                      <div className="sp-pi-form-grid">
                        <label className="sp-pi-field">
                          <span className="sp-growth-fainter">生效日期（可选，留空保持原值）</span>
                          <input
                            type="text"
                            className="sp-pi-input"
                            value={editEffectiveAt}
                            onChange={(e) => setEditEffectiveAt(e.target.value)}
                            placeholder="YYYY-MM-DD"
                          />
                        </label>
                        <label className="sp-pi-field">
                          <span className="sp-growth-fainter">归属标签（可选）</span>
                          <input
                            type="text"
                            className="sp-pi-input"
                            value={editProject}
                            onChange={(e) => setEditProject(e.target.value)}
                          />
                        </label>
                      </div>
                      <div className="sp-pi-actions">
                        <button
                          type="button"
                          className="sp-growth-act is-primary"
                          disabled={isBusy}
                          onClick={() => void handleSaveEdit(item)}
                        >
                          {isBusy ? '保存中…' : `保存（校验 v${editRevision}）`}
                        </button>
                        <button
                          type="button"
                          className="sp-growth-act"
                          disabled={isBusy}
                          onClick={() => setEditingKey(null)}
                        >
                          取消
                        </button>
                      </div>
                    </div>
                  ) : (
                    <p className="sp-pi-val">{item.value}</p>
                  )}

                  <p className="sp-growth-fainter sp-pi-time num">
                    生效 {formatTime(item.effective_at)} · 记录 {formatTime(item.observed_at)}
                  </p>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* 分区二：虹夏主观印象（严格只读透明展示，无编辑/删除按钮） */}
      {data && data.subjective_layer.included && (
        <div className="sp-pi-section" data-source-layer="subjective_readonly">
          <div className="sp-pi-section-head">
            <h3 className="sp-pi-subh">虹夏主观印象（只读）</h3>
            <span className="sp-growth-fainter">
              subjective_readonly · nijika_inner · 仅透明审阅，不可与事实混写
            </span>
          </div>

          {data.subjective_layer.total === 0 ? (
            <p className="sp-growth-faint">当前没有活跃的主观心情或长期看法。</p>
          ) : (
            <div className="sp-growth-rows">
              {data.subjective_layer.feel.map((f) => (
                <div key={`feel-${f.id}`} className="sp-pi-row is-readonly">
                  <div className="sp-growth-evo-head">
                    <span className="sp-pi-tag is-readonly">当下心情 · 只读</span>
                    <span className="sp-growth-fainter num">{formatTime(f.observed_at)}</span>
                  </div>
                  <p className="sp-pi-val">{f.text}</p>
                </div>
              ))}
              {data.subjective_layer.views.map((v) => (
                <div key={`view-${v.id}`} className="sp-pi-row is-readonly">
                  <div className="sp-growth-evo-head">
                    <span className="sp-pi-tag is-readonly">长期看法 · 只读</span>
                    {v.about && <strong className="sp-growth-evo-title">{v.about}</strong>}
                    <span className="sp-growth-fainter num">{formatTime(v.observed_at)}</span>
                  </div>
                  <p className="sp-pi-val">{v.text}</p>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
