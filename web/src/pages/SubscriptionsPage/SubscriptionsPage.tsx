import {
  Ban, BellPlus, BellRing, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, CircleAlert, Download, Eye, Flag, Lightbulb, Loader2, RefreshCw, Search, ShieldAlert, Sparkles, Trash2, Undo2, X,
} from 'lucide-react';
import { useId, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import { libraryApi } from '@/api/library';
import { subscriptionApi, type IIgnoredWork, type IResolveResp, type IShowCandidate, type ISubscription } from '@/api/subscriptions';
import { ActionMenu, type ActionMenuItem } from '@/components/app/ActionMenu';
import { SideBackdrop } from '@/components/app/Backdrop';
import { EpisodeProgress } from '@/components/app/EpisodeProgress';
import { ErrorState } from '@/components/app/ErrorState';
import { MediaCover } from '@/components/app/MediaCover';
import { MediaHubTabs } from '@/components/app/MediaHubTabs';
import { Page } from '@/components/app/Page';
import { Segmented } from '@/components/app/Segmented';
import { Select } from '@/components/app/Select';
import { ToneBadge } from '@/components/app/StatusBadge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { useAsync } from '@/hooks/useAsync';
import { refreshDashboard, useDashboard } from '@/hooks/useDashboard';
import { toneWash, usePosterTone } from '@/hooks/usePosterTone';
import { confirmDialog } from '@/lib/confirm';
import { compactEpisodes } from '@/lib/format';
import { MEDIA_TYPE_LABELS } from '@/lib/status';
import { announceSubscription } from '@/lib/subscriptions';
import type { ILandingAlert } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';
import { BackfillDialog } from './BackfillDialog';

/** 后端分类「电视剧」与全站「剧集」术语统一。 */
const categoryLabel = (c: string) => (c === '电视剧' ? '剧集' : c);

/** TMDB 查找候选行：融入添加栏下方细线列表，避免面板套卡片的双重边框。 */
function CandidateRow({ candidate, wanted, onSubscribe, busy }: {
  candidate: IShowCandidate; wanted: number | null; busy: boolean;
  onSubscribe: (season: number, total: number | null) => void;
}) {
  const seasons = candidate.seasons;
  const initial = seasons.some((s) => s.season === wanted) ? wanted : seasons.at(-1)?.season ?? wanted ?? 1;
  const [season, setSeason] = useState(String(initial));
  const picked = seasons.find((s) => String(s.season) === season);

  return (
    <div className="flex flex-col gap-3 py-3.5 first:pt-2 last:pb-0 sm:flex-row sm:items-center">
      <div className="flex min-w-0 flex-1 gap-3.5">
        <MediaCover title={candidate.title} posterPath={candidate.poster_path} backdropPath={candidate.backdrop_path} mediaType="tv" quality="w185" className="w-12 shrink-0 rounded-sm shadow-sm" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="truncate font-serif text-[15px] font-bold text-foreground">{candidate.title}</span>
            {candidate.year ? <span className="font-mono text-xs text-faint">{candidate.year}</span> : null}
            <span className="font-mono text-[11px] text-faint">TMDB #{candidate.tmdbid}</span>
          </div>
          {candidate.original_title && candidate.original_title !== candidate.title ? (
            <p className="truncate text-xs text-faint">{candidate.original_title}</p>
          ) : null}
          {candidate.overview ? (
            <p className="mt-1 line-clamp-2 text-xs leading-5 text-muted-foreground">{candidate.overview}</p>
          ) : null}
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-2 sm:pl-2">
        {seasons.length ? (
          <Select
            value={season}
            onValueChange={setSeason}
            aria-label="选择季"
            className="flex-1 font-mono text-xs sm:w-36 sm:flex-none"
            options={seasons.map((s) => ({ value: String(s.season), label: `第 ${s.season} 季${s.episodes ? ` · ${s.episodes} 集` : ''}` }))}
          />
        ) : null}
        <Button size="sm" disabled={busy} onClick={() => onSubscribe(Number(season), picked?.episodes ?? null)}>
          <BellPlus />订阅
        </Button>
      </div>
    </div>
  );
}

function formatWatchedDetail(item: ISubscription): string | null {
  const w = item.watched;
  if (!w) return null;
  const epText = w.episode ? `第 ${w.episode} 集` : '最后一集';
  if (w.source === 'manual') return `已看完 · 手动标注 · ${w.date} · 方便清理`;
  const sourceLabel = w.source === 'emby' ? 'Emby' : 'Jellyfin';
  if (w.reason === 'remaining' && typeof w.remaining_sec === 'number') {
    const mins = Math.max(1, Math.round(w.remaining_sec / 60));
    return `已看完 · ${epText}剩片尾约 ${mins} 分钟 · ${w.date}（${sourceLabel}）· 方便清理`;
  }
  if (typeof w.percent === 'number' && w.percent < 100) {
    return `已看完 · ${epText}播至 ${Math.round(w.percent)}% · ${w.date}（${sourceLabel}）· 方便清理`;
  }
  return `已看完 · ${epText}已播完 · ${w.date}（${sourceLabel}）· 方便清理`;
}

/** 单部追剧胶片目录行：左侧 3px 状态条 + 52px 海报 + 衬线片名与 35mm 季集收录连续轨。 */
function SubscriptionRow({
  item,
  busy,
  landingMissing,
  onRemove,
  onReopen,
  onToggleWatched,
  onCleanCloud,
  onBackfill,
  onToggleAutoBackfill,
}: {
  item: ISubscription;
  busy: boolean;
  landingMissing?: ILandingAlert | null;
  onRemove: () => void;
  onReopen: () => void;
  onToggleWatched?: () => void;
  onCleanCloud?: () => void;
  onBackfill?: () => void;
  onToggleAutoBackfill?: () => void;
}) {
  const finished = item.finished;
  const watched = item.watched;
  const tone = usePosterTone(item.poster_path);
  const total = item.total ?? item.aired;
  const hasMissing = !finished && item.missing.length > 0;
  const railColor = finished
    ? (watched ? 'before:bg-primary' : 'before:bg-muted-foreground/30')
    : (hasMissing || Boolean(landingMissing))
      ? 'before:bg-destructive'
      : 'before:bg-success';
  const watchedLine = formatWatchedDetail(item);

  return (
    <div
      className={cn(
        'relative isolate flex items-start gap-3.5 overflow-hidden px-4 py-4 transition-colors before:absolute before:bottom-3 before:left-0 before:top-3 before:w-[3px] before:rounded-r-sm sm:gap-4 sm:px-5',
        railColor,
        finished ? 'bg-card/60' : 'hover:bg-accent/35',
      )}
      style={toneWash(tone, 0.1)}
    >
      <SideBackdrop path={item.backdrop_path} className="-z-10" />
      <MediaCover
        title={item.title}
        posterPath={item.poster_path} backdropPath={item.backdrop_path}
        mediaType={item.media_type === 'movie' ? 'movie' : 'tv'}
        quality="w185"
        className={cn('w-12 shrink-0 rounded-sm shadow-card sm:w-[52px]', finished && !watched && 'opacity-60 grayscale')}
      />
      <div className="min-w-0 flex-1">
        <div className="flex items-start justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
            <h3 className="truncate font-serif text-[16px] font-bold leading-snug text-foreground">
              {item.title}
            </h3>
            {item.media_type === 'movie' ? null : (
              <span className="shrink-0 font-mono text-xs font-semibold text-primary-ink">
                S{String(item.season).padStart(2, '0')}
              </span>
            )}
            <span className="rounded-sm bg-muted px-1.5 py-px font-mono text-[11px] leading-5 text-muted-foreground">
              {item.media_type === 'movie' ? '电影续集' : categoryLabel(item.category)}
            </span>
            {finished ? (
              <ToneBadge tone="neutral" dot={false}><Flag className="size-3" />{item.media_type === 'movie' ? '已入库' : '已完结'}</ToneBadge>
            ) : item.auto ? (
              <ToneBadge tone="success">{item.media_type === 'movie' ? '出源自动入库' : '新集自动转存'}</ToneBadge>
            ) : (
              <ToneBadge tone="neutral">只提醒缺集</ToneBadge>
            )}
            {watched ? (
              <span className="inline-flex items-center gap-1 rounded-sm bg-primary/18 px-1.5 py-0.5 text-[11px] font-semibold leading-4 text-primary-ink">
                <CheckCircle2 className="size-3" />已看完
              </span>
            ) : null}
            {landingMissing ? (
              <span className="inline-flex items-center gap-1 rounded-sm bg-destructive/15 px-1.5 py-0.5 text-[11px] font-semibold leading-4 text-destructive-ink">
                <ShieldAlert className="size-3" />
                Jellyfin 未见
                {landingMissing.missing_episodes.length ? ` ${compactEpisodes(landingMissing.missing_episodes)}` : ''}
              </span>
            ) : null}
            {!item.tmdbid ? <ToneBadge tone="warning" className="max-sm:hidden">按片名匹配</ToneBadge> : null}
          </div>

          <div className="-mr-1 -mt-0.5 flex shrink-0 items-center gap-1">
            {!finished && onBackfill && item.media_type !== 'movie' ? (
              <Button
                variant={hasMissing ? 'default' : 'outline'}
                size="sm"
                disabled={busy}
                onClick={onBackfill}
                title="核对 TMDB 已播缺集并多源一键补齐"
                className="h-8 px-2.5 text-xs"
              >
                <Download className="size-3.5" />
                <span>{hasMissing ? `补齐 (${item.missing.length})` : '补齐'}</span>
              </Button>
            ) : null}
            {finished && item.media_type !== 'movie' && watched && onCleanCloud ? (
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={onCleanCloud}
                className="h-8 border-destructive/35 px-2.5 text-xs text-destructive-ink not-disabled:hover:bg-destructive/12 not-disabled:hover:text-destructive-ink"
                title="将该季在 NestFlix 中入库的 115 文件移入回收站并清除去重记录"
              >
                <Trash2 className="size-3.5" />
                <span>清理文件</span>
              </Button>
            ) : null}
            {finished && item.media_type !== 'movie' && !watched && onToggleWatched ? (
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={onToggleWatched}
                className="h-8 px-2.5 text-xs"
                title="标为已看完，方便后续集中清理"
              >
                <Eye className="size-3.5" />
                <span>标为已看</span>
              </Button>
            ) : null}
            <ActionMenu
              disabled={busy}
              label={`更多操作《${item.title}》`}
              items={[
                ...(!finished && onToggleAutoBackfill && item.media_type !== 'movie'
                  ? [{
                      key: 'auto_backfill',
                      label: item.auto_backfill ? '关闭自动补缺' : '开启自动补缺',
                      hint: item.auto_backfill ? '已开启每日漏集自动补' : '默认关闭，不自动扫老集',
                      icon: <Sparkles />,
                      onSelect: onToggleAutoBackfill,
                    } satisfies ActionMenuItem]
                  : []),
                ...(finished && watched && onToggleWatched && item.media_type !== 'movie'
                  ? [{
                      key: 'unwatch',
                      label: '取消已看',
                      icon: <Eye />,
                      onSelect: onToggleWatched,
                    } satisfies ActionMenuItem]
                  : []),
                ...(finished && !watched && onCleanCloud && item.media_type !== 'movie'
                  ? [{
                      key: 'clean_cloud',
                      label: '清理文件',
                      hint: '移入 115 回收站并清去重记录',
                      icon: <Trash2 />,
                      destructive: true,
                      onSelect: onCleanCloud,
                    } satisfies ActionMenuItem]
                  : []),
                ...(finished
                  ? [{
                      key: 'reopen',
                      label: '恢复追剧',
                      icon: <Undo2 />,
                      onSelect: onReopen,
                    } satisfies ActionMenuItem]
                  : []),
                {
                  key: 'remove',
                  label: finished ? '移除记录' : '取消追剧',
                  icon: <X />,
                  destructive: true,
                  dividerBefore: true,
                  onSelect: onRemove,
                },
              ]}
            />
          </div>
        </div>

        {finished ? (
          <div className="mt-1.5 space-y-1 font-mono text-xs">
            <p className="text-muted-foreground">
              {item.media_type === 'movie'
                ? `电影已入库 · ${finished.date} 自动结束追更`
                : `${finished.episodes} 集全部入库 · ${finished.date} 自动结束订阅`}
            </p>
            {watchedLine ? (
              <p className="font-sans text-xs font-medium text-primary-ink">
                {watchedLine}
              </p>
            ) : null}
          </div>
        ) : item.media_type === 'movie' ? (
          <p className="mt-1.5 text-xs text-muted-foreground">
            正在自动盯守新资源，TG 频道与网页资源站匹配到这部电影后将自动转存至 115。
          </p>
        ) : (
          <>
            <EpisodeProgress
              have={item.have}
              missing={item.missing}
              total={item.total}
              aired={item.aired}
              className="mt-2.5 max-w-xl"
            />
            <div className="mt-2 flex flex-wrap items-center gap-x-2.5 gap-y-1 font-mono text-xs text-muted-foreground tabular-nums">
              <span>
                <b className="font-semibold text-foreground">{String(item.have.length).padStart(2, '0')}</b>
                {total ? ` / ${String(total).padStart(2, '0')}` : ''} 集已入库
              </span>
              {item.missing.length ? (
                <>
                  <span className="text-faint">/</span>
                  <span className="font-semibold text-destructive-ink">缺 {compactEpisodes(item.missing)}</span>
                </>
              ) : null}
              {item.aired ? (
                <>
                  <span className="text-faint">/</span>
                  <span className="text-faint">TMDB 已播 {item.aired} 集</span>
                </>
              ) : null}
              {item.auto_backfill ? (
                <>
                  <span className="text-faint">/</span>
                  <span className="font-sans text-[11px] font-medium text-primary-ink">自动补缺已开</span>
                </>
              ) : null}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

/** 已完结归档折叠区：默认收起，避免历史完结剧目拉长主列表；支持显示已看完计数与筛选工具栏。 */
export function FinishedArchiveSection({ count, watchedCount = 0, defaultOpen = false, toolbar, children }: {
  count: number;
  watchedCount?: number;
  defaultOpen?: boolean;
  toolbar?: ReactNode;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const contentId = useId();

  return (
    <section className="overflow-hidden rounded-lg bg-card/85 shadow-card">
      <h2>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={contentId}
          onClick={() => setOpen((v) => !v)}
          className="group flex min-h-11 w-full cursor-pointer items-center justify-between gap-3 px-4 py-3 text-left transition-colors hover:bg-accent/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/50 sm:px-5"
        >
          <span className="flex min-w-0 flex-wrap items-center gap-2">
            <Flag className="size-3.5 shrink-0 text-muted-foreground transition-colors group-hover:text-foreground" />
            <span className="text-[13px] font-semibold text-muted-foreground transition-colors group-hover:text-foreground">已完结归档</span>
            <span className="font-mono text-[11.5px] font-normal text-faint tabular-nums">{count} 部</span>
            {watchedCount > 0 ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-primary/16 px-2 py-0.5 text-[11px] font-semibold text-primary-ink">
                <CheckCircle2 className="size-3" />已看完 {watchedCount} 部
              </span>
            ) : null}
          </span>
          <span className="flex shrink-0 items-center gap-2.5 text-xs font-normal text-faint">
            <span className="hidden font-mono text-[11.5px] sm:inline">播完且全部入库后自动结束</span>
            <ChevronDown
              className={cn(
                'size-4 shrink-0 text-muted-foreground transition-transform duration-200 group-hover:text-foreground',
                open && 'rotate-180',
              )}
            />
          </span>
        </button>
      </h2>
      {open ? (
        <div id={contentId} className="border-t border-border/75">
          {toolbar ? (
            <div className="border-b border-border/70 bg-secondary/30 px-4 py-2.5 sm:px-5">
              {toolbar}
            </div>
          ) : null}
          <div className="divide-y divide-border/70">
            {children}
          </div>
        </div>
      ) : null}
    </section>
  );
}

const IGNORED_PAGE = 12;

export default function SubscriptionsPage() {
  const subs = useAsync(() => subscriptionApi.list(), [], '读取订阅失败');
  const ignoredWorks = useAsync(() => subscriptionApi.ignoredWorks(), [], '读取不再接收的作品失败');
  const data = subs.data;
  const ignored = ignoredWorks.data?.items;
  const [sectionTab, setSectionTab] = useState<'active' | 'finished' | 'ignored'>('active');
  const [query, setQuery] = useState('');
  const [ignoredQuery, setIgnoredQuery] = useState('');
  const [resolved, setResolved] = useState<IResolveResp | null>(null);
  const [searching, setSearching] = useState(false);
  // 按动作对象加锁：只禁用正在操作的那一行，不锁整页所有订阅/建议。
  const [busyKeys, setBusyKeys] = useState<Set<string>>(new Set());
  const [category, setCategory] = useState('');
  const [watchedFilter, setWatchedFilter] = useState<'all' | 'watched' | 'unwatched'>('all');
  const [syncingWatched, setSyncingWatched] = useState(false);
  const [backfillTarget, setBackfillTarget] = useState<ISubscription | null>(null);
  const [page, setPage] = useState(0);
  const { dashboard } = useDashboard();
  const landingAlerts = dashboard?.landing_alerts ?? [];

  const normalizedIgnoredQuery = ignoredQuery.trim().toLowerCase();
  const filteredIgnored = (ignored ?? []).filter((item) => {
    if (!normalizedIgnoredQuery) return true;
    const titleHit = item.title.toLowerCase().includes(normalizedIgnoredQuery);
    const idHit = item.tmdbid != null && String(item.tmdbid).includes(normalizedIgnoredQuery);
    return titleHit || idHit;
  });
  const ignoredPages = Math.max(1, Math.ceil(filteredIgnored.length / IGNORED_PAGE));
  const ignoredPage = Math.min(page, ignoredPages - 1);

  const subKey = (x: { title: string; season: number; tmdbid?: number | null }) =>
    `sub:${x.tmdbid ?? x.title}:${x.season}`;
  const ignoredKey = (x: { title: string; tmdbid?: number | null; kind?: string | null }) =>
    `ign:${x.kind ?? ''}:${x.tmdbid ?? x.title}`;
  const candidateKey = (c: { tmdbid?: number | null; title: string }) => `cand:${c.tmdbid ?? c.title}`;
  const isBusy = (key: string) => busyKeys.has(key);

  const load = () => { subs.reload(); ignoredWorks.reload(); };
  const run = async (key: string, fn: () => Promise<unknown>, done: string, failed: string) => {
    setBusyKeys((prev) => new Set(prev).add(key));
    try {
      await fn();
      toast.success(done);
      load();
    } catch (e) {
      toast.error(errorMessage(e, failed));
    } finally {
      setBusyKeys((prev) => { const next = new Set(prev); next.delete(key); return next; });
    }
  };

  const search = async () => {
    if (!query.trim()) return;
    setSearching(true);
    try {
      setResolved(await subscriptionApi.resolve(query.trim()));
    } catch (e) {
      toast.error(errorMessage(e, '查找失败'));
    } finally {
      setSearching(false);
    }
  };

  const subscribe = async (item: { title: string; season: number; tmdbid?: number | null; total?: number | null }, key: string) => {
    setBusyKeys((prev) => new Set(prev).add(key));
    try {
      const r = await subscriptionApi.add(item);
      announceSubscription(r.subscription, r.pending);
      if (r.unignored) {
        toast.info(`已自动将《${r.unignored_title || item.title}》移出「不再接收」名单`);
      }
      setResolved(null);
      setQuery('');
      load();
    } catch (e) {
      toast.error(errorMessage(e, '订阅失败'));
    } finally {
      setBusyKeys((prev) => { const next = new Set(prev); next.delete(key); return next; });
    }
  };

  const dismiss = (item: { title: string; season: number; tmdbid: number | null }) => run(
    subKey(item),
    () => subscriptionApi.dismissSuggestion(item), `不再建议订阅《${item.title}》第 ${item.season} 季`, '操作失败',
  );
  const remove = (item: ISubscription) => run(
    subKey(item),
    () => subscriptionApi.remove({ id: item.id, title: item.title, season: item.season, tmdbid: item.tmdbid, media_type: item.media_type }),
    item.media_type === 'movie' ? `已取消追更《${item.title}》` : `已取消订阅《${item.title}》第 ${item.season} 季`,
    '取消追更失败',
  );
  const reopen = (item: ISubscription) => run(
    subKey(item),
    () => subscriptionApi.reopen({ id: item.id, title: item.title, season: item.season, tmdbid: item.tmdbid, media_type: item.media_type }),
    item.media_type === 'movie' ? `已继续追更《${item.title}》` : `已继续订阅《${item.title}》第 ${item.season} 季`,
    '操作失败',
  );
  const toggleWatched = (item: ISubscription) => {
    const next = !item.watched;
    return run(
      subKey(item),
      () => subscriptionApi.markWatched({ id: item.id, title: item.title, season: item.season, tmdbid: item.tmdbid }, next),
      next ? `已将《${item.title}》标为「已看完」` : `已取消《${item.title}》的「已看完」标注`,
      '操作失败',
    );
  };
  const cleanCloud = async (item: ISubscription) => {
    const ok = await confirmDialog({
      title: `清理《${item.title}》第 ${item.season} 季的 115 文件？`,
      description: '将把该季在 NestFlix 中入库的精确网盘文件移入 115 回收站（可从 115 回收站恢复），并清除本地影库与去重记录。',
      confirmText: '移入 115 回收站',
      destructive: true,
    });
    if (!ok) return;
    const key = subKey(item);
    setBusyKeys((prev) => new Set(prev).add(key));
    try {
      const res = await libraryApi.deleteWork({
        title: item.title,
        tmdbid: item.tmdbid,
        media_type: 'tv',
        tmdb_kind: 'tv',
        season: item.season,
        delete_cloud_files: true,
      });
      const dirPart = res.pruned_dirs ? `、${res.pruned_dirs} 个空目录` : '';
      toast.success(`已清理《${item.title}》第 ${item.season} 季，${res.trashed_files} 个文件${dirPart}已移入 115 回收站`);
      void refreshDashboard();
      load();
    } catch (e) {
      toast.error(errorMessage(e, '清理网盘文件失败'));
    } finally {
      setBusyKeys((prev) => { const next = new Set(prev); next.delete(key); return next; });
    }
  };
  const syncWatched = async () => {
    setSyncingWatched(true);
    try {
      const res = await subscriptionApi.syncWatched();
      if (res.newly_watched.length > 0) {
        const names = res.newly_watched.map((x) => `《${x.title}》`).join('、');
        toast.success(`检测到已看完并自动结束订阅：${names}`);
      } else {
        toast.info(`已检测 ${res.checked} 部完结全集剧，暂无新看完记录`);
      }
      load();
    } catch (e) {
      toast.error(errorMessage(e, '检测观看记录失败'));
    } finally {
      setSyncingWatched(false);
    }
  };
  const restore = (item: IIgnoredWork) => run(
    ignoredKey(item), () => subscriptionApi.unignoreWork(item), `已恢复接收《${item.title}》`, '恢复失败',
  );
  const toggleAutoBackfill = (item: ISubscription) => {
    const next = !item.auto_backfill;
    return run(
      subKey(item),
      () => subscriptionApi.setAutoBackfill({ id: item.id, title: item.title, season: item.season, tmdbid: item.tmdbid }, next),
      next ? `已为《${item.title}》开启每日漏集自动补` : `已关闭《${item.title}》的每日漏集自动补`,
      '设置失败',
    );
  };

  const allItems = data?.items ?? [];
  const categories = [...new Set(allItems.map((i) => i.category))];
  const shown = allItems.filter((i) => !category || i.category === category);
  const active = shown.filter((i) => !i.finished);
  // 已完结中把「已看完」排在前面，方便集中清理
  const finished = shown
    .filter((i) => i.finished)
    .sort((a, b) => Number(Boolean(b.watched)) - Number(Boolean(a.watched)));
  const finishedWatchedCount = finished.filter((i) => i.watched).length;
  const visibleFinished = finished.filter((i) => {
    if (watchedFilter === 'watched') return Boolean(i.watched);
    if (watchedFilter === 'unwatched') return !i.watched;
    return true;
  });
  const totalActive = allItems.filter((i) => !i.finished).length;
  const totalMissing = allItems.reduce((sum, i) => sum + (i.finished ? 0 : i.missing.length), 0);
  const totalFinished = allItems.filter((i) => i.finished).length;
  const totalWatched = allItems.filter((i) => i.finished && i.watched).length;
  const totalIgnored = ignored?.length ?? 0;

  const findLandingAlert = (item: ISubscription): ILandingAlert | null => {
    if (!item.tmdbid) return null;
    return landingAlerts.find((a) => (
      a.tmdbid === item.tmdbid
      && (item.media_type === 'movie'
        ? a.media_type === 'movie'
        : a.media_type === 'tv' && (a.season == null || a.season === item.season))
    )) ?? null;
  };

  const renderRow = (item: ISubscription) => (
    <SubscriptionRow
      key={`${item.tmdbid ?? item.title}-${item.season}`}
      item={item}
      busy={isBusy(subKey(item))}
      landingMissing={findLandingAlert(item)}
      onRemove={() => void remove(item)}
      onReopen={() => void reopen(item)}
      onToggleWatched={() => void toggleWatched(item)}
      onCleanCloud={() => void cleanCloud(item)}
      onBackfill={() => setBackfillTarget(item)}
      onToggleAutoBackfill={() => void toggleAutoBackfill(item)}
    />
  );

  return (
    <Page
      title="影库"
      actions={data ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-xs text-muted-foreground tabular-nums">
          <span>在追 <b className="font-semibold text-foreground">{totalActive}</b> 部</span>
          {totalMissing > 0 ? (
            <>
              <span className="text-faint">/</span>
              <span className="text-destructive-ink">缺 <b className="font-semibold">{totalMissing}</b> 集</span>
            </>
          ) : null}
          {totalFinished > 0 ? (
            <>
              <span className="text-faint">/</span>
              <span>已完结 <b className="font-semibold text-foreground">{totalFinished}</b> 部</span>
            </>
          ) : null}
          {totalWatched > 0 ? (
            <>
              <span className="text-faint">/</span>
              <span className="text-primary-ink">已看完 <b className="font-semibold">{totalWatched}</b> 部</span>
            </>
          ) : null}
        </div>
      ) : null}
    >
      <MediaHubTabs />
      {subs.error && !data ? (
        <ErrorState title="订阅读取失败" error={subs.error} onRetry={subs.reload} retrying={subs.loading} className="mb-5" />
      ) : null}

      {data?.inactive.length ? (
        <div role="alert" className="mb-5 flex items-start gap-3 rounded-lg border-l-[3px] border-warning bg-warning/10 px-4 py-3 text-sm">
          <CircleAlert className="mt-0.5 size-4 shrink-0 text-warning-ink" />
          <p className="min-w-0 leading-6">
            「{data.inactive.join('」「')}」的放行方式是「规则判断」，订阅的新集仍会等你确认。
            可在 <Link to="/config?tab=sources" className="font-medium text-primary-ink hover:underline">设置 → 监听来源</Link> 改为「规则 + 订阅放行」。
          </p>
        </div>
      ) : null}

      {/* 顶部分段切换：追更中 / 已完结 / 不再接收 一键直达 */}
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <Segmented
          label="追剧视图"
          value={sectionTab}
          onChange={setSectionTab}
          options={[
            {
              value: 'active',
              label: (
                <>
                  <BellRing className="size-3.5" />
                  <span>追更中</span>
                  <span className="font-mono text-[11px] tabular-nums opacity-75">{totalActive}</span>
                </>
              ),
            },
            {
              value: 'finished',
              label: (
                <>
                  <Flag className="size-3.5" />
                  <span>已完结</span>
                  <span className="font-mono text-[11px] tabular-nums opacity-75">{totalFinished}</span>
                </>
              ),
            },
            {
              value: 'ignored',
              label: (
                <>
                  <Ban className="size-3.5" />
                  <span>不再接收</span>
                  <span className="font-mono text-[11px] tabular-nums opacity-75">{totalIgnored}</span>
                </>
              ),
            },
          ]}
        />
        {sectionTab !== 'ignored' && categories.length > 1 ? (
          <Segmented
            label="类型"
            size="sm"
            value={category}
            onChange={setCategory}
            options={['', ...categories].map((c) => ({
              value: c,
              label: (
                <>
                  {c ? categoryLabel(c) : '全部'}
                  <span className="font-mono text-[11px] tabular-nums text-faint">
                    {allItems.filter((i) => (sectionTab === 'finished' ? Boolean(i.finished) : !i.finished) && (!c || i.category === c)).length}
                  </span>
                </>
              ),
            }))}
          />
        ) : null}
      </div>

      {/* 视图 1：追更中 */}
      {sectionTab === 'active' ? (
        <>
          {/* 快速解析添加条 */}
          <section className="mb-6 rounded-lg bg-card px-4 py-4 shadow-card sm:px-5">
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="text-[13px] font-semibold text-foreground">添加订阅</span>
                <span className="hidden font-mono text-[11.5px] text-faint sm:inline">AI 解析片名与季数 · 自动匹配 TMDB</span>
              </div>
              {resolved ? (
                <button
                  type="button"
                  onClick={() => setResolved(null)}
                  className="inline-flex items-center gap-1 text-xs text-faint hover:text-foreground"
                >
                  <X className="size-3.5" />收起结果
                </button>
              ) : null}
            </div>
            <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void search(); }}>
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
                <Input
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="输入片名或一句话，如：我在追《人生切割术》第二季"
                  className="pl-9"
                  aria-label="在追的剧"
                />
              </div>
              <Button type="submit" disabled={searching || !query.trim()} className="px-4">
                {searching ? <Loader2 className="animate-spin" /> : <BellPlus />}
                <span>查找剧集</span>
              </Button>
            </form>

            {resolved ? (
              <div className="mt-3.5 border-t border-border/80 pt-2">
                {resolved.candidates.length ? (
                  <div className="divide-y divide-border/70">
                    {resolved.candidates.map((c) => (
                      <CandidateRow
                        key={c.tmdbid}
                        candidate={c}
                        wanted={resolved.query.season}
                        busy={isBusy(candidateKey(c))}
                        onSubscribe={(season, total) =>
                          void subscribe({ title: c.title, season, tmdbid: c.tmdbid, total }, candidateKey(c))}
                      />
                    ))}
                  </div>
                ) : (
                  <div className="flex flex-col gap-2.5 py-2.5 text-sm sm:flex-row sm:items-center sm:justify-between">
                    <p className="text-xs leading-5 text-muted-foreground">
                      {resolved.tmdb ? 'TMDB 未找到匹配剧集；仍可按规范片名订阅，识别片名一致时自动放行。' : '未配置 TMDB，无法检索候选；可先按片名订阅。'}
                    </p>
                    {resolved.query.title ? (
                      <Button
                        size="sm"
                        variant="outline"
                        className="shrink-0 self-start sm:self-auto"
                        disabled={isBusy('title-subscribe')}
                        onClick={() => void subscribe(
                          { title: resolved.query.title, season: resolved.query.season ?? 1 }, 'title-subscribe')}
                      >
                        <BellPlus />按片名订阅《{resolved.query.title}》S{String(resolved.query.season ?? 1).padStart(2, '0')}
                      </Button>
                    ) : null}
                  </div>
                )}
              </div>
            ) : null}
          </section>

          {/* 主工作区：在追目录 + 右侧订阅建议 */}
          <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_340px] lg:items-start">
            <div className="min-w-0 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="inline-flex items-center gap-2 text-sm font-semibold text-foreground">
                  <BellRing className="size-4 text-primary-ink" />
                  在追目录
                </h2>
                <div className="flex items-center gap-3 text-[11.5px] text-faint">
                  <span className="inline-flex items-center gap-1.5">
                    <i className="inline-block size-2 rounded-[1px] bg-success/80" />已入库
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <i className="inline-block size-2 rounded-[1px] bg-destructive/80" />缺集
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <i className="inline-block size-2 rounded-[1px] bg-muted-foreground/30" />未播
                  </span>
                </div>
              </div>

              {!data ? (
                subs.error ? (
                  <p className="text-sm text-muted-foreground">读取失败，请点击上方重试。</p>
                ) : (
                  <div className="space-y-3">
                    {[0, 1, 2].map((i) => <Skeleton key={i} className="h-24 rounded-lg" />)}
                  </div>
                )
              ) : active.length ? (
                <div className="divide-y divide-border/75 overflow-hidden rounded-lg bg-card shadow-card">
                  {active.map(renderRow)}
                </div>
              ) : allItems.length ? (
                <div className="rounded-lg bg-card px-5 py-8 text-center text-sm text-muted-foreground shadow-card">
                  这个类型目前没有在追的剧集。
                </div>
              ) : (
                <div className="rounded-lg bg-card px-5 py-10 text-center text-sm text-muted-foreground shadow-card">
                  还没有订阅。在审片或影库详情点「追这部剧」，或在上方输入剧名快速添加。
                </div>
              )}
            </div>

            {/* 订阅建议 */}
            <aside className="min-w-0">
              <section className="overflow-hidden rounded-lg bg-card shadow-card">
                <div className="flex items-center justify-between border-b border-border/80 px-4 py-3">
                  <h2 className="inline-flex items-center gap-2 text-[13px] font-semibold text-foreground">
                    <Lightbulb className="size-4 text-primary-ink" />订阅建议
                  </h2>
                  <span className="font-mono text-[11px] text-faint">满 3 集自动提示</span>
                </div>
                <div className="px-4 py-3">
                  {!data ? (
                    subs.error ? null : <Skeleton className="h-16" />
                  ) : data.suggestions.length ? (
                    <div className="divide-y divide-border/70">
                      {data.suggestions.map((s) => (
                        <div key={`${s.tmdbid ?? s.title}-${s.season}`} className="py-3 first:pt-0 last:pb-0">
                          <p className="text-[13px] leading-5 text-foreground/95">{s.text}</p>
                          <div className="mt-2.5 flex flex-wrap items-center gap-2">
                            <Button
                              size="sm"
                              disabled={isBusy(subKey(s))}
                              onClick={() => void subscribe({ title: s.title, season: s.season, tmdbid: s.tmdbid }, subKey(s))}
                            >
                              <BellPlus />订阅 S{String(s.season).padStart(2, '0')}
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              className="text-muted-foreground"
                              disabled={isBusy(subKey(s))}
                              onClick={() => void dismiss({ title: s.title, season: s.season, tmdbid: s.tmdbid })}
                            >
                              不用了
                            </Button>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="py-1 text-xs leading-5 text-muted-foreground">暂时没有新建议，连续批准同一部剧多集后会出现。</p>
                  )}
                </div>
              </section>
            </aside>
          </div>
        </>
      ) : null}

      {/* 视图 2：已完结（默认直接展开，不再藏在折叠抽屉里） */}
      {sectionTab === 'finished' ? (
        <section className="overflow-hidden rounded-lg bg-card shadow-card">
          <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-border/80 bg-secondary/20 px-4 py-3 sm:px-5">
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              {([
                { key: 'all', label: `全部 (${finished.length})` },
                { key: 'watched', label: `已看完 · 待清理 (${finishedWatchedCount})` },
                { key: 'unwatched', label: `未看完 (${finished.length - finishedWatchedCount})` },
              ] as const).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => setWatchedFilter(opt.key)}
                  className={cn(
                    'press rounded-full px-2.5 py-1 font-medium transition-colors',
                    watchedFilter === opt.key
                      ? 'bg-primary text-primary-foreground shadow-sm'
                      : 'bg-card text-muted-foreground hover:text-foreground',
                  )}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            {data?.media_server_ready ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={syncingWatched}
                onClick={() => void syncWatched()}
              >
                {syncingWatched ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
                检测观看记录
              </Button>
            ) : (
              <Link
                to="/config?section=media_server"
                className="text-xs font-medium text-primary-ink hover:underline"
              >
                连接媒体服务器自动检测 →
              </Link>
            )}
          </div>
          {!data ? (
            <div className="space-y-3 p-4">
              {[0, 1].map((i) => <Skeleton key={i} className="h-20 rounded-lg" />)}
            </div>
          ) : visibleFinished.length ? (
            <div className="divide-y divide-border/75">
              {visibleFinished.map(renderRow)}
            </div>
          ) : (
            <div className="px-5 py-10 text-center text-sm text-muted-foreground">
              {finished.length === 0
                ? '暂无已完结的追剧记录。剧集全部入库且播完、或手动标为已看完后会自动归入这里。'
                : watchedFilter === 'watched'
                  ? '还没有已看完的完结剧；看完最后一集后点击「检测观看记录」或手动点「标为已看」。'
                  : '当前筛选下暂无完结剧集。'}
            </div>
          )}
        </section>
      ) : null}

      {/* 视图 3：不再接收（独立标签 + 片名/TMDB 搜索框） */}
      {sectionTab === 'ignored' ? (
        <section className="overflow-hidden rounded-lg bg-card shadow-card">
          <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-border/80 px-4 py-3 sm:px-5">
            <div className="flex items-center gap-2">
              <Ban className="size-4 text-muted-foreground" />
              <h2 className="text-[13px] font-semibold text-foreground">不再接收名单</h2>
              {ignored?.length ? (
                <span className="font-mono text-[11px] text-faint tabular-nums">
                  {normalizedIgnoredQuery ? `${filteredIgnored.length} / ${ignored.length} 部` : `${ignored.length} 部`}
                </span>
              ) : null}
            </div>
            {ignored?.length ? (
              <div className="relative w-full sm:w-64">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
                <Input
                  value={ignoredQuery}
                  onChange={(e) => { setIgnoredQuery(e.target.value); setPage(0); }}
                  placeholder="搜索片名或 TMDB 编号"
                  className="h-8 pl-8 pr-7 text-xs"
                  aria-label="搜索不再接收的作品"
                />
                {ignoredQuery ? (
                  <button
                    type="button"
                    aria-label="清空搜索"
                    onClick={() => { setIgnoredQuery(''); setPage(0); }}
                    className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                  >
                    <X className="size-3.5" />
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
          <div className="px-4 py-3 sm:px-5">
            {!ignored ? (
              ignoredWorks.error ? (
                <ErrorState title="读取失败" error={ignoredWorks.error} onRetry={ignoredWorks.reload} retrying={ignoredWorks.loading} className="border-none py-4" />
              ) : (
                <Skeleton className="h-16" />
              )
            ) : filteredIgnored.length ? (
              <>
                <div className="divide-y divide-border/70">
                  {filteredIgnored.slice(ignoredPage * IGNORED_PAGE, (ignoredPage + 1) * IGNORED_PAGE).map((item) => (
                    <div key={`${item.kind ?? ''}-${item.tmdbid ?? item.title}`} className="flex items-center gap-3 py-2.5 first:pt-0 last:pb-0">
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-[13px] font-medium text-foreground">{item.title}</p>
                        <p className="font-mono text-[11px] text-faint">
                          {item.kind ? MEDIA_TYPE_LABELS[item.kind] : '按片名'}
                          {item.tmdbid ? ` · TMDB #${item.tmdbid}` : ''}
                        </p>
                      </div>
                      <Button size="sm" variant="outline" disabled={isBusy(ignoredKey(item))} onClick={() => void restore(item)}>
                        <Undo2 />恢复
                      </Button>
                    </div>
                  ))}
                </div>
                {ignoredPages > 1 ? (
                  <div className="mt-3 flex items-center justify-between border-t border-border/70 pt-2.5 text-xs text-muted-foreground">
                    <span className="font-mono tabular-nums">第 {ignoredPage + 1} / {ignoredPages} 页</span>
                    <div className="flex items-center gap-1">
                      <Button
                        size="icon"
                        variant="ghost"
                        className="size-8"
                        aria-label="上一页"
                        disabled={ignoredPage === 0}
                        onClick={() => setPage(ignoredPage - 1)}
                      >
                        <ChevronLeft />
                      </Button>
                      <Button
                        size="icon"
                        variant="ghost"
                        className="size-8"
                        aria-label="下一页"
                        disabled={ignoredPage >= ignoredPages - 1}
                        onClick={() => setPage(ignoredPage + 1)}
                      >
                        <ChevronRight />
                      </Button>
                    </div>
                  </div>
                ) : null}
              </>
            ) : ignored.length ? (
              <p className="py-6 text-center text-xs text-muted-foreground">没有匹配「{ignoredQuery.trim()}」的屏蔽作品。</p>
            ) : (
              <p className="py-6 text-center text-xs leading-5 text-muted-foreground">
                暂无屏蔽作品。在审片、任务详情或 Telegram 审批卡片点「不再接收」后会记录在这里；若之后主动搜片或追更，也会自动移出。
              </p>
            )}
          </div>
        </section>
      ) : null}

      <BackfillDialog
        subscription={backfillTarget}
        open={backfillTarget !== null}
        onOpenChange={(open) => { if (!open) setBackfillTarget(null); }}
        onSubmitted={() => {
          void refreshDashboard();
          load();
        }}
      />
    </Page>
  );
}
