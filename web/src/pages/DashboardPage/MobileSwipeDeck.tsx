import { Check, ChevronLeft, ChevronRight, FolderInput, Inbox, Loader2, MoreHorizontal, Sparkles, Star, X } from 'lucide-react';
import { useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { MediaCover } from '@/components/app/MediaCover';
import { Sheet } from '@/components/app/Sheet';
import { episodeLabel, friendlySourceName, mediaTypeLabel, relativeTime } from '@/lib/format';
import { openSubmitDialog } from '@/lib/submitDialog';
import { allows, type PostedAction } from '@/lib/taskActions';
import type { IInboxItem } from '@/lib/types';
import { cn } from '@/lib/utils';
import type { InboxTab } from '@/pages/InboxPage/inbox';

export function MobileSwipeDeck({
  tab,
  pendingCount,
  manualCount,
  onTabChange,
  items,
  selectedIndex,
  onSelectIndex,
  dirs,
  dir,
  onDirChange,
  busy,
  onOpenDetail,
  onAct,
}: {
  tab: InboxTab;
  pendingCount: number;
  manualCount: number;
  onTabChange: (next: InboxTab) => void;
  items: IInboxItem[];
  selectedIndex: number;
  onSelectIndex: (idx: number) => void;
  dirs: string[];
  dir: string;
  onDirChange: (next: string) => void;
  busy: boolean;
  onOpenDetail: (taskId: string) => void;
  onAct: (item: IInboxItem, action: PostedAction, opts?: { dir?: string }) => void;
}) {
  const [dirSheetOpen, setDirSheetOpen] = useState(false);
  const [dragX, setDragX] = useState(0);
  const touchStart = useRef<{ x: number; y: number; locked?: 'x' | 'y' } | null>(null);

  const item = items[selectedIndex] ?? items[0] ?? null;
  const total = items.length;
  const hasPrev = selectedIndex > 0;
  const hasNext = selectedIndex < total - 1;

  const onTouchStart = (e: React.TouchEvent) => {
    if (total <= 1 || e.touches.length !== 1) return;
    touchStart.current = { x: e.touches[0].clientX, y: e.touches[0].clientY };
  };

  const onTouchMove = (e: React.TouchEvent) => {
    const start = touchStart.current;
    if (!start || e.touches.length !== 1) return;
    const dx = e.touches[0].clientX - start.x;
    const dy = e.touches[0].clientY - start.y;
    if (!start.locked) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      start.locked = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y';
    }
    if (start.locked === 'x') {
      const resistance = (dx > 0 && !hasPrev) || (dx < 0 && !hasNext) ? 0.25 : 0.75;
      setDragX(Math.max(-120, Math.min(120, dx * resistance)));
    }
  };

  const onTouchEnd = () => {
    const start = touchStart.current;
    touchStart.current = null;
    if (start?.locked === 'x') {
      if (dragX <= -48 && hasNext) onSelectIndex(selectedIndex + 1);
      else if (dragX >= 48 && hasPrev) onSelectIndex(selectedIndex - 1);
    }
    setDragX(0);
  };

  if (!item) {
    return (
      <div className="flex flex-1 flex-col px-4 pt-4 pb-6 lg:hidden">
        <div className="mb-4 flex items-center justify-between">
          <h1 className="text-xl font-bold tracking-tight text-foreground">审片</h1>
          <div className="flex items-center gap-2">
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
            新抓到的磁力或 115 分享需要确认时会自动出现在这里，你也可以随时粘贴链接入库。
          </p>
          <div className="mt-6 flex items-center gap-2.5">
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
  const ep = episodeLabel(item.season, item.episodes, item.episode_pairs);
  const currentDirLabel = dir || item.save_dir_alias || '自动分类';
  const summaryLine = manual
    ? (item.explanation?.label || item.organize_error || item.error || '需要人工确认处理方式')
    : item.advice?.text
      ? `${item.advice.text} · 存至：${currentDirLabel}`
      : `${item.reason || '核对无误可直接入库'} · 存至：${currentDirLabel}`;

  const canApprove = allows(item.actions, 'approve');
  const canReject = allows(item.actions, 'reject');
  const canRetry = allows(item.actions, 'retry');
  const canDismiss = allows(item.actions, 'dismiss');

  return (
    <div className="flex flex-1 flex-col px-4 pt-3 pb-4 lg:hidden">
      {/* 顶栏：审片 (1/3) + 批量 */}
      <div className="mb-3 flex items-center justify-between gap-2">
        <div className="flex items-baseline gap-2">
          <h1 className="font-serif text-[22px] font-bold tracking-[0.01em] text-foreground">
            审片
          </h1>
          <span className="font-mono text-xs font-medium text-muted-foreground tabular-nums">
            ({selectedIndex + 1}/{total})
          </span>
          {(pendingCount > 0 && manualCount > 0) ? (
            <button
              type="button"
              onClick={() => onTabChange(tab === 'pending_approval' ? 'need_manual' : 'pending_approval')}
              className={cn(
                'press rounded-full px-2.5 py-0.5 text-[11px] font-semibold',
                tab === 'need_manual'
                  ? 'bg-destructive/15 text-destructive-ink'
                  : 'bg-warning/15 text-warning-ink',
              )}
            >
              {tab === 'need_manual' ? `待人工 · 切待确认(${pendingCount})` : `待人工 ${manualCount}`}
            </button>
          ) : null}
        </div>
        <div className="flex items-center gap-1.5">
          <Link
            to="/inbox"
            className="press inline-flex h-8 items-center rounded-full border border-border/80 bg-card/80 px-3 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            批量
          </Link>
          <button
            type="button"
            onClick={() => onOpenDetail(item.task_id)}
            aria-label="更多操作与详情"
            className="press grid size-8 place-items-center rounded-full border border-border/80 bg-card/80 text-muted-foreground hover:text-foreground"
          >
            <MoreHorizontal className="size-4" />
          </button>
        </div>
      </div>

      {/* 中央大海报单卡（撑满可用视口，支持触摸左右滑动） */}
      <div
        className="relative flex min-h-0 flex-1 flex-col touch-pan-y select-none"
        onTouchStart={onTouchStart}
        onTouchMove={onTouchMove}
        onTouchEnd={onTouchEnd}
      >
        <div
          className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl border border-border/90 bg-card shadow-raised transition-transform duration-150 ease-out"
          style={dragX ? { transform: `translateX(${dragX}px) rotate(${dragX * 0.02}deg)` } : undefined}
        >
          {/* 上半区：海报主视觉 + 片名与规格胶囊 */}
          <button
            type="button"
            onClick={() => onOpenDetail(item.task_id)}
            className="relative flex h-[230px] shrink-0 flex-col justify-end overflow-hidden bg-secondary text-left sm:h-[260px]"
          >
            {item.poster_path ? (
              <MediaCover
                title={item.title}
                posterPath={item.poster_path}
                mediaType={item.media_type}
                quality="w500"
                className="absolute inset-0 size-full object-cover"
              />
            ) : (
              <div className="absolute inset-0 flex flex-col items-center justify-center bg-[radial-gradient(ellipse_at_top,_color-mix(in_srgb,var(--primary)_26%,transparent),_transparent_68%),linear-gradient(160deg,#2a1f3d_0%,#14161f_55%,#0d0e13_100%)] pb-14">
                <div className="grid size-16 place-items-center rounded-2xl border border-white/10 bg-white/5 font-serif text-2xl font-bold text-white/75 shadow-inner backdrop-blur-sm">
                  {(item.title || '影').slice(0, 1)}
                </div>
              </div>
            )}
            <div className="absolute inset-0 bg-gradient-to-t from-card via-card/65 to-background/15" />

            {/* 左上角置信度/人工角标 + 右上角 TMDB 评分与时间 */}
            <div className="absolute inset-x-3 top-3 flex items-center justify-between gap-2">
              <span className={cn(
                'inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-semibold backdrop-blur-md',
                manual
                  ? 'bg-destructive/85 text-destructive-foreground'
                  : 'bg-background/75 text-success-ink ring-1 ring-success/30',
              )}>
                <Sparkles className="size-3" />
                {manual ? '需人工处理' : `推荐度 ${Math.round(item.confidence * 100)}%`}
              </span>
              <div className="flex items-center gap-1.5">
                {item.rating ? (
                  <span className="inline-flex items-center gap-0.5 rounded-full bg-black/75 px-2 py-1 font-mono text-[11px] font-bold text-[#e5a93c] backdrop-blur-md">
                    <Star className="size-2.5 fill-current" />
                    {item.rating.toFixed(1)}
                  </span>
                ) : null}
                <span className="rounded-full bg-background/70 px-2.5 py-1 font-mono text-[11px] text-foreground/85 backdrop-blur-md">
                  {relativeTime(item.created_at)}
                </span>
              </div>
            </div>

            {/* 底部片名 + 规格胶囊 */}
            <div className="relative z-10 px-4 pb-3 pt-8">
              <div className="flex items-baseline gap-2">
                <h2 className="line-clamp-2 text-[20px] font-bold leading-tight text-foreground">
                  {item.title || '尚未识别片名'}
                </h2>
                {item.year ? (
                  <span className="shrink-0 font-mono text-xs font-medium text-muted-foreground">({item.year})</span>
                ) : null}
              </div>

              <div className="mt-2 flex flex-wrap items-center gap-1.5">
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
              </div>
            </div>
          </button>

          {/* 下半区：完整剧情概览阅读区（可上下轻滑，不截断、不挤走底部按钮） */}
          <div className="flex min-h-0 flex-1 flex-col border-t border-border/60 bg-card">
            <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
              {(item.genres?.length || item.cast?.length) ? (
                <div className="mb-2 flex flex-wrap items-center gap-1.5">
                  {item.genres?.map((genre) => (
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
                  暂无 TMDB 剧情简介，可点右下角查看原始信息。
                </p>
              )}
            </div>

            {/* 状态摘要 + 详情入口 */}
            <button
              type="button"
              onClick={() => onOpenDetail(item.task_id)}
              className="flex shrink-0 items-center justify-between gap-2 border-t border-border/60 bg-secondary/35 px-4 py-2.5 text-left text-xs hover:bg-secondary/60"
            >
              <span className={cn('truncate', manual ? 'font-medium text-destructive-ink' : 'text-muted-foreground')}>
                {summaryLine}
              </span>
              <span className="shrink-0 font-medium text-primary-ink">详情 / 纠错 ›</span>
            </button>
          </div>
        </div>
      </div>

      {/* 底部拇指热区 3 大按键 */}
      <div className="mt-3.5 grid grid-cols-[1fr_1fr_1.45fr] gap-2.5">
        {manual ? (
          <>
            <button
              type="button"
              disabled={busy || !canDismiss}
              onClick={() => onAct(item, 'dismiss')}
              className="press flex h-12 items-center justify-center gap-1.5 rounded-xl border border-border bg-card text-sm font-medium text-muted-foreground hover:text-foreground disabled:opacity-40"
            >
              <X className="size-4" />
              <span>忽略</span>
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onOpenDetail(item.task_id)}
              className="press flex h-12 items-center justify-center gap-1.5 rounded-xl border border-border bg-card text-sm font-medium text-foreground disabled:opacity-40"
            >
              <span>去处理</span>
            </button>
            <button
              type="button"
              disabled={busy || !canRetry}
              onClick={() => onAct(item, 'retry')}
              className="press flex h-12 items-center justify-center gap-1.5 rounded-xl bg-primary text-sm font-bold text-primary-foreground shadow-sm disabled:opacity-40"
            >
              {busy ? <Loader2 className="size-4 animate-spin" /> : <Check className="size-4" />}
              <span>重试入库</span>
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              disabled={busy || !canReject}
              onClick={() => onAct(item, 'reject')}
              className="press flex h-12 items-center justify-center gap-1 rounded-xl border border-border bg-card text-sm font-medium text-muted-foreground hover:text-foreground disabled:opacity-40"
            >
              <X className="size-4" />
              <span>忽略</span>
            </button>
            <button
              type="button"
              disabled={busy || dirs.length === 0}
              onClick={() => setDirSheetOpen(true)}
              className="press flex h-12 items-center justify-center gap-1 rounded-xl border border-border bg-card px-2 text-sm font-medium text-foreground disabled:opacity-40"
            >
              <FolderInput className="size-4 shrink-0 text-muted-foreground" />
              <span className="truncate">{dir || '换目录'}</span>
            </button>
            <button
              type="button"
              disabled={busy || !canApprove}
              onClick={() => onAct(item, 'approve', dir ? { dir } : undefined)}
              className="press flex h-12 items-center justify-center gap-1.5 rounded-xl bg-primary text-sm font-bold text-primary-foreground shadow-sm disabled:opacity-40"
            >
              {busy ? <Loader2 className="size-4 animate-spin" /> : <Check className="size-4" />}
              <span>收进 115</span>
            </button>
          </>
        )}
      </div>

      {/* 轻量滑卡切换提示与按钮 */}
      {total > 1 ? (
        <div className="mt-2.5 flex items-center justify-center gap-3 text-[11px] text-faint">
          <button
            type="button"
            disabled={!hasPrev}
            onClick={() => onSelectIndex(selectedIndex - 1)}
            aria-label="上一条"
            className="press grid size-6 place-items-center rounded-full hover:bg-accent disabled:opacity-25"
          >
            <ChevronLeft className="size-3.5" />
          </button>
          <span>左右滑动切换下一条</span>
          <button
            type="button"
            disabled={!hasNext}
            onClick={() => onSelectIndex(selectedIndex + 1)}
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
