import {
  Activity, Ban, Check, ChevronLeft, ChevronRight, Copy, FolderInput, Inbox, Loader2, Search, ShieldCheck, Sparkles, Star, Trash2, X,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import { MediaCover } from '@/components/app/MediaCover';
import { Sheet } from '@/components/app/Sheet';
import { confirmAbandon } from '@/lib/conflict';
import { episodeLabel, friendlySourceName, mediaTypeLabel, posterUrl, relativeTime } from '@/lib/format';
import { openSubmitDialog } from '@/lib/submitDialog';
import { allows, type PostedAction } from '@/lib/taskActions';
import type { IInboxItem } from '@/lib/types';
import { cn, copyText } from '@/lib/utils';
import type { InboxTab } from '@/pages/InboxPage/inbox';

type SwipeDir = 'next' | 'prev';

const EXIT_DURATION_MS = 155;

export function MobileSwipeDeck({
  tab,
  pendingCount,
  manualCount,
  inFlightCount,
  recentDoneCount,
  onTabChange,
  items,
  selectedIndex,
  onSelectIndex,
  dirs,
  dir,
  onDirChange,
  busy,
  onOpenDetail,
  onResolveConflict,
  onOpenProgress,
  onAct,
  onIgnoreWork,
}: {
  tab: InboxTab;
  pendingCount: number;
  manualCount: number;
  inFlightCount: number;
  recentDoneCount: number;
  onTabChange: (next: InboxTab) => void;
  items: IInboxItem[];
  selectedIndex: number;
  onSelectIndex: (idx: number) => void;
  dirs: string[];
  dir: string;
  onDirChange: (next: string) => void;
  busy: boolean;
  onOpenDetail: (taskId: string) => void;
  onResolveConflict?: (taskId: string) => void;
  onOpenProgress: () => void;
  onAct: (item: IInboxItem, action: PostedAction, opts?: { dir?: string }) => void;
  onIgnoreWork: (item: IInboxItem) => void;
}) {
  const [dirSheetOpen, setDirSheetOpen] = useState(false);
  const [copiedTaskId, setCopiedTaskId] = useState<string | null>(null);
  const [dragX, setDragX] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [exitDir, setExitDir] = useState<SwipeDir | null>(null);
  const [enterDir, setEnterDir] = useState<SwipeDir | null>(null);

  const touchStart = useRef<{ x: number; y: number; time: number; locked?: 'x' | 'y' } | null>(null);
  const exitTimer = useRef<number | null>(null);

  const item = items[selectedIndex] ?? items[0] ?? null;
  const total = items.length;
  const hasPrev = selectedIndex > 0;
  const hasNext = selectedIndex < total - 1;

  useEffect(() => () => {
    if (exitTimer.current !== null) window.clearTimeout(exitTimer.current);
  }, []);

  const triggerSwitch = (direction: SwipeDir) => {
    if (exitDir !== null) return;
    if (direction === 'next' && !hasNext) return;
    if (direction === 'prev' && !hasPrev) return;
    const targetIdx = direction === 'next' ? selectedIndex + 1 : selectedIndex - 1;
    setDragging(false);
    setDragX(0);
    setExitDir(direction);
    if (exitTimer.current !== null) window.clearTimeout(exitTimer.current);
    exitTimer.current = window.setTimeout(() => {
      exitTimer.current = null;
      setExitDir(null);
      setEnterDir(direction);
      onSelectIndex(targetIdx);
    }, EXIT_DURATION_MS);
  };

  const onTouchStart = (e: React.TouchEvent) => {
    if (total <= 1 || exitDir !== null || e.touches.length !== 1) return;
    touchStart.current = {
      x: e.touches[0].clientX,
      y: e.touches[0].clientY,
      time: performance.now(),
    };
  };

  const onTouchMove = (e: React.TouchEvent) => {
    const start = touchStart.current;
    if (!start || exitDir !== null || e.touches.length !== 1) return;
    const dx = e.touches[0].clientX - start.x;
    const dy = e.touches[0].clientY - start.y;
    if (!start.locked) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      start.locked = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y';
      if (start.locked === 'x') {
        setDragging(true);
        setEnterDir(null);
      }
    }
    if (start.locked === 'x') {
      const blocked = (dx > 0 && !hasPrev) || (dx < 0 && !hasNext);
      const nextX = blocked ? Math.max(-56, Math.min(56, dx * 0.28)) : Math.max(-220, Math.min(220, dx));
      setDragX(nextX);
    }
  };

  const onTouchEnd = () => {
    const start = touchStart.current;
    touchStart.current = null;
    if (start?.locked === 'x') {
      const elapsed = Math.max(16, performance.now() - start.time);
      const velocity = Math.abs(dragX) / elapsed;
      const shouldNext = hasNext && (dragX <= -54 || (dragX <= -24 && velocity >= 0.42));
      const shouldPrev = hasPrev && (dragX >= 54 || (dragX >= 24 && velocity >= 0.42));
      if (shouldNext) {
        triggerSwitch('next');
        return;
      }
      if (shouldPrev) {
        triggerSwitch('prev');
        return;
      }
    }
    setDragging(false);
    setDragX(0);
  };

  const progressPill = inFlightCount > 0 ? (
    <button
      type="button"
      onClick={onOpenProgress}
      aria-label={`查看 ${inFlightCount} 个进行中的转存进度`}
      className="press inline-flex h-8 items-center gap-1.5 rounded-full border border-info/40 bg-info/15 px-2.5 text-xs font-semibold text-info-ink"
    >
      <span className="size-1.5 animate-pulse rounded-full bg-info-ink" />
      <span className="tabular-nums">转存中 {inFlightCount}</span>
    </button>
  ) : recentDoneCount > 0 ? (
    <button
      type="button"
      onClick={onOpenProgress}
      aria-label="查看转存进度与最近入库"
      title="转存进度与最近入库"
      className="press grid size-8 place-items-center rounded-full border border-border/80 bg-card/80 text-muted-foreground hover:text-foreground"
    >
      <Activity className="size-3.5" />
    </button>
  ) : null;

  if (!item) {
    return (
      <div className="flex flex-1 flex-col px-4 pt-4 pb-6 lg:hidden">
        <div className="mb-4 flex items-center justify-between gap-2">
          <h1 className="text-xl font-bold tracking-tight text-foreground">审片</h1>
          <div className="flex items-center gap-2">
            {progressPill}
            {manualCount > 0 && tab === 'pending_approval' ? (
              <button
                type="button"
                onClick={() => onTabChange('need_manual')}
                className="press rounded-full bg-destructive/15 px-3 py-1 text-xs font-semibold text-destructive-ink"
              >
                待人工 {manualCount}
              </button>
            ) : null}
            {pendingCount > 0 && tab === 'need_manual' ? (
              <button
                type="button"
                onClick={() => onTabChange('pending_approval')}
                className="press rounded-full bg-primary/15 px-3 py-1 text-xs font-semibold text-primary-ink"
              >
                待确认 {pendingCount}
              </button>
            ) : null}
          </div>
        </div>

        <div className="flex flex-1 flex-col items-center justify-center rounded-2xl border border-border/80 bg-card/70 px-6 py-14 text-center">
          <div className="grid size-12 place-items-center rounded-2xl bg-success/15 text-success-ink">
            <Inbox className="size-6" />
          </div>
          <h2 className="mt-4 text-base font-semibold text-foreground">
            {tab === 'pending_approval' ? '当前全部审完啦' : '没有需要人工处理的异常'}
          </h2>
          <p className="mt-1.5 max-w-[260px] text-xs leading-5 text-muted-foreground">
            {inFlightCount > 0
              ? `当前有 ${inFlightCount} 个任务正在 115 转存或整理中，可随时点下方按钮查看进度。`
              : '新抓到的磁力或 115 分享需要确认时会自动出现在这里，你也可以随时搜片或粘贴链接直存 115。'}
          </p>
          <div className="mt-6 flex flex-wrap items-center justify-center gap-2.5">
            {inFlightCount > 0 ? (
              <button
                type="button"
                onClick={onOpenProgress}
                className="press inline-flex h-10 items-center gap-1.5 rounded-xl bg-info/20 px-4 text-xs font-semibold text-info-ink ring-1 ring-info/40"
              >
                <Activity className="size-3.5" />
                查看转存进度 ({inFlightCount})
              </button>
            ) : null}
            <button
              type="button"
              onClick={() => openSubmitDialog({ tab: 'search' })}
              className="press inline-flex h-10 items-center gap-1.5 rounded-xl bg-primary px-4 text-xs font-semibold text-primary-foreground shadow-sm"
            >
              搜片 / 粘贴链接
            </button>
            <Link
              to="/library"
              className="press inline-flex h-10 items-center rounded-xl border border-border bg-secondary px-4 text-xs font-medium text-foreground"
            >
              去影库看看
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const manual = item.state === 'need_manual';
  const recheckActive = Boolean(manual && item.cloud_recheck?.active);
  const ep = episodeLabel(item.season, item.episodes, item.episode_pairs);
  const currentDirLabel = dir || item.save_dir_alias || '自动分类';
  const summaryLine = manual
    ? recheckActive
      ? item.cloud_recheck?.is_magnet
        ? `115 磁力云下载蹲守中${item.cloud_recheck.count ? `（已复查 ${item.cloud_recheck.count} 次）` : ''} · 下完自动入库`
        : `115 后台自动核验中${item.cloud_recheck?.count ? `（已复查 ${item.cloud_recheck.count} 次）` : ''} · 到齐自动入库`
      : (item.explanation?.label || item.organize_error || item.error || '需要人工确认处理方式')
    : item.advice?.text
      ? `${item.advice.text} · 存至：${currentDirLabel}`
      : `${item.reason || '核对无误可直接入库'} · 存至：${currentDirLabel}`;

  const canApprove = allows(item.actions, 'approve');
  const canReject = allows(item.actions, 'reject');
  const canRetry = allows(item.actions, 'retry');
  const canDismiss = allows(item.actions, 'dismiss');
  const canAbandon = allows(item.actions, 'abandon');
  const canReconcile = allows(item.actions, 'reconcile');
  const canAcceptPartial = allows(item.actions, 'accept_partial');
  const canReorganize = allows(item.actions, 'reorganize');
  const canResolveConflict = allows(item.actions, 'resolve_conflict');
  const canIgnoreWork = allows(item.actions, 'ignore_work');
  const searchTitle = (item.title ?? '').trim();

  const backdropSrc = posterUrl(item.backdrop_path, 'w780');
  const blurredPosterSrc = !backdropSrc ? posterUrl(item.poster_path, 'w342') : null;

  const cardStyle: React.CSSProperties | undefined = exitDir
    ? {
        transform: `translate3d(${exitDir === 'next' ? '-105%' : '105%'}, 0, 0) rotate(${exitDir === 'next' ? '-4.5deg' : '4.5deg'}) scale(0.96)`,
        opacity: 0,
        transition: `transform ${EXIT_DURATION_MS}ms cubic-bezier(0.22, 1, 0.36, 1), opacity ${EXIT_DURATION_MS}ms ease-out`,
        willChange: 'transform, opacity',
      }
    : dragging
      ? {
          transform: `translate3d(${dragX}px, 0, 0) rotate(${dragX * 0.022}deg)`,
          opacity: Math.max(0.72, 1 - Math.abs(dragX) / 560),
          transition: 'none',
          willChange: 'transform, opacity',
        }
      : {
          transform: 'translate3d(0, 0, 0)',
          opacity: 1,
          transition: 'transform 260ms cubic-bezier(0.22, 1, 0.36, 1), opacity 220ms ease-out',
        };

  const dragProgress = Math.min(1, Math.abs(dragX) / 60);
  const originalTitle = (item.original_title ?? '').trim();
  const cleanGenres = (item.genres ?? [])
    .map((g) => g.replace('（剧集）', '').replace('（电影）', '').trim())
    .filter(Boolean);

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden px-4 pt-2.5 pb-1.5 lg:hidden">
      {/* 顶栏：审片 (1/3) + 转存中胶囊 + 批量（不再接收在卡片底部右下拇指区） */}
      <div className="mb-2.5 flex shrink-0 items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <h1 className="shrink-0 font-serif text-[21px] font-bold tracking-[0.01em] text-foreground">
            审片
          </h1>
          <span className="shrink-0 font-mono text-xs font-medium text-muted-foreground tabular-nums">
            ({selectedIndex + 1}/{total})
          </span>
          {(pendingCount > 0 && manualCount > 0) ? (
            <button
              type="button"
              onClick={() => onTabChange(tab === 'pending_approval' ? 'need_manual' : 'pending_approval')}
              className={cn(
                'press shrink-0 whitespace-nowrap rounded-full px-2.5 py-0.5 text-[11px] font-semibold',
                tab === 'need_manual'
                  ? 'bg-destructive/15 text-destructive-ink'
                  : 'bg-warning/15 text-warning-ink',
              )}
            >
              {tab === 'need_manual' ? `待人工 · 切待确认(${pendingCount})` : `待人工 ${manualCount}`}
            </button>
          ) : null}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {progressPill}
          <Link
            to="/inbox"
            className="press inline-flex h-8 items-center rounded-full border border-border/80 bg-card/80 px-3 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            批量
          </Link>
        </div>
      </div>

      {/* 中央一体化完整卡片（剧照头图 + 剧情滚动 + 状态条 + 卡片底栏三键），与底部悬浮 Dock 形成清晰双层结构 */}
      <div
        className="relative flex min-h-0 flex-1 flex-col overflow-hidden touch-pan-y select-none"
        onTouchStart={onTouchStart}
        onTouchMove={onTouchMove}
        onTouchEnd={onTouchEnd}
        onTouchCancel={onTouchEnd}
      >
        {/* 拖拽方向浮层提示 */}
        {dragging && dragX < -16 && hasNext ? (
          <div
            aria-hidden
            style={{ opacity: dragProgress }}
            className="pointer-events-none absolute right-3 top-1/2 z-20 -translate-y-1/2 rounded-full bg-background/85 px-2.5 py-1 text-[11px] font-semibold text-primary-ink shadow-md ring-1 ring-primary/35 backdrop-blur-md"
          >
            下一条 ›
          </div>
        ) : null}
        {dragging && dragX > 16 && hasPrev ? (
          <div
            aria-hidden
            style={{ opacity: dragProgress }}
            className="pointer-events-none absolute left-3 top-1/2 z-20 -translate-y-1/2 rounded-full bg-background/85 px-2.5 py-1 text-[11px] font-semibold text-primary-ink shadow-md ring-1 ring-primary/35 backdrop-blur-md"
          >
            ‹ 上一条
          </div>
        ) : null}

        <div
          key={item.task_id}
          style={cardStyle}
          className={cn(
            'flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl border border-border/90 bg-card shadow-raised',
            !dragging && !exitDir && enterDir === 'next' && 'animate-card-in-next',
            !dragging && !exitDir && enterDir === 'prev' && 'animate-card-in-prev',
          )}
        >
          {/* 上半区：横版剧照头图 + 左下完整 2:3 竖海报 + 右侧标题/原名复制/规格 */}
          <div
            role="button"
            tabIndex={0}
            onClick={() => onOpenDetail(item.task_id)}
            onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpenDetail(item.task_id); } }}
            className="relative shrink-0 cursor-pointer overflow-hidden bg-secondary px-4 pt-3 pb-3.5 text-left"
          >
            {backdropSrc ? (
              <img
                src={backdropSrc}
                alt=""
                aria-hidden
                className="pointer-events-none absolute inset-0 size-full object-cover object-center opacity-55"
              />
            ) : blurredPosterSrc ? (
              <img
                src={blurredPosterSrc}
                alt=""
                aria-hidden
                className="pointer-events-none absolute inset-0 size-full scale-110 object-cover object-center opacity-40 blur-xl"
              />
            ) : (
              <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_top,_color-mix(in_srgb,var(--primary)_26%,transparent),_transparent_70%),linear-gradient(160deg,#2a1f3d_0%,#14161f_60%,#0d0e13_100%)]" />
            )}
            <div className="pointer-events-none absolute inset-0 bg-gradient-to-t from-card via-card/70 to-background/30" />

            {/* 顶部角标：左状态 / 右评分+时间 */}
            <div className="relative z-10 flex items-center justify-between gap-2">
              <span className={cn(
                'inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold backdrop-blur-md',
                manual
                  ? 'bg-destructive/85 text-destructive-foreground'
                  : 'bg-background/75 text-success-ink ring-1 ring-success/30',
              )}>
                <Sparkles className="size-3" />
                {manual ? '需人工处理' : `推荐度 ${Math.round(item.confidence * 100)}%`}
              </span>
              <div className="flex items-center gap-1.5">
                {item.rating ? (
                  <span className="inline-flex items-center gap-0.5 rounded-full bg-black/75 px-2 py-0.5 font-mono text-[11px] font-bold text-[#e5a93c] backdrop-blur-md">
                    <Star className="size-2.5 fill-current" />
                    {item.rating.toFixed(1)}
                  </span>
                ) : null}
                <span className="rounded-full bg-background/70 px-2.5 py-0.5 font-mono text-[11px] text-foreground/85 backdrop-blur-md">
                  {relativeTime(item.created_at)}
                </span>
              </div>
            </div>

            {/* 主体图文：左完整 2:3 竖海报 + 右片名/原名/规格 */}
            <div className="relative z-10 mt-3 flex items-end gap-3.5">
              <MediaCover
                title={item.title}
                posterPath={item.poster_path} backdropPath={item.backdrop_path}
                mediaType={item.media_type}
                quality="w342"
                className="w-[78px] shrink-0 rounded-lg shadow-xl ring-1 ring-white/15"
              />
              <div className="min-w-0 flex-1 space-y-1 pb-0.5">
                <div className="flex items-baseline gap-1.5">
                  <h2 className="line-clamp-2 text-[18px] font-bold leading-snug text-foreground">
                    {item.title || '尚未识别片名'}
                  </h2>
                  {item.year ? (
                    <span className="shrink-0 font-mono text-xs font-medium text-muted-foreground">({item.year})</span>
                  ) : null}
                </div>

                {originalTitle && originalTitle !== item.title ? (
                  <div className="flex items-center gap-1 min-w-0">
                    <p className="truncate text-[11.5px] text-muted-foreground">{originalTitle}</p>
                    <button
                      type="button"
                      aria-label="复制原片名"
                      title="复制原片名"
                      onClick={(e) => {
                        e.stopPropagation();
                        copyText(originalTitle).then(() => {
                          setCopiedTaskId(item.task_id);
                          toast.success('已复制原片名');
                          window.setTimeout(() => setCopiedTaskId((cur) => (cur === item.task_id ? null : cur)), 1500);
                        }).catch(() => toast.error('无法访问剪贴板'));
                      }}
                      className="press grid size-5 shrink-0 place-items-center rounded text-muted-foreground/85 hover:bg-background/70 hover:text-foreground"
                    >
                      {copiedTaskId === item.task_id ? <Check className="size-3 text-success-ink" /> : <Copy className="size-3" />}
                    </button>
                  </div>
                ) : null}

                <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                  {item.resolution ? (
                    <span className="rounded-md bg-primary px-2 py-0.5 font-mono text-[11px] font-bold text-primary-foreground">
                      {item.resolution}
                    </span>
                  ) : null}
                  {ep ? (
                    <span className="rounded-md bg-accent/90 px-2 py-0.5 font-mono text-[11px] font-semibold text-foreground">
                      {ep}
                    </span>
                  ) : (
                    <span className="rounded-md bg-accent/90 px-2 py-0.5 text-[11px] font-medium text-foreground">
                      {mediaTypeLabel(item.media_type)}
                    </span>
                  )}
                  {item.size ? (
                    <span className="rounded-md bg-background/80 px-2 py-0.5 font-mono text-[11px] text-foreground/90 ring-1 ring-border/80">
                      {item.size}
                    </span>
                  ) : null}
                  <span className="rounded-md bg-background/80 px-2 py-0.5 text-[11px] text-muted-foreground ring-1 ring-border/80">
                    {friendlySourceName(item.source)}
                  </span>
                  {item.subtitle_status ? (
                    <span className={item.subtitle_status.status === 'zh'
                      ? 'rounded-md bg-success/20 px-2 py-0.5 text-[11px] font-medium text-success-ink ring-1 ring-success/40'
                      : item.subtitle_status.status === 'none' || item.subtitle_status.status === 'unknown'
                        ? 'rounded-md bg-warning/20 px-2 py-0.5 text-[11px] font-medium text-warning-ink ring-1 ring-warning/40'
                        : 'rounded-md bg-background/80 px-2 py-0.5 text-[11px] text-foreground/90 ring-1 ring-border/80'}>
                      {item.subtitle_status.label}
                    </span>
                  ) : null}
                  {item.subtitle_precheck ? (<span className={item.subtitle_precheck.status === 'available' ? 'rounded-md bg-success/20 px-2 py-0.5 text-[11px] font-medium text-success-ink ring-1 ring-success/40' : 'rounded-md bg-warning/20 px-2 py-0.5 text-[11px] font-medium text-warning-ink ring-1 ring-warning/40'}>{item.subtitle_precheck.label}</span>) : null}
                </div>
              </div>
            </div>
          </div>

          {/* 中段：完整剧情概览阅读区（可内部上下轻滑，不挤出底部操作键） */}
          <div className="flex min-h-0 flex-1 flex-col border-t border-border/60 bg-card">
            <div className="min-h-0 flex-1 overflow-y-auto px-4 py-2.5">
              {(cleanGenres.length > 0 || item.cast?.length) ? (
                <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
                  {cleanGenres.map((genre) => (
                    <span
                      key={genre}
                      className="rounded-md bg-secondary px-2 py-0.5 text-[11px] font-medium text-foreground/85"
                    >
                      {genre}
                    </span>
                  ))}
                  {item.cast?.length ? (
                    <span className="text-[11px] text-muted-foreground">
                      主演：{item.cast.join(' / ')}
                    </span>
                  ) : null}
                </div>
              ) : null}

              {item.overview ? (
                <p className="text-[13px] leading-6 text-foreground/90">
                  {item.overview}
                </p>
              ) : (
                <p className="text-xs leading-5 text-muted-foreground">
                  暂无剧情简介，可点下方查看原始信息。
                </p>
              )}

              {item.metadata_source && item.metadata_source !== 'TMDB' ? (
                <p className="mt-1.5 text-[11px] text-faint">
                  资料来源：{item.metadata_source}（TMDB 暂未收录）
                </p>
              ) : null}
            </div>

            {/* 状态摘要 + 详情入口 */}
            <button
              type="button"
              onClick={() => onOpenDetail(item.task_id)}
              className="flex shrink-0 items-start justify-between gap-2 border-t border-border/50 bg-secondary/25 px-4 py-2 text-left text-xs hover:bg-secondary/50"
            >
              <span className={cn(
                'min-w-0 break-words leading-5',
                recheckActive ? 'font-medium text-warning-ink' : manual ? 'font-medium text-destructive-ink' : 'text-muted-foreground',
              )}>
                {summaryLine}
              </span>
              <span className="shrink-0 pt-0.5 font-medium text-primary-ink">{recheckActive ? '进度 / 详情 ›' : '详情 / 纠错 ›'}</span>
            </button>

            {/* 融合进卡片底部的三大操作键，和下方全局 Dock 彻底拉开层次 */}
            <div className={'grid shrink-0 grid-cols-[1fr_1fr_1.35fr_auto] gap-2 border-t border-border/55 bg-secondary/15 px-3 py-2.5'}>
              {manual ? (
                <>
                  {canAbandon ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void confirmAbandon(item.title, item.transfer_partial).then((ok) => { if (ok) onAct(item, 'abandon'); })}
                      className="press flex h-10 items-center justify-center gap-1 rounded-xl bg-destructive/12 px-2 text-[13px] font-medium text-destructive-ink hover:bg-destructive/18 disabled:opacity-40"
                    >
                      <Trash2 className="size-3.5 shrink-0" />
                      <span className="truncate">取消任务</span>
                    </button>
                  ) : (
                    <button
                      type="button"
                      disabled={busy || !canDismiss}
                      onClick={() => onAct(item, 'dismiss')}
                      className="press flex h-10 items-center justify-center gap-1 rounded-xl bg-secondary px-2 text-[13px] font-medium text-muted-foreground hover:text-foreground disabled:opacity-40"
                    >
                      <X className="size-3.5 shrink-0" />
                      <span className="truncate">忽略</span>
                    </button>
                  )}
                  {searchTitle ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => openSubmitDialog({
                        tab: 'search',
                        source: 'all',
                        query: searchTitle,
                        originalTitle: originalTitle || undefined,
                        replaceTask: { taskId: item.task_id, title: searchTitle },
                      })}
                      className="press flex h-10 items-center justify-center gap-1 rounded-xl bg-secondary px-2 text-[13px] font-medium text-foreground hover:bg-accent disabled:opacity-40"
                    >
                      <Search className="size-3.5 shrink-0 text-primary-ink" />
                      <span className="truncate">换源重搜</span>
                    </button>
                  ) : (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onOpenDetail(item.task_id)}
                      className="press flex h-10 items-center justify-center gap-1 rounded-xl bg-secondary px-2 text-[13px] font-medium text-foreground disabled:opacity-40"
                    >
                      <span>去处理</span>
                    </button>
                  )}
                  {canAcceptPartial ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onAct(item, 'accept_partial')}
                      className="press flex h-10 items-center justify-center gap-1.5 rounded-xl bg-primary px-2 text-[13px] font-bold text-primary-foreground shadow-sm disabled:opacity-40"
                    >
                      {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5 shrink-0" />}
                      <span className="truncate">按已到继续</span>
                    </button>
                  ) : canReconcile ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onAct(item, 'reconcile')}
                      className="press flex h-10 items-center justify-center gap-1.5 rounded-xl bg-primary px-2 text-[13px] font-bold text-primary-foreground shadow-sm disabled:opacity-40"
                    >
                      {busy ? <Loader2 className="size-3.5 animate-spin" /> : <ShieldCheck className="size-3.5 shrink-0" />}
                      <span className="truncate">核验转存</span>
                    </button>
                  ) : canResolveConflict ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => (onResolveConflict ? onResolveConflict(item.task_id) : onOpenDetail(item.task_id))}
                      className="press flex h-10 items-center justify-center gap-1.5 rounded-xl bg-primary px-2 text-[13px] font-bold text-primary-foreground shadow-sm disabled:opacity-40"
                    >
                      <span className="truncate">处理冲突</span>
                    </button>
                  ) : canReorganize ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onAct(item, 'reorganize')}
                      className="press flex h-10 items-center justify-center gap-1.5 rounded-xl bg-primary px-2 text-[13px] font-bold text-primary-foreground shadow-sm disabled:opacity-40"
                    >
                      {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5 shrink-0" />}
                      <span className="truncate">重新整理</span>
                    </button>
                  ) : canRetry ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onAct(item, 'retry')}
                      className="press flex h-10 items-center justify-center gap-1.5 rounded-xl bg-primary px-2 text-[13px] font-bold text-primary-foreground shadow-sm disabled:opacity-40"
                    >
                      {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5 shrink-0" />}
                      <span className="truncate">重试入库</span>
                    </button>
                  ) : (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onOpenDetail(item.task_id)}
                      className="press flex h-10 items-center justify-center gap-1.5 rounded-xl bg-primary px-2 text-[13px] font-bold text-primary-foreground shadow-sm disabled:opacity-40"
                    >
                      <span className="truncate">去处理</span>
                    </button>
                  )}
                </>
              ) : (
                <>
                  <button
                    type="button"
                    disabled={busy || !canReject}
                    onClick={() => onAct(item, 'reject')}
                    className="press flex h-10 items-center justify-center gap-1 rounded-xl bg-secondary px-2 text-[13px] font-medium text-muted-foreground hover:text-foreground disabled:opacity-40"
                  >
                    <X className="size-3.5 shrink-0" />
                    <span className="truncate">忽略</span>
                  </button>
                  <button
                    type="button"
                    disabled={busy || dirs.length === 0}
                    onClick={() => setDirSheetOpen(true)}
                    className="press flex h-10 items-center justify-center gap-1 rounded-xl bg-secondary px-2 text-[13px] font-medium text-foreground disabled:opacity-40"
                  >
                    <FolderInput className="size-3.5 shrink-0 text-muted-foreground" />
                    <span className="truncate">{dir || '换目录'}</span>
                  </button>
                  <button
                    type="button"
                    disabled={busy || !canApprove}
                    onClick={() => onAct(item, 'approve', dir ? { dir } : undefined)}
                    className="press flex h-10 items-center justify-center gap-1.5 rounded-xl bg-primary px-2 text-[13px] font-bold text-primary-foreground shadow-sm disabled:opacity-40"
                  >
                    {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5 shrink-0" />}
                    <span className="truncate">入库</span>
                  </button>
                </>
              )}
              <button
                  type="button"
                  disabled={busy || !canIgnoreWork}
                  onClick={() => onIgnoreWork(item)}
                  aria-label="不再接收这部作品"
                  title="不再接收：拉黑这部作品并清理审片中同作品任务"
                  className="press grid h-10 w-10 place-items-center rounded-xl border border-destructive/30 bg-destructive/10 text-destructive-ink transition-colors hover:bg-destructive/20 disabled:opacity-50"
                >
                <Ban className="size-4" />
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* 轻量滑卡切换提示与按钮（位于完整卡片与底部悬浮 Dock 之间，视觉清爽呼吸感） */}
      {total > 1 ? (
        <div className="mt-2 flex shrink-0 items-center justify-center gap-3 text-[11px] text-faint">
          <button
            type="button"
            disabled={!hasPrev || exitDir !== null}
            onClick={() => triggerSwitch('prev')}
            aria-label="上一条"
            className="press grid size-6 place-items-center rounded-full hover:bg-accent disabled:opacity-25"
          >
            <ChevronLeft className="size-3.5" />
          </button>
          <span>左右滑动切换下一条</span>
          <button
            type="button"
            disabled={!hasNext || exitDir !== null}
            onClick={() => triggerSwitch('next')}
            aria-label="下一条"
            className="press grid size-6 place-items-center rounded-full hover:bg-accent disabled:opacity-25"
          >
            <ChevronRight className="size-3.5" />
          </button>
        </div>
      ) : null}

      {/* 换目录浮层 */}
      <Sheet open={dirSheetOpen} onOpenChange={setDirSheetOpen} title="选择 115 保存目录" side="right">
        <div className="space-y-1.5 pb-2">
          <button
            type="button"
            onClick={() => { onDirChange(''); setDirSheetOpen(false); }}
            className={cn(
              'press flex w-full items-center justify-between rounded-xl px-3.5 py-3 text-left text-sm',
              !dir ? 'bg-primary/15 font-semibold text-primary-ink' : 'bg-secondary/70 text-foreground hover:bg-accent',
            )}
          >
            <span>按分类自动落盘（推荐）</span>
            {!dir ? <Check className="size-4" /> : null}
          </button>
          {dirs.map((name) => (
            <button
              key={name}
              type="button"
              onClick={() => { onDirChange(name); setDirSheetOpen(false); }}
              className={cn(
                'press flex w-full items-center justify-between rounded-xl px-3.5 py-3 text-left text-sm',
                dir === name ? 'bg-primary/15 font-semibold text-primary-ink' : 'bg-secondary/70 text-foreground hover:bg-accent',
              )}
            >
              <span>{name}</span>
              {dir === name ? <Check className="size-4" /> : null}
            </button>
          ))}
        </div>
      </Sheet>
    </div>
  );
}
