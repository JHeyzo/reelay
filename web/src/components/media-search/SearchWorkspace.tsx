import {
  Activity, AlertTriangle, ArrowLeft, CheckSquare, ChevronDown, Film, LoaderCircle, Plus, Search, Square, Tv,
} from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { configApi } from '@/api/config';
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
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { refreshDashboard } from '@/hooks/useDashboard';
import { compactEpisodes } from '@/lib/format';
import type { SubmitDialogOwnedEpisodes, SubmitDialogReplaceTask } from '@/lib/submitDialog';
import type { ITaskDetail } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';
import { buildWantedPayload, defaultWantedEpisodes } from '@/lib/wantedEpisodes';

const DIRECT_LINK_RE = /(?:magnet:\?|ed2k:\/\/|115(?:cdn)?\.com\/s\/|anxia\.com\/s\/)/i;
const DV_TOKEN_RE = /(?:^|[^A-Za-z0-9])(?:DV|DoVi|Dolby[ .]?Vision)(?=$|[^A-Za-z0-9])|杜比视界/i;
const HDR_COMPAT_RE = /(?:^|[^A-Za-z0-9])(?:HDR10\+|HDR10Plus|HDR10|HDR|HLG)(?=$|[^A-Za-z0-9])/i;

export type HdrKind = 'pure_dv' | 'hdr_dv' | 'hdr' | 'sdr';

function detectHdrKind(name: string): HdrKind {
  const text = name || '';
  const hasDv = DV_TOKEN_RE.test(text);
  const hasHdr = HDR_COMPAT_RE.test(text);
  if (hasDv && !hasHdr) return 'pure_dv';
  if (hasDv && hasHdr) return 'hdr_dv';
  if (hasHdr) return 'hdr';
  return 'sdr';
}

function itemEpisodes(item: IMediaResource['items'][number]): number[] {
  const raw = Array.isArray(item.episodes) && item.episodes.length > 0
    ? item.episodes
    : (item.episode != null ? [item.episode] : []);
  const uniq = new Set<number>();
  for (const ep of raw) {
    if (typeof ep === 'number' && Number.isInteger(ep) && ep > 0) uniq.add(ep);
  }
  return [...uniq].sort((a, b) => a - b);
}

const FALLBACK_SOURCES: IMediaSearchSourceOption[] = [];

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
  return source;
}

function SourceTag({ source, labelMap }: { source: ConcreteMediaSource; labelMap: Record<string, string> }) {
  return (
    <span className="shrink-0 rounded-full bg-secondary px-2 py-0.5 text-[10.5px] font-semibold text-foreground/85 ring-1 ring-border">
      {resolveSourceLabel(source, labelMap)}
    </span>
  );
}

export interface SearchWorkspaceProps {
  active: boolean;
  open: boolean;
  initialSource: MediaSearchSource;
  initialQuery: string;
  originalTitle: string;
  saveDirs: string[];
  dir: string;
  onDirChange: (next: string) => void;
  ownedEpisodes?: SubmitDialogOwnedEpisodes;
  replaceTask?: SubmitDialogReplaceTask;
  busy: boolean;
  onBusyChange: (busy: boolean) => void;
  pendingOpenResource?: { source: ConcreteMediaSource; id: string; seq: number } | null;
  onSwitchToPaste: (pastedText: string) => void;
  onSubmitted?: (task: ITaskDetail) => void;
  onClose: () => void;
  onFooterChange: (node: React.ReactNode) => void;
}

export function SearchWorkspace({
  active,
  open,
  initialSource,
  initialQuery,
  originalTitle,
  saveDirs,
  dir,
  onDirChange,
  ownedEpisodes,
  replaceTask,
  busy,
  onBusyChange,
  pendingOpenResource,
  onSwitchToPaste,
  onSubmitted,
  onClose,
  onFooterChange,
}: SearchWorkspaceProps) {
  const navigate = useNavigate();
  const searchSeqRef = useRef(0);
  const probeRunRef = useRef(0);
  const lastOpenedResSeqRef = useRef(0);

  const [availableSources, setAvailableSources] = useState<IMediaSearchSourceOption[]>(FALLBACK_SOURCES);
  const [sourcesLoaded, setSourcesLoaded] = useState(false);
  const [source, setSource] = useState<MediaSearchSource>(initialSource);
  const [query, setQuery] = useState(initialQuery);
  const [searching, setSearching] = useState(false);
  const [pendingSources, setPendingSources] = useState<string[]>([]);
  const [results, setResults] = useState<IMediaSearchItem[] | null>(null);
  const [sourceNotes, setSourceNotes] = useState<Record<string, IMediaSourceStatus>>({});
  const [loadingRes, setLoadingRes] = useState(false);
  const [resource, setResource] = useState<IMediaResource | null>(null);
  const [season, setSeason] = useState<number | null>(null);
  const [resFilter, setResFilter] = useState('');
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [probing, setProbing] = useState(false);
  const [probeProgress, setProbeProgress] = useState<{ done: number; total: number } | null>(null);
  const [probeMap, setProbeMap] = useState<Record<string, IMediaProbeItem>>({});
  const [avoidPureDv, setAvoidPureDv] = useState(false);
  const [hidePureDv, setHidePureDv] = useState(false);
  // 多集条目展开选集：expanded 为展开了集号 chips 的条目；wantedByItem 只存用户手动改过的勾选，
  // 未改过的条目按「缺集默认勾、已入库默认不勾」实时解析（见 effectiveWanted）。
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [wantedByItem, setWantedByItem] = useState<Record<string, number[]>>({});

  const sourceLabelMap = useMemo(() => {
    const map: Record<string, string> = {};
    for (const s of availableSources) map[s.id] = s.label;
    return map;
  }, [availableSources]);

  const dirOptions = useMemo(
    () => saveDirs.map((item) => ({ value: item, label: item })),
    [saveDirs],
  );

  // 加载可用资源站列表（含最新自定义 YAML 站点）与版本偏好（是否避开纯杜比视界 DV）
  useEffect(() => {
    if (!open) return;
    let alive = true;
    mediaSearchApi.sources()
      .then((res) => {
        if (!alive) return;
        const list = Array.isArray(res.sources) && res.sources.length > 0 ? res.sources : FALLBACK_SOURCES;
        setAvailableSources(list);
        setSourcesLoaded(true);
      })
      .catch(() => {
        if (alive) setSourcesLoaded(true);
      });
    configApi.get()
      .then((resp) => {
        if (!alive) return;
        const rel = (resp.config?.release ?? {}) as Record<string, unknown>;
        const hdrPref = String(rel.hdr ?? 'any');
        const wantAvoid = hdrPref === 'avoid_dv' || hdrPref === 'avoid';
        setAvoidPureDv(wantAvoid);
        setHidePureDv(false);
      })
      .catch(() => {
        // 读取配置失败不影响搜片主流程
      });
    return () => { alive = false; };
  }, [open]);

  const openResource = async (src: ConcreteMediaSource, resourceId: string) => {
    probeRunRef.current += 1;
    setProbing(false);
    setProbeProgress(null);
    setProbeMap({});
    setLoadingRes(true);
    try {
      const data = await mediaSearchApi.resource(src, resourceId);
      setResource(data);
      const seasons = data.seasons ?? [];
      // 多季长剧默认选中第一季（或最近一季），避免一次性渲染几百条 DOM 造成卡顿
      const defaultSeason = seasons.length > 0
        ? (ownedEpisodes?.pairs.length ? seasons[seasons.length - 1] : seasons[0])
        : null;
      setSeason(defaultSeason);
      setResFilter('');
      setPicked(new Set());
      setExpanded(new Set());
      setWantedByItem({});
    } catch (err) {
      toast.error(errorMessage(err, '读取作品资源列表失败'));
    } finally {
      setLoadingRes(false);
    }
  };

  // 从粘贴页跳转过来打开具体站点作品
  useEffect(() => {
    if (!pendingOpenResource || pendingOpenResource.seq === lastOpenedResSeqRef.current) return;
    lastOpenedResSeqRef.current = pendingOpenResource.seq;
    void openResource(pendingOpenResource.source, pendingOpenResource.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingOpenResource]);

  const runSearch = (rawQuery: string, targetSource: MediaSearchSource) => {
    const trimmed = rawQuery.trim();
    if (!trimmed) return;
    if (DIRECT_LINK_RE.test(trimmed)) {
      onSwitchToPaste(trimmed);
      return;
    }

    const seq = ++searchSeqRef.current;
    const targets: ConcreteMediaSource[] = targetSource === 'all'
      ? availableSources.map((s) => s.id)
      : [targetSource];

    setResource(null);
    setPicked(new Set());
    setExpanded(new Set());
    setWantedByItem({});
    setProbeMap({});
    setSourceNotes({});
    setResults([]);
    setSearching(true);
    setPendingSources(targets);

    const itemsBySrc: Record<string, IMediaSearchItem[]> = {};
    const notesBySrc: Record<string, IMediaSourceStatus> = {};
    let remaining = targets.length;

    const finishOne = (srcKey: string, items: IMediaSearchItem[], note: IMediaSourceStatus) => {
      if (searchSeqRef.current !== seq) return;
      itemsBySrc[srcKey] = items;
      notesBySrc[srcKey] = note;
      remaining -= 1;
      const merged = targetSource === 'all'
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
  };

  // 带初始关键词打开时自动触发一次检索（纯异步回调更新状态）
  useEffect(() => {
    if (!open || !active || !sourcesLoaded) return;
    const trimmed = initialQuery.trim();
    if (!trimmed) return;
    const timer = window.setTimeout(() => {
      setSource(initialSource);
      setQuery(trimmed);
      runSearch(trimmed, initialSource);
    }, 0);
    return () => {
      window.clearTimeout(timer);
      searchSeqRef.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, active, sourcesLoaded, initialQuery, initialSource]);

  const seasonScopedItems = useMemo(() => {
    if (!resource) return [];
    return resource.items.filter((item) => {
      if (season !== null && item.season !== season) return false;
      if (resFilter && item.resolution !== resFilter) return false;
      return true;
    });
  }, [resource, season, resFilter]);

  const pureDvCount = useMemo(
    () => seasonScopedItems.filter((it) => detectHdrKind(it.name) === 'pure_dv').length,
    [seasonScopedItems],
  );

  const visibleItems = useMemo(() => {
    const filtered = hidePureDv
      ? seasonScopedItems.filter((it) => detectHdrKind(it.name) !== 'pure_dv')
      : seasonScopedItems;
    const hasProbes = Object.keys(probeMap).length > 0;
    if (!hasProbes && !avoidPureDv) return filtered;
    return [...filtered].sort((a, b) => {
      if (avoidPureDv) {
        const da = detectHdrKind(a.name) === 'pure_dv' ? 1 : 0;
        const db = detectHdrKind(b.name) === 'pure_dv' ? 1 : 0;
        if (da !== db) return da - db;
      }
      if (hasProbes) {
        const pa = probeMap[a.item_id];
        const pb = probeMap[b.item_id];
        const sa = pa ? (pa.status === 'unknown' ? -1 : pa.seeders) : -2;
        const sb = pb ? (pb.status === 'unknown' ? -1 : pb.seeders) : -2;
        if (sa !== sb) return sb - sa;
      }
      return 0;
    });
  }, [seasonScopedItems, hidePureDv, probeMap, avoidPureDv]);

  const visibleMagnetIds = useMemo(
    () => visibleItems.filter((it) => it.has_magnet).map((it) => it.item_id),
    [visibleItems],
  );
  const unprobedMagnetIds = useMemo(
    () => visibleMagnetIds.filter((id) => !probeMap[id]),
    [visibleMagnetIds, probeMap],
  );

  const episodeCoverage = (item: IMediaResource['items'][number]) => {
    const eps = itemEpisodes(item);
    if (!eps.length || !ownedEpisodes?.pairs.length) {
      return { eps, ownedEps: [] as number[], missingEps: eps, allOwned: false, partial: false };
    }
    const ownedEps: number[] = [];
    const missingEps: number[] = [];
    for (const ep of eps) {
      const hit = ownedEpisodes.pairs.some(([s, oep]) => {
        if (oep !== ep) return false;
        return s === null || item.season === null || s === item.season;
      });
      if (hit) ownedEps.push(ep);
      else missingEps.push(ep);
    }
    return {
      eps,
      ownedEps,
      missingEps,
      allOwned: eps.length > 0 && missingEps.length === 0,
      partial: eps.length > 1 && ownedEps.length > 0 && missingEps.length > 0,
    };
  };

  const isOwnedEpisode = (item: IMediaResource['items'][number]): boolean => episodeCoverage(item).allOwned;

  const ownedSummary = useMemo(() => {
    if (!ownedEpisodes?.pairs.length) return '';
    const bySeason = new Map<number | null, number[]>();
    for (const [s, ep] of ownedEpisodes.pairs) {
      bySeason.set(s, [...(bySeason.get(s) ?? []), ep]);
    }
    return [...bySeason]
      .sort((a, b) => (a[0] ?? 0) - (b[0] ?? 0))
      .map(([s, eps]) => {
        const sorted = [...new Set(eps)].sort((a, b) => a - b);
        const prefix = s !== null ? `S${String(s).padStart(2, '0')} ` : '';
        return `${prefix}${compactEpisodes(sorted, 8)}`;
      })
      .join(' · ');
  }, [ownedEpisodes]);

  const ownedVisibleCount = useMemo(
    () => visibleItems.filter((it) => isOwnedEpisode(it)).length,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [visibleItems, ownedEpisodes],
  );

  const missingVisibleIds = useMemo(() => {
    const resScore = (res: string | null | undefined): number => {
      const r = (res || '').toLowerCase();
      if (r.includes('2160') || r.includes('4k')) return 4;
      if (r.includes('1080')) return 3;
      if (r.includes('720')) return 2;
      return r ? 1 : 0;
    };
    const rankItem = (it: IMediaResource['items'][number]): number => {
      const p = probeMap[it.item_id];
      const aliveScore = p
        ? (p.status === 'cold'
          ? -100000
          : p.status === 'hot'
            ? 20000 + Math.min(p.seeders, 9999)
            : p.status === 'warm'
              ? 10000 + Math.min(p.seeders, 9999)
              : 0)
        : 500;
      const hdrKind = detectHdrKind(it.name);
      // 开启「避开纯 DV」时，将单层杜比视界重罚到底，优先选可正常播放的 HDR10 / HDR+DV / SDR
      const dvPenalty = avoidPureDv && hdrKind === 'pure_dv' ? -50000 : 0;
      const watermarkPenalty = it.has_watermark ? -500 : 0;
      return aliveScore + dvPenalty + resScore(it.resolution) * 100 + watermarkPenalty + (it.has_magnet ? 10 : 0);
    };

    const bestByEp = new Map<string, IMediaResource['items'][number]>();
    const multiPacks: Array<{ item: IMediaResource['items'][number]; missingKeys: string[]; ownedCount: number; totalCount: number }> = [];
    const unkeyed: IMediaResource['items'][number][] = [];

    for (const it of visibleItems) {
      const cov = episodeCoverage(it);
      if (cov.allOwned) continue;
      if (cov.eps.length === 1) {
        const key = `${it.season ?? 0}:${cov.eps[0]}`;
        const prev = bestByEp.get(key);
        if (!prev || rankItem(it) > rankItem(prev)) {
          bestByEp.set(key, it);
        }
      } else if (cov.eps.length > 1) {
        if (cov.missingEps.length > 0) {
          multiPacks.push({
            item: it,
            missingKeys: cov.missingEps.map((ep) => `${it.season ?? 0}:${ep}`),
            ownedCount: cov.ownedEps.length,
            totalCount: cov.eps.length,
          });
        }
      } else {
        unkeyed.push(it);
      }
    }

    const chosenIds: string[] = [...bestByEp.values()].map((it) => it.item_id);
    const coveredKeys = new Set<string>(bestByEp.keys());

    // 针对单集资源覆盖不到的缺集（例如只缺 E24 但站里只有 21-24 包），用贪心集合覆盖挑出多余集最少、质量最优的多集包
    const remainingPacks = [...multiPacks];
    while (remainingPacks.length > 0) {
      let bestIdx = -1;
      let bestScore = -Infinity;
      for (let i = 0; i < remainingPacks.length; i += 1) {
        const pack = remainingPacks[i];
        const newlyCovered = pack.missingKeys.filter((k) => !coveredKeys.has(k));
        if (newlyCovered.length === 0) continue;
        // 优先覆盖更多未覆盖缺集，同时强烈倾向更少多余已入库集（21-24 优于 01-24），再按画质/活度/避 DV 决胜
        const score = rankItem(pack.item) + newlyCovered.length * 4000 - pack.ownedCount * 300 - pack.totalCount * 10;
        if (score > bestScore) {
          bestScore = score;
          bestIdx = i;
        }
      }
      if (bestIdx < 0) break;
      const pickedPack = remainingPacks.splice(bestIdx, 1)[0];
      chosenIds.push(pickedPack.item.item_id);
      for (const k of pickedPack.missingKeys) coveredKeys.add(k);
    }

    if (chosenIds.length > 0) return chosenIds;
    // 影库已有本剧集数且列表里没有任何缺集时，不再强行塞入无集号条目
    if (ownedVisibleCount > 0 || (ownedEpisodes?.pairs.length ?? 0) > 0) return [];
    if (unkeyed.length === 0) return [];
    const topUnkeyed = [...unkeyed].sort((a, b) => rankItem(b) - rankItem(a))[0];
    return topUnkeyed ? [topUnkeyed.item_id] : [];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visibleItems, ownedEpisodes, probeMap, avoidPureDv, ownedVisibleCount]);
  const allVisiblePicked = visibleItems.length > 0 && visibleItems.every((it) => picked.has(it.item_id));

  /** 条目当前有效勾选集：用户手动改过用手动值，否则缺集默认勾、已入库默认不勾。 */
  const effectiveWanted = (item: IMediaResource['items'][number]): number[] => {
    const manual = wantedByItem[item.item_id];
    if (manual) return manual;
    const cov = episodeCoverage(item);
    return defaultWantedEpisodes(cov.eps, cov.ownedEps);
  };

  const togglePick = (item: IMediaResource['items'][number]) => {
    const id = item.item_id;
    const willPick = !picked.has(id);
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    // 勾选多集包时自动展开集号 chips，让用户确认只要哪几集（缺集已默认勾）
    if (willPick && itemEpisodes(item).length > 1) {
      setExpanded((prev) => new Set(prev).add(id));
    }
  };

  const toggleExpanded = (id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  /** 切换某个集号 chip：已入库集可手动勾选（洗版）；勾空则顺带取消勾选该条目。 */
  const toggleEpisodeChip = (item: IMediaResource['items'][number], ep: number) => {
    const current = effectiveWanted(item);
    const next = current.includes(ep)
      ? current.filter((x) => x !== ep)
      : [...current, ep].sort((a, b) => a - b);
    setWantedByItem((prev) => ({ ...prev, [item.item_id]: next }));
    if (next.length === 0) {
      setPicked((prev) => {
        if (!prev.has(item.item_id)) return prev;
        const copy = new Set(prev);
        copy.delete(item.item_id);
        return copy;
      });
    } else if (!picked.has(item.item_id)) {
      // 在未勾选条目上点 chip 等同于勾选该条目并按当前选集提交
      setPicked((prev) => new Set(prev).add(item.item_id));
    }
  };

  const pickMissingVisible = () => {
    if (!missingVisibleIds.length) return;
    const chosen = new Set(missingVisibleIds);
    setPicked((prev) => {
      const next = new Set(prev);
      for (const it of visibleItems) {
        if (chosen.has(it.item_id)) next.add(it.item_id);
        else next.delete(it.item_id);
      }
      return next;
    });
    // 「仅选缺集」语义下多集包只补缺集：清掉手动选集，回到缺集默认勾
    setWantedByItem((prev) => {
      const next = { ...prev };
      for (const id of chosen) delete next[id];
      return next;
    });
    setExpanded((prev) => {
      const next = new Set(prev);
      for (const it of visibleItems) {
        if (chosen.has(it.item_id) && itemEpisodes(it).length > 1) next.add(it.item_id);
      }
      return next;
    });
  };

  const togglePickAllVisible = () => {
    const ids = visibleItems.map((it) => it.item_id);
    if (!ids.length) return;
    const allSelected = ids.every((id) => picked.has(id));
    setPicked((prev) => {
      const next = new Set(prev);
      if (allSelected) ids.forEach((id) => next.delete(id));
      else ids.forEach((id) => next.add(id));
      return next;
    });
    if (!allSelected) {
      // 「全选」即整包：多集条目选集重置为全集，提交时不带 wanted
      setWantedByItem((prev) => {
        const next = { ...prev };
        for (const it of visibleItems) {
          const eps = itemEpisodes(it);
          if (eps.length > 1) next[it.item_id] = eps;
        }
        return next;
      });
    }
  };

  /** 已选条目的 wanted 汇总（子集选集时非空）；底部按钮与提交共用。 */
  const pickedWanted = useMemo(() => {
    if (!resource || picked.size === 0) return null;
    return buildWantedPayload(
      resource.items
        .filter((it) => picked.has(it.item_id))
        .map((it) => ({
          season: it.season ?? season,
          episodes: itemEpisodes(it),
          selected: effectiveWanted(it),
        })),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resource, picked, wantedByItem, ownedEpisodes, season]);

  const handleProbeLiveness = async () => {
    if (!resource || !visibleItems.length) return;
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

  const submitDirectTo115 = async () => {
    if (!resource || picked.size === 0 || busy) return;
    onBusyChange(true);
    try {
      const itemIds = resource.items.filter((it) => picked.has(it.item_id)).map((it) => it.item_id);
      const task = await mediaSearchApi.submit(resource.source, resource.id, itemIds, {
        saveDirAlias: dir || undefined,
        season,
        replaceTaskId: replaceTask?.taskId,
        // 多集包子集选集时带 wanted，后端持久化到 selection_hints 只转存勾选集
        wantedEpisodes: pickedWanted?.wantedEpisodes,
        wantedPairs: pickedWanted?.wantedPairs,
      });
      const title = task.context.parsed?.title || resource.title;
      const unignored = (task.context.meta?.task as { auto_unignored?: string } | undefined)?.auto_unignored;
      const unignoreSuffix = unignored ? '，已自动移出「不再接收」' : '';
      toast.success(
        replaceTask
          ? `已换源加入 115 队列「${title}」（共 ${itemIds.length} 条），旧任务已自动关闭${unignoreSuffix}`
          : `已直接加入 115 转存队列「${title}」（共 ${itemIds.length} 条）${unignoreSuffix}`,
      );
      setPicked(new Set());
      setExpanded(new Set());
      setWantedByItem({});
      onDirChange('');
      void refreshDashboard();
      onSubmitted?.(task);
      onClose();
    } catch (err) {
      toast.error(errorMessage(err, '加入 115 失败'));
    } finally {
      onBusyChange(false);
    }
  };

  // 透出底部操作栏：仅在打开具体作品版本列表时显示固定底部栏
  useEffect(() => {
    if (!active) return;
    if (!resource) {
      onFooterChange(null);
      return;
    }
    onFooterChange(
      <div className="space-y-2.5">
        {dirOptions.length > 0 ? (
          <div className="flex items-center gap-2">
            <span className="shrink-0 text-xs text-muted-foreground">保存目录</span>
            <div className="min-w-0 flex-1">
              <Select
                value={dir}
                onValueChange={onDirChange}
                options={dirOptions}
                placeholder="按分类自动落盘"
              />
            </div>
          </div>
        ) : null}
        <div className="flex items-center justify-between gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => {
              probeRunRef.current += 1;
              setProbing(false);
              setProbeProgress(null);
              setResource(null);
              setPicked(new Set());
              setExpanded(new Set());
              setWantedByItem({});
              setProbeMap({});
            }}
          >
            <ArrowLeft className="size-3.5" />
            返回列表
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={busy || picked.size === 0}
            onClick={() => void submitDirectTo115()}
            className="flex-1 sm:flex-initial"
          >
            {busy ? <LoaderCircle className="size-3.5 animate-spin" /> : <Plus className="size-3.5" />}
            {busy
              ? '正在换链入队…'
              : `直接收进 115（已选 ${picked.size} 条${pickedWanted ? ` · 选集 ${compactEpisodes(pickedWanted.wantedEpisodes, 4)}` : ''}）`}
          </Button>
        </div>
      </div>,
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, resource, dir, dirOptions, busy, picked.size, pickedWanted]);

  if (!active) return null;

  const noteEntries = Object.entries(sourceNotes).filter(([, st]) => !st.ok && st.note);

  if (resource) {
    return (
      <div className="space-y-3">
        {/* 作品头信息 */}
        <div className="flex items-start justify-between gap-2 rounded-xl border border-border/80 bg-card/75 px-3.5 py-2.5">
          <div className="min-w-0 flex-1 space-y-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <SourceTag source={resource.source} labelMap={sourceLabelMap} />
              <h4 className="font-serif text-base font-bold leading-5 text-foreground">{resource.title}</h4>
              {resource.year ? <span className="font-mono text-xs text-muted-foreground">({resource.year})</span> : null}
            </div>
            {resource.status_text ? (
              <p className="text-xs text-muted-foreground">{resource.status_text}</p>
            ) : null}
          </div>
        </div>

        {/* 影库补集提示 */}
        {ownedEpisodes && ownedSummary ? (
          <div className="rounded-lg border border-primary/25 bg-primary/8 px-3 py-1.5 text-xs text-foreground/90">
            <span className="font-semibold text-primary-ink">影库已收录</span>
            <span className="text-muted-foreground"> · </span>
            <span className="font-mono">{ownedSummary}</span>
          </div>
        ) : null}

        {/* 选季 + 清晰度过滤 + 测活工具条 */}
        <div className="space-y-2">
          {resource.seasons.length > 0 ? (
            <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
              {resource.seasons.map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => { setSeason(s); setPicked(new Set()); setExpanded(new Set()); setWantedByItem({}); }}
                  className={cn(
                    'press shrink-0 rounded-full border px-2.5 py-1 text-xs font-medium transition-colors',
                    season === s
                      ? 'border-primary bg-primary text-primary-foreground'
                      : 'border-border/80 bg-card text-muted-foreground hover:text-foreground',
                  )}
                >
                  {s === 0 ? '特别篇' : `第 ${s} 季`}
                </button>
              ))}
              {resource.seasons.length > 1 ? (
                <button
                  type="button"
                  onClick={() => setSeason(null)}
                  className={cn(
                    'press shrink-0 rounded-full border px-2.5 py-1 text-xs font-medium transition-colors',
                    season === null
                      ? 'border-primary bg-primary text-primary-foreground'
                      : 'border-border/80 bg-card text-muted-foreground hover:text-foreground',
                  )}
                >
                  全部季
                </button>
              ) : null}
            </div>
          ) : null}

          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1">
              <button
                type="button"
                onClick={() => setResFilter('')}
                className={cn(
                  'press rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors',
                  !resFilter
                    ? 'border-primary/60 bg-primary/12 text-primary-ink'
                    : 'border-border/75 bg-card text-muted-foreground hover:text-foreground',
                )}
              >
                全部画质
              </button>
              {resource.resolutions.map((r) => (
                <button
                  key={r}
                  type="button"
                  onClick={() => setResFilter(resFilter === r ? '' : r)}
                  className={cn(
                    'press rounded-md border px-2 py-0.5 font-mono text-[11px] font-medium transition-colors',
                    resFilter === r
                      ? 'border-primary/60 bg-primary/12 text-primary-ink'
                      : 'border-border/75 bg-card text-muted-foreground hover:text-foreground',
                  )}
                >
                  {r}
                </button>
              ))}
              {pureDvCount > 0 ? (
                <button
                  type="button"
                  title="单层杜比视界（DV）在非 DV 设备上易发绿或黑屏；点击切换是否隐藏纯 DV"
                  onClick={() => {
                    const nextHide = !hidePureDv;
                    setHidePureDv(nextHide);
                    if (nextHide) setAvoidPureDv(true);
                  }}
                  className={cn(
                    'press rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors',
                    hidePureDv
                      ? 'border-warn/60 bg-warn/15 text-warn-ink'
                      : avoidPureDv
                        ? 'border-primary/50 bg-primary/10 text-primary-ink'
                        : 'border-border/75 bg-card text-muted-foreground hover:text-foreground',
                  )}
                >
                  {hidePureDv ? `已隐藏纯 DV (${pureDvCount})` : `隐藏纯 DV (${pureDvCount})`}
                </button>
              ) : null}
            </div>

            <div className="flex items-center gap-1.5">
              {visibleMagnetIds.length > 0 ? (
                <Button
                  type="button"
                  size="sm"
                  variant={probing ? 'destructive' : 'secondary'}
                  className="h-7 px-2.5 text-[11.5px]"
                  onClick={() => void handleProbeLiveness()}
                >
                  {probing ? <LoaderCircle className="size-3 animate-spin" /> : <Activity className="size-3" />}
                  {probing && probeProgress
                    ? `测活 ${probeProgress.done}/${probeProgress.total}（点此停）`
                    : unprobedMagnetIds.length > 0 && Object.keys(probeMap).length > 0
                      ? `测剩余 ${unprobedMagnetIds.length} 条`
                      : '磁力测活'}
                </Button>
              ) : null}
              {missingVisibleIds.length > 0 && (ownedVisibleCount > 0 || missingVisibleIds.length < visibleItems.length) ? (
                <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-[11.5px]" onClick={pickMissingVisible}>
                  {ownedVisibleCount > 0 ? `仅选缺集 (${missingVisibleIds.length})` : `每集选最优 (${missingVisibleIds.length})`}
                </Button>
              ) : null}
              <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-[11.5px]" onClick={togglePickAllVisible}>
                {allVisiblePicked ? '取消全选' : `全选 (${visibleItems.length})`}
              </Button>
            </div>
          </div>
        </div>

        {/* 资源条目列表 */}
        {visibleItems.length === 0 ? (
          <div className="rounded-xl border border-border/80 bg-card/60 px-4 py-8 text-center text-xs text-muted-foreground">
            当前筛选条件下没有可用条目。
          </div>
        ) : (
          <div className="space-y-1.5">
            {visibleItems.map((item) => {
              const checked = picked.has(item.item_id);
              const cov = episodeCoverage(item);
              const owned = cov.allOwned;
              const hdrKind = detectHdrKind(item.name);
              const probe = probeMap[item.item_id];
              const isMulti = cov.eps.length > 1;
              const isExpanded = isMulti && expanded.has(item.item_id);
              const wanted = isMulti ? effectiveWanted(item) : [];
              const ownedSet = new Set(cov.ownedEps);
              return (
                <div
                  key={item.item_id}
                  className={cn(
                    'rounded-xl border transition-colors',
                    checked
                      ? 'border-primary/65 bg-primary/8'
                      : owned
                        ? 'border-border/50 bg-muted/35 opacity-70 hover:opacity-100'
                        : 'border-border/80 bg-card hover:border-primary/40',
                  )}
                >
                  <div className="flex items-start gap-1 px-3 py-2.5">
                    <button
                      type="button"
                      onClick={() => togglePick(item)}
                      className="press flex min-w-0 flex-1 items-start gap-2.5 text-left"
                    >
                      <span className={cn('mt-0.5 shrink-0', checked ? 'text-primary-ink' : 'text-muted-foreground')}>
                        {checked ? <CheckSquare className="size-4" /> : <Square className="size-4" />}
                      </span>
                      <span className="min-w-0 flex-1 space-y-1">
                        <span className="block break-all text-xs font-medium leading-5 text-foreground">{item.name}</span>
                        <span className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                          {item.resolution ? (
                            <span className="rounded bg-secondary px-1.5 py-0.5 font-mono font-medium text-foreground">
                              {item.resolution}
                            </span>
                          ) : null}
                          {hdrKind === 'pure_dv' ? (
                            <span className="rounded bg-warn/15 px-1.5 py-0.5 font-medium text-warn-ink">
                              纯 DV · 易发绿/黑屏
                            </span>
                          ) : hdrKind === 'hdr_dv' ? (
                            <span className="rounded bg-secondary/80 px-1.5 py-0.5 font-mono text-foreground/85">HDR+DV</span>
                          ) : hdrKind === 'hdr' ? (
                            <span className="rounded bg-secondary/80 px-1.5 py-0.5 font-mono text-foreground/85">HDR</span>
                          ) : null}
                          {item.size ? <span className="tabular-nums">{item.size}</span> : null}
                          {item.has_magnet ? <span className="rounded bg-secondary/80 px-1.5 py-0.5">磁力</span> : null}
                          {item.has_ed2k ? <span className="rounded bg-secondary/80 px-1.5 py-0.5">电驴</span> : null}
                          {owned ? (
                            <span className="rounded bg-ok/15 px-1.5 py-0.5 font-medium text-ok-ink">影库已有</span>
                          ) : cov.partial ? (
                            <span className="rounded bg-primary/15 px-1.5 py-0.5 font-medium text-primary-ink">
                              含缺集 {compactEpisodes(cov.missingEps, 4)} · 只转存勾选集，跳过已有 {cov.ownedEps.length} 集
                            </span>
                          ) : null}
                          {probe ? (
                            <span
                              className={cn(
                                'rounded px-1.5 py-0.5 font-mono font-medium',
                                probe.seeders >= 10
                                  ? 'bg-ok/15 text-ok-ink'
                                  : probe.seeders > 0
                                    ? 'bg-warn/15 text-warn-ink'
                                    : 'bg-muted text-muted-foreground',
                              )}
                            >
                              做种 {probe.seeders}
                            </span>
                          ) : null}
                        </span>
                      </span>
                    </button>
                    {isMulti ? (
                      <button
                        type="button"
                        onClick={() => toggleExpanded(item.item_id)}
                        aria-expanded={isExpanded}
                        title="展开选集：缺集默认勾，已入库集灰显、勾选为洗版"
                        className={cn(
                          'press mt-0.5 inline-flex shrink-0 items-center gap-0.5 rounded-md border px-1.5 py-1 font-mono text-[11px] font-medium transition-colors',
                          isExpanded
                            ? 'border-primary/60 bg-primary/12 text-primary-ink'
                            : 'border-border/75 bg-card text-muted-foreground hover:text-foreground',
                        )}
                      >
                        选集 {wanted.length}/{cov.eps.length}
                        <ChevronDown className={cn('size-3 transition-transform', isExpanded && 'rotate-180')} />
                      </button>
                    ) : null}
                  </div>
                  {isExpanded ? (
                    <div className="space-y-1.5 px-3 pb-2.5 pl-9">
                      <div className="flex max-h-36 flex-wrap gap-1.5 overflow-y-auto">
                        {cov.eps.map((ep) => {
                          const epOwned = ownedSet.has(ep);
                          const epChecked = wanted.includes(ep);
                          return (
                            <button
                              key={ep}
                              type="button"
                              onClick={() => toggleEpisodeChip(item, ep)}
                              aria-pressed={epChecked}
                              title={epOwned
                                ? (epChecked ? '已入库 · 已勾选洗版覆盖' : '已入库 · 点击勾选洗版')
                                : (epChecked ? '缺集 · 已勾选' : '缺集 · 点击勾选')}
                              className={cn(
                                'press rounded-md px-2 py-1 font-mono text-[11px] font-medium transition-colors',
                                epChecked && epOwned
                                  ? 'border border-warn/60 bg-warn/15 text-warn-ink'
                                  : epChecked
                                    ? 'bg-primary text-primary-foreground shadow-sm'
                                    : epOwned
                                      ? 'border border-border/60 bg-muted/50 text-faint hover:text-muted-foreground'
                                      : 'border border-border/80 bg-card text-muted-foreground hover:text-foreground',
                              )}
                            >
                              E{String(ep).padStart(2, '0')}
                              {epOwned ? <span className="ml-1 text-[10px]">已有</span> : null}
                            </button>
                          );
                        })}
                      </div>
                      <p className="text-[11px] leading-4 text-muted-foreground">
                        {cov.ownedEps.length > 0
                          ? '缺集默认勾选；灰色为已入库，勾选将洗版覆盖。提交后只转存勾选集。'
                          : '提交后只转存勾选集；全选则整包转存。'}
                      </p>
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {/* 搜索表单 */}
      <form
        className="flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          runSearch(query, source);
        }}
      >
        <Input
          value={query}
          onChange={(e) => {
            const val = e.target.value;
            if (DIRECT_LINK_RE.test(val)) {
              onSwitchToPaste(val);
              return;
            }
            setQuery(val);
          }}
          placeholder="输片名搜片，或直接粘贴 115 / 电驴 / 磁力链接"
          autoFocus={open && active}
        />
        <Button type="submit" disabled={searching || !query.trim()} className="shrink-0">
          {searching ? <LoaderCircle className="size-4 animate-spin" /> : <Search className="size-4" />}
          搜片
        </Button>
      </form>

      {/* 原名/中文名快捷切换 */}
      {originalTitle.trim() && originalTitle.trim().toLowerCase() !== initialQuery.trim().toLowerCase() ? (
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {query.trim().toLowerCase() !== originalTitle.trim().toLowerCase() ? (
            <button
              type="button"
              disabled={searching}
              onClick={() => {
                const alt = originalTitle.trim();
                setQuery(alt);
                runSearch(alt, source);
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
                runSearch(zh, source);
              }}
              className="press inline-flex max-w-full items-center gap-1 rounded-full border border-border bg-secondary/70 px-2.5 py-1 text-[11.5px] font-medium text-foreground hover:bg-secondary disabled:opacity-50"
            >
              <Search className="size-3 shrink-0" />
              <span className="truncate">搜回中文名：{initialQuery.trim()}</span>
            </button>
          ) : null}
        </div>
      ) : null}

      {/* 来源筛选条 */}
      <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
        <button
          type="button"
          onClick={() => {
            setSource('all');
            if (query.trim()) runSearch(query, 'all');
          }}
          className={cn(
            'press shrink-0 rounded-full border px-2.5 py-1 text-xs font-medium transition-colors',
            source === 'all'
              ? 'border-primary bg-primary text-primary-foreground'
              : 'border-border/80 bg-card text-muted-foreground hover:text-foreground',
          )}
        >
          全部站点
        </button>
        {availableSources.map((opt) => (
          <button
            key={opt.id}
            type="button"
            onClick={() => {
              setSource(opt.id);
              if (query.trim()) runSearch(query, opt.id);
            }}
            className={cn(
              'press inline-flex shrink-0 items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-medium transition-colors',
              source === opt.id
                ? 'border-primary bg-primary text-primary-foreground'
                : 'border-border/80 bg-card text-muted-foreground hover:text-foreground',
            )}
          >
            {opt.label}
            {pendingSources.includes(opt.id) ? <LoaderCircle className="size-3 animate-spin" /> : null}
          </button>
        ))}
      </div>

      {/* 部分站点告警提示 */}
      {noteEntries.length > 0 ? (
        <div className="space-y-1 rounded-lg border border-warn/35 bg-warn/8 px-3 py-2 text-[11.5px] text-warn-ink">
          {noteEntries.map(([srcKey, st]) => (
            <div key={srcKey} className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5">
                <AlertTriangle className="size-3.5 shrink-0" />
                {resolveSourceLabel(srcKey, sourceLabelMap)}：{st.note}
              </span>
              {st.note.includes('Cookie') ? (
                <button
                  type="button"
                  onClick={() => { onClose(); navigate(`/settings?section=ext:${srcKey}`); }}
                  className="shrink-0 underline underline-offset-2"
                >
                  去配置
                </button>
              ) : null}
            </div>
          ))}
        </div>
      ) : null}

      {/* 加载资源详情提示 */}
      {loadingRes ? (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-border/80 bg-card/70 py-10 text-xs text-muted-foreground">
          <LoaderCircle className="size-4 animate-spin text-primary-ink" />
          正在并发拉取作品版本与集数清单…
        </div>
      ) : results === null ? (
        <div className="rounded-xl border border-dashed border-border/80 bg-muted/20 px-4 py-8 text-center text-xs leading-6 text-muted-foreground">
          <p className="font-medium text-foreground/85">输入片名跨站聚合搜片，选好版本后直存 115</p>
          <p>也可以直接在输入框粘贴 115 分享 / 电驴 / 磁力链接，系统会自动切换到链接识别</p>
        </div>
      ) : results.length === 0 ? (
        searching ? (
          <div className="flex items-center justify-center gap-2 rounded-xl border border-border/80 bg-card/60 py-10 text-xs text-muted-foreground">
            <LoaderCircle className="size-4 animate-spin text-primary-ink" />
            正在检索 {pendingSources.map((s) => resolveSourceLabel(s, sourceLabelMap)).join('、')}…
          </div>
        ) : (
          <div className="rounded-xl border border-border/80 bg-card/60 px-4 py-8 text-center text-xs text-muted-foreground">
            未找到匹配结果，可尝试缩短片名或改搜英文原名。
          </div>
        )
      ) : (
        <div className="space-y-2">
          {results.map((item) => (
            <button
              key={`${item.source}-${item.id}`}
              type="button"
              onClick={() => void openResource(item.source, item.id)}
              className="press flex w-full items-center gap-3 rounded-xl border border-border/80 bg-card p-2.5 text-left transition-colors hover:border-primary/55 hover:bg-primary/5"
            >
              <div className="grid size-11 shrink-0 place-items-center overflow-hidden rounded-lg bg-secondary/75 text-muted-foreground">
                {item.poster ? (
                  <img src={item.poster} alt={item.title} loading="lazy" className="size-full object-cover" />
                ) : item.media_type === 'movie' ? (
                  <Film className="size-4" />
                ) : (
                  <Tv className="size-4" />
                )}
              </div>
              <div className="min-w-0 flex-1 space-y-0.5">
                <div className="flex items-center gap-1.5">
                  <SourceTag source={item.source} labelMap={sourceLabelMap} />
                  <p className="truncate text-[13.5px] font-semibold text-foreground">{item.title}</p>
                  {item.year ? <span className="shrink-0 font-mono text-xs text-muted-foreground">({item.year})</span> : null}
                </div>
                {item.original_title && item.original_title !== item.title ? (
                  <p className="truncate text-[11.5px] text-muted-foreground">{item.original_title}</p>
                ) : null}
                {item.subtitle ? (
                  <p className="truncate text-[11px] text-faint">{item.subtitle}</p>
                ) : null}
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
