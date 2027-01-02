// 追剧订阅与「不再接收」的作品（存在数据库里，不属于配置文件）
import { get, post } from './request';

export interface IWatchedRecord {
  date: string;
  episode: number | null;
  percent: number | null;
  remaining_sec: number | null;
  reason?: string;
  source?: string;
}

export interface ISubscription {
  /** 数据库里的 ID：取消、继续订阅时按它定位。 */
  id: number;
  title: string;
  season: number;
  total: number | null;
  tmdbid: number | null;
  /** 剧集订阅为 tv，电影续集追更为 movie。 */
  media_type?: 'tv' | 'movie';
  /** false 只做缺集提醒，不自动放行新集。 */
  auto: boolean;
  have: number[];
  missing: number[];
  aired: number | null;
  /** 电视剧 / 动漫 / 综艺 / 纪录片 / 少儿 / 电影。 */
  category: string;
  /** 播完且全部入库后由每日巡检标记：不再自动转存与巡检缺集。 */
  finished: { date: string; episodes: number } | null;
  /** 最后一集已看完的记录（由 Jellyfin/Emby 检测或手动标记），用于在已完结分组中标注待清理。 */
  watched?: IWatchedRecord | null;
  /** 单剧「每日漏集自动补」开关（默认关闭）。 */
  auto_backfill?: boolean;
  /** 识别这部剧时从 TMDB 补全的海报与剧照；还没识别过时为 null。 */
  poster_path: string | null;
  backdrop_path: string | null;
}

export interface ISubscriptionSuggestion {
  title: string;
  season: number;
  tmdbid: number | null;
  count: number;
  text: string;
}

/** 不再接收的作品：同一部作品之后的消息识别后直接忽略（可在审片、任务详情或 Telegram 审批卡片添加）。 */
export interface IIgnoredWork {
  id: number;
  title: string;
  tmdbid: number | null;
  kind: 'movie' | 'tv' | null;
}

export interface IIgnoreWorkResp {
  work: IIgnoredWork;
  /** 审片里一并清理的同一部作品任务 ID（含当前这条）。 */
  rejected: string[];
}

export interface ISubscriptionsResp {
  items: ISubscription[];
  suggestions: ISubscriptionSuggestion[];
  /** 放行方式不支持订阅放行的规则（「默认规则」或来源名）。 */
  inactive: string[];
  /** 是否已配置并开启 Jellyfin / Emby 观看记录检测。 */
  media_server_ready?: boolean;
}

export interface ISyncWatchedResp {
  checked: number;
  newly_watched: Array<{
    id: number;
    title: string;
    season: number;
    episode: number;
    percent: number | null;
    remaining_sec: number | null;
    reason: string;
  }>;
  skipped_incomplete: number;
}

export interface IMediaServerTestResp {
  ok: boolean;
  server_name: string;
  product: string;
  version: string;
  users: Array<{ id: string; name: string; is_admin: boolean }>;
}

export interface IBackfillPreviewResp {
  subscription_id: number;
  title: string;
  season: number;
  tmdbid: number | null;
  have: number[];
  aired: number | null;
  total: number | null;
  missing: number[];
  original_title: string;
  year: number | null;
  tmdb_checked: boolean;
  sources: Array<{ id: string; label: string; custom?: boolean; enabled: boolean }>;
}

export interface IBackfillRunResp {
  ok: boolean;
  subscription_id: number;
  title: string;
  season: number;
  target_episodes: number[];
  submitted_episodes: number[];
  unmatched_episodes: number[];
  tasks: Array<{
    task_id?: string;
    source: string;
    episodes: number[];
    items: number;
    /** 本任务实际选用的资源条目名（多集包时即包名），后端扩展字段，旧响应可能缺省。 */
    names?: string[];
    /** 是否为多集/整季包提交（只转存 episodes 里的缺集，不整包重复入库）。 */
    is_pack?: boolean;
    /** 无集号「全集」包、覆盖为推测：包里没有目标集时该任务会自然失败/待人工。 */
    presumed_coverage?: boolean;
  }>;
  sources_checked: string[];
  errors?: string[];
  note: string;
}

export interface IDownstreamTriggerResp {
  ok: boolean;
  moviepilot: { ok: boolean; mode?: string; paths?: string[]; status_code?: number; elapsed_ms?: number; error?: string } | null;
  jellyfin: { ok: boolean; status_code?: number; elapsed_ms?: number; error?: string } | null;
  jellyfin_scheduled_sec: number | null;
}

export interface IVerifyLandingResp {
  checked: number;
  verified: number;
  absent_in_storage?: number;
  missing: Array<{
    task_id: string;
    task_ids?: string[];
    title: string;
    tmdbid: number;
    media_type: 'tv' | 'movie';
    season: number | null;
    missing_episodes: number[];
    missing_pairs?: number[][];
    pan_dirs?: string[];
    saved_at: number;
    elapsed_min: number;
    checked_at?: number | null;
    reason?: 'not_found' | 'missing_episodes' | 'misclassified_as_movie' | string;
    reason_detail?: string;
  }>;
  checked_at: number | null;
  scanning?: boolean;
  scan_progress?: number | null;
  deferred?: boolean;
}

export interface IShowCandidate {
  tmdbid: number;
  title: string;
  original_title: string | null;
  year: number | null;
  poster_path: string | null;
  backdrop_path?: string | null;
  overview: string;
  seasons: Array<{ season: number; episodes: number | null; air_date: string | null }>;
}

export interface IResolveResp {
  query: { title: string; season: number | null; year: number | null };
  candidates: IShowCandidate[];
  /** 是否配置了 TMDB；没有时只能按片名订阅。 */
  tmdb: boolean;
}

export interface IAddSubscriptionResp {
  subscription: { id?: number; title: string; season: number; tmdbid?: number; total?: number; auto?: boolean; media_type?: 'tv' | 'movie' };
  /** 审片里属于这部作品的任务。 */
  pending: string[];
  /** 若该作品原在「不再接收」中并已自动移出，则为 true。 */
  unignored?: boolean;
  unignored_title?: string | null;
}

/** 一部剧的一季或一部电影：已有订阅带上 id；订阅建议只有片名、季与 tmdbid。 */
type ShowKey = { id?: number; title: string; season: number; tmdbid: number | null; media_type?: 'tv' | 'movie' };

export const subscriptionApi = {
  list: () => get<ISubscriptionsResp>('subscriptions'),
  resolve: (text: string) => post<IResolveResp>('subscriptions/resolve', { text }),
  add: (item: { title: string; season?: number | null; tmdbid?: number | null; total?: number | null; auto?: boolean; media_type?: 'tv' | 'movie' }) =>
    post<IAddSubscriptionResp>('subscriptions', item),
  addFromTask: (taskId: string) => post<IAddSubscriptionResp>(`subscriptions/from-task/${taskId}`),
  remove: (item: ShowKey) => post<{ ok: boolean }>('subscriptions/remove', item),
  reopen: (item: ShowKey) => post<{ ok: boolean }>('subscriptions/reopen', item),
  markWatched: (item: ShowKey, watched: boolean) =>
    post<{ ok: boolean; watched: IWatchedRecord | null }>('subscriptions/watched', { ...item, watched }),
  setAutoBackfill: (item: ShowKey, enabled: boolean) =>
    post<{ ok: boolean; auto_backfill: boolean }>('subscriptions/auto-backfill', { ...item, enabled }),
  backfillPreview: (subscriptionId: number) =>
    get<IBackfillPreviewResp>(`subscriptions/${subscriptionId}/backfill-preview`),
  backfillRun: (subscriptionId: number, body: { episodes?: number[]; source?: string; probe_trackers?: boolean } = {}) =>
    post<IBackfillRunResp>(`subscriptions/${subscriptionId}/backfill`, body),
  syncWatched: () => post<ISyncWatchedResp>('subscriptions/sync-watched', {}),
  testMediaServer: (body: { base_url?: string; api_key?: string; use_proxy?: boolean; type?: string }) =>
    post<IMediaServerTestResp>('media-server/test', body),
  triggerDownstream: (body: { moviepilot?: boolean; jellyfin?: boolean; delay_jellyfin_sec?: number; use_landing_paths?: boolean } = {}) =>
    post<IDownstreamTriggerResp>('downstream/trigger', body),
  testMoviePilot: (body: { base_url?: string; sync_path?: string; api_token?: string; use_proxy?: boolean }) =>
    post<{ ok: boolean; status_code?: number; elapsed_ms?: number; body?: string }>('downstream/test-moviepilot', body),
  verifyLanding: () => post<IVerifyLandingResp>('media-server/verify-landing', {}),
  dismissLanding: (taskIds?: string[]) =>
    post<{ ok: boolean; dismissed: number; remaining: number }>('media-server/landing/dismiss', { task_ids: taskIds ?? null }),
  /** 订阅建议「不用了」：这部剧这一季不再出现在建议里（Telegram 上同样不再提示）。 */
  dismissSuggestion: (item: ShowKey) => post<{ ok: boolean }>('subscriptions/suggestions/dismiss', item),
  ignoredWorks: () => get<{ items: IIgnoredWork[] }>('ignored-works'),
  ignoreWorkFromTask: (taskId: string) => post<IIgnoreWorkResp>(`ignored-works/from-task/${taskId}`),
  unignoreWork: (item: IIgnoredWork) => post<{ ok: boolean }>('ignored-works/remove', item),
};
