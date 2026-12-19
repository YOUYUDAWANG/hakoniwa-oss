import { useEffect, useRef, useState } from 'react';
import {
  type Fetcher,
  type ProactivityMetricsReport,
  fetchProactivityMetrics,
} from './profile-insights-api';

const DAY_WINDOWS = [7, 14, 30] as const;

const REASON_LABELS: Record<string, string> = {
  ops_split: '运维分流',
  dedupe: '重复去重',
  muted: '静音窗口',
  quiet_hours: '夜间免打扰',
  budget: '小时上限',
  bandit_defer: '节奏顺延',
  repeat: '同事件去重',
  no_change: '无新进展',
};

function fmtRate(rate: number | null): string {
  if (rate == null) return '—';
  return `${(rate * 100).toFixed(1)}%`;
}

function fmtDelay(minutes: number | null): string {
  if (minutes == null) return '—';
  if (minutes < 60) return `${minutes.toFixed(1)} 分钟`;
  return `${(minutes / 60).toFixed(1)} 小时`;
}

function fmtReasons(reasons: Record<string, number>): string {
  const entries = Object.entries(reasons || {});
  if (!entries.length) return '';
  return entries
    .map(([k, v]) => `${REASON_LABELS[k] || k} ${v}`)
    .join(' · ');
}

export interface ProactivityMetricsPanelProps {
  fetcher: Fetcher;
  refreshSignal: number;
}

export function ProactivityMetricsPanel({ fetcher, refreshSignal }: ProactivityMetricsPanelProps) {
  const [days, setDays] = useState<number>(14);
  const [report, setReport] = useState<ProactivityMetricsReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const load = async (targetDays: number) => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setLoading(true);
    setError(null);
    try {
      const next = await fetchProactivityMetrics(targetDays, fetcher, ctrl.signal);
      if (ctrl.signal.aborted) return;
      setReport(next);
    } catch (err) {
      if (ctrl.signal.aborted) return;
      setError(err instanceof Error ? err.message : '暂时读不到主动性度量数据。');
    } finally {
      if (!ctrl.signal.aborted) setLoading(false);
    }
  };

  useEffect(() => {
    void load(days);
    return () => {
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [days, refreshSignal]);

  const totals = report?.totals;
  const reasonSummary = totals ? fmtReasons(totals.suppressed_by_reason) : '';

  return (
    <div className="sp-pi-panel" data-pi-panel="proactivity">
      <div className="sp-pi-bar">
        <div className="sp-pi-filter-row" role="group" aria-label="统计时间窗口">
          {DAY_WINDOWS.map((d) => (
            <button
              key={d}
              type="button"
              className={`sp-growth-act${days === d ? ' is-primary' : ''}`}
              aria-pressed={days === d}
              onClick={() => setDays(d)}
            >
              近 {d} 天
            </button>
          ))}
        </div>
        <button
          type="button"
          className="sp-growth-act"
          disabled={loading}
          onClick={() => void load(days)}
        >
          刷新
        </button>
      </div>

      {error && (
        <div className="sp-pi-notice is-error">
          <p>{error}</p>
          <button type="button" className="sp-growth-act" onClick={() => void load(days)}>
            重试
          </button>
        </div>
      )}

      {loading && !report ? (
        <p className="sp-growth-faint">正在统计近 {days} 天主动触达与接话情况…</p>
      ) : report && totals ? (
        <>
          <div className="sp-growth-outs sp-pi-metrics-grid">
            <div>
              <p className="sp-growth-out-name">发出 / 拦截 · 近 {report.days} 天</p>
              <p className="sp-growth-out-val num">
                {totals.sent} <small>/ 拦 {totals.suppressed}</small>
              </p>
              <p className="sp-growth-fainter num">候选共 {totals.candidates} 条</p>
            </div>
            <div>
              <p className="sp-growth-out-name">2 小时接话率</p>
              <p className="sp-growth-out-val num">{fmtRate(totals.reply_rate_2h)}</p>
              <p className="sp-growth-fainter num">
                {totals.replied_2h} / {totals.sent_tracked} 可追踪
              </p>
            </div>
            <div>
              <p className="sp-growth-out-name">12 小时接话率</p>
              <p
                className={`sp-growth-out-val num${
                  totals.reply_rate_12h != null && totals.reply_rate_12h >= 0.5 ? ' is-good' : ''
                }`}
              >
                {fmtRate(totals.reply_rate_12h)}
              </p>
              <p className="sp-growth-fainter num">
                {totals.replied_12h} / {totals.sent_tracked} 可追踪
              </p>
            </div>
            <div>
              <p className="sp-growth-out-name">中位回复延迟</p>
              <p className="sp-growth-out-val num">{fmtDelay(totals.median_reply_minutes)}</p>
              <p className="sp-growth-fainter">真实同线程首条回复</p>
            </div>
          </div>

          {reasonSummary && (
            <p className="sp-growth-fainter sp-pi-reason-summary">拦截分布：{reasonSummary}</p>
          )}

          {report.alerts.length > 0 && (
            <div className="sp-pi-alerts">
              {report.alerts.map((al, idx) => (
                <p key={`${al.code}-${al.source}-${idx}`} className="sp-pi-notice is-gentle">
                  <span>温和提示 · {al.source}</span>：{al.detail}
                </p>
              ))}
            </div>
          )}

          <div className="sp-pi-section">
            <div className="sp-pi-section-head">
              <h3 className="sp-pi-subh">按来源表现</h3>
              <span className="sp-growth-fainter num">{report.sources.length} 个来源</span>
            </div>

            {report.sources.length === 0 ? (
              <p className="sp-growth-faint">近 {report.days} 天暂无主动触达或拦截记录。</p>
            ) : (
              <div className="sp-growth-rows">
                {report.sources.map((src) => {
                  const isLow = src.flags.includes('low_engagement_candidate');
                  const rsn = fmtReasons(src.suppressed_by_reason);
                  return (
                    <div key={src.source} className="sp-pi-row" data-proactivity-source={src.source}>
                      <div className="sp-growth-evo-head">
                        <strong className="sp-growth-evo-title">{src.source}</strong>
                        <span className="sp-growth-fainter num">
                          发出 {src.sent} · 拦截 {src.suppressed}
                        </span>
                        <span className="sp-growth-fainter num">
                          2h {fmtRate(src.reply_rate_2h)} · 12h {fmtRate(src.reply_rate_12h)}
                        </span>
                        <span className="sp-growth-fainter num">
                          中位 {fmtDelay(src.median_reply_minutes)}
                        </span>
                        {isLow && (
                          <span className="sp-pi-tag is-gentle">低接话候选 · 可考虑降频</span>
                        )}
                      </div>
                      {rsn && <p className="sp-growth-fainter sp-pi-time">拦截明细：{rsn}</p>}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </>
      ) : null}
    </div>
  );
}
