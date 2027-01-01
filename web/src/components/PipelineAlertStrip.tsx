import { AlertTriangle, CheckCheck, ChevronDown, ChevronUp, Loader2, RefreshCw, ShieldAlert, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import { subscriptionApi } from '@/api/subscriptions';
import { Button } from '@/components/ui/button';
import { patchDashboard, refreshDashboard } from '@/hooks/useDashboard';
import { compactEpisodes } from '@/lib/format';
import type { IDashboard, ILandingAlert } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';

const STUCK_KIND_LABEL: Record<string, string> = {
  magnet_stalled: '磁力僵死',
  magnet_waiting: '磁力下载中',
  organize_conflict: '整理冲突',
  manual_selection: '待人工选片',
  need_manual: '待人工核验',
};

function formatMins(mins: number): string {
  if (mins >= 120) return `${Math.floor(mins / 60)} 小时 ${mins % 60} 分`;
  if (mins >= 60) return `1 小时 ${mins - 60} 分`;
  return `${Math.max(1, mins)} 分钟`;
}

function formatCheckedAt(ts?: number | null): string {
  if (!ts || !Number.isFinite(ts)) return '';
  const d = new Date(ts * 1000);
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  const ss = String(d.getSeconds()).padStart(2, '0');
  return `${hh}:${mm}:${ss}`;
}

/** 全局卡点与落地告警条：默认轻量化单行（不挤占审片滑卡与影库首屏），点击以浮层展开明细与一键操作。 */
export function PipelineAlertStrip({
  dashboard,
  compact = false,
}: {
  dashboard: IDashboard | null;
  compact?: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const [triggering, setTriggering] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [dismissingKey, setDismissingKey] = useState<string | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);

  const stuck = dashboard?.stuck_manual;
  const stuckTotal = stuck?.total ?? 0;
  const landing = dashboard?.landing_alerts ?? [];
  const landingCheckedAt = dashboard?.landing_checked_at ?? null;
  const landingScanning = Boolean(dashboard?.landing_scanning);
  const landingScanProgress = dashboard?.landing_scan_progress ?? null;
  const misclassifiedCount = landing.filter((it) => it.reason === 'misclassified_as_movie').length;

  useEffect(() => {
    if (!expanded) return undefined;
    const onPointerDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setExpanded(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setExpanded(false);
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [expanded]);

  if (stuckTotal === 0 && landing.length === 0) return null;

  const triggerSync = async () => {
    setTriggering(true);
    try {
      // 不传 delay_jellyfin_sec=0：优先按缺失条目的精确 115 目录走 by_path，再按延迟扫 Jellyfin 并在扫库后自动复核
      const res = await subscriptionApi.triggerDownstream({
        moviepilot: true,
        jellyfin: true,
        use_landing_paths: true,
      });
      const parts: string[] = [];
      if (res.moviepilot) {
        if (res.moviepilot.ok) {
          const dirCount = res.moviepilot.paths?.length ?? 0;
          parts.push(
            res.moviepilot.mode === 'by_path' && dirCount > 0
              ? `已按 ${dirCount} 个 115 目录精准生成 STRM`
              : '已触发 MoviePilot STRM 同步',
          );
        } else {
          parts.push(`MP 失败：${res.moviepilot.error}`);
        }
      }
      if (res.jellyfin_scheduled_sec && res.jellyfin_scheduled_sec > 0) {
        parts.push(`${res.jellyfin_scheduled_sec} 秒后自动扫 Jellyfin 并复核`);
      } else if (res.jellyfin) {
        parts.push(res.jellyfin.ok ? '已触发 Jellyfin 扫库，约 20 秒后自动复核' : `Jellyfin 失败：${res.jellyfin.error}`);
      }
      if (res.ok) toast.success(parts.join('，') || '已触发刷新');
      else toast.error(parts.join('；') || '刷新触发失败');
      void refreshDashboard();
    } catch (err) {
      toast.error(errorMessage(err, '触发同步失败'));
    } finally {
      setTriggering(false);
    }
  };

  const reverify = async () => {
    setVerifying(true);
    try {
      const res = await subscriptionApi.verifyLanding();
      // 立即把最新核验结论（原因、缺集、核验时间、扫库状态）同步进前端，不等后台轮询
      patchDashboard((prev) => ({
        ...prev,
        landing_alerts: res.missing,
        landing_checked_at: res.checked_at ?? prev.landing_checked_at ?? null,
        landing_scanning: Boolean(res.scanning),
        landing_scan_progress: res.scan_progress ?? null,
      }));
      if (res.scanning) {
        const pct = typeof res.scan_progress === 'number' ? `（${res.scan_progress}%）` : '';
        toast.info(`Jellyfin 正在扫描媒体库${pct}，已延后核验避免误报，约 30 秒后自动复核`);
      } else {
        const absentNote = res.absent_in_storage ? `（自动清理 ${res.absent_in_storage} 条 115 已删除旧记录）` : '';
        if (res.missing.length === 0) {
          toast.success(`核验通过：115 现存近期入库均已在 Jellyfin 中可见${absentNote}`);
        } else {
          const mis = res.missing.filter((it) => it.reason === 'misclassified_as_movie').length;
          const reasonHint = mis > 0 ? `（含 ${mis} 项被误扫为电影/散装视频）` : '';
          toast.warning(`最新核验仍有 ${res.missing.length} 项异常${reasonHint}${absentNote}`);
        }
      }
      await refreshDashboard();
    } catch (err) {
      toast.error(errorMessage(err, '重新核验失败'));
    } finally {
      setVerifying(false);
    }
  };

  const dismissOne = async (item: ILandingAlert) => {
    const ids = item.task_ids?.length ? item.task_ids : [item.task_id];
    const idSet = new Set(ids);
    setDismissingKey(item.task_id);
    try {
      await subscriptionApi.dismissLanding(ids);
      patchDashboard((prev) => ({
        ...prev,
        landing_alerts: (prev.landing_alerts ?? []).filter((it) => !idSet.has(it.task_id)),
      }));
      toast.success(`已忽略「${item.title}」的落地提醒`);
      void refreshDashboard();
    } catch (err) {
      toast.error(errorMessage(err, '忽略失败'));
    } finally {
      setDismissingKey(null);
    }
  };

  const dismissAll = async () => {
    setDismissingKey('__all__');
    try {
      await subscriptionApi.dismissLanding();
      patchDashboard((prev) => ({ ...prev, landing_alerts: [] }));
      toast.success('已清除全部 Jellyfin 落地提醒');
      setExpanded(false);
      void refreshDashboard();
    } catch (err) {
      toast.error(errorMessage(err, '清除失败'));
    } finally {
      setDismissingKey(null);
    }
  };

  const landingLabel = landingScanning
    ? `Jellyfin 扫库中${typeof landingScanProgress === 'number' ? ` ${landingScanProgress}%` : ''} · 待复核`
    : misclassifiedCount === landing.length && misclassifiedCount > 0
      ? `${landing.length} 项 Jellyfin 误扫为电影`
      : `${landing.length} 项 Jellyfin 异常`;

  const compactParts: string[] = [];
  if (stuckTotal > 0) {
    compactParts.push(`${stuckTotal} 条待人工${stuck?.magnet_stalled ? `（${stuck.magnet_stalled} 僵死）` : ''}`);
  }
  if (landing.length > 0) {
    compactParts.push(landingLabel);
  }

  return (
    <div
      ref={rootRef}
      className={cn(
        'relative z-30 shrink-0 w-full',
        compact
          ? 'border-b border-destructive/25 bg-destructive/10 px-3 py-1.5 sm:px-5'
          : 'mx-auto max-w-[1440px] px-4 pt-2.5 sm:px-6 lg:px-8',
      )}
    >
      <div
        role="alert"
        className={cn(
          'flex items-center justify-between gap-2 text-xs text-foreground',
          compact
            ? ''
            : 'rounded-lg border border-destructive/35 bg-destructive/10 px-3 py-2 shadow-sm',
        )}
      >
        {/* 左侧摘要：手机端强制单行紧凑，桌面端展示完整文案 */}
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex min-w-0 flex-1 items-center gap-2 text-left"
        >
          {stuckTotal > 0 ? (
            <AlertTriangle className="size-3.5 shrink-0 text-destructive-ink" />
          ) : (
            <ShieldAlert className="size-3.5 shrink-0 text-destructive-ink" />
          )}
          <span className="truncate font-semibold text-destructive-ink md:hidden">
            {compactParts.join(' · ')}
          </span>
          <span className="hidden min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5 md:flex">
            {stuckTotal > 0 ? (
              <span className="font-semibold text-destructive-ink">
                {stuckTotal} 条任务卡在待人工
                {stuck?.magnet_stalled ? `（含 ${stuck.magnet_stalled} 条磁力僵死）` : ''}
                {stuck?.oldest_min ? ` · 最久已卡 ${formatMins(stuck.oldest_min)}` : ''}
              </span>
            ) : null}
            {landing.length > 0 ? (
              <span className="font-semibold text-destructive-ink">
                {landingScanning
                  ? `Jellyfin 正在扫描媒体库${typeof landingScanProgress === 'number' ? `（${landingScanProgress}%）` : ''}，扫完后自动复核（当前 ${landing.length} 项待确认）`
                  : `${landing.length} 项 115 现存但 Jellyfin ${misclassifiedCount === landing.length ? '误扫为电影' : '未见/缺集'}（最久 ${formatMins(landing[0].elapsed_min)}）`}
              </span>
            ) : null}
          </span>
        </button>

        {/* 右侧操作：桌面端直出高频按钮，手机端收进单键「查看」 */}
        <div className="flex shrink-0 items-center gap-1.5">
          <div className="hidden items-center gap-1.5 md:flex">
            {stuckTotal > 0 ? (
              <Link
                to="/tasks?group=manual"
                className="press inline-flex h-7 items-center rounded-md border border-destructive/40 bg-card/85 px-2.5 text-xs font-medium text-destructive-ink hover:bg-destructive/15"
              >
                处理异常
              </Link>
            ) : null}
            {landing.length > 0 ? (
              <>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 border-destructive/40 bg-card/85 px-2.5 text-xs text-destructive-ink hover:bg-destructive/15"
                  disabled={triggering}
                  title="触发 MoviePilot 生成 STRM 并扫库 Jellyfin"
                  onClick={() => void triggerSync()}
                >
                  {triggering ? <Loader2 className="size-3 animate-spin" /> : <RefreshCw className="size-3" />}
                  同步刷新
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground"
                  disabled={verifying}
                  onClick={() => void reverify()}
                >
                  {verifying ? <Loader2 className="size-3 animate-spin" /> : null}
                  重新核验
                </Button>
              </>
            ) : null}
          </div>

          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            aria-expanded={expanded}
            className="press inline-flex h-7 items-center gap-1 rounded-md border border-destructive/30 bg-card/75 px-2 text-xs font-medium text-destructive-ink hover:bg-destructive/15 md:border-transparent md:bg-transparent md:text-muted-foreground md:hover:bg-accent/60 md:hover:text-foreground"
          >
            <span>{expanded ? '收起' : '查看'}</span>
            {expanded ? <ChevronUp className="size-3.5" /> : <ChevronDown className="size-3.5" />}
          </button>
        </div>
      </div>

      {/* 浮层展开面板：不推挤审片滑卡与桌面检片台 */}
      {expanded ? (
        <div
          className={cn(
            'absolute left-3 right-3 top-full z-40 mt-1.5 max-h-[65dvh] overflow-y-auto rounded-xl border border-destructive/35 bg-popover/98 p-3.5 text-xs shadow-overlay backdrop-blur-md',
            compact ? 'sm:left-5 sm:right-5' : 'sm:left-6 sm:right-6 lg:left-8 lg:right-8',
          )}
        >
          {/* 移动端操作按钮行 + 全部忽略 */}
          <div className="mb-3 flex flex-wrap items-center gap-2 border-b border-border/70 pb-2.5">
            {stuckTotal > 0 ? (
              <Link
                to="/tasks?group=manual"
                onClick={() => setExpanded(false)}
                className="press inline-flex h-7 items-center rounded-md border border-destructive/40 bg-card px-2.5 text-xs font-medium text-destructive-ink hover:bg-destructive/15 md:hidden"
              >
                处理异常
              </Link>
            ) : null}
            {landing.length > 0 ? (
              <>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 border-destructive/40 bg-card px-2.5 text-xs text-destructive-ink hover:bg-destructive/15 md:hidden"
                  disabled={triggering}
                  title="触发 MoviePilot 生成 STRM 并扫库 Jellyfin"
                  onClick={() => void triggerSync()}
                >
                  {triggering ? <Loader2 className="size-3 animate-spin" /> : <RefreshCw className="size-3" />}
                  同步刷新
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground md:hidden"
                  disabled={verifying}
                  onClick={() => void reverify()}
                >
                  {verifying ? <Loader2 className="size-3 animate-spin" /> : null}
                  重新核验
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="ml-auto h-7 px-2 text-xs text-muted-foreground hover:text-foreground"
                  disabled={dismissingKey === '__all__'}
                  onClick={() => void dismissAll()}
                >
                  {dismissingKey === '__all__' ? <Loader2 className="size-3 animate-spin" /> : <CheckCheck className="size-3.5" />}
                  全部忽略
                </Button>
              </>
            ) : (
              <span className="text-[11px] text-muted-foreground">以下任务处于待人工状态，点任意一条直达处理，或点「处理异常」统一清理或重跑</span>
            )}
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            {stuckTotal > 0 && stuck?.items?.length ? (
              <div className="space-y-1.5">
                <div className="text-[11px] font-semibold text-muted-foreground">待人工 / 卡住任务</div>
                {stuck.items.slice(0, 8).map((it) => (
                  <Link
                    key={it.task_id}
                    to={`/tasks?group=manual&task=${encodeURIComponent(it.task_id)}`}
                    onClick={() => setExpanded(false)}
                    className="press flex items-center justify-between gap-2 rounded-lg bg-secondary/60 px-2.5 py-1.5 hover:bg-accent"
                  >
                    <div className="flex min-w-0 items-center gap-1.5">
                      <span className="truncate font-medium text-foreground">{it.title}</span>
                      {it.episodes.length ? (
                        <span className="shrink-0 font-mono text-[11px] text-muted-foreground">
                          {it.season ? `S${String(it.season).padStart(2, '0')} ` : ''}{compactEpisodes(it.episodes)}
                        </span>
                      ) : null}
                      <span className="shrink-0 whitespace-nowrap rounded bg-destructive/15 px-1.5 py-0.5 text-[10px] font-medium text-destructive-ink">
                        {STUCK_KIND_LABEL[it.kind] ?? '待人工'}
                      </span>
                    </div>
                    <span className="flex shrink-0 items-center gap-1 font-mono text-[11px] text-faint">
                      已卡 {formatMins(it.stuck_min)}
                      <span className="font-sans font-medium text-primary-ink">去处理 ›</span>
                    </span>
                  </Link>
                ))}
              </div>
            ) : null}

            {landing.length > 0 ? (
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
                  <span className="font-semibold">
                    115 现存但 Jellyfin 异常（按 TMDB ID + 精确目录路径核验）
                  </span>
                  {landingCheckedAt ? (
                    <span className="font-mono text-[10.5px] text-faint">
                      上次核验 {formatCheckedAt(landingCheckedAt)}
                    </span>
                  ) : null}
                </div>
                {landingScanning ? (
                  <div className="flex items-center gap-1.5 rounded-lg border border-primary/30 bg-primary/10 px-2.5 py-1.5 text-[11px] text-primary-ink">
                    <Loader2 className="size-3 shrink-0 animate-spin" />
                    <span>
                      Jellyfin 正在扫描媒体库
                      {typeof landingScanProgress === 'number' ? `（${landingScanProgress}%）` : ''}
                      ，本次核验已延后避免中途误报，扫完后约 30 秒自动复核。
                    </span>
                  </div>
                ) : null}
                {landing.slice(0, 10).map((item) => {
                  const checkedText = formatCheckedAt(item.checked_at ?? landingCheckedAt);
                  return (
                    <div key={`${item.task_id}-${item.reason ?? 'x'}`} className="rounded-lg bg-secondary/60 px-2.5 py-1.5">
                      <div className="flex items-center justify-between gap-2">
                        <div className="min-w-0 truncate">
                          <span className="font-medium text-foreground">{item.title}</span>
                          {item.reason === 'misclassified_as_movie' ? (
                            <span className="ml-1.5 rounded bg-warn/15 px-1.5 py-0.5 text-[10px] font-medium text-warn-ink">
                              误扫为电影/散装视频
                            </span>
                          ) : item.media_type === 'tv' && item.missing_episodes.length ? (
                            <span className="ml-1.5 font-mono text-[11px] text-destructive-ink">
                              {item.season ? `S${String(item.season).padStart(2, '0')} ` : ''}缺 {compactEpisodes(item.missing_episodes)}
                            </span>
                          ) : (
                            <span className="ml-1.5 font-mono text-[11px] text-destructive-ink">未扫入</span>
                          )}
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          <span className="font-mono text-[11px] text-faint">
                            已过 {formatMins(item.elapsed_min)}
                            {checkedText ? ` · ${checkedText}` : ''}
                          </span>
                          <button
                            type="button"
                            title="忽略此条落地提醒"
                            aria-label={`忽略 ${item.title}`}
                            disabled={dismissingKey === item.task_id}
                            onClick={() => void dismissOne(item)}
                            className="press grid size-5 place-items-center rounded text-faint hover:bg-accent hover:text-foreground"
                          >
                            {dismissingKey === item.task_id ? <Loader2 className="size-3 animate-spin" /> : <X className="size-3" />}
                          </button>
                        </div>
                      </div>
                      {item.reason === 'misclassified_as_movie' && item.reason_detail ? (
                        <div className="mt-0.5 text-[11px] text-muted-foreground">{item.reason_detail}</div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
