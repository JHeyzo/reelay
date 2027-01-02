import {
  Activity, ArrowUpCircle, BellRing, ChartColumn, Film, FolderTree, Inbox, LibraryBig,
  ListChecks, Loader2, Plus, Puzzle, RefreshCw, ScrollText, Search, Send, Settings2, Sparkles,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { Suspense, useCallback, useEffect, useId, useRef, useState, type RefObject } from 'react';
import { ErrorBoundary } from 'react-error-boundary';
import { NavLink, Outlet, useLocation } from 'react-router-dom';
import { toast } from 'sonner';
import { configApi } from '@/api/config';
import { dashboardApi } from '@/api/dashboard';
import { isUpgrading } from '@/api/update';
import { AppBackdrop } from '@/components/app/AppBackdrop';
import { BrandMark } from '@/components/app/BrandMark';
import { ConfirmHost } from '@/components/app/ConfirmHost';
import { ToneBadge } from '@/components/app/StatusBadge';
import { CommandMenu } from '@/components/CommandMenu';
import { ErrorFallback } from '@/components/ErrorFallback';
import { PipelineAlertStrip } from '@/components/PipelineAlertStrip';
import { SubmitLinkDialog } from '@/components/SubmitLinkDialog';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Toaster } from '@/components/ui/sonner';
import { isMac, useCommandShortcut } from '@/hooks/useCommandShortcut';
import { refreshDashboard, useDashboard } from '@/hooks/useDashboard';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { usePullToRefresh } from '@/hooks/usePullToRefresh';
import { UPDATE_PATH, useUpdateStatus } from '@/hooks/useUpdateStatus';
import { fullTime } from '@/lib/format';
import { preloadOnce } from '@/lib/lazyRoute';
import { connectionMeta, REALTIME_LABELS, workerStatus as workerStatusOf } from '@/lib/status';
import { openSubmitDialog, subscribeSubmitDialog, type SubmitDialogRequest } from '@/lib/submitDialog';
import type { IDashboard } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';

function preloadNavRoute(path: string): void {
  if (path === '/config') {
    preloadOnce('route:config', () => import('@/pages/ConfigPage/SettingsPage'));
  } else if (path === '/library') {
    preloadOnce('route:library', () => import('@/pages/LibraryPage/LibraryPage'));
  } else if (path === '/dashboard') {
    preloadOnce('route:dashboard', () => import('@/pages/DashboardPage/DashboardPage'));
  }
}

function RouteFallback() {
  return (
    <div className="mx-auto w-full max-w-[1440px] space-y-4 px-4 py-5 sm:px-6 lg:px-8" role="status" aria-label="正在切换页面">
      <Skeleton className="h-8 w-36 rounded-lg" />
      <Skeleton className="h-28 w-full rounded-2xl" />
      <Skeleton className="h-44 w-full rounded-2xl" />
    </div>
  );
}

type BadgeKey = 'pending' | 'failed';

interface NavEntry {
  path: string;
  label: string;
  icon: LucideIcon;
  badge?: BadgeKey;
  keywords?: string;
}

const PRIMARY_NAV: NavEntry[] = [
  { path: '/dashboard', label: '审片', icon: Film, badge: 'pending', keywords: 'dashboard inbox 审片 待处理 审核 确认 首页' },
  { path: '/library', label: '影库', icon: LibraryBig, badge: 'failed', keywords: 'library subscriptions tasks storage 影库 影视库 追剧 订阅 记录 115 网盘 目录' },
  { path: '/config', label: '设置', icon: Settings2, keywords: 'settings config 设置 渠道 预设 代理 telegram 115 tmdb 资源站 插件' },
];

const COMMAND_PAGES: NavEntry[] = [
  ...PRIMARY_NAV,
  { path: '/inbox', label: '批量审片', icon: Inbox, badge: 'pending', keywords: 'inbox approve 审批 确认 批量' },
  { path: '/subscriptions', label: '追剧订阅', icon: BellRing, keywords: 'subscriptions 订阅 追剧 不再接收' },
  { path: '/tasks', label: '转存记录', icon: ListChecks, badge: 'failed', keywords: 'tasks 任务 记录 下载 流水 失败' },
  { path: '/storage', label: '115 目录', icon: FolderTree, keywords: 'storage 网盘 目录 115' },
  { path: '/stats', label: '数据统计', icon: ChartColumn, keywords: 'stats 统计 AI 调用' },
  { path: '/logs', label: '运行日志', icon: ScrollText, keywords: 'logs 日志' },
  { path: '/extensions', label: '全部扩展插件', icon: Puzzle, keywords: 'plugins extensions 插件 扩展' },
  { path: UPDATE_PATH, label: '版本更新', icon: Sparkles, keywords: 'update upgrade 升级 新版本' },
];

function isNavActive(itemPath: string, pathname: string): boolean {
  if (itemPath === '/dashboard') {
    return pathname === '/' || pathname.startsWith('/dashboard') || pathname.startsWith('/inbox');
  }
  if (itemPath === '/library') {
    return pathname.startsWith('/library')
      || pathname.startsWith('/subscriptions')
      || pathname.startsWith('/tasks')
      || pathname.startsWith('/storage');
  }
  if (itemPath === '/config') {
    return pathname.startsWith('/config')
      || pathname.startsWith('/extensions')
      || pathname.startsWith('/logs')
      || pathname.startsWith('/stats')
      || pathname.startsWith('/update');
  }
  return pathname.startsWith(itemPath);
}

function useShellStatus() {
  const { dashboard, mode } = useDashboard();
  const counts = dashboard?.counts ?? {};
  const worker = dashboard?.runtime.worker;
  const badges: Record<BadgeKey, number> = {
    pending: (counts.pending_approval ?? 0) + (counts.need_manual ?? 0),
    failed: counts.failed ?? 0,
  };
  return {
    dashboard,
    mode,
    badges,
    workerOnline: Boolean(worker && worker.status === 'running' && !worker.stale),
    // 执行超时后仍停不下来的任务（见 core/worker.py 的 stalled）：进程在，但处理可能被拖住
    stalled: worker && !worker.stale ? worker.stalled ?? null : null,
    // 监控循环本身卡死（探活/目录读取挂死）：与任务卡住区分文案
    monitorStalled: Boolean(worker && !worker.stale && worker.monitor_stalled),
    // 配置文件改坏了、后台仍按上一份有效配置运行（心跳过期时这条也是旧的，不显示）
    configError: worker && !worker.stale ? worker.config_error ?? null : null,
    loaded: dashboard !== null,
    version: dashboard?.version ?? '',
    backdrop: dashboard?.backdrop ?? null,
    received24h: dashboard?.recent?.received_24h ?? 0,
    done24h: dashboard?.recent?.done_24h ?? 0,
  };
}

function CountPill({ count, tone }: { count: number; tone: BadgeKey }) {
  if (!count) return null;
  return (
    <span className={cn(
      'min-w-[18px] rounded-sm px-1.5 text-center font-mono text-[11px] font-semibold leading-[18px] tabular-nums',
      tone === 'failed'
        ? 'bg-destructive/18 text-destructive-ink'
        : 'bg-primary/18 text-primary-ink',
    )}>
      {count > 99 ? '99+' : count}
    </span>
  );
}

/** 点击外部或按 Esc 自动收起的轻浮层容器，用于顶栏「系统脉搏」与「更多」菜单。
 *  传入 triggerRef 时，Esc 关闭后把焦点归还触发按钮（键盘/读屏可预期）。 */
function useDismissable(open: boolean, onClose: () => void, triggerRef?: RefObject<HTMLElement | null>) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const onPointerDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose();
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
        triggerRef?.current?.focus();
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open, onClose, triggerRef]);
  return ref;
}

/** 顶栏右侧「系统脉搏」弹窗：集中展示 Worker / 连接健康与 Bot 通知队列，不占用检片台主屏。 */
function SystemPulsePopover({ dashboard, mode, workerOnline, loaded, received24h, done24h }: {
  dashboard: IDashboard | null;
  mode: 'live' | 'polling' | 'offline';
  workerOnline: boolean;
  loaded: boolean;
  received24h: number;
  done24h: number;
}) {
  const [open, setOpen] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const boxRef = useDismissable(open, close, triggerRef);

  const worker = dashboard?.runtime.worker;
  const stalled = worker && !worker.stale ? worker.stalled ?? null : null;
  const monitorStalled = Boolean(worker && !worker.stale && worker.monitor_stalled);
  const configError = worker && !worker.stale ? worker.config_error ?? null : null;
  const workerStatus = workerStatusOf(worker);
  const failedDeliveries = dashboard?.deliveries.failed ?? 0;
  const hasIssue = loaded && (!workerOnline || Boolean(stalled) || monitorStalled || Boolean(configError)
    || failedDeliveries > 0 || (dashboard?.alerts?.length ?? 0) > 0
    || (dashboard?.stuck_manual?.total ?? 0) > 0 || (dashboard?.landing_alerts?.length ?? 0) > 0);

  const retryDeliveries = async () => {
    setRetrying(true);
    try {
      const { items } = await dashboardApi.failedDeliveries();
      let accepted = 0;
      for (const item of items) {
        try { await dashboardApi.retryDelivery(item.id); accepted += 1; } catch { /* 已被其他管理端重试 */ }
      }
      toast.success(`已重新发送 ${accepted} 条通知`);
      void refreshDashboard();
    } catch (err) {
      toast.error(errorMessage(err, '重试失败'));
    } finally {
      setRetrying(false);
    }
  };

  return (
    <div ref={boxRef} className="relative">
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-controls={panelId}
        aria-label="查看系统运行状态与通知队列"
        className={cn(
          'press inline-flex h-8 items-center gap-2.5 rounded-md px-2.5 text-xs text-muted-foreground hover:bg-accent hover:text-foreground',
          open && 'bg-accent text-foreground',
        )}
      >
        <span className="inline-flex items-center gap-1.5">
          <span className={cn(
            'size-2 shrink-0 rounded-full',
            !loaded
              ? 'bg-faint'
              : hasIssue
                ? 'bg-warning shadow-[0_0_8px_color-mix(in_srgb,var(--warning)_65%,transparent)]'
                : 'bg-success shadow-[0_0_8px_color-mix(in_srgb,var(--success)_65%,transparent)]',
          )} />
          <span className="font-medium text-foreground/90">
            {!loaded ? '连接中' : !workerOnline ? '后台未运行' : stalled ? '任务卡住' : monitorStalled ? '监控卡住' : '服务在线'}
          </span>
        </span>
        {loaded ? (
          <span className="hidden border-l border-border pl-2.5 font-mono text-[11.5px] text-faint tabular-nums xl:inline">
            24h 收 {received24h} / 入 {done24h}
          </span>
        ) : null}
      </button>

      {open ? (
        <div
          id={panelId}
          role="dialog"
          aria-label="系统运行状态与通知队列"
          className="animate-popover-in origin-top-right absolute right-0 top-[calc(100%+8px)] z-50 w-80 rounded-lg bg-popover p-4 ring-1 ring-line-strong shadow-overlay"
        >
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-2 text-[13px] font-semibold text-foreground">
              <Activity className={cn('size-3.5', hasIssue ? 'text-warning-ink' : 'text-success-ink')} />
              运行状态与连接
            </div>
            <div className="flex items-center gap-1.5">
              <ToneBadge
                tone={mode === 'live' && workerOnline ? 'success' : 'neutral'}
                pulse={mode === 'live' && workerOnline}
              >
                {mode === 'live' ? '页面实时' : REALTIME_LABELS[mode]}
              </ToneBadge>
              <button
                type="button"
                onClick={() => void refreshDashboard()}
                aria-label="刷新状态"
                title="刷新状态"
                className="press grid size-6 place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
              >
                <RefreshCw className="size-3.5" />
              </button>
            </div>
          </div>

          {dashboard ? (
            <>
              <div className="divide-y divide-border/70">
                <div className="flex items-center justify-between gap-2 py-2 text-xs first:pt-0">
                  <span className="text-foreground/90">后台 Worker</span>
                  <span title={worker?.updated_at ? `最近心跳 ${fullTime(worker.updated_at)}` : undefined}>
                    <ToneBadge tone={connectionMeta(workerStatus).tone}>{connectionMeta(workerStatus).label}</ToneBadge>
                  </span>
                </div>
                {Object.entries(dashboard.connections).map(([key, conn]) => {
                  const meta = connectionMeta(conn.status);
                  return (
                    <div key={key} className="flex items-center justify-between gap-2 py-2 text-xs last:pb-0">
                      <span className="min-w-0 truncate text-foreground/90">{conn.label}</span>
                      <span title={conn.error ? `最近错误：${conn.error}` : conn.observed_at ? `更新于 ${fullTime(conn.observed_at)}` : undefined}>
                        <ToneBadge tone={meta.tone}>{meta.label}</ToneBadge>
                      </span>
                    </div>
                  );
                })}
              </div>

              {stalled ? (
                <p className="mt-2.5 rounded-md bg-destructive/12 px-2.5 py-1.5 text-xs text-destructive-ink">
                  任务 {stalled} 执行超时后仍未结束，请重启主进程（转存已发出的任务重启后只核验、不重发）。
                </p>
              ) : null}
              {!stalled && monitorStalled ? (
                <p className="mt-2.5 rounded-md bg-destructive/12 px-2.5 py-1.5 text-xs text-destructive-ink">
                  后台监控循环长时间未响应，自动复查与冷却同步可能已暂停，请重启主进程。
                </p>
              ) : null}
              {configError ? (
                <p className="mt-2.5 rounded-md bg-destructive/12 px-2.5 py-1.5 text-xs text-destructive-ink">{configError}</p>
              ) : worker && worker.config_revision !== dashboard.config_revision && !worker.stale ? (
                <p className="mt-2.5 rounded-md bg-info/12 px-2.5 py-1.5 text-xs text-info-ink">配置已保存，等待后台采用新版本…</p>
              ) : null}

              <div className="mt-3.5 border-t border-border/80 pt-3">
                <div className="mb-2 flex items-center justify-between text-xs">
                  <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                    <Send className="size-3 text-muted-foreground" />通知投递
                  </span>
                  {failedDeliveries > 0 ? (
                    <Button size="sm" variant="outline" disabled={retrying} onClick={() => void retryDeliveries()}>重发失败</Button>
                  ) : null}
                </div>
                <div className="grid grid-cols-3 gap-2 text-center">
                  {[
                    { label: '待发送', value: (dashboard.deliveries.pending ?? 0) + (dashboard.deliveries.delivering ?? 0), danger: false },
                    { label: '已发送', value: dashboard.deliveries.done ?? 0, danger: false },
                    { label: '失败', value: failedDeliveries, danger: true },
                  ].map((x) => (
                    <div key={x.label} className="rounded-md bg-muted/80 px-2 py-2">
                      <div className={cn('font-mono text-base font-semibold tabular-nums', x.danger && x.value > 0 && 'text-destructive-ink')}>
                        {x.value}
                      </div>
                      <div className="text-[11px] text-muted-foreground">{x.label}</div>
                    </div>
                  ))}
                </div>
              </div>

              {(!workerOnline || Object.values(dashboard.connections).some((c) => !c.configured || c.status === 'error' || c.status === 'failed' || c.status === 'expired')) ? (
                <div className="mt-3 border-t border-border/80 pt-2.5 text-right">
                  <NavLink to="/config" onClick={close} className="text-xs font-semibold text-primary-ink hover:underline">
                    前往设置排查或补全连接 →
                  </NavLink>
                </div>
              ) : null}
            </>
          ) : (
            <p className="py-2 text-xs text-muted-foreground">正在读取后台运行状态…</p>
          )}
        </div>
      ) : null}
    </div>
  );
}

export const Layout = () => {
  const status = useShellStatus();
  const [command, setCommand] = useState(false);
  const [submitOpen, setSubmitOpen] = useState(false);
  const [submitReq, setSubmitReq] = useState<SubmitDialogRequest>({});
  const [saveDirs, setSaveDirs] = useState<string[]>([]);
  const openCommand = useCallback(() => setCommand(true), []);
  useCommandShortcut(openCommand);
  const update = useUpdateStatus();
  const { pathname } = useLocation();
  const tabIndex = PRIMARY_NAV.findIndex((t) => isNavActive(t.path, pathname));
  const pullEnabled = useMediaQuery('(max-width: 1023px)');
  const { pull, refreshing, ready, threshold } = usePullToRefresh(pullEnabled);

  useEffect(() => subscribeSubmitDialog((req) => {
    setCommand(false);
    setSubmitReq(req);
    setSubmitOpen(true);
  }), []);

  useEffect(() => {
    // 空闲时提前把设置与影库路由 chunk 拉进内存，点击底部「设置」时直接秒开不卡顿
    const timer = window.setTimeout(() => {
      preloadNavRoute('/config');
      preloadNavRoute('/library');
    }, 1500);
    return () => window.clearTimeout(timer);
  }, []);

  useEffect(() => {
    if (!submitOpen || saveDirs.length > 0) return;
    configApi.get()
      .then((res) => setSaveDirs(Object.keys((res.config.save_dirs as Record<string, unknown>) ?? {})))
      .catch(() => undefined);
  }, [submitOpen, saveDirs.length]);

  const versionTag = status.version ? `v${status.version.replace(/^v/, '')}` : '';
  const isDashboard = pathname === '/' || pathname === '/dashboard';

  return (
    <div
      className={cn(
        'flex flex-col text-foreground',
        isDashboard
          ? 'h-[100dvh] overflow-hidden pb-[calc(4.65rem+env(safe-area-inset-bottom))] lg:pb-0'
          : 'min-h-screen',
      )}
    >
      <AppBackdrop path={status.backdrop} />

      {/* 桌面顶部导航栏：极简 3 主入口（审片 / 影库 / 设置） */}
      <header className="glass-page glass-blur sticky top-0 z-30 hidden h-14 shrink-0 items-center justify-between gap-4 border-b border-border px-6 lg:flex">
        <div className="flex shrink-0 items-center gap-2.5">
          <NavLink to="/dashboard" className="flex items-center gap-2.5 outline-none">
            <BrandMark className="size-[26px]" />
            <span className="font-serif text-[17px] font-bold tracking-[0.06em] text-foreground">NESTFLIX</span>
          </NavLink>
          {versionTag ? (
            <span className="hidden border-l border-border pl-2.5 font-mono text-[11px] tracking-[0.06em] text-faint 2xl:inline">
              {versionTag}
            </span>
          ) : null}
          {update.data?.available || isUpgrading(update.data) ? (
            <NavLink
              to={UPDATE_PATH}
              className="inline-flex items-center gap-1 rounded-sm bg-primary/18 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-primary-ink hover:bg-primary/25"
            >
              {isUpgrading(update.data) ? <Loader2 className="size-3 animate-spin" /> : <ArrowUpCircle className="size-3" />}
              {isUpgrading(update.data) ? '升级中' : `v${update.data?.latest}`}
            </NavLink>
          ) : null}
        </div>

        <nav aria-label="主导航" className="flex items-center gap-1.5">
          {PRIMARY_NAV.map((item) => {
            const count = item.badge ? status.badges[item.badge] : 0;
            const active = isNavActive(item.path, pathname);
            return (
              <NavLink
                key={item.path}
                to={item.path}
                onPointerEnter={() => preloadNavRoute(item.path)}
                onFocus={() => preloadNavRoute(item.path)}
                className={cn(
                  'press touch-manipulation relative inline-flex h-8 items-center gap-1.5 rounded-md px-4 text-[13.5px] transition-colors',
                  active
                    ? 'bg-accent font-semibold text-foreground after:absolute after:inset-x-4 after:-bottom-[13px] after:h-[2px] after:bg-primary'
                    : 'text-muted-foreground hover:bg-accent/65 hover:text-foreground',
                )}
              >
                <span>{item.label}</span>
                {item.badge ? <CountPill count={count} tone={item.badge} /> : null}
              </NavLink>
            );
          })}
        </nav>

        <div className="flex shrink-0 items-center gap-2">
          <SystemPulsePopover
            dashboard={status.dashboard}
            mode={status.mode}
            workerOnline={status.workerOnline}
            loaded={status.loaded}
            received24h={status.received24h}
            done24h={status.done24h}
          />
          <button
            type="button"
            onClick={() => openSubmitDialog({ tab: 'search' })}
            aria-label="聚合搜片或粘贴资源链接"
            className="press inline-flex h-8 items-center gap-1.5 rounded-md bg-primary/15 px-2.5 text-xs font-medium text-primary-ink hover:bg-primary/25"
          >
            <Plus className="size-3.5 shrink-0" />
            <span>搜片 / 添加</span>
          </button>
          <button
            type="button"
            onClick={openCommand}
            aria-label={`快捷搜索或跳转（${isMac ? '⌘' : 'Ctrl+'}K）`}
            className="press inline-flex h-8 items-center gap-2 rounded-md bg-card px-2.5 text-xs text-muted-foreground shadow-btn hover:text-foreground"
          >
            <Search className="size-3.5 shrink-0" />
            <span className="hidden xl:inline">快捷命令</span>
            <kbd className="rounded-sm bg-muted px-1 py-0.5 font-mono text-[11px] leading-none text-faint">
              {isMac ? '⌘' : 'Ctrl'}K
            </kbd>
          </button>
        </div>
      </header>

      {/* 移动端极简顶栏（无汉堡抽屉，聚焦高频动作） */}
      <header className="glass-page glass-blur sticky top-0 z-30 flex h-[calc(3.25rem+env(safe-area-inset-top))] shrink-0 items-center justify-between border-b border-border/70 px-4 pt-[env(safe-area-inset-top)] lg:hidden">
        <NavLink to="/dashboard" className="flex items-center gap-2">
          <BrandMark className="size-6" />
          <span className="font-serif text-[15px] font-bold tracking-[0.06em] text-foreground">NESTFLIX</span>
          <span
            aria-label={!status.workerOnline ? '后台未运行' : status.stalled ? '有任务卡住' : status.monitorStalled ? '监控循环卡住' : status.configError ? '配置文件有误' : '后台运行中'}
            className={cn(
              'ml-0.5 size-2 rounded-full',
              !status.loaded ? 'bg-faint' : status.workerOnline && !status.stalled && !status.monitorStalled && !status.configError ? 'bg-success' : 'bg-warning',
            )}
          />
        </NavLink>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => openSubmitDialog({ tab: 'paste' })}
            aria-label="粘贴磁力或 115 分享链接"
            className="press inline-flex h-8 items-center gap-1 rounded-full bg-primary/15 px-3 text-xs font-medium text-primary-ink hover:bg-primary/25"
          >
            <Plus className="size-3.5" />
            <span>添加</span>
          </button>
          <button
            type="button"
            onClick={() => openSubmitDialog({ tab: 'search' })}
            aria-label="聚合搜片"
            className="press grid size-8 place-items-center rounded-full bg-secondary/80 text-foreground hover:bg-accent"
          >
            <Search className="size-[16px]" />
          </button>
        </div>
      </header>

      <main className={cn('min-w-0 flex-1', isDashboard && 'flex min-h-0 flex-col')}>
        <PipelineAlertStrip dashboard={status.dashboard} compact={isDashboard} />
        <ErrorBoundary FallbackComponent={ErrorFallback} resetKeys={[pathname]}>
          <Suspense fallback={<RouteFallback />}><Outlet context={update} /></Suspense>
        </ErrorBoundary>
      </main>

      {/* 下拉刷新指示器（手机） */}
      {pullEnabled ? (
        <div
          aria-hidden
          className="pointer-events-none fixed inset-x-0 top-[calc(3.25rem+env(safe-area-inset-top))] z-20 flex justify-center lg:hidden"
          style={{
            transform: `translateY(${refreshing ? 14 : pull * 0.6 - 26}px)`,
            opacity: refreshing ? 1 : Math.min(1, pull / threshold),
            transition: pull ? 'none' : 'transform 300ms var(--ease-out-strong), opacity 300ms',
          }}
        >
          <span className="grid size-9 place-items-center rounded-full bg-card shadow-raised">
            <RefreshCw
              className={cn('size-4', ready || refreshing ? 'text-primary' : 'text-muted-foreground', refreshing && 'animate-spin')}
              style={refreshing ? undefined : { transform: `rotate(${pull * 3}deg)` }}
            />
          </span>
        </div>
      ) : null}

      {/* 移动端底部浮动 Dock：对称 3 主入口（审片 / 影库 / 设置），轻盈无硬框与上方卡片区分层次 */}
      <nav aria-label="主导航" data-no-pull className="glass-overlay glass-blur fixed inset-x-5 bottom-[calc(0.5rem+env(safe-area-inset-bottom))] z-30 grid grid-cols-3 rounded-2xl p-1 shadow-[0_8px_28px_rgba(0,0,0,0.38)] ring-1 ring-white/8 lg:hidden">
        {tabIndex >= 0 ? (
          <span
            aria-hidden
            className="pointer-events-none absolute inset-y-1 left-1 w-[calc((100%-0.5rem)/3)] rounded-xl bg-primary/14 transition-transform duration-300 ease-(--ease-out-strong)"
            style={{ transform: `translateX(${tabIndex * 100}%)` }}
          />
        ) : null}
        {PRIMARY_NAV.map((item) => {
          const Icon = item.icon;
          const count = item.badge ? status.badges[item.badge] : 0;
          const active = isNavActive(item.path, pathname);
          return (
            <NavLink
              key={item.path}
              to={item.path}
              onTouchStart={() => preloadNavRoute(item.path)}
              onPointerEnter={() => preloadNavRoute(item.path)}
              className={cn(
                'press touch-manipulation relative flex flex-col items-center gap-0.5 rounded-xl py-1.5 text-[11px] font-medium transition-colors',
                active ? 'text-primary-ink' : 'text-muted-foreground',
              )}
            >
              <Icon className={cn('size-[19px]', active && 'text-primary-ink')} strokeWidth={active ? 2.15 : 1.7} />
              <span>{item.label}</span>
              {count ? (
                <span className={cn(
                  'pointer-events-none absolute left-1/2 top-0.5 ml-2 min-w-4 rounded-full px-1 text-center font-mono text-[10px] font-semibold leading-4',
                  item.badge === 'failed'
                    ? 'bg-destructive text-destructive-foreground'
                    : 'bg-primary text-primary-foreground',
                )}>
                  {count > 99 ? '99+' : count}
                </span>
              ) : null}
            </NavLink>
          );
        })}
      </nav>

      <CommandMenu open={command} onOpenChange={setCommand} pages={COMMAND_PAGES} />
      <SubmitLinkDialog
        open={submitOpen}
        onOpenChange={setSubmitOpen}
        saveDirs={saveDirs}
        initialTab={submitReq.tab ?? 'search'}
        initialSource={submitReq.source}
        initialQuery={submitReq.query ?? ''}
        originalTitle={submitReq.originalTitle}
        ownedEpisodes={submitReq.ownedEpisodes}
        replaceTask={submitReq.replaceTask}
      />
      <Toaster
        position={pullEnabled ? 'top-center' : 'bottom-right'}
        duration={pullEnabled ? 1500 : 3200}
        closeButton={!pullEnabled}
        offset={pullEnabled ? { top: 'calc(0.45rem + env(safe-area-inset-top))' } : { bottom: 20, right: 24 }}
        mobileOffset={{ top: 'calc(0.45rem + env(safe-area-inset-top))', left: 12, right: 12 }}
        toastOptions={pullEnabled ? {
          classNames: {
            toast: '!mx-auto !w-fit !max-w-[86vw] !rounded-full !px-3 !py-1.5 !text-[11.5px] !leading-4 !bg-popover/90 !text-popover-foreground !backdrop-blur-md !ring-1 !ring-white/12 !shadow-md',
            title: '!line-clamp-1 !font-medium !text-popover-foreground',
            description: '!line-clamp-1 !text-[10.5px] !leading-3.5 !text-muted-foreground',
          },
        } : undefined}
      />
      <ConfirmHost />
    </div>
  );
};
