import { BellPlus, Check, CheckCircle2, Clock, Eraser, Film, FolderTree, LayoutGrid, LibraryBig, List, Loader2, Plus, RefreshCw, Search, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import {
  libraryApi,
  type ILibraryResp,
  type ILibraryWorkMeta,
  type IMovieCollectionPart,
  type ITitleGroup,
  type LibrarySourceFilter,
} from '@/api/library';
import { subscriptionApi } from '@/api/subscriptions';
import { ActionMenu, type ActionMenuItem } from '@/components/app/ActionMenu';
import { EmptyState } from '@/components/app/EmptyState';
import { ErrorState } from '@/components/app/ErrorState';
import { MediaCover } from '@/components/app/MediaCover';
import { MediaHubTabs } from '@/components/app/MediaHubTabs';
import { Page } from '@/components/app/Page';
import { PosterCard } from '@/components/app/PosterCard';
import { Segmented } from '@/components/app/Segmented';
import { Select } from '@/components/app/Select';
import { Sheet } from '@/components/app/Sheet';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { useAsync } from '@/hooks/useAsync';
import { refreshDashboard } from '@/hooks/useDashboard';
import { useDebounced } from '@/hooks/useDebounced';
import { useLiveReload } from '@/hooks/useLiveReload';
import { confirmDialog } from '@/lib/confirm';
import { compactEpisodes, fullTime, mediaTypeLabel, relativeTime, seasonsLabel } from '@/lib/format';
import { appendLibraryPage, initLibraryPages, LIBRARY_PAGE_SIZE, type LibraryPageState } from '@/lib/libraryPaging';
import type { ChangeScope } from '@/lib/realtime';
import { MEDIA_TYPE_LABELS } from '@/lib/status';
import { openSubmitDialog } from '@/lib/submitDialog';
import { announceSubscription } from '@/lib/subscriptions';
import { cn, errorMessage } from '@/lib/utils';

type Sort = 'recent' | 'title' | 'size';
type View = 'grid' | 'list';
const VIEW_STORAGE_KEY = 'reelay-library-view';
const LIBRARY_LIVE_SCOPES: ChangeScope[] = ['tasks'];

/** 禁用站点存储/无痕模式下 localStorage 访问会抛错；读取失败或值非法时回退网格视图。 */
function readStoredView(): View {
  try {
    const value = localStorage.getItem(VIEW_STORAGE_KEY);
    return value === 'list' || value === 'grid' ? value : 'grid';
  } catch {
    return 'grid';
  }
}

function storeView(view: View) {
  try {
    localStorage.setItem(VIEW_STORAGE_KEY, view);
  } catch {
    // 存不了只影响本次打开的视图偏好
  }
}

const TYPES = [
  { value: '', label: '全部' },
  ...['tv', 'movie', 'anime'].map((value) => ({ value, label: MEDIA_TYPE_LABELS[value] })),
];
const SORTS: Array<{ value: Sort; label: string }> = [
  { value: 'recent', label: '最近入库' },
  { value: 'title', label: '按片名' },
  { value: 'size', label: '按体积' },
];
const VIEWS = [
  { value: 'grid' as const, title: '海报墙', label: <><LayoutGrid className="size-4" /><span className="sr-only">海报墙</span></> },
  { value: 'list' as const, title: '列表', label: <><List className="size-4" /><span className="sr-only">列表</span></> },
];

const SOURCES: Array<{ value: LibrarySourceFilter; label: string }> = [
  { value: 'all', label: '全部来源' },
  { value: 'reelay', label: 'NestFlix' },
  { value: 'local', label: '本地库' },
];
const SOURCE_LABELS: Record<NonNullable<ITitleGroup['source']>, string> = {
  reelay: 'NestFlix 入库',
  local: '本地影视库',
  both: 'NestFlix + 本地库',
};

/** 同名作品（如翻拍）与同 ID 的动画电影/剧集按 TMDB 身份空间与编号或年份区分。 */
const groupKey = (group: ITitleGroup) =>
  `${group.tmdb_kind ?? group.media_type ?? ''}:${group.tmdbid ?? `${group.title}:${group.year ?? ''}`}`;

function gbText(bytes: number): string {
  const gb = bytes / 1024 ** 3;
  return gb >= 100 ? `${gb.toFixed(0)} GB` : `${gb.toFixed(1)} GB`;
}

/** 体积或 STRM 标签：纯 STRM 不显示 0.0 GB，以免误导。 */
function sizeLabel(group: ITitleGroup): string {
  if (group.bytes <= 0 && group.storage_kind === 'strm') return 'STRM';
  return gbText(group.bytes);
}

/** 已收录集数：跨多季时按（季, 集）计，否则各季的同号集会被当成一集。 */
function episodeCount(group: ITitleGroup): number {
  return group.episode_pairs?.length ?? group.episodes.length;
}

const FILE_SE_RE = /S(\d{1,2})E(\d{1,4})/i;
const FILE_SEASON_DIR_RE = /(?:^|\/)Season\s+(\d{1,2})(?:\/|$)/i;

/** 按季归并已收录的集：优先读后端按季映射 seasons，缺失时从 episode_pairs 与文件路径 SxxExx 兜底提取。 */
function seasonGroups(group: ITitleGroup): Array<[number | null, number[]]> {
  if (group.seasons && Object.keys(group.seasons).length > 0) {
    const out: Array<[number, number[]]> = [];
    for (const [k, rawEps] of Object.entries(group.seasons)) {
      const s = Number(k);
      if (!Number.isInteger(s) || s < 0) continue;
      const eps = [...new Set((rawEps ?? []).filter((n) => Number.isInteger(n) && n > 0))].sort((a, b) => a - b);
      out.push([s, eps]);
    }
    if (out.length > 0) return out.sort((a, b) => a[0] - b[0]);
  }
  if (group.episode_pairs?.length) {
    const bySeason = new Map<number, number[]>();
    for (const [season, ep] of group.episode_pairs) {
      bySeason.set(season, [...(bySeason.get(season) ?? []), ep]);
    }
    return [...bySeason].sort((a, b) => a[0] - b[0]).map(([season, eps]) => [season, [...new Set(eps)].sort((a, b) => a - b)]);
  }
  // 兜底：从整理后的文件路径（如 Season 01/...S01E13...）恢复季号
  const byFileSeason = new Map<number, Set<number>>();
  const inferredSeasons = new Set<number>();
  for (const file of group.files ?? []) {
    const m = FILE_SE_RE.exec(file);
    if (m) {
      const s = Number(m[1]);
      const e = Number(m[2]);
      if (s > 0 && e > 0) {
        inferredSeasons.add(s);
        if (!byFileSeason.has(s)) byFileSeason.set(s, new Set());
        byFileSeason.get(s)!.add(e);
      }
      continue;
    }
    const dm = FILE_SEASON_DIR_RE.exec(file);
    if (dm) {
      const s = Number(dm[1]);
      if (s > 0) inferredSeasons.add(s);
    }
  }
  if (byFileSeason.size > 0) {
    return [...byFileSeason.entries()]
      .sort((a, b) => a[0] - b[0])
      .map(([s, set]) => [s, [...set].sort((a, b) => a - b)]);
  }
  const cleanEps = [...new Set(group.episodes)].sort((a, b) => a - b);
  if (inferredSeasons.size === 1 && cleanEps.length > 0) {
    const [onlySeason] = inferredSeasons;
    return [[onlySeason, cleanEps]];
  }
  return [[null, cleanEps]];
}

/** 把缺失集号列表压缩成可读文案，例如 [6] → "E06"，[1,2,3,6] → "E01–E03、E06"。 */
function formatMissingRanges(missing: number[]): string {
  if (!missing.length) return '';
  const sorted = [...new Set(missing)].sort((a, b) => a - b);
  const parts: string[] = [];
  let start = sorted[0];
  let prev = sorted[0];
  const push = (a: number, b: number) => {
    const pa = `E${String(a).padStart(2, '0')}`;
    if (a === b) parts.push(pa);
    else if (b === a + 1) parts.push(pa, `E${String(b).padStart(2, '0')}`);
    else parts.push(`${pa}–E${String(b).padStart(2, '0')}`);
  };
  for (let i = 1; i < sorted.length; i += 1) {
    if (sorted[i] === prev + 1) {
      prev = sorted[i];
    } else {
      push(start, prev);
      start = prev = sorted[i];
    }
  }
  push(start, prev);
  return parts.length > 4 ? `${parts.slice(0, 4).join('、')} 等 ${sorted.length} 集` : parts.join('、');
}

/** 海报角标：剧集/动漫显示「已收/总集数」或「已收集数」，电影不显示集数。 */
function summary(group: ITitleGroup): string {
  if (group.media_type === 'movie' || group.tmdb_kind === 'movie') return group.year ? String(group.year) : '电影';
  const eps = episodeCount(group);
  const total = group.total_episodes;
  const epText = eps
    ? total && total >= eps
      ? `${eps}/${total} 集`
      : `${eps} 集`
    : total
      ? `共 ${total} 集`
      : '';
  return [group.year, epText].filter(Boolean).join(' · ');
}

function GroupSheet({ group, onClose, onDeleted }: { group: ITitleGroup | null; onClose: () => void; onDeleted: () => void }) {
  const [deleting, setDeleting] = useState<'cloud' | 'local' | null>(null);
  const [reconciling, setReconciling] = useState(false);
  const [subscribing, setSubscribing] = useState(false);
  const [metaState, setMetaState] = useState<{ key: string; data: ILibraryWorkMeta | null } | null>(null);
  const [followBusyId, setFollowBusyId] = useState<number | null>(null);

  const canDelete = Boolean(group && group.source !== 'local');
  const isSeries = Boolean(group && group.media_type !== 'movie' && group.tmdb_kind !== 'movie');

  const metaKind: 'tv' | 'movie' = isSeries ? 'tv' : 'movie';
  const hasSeasonTotals = Boolean(group?.season_totals && Object.keys(group.season_totals).length > 0);
  const needsMetaFetch = Boolean(
    group?.tmdbid && (metaKind === 'movie' || !hasSeasonTotals || !group.total_episodes || !(group.genres?.length)),
  );
  const fetchKey = needsMetaFetch && group?.tmdbid ? `${metaKind}:${group.tmdbid}` : null;
  const meta = fetchKey && metaState?.key === fetchKey ? metaState.data : null;
  const metaLoading = Boolean(fetchKey && metaState?.key !== fetchKey);

  // 打开详情时按需补拉 TMDB 剧集总集数/各季信息/类型 或 电影同系列合集
  useEffect(() => {
    if (!fetchKey || !group?.tmdbid) return;
    let alive = true;
    libraryApi.meta(group.tmdbid, metaKind)
      .then((res) => { if (alive) setMetaState({ key: fetchKey, data: res }); })
      .catch(() => { if (alive) setMetaState({ key: fetchKey, data: null }); });
    return () => { alive = false; };
  }, [fetchKey, group?.tmdbid, metaKind]);

  const genres = useMemo(() => {
    const base = group?.genres ?? [];
    if (base.length) return base;
    return meta?.genres ?? [];
  }, [group?.genres, meta?.genres]);

  const seasonTotals = useMemo(
    // 编号口径不一致时后端已修正/清空 season_totals，TMDB 元数据的分段总数不能再合并回来
    () => (group?.season_totals_mismatch
      ? { ...(group?.season_totals ?? {}) }
      : { ...(meta?.season_totals ?? {}), ...(group?.season_totals ?? {}) }),
    [group?.season_totals, group?.season_totals_mismatch, meta?.season_totals],
  );

  // 合并「库里已有季」与「TMDB 全部正片季」生成按季进度表（始终标清 S01/S02 与具体缺集，绝不丢弃无季号集数）
  const seasonRows = useMemo(() => {
    if (!group || !isSeries) return [];
    const ownedMap = new Map<number, number[]>();
    const unknownEps: number[] = [];
    for (const [s, eps] of seasonGroups(group)) {
      if (s === null) unknownEps.push(...eps);
      else ownedMap.set(s, [...new Set([...(ownedMap.get(s) ?? []), ...eps])].sort((a, b) => a - b));
    }
    const seasonNums = new Set<number>();
    for (const s of ownedMap.keys()) if (s > 0) seasonNums.add(s);
    for (const [k, cnt] of Object.entries(seasonTotals)) {
      const s = Number(k);
      if (Number.isInteger(s) && s > 0 && cnt > 0) seasonNums.add(s);
    }
    const sortedSeasons = [...seasonNums].sort((a, b) => a - b);
    const remainingUnknown = [...new Set(unknownEps)].sort((a, b) => a - b);
    if (remainingUnknown.length > 0 && sortedSeasons.length > 0) {
      // 单季剧或仅有 S01 尚未归集时，将无季号集自动并入对应季，避免出现「已收录 1 集但 S01 显示 0/24」
      const fallbackSeason = sortedSeasons.length === 1
        ? sortedSeasons[0]
        : (sortedSeasons.includes(1) && !(ownedMap.get(1)?.length) ? 1 : null);
      if (fallbackSeason !== null) {
        ownedMap.set(
          fallbackSeason,
          [...new Set([...(ownedMap.get(fallbackSeason) ?? []), ...remainingUnknown])].sort((a, b) => a - b),
        );
        remainingUnknown.length = 0;
      }
    }
    if (!sortedSeasons.length && remainingUnknown.length) {
      const total = meta?.total_episodes ?? group.total_episodes ?? null;
      const ownedSet = new Set(remainingUnknown);
      const missing = total && total > 0
        ? Array.from({ length: total }, (_, i) => i + 1).filter((ep) => !ownedSet.has(ep))
        : [];
      return [{ season: null as number | null, owned: remainingUnknown, total, missing }];
    }
    const rows: Array<{ season: number | null; owned: number[]; total: number | null; missing: number[] }> = sortedSeasons.map((s) => {
      const owned = ownedMap.get(s) ?? [];
      const total: number | null = seasonTotals[String(s)] ?? null;
      const ownedSet = new Set(owned);
      const missing = total && total > 0
        ? Array.from({ length: total }, (_, i) => i + 1).filter((ep) => !ownedSet.has(ep))
        : [];
      return { season: s, owned, total, missing };
    });
    if (remainingUnknown.length > 0) {
      rows.push({ season: null, owned: remainingUnknown, total: null, missing: [] });
    }
    return rows;
  }, [group, isSeries, seasonTotals, meta?.total_episodes]);

  const allSeasonsTotal = useMemo(() => {
    const totals = Object.entries(seasonTotals)
      .filter(([k, v]) => Number(k) > 0 && v > 0)
      .map(([, v]) => v);
    if (totals.length > 0) return totals.reduce((a, b) => a + b, 0);
    if (group?.season_totals_mismatch) return group?.total_episodes ?? null;
    return group?.total_episodes ?? meta?.total_episodes ?? null;
  }, [seasonTotals, group?.season_totals_mismatch, group?.total_episodes, meta?.total_episodes]);

  const ownedCount = group ? episodeCount(group) : 0;
  const totalMissingCount = useMemo(
    () => seasonRows.reduce((acc, row) => acc + row.missing.length, 0),
    [seasonRows],
  );
  const isComplete = Boolean(isSeries && allSeasonsTotal && ownedCount >= allSeasonsTotal && totalMissingCount === 0);

  const openAddEpisodes = () => {
    if (!group) return;
    const pairs: Array<[number | null, number]> = [];
    for (const [s, eps] of seasonGroups(group)) {
      for (const ep of eps) pairs.push([s, ep]);
    }
    onClose();
    openSubmitDialog({
      tab: 'search',
      source: 'all',
      query: group.title,
      originalTitle: group.original_title || undefined,
      ownedEpisodes: { title: group.title, pairs },
    });
  };

  const openSearchMoviePart = (part: IMovieCollectionPart) => {
    onClose();
    openSubmitDialog({
      tab: 'search',
      source: 'all',
      query: part.title,
      originalTitle: part.original_title && part.original_title !== part.title ? part.original_title : undefined,
    });
  };

  const handleFollowMoviePart = async (part: IMovieCollectionPart) => {
    if (followBusyId !== null) return;
    setFollowBusyId(part.tmdbid);
    try {
      if (part.subscribed && part.subscription_id) {
        await subscriptionApi.remove({
          id: part.subscription_id,
          title: part.title,
          season: 0,
          tmdbid: part.tmdbid,
          media_type: 'movie',
        });
        toast.success(`已取消追更《${part.title}》`);
        setMetaState((prev) => prev?.data?.collection ? {
          ...prev,
          data: {
            ...prev.data,
            collection: {
              ...prev.data.collection,
              parts: prev.data.collection.parts.map((p) =>
                p.tmdbid === part.tmdbid ? { ...p, subscribed: false, subscription_id: null } : p),
            },
          },
        } : prev);
      } else {
        const res = await subscriptionApi.add({
          title: part.title,
          tmdbid: part.tmdbid,
          media_type: 'movie',
        });
        toast.success(`已追更《${part.title}》，后续出现资源将自动入库`);
        setMetaState((prev) => prev?.data?.collection ? {
          ...prev,
          data: {
            ...prev.data,
            collection: {
              ...prev.data.collection,
              parts: prev.data.collection.parts.map((p) =>
                p.tmdbid === part.tmdbid ? { ...p, subscribed: true, subscription_id: res.subscription.id ?? null } : p),
            },
          },
        } : prev);
      }
      void refreshDashboard();
    } catch (err) {
      toast.error(errorMessage(err, '更新电影追更失败'));
    } finally {
      setFollowBusyId(null);
    }
  };

  const [subOverride, setSubOverride] = useState<{
    key: string;
    subscribed: boolean;
    finished: boolean;
    id: number | null;
    season: number | null;
  } | null>(null);

  const subStateKey = group ? `${group.tmdbid ?? group.title}` : '';
  const activeSubOverride = subOverride && subOverride.key === subStateKey ? subOverride : null;
  const isSubscribed = activeSubOverride
    ? activeSubOverride.subscribed
    : Boolean(meta?.subscribed ?? group?.subscribed);
  const isSubFinished = activeSubOverride
    ? activeSubOverride.finished
    : Boolean(meta?.subscription_finished ?? group?.subscription_finished);
  const currentSubId = activeSubOverride
    ? activeSubOverride.id
    : (meta?.subscription_id ?? group?.subscription_id ?? null);
  const currentSubSeason = activeSubOverride
    ? activeSubOverride.season
    : (meta?.subscription_season ?? group?.subscription_season ?? null);

  const handleSubscribe = async () => {
    if (!group || subscribing) return;
    const knownSeasons = seasonRows.map((r) => r.season).filter((s): s is number => s !== null && s > 0);
    const latestSeason = knownSeasons.length ? Math.max(...knownSeasons) : 1;
    setSubscribing(true);
    try {
      if (isSubscribed && currentSubId !== null) {
        const targetSeason = currentSubSeason ?? latestSeason;
        await subscriptionApi.remove({
          id: currentSubId,
          title: group.title,
          season: targetSeason,
          tmdbid: group.tmdbid ?? null,
          media_type: 'tv',
        });
        setSubOverride({ key: subStateKey, subscribed: false, finished: false, id: null, season: null });
        toast.success(`已取消追更《${group.title}》第 ${targetSeason} 季`);
        void refreshDashboard();
        onDeleted();
      } else if (isSubFinished && currentSubId !== null) {
        const targetSeason = currentSubSeason ?? latestSeason;
        await subscriptionApi.reopen({
          id: currentSubId,
          title: group.title,
          season: targetSeason,
          tmdbid: group.tmdbid ?? null,
          media_type: 'tv',
        });
        setSubOverride({ key: subStateKey, subscribed: true, finished: false, id: currentSubId, season: targetSeason });
        toast.success(`已恢复追更《${group.title}》第 ${targetSeason} 季`);
        void refreshDashboard();
        onDeleted();
      } else {
        const res = await subscriptionApi.add({
          title: group.title,
          season: latestSeason,
          tmdbid: group.tmdbid,
          total: seasonTotals[String(latestSeason)] ?? null,
        });
        setSubOverride({
          key: subStateKey,
          subscribed: true,
          finished: false,
          id: res.subscription.id ?? null,
          season: res.subscription.season,
        });
        announceSubscription(res.subscription, res.pending);
        if (res.unignored) {
          toast.info(`已自动将《${res.unignored_title || group.title}》移出「不再接收」名单`);
        }
        void refreshDashboard();
        onDeleted();
      }
    } catch (err) {
      toast.error(errorMessage(err, isSubscribed ? '取消追更失败' : '加入追剧失败'));
    } finally {
      setSubscribing(false);
    }
  };

  const handleDelete = async (deleteCloudFiles: boolean) => {
    if (!group || deleting) return;
    const ok = await confirmDialog({
      title: deleteCloudFiles ? `删除《${group.title}》并移入 115 回收站？` : `仅清除《${group.title}》的本地入库记录？`,
      description: deleteCloudFiles
        ? '将把 NestFlix 记录中该作品对应的网盘文件移入 115 回收站（可从 115 回收站恢复），并清除本地影库与去重记录，之后可重新搜索入库。'
        : '保留 115 网盘里的文件不动，只清除 NestFlix 的本地影库与去重记录。',
      confirmText: deleteCloudFiles ? '移入回收站并清除' : '仅清除记录',
      destructive: true,
    });
    if (!ok) return;
    setDeleting(deleteCloudFiles ? 'cloud' : 'local');
    try {
      const res = await libraryApi.deleteWork({
        title: group.title,
        year: group.year,
        tmdbid: group.tmdbid,
        media_type: group.media_type,
        tmdb_kind: group.tmdb_kind,
        delete_cloud_files: deleteCloudFiles,
      });
      const dirPart = res.pruned_dirs ? `、${res.pruned_dirs} 个空目录` : '';
      toast.success(
        deleteCloudFiles
          ? `已清除《${group.title}》入库记录，${res.trashed_files} 个文件${dirPart}已移入 115 回收站`
          : `已清除《${group.title}》的本地入库记录`,
      );
      void refreshDashboard();
      onDeleted();
      onClose();
    } catch (err) {
      toast.error(errorMessage(err, '删除入库记录失败'));
    } finally {
      setDeleting(null);
    }
  };

  const handleReconcile = async () => {
    if (!group || reconciling || deleting) return;
    setReconciling(true);
    try {
      const res = await libraryApi.reconcileWork({
        title: group.title,
        year: group.year,
        tmdbid: group.tmdbid,
        media_type: group.media_type,
        tmdb_kind: group.tmdb_kind,
      });
      if (res.removed_files > 0) {
        toast.success(
          `校准完成：移除 ${res.removed_files} 个网盘已删文件记录${res.remaining_files ? `，保留 ${res.remaining_files} 个现存文件` : ''}`,
        );
        void refreshDashboard();
        onDeleted();
        if (res.remaining_files === 0) onClose();
      } else {
        toast.success(`校准完成：记录与 115 现存文件一致（共 ${res.checked_files} 个文件）`);
      }
    } catch (err) {
      toast.error(errorMessage(err, '校准 115 网盘失败'));
    } finally {
      setReconciling(false);
    }
  };

  const actionBusy = deleting !== null || subscribing || reconciling;
  const moreItems: ActionMenuItem[] = canDelete
    ? [
        {
          key: 'reconcile',
          label: reconciling ? '校准中…' : '校准网盘',
          hint: '移除 115 已删文件并释放去重',
          icon: reconciling ? <Loader2 className="animate-spin" /> : <RefreshCw />,
          disabled: actionBusy,
          onSelect: () => void handleReconcile(),
        },
        {
          key: 'clear_local',
          label: '清除记录',
          hint: '保留 115 网盘文件',
          icon: <Eraser />,
          disabled: actionBusy,
          onSelect: () => void handleDelete(false),
        },
        {
          key: 'delete_cloud',
          label: '删除文件',
          hint: '移入 115 回收站并清除记录',
          icon: <Trash2 />,
          destructive: true,
          dividerBefore: true,
          disabled: actionBusy,
          onSelect: () => void handleDelete(true),
        },
      ]
    : [];

  const footer = (canDelete || isSeries) ? (
    <div className="flex items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        {isSeries ? (
          <Button
            size="sm"
            disabled={actionBusy}
            onClick={openAddEpisodes}
            title="搜索资源站或粘贴链接补齐缺失集数"
          >
            <Plus />补集
          </Button>
        ) : null}
        {isSeries ? (
          <Button
            variant={isSubscribed ? 'secondary' : 'outline'}
            size="sm"
            disabled={actionBusy}
            onClick={() => void handleSubscribe()}
            title={
              isSubscribed
                ? '已在追剧列表中，点击可取消追剧'
                : isSubFinished
                  ? '此前已归入完结，点击恢复追剧'
                  : '加入追剧列表，自动跟进新集'
            }
          >
            {subscribing ? <Loader2 className="animate-spin" /> : isSubscribed ? <Check /> : <BellPlus />}
            {isSubscribed ? '已追剧' : isSubFinished ? '恢复追剧' : '追剧'}
          </Button>
        ) : null}
      </div>
      {moreItems.length ? (
        <ActionMenu
          side="top"
          disabled={actionBusy}
          label="更多操作"
          buttonClassName="size-9 rounded-lg border border-border/80 bg-secondary/50 hover:bg-accent"
          items={moreItems}
        />
      ) : null}
    </div>
  ) : null;

  return (
    <Sheet
      open={group !== null}
      onOpenChange={(open) => { if (!open && !actionBusy) onClose(); }}
      title={group?.title ?? ''}
      description={group ? [mediaTypeLabel(group.media_type), group.year, genres.slice(0, 3).join(' / ')].filter(Boolean).join(' · ') : undefined}
      backdrop={group?.backdrop_path}
      footer={footer}
    >
      {group ? (
        <div className="space-y-5">
          <div className={cn('flex gap-4', group.backdrop_path && 'pt-24')}>
            <MediaCover title={group.title} posterPath={group.poster_path} backdropPath={group.backdrop_path} mediaType={group.media_type} className="relative w-28 shrink-0 shadow-raised" />
            <dl className="relative grid content-end gap-x-4 gap-y-2 text-sm [grid-template-columns:auto_1fr]">
              {group.rating ? (
                <>
                  <dt className="text-muted-foreground">{group.rating_source === 'nfo' ? '评分' : 'TMDB 评分'}</dt>
                  <dd className="tabular-nums">{group.rating.toFixed(1)}</dd>
                </>
              ) : null}
              {group.source ? <><dt className="text-muted-foreground">来源</dt><dd>{SOURCE_LABELS[group.source]}</dd></> : null}
              <dt className="text-muted-foreground">{group.source === 'local' ? '目录分类' : '保存目录'}</dt><dd>{group.save_dir_alias ?? '—'}</dd>
              {group.resolution ? <><dt className="text-muted-foreground">清晰度</dt><dd>{group.resolution}</dd></> : null}
              <dt className="text-muted-foreground">字幕</dt>
              <dd>{group.subtitle_status?.label ?? '字幕未知'}</dd>
              <dt className="text-muted-foreground">{group.bytes <= 0 && group.storage_kind === 'strm' ? '文件形式' : '估算体积'}</dt>
              <dd className="tabular-nums">{sizeLabel(group)}</dd>
              {group.tasks > 0 ? <><dt className="text-muted-foreground">转存次数</dt><dd className="tabular-nums">{group.tasks}</dd></> : null}
              <dt className="text-muted-foreground">最近更新</dt>
              <dd title={fullTime(group.updated_at)}>{relativeTime(group.updated_at)}</dd>
            </dl>
          </div>

          {/* 影片类型标签（剧情 / 悬疑 / 喜剧 / 科幻 等） */}
          {genres.length ? (
            <div className="flex flex-wrap items-center gap-1.5">
              {genres.map((g) => (
                <span key={g} className="rounded-md bg-primary/12 px-2 py-0.5 text-xs font-medium text-primary-ink">
                  {g}
                </span>
              ))}
            </div>
          ) : null}

          {group.overview ? <p className="text-[13px] leading-6 text-muted-foreground">{group.overview}</p> : null}
          {group.release.length ? (
            <div className="flex flex-wrap gap-1">
              {group.release.map((tag) => (
                <span key={tag} className="rounded bg-muted px-1.5 text-[11px] leading-[18px] text-muted-foreground">{tag}</span>
              ))}
            </div>
          ) : null}

          {isSeries ? (
            <section className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-[13px] font-semibold tabular-nums">
                  {ownedCount > 0
                    ? allSeasonsTotal
                      ? `已收录 ${ownedCount} / ${allSeasonsTotal} 集${seasonRows.length > 1 ? `（共 ${seasonRows.length} 季）` : ''}`
                      : `已收录 ${ownedCount} 集`
                    : allSeasonsTotal
                      ? `共 ${allSeasonsTotal} 集`
                      : '剧集集数'}
                </h3>
                {isComplete ? (
                  <span className="inline-flex items-center gap-1 rounded-full bg-success/15 px-2 py-0.5 text-[11px] font-semibold text-success-ink">
                    <CheckCircle2 className="size-3" />全剧已收齐
                  </span>
                ) : totalMissingCount > 0 ? (
                  <span className="text-xs text-warning-ink tabular-nums">
                    共缺 {totalMissingCount} 集
                  </span>
                ) : metaLoading ? (
                  <Loader2 className="size-3.5 animate-spin text-muted-foreground" />
                ) : null}
              </div>

              {seasonRows.length ? (
                <div className="space-y-2.5">
                  {seasonRows.map((row) => {
                    const seasonLabel = row.season !== null ? `S${String(row.season).padStart(2, '0')}` : '全部';
                    const ownedSet = new Set(row.owned);
                    const uncollected = row.owned.length === 0;
                    const seasonComplete = Boolean(row.total && row.owned.length >= row.total && row.missing.length === 0);
                    const showFullGrid = Boolean(!uncollected && row.total && row.total > 0 && row.total <= 60);
                    const gridNums = showFullGrid
                      ? Array.from({ length: row.total! }, (_, i) => i + 1)
                      : row.owned;

                    return (
                      <div key={seasonLabel} className="rounded-xl border border-border/70 bg-muted/25 p-3 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="rounded-md bg-secondary px-2 py-0.5 font-mono text-xs font-semibold tabular-nums text-foreground">
                              {seasonLabel}
                            </span>
                            <span className="text-xs font-medium tabular-nums text-muted-foreground">
                              {row.total ? `${row.owned.length} / ${row.total} 集` : `已收 ${row.owned.length} 集`}
                            </span>
                          </div>
                          {uncollected ? (
                            <span className="rounded-full bg-muted px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
                              未收录{row.total ? ` · 缺 E01–E${String(row.total).padStart(2, '0')}` : ''}
                            </span>
                          ) : seasonComplete ? (
                            <span className="inline-flex items-center gap-1 rounded-full bg-success/15 px-2 py-0.5 text-[11px] font-semibold text-success-ink">
                              <CheckCircle2 className="size-3" />本季已收齐
                            </span>
                          ) : row.missing.length > 0 ? (
                            <span className="rounded-full bg-warning/12 px-2 py-0.5 text-[11px] font-medium text-warning-ink tabular-nums">
                              缺 {formatMissingRanges(row.missing)}
                            </span>
                          ) : null}
                        </div>

                        {gridNums.length ? (
                          <div className="flex flex-wrap gap-1.5">
                            {gridNums.map((ep) => {
                              const has = ownedSet.has(ep);
                              return (
                                <span
                                  key={ep}
                                  title={has ? `${seasonLabel}E${String(ep).padStart(2, '0')} 已收录` : `${seasonLabel}E${String(ep).padStart(2, '0')} 缺失`}
                                  className={cn(
                                    'min-w-8 rounded-md px-1.5 py-0.5 text-center text-xs font-medium tabular-nums',
                                    has
                                      ? 'bg-primary/14 text-primary-ink'
                                      : 'border border-dashed border-warning/50 bg-warning/5 text-warning-ink/85',
                                  )}
                                >
                                  {String(ep).padStart(2, '0')}
                                </span>
                              );
                            })}
                          </div>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <p className="text-xs text-muted-foreground">暂未识别出具体集号，可点下方「加集数 / 补集」补充其余集数。</p>
              )}
            </section>
          ) : null}

          {/* 电影同系列 / 同 IP 影片（前传、续集与未上映追更） */}
          {!isSeries && (metaLoading || meta?.collection) ? (
            <section className="space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <h3 className="flex items-center gap-1.5 text-[13px] font-semibold">
                  <Film className="size-3.5 text-primary-ink" />
                  <span>{meta?.collection?.name ? `同系列 · ${meta.collection.name}` : '同系列影片'}</span>
                </h3>
                {meta?.collection ? (
                  <span className="font-mono text-xs text-muted-foreground tabular-nums">
                    已收 {meta.collection.owned_count} / {meta.collection.total_count} 部
                  </span>
                ) : (
                  <Loader2 className="size-3.5 animate-spin text-muted-foreground" />
                )}
              </div>
              {meta?.collection ? (
                <div className="divide-y divide-border/70 overflow-hidden rounded-xl border border-border/80 bg-secondary/25">
                  {meta.collection.parts.map((part) => {
                    const busy = followBusyId === part.tmdbid;
                    return (
                      <div key={part.tmdbid} className="flex items-center gap-3 px-3 py-2.5">
                        <MediaCover
                          title={part.title}
                          posterPath={part.poster_path} backdropPath={part.backdrop_path}
                          mediaType="movie"
                          quality="w185"
                          className="w-9 shrink-0 rounded"
                        />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5">
                            <span className="truncate text-[13px] font-medium text-foreground">{part.title}</span>
                            {part.is_current ? (
                              <span className="shrink-0 rounded bg-muted px-1.5 py-px text-[10px] text-muted-foreground">当前</span>
                            ) : null}
                          </div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[11px] text-muted-foreground">
                            <span>{part.release_date ? part.release_date.slice(0, 7) : '待定档'}</span>
                            {part.rating ? <span className="tabular-nums">★ {part.rating.toFixed(1)}</span> : null}
                            {part.upcoming ? (
                              <span className="inline-flex items-center gap-0.5 text-warning-ink">
                                <Clock className="size-2.5" />待上映
                              </span>
                            ) : null}
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          {part.in_library ? (
                            <span className="inline-flex items-center gap-1 rounded-full bg-success/15 px-2 py-0.5 text-[11px] font-semibold text-success-ink">
                              <Check className="size-3" />已入库
                            </span>
                          ) : (
                            <>
                              {!part.upcoming ? (
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="outline"
                                  className="h-7 px-2.5 text-xs"
                                  onClick={() => openSearchMoviePart(part)}
                                >
                                  <Search className="size-3" />搜片
                                </Button>
                              ) : null}
                              <Button
                                type="button"
                                size="sm"
                                variant={part.subscribed ? 'secondary' : 'default'}
                                disabled={busy}
                                className="h-7 px-2.5 text-xs"
                                onClick={() => void handleFollowMoviePart(part)}
                                title={part.subscribed ? '点击取消追更' : '加入追更，后续出现资源自动放行入库'}
                              >
                                {busy ? <Loader2 className="size-3 animate-spin" /> : part.subscribed ? <Check className="size-3" /> : <BellPlus className="size-3" />}
                                {part.subscribed ? '已追更' : '追更新'}
                              </Button>
                            </>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : null}
            </section>
          ) : null}

          <section className="space-y-2">
            <h3 className="flex items-center gap-1.5 text-[13px] font-semibold"><FolderTree className="size-3.5 text-muted-foreground" />文件</h3>
            {group.files.length ? (
              <ul className="space-y-1 rounded-lg border bg-muted/40 p-3 font-mono text-xs leading-5">
                {group.files.map((path) => {
                  const cut = path.lastIndexOf('/');
                  return (
                    <li key={path} className="break-all">
                      {cut > 0 ? <span className="text-muted-foreground">{path.slice(0, cut + 1)}</span> : null}
                      {path.slice(cut + 1)}
                    </li>
                  );
                })}
              </ul>
            ) : <p className="text-xs text-muted-foreground">没有整理记录。</p>}
          </section>
        </div>
      ) : null}
    </Sheet>
  );
}

export default function LibraryPage() {
  const [query, setQuery] = useState('');
  const submitted = useDebounced(query);
  const [type, setType] = useState('');
  const [source, setSource] = useState<LibrarySourceFilter>('all');
  const [sort, setSort] = useState<Sort>('recent');
  const [view, setView] = useState<View>(readStoredView);
  const [open, setOpen] = useState<ITitleGroup | null>(null);

  // 按片名排序要用浏览器的中文拼音排序，必须读全部；其余排序由后端排好、分页读取
  const paged = sort !== 'title';
  const params = { q: submitted || undefined, mediaType: type || undefined, source, sort: paged ? sort : undefined };
  const library = useAsync(
    () => libraryApi.list({ ...params, limit: paged ? LIBRARY_PAGE_SIZE : undefined }),
    [submitted, type, source, sort],
    '读取媒体库失败',
  );
  const result = library.stale ? undefined : library.data;

  // 「加载更多」读到的后续页；换了第一页的结果（筛选、排序、刷新）就作废并使在途旧请求失效
  const [pagedState, setPagedState] = useState<LibraryPageState | null>(null);
  const [loadingBase, setLoadingBase] = useState<ILibraryResp | null>(null);
  const loadSeqRef = useRef(0);
  useEffect(() => () => { loadSeqRef.current += 1; }, [result]);

  const page = useMemo(() => {
    if (!result) return null;
    return pagedState?.base === result ? pagedState : initLibraryPages(result, paged);
  }, [result, pagedState, paged]);
  const loaded = useMemo(() => page?.groups ?? [], [page]);
  const total = page?.total ?? 0;
  const estimatedGb = page?.estimatedGb ?? 0;
  const hasMore = page?.hasMore ?? false;
  const loadingMore = result !== undefined && loadingBase === result;

  const loadMore = async () => {
    if (!result || !page || !page.hasMore || loadingMore) return;
    const base = result;
    const seq = ++loadSeqRef.current;
    const offset = page.cursor;
    setLoadingBase(base);
    try {
      const next = await libraryApi.list({ ...params, limit: LIBRARY_PAGE_SIZE, offset });
      if (loadSeqRef.current !== seq) return;
      setPagedState((prev) => appendLibraryPage(
        prev?.base === base ? prev : initLibraryPages(base, paged),
        next,
        groupKey,
      ));
    } catch (e) {
      if (loadSeqRef.current !== seq) return;
      toast.error(errorMessage(e, '读取更多作品失败'));
    } finally {
      if (loadSeqRef.current === seq) setLoadingBase(null);
    }
  };

  const groups = useMemo(() => {
    const list = [...loaded];
    if (sort === 'title') list.sort((a, b) => a.title.localeCompare(b.title, 'zh-CN'));
    else if (sort === 'size') list.sort((a, b) => b.bytes - a.bytes);
    else list.sort((a, b) => b.updated_at - a.updated_at);
    return list;
  }, [loaded, sort]);

  useLiveReload(LIBRARY_LIVE_SCOPES, library.reload);
  const activeGroup = useMemo(
    () => (open ? groups.find((g) => groupKey(g) === groupKey(open)) ?? open : null),
    [open, groups],
  );

  const switchView = (next: View) => { setView(next); storeView(next); };

  return (
    <Page
      title="影库"
      actions={result ? (
        <span className="text-xs text-muted-foreground sm:text-sm">
          <b className="font-semibold tabular-nums text-foreground">{total}</b> 部
          {estimatedGb > 0 ? (
            <> · 约 <b className="font-semibold tabular-nums text-foreground">{estimatedGb}</b> GB</>
          ) : null}
        </span>
      ) : null}
    >
      <MediaHubTabs />
      <div className="mb-5 flex flex-col gap-3 md:flex-row md:flex-wrap md:items-center">
        <div className="flex flex-wrap items-center gap-2">
          <Segmented label="类型" size="md" value={type} onChange={setType} options={TYPES} className="shrink-0" />
          {result?.has_local || source !== 'all' ? (
            <Segmented label="来源" size="md" value={source} onChange={setSource} options={SOURCES} className="shrink-0" />
          ) : null}
        </div>
        <div className="flex flex-1 gap-2 md:justify-end">
          <div className="relative flex-1 md:max-w-sm">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索片名" className="pl-9" />
          </div>
          <Select value={sort} onValueChange={(v) => setSort(v as Sort)} options={SORTS} aria-label="排序" className="w-28 shrink-0" />
          <Segmented label="显示方式" size="md" value={view} onChange={switchView} options={VIEWS} className="shrink-0" />
        </div>
      </div>

      {!result ? (
        library.error ? (
          <ErrorState title="读取媒体库失败" error={library.error} onRetry={library.reload} retrying={library.loading} />
        ) : (
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6">
            {Array.from({ length: 12 }, (_, i) => <Skeleton key={i} className="aspect-[2/3] rounded-lg" />)}
          </div>
        )
      ) : groups.length === 0 ? (
        <EmptyState
          icon={submitted || type || source !== 'all' ? Search : LibraryBig}
          title={submitted || type || source !== 'all' ? '没有匹配的作品' : '媒体库还是空的'}
          description={submitted || type || source !== 'all' ? '换个关键词、类型或来源试试。' : '资源转存并整理完成后，会按片名汇总到这里。'}
        />
      ) : view === 'grid' ? (
        <div className="grid grid-cols-2 gap-x-3 gap-y-5 sm:grid-cols-4 sm:gap-x-4 md:grid-cols-5 lg:grid-cols-6">
          {groups.map((g) => (
            <PosterCard key={groupKey(g)} title={g.title} subtitle={summary(g)} posterPath={g.poster_path} backdropPath={g.backdrop_path} mediaType={g.media_type}
              rating={g.rating} overview={g.overview} onOpen={() => setOpen(g)}
              // 海报墙可能上千部：屏外卡片跳过布局/绘制，contain-intrinsic-size 给预估高度避免滚动条跳动
              className="[content-visibility:auto] [contain-intrinsic-size:auto_320px]"
              details={[g.resolution, g.media_type !== 'movie' && g.episodes.length
                ? (g.episode_pairs ? seasonsLabel(g.episode_pairs) : `${episodeCount(g)} 集`) : null,
                sizeLabel(g)].filter(Boolean).join(' · ')} />
          ))}
        </div>
      ) : (
        <div className="divide-y overflow-hidden rounded-xl glass-panel shadow-card">
          {groups.map((g) => (
            <button key={groupKey(g)} type="button" onClick={() => setOpen(g)}
              className="flex w-full items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-muted/50">
              <MediaCover title={g.title} posterPath={g.poster_path} backdropPath={g.backdrop_path} mediaType={g.media_type} quality="w185" className="w-9 shrink-0 rounded-md" />
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">
                  {g.title}{g.year ? <span className="ml-1.5 text-xs font-normal text-muted-foreground">{g.year}</span> : null}
                </div>
                <div className="truncate text-xs text-muted-foreground">
                  {mediaTypeLabel(g.media_type)}{g.resolution ? ` · ${g.resolution}` : ''}
                  {g.media_type !== 'movie' && g.episodes.length
                    ? ` · ${g.episode_pairs ? seasonsLabel(g.episode_pairs) : `${g.episodes.length} 集：${compactEpisodes(g.episodes, 4)}`}` : ''}
                  {g.source === 'local' ? ' · 本地库' : g.source === 'both' ? ' · 双库' : ''}
                  {g.subtitle_status ? ` · ${g.subtitle_status.label}` : ''}
                </div>
              </div>
              <span className="hidden w-24 shrink-0 truncate text-xs text-muted-foreground sm:block">{g.save_dir_alias ?? ''}</span>
              <span className="w-16 shrink-0 text-right text-xs tabular-nums text-muted-foreground">{sizeLabel(g)}</span>
            </button>
          ))}
        </div>
      )}

      {result && hasMore ? (
        <div className="mt-6 flex flex-col items-center gap-2">
          <span className="text-xs text-muted-foreground">已显示 {loaded.length} / {total} 部</span>
          <Button variant="outline" onClick={loadMore} disabled={loadingMore}>{loadingMore ? '读取中…' : '加载更多'}</Button>
        </div>
      ) : null}

      <GroupSheet
        group={activeGroup}
        onClose={() => setOpen(null)}
        onDeleted={() => {
          setPagedState(null);
          library.reload();
        }}
      />
    </Page>
  );
}
