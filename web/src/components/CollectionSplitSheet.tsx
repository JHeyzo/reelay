import {
  AlertTriangle, Check, CheckCircle2, FolderTree, Layers, Loader2, Pencil, RefreshCw, Search,
} from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { toast } from 'sonner';
import { ApiError } from '@/api/request';
import { taskApi } from '@/api/tasks';
import { ErrorState } from '@/components/app/ErrorState';
import { MediaCover } from '@/components/app/MediaCover';
import { Sheet } from '@/components/app/Sheet';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { refreshDashboard } from '@/hooks/useDashboard';
import type {
  ISplitCollectionItemInput,
  ISplitPreviewItem,
  ISplitPreviewJobResponse,
  SplitPreviewJobPhase,
} from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';

interface CollectionSplitSheetProps {
  open: boolean;
  taskId: string | null;
  parentTitle?: string;
  isShare?: boolean;
  onClose: () => void;
  onCompleted?: () => void;
}

interface EditableSplitRow extends ISplitPreviewItem {
  draftTitle: string;
  draftYear: string;
  editing: boolean;
  rematching?: boolean;
}

const POLL_INTERVAL_MS = 1500;
const RETRY_INTERVAL_MS = 2000;
const MAX_VISIBLE_NETWORK_FAILS = 5;

function toRow(
  item: ISplitPreviewItem,
  prevSelected?: boolean,
  opts?: { keepCollapsed?: boolean },
): EditableSplitRow {
  const keepCollapsed = Boolean(opts?.keepCollapsed);
  return {
    ...item,
    selected: prevSelected ?? item.selected,
    draftTitle: item.title || item.guessed_title || '',
    draftYear: item.year ? String(item.year) : (item.guessed_year ? String(item.guessed_year) : ''),
    editing: keepCollapsed ? false : (!item.matched && !item.is_extra),
    rematching: false,
  };
}

function formatGb(size?: number | null): string | null {
  if (typeof size !== 'number' || size <= 0) return null;
  if (size >= 1024 ** 3) return `${(size / (1024 ** 3)).toFixed(2)} GB`;
  return `${(size / (1024 ** 2)).toFixed(0)} MB`;
}

export function CollectionSplitSheet({
  open,
  taskId,
  parentTitle,
  isShare = false,
  onClose,
  onCompleted,
}: CollectionSplitSheetProps) {
  const [rows, setRows] = useState<EditableSplitRow[]>([]);
  const [splitMode, setSplitMode] = useState<'staged' | 'share'>(isShare ? 'share' : 'staged');
  const [loadError, setLoadError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState('');
  const [loadedTaskKey, setLoadedTaskKey] = useState<string | null>(null);
  const [reloadSeq, setReloadSeq] = useState(0);
  const [jobPhase, setJobPhase] = useState<SplitPreviewJobPhase | null>(null);
  const [scanProgress, setScanProgress] = useState<{ dirs: number; videos: number } | null>(null);
  const [enrichProgress, setEnrichProgress] = useState<{ done: number; total: number } | null>(null);
  const [reconnecting, setReconnecting] = useState(false);
  const [forceRefreshNext, setForceRefreshNext] = useState(false);

  const reloadPreview = () => {
    setRows([]);
    setLoadError('');
    setReconnecting(false);
    setScanProgress(null);
    setEnrichProgress(null);
    setJobPhase(null);
    setForceRefreshNext(true);
    setReloadSeq((n) => n + 1);
  };

  const reconnectPreview = () => {
    setLoadError('');
    setReconnecting(false);
    setForceRefreshNext(false);
    setReloadSeq((n) => n + 1);
  };

  useEffect(() => {
    if (!open || !taskId) return;
    let active = true;
    let timerId: number | null = null;
    let started = false;
    let finished = false;
    let inFlight = false;
    let failStreak = 0;
    const key = `${taskId}:${reloadSeq}`;

    const clearTimer = () => {
      if (timerId !== null) {
        window.clearTimeout(timerId);
        timerId = null;
      }
    };

    const mergeSnapshotItems = (incoming: ISplitPreviewItem[], keepCollapsed: boolean) => {
      setRows((prev) => {
        const prevMap = new Map(prev.map((r) => [r.file_name, r]));
        return incoming.map((item) => {
          const existing = prevMap.get(item.file_name);
          if (!existing) {
            return toRow(item, undefined, { keepCollapsed });
          }
          if (existing.rematching) {
            return existing;
          }
          const baseTitle = (existing.title || existing.guessed_title || '').trim();
          const userEdited = existing.draftTitle.trim() !== baseTitle;
          const merged = toRow(item, existing.selected, { keepCollapsed });
          return {
            ...merged,
            draftTitle: userEdited ? existing.draftTitle : merged.draftTitle,
            draftYear: userEdited ? existing.draftYear : merged.draftYear,
            editing: userEdited ? existing.editing : (keepCollapsed ? existing.editing : (!item.matched && !item.is_extra)),
            rematching: false,
          };
        });
      });
    };

    const applySnapshot = (snap: ISplitPreviewJobResponse) => {
      setSplitMode(snap.mode ?? (isShare ? 'share' : 'staged'));
      setJobPhase(snap.phase);
      setReconnecting(false);
      setLoadError('');
      setSubmitError('');

      if (snap.phase === 'scanning') {
        setScanProgress({ dirs: snap.scanned_dirs ?? 0, videos: snap.found_videos ?? 0 });
        setEnrichProgress(null);
      } else if (snap.phase === 'matching') {
        setScanProgress(null);
        setEnrichProgress({ done: snap.matched_done ?? 0, total: snap.matched_total ?? 0 });
      } else {
        setScanProgress(null);
        setEnrichProgress(null);
      }

      if (snap.items && snap.items.length > 0) {
        mergeSnapshotItems(snap.items, snap.phase !== 'done');
        setLoadedTaskKey(key);
      }

      if (snap.phase === 'done') {
        if (!snap.items || snap.items.length === 0) setRows([]);
        setLoadedTaskKey(key);
        finished = true;
      } else if (snap.phase === 'error') {
        setLoadError(
          snap.error || (isShare ? '读取 115 分享视频清单并识别合集失败' : '扫描暂存目录并识别合集失败'),
        );
        if (!snap.items || snap.items.length === 0) setRows([]);
        setLoadedTaskKey(key);
        finished = true;
      }
    };

    const scheduleNext = (delayMs: number) => {
      clearTimer();
      if (!active || finished) return;
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      timerId = window.setTimeout(() => {
        void tick();
      }, delayMs);
    };

    const tick = async () => {
      if (!active || finished || inFlight) return;
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      inFlight = true;
      try {
        const snap = !started
          ? await taskApi.startSplitPreviewJob(taskId, { force_refresh: forceRefreshNext })
          : await taskApi.getSplitPreviewJob(taskId);
        if (!active) return;
        started = true;
        failStreak = 0;
        applySnapshot(snap);
        if (!finished) {
          scheduleNext(POLL_INTERVAL_MS);
        }
      } catch (err) {
        if (!active) return;
        // 后台任务因服务重启不存在时，自动重新触发启动/挂载
        if (err instanceof ApiError && err.status === 404) {
          started = false;
          scheduleNext(300);
          return;
        }
        const isHidden = typeof document !== 'undefined' && document.visibilityState === 'hidden';
        const isNetworkBlip = (err instanceof ApiError && err.status === 0) || isHidden;
        if (isNetworkBlip) {
          // 手机切后台/锁屏掐断连接时不报错，切回前台自动续连
          if (isHidden) {
            setReconnecting(true);
            return;
          }
          failStreak += 1;
          if (failStreak < MAX_VISIBLE_NETWORK_FAILS) {
            setReconnecting(true);
            scheduleNext(RETRY_INTERVAL_MS);
            return;
          }
          finished = true;
          setReconnecting(false);
          setLoadError('网络连接中断，后台扫描可能仍在进行中，点击「重试」即可自动续连');
          setLoadedTaskKey(key);
          return;
        }
        finished = true;
        setReconnecting(false);
        setLoadError(errorMessage(err, isShare ? '读取 115 分享视频清单并识别合集失败' : '扫描暂存目录并识别合集失败'));
        setLoadedTaskKey(key);
      } finally {
        inFlight = false;
      }
    };

    const handleResume = () => {
      if (!active || finished) return;
      if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return;
      clearTimer();
      failStreak = 0;
      void tick();
    };

    document.addEventListener('visibilitychange', handleResume);
    window.addEventListener('focus', handleResume);
    window.addEventListener('online', handleResume);
    void tick();

    return () => {
      active = false;
      clearTimer();
      document.removeEventListener('visibilitychange', handleResume);
      window.removeEventListener('focus', handleResume);
      window.removeEventListener('online', handleResume);
    };
  }, [open, taskId, reloadSeq, forceRefreshNext, isShare]);

  const loading = Boolean(open && taskId && loadedTaskKey !== `${taskId}:${reloadSeq}`);
  const jobBusy = jobPhase === 'scanning' || jobPhase === 'matching';

  const selectedRows = useMemo(() => rows.filter((r) => r.selected), [rows]);
  const matchedCount = useMemo(() => rows.filter((r) => r.matched).length, [rows]);
  const missingTitleCount = useMemo(
    () => selectedRows.filter((r) => !(r.draftTitle.trim() || r.title.trim())).length,
    [selectedRows],
  );
  const allMainSelected = useMemo(() => {
    const main = rows.filter((r) => !r.is_extra);
    return main.length > 0 && main.every((r) => r.selected);
  }, [rows]);

  const updateRow = (fileName: string, patch: Partial<EditableSplitRow>) => {
    setRows((prev) => prev.map((r) => (r.file_name === fileName ? { ...r, ...patch } : r)));
  };

  const toggleAll = () => {
    const target = !allMainSelected;
    setRows((prev) => prev.map((r) => ({ ...r, selected: r.is_extra ? false : target })));
  };

  const rematchOne = async (
    fileName: string,
    opts?: { title?: string; year?: number | null; tmdbid?: number | null },
  ) => {
    if (!taskId) return;
    const row = rows.find((r) => r.file_name === fileName);
    if (!row) return;
    const titleVal = (opts?.title ?? row.draftTitle).trim();
    const parsedYear = opts?.year !== undefined
      ? opts.year
      : (/^\d{4}$/.test(row.draftYear.trim()) ? Number(row.draftYear.trim()) : null);
    updateRow(fileName, { rematching: true });
    try {
      const res = await taskApi.splitPreview(taskId, {
        only_files: [fileName],
        overrides: {
          [fileName]: {
            title: titleVal,
            year: parsedYear,
            ...(opts?.tmdbid ? { tmdbid: opts.tmdbid } : {}),
          },
        },
      });
      const updated = res.items?.[0];
      if (updated) {
        setRows((prev) =>
          prev.map((r) =>
            r.file_name === fileName
              ? {
                ...toRow(updated, r.selected),
                editing: !updated.matched,
                rematching: false,
              }
              : r,
          ),
        );
        if (updated.matched) {
          toast.success(`已匹配《${updated.title}》${updated.year ? ` (${updated.year})` : ''}`);
        } else {
          toast.info('TMDB 未找到完全匹配，可尝试精简片名或去掉副标题');
        }
      } else {
        updateRow(fileName, { rematching: false });
      }
    } catch (err) {
      toast.error(errorMessage(err, '重新匹配 TMDB 失败'));
      updateRow(fileName, { rematching: false });
    }
  };

  const confirmSplit = async () => {
    if (!taskId || submitting || selectedRows.length === 0 || missingTitleCount > 0) return;
    setSubmitting(true);
    setSubmitError('');
    try {
      const payload: ISplitCollectionItemInput[] = selectedRows.map((r) => {
        const cleanTitle = r.draftTitle.trim() || r.title.trim();
        const yearNum = /^\d{4}$/.test(r.draftYear.trim())
          ? Number(r.draftYear.trim())
          : (r.year ?? r.guessed_year ?? null);
        // 若用户手改了与 TMDB 匹配名不同的片名且没有重查，则不传旧 tmdbid，防止用错条目
        const titleChangedFromMatch = Boolean(r.matched && r.title && cleanTitle !== r.title.trim());
        return {
          file_id: r.file_id ?? null,
          file_name: r.file_name,
          title: cleanTitle,
          year: yearNum,
          tmdbid: titleChangedFromMatch ? null : (r.tmdbid ?? null),
        };
      });
      const res = await taskApi.splitCollection(taskId, payload);
      toast.success(
        (splitMode === 'share' || isShare)
          ? `已拆分为 ${res.created_count} 部独立电影，后台正在按勾选文件独立转存入库`
          : `已拆分为 ${res.created_count} 部独立电影，后台正在零重下原地整理入库`,
      );
      void refreshDashboard();
      onCompleted?.();
      onClose();
    } catch (err) {
      const msg = errorMessage(err, '拆分合集入库失败');
      setSubmitError(msg);
      toast.error(msg);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Sheet
      open={open}
      onOpenChange={(next) => { if (!next && !submitting) onClose(); }}
      title="合集拆分识别预览"
      description={parentTitle ? `来源任务：${parentTitle}` : '按单部电影逐一识别并原地整理入库'}
      className="sm:max-w-2xl"
      footer={(
        <div className="space-y-2">
          {submitError ? (
            <p className="flex items-start gap-1.5 text-xs text-destructive-ink">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              <span className="break-words">{submitError}</span>
            </p>
          ) : null}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-[11px] text-muted-foreground">
              {(splitMode === 'share' || isShare)
                ? '仅转存你勾选的电影 · 每部独立转存进 115 并自动分类命名'
                : '零重下原地移动 · 全部移完后自动清理暂存目录'}
            </p>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" disabled={submitting} onClick={onClose}>
                取消
              </Button>
              <Button
                size="sm"
                disabled={loading || jobBusy || submitting || selectedRows.length === 0 || missingTitleCount > 0}
                onClick={() => void confirmSplit()}
              >
                {submitting || jobBusy ? <Loader2 className="size-3.5 animate-spin" /> : <Layers className="size-3.5" />}
                {jobBusy ? '识别中，完成后可入库' : (splitMode === 'share' || isShare) ? '拆分并转存入库' : '确认拆分入库'}
                {selectedRows.length > 0 ? `（${selectedRows.length} 部）` : ''}
              </Button>
            </div>
          </div>
        </div>
      )}
    >
      <div className="space-y-4">
        {loading ? (
          <div className="space-y-3 py-2">
            <div className="space-y-1.5 rounded-lg border border-primary/25 bg-primary/6 px-3.5 py-2.5 text-xs text-foreground">
              <div className="flex items-center gap-2">
                <Loader2 className="size-4 shrink-0 animate-spin text-primary-ink" />
                <span className="font-medium">
                  {(splitMode === 'share' || isShare)
                    ? '服务端正在后台读取 115 分享目录…'
                    : '服务端正在后台扫描 115 暂存目录…'}
                </span>
              </div>
              <p className="pl-6 text-[11px] leading-5 text-muted-foreground">
                {scanProgress && (scanProgress.dirs > 0 || scanProgress.videos > 0)
                  ? `已扫 ${scanProgress.dirs} 个目录 · 发现 ${scanProgress.videos} 个视频。可放心切出网页或锁屏，服务端后台持续运行，回来自动续连。`
                  : '大合集由服务端后台运行，切到其他 App 或锁屏不会中断，切回页面自动续连。'}
              </p>
              {reconnecting ? (
                <p className="pl-6 text-[11px] text-warn-ink">
                  网络刚发生波动，正在自动续连后台任务…
                </p>
              ) : null}
            </div>
            {[0, 1, 2, 3].map((idx) => (
              <div key={idx} className="flex gap-3 rounded-xl border border-border/70 p-3">
                <Skeleton className="h-16 w-11 shrink-0 rounded-md" />
                <div className="flex-1 space-y-2">
                  <Skeleton className="h-4 w-2/3" />
                  <Skeleton className="h-3 w-full" />
                  <Skeleton className="h-3 w-1/3" />
                </div>
              </div>
            ))}
          </div>
        ) : loadError ? (
          <ErrorState
            title="读取合集预览失败"
            error={loadError}
            onRetry={reconnectPreview}
          />
        ) : rows.length === 0 ? (
          <div className="rounded-xl border border-border/80 bg-card/60 px-4 py-8 text-center text-sm text-muted-foreground">
            {(splitMode === 'share' || isShare) ? '该 115 分享中未发现可拆分的视频文件。' : '暂存目录中未发现可拆分的视频文件。'}
          </div>
        ) : (
          <>
            {/* 顶部状态栏：匹配统计 + 渐进进度 + 全选 + 重扫 */}
            <div className="sticky top-0 z-10 space-y-2 rounded-xl border border-border/80 bg-card/95 px-3.5 py-2.5 shadow-sm backdrop-blur-md">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-medium text-foreground">共 {rows.length} 个视频</span>
                  <span className="text-muted-foreground">·</span>
                  <span className={cn(
                    'font-medium',
                    matchedCount === rows.filter((r) => !r.is_extra).length ? 'text-ok-ink' : 'text-warn-ink',
                  )}>
                    TMDB 已匹配 {matchedCount} 部
                  </span>
                  <span className="text-muted-foreground">·</span>
                  <span className="text-primary-ink font-medium">已选 {selectedRows.length} 部</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button variant="ghost" size="sm" className="h-7 px-2 text-xs" onClick={toggleAll}>
                    {allMainSelected ? '取消全选' : '全选正片'}
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 px-2 text-xs"
                    disabled={loading || jobBusy}
                    onClick={reloadPreview}
                  >
                    <RefreshCw className="size-3" />
                    重新识别
                  </Button>
                </div>
              </div>
              {enrichProgress ? (
                <div className="space-y-1">
                  <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                    <span className="inline-flex items-center gap-1.5">
                      <Loader2 className="size-3 animate-spin text-primary-ink" />
                      {reconnecting
                        ? '网络波动，正在自动续连后台识别进度…'
                        : '服务端后台正在匹配 TMDB 规范片名与海报（切出网页进度不丢，可边看边勾选）…'}
                    </span>
                    <span className="font-mono text-foreground">{enrichProgress.done} / {enrichProgress.total}</span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                    <div
                      className="h-full rounded-full bg-primary transition-all duration-300"
                      style={{ width: `${Math.round((enrichProgress.done / Math.max(1, enrichProgress.total)) * 100)}%` }}
                    />
                  </div>
                </div>
              ) : null}
            </div>

            {missingTitleCount > 0 ? (
              <div className="flex items-center gap-2 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-xs text-warn-ink">
                <AlertTriangle className="size-3.5 shrink-0" />
                <span>有 {missingTitleCount} 部已勾选影片缺少片名，请补全片名或取消勾选后再入库。</span>
              </div>
            ) : null}

            {/* 单部电影识别预览卡片列表 */}
            <div className="space-y-2.5">
              {rows.map((row) => {
                const identifying = jobBusy && !row.matched && !row.is_extra;
                const sizeText = formatGb(row.size);
                const displayTitle = row.draftTitle.trim() || row.title.trim() || row.guessed_title || '待补充片名';
                const displayYear = row.draftYear.trim() || (row.year ? String(row.year) : '');
                const titleEdited = Boolean(row.matched && row.title && row.draftTitle.trim() !== row.title.trim());

                return (
                  <div
                    key={row.file_name}
                    className={cn(
                      'rounded-xl border p-3 transition-colors',
                      row.selected
                        ? (row.matched ? 'border-border/90 bg-card' : 'border-warn/50 bg-warn/5')
                        : 'border-border/50 bg-muted/30 opacity-65',
                    )}
                  >
                    <div className="flex items-start gap-2.5">
                      {/* 勾选按钮 */}
                      <button
                        type="button"
                        aria-label={row.selected ? '取消勾选' : '勾选此电影'}
                        onClick={() => updateRow(row.file_name, { selected: !row.selected })}
                        className={cn(
                          'mt-0.5 grid size-5 shrink-0 place-items-center rounded border transition-colors',
                          row.selected
                            ? 'border-primary bg-primary text-primary-foreground'
                            : 'border-line-strong bg-background text-transparent hover:border-primary/60',
                        )}
                      >
                        <Check className="size-3.5 stroke-[2.5]" />
                      </button>

                      {/* 缩略海报 */}
                      <div className="w-11 shrink-0">
                        {identifying ? (
                          <Skeleton className="aspect-[2/3] w-full rounded-md" />
                        ) : (
                        <MediaCover
                          posterPath={row.poster_path}
                          backdropPath={row.backdrop_path}
                          title={displayTitle}
                          mediaType="movie"
                          quality="w185"
                          className="rounded-md"
                        />
                        )}
                      </div>

                      {/* 主内容 */}
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="font-semibold text-[13.5px] leading-5 text-foreground">
                                {displayTitle}
                              </span>
                              {displayYear ? (
                                <span className="font-mono text-xs text-muted-foreground">({displayYear})</span>
                              ) : null}
                              {row.matched && row.tmdbid && !titleEdited ? (
                                <span className="inline-flex items-center gap-0.5 rounded bg-ok/15 px-1.5 py-0.5 font-mono text-[10.5px] font-medium text-ok-ink">
                                  <CheckCircle2 className="size-3" />
                                  TMDB #{row.tmdbid}
                                </span>
                              ) : (
                                identifying ? (
                                <span className="inline-flex items-center gap-1 rounded bg-info/15 px-1.5 py-0.5 text-[10.5px] font-medium text-info-ink">
                                  <Loader2 className="size-3 animate-spin" />
                                  识别中
                                </span>
                                ) : (
                                <span className="inline-flex items-center rounded bg-warn/15 px-1.5 py-0.5 text-[10.5px] font-medium text-warn-ink">
                                  {titleEdited ? '已手改片名 · 可重查' : '待确认'}
                                </span>
                                )
                              )}
                              {row.is_extra ? (
                                <span className="rounded bg-secondary px-1.5 py-0.5 text-[10.5px] text-muted-foreground">
                                  疑似花絮
                                </span>
                              ) : null}
                            </div>
                          </div>
                          <button
                            type="button"
                            onClick={() => updateRow(row.file_name, { editing: !row.editing })}
                            className="press inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium text-muted-foreground hover:bg-accent hover:text-foreground"
                          >
                            <Pencil className="size-3" />
                            {row.editing ? '收起' : '微调'}
                          </button>
                        </div>

                        {/* 元数据行：清晰度 + 大小 + 目标目录 */}
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                          {row.resolution ? (
                            <span className="rounded bg-secondary px-1.5 py-0.5 font-medium text-foreground">
                              {row.resolution}
                            </span>
                          ) : null}
                          {sizeText ? <span className="tabular-nums">{sizeText}</span> : null}
                          {row.target_preview ? (
                            <span className="inline-flex items-center gap-1 rounded bg-primary/10 px-1.5 py-0.5 text-primary-ink">
                              <FolderTree className="size-3" />
                              {row.target_preview}
                            </span>
                          ) : null}
                        </div>

                        {/* 原文件名 */}
                        <p className="line-clamp-2 break-all font-mono text-[11px] leading-4 text-faint">
                          {row.file_name}
                        </p>

                        {row.note && !row.matched && !identifying ? (
                          <p className="text-[11px] text-warn-ink">{row.note}</p>
                        ) : null}

                        {/* 内联微调与单条重查区 */}
                        {row.editing && !identifying ? (
                          <div className="mt-2 space-y-2 rounded-lg border border-border/80 bg-background/80 p-2.5">
                            <div className="flex flex-wrap items-center gap-2">
                              <Input
                                value={row.draftTitle}
                                onChange={(e) => updateRow(row.file_name, { draftTitle: e.target.value })}
                                placeholder="输入电影片名（中文或英文原名）"
                                className="h-8 min-w-[160px] flex-1 text-xs"
                              />
                              <Input
                                value={row.draftYear}
                                onChange={(e) => updateRow(row.file_name, { draftYear: e.target.value.replace(/\D/g, '').slice(0, 4) })}
                                placeholder="年份"
                                inputMode="numeric"
                                className="h-8 w-20 font-mono text-xs"
                              />
                              <Button
                                type="button"
                                size="sm"
                                variant="secondary"
                                className="h-8 px-2.5 text-xs"
                                disabled={row.rematching || !row.draftTitle.trim()}
                                onClick={() => void rematchOne(row.file_name)}
                              >
                                {row.rematching
                                  ? <Loader2 className="size-3 animate-spin" />
                                  : <Search className="size-3" />}
                                重查 TMDB
                              </Button>
                            </div>
                            {/* TMDB 候选快速点选 */}
                            {row.candidates && row.candidates.length > 0 ? (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-[11px] text-muted-foreground">候选：</span>
                                {row.candidates.map((c) => (
                                  <button
                                    key={c.id}
                                    type="button"
                                    disabled={row.rematching}
                                    onClick={() => void rematchOne(row.file_name, {
                                      title: c.title,
                                      year: c.year ?? null,
                                      tmdbid: c.id,
                                    })}
                                    className={cn(
                                      'press rounded-md border px-2 py-0.5 text-[11px] transition-colors',
                                      row.tmdbid === c.id
                                        ? 'border-primary bg-primary/12 font-medium text-primary-ink'
                                        : 'border-border/80 bg-card text-foreground hover:border-primary/50',
                                    )}
                                  >
                                    {c.title}{c.year ? ` (${c.year})` : ''}
                                  </button>
                                ))}
                              </div>
                            ) : null}
                          </div>
                        ) : null}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </div>
    </Sheet>
  );
}
