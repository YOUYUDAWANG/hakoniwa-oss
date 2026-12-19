import { Component, type ErrorInfo, type ReactNode, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { CoreProfilePanel } from './CoreProfilePanel';
import { ProactivityMetricsPanel } from './ProactivityMetricsPanel';
import type { Fetcher } from './profile-insights-api';

export type ProfileInsightsTab = 'profile' | 'proactivity';

export interface MountProfileInsightsOptions {
  initialTab?: ProfileInsightsTab;
  toast?: (message: string, kind?: 'info' | 'error') => void;
  fetcher?: Fetcher;
  onTabChange?: (tab: ProfileInsightsTab) => void;
}

export interface ProfileInsightsHandle {
  unmount(): void;
  dispose(): void;
  setTab(tab: ProfileInsightsTab): void;
  refresh(): void;
}

interface BoundaryProps {
  children: ReactNode;
}

interface BoundaryState {
  failed: boolean;
}

class PanelErrorBoundary extends Component<BoundaryProps, BoundaryState> {
  state: BoundaryState = { failed: false };

  static getDerivedStateFromError(): BoundaryState {
    return { failed: true };
  }

  componentDidCatch(_err: Error, _info: ErrorInfo): void {
    // 静默降级，绝不向上抛出拖垮宿主 growth-view.js
  }

  render() {
    if (this.state.failed) {
      return (
        <p className="sp-growth-faint">
          分层画像与主动性面板暂时无法显示，不影响上方成长记录。
        </p>
      );
    }
    return this.props.children;
  }
}

interface AppProps {
  initialTab: ProfileInsightsTab;
  fetcher: Fetcher;
  toast?: (message: string, kind?: 'info' | 'error') => void;
  onTabChange?: (tab: ProfileInsightsTab) => void;
  bindController: (ctrl: { setTab: (t: ProfileInsightsTab) => void; refresh: () => void }) => void;
}

function ProfileInsightsApp({ initialTab, fetcher, toast, onTabChange, bindController }: AppProps) {
  const [tab, setTabState] = useState<ProfileInsightsTab>(initialTab);
  const [refreshSignal, setRefreshSignal] = useState(0);

  const selectTab = (next: ProfileInsightsTab) => {
    setTabState(next);
    onTabChange?.(next);
  };

  bindController({
    setTab: (next) => setTabState(next),
    refresh: () => setRefreshSignal((n) => n + 1),
  });

  return (
    <PanelErrorBoundary>
      <div className="sp-pi-root">
        <div className="sp-pi-tabs" role="tablist" aria-label="分层画像与主动性度量">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'profile'}
            className={`sp-pi-tab${tab === 'profile' ? ' is-active' : ''}`}
            onClick={() => selectTab('profile')}
          >
            分层画像
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'proactivity'}
            className={`sp-pi-tab${tab === 'proactivity' ? ' is-active' : ''}`}
            onClick={() => selectTab('proactivity')}
          >
            主动性度量
          </button>
        </div>

        <div role="tabpanel">
          {tab === 'profile' ? (
            <CoreProfilePanel fetcher={fetcher} toast={toast} refreshSignal={refreshSignal} />
          ) : (
            <ProactivityMetricsPanel fetcher={fetcher} refreshSignal={refreshSignal} />
          )}
        </div>
      </div>
    </PanelErrorBoundary>
  );
}

/**
 * 零侵入挂载 Core Profile 与主动性度量 React 19 渐进组件。
 * 宿主切换离开或收起时调用 unmount()/dispose() 严格释放 React root。
 */
export function mountProfileInsights(
  container: HTMLElement,
  opts: MountProfileInsightsOptions = {},
): ProfileInsightsHandle {
  const fetcher: Fetcher = opts.fetcher ?? globalThis.fetch.bind(globalThis);
  let controller: { setTab: (t: ProfileInsightsTab) => void; refresh: () => void } | null = null;
  let root: Root | null = createRoot(container);
  let unmounted = false;

  root.render(
    <ProfileInsightsApp
      initialTab={opts.initialTab ?? 'profile'}
      fetcher={fetcher}
      toast={opts.toast}
      onTabChange={opts.onTabChange}
      bindController={(c) => {
        controller = c;
      }}
    />,
  );

  const teardown = () => {
    if (unmounted) return;
    unmounted = true;
    controller = null;
    const r = root;
    root = null;
    r?.unmount();
  };

  return {
    unmount: teardown,
    dispose: teardown,
    setTab(tab: ProfileInsightsTab) {
      if (!unmounted) controller?.setTab(tab);
    },
    refresh() {
      if (!unmounted) controller?.refresh();
    },
  };
}
