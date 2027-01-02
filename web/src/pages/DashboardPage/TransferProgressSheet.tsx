import { ArrowRight, CheckCircle2, CloudDownload, Loader2, RefreshCw } from 'lucide-react';
import { Link } from 'react-router-dom';
import { MediaCover } from '@/components/app/MediaCover';
import { Sheet } from '@/components/app/Sheet';
import { Button } from '@/components/ui/button';
import { episodeLabel, relativeTime } from '@/lib/format';
import { STATE_META } from '@/lib/status';
import type { IInboxItem, ITaskSummary, TaskState } from '@/lib/types';

const STAGE_STEPS = ['识别', '排队', '转存', '整理'] as const;
const STAGE_INDEX: Partial<Record<TaskState, number>> = {
  received: 0,
  parsed: 0,
  queued: 1,
  saving: 2,
  stored: 2,
  organizing: 3,
};

interface TransferProgressSheetProps {
  open: boolean;
  onClose: () => void;
  active: ITaskSummary[];
  cloudWaiting: IInboxItem[];
  recent: ITaskSummary[];
  onOpenTask: (taskId: string) => void;
  onRefresh: () => void;
}

/** 轻量转存进度抽屉：不离开审片页即可随时查看正在转存、115 磁力蹲守与刚刚入库完成的任务。 */
export function TransferProgressSheet({
  open,
  onClose,
  active,
  cloudWaiting,
  recent,
  onOpenTask,
  onRefresh,
}: TransferProgressSheetProps) {
  // 避免同一任务同时出现在 active 与 cloudWaiting
  const activeIds = new Set(active.map((t) => t.task_id));
  const waitingOnly = cloudWaiting.filter((i) => !activeIds.has(i.task_id));
  const inFlightTotal = active.length + waitingOnly.length;

  const openAndSwitch = (taskId: string) => {
    onClose();
    onOpenTask(taskId);
  };

  return (
    <Sheet
      open={open}
      onOpenChange={(v) => { if (!v) onClose(); }}
      title="转存进度"
      description={inFlightTotal > 0 ? `${inFlightTotal} 个任务进行中 · 自动实时刷新` : '当前无进行中任务'}
      footer={(
        <div className="flex w-full items-center justify-between gap-2">
          <Button type="button" variant="outline" size="sm" onClick={onRefresh}>
            <RefreshCw className="size-3.5" />
            刷新
          </Button>
          <Link
            to="/tasks"
            onClick={onClose}
            className="press inline-flex h-8 items-center gap-1 rounded-md px-2.5 text-xs font-medium text-primary-ink hover:bg-primary/10"
          >
            <span>查看全部记录</span>
            <ArrowRight className="size-3.5" />
          </Link>
        </div>
      )}
    >
      <div className="space-y-5">
        {/* 进行中：排队 / 115 转存 / 整理重命名 + 115 磁力云下载蹲守 */}
        <section className="space-y-2.5">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold tracking-[0.02em] text-foreground">
              进行中 <span className="font-mono text-info-ink tabular-nums">({inFlightTotal})</span>
            </h3>
            {inFlightTotal > 0 ? (
              <span className="inline-flex items-center gap-1 text-[11px] text-info-ink">
                <Loader2 className="size-3 animate-spin" />
                实时同步
              </span>
            ) : null}
          </div>

          {inFlightTotal === 0 ? (
            <div className="flex items-center gap-2.5 rounded-xl border border-border/75 bg-card/60 px-3.5 py-3 text-xs text-muted-foreground">
              <CheckCircle2 className="size-4 shrink-0 text-success-ink" />
              <span>当前没有正在转存或整理的任务，通道空闲。</span>
            </div>
          ) : (
            <div className="space-y-2">
              {active.map((task) => {
                const ep = episodeLabel(task.season, task.episodes, task.episode_pairs);
                const stepIdx = STAGE_INDEX[task.state] ?? 1;
                const stateLabel = STATE_META[task.state]?.label ?? task.state;
                return (
                  <button
                    key={task.task_id}
                    type="button"
                    onClick={() => openAndSwitch(task.task_id)}
                    className="press flex w-full items-center gap-3 rounded-xl border border-info/30 bg-card px-3 py-2.5 text-left transition-colors hover:border-info/60"
                  >
                    <MediaCover
                      title={task.title}
                      posterPath={task.poster_path} backdropPath={task.backdrop_path}
                      mediaType={task.media_type}
                      quality="w185"
                      className="w-10 shrink-0 rounded-md"
                    />
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="flex items-baseline justify-between gap-2">
                        <span className="min-w-0 truncate text-[13px] font-semibold text-foreground">
                          {task.title || '处理中…'}{ep ? ` · ${ep}` : ''}
                        </span>
                        <span className="shrink-0 font-mono text-[11.5px] font-semibold text-info-ink">
                          {stateLabel}
                        </span>
                      </div>
                      <div className="grid grid-cols-4 gap-1" aria-label={`当前阶段：${stateLabel}`}>
                        {STAGE_STEPS.map((name, idx) => (
                          <span
                            key={name}
                            title={name}
                            className={
                              idx < stepIdx
                                ? 'h-1 rounded-full bg-info'
                                : idx === stepIdx
                                  ? 'h-1 animate-pulse rounded-full bg-info-ink'
                                  : 'h-1 rounded-full bg-muted'
                            }
                          />
                        ))}
                      </div>
                      <div className="flex items-center justify-between gap-2 text-[11px] text-faint">
                        <span className="truncate">
                          {[task.save_dir_alias ? `目录：${task.save_dir_alias}` : null, task.resolution, task.size]
                            .filter(Boolean)
                            .join(' · ') || '等待 115 回执'}
                        </span>
                        <span className="shrink-0 tabular-nums">{relativeTime(task.updated_at)}</span>
                      </div>
                    </div>
                  </button>
                );
              })}

              {waitingOnly.map((item) => {
                const ep = episodeLabel(item.season, item.episodes, item.episode_pairs);
                const count = item.cloud_recheck?.count ?? 0;
                const isMagnet = Boolean(item.cloud_recheck?.is_magnet);
                return (
                  <button
                    key={item.task_id}
                    type="button"
                    onClick={() => openAndSwitch(item.task_id)}
                    className="press flex w-full items-center gap-3 rounded-xl border border-primary/30 bg-card px-3 py-2.5 text-left transition-colors hover:border-primary/60"
                  >
                    <MediaCover
                      title={item.title}
                      posterPath={item.poster_path} backdropPath={item.backdrop_path}
                      mediaType={item.media_type}
                      quality="w185"
                      className="w-10 shrink-0 rounded-md"
                    />
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="flex items-baseline justify-between gap-2">
                        <span className="min-w-0 truncate text-[13px] font-semibold text-foreground">
                          {item.title || '磁力云下载'}{ep ? ` · ${ep}` : ''}
                        </span>
                        <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[11.5px] font-semibold text-primary-ink">
                          <CloudDownload className="size-3" />
                          {isMagnet ? '云下载中' : '自动核验中'}
                        </span>
                      </div>
                      <div className="grid grid-cols-4 gap-1" aria-label="115 后台下载蹲守中">
                        <span className="h-1 rounded-full bg-primary" />
                        <span className="h-1 rounded-full bg-primary" />
                        <span className="h-1 animate-pulse rounded-full bg-primary-ink" />
                        <span className="h-1 rounded-full bg-muted" />
                      </div>
                      <div className="flex items-center justify-between gap-2 text-[11px] text-faint">
                        <span className="truncate">
                          {count > 0 ? `后台已自动复查 ${count} 次 · 下完自动入库` : '后台蹲守中 · 下完自动整理入库'}
                        </span>
                        <span className="shrink-0 tabular-nums">{relativeTime(item.created_at)}</span>
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </section>

        {/* 最近入库完成 */}
        {recent.length > 0 ? (
          <section className="space-y-2.5 border-t border-border/75 pt-4">
            <h3 className="text-xs font-semibold tracking-[0.02em] text-foreground">
              最近已入库
            </h3>
            <div className="space-y-1.5">
              {recent.slice(0, 6).map((task) => {
                const ep = episodeLabel(task.season, task.episodes, task.episode_pairs);
                return (
                  <button
                    key={task.task_id}
                    type="button"
                    onClick={() => openAndSwitch(task.task_id)}
                    className="press flex w-full items-center gap-3 rounded-xl border border-border/75 bg-card/65 px-3 py-2 text-left transition-colors hover:border-border hover:bg-card"
                  >
                    <MediaCover
                      title={task.title}
                      posterPath={task.poster_path} backdropPath={task.backdrop_path}
                      mediaType={task.media_type}
                      quality="w185"
                      className="w-9 shrink-0 rounded-sm"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-baseline justify-between gap-2">
                        <span className="min-w-0 truncate text-[13px] font-medium text-foreground">
                          {task.title || '已入库'}{ep ? ` · ${ep}` : ''}
                        </span>
                        <span className="inline-flex shrink-0 items-center gap-1 text-[11px] font-medium text-success-ink">
                          <CheckCircle2 className="size-3" />
                          已入库
                        </span>
                      </div>
                      <div className="mt-0.5 flex items-center justify-between gap-2 text-[11px] text-faint">
                        <span className="truncate">
                          {[task.resolution, task.size, task.save_dir_alias].filter(Boolean).join(' · ') || '已整理进 115'}
                        </span>
                        <span className="shrink-0 tabular-nums">{relativeTime(task.updated_at)}</span>
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          </section>
        ) : null}
      </div>
    </Sheet>
  );
}
