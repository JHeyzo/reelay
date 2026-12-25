import {
  Activity, AlertTriangle, ArrowLeft, CheckSquare, ExternalLink, Film, Link2, LoaderCircle, Plus, Search, Square, Tv,
} from 'lucide-react';
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import {
  mediaSearchApi,
  type ConcreteMediaSource,
  type IMediaProbeItem,
  type IMediaResource,
  type IMediaSearchItem,
  type IMediaSearchSourceOption,
  type IMediaSourceStatus,
  type MediaSearchSource,
} from '@/api/search';
import { taskApi } from '@/api/tasks';
import { Field } from '@/components/app/Field';
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Textarea } from '@/components/ui/textarea';
import { refreshDashboard } from '@/hooks/useDashboard';
import { compactEpisodes } from '@/lib/format';
import { registerHistoryOverlay } from '@/lib/historyOverlay';
import type { SubmitDialogOwnedEpisodes, SubmitDialogReplaceTask } from '@/lib/submitDialog';
import type { ITaskDetail } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';

const YYSUB_URL_RE = /yysub\.(?:cc|net)\/resource\/(?:list\/)?(\d+)/i;
const BTBTLA_DETAIL_URL_RE = /btbtla\.com\/detail\/(\d+)\.html/i;

const FALLBACK_SOURCES: IMediaSearchSourceOption[] = [
  { id: 'btbtla', label: 'BT影视', custom: false, enabled: true },
  { id: 'yysub', label: 'YYSUB', custom: false, enabled: true },
];

/** 轮流交替合并多个来源的搜索结果，兼顾每个来源的首屏曝光。 */
function interleaveMany(lists: IMediaSearchItem[][]): IMediaSearchItem[] {
  const out: IMediaSearchItem[] = [];
  const maxLen = lists.reduce((mx, arr) => Math.max(mx, arr.length), 0);
  for (let i = 0; i < maxLen; i += 1) {
    for (const arr of lists) {
      if (i < arr.length) out.push(arr[i]);
    }
  }
  return out;
}

function resolveSourceLabel(source: string, labelMap: Record<string, string>): string {
  if (labelMap[source]) return labelMap[source];
  if (source === 'yysub') return 'YYSUB';
  if (source === 'btbtla') return 'BT影视';
  return source;
}

function SourceTag({ source, labelMap }: { source: ConcreteMediaSource; labelMap: Record<string, string> }) {
  return (
    <span
      className={cn(
        'shrink-0 rounded-full px-2 py-0.5 text-[10.5px] font-semibold',
        source === 'yysub'
          ? 'bg-primary/15 text-primary-ink ring-1 ring-primary/30'
          : 'bg-secondary text-foreground/85 ring-1 ring-border',
      )}
    >
      {resolveSourceLabel(source, labelMap)}
    </span>
  );
}

interface SubmitLinkDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  saveDirs?: string[];
  initialTab?: 'search' | 'paste' | 'yysub';
  initialSource?: MediaSearchSource;
  initialQuery?: string;
  originalTitle?: string;
  ownedEpisodes?: SubmitDialogOwnedEpisodes;
  replaceTask?: SubmitDialogReplaceTask;
  onSubmitted?: (task: ITaskDetail) => void;
}

/** 网页端统一「聚合搜片 + 粘贴链接」弹窗：支持所有已启用资源站（含自定义 YAML）同构选版本直通 115 转存。 */
export function SubmitLinkDialog({
  open,
  onOpenChange,
  saveDirs = [],
  initialTab = 'search',
  initialSource,
  initialQuery = '',
  originalTitle = '',
  ownedEpisodes,
  replaceTask,
  onSubmitted,
}: SubmitLinkDialogProps) {
  const navigate = useNavigate();
  const dialogId = useId();
  const searchSeqRef = useRef(0);
  const onOpenChangeRef = useRef(onOpenChange);
  useEffect(() => {
    onOpenChangeRef.current = onOpenChange;
  }, [onOpenChange]);

  const resolvedInitialTab: 'search' | 'paste' = initialTab === 'paste' ? 'paste' : 'search';
  const resolvedInitialSource: MediaSearchSource = initialSource ?? (initialTab === 'yysub' ? 'yysub' : 'all');

  const [availableSources, setAvailableSources] = useState<IMediaSearchSourceOption[]>(FALLBACK_SOURCES);
  const [sourcesLoaded, setSourcesLoaded] = useState(false);
  const [tab, setTab] = useState<'search' | 'paste'>(resolvedInitialTab);
  const [source, setSource] = useState<MediaSearchSource>(resolvedInitialSource);
  const [text, setText] = useState('');
  const [dir, setDir] = useState('');
  const [busy, setBusy] = useState(false);

  // 聚合搜片状态（支持分源先到先出）
  const [query, setQuery] = useState('');
  const [searching, setSearching] = useState(false);
  const [pendingSources, setPendingSources] = useState<string[]>([]);
  const [results, setResults] = useState<IMediaSearchItem[] | null>(null);
  const [sourceNotes, setSourceNotes] = useState<Record<string, IMediaSourceStatus>>({});
  const [loadingRes, setLoadingRes] = useState(false);
  const [resource, setResource] = useState<IMediaResource | null>(null);
  const [season, setSeason] = useState<number | null>(null);
  const [resFilter, setResFilter] = useState<string>('');
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [probing, setProbing] = useState(false);
  const [probeProgress, setProbeProgress] = useState<{ done: number; total: number } | null>(null);
  const [probeMap, setProbeMap] = useState<Record<string, IMediaProbeItem>>({});
  const probeRunRef = useRef(0);

  // 打开弹窗时刷新可用搜索源（含最新保存的自定义 YAML 资源站）
  useEffect(() => {
    if (!open) return;
    let alive = true;
    mediaSearchApi.sources()
      .then((res) => {
        if (!alive) return;
        const list = Array.isArray(res.sources) && res.sources.length > 0 ? res.sources : FALLBACK_SOURCES;
        setAvailableSources(list);
        if (resolvedInitialTab === 'search' && initialQuery.trim()) {
          setPendingSources(resolvedInitialSource === 'all' ? list.map((s) => s.id) : [resolvedInitialSource]);
        }
        setSourcesLoaded(true);
      })
      .catch(() => {
        if (alive) setSourcesLoaded(true);
      });
    return () => { alive = false; };
  }, [open, resolvedInitialTab, resolvedInitialSource, initialQuery]);

  const sourceLabelMap = useMemo(() => {
    const map: Record<string, string> = {};
    for (const s of availableSources) map[s.id] = s.label;
    return map;
  }, [availableSources]);

  const sourceOptions = useMemo(
    () => [
      { value: 'all', label: '全部' },
      ...availableSources.map((s) => ({ value: s.id, label: s.label })),
    ],
    [availableSources],
  );

  // 同步手机侧滑手势返回：通过共享历史栈协调器登记，关闭详情抽屉紧接打开搜片时直接复用栈顶
  useEffect(() => {
    if (!open) {
      probeRunRef.current += 1;
      return;
    }
    return registerHistoryOverlay(`submit:${dialogId}`, () => onOpenChangeRef.current(false));
  }, [open, dialogId]);

  const openResource = async (src: ConcreteMediaSource, id: string) => {
    probeRunRef.current += 1;
    setProbing(false);
    setProbeProgress(null);
    setLoadingRes(true);
    setPicked(new Set());
    setProbeMap({});
    try {
      const res = await mediaSearchApi.resource(src, id);
      setResource(res);
      setSeason(res.seasons.length > 0 ? res.seasons[0] : null);
      // 默认聚焦到 1080p 或 2160p（仅有 1 种清晰度时不重复过滤）
      const defaultRes = res.resolutions.length <= 1
        ? ''
        : (res.resolutions.find((r) => r === '1080p')
          ?? res.resolutions.find((r) => r === '2160p')
          ?? '');
      setResFilter(defaultRes);
    } catch (err) {
      toast.error(errorMessage(err, '读取资源列表失败'));
    } finally {
      setLoadingRes(false);
    }
  };

  /** 分源并发检索：all 模式下每个已启用资源站各自独立请求，谁先回来谁立刻上屏，不被慢源卡死整屏。 */
  const executeProgressiveSearch = (
    q: string,
    targetSource: MediaSearchSource,
    sourcesList: IMediaSearchSourceOption[] = availableSources,
  ) => {
    const seq = ++searchSeqRef.current;
    setSearching(true);
    setResource(null);
    setPicked(new Set());
    setProbeMap({});
    setResults(null);
    setSourceNotes({});

    const targets: ConcreteMediaSource[] = targetSource === 'all'
      ? (sourcesList.length > 0 ? sourcesList.map((s) => s.id) : ['btbtla', 'yysub'])
      : [targetSource];
    setPendingSources(targets);
    const itemsBySrc: Record<string, IMediaSearchItem[]> = {};
    const notesBySrc: Record<string, IMediaSourceStatus> = {};
    let remaining = targets.length;

    const finishOne = (srcKey: ConcreteMediaSource, items: IMediaSearchItem[], status: IMediaSourceStatus) => {
      if (searchSeqRef.current !== seq) return;
      itemsBySrc[srcKey] = items;
      notesBySrc[srcKey] = status;
      remaining -= 1;

      const merged = targetSource === 'all'
        ? interleaveMany(targets.map((id) => itemsBySrc[id] ?? []))
        : (itemsBySrc[srcKey] ?? []);
      setResults(merged);
      setSourceNotes({ ...notesBySrc });
      setPendingSources((prev) => prev.filter((k) => k !== srcKey));
      if (remaining <= 0) {
        setSearching(false);
      }
    };

    for (const srcKey of targets) {
      mediaSearchApi.search(q, srcKey)
        .then((res) => {
          const st = res.sources?.[srcKey] ?? { ok: true, count: res.items.length, note: '' };
          finishOne(srcKey, res.items, st);
        })
        .catch((err) => {
          finishOne(srcKey, [], { ok: false, count: 0, note: errorMessage(err, '检索失败') });
        });
    }
  };

  const runSearch = async (rawQuery: string, targetSource: MediaSearchSource = source) => {
    const q = rawQuery.trim();
    if (!q) return;

    // 粘贴的是作品详情页 URL 时直接打开选版本页
    const yyMatch = YYSUB_URL_RE.exec(q);
    if (yyMatch) {
      setTab('search');
      setSource('yysub');
      void openResource('yysub', yyMatch[1]);
      return;
    }
    const btMatch = BTBTLA_DETAIL_URL_RE.exec(q);
    if (btMatch) {
      setTab('search');
      setSource('btbtla');
      void openResource('btbtla', btMatch[1]);
      return;
    }

    executeProgressiveSearch(q, targetSource);
  };

  const [syncKey, setSyncKey] = useState('');
  const currentSyncKey = open ? `${resolvedInitialTab}:${resolvedInitialSource}:${initialQuery.trim()}` : '';
  if (open && currentSyncKey !== syncKey) {
    setSyncKey(currentSyncKey);
    setTab(resolvedInitialTab);
    setSource(resolvedInitialSource);
    setPicked(new Set());
    setProbeMap({});
    if (resolvedInitialTab === 'search' && initialQuery.trim()) {
      setQuery(initialQuery.trim());
      setResource(null);
      setResults(null);
      setSourceNotes({});
      setSearching(true);
      setPendingSources(
        resolvedInitialSource === 'all'
          ? availableSources.map((s) => s.id)
          : [resolvedInitialSource],
      );
    }
  } else if (!open && syncKey !== '') {
    setSyncKey('');
    setSourcesLoaded(false);
  }

  useEffect(() => {
    if (!open || resolvedInitialTab !== 'search' || !sourcesLoaded) return;
    const trimmed = initialQuery.trim();
    if (!trimmed) return;
    const seq = ++searchSeqRef.current;
    const targets: ConcreteMediaSource[] = resolvedInitialSource === 'all'
      ? (availableSources.length > 0 ? availableSources.map((s) => s.id) : ['btbtla', 'yysub'])
      : [resolvedInitialSource];
    const itemsBySrc: Record<string, IMediaSearchItem[]> = {};
    const notesBySrc: Record<string, IMediaSourceStatus> = {};
    let remaining = targets.length;

    const finishOne = (srcKey: ConcreteMediaSource, items: IMediaSearchItem[], status: IMediaSourceStatus) => {
      if (searchSeqRef.current !== seq) return;
      itemsBySrc[srcKey] = items;
      notesBySrc[srcKey] = status;
      remaining -= 1;
      const merged = resolvedInitialSource === 'all'
        ? interleaveMany(targets.map((id) => itemsBySrc[id] ?? []))
        : (itemsBySrc[srcKey] ?? []);
      setResults(merged);
      setSourceNotes({ ...notesBySrc });
      setPendingSources((prev) => prev.filter((k) => k !== srcKey));
      if (remaining <= 0) setSearching(false);
    };

    for (const srcKey of targets) {
      mediaSearchApi.search(trimmed, srcKey)
        .then((res) => {
          const st = res.sources?.[srcKey] ?? { ok: true, count: res.items.length, note: '' };
          finishOne(srcKey, res.items, st);
        })
        .catch((err) => {
          finishOne(srcKey, [], { ok: false, count: 0, note: errorMessage(err, '检索失败') });
        });
    }
    return () => { searchSeqRef.current += 1; };
  }, [open, resolvedInitialTab, resolvedInitialSource, initialQuery, sourcesLoaded, availableSources]);

  const visibleItems = useMemo(() => {
    if (!resource) return [];
    const filtered = resource.items.filter((item) => {
      if (season !== null && item.season !== season) return false;
      if (resFilter && item.resolution !== resFilter) return false;
      return true;
    });
    if (!Object.keys(probeMap).length) return filtered;
    // 测活后把做种数高的版本置顶，仍保留 0 做种与未探测条目（避免误杀 115 秒传）
    return [...filtered].sort((a, b) => {
      const pa = probeMap[a.item_id];
      const pb = probeMap[b.item_id];
      const sa = pa ? (pa.status === 'unknown' ? -1 : pa.seeders) : -2;
      const sb = pb ? (pb.status === 'unknown' ? -1 : pb.seeders) : -2;
      return sb - sa;
    });
  }, [resource, season, resFilter, probeMap]);

  const visibleMagnetIds = useMemo(
    () => visibleItems.filter((it) => it.has_magnet).map((it) => it.item_id),
    [visibleItems],
  );
  const unprobedMagnetIds = useMemo(
    () => visibleMagnetIds.filter((id) => !probeMap[id]),
    [visibleMagnetIds, probeMap],
  );

  const handleProbeLiveness = async () => {
    if (!resource || !visibleItems.length) return;
    // 正在测活时再次点击按钮 = 立即中止后续批次
    if (probing) {
      probeRunRef.current += 1;
      setProbing(false);
      setProbeProgress(null);
      toast.info('已停止继续测活，已测结果已保留');
      return;
    }
    if (!visibleMagnetIds.length) {
      toast.info('当前列表没有可测活的磁力链接');
      return;
    }

    // 还有未测条目时只测剩余未测条目；全部已测过时再点则重测整批。均优先测已勾选项。
    const basePool = unprobedMagnetIds.length > 0 ? unprobedMagnetIds : visibleMagnetIds;
    const queue = [
      ...basePool.filter((id) => picked.has(id)),
      ...basePool.filter((id) => !picked.has(id)),
    ];

    const runId = ++probeRunRef.current;
    const BATCH_SIZE = 12;
    setProbing(true);
    setProbeProgress({ done: 0, total: queue.length });

    let totalProbed = 0;
    let anyTrackerOk = false;
    try {
      for (let offset = 0; offset < queue.length; offset += BATCH_SIZE) {
        if (probeRunRef.current !== runId) return;
        const batch = queue.slice(offset, offset + BATCH_SIZE);
        const res = await mediaSearchApi.probe(resource.source, resource.id, batch);
        if (probeRunRef.current !== runId) return;
        const batchResults = res.results ?? {};
        if (Object.keys(batchResults).length > 0) {
          setProbeMap((prev) => ({ ...prev, ...batchResults }));
          totalProbed += Object.keys(batchResults).length;
        }
        if (res.trackers_ok > 0) anyTrackerOk = true;
        setProbeProgress({ done: Math.min(offset + batch.length, queue.length), total: queue.length });
        if (offset === 0 && res.trackers_ok <= 0 && Object.keys(batchResults).length === 0) {
          toast.info('公共 Tracker 暂不可达，无法获取公网做种数（115 仍可直接尝试秒传）');
          return;
        }
      }
      if (probeRunRef.current !== runId) return;
      if (!anyTrackerOk && totalProbed === 0) {
        toast.info('公共 Tracker 暂不可达，无法获取公网做种数（115 仍可直接尝试秒传）');
      } else {
        toast.success(`已完成 ${totalProbed} 条磁力活跃度检测，高做种版本已排到最前`);
      }
    } catch (err) {
      if (probeRunRef.current === runId) {
        toast.error(errorMessage(err, '检测磁力活跃度失败'));
      }
    } finally {
      if (probeRunRef.current === runId) {
        setProbing(false);
        setProbeProgress(null);
      }
    }
  };

  const isOwnedEpisode = (item: IMediaResource['items'][number]): boolean => {
    if (!ownedEpisodes?.pairs.length || item.episode == null) return false;
    return ownedEpisodes.pairs.some(([s, ep]) => {
      if (ep !== item.episode) return false;
      return s === null || item.season === null || s === item.season;
    });
  };

  const ownedSummary = useMemo(() => {
    if (!ownedEpisodes?.pairs.length) return '';
    const bySeason = new Map<number | null, number[]>();
    for (const [s, ep] of ownedEpisodes.pairs) {
      bySeason.set(s, [...(bySeason.get(s) ?? []), ep]);
    }
    const parts = [...bySeason]
      .sort((a, b) => (a[0] ?? 0) - (b[0] ?? 0))
      .map(([s, eps]) => {
        const sorted = [...new Set(eps)].sort((a, b) => a - b);
        const prefix = s !== null ? `S${String(s).padStart(2, '0')} ` : '';
        return `${prefix}${compactEpisodes(sorted, 8)}`;
      });
    return parts.join(' · ');
  }, [ownedEpisodes]);

  const missingVisibleIds = useMemo(
    () => visibleItems.filter((it) => !isOwnedEpisode(it)).map((it) => it.item_id),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [visibleItems, ownedEpisodes],
  );
  const ownedVisibleCount = visibleItems.length - missingVisibleIds.length;

  const togglePick = (id: string) => {
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const pickMissingVisible = () => {
    if (!missingVisibleIds.length) return;
    setPicked((prev) => {
      const next = new Set(prev);
      for (const it of visibleItems) {
        if (isOwnedEpisode(it)) next.delete(it.item_id);
        else next.add(it.item_id);
      }
      return next;
    });
  };

  const togglePickAllVisible = () => {
    const ids = visibleItems.map((it) => it.item_id);
    if (!ids.length) return;
    setPicked((prev) => {
      const allSelected = ids.every((id) => prev.has(id));
      const next = new Set(prev);
      if (allSelected) {
        ids.forEach((id) => next.delete(id));
      } else {
        ids.forEach((id) => next.add(id));
      }
      return next;
    });
  };

  const handleClose = (next: boolean) => {
    if (!next && busy) return;
    onOpenChange(next);
  };

  const submitPaste = async () => {
    const trimmed = text.trim();
    if (!trimmed || busy) return;

    const yyMatch = YYSUB_URL_RE.exec(trimmed);
    if (yyMatch) {
      setTab('search');
      setSource('yysub');
      setQuery(trimmed);
      void openResource('yysub', yyMatch[1]);
      return;
    }
    const btMatch = BTBTLA_DETAIL_URL_RE.exec(trimmed);
    if (btMatch) {
      setTab('search');
      setSource('btbtla');
      setQuery(trimmed);
      void openResource('btbtla', btMatch[1]);
      return;
    }

    setBusy(true);
    try {
      const task = await taskApi.submit(trimmed, dir || undefined, replaceTask?.taskId);
      const title = task.context.parsed?.title || '链接';
      const unignored = (task.context.meta?.task as { auto_unignored?: string } | undefined)?.auto_unignored;
      const unignoreSuffix = unignored ? '（已自动移出「不再接收」）' : '';
      toast.success(
        replaceTask
          ? `已提交新源「${title}」，旧任务已自动关闭${unignoreSuffix}`
          : task.state === 'pending_approval'
            ? `已提交「${title}」，请在审片页确认${unignoreSuffix}`
            : `已提交「${title}」${unignoreSuffix}`,
      );
      setText('');
      setDir('');
      void refreshDashboard();
      onSubmitted?.(task);
      onOpenChange(false);
    } catch (err) {
      toast.error(errorMessage(err, '提交失败'));
    } finally {
      setBusy(false);
    }
  };

  const submitDirectTo115 = async () => {
    if (!resource || picked.size === 0 || busy) return;
    setBusy(true);
    try {
      const itemIds = resource.items.filter((it) => picked.has(it.item_id)).map((it) => it.item_id);
      const task = await mediaSearchApi.submit(resource.source, resource.id, itemIds, {
        saveDirAlias: dir || undefined,
        season,
        replaceTaskId: replaceTask?.taskId,
      });
      const title = task.context.parsed?.title || resource.title;
      const unignored = (task.context.meta?.task as { auto_unignored?: string } | undefined)?.auto_unignored;
      const unignoreSuffix = unignored ? '，已自动移出「不再接收」' : '';
      toast.success(
        replaceTask
          ? `已换源加入 115 队列「${title}」（共 ${itemIds.length} 条），旧任务已自动关闭${unignoreSuffix}`
          : `已直接加入 115 转存队列「${title}」（共 ${itemIds.length} 条），无需审片${unignoreSuffix}`,
      );
      setPicked(new Set());
      setDir('');
      void refreshDashboard();
      onSubmitted?.(task);
      onOpenChange(false);
    } catch (err) {
      toast.error(errorMessage(err, '加入 115 失败'));
    } finally {
      setBusy(false);
    }
  };

  const dirOptions = useMemo(
    () => saveDirs.map((item) => ({ value: item, label: item })),
    [saveDirs],
  );
  const allVisiblePicked = visibleItems.length > 0 && visibleItems.every((it) => picked.has(it.item_id));

  const noteEntries = Object.entries(sourceNotes).filter(([, st]) => !st.ok && st.note);

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent className="flex max-h-[88dvh] flex-col gap-2.5 overflow-hidden p-4 sm:max-h-[88vh] sm:max-w-xl sm:gap-3.5 sm:p-6">
        <DialogHeader className="shrink-0 text-left">
          <DialogTitle className="flex items-center gap-2 pr-6 text-base sm:text-lg">
            {tab === 'search' ? <Search className="size-4 shrink-0 text-primary-ink" /> : <Link2 className="size-4 shrink-0 text-primary-ink" />}
            <span className="truncate">{tab === 'search' ? (replaceTask ? '换源重搜 · 直存 115' : '聚合搜片 · 直存 115') : '粘贴资源链接'}</span>
          </DialogTitle>
          {!(tab === 'search' && resource) ? (
            <DialogDescription className="text-xs leading-5 sm:text-sm">
              {tab === 'search'
                ? '跨已启用资源站聚合检索，选好版本/集数后直接进入 115 转存队列，无需审片。'
                : '支持磁力 / 电驴 / 115 分享或资源站作品网址，提交后自动识别。'}
            </DialogDescription>
          ) : null}
        </DialogHeader>

        <Tabs value={tab} onValueChange={(v) => setTab(v as 'search' | 'paste')} className="flex min-h-0 flex-1 flex-col gap-2">
          <TabsList className="grid w-full shrink-0 grid-cols-2">
            <TabsTrigger value="search" className="gap-1.5">
              <Search className="size-3.5" />
              聚合搜片
            </TabsTrigger>
            <TabsTrigger value="paste" className="gap-1.5">
              <Link2 className="size-3.5" />
              粘贴链接
            </TabsTrigger>
          </TabsList>

          {replaceTask ? (
            <div className="shrink-0 truncate rounded-lg border border-primary/25 bg-primary/8 px-2.5 py-1.5 text-[11.5px] leading-4 text-foreground/90">
              <span className="font-semibold text-primary-ink">换源重搜</span>
              <span className="text-muted-foreground"> · 选定新源后自动关闭原任务并清暂存</span>
            </div>
          ) : null}

          {ownedEpisodes && ownedSummary ? (
            <div className="shrink-0 rounded-lg border border-primary/25 bg-primary/8 px-2.5 py-1.5 text-[11.5px] leading-4 text-foreground/90">
              <span className="font-semibold text-primary-ink">影库补集</span>
              <span className="text-muted-foreground"> · 已收录 </span>
              <span className="font-mono font-medium">{ownedSummary}</span>
            </div>
          ) : null}

          {/* Tab 1: 统一双源聚合搜片 */}
          <TabsContent value="search" className="mt-0.5 flex min-h-0 flex-1 flex-col gap-2.5 overflow-hidden data-[state=inactive]:hidden sm:mt-1 sm:gap-3">
            {!resource ? (
              <>
                <form
                  className="flex shrink-0 gap-2"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void runSearch(query, source);
                  }}
                >
                  <Input
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="输入片名、剧名或资源站详情链接"
                    autoFocus={open && tab === 'search'}
                  />
                  <Button type="submit" disabled={searching || !query.trim()} className="shrink-0">
                    {searching ? <LoaderCircle className="size-4 animate-spin" /> : <Search className="size-4" />}
                    搜片
                  </Button>
                </form>

                {/* 一键切换原片名 / 译名搜索胶囊 */}
                {originalTitle.trim() && originalTitle.trim().toLowerCase() !== initialQuery.trim().toLowerCase() ? (
                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                    {query.trim().toLowerCase() !== originalTitle.trim().toLowerCase() ? (
                      <button
                        type="button"
                        disabled={searching}
                        onClick={() => {
                          const alt = originalTitle.trim();
                          setQuery(alt);
                          void runSearch(alt, source);
                        }}
                        className="press inline-flex max-w-full items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-2.5 py-1 text-[11.5px] font-medium text-primary-ink hover:bg-primary/18 disabled:opacity-50"
                      >
                        <Search className="size-3 shrink-0" />
                        <span className="truncate">改搜原名：{originalTitle.trim()}</span>
                      </button>
                    ) : initialQuery.trim() ? (
                      <button
                        type="button"
                        disabled={searching}
                        onClick={() => {
                          const zh = initialQuery.trim();
                          setQuery(zh);
                          void runSearch(zh, source);
                        }}
                        className="press inline-flex max-w-full items-center gap-1 rounded-full border border-border bg-secondary/80 px-2.5 py-1 text-[11.5px] font-medium text-foreground/90 hover:bg-accent disabled:opacity-50"
                      >
                        <Search className="size-3 shrink-0" />
                        <span className="truncate">改搜译名：{initialQuery.trim()}</span>
                      </button>
                    ) : null}
                  </div>
                ) : null}

                {/* 统一来源切换胶囊 */}
                <div className="flex items-center justify-between gap-2">
                  <div className="flex flex-wrap gap-1.5">
                    {sourceOptions.map((opt) => {
                      const active = source === opt.value;
                      const st = opt.value !== 'all' ? sourceNotes[opt.value] : undefined;
                      return (
                        <button
                          key={opt.value}
                          type="button"
                          onClick={() => {
                            setSource(opt.value);
                            if (query.trim()) void runSearch(query, opt.value);
                          }}
                          className={cn(
                            'press inline-flex items-center gap-1 rounded-full px-3 py-1 text-xs font-medium transition-colors',
                            active
                              ? 'bg-primary text-primary-foreground shadow-sm'
                              : 'bg-secondary/80 text-muted-foreground hover:bg-accent hover:text-foreground',
                          )}
                        >
                          <span>{opt.label}</span>
                          {st?.ok && results ? <span className="font-mono text-[10.5px] opacity-80">{st.count}</span> : null}
                        </button>
                      );
                    })}
                  </div>
                  {query.trim() ? (
                    <button
                      type="button"
                      onClick={() => {
                        onOpenChange(false);
                        navigate(`/tasks?q=${encodeURIComponent(query.trim())}`);
                      }}
                      className="inline-flex shrink-0 items-center gap-1 text-[11.5px] text-muted-foreground hover:text-primary-ink"
                    >
                      <span>搜本地记录</span>
                      <ExternalLink className="size-3" />
                    </button>
                  ) : null}
                </div>

                {/* 统一搜索结果列表 */}
                <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain rounded-xl border bg-background/40 p-2 sm:min-h-[220px]">
                  {loadingRes ? (
                    <div className="flex h-48 items-center justify-center gap-2 text-sm text-muted-foreground">
                      <LoaderCircle className="size-4 animate-spin" />
                      正在拉取可选版本与集数…
                    </div>
                  ) : results === null ? (
                    searching ? (
                      <div className="flex h-48 items-center justify-center gap-2 text-sm text-muted-foreground">
                        <LoaderCircle className="size-4 animate-spin" />
                        正在并发检索片源…
                      </div>
                    ) : (
                      <div className="flex h-48 flex-col items-center justify-center gap-2 px-6 text-center text-xs text-muted-foreground">
                        <Search className="size-6 opacity-40" />
                        <p>输入片名即可聚合检索已启用的资源站，选中后直接收进 115。</p>
                      </div>
                    )
                  ) : results.length === 0 && pendingSources.length === 0 ? (
                    <div className="flex h-48 flex-col items-center justify-center gap-1.5 px-6 text-center text-sm text-muted-foreground">
                      <p>没有搜到匹配片源，换个关键词或原名试试</p>
                      {noteEntries.map(([srcKey, st]) => (
                        <p key={srcKey} className="text-xs text-warning-ink">{st.note}</p>
                      ))}
                    </div>
                  ) : (
                    <div className="space-y-1.5">
                      {pendingSources.length > 0 ? (
                        <div className="flex items-center gap-1.5 rounded-lg bg-primary/10 px-2.5 py-1.5 text-[11.5px] text-primary-ink">
                          <LoaderCircle className="size-3.5 animate-spin shrink-0" />
                          <span>
                            正在继续加载 {pendingSources.map((k) => resolveSourceLabel(k, sourceLabelMap)).join('、')}…
                          </span>
                        </div>
                      ) : null}
                      {results.map((item) => (
                        <button
                          key={`${item.source}:${item.id}`}
                          type="button"
                          onClick={() => void openResource(item.source, item.id)}
                          className="press flex w-full items-start gap-3 rounded-xl border border-transparent bg-card/70 px-3 py-2.5 text-left transition-colors hover:border-border hover:bg-accent/70"
                        >
                          {item.poster ? (
                            <img
                              src={item.poster}
                              alt=""
                              loading="lazy"
                              className="h-16 w-11 shrink-0 rounded-md object-cover ring-1 ring-border/70"
                            />
                          ) : (
                            <div className="grid h-16 w-11 shrink-0 place-items-center rounded-md bg-secondary text-muted-foreground">
                              {item.media_type === 'movie' ? <Film className="size-4" /> : <Tv className="size-4" />}
                            </div>
                          )}
                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <span className="font-medium text-foreground">{item.title}</span>
                                {item.year ? (
                                  <span className="ml-1.5 font-mono text-xs text-muted-foreground">({item.year})</span>
                                ) : null}
                              </div>
                              <SourceTag source={item.source} labelMap={sourceLabelMap} />
                            </div>
                            {item.original_title ? (
                              <p className="truncate text-xs text-muted-foreground">{item.original_title}</p>
                            ) : null}
                            {item.subtitle ? (
                              <p className="truncate text-[11.5px] text-primary-ink/90">{item.subtitle}</p>
                            ) : null}
                            {item.overview ? (
                              <p className="line-clamp-2 text-[11.5px] leading-4 text-muted-foreground">{item.overview}</p>
                            ) : null}
                          </div>
                        </button>
                      ))}
                      {noteEntries.length > 0 ? (
                        <div className="rounded-lg bg-secondary/50 px-3 py-2 text-[11.5px] text-muted-foreground">
                          {noteEntries.map(([srcKey, st]) => (
                            <div key={srcKey}>· {st.note}</div>
                          ))}
                        </div>
                      ) : null}
                    </div>
                  )}
                </div>
              </>
            ) : (
              /* 第二步：全源统一的选版本 / 选集页 */
              <>
                <div className="shrink-0 space-y-2">
                  {/* 第一行：返回 + 完整片名与来源徽标（不再被右侧按钮挤成单字） */}
                  <div className="flex items-start gap-2">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => {
                        probeRunRef.current += 1;
                        setProbing(false);
                        setProbeProgress(null);
                        setResource(null);
                        setPicked(new Set());
                        setProbeMap({});
                      }}
                      className="h-7 shrink-0 px-1.5"
                    >
                      <ArrowLeft className="size-4" />
                      返回
                    </Button>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-sm font-semibold leading-5 text-foreground">{resource.title}</span>
                        {resource.year ? (
                          <span className="shrink-0 font-mono text-xs text-muted-foreground">({resource.year})</span>
                        ) : null}
                        <SourceTag source={resource.source} labelMap={sourceLabelMap} />
                      </div>
                      {resource.status_text ? (
                        <p className="mt-0.5 text-[11.5px] text-muted-foreground">{resource.status_text}</p>
                      ) : null}
                    </div>
                  </div>

                  {/* 第二行：测活跃度（分批测完当前全部磁力，点按可中止） + 选集操作按钮 */}
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={!probing && !visibleMagnetIds.length}
                      onClick={() => void handleProbeLiveness()}
                      className="h-7 px-2.5 text-xs"
                      title="通过公共 BT Tracker 分批检测当前列表全部磁力的公网做种数并置顶活跃版本（0 做种仍保留，115 可能秒传）"
                    >
                      {probing ? <LoaderCircle className="size-3.5 animate-spin" /> : <Activity className="size-3.5 text-success-ink" />}
                      <span>
                        {probing
                          ? `停止测活 (${probeProgress?.done ?? 0}/${probeProgress?.total ?? visibleMagnetIds.length})`
                          : unprobedMagnetIds.length > 0 && unprobedMagnetIds.length < visibleMagnetIds.length
                            ? `续测剩余 (${unprobedMagnetIds.length})`
                            : visibleMagnetIds.length > 0 && unprobedMagnetIds.length === 0
                              ? '重测活跃度'
                              : '测活跃度'}
                      </span>
                    </Button>
                    <div className="flex flex-wrap items-center gap-1.5">
                      {ownedVisibleCount > 0 && missingVisibleIds.length > 0 ? (
                        <Button type="button" variant="default" size="sm" className="h-7 px-2.5 text-xs" onClick={pickMissingVisible}>
                          只选未入库 ({missingVisibleIds.length})
                        </Button>
                      ) : null}
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        className="h-7 px-2.5 text-xs"
                        onClick={togglePickAllVisible}
                        disabled={!visibleItems.length}
                      >
                        {allVisiblePicked ? '取消全选' : `全选 (${visibleItems.length})`}
                      </Button>
                    </div>
                  </div>
                </div>

                {/* 统一选季 + 画质筛选胶囊 */}
                {(resource.seasons.length > 0 || resource.resolutions.length > 1) ? (
                  <div className="shrink-0 space-y-1.5">
                    {resource.seasons.length > 0 ? (
                      <div className="flex flex-wrap gap-1.5">
                        {resource.seasons.map((s) => (
                          <button
                            key={s}
                            type="button"
                            onClick={() => {
                              setSeason(s);
                              setPicked(new Set());
                            }}
                            className={cn(
                              'press rounded-full px-2.5 py-1 text-xs font-medium transition-colors',
                              season === s
                                ? 'bg-primary text-primary-foreground'
                                : 'bg-secondary text-muted-foreground hover:text-foreground',
                            )}
                          >
                            {s === 0 ? '特别篇 / 电影' : `第 ${s} 季`}
                          </button>
                        ))}
                      </div>
                    ) : null}
                    {resource.resolutions.length > 1 ? (
                      <div className="flex flex-wrap gap-1.5">
                        <button
                          type="button"
                          onClick={() => setResFilter('')}
                          className={cn(
                            'press rounded-md px-2 py-0.5 text-[11px] font-medium transition-colors',
                            resFilter === '' ? 'bg-accent font-semibold text-foreground' : 'text-muted-foreground hover:bg-accent/60',
                          )}
                        >
                          全部画质
                        </button>
                        {resource.resolutions.map((r) => (
                          <button
                            key={r}
                            type="button"
                            onClick={() => setResFilter(r)}
                            className={cn(
                              'press rounded-md px-2 py-0.5 font-mono text-[11px] font-medium transition-colors',
                              resFilter === r ? 'bg-accent font-semibold text-foreground' : 'text-muted-foreground hover:bg-accent/60',
                            )}
                          >
                            {r}
                          </button>
                        ))}
                      </div>
                    ) : null}
                  </div>
                ) : null}

                {/* 统一可勾选资源列表：min-h-0 允许任意屏幕高度下自由收缩并内部滚动，绝不挤飞底部提交按钮 */}
                <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain rounded-xl border bg-background/40 p-1.5">
                  {visibleItems.length === 0 ? (
                    <div className="flex h-36 items-center justify-center text-sm text-muted-foreground">
                      当前筛选条件下没有可选版本
                    </div>
                  ) : (
                    <div className="space-y-1">
                      {visibleItems.map((item) => {
                        const checked = picked.has(item.item_id);
                        const owned = isOwnedEpisode(item);
                        const probe = probeMap[item.item_id];
                        return (
                          <button
                            key={item.item_id}
                            type="button"
                            onClick={() => togglePick(item.item_id)}
                            className={cn(
                              'press flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left text-xs transition-colors',
                              checked ? 'bg-primary/12 ring-1 ring-primary/35' : 'hover:bg-accent/70',
                              owned && !checked && 'opacity-70',
                            )}
                          >
                            {checked ? (
                              <CheckSquare className="mt-0.5 size-4 shrink-0 text-primary-ink" />
                            ) : (
                              <Square className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                            )}
                            <div className="min-w-0 flex-1 space-y-1">
                              <div className={cn('break-all font-medium leading-4', item.has_watermark ? 'text-muted-foreground' : 'text-foreground')}>
                                {item.name}
                              </div>
                              <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px] text-muted-foreground">
                                <span className="rounded bg-primary/15 px-1.5 py-0.5 font-semibold text-primary-ink">
                                  {item.resolution}
                                </span>
                                {item.raw_format && item.raw_format !== item.resolution ? (
                                  <span className="rounded bg-secondary px-1.5 py-0.5 text-[10.5px]">{item.raw_format}</span>
                                ) : null}
                                {item.episode != null ? <span>E{String(item.episode).padStart(2, '0')}</span> : null}
                                {owned ? (
                                  <span className="rounded bg-success/15 px-1.5 py-0.5 font-sans text-[10.5px] font-semibold text-success-ink">
                                    已入库
                                  </span>
                                ) : null}
                                {item.size ? <span>{item.size}</span> : null}
                                {item.has_magnet ? <span className="text-success-ink">磁力</span> : null}
                                {!item.has_magnet && item.has_ed2k ? <span className="text-info-ink">电驴</span> : null}
                                {probe ? (
                                  <span
                                    title={probe.status === 'cold' ? '公网 0 做种，但 115 仍可能已有缓存秒传' : `公网做种 ${probe.seeders} · 下载 ${probe.leechers}`}
                                    className={cn(
                                      'rounded px-1.5 py-0.5 font-sans text-[10.5px] font-semibold tabular-nums',
                                      probe.status === 'hot'
                                        ? 'bg-success/15 text-success-ink'
                                        : probe.status === 'warm'
                                          ? 'bg-warning/15 text-warning-ink'
                                          : 'bg-muted text-muted-foreground',
                                    )}
                                  >
                                    {probe.status === 'unknown'
                                      ? '未连上 Tracker'
                                      : probe.seeders > 0
                                        ? `${probe.seeders} 做种`
                                        : '0 做种'}
                                  </span>
                                ) : null}
                                {item.has_watermark ? (
                                  <span className="inline-flex items-center gap-0.5 text-warning-ink">
                                    <AlertTriangle className="size-3" />水印版
                                  </span>
                                ) : null}
                              </div>
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* 统一底部：115 保存目录 + 直接收进 115 按钮（固定贴底，绝不被挤出可视区） */}
                <div className="flex shrink-0 flex-col gap-2 border-t pt-2.5 sm:flex-row sm:items-center sm:justify-between sm:gap-2.5 sm:pt-3">
                  <div className="min-w-0 sm:w-52">
                    {dirOptions.length > 0 ? (
                      <Select
                        value={dir}
                        onValueChange={setDir}
                        options={dirOptions}
                        placeholder="按分类自动落盘"
                      />
                    ) : (
                      <span className="text-xs text-muted-foreground">默认按分类自动落盘</span>
                    )}
                  </div>
                  <Button
                    type="button"
                    disabled={busy || picked.size === 0}
                    onClick={() => void submitDirectTo115()}
                    className="w-full shrink-0 sm:w-auto"
                  >
                    {busy ? <LoaderCircle className="size-4 animate-spin" /> : <Plus className="size-4" />}
                    {busy ? '正在解析并转存…' : `直接收进 115（已选 ${picked.size} 条）`}
                  </Button>
                </div>
              </>
            )}
          </TabsContent>

          {/* Tab 2: 粘贴链接入库 */}
          <TabsContent value="paste" className="mt-1 min-h-0 flex-1 space-y-3 overflow-y-auto overscroll-contain data-[state=inactive]:hidden sm:mt-2 sm:space-y-4">
            <Field label="资源内容或链接">
              <Textarea
                value={text}
                onChange={(e) => setText(e.target.value)}
                placeholder={'粘贴磁力链接、电驴链接、115 分享链接或资源站作品网址\n例如：magnet:?xt=urn:btih:...'}
                className="min-h-32 font-mono text-xs leading-6"
                autoFocus={open && tab === 'paste'}
              />
            </Field>
            {dirOptions.length > 0 ? (
              <Field label="115 保存目录（可选）" hint="不选则按分类自动落盘">
                <Select
                  value={dir}
                  onValueChange={setDir}
                  options={dirOptions}
                  placeholder="按分类自动落盘"
                />
              </Field>
            ) : null}
            <div className="flex justify-end gap-2 pt-1">
              <Button type="button" variant="outline" onClick={() => handleClose(false)} disabled={busy}>
                取消
              </Button>
              <Button type="button" onClick={() => void submitPaste()} disabled={busy || !text.trim()}>
                {busy ? <LoaderCircle className="size-4 animate-spin" /> : <Plus className="size-4" />}
                {busy ? '识别中…' : '提交识别'}
              </Button>
            </div>
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
