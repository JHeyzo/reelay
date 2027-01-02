import { get, post, query } from './request';

/** 媒体库里的一部作品：同一片名的已入库任务汇总。 */
export interface ITitleGroup {
  title: string;
  original_title?: string | null;
  media_type: string | null;
  /** TMDB 权威身份空间（movie / tv），区分同 ID 的动画电影与动画剧集。 */
  tmdb_kind?: 'movie' | 'tv' | null;
  year: number | null;
  tmdbid: number | null;
  episodes: number[];
  /** 按季分组的已收录集数（{"2": [1, 2, 3, 4, 5]}），单季/非首季也有准确季号。 */
  seasons?: Record<string, number[]>;
  /** 跨多季时按（季, 集）列出已收录的集；单季为 null。 */
  episode_pairs: number[][] | null;
  /** 各季总集数映射（{"1": 20}）。 */
  season_totals?: Record<string, number>;
  /** 文件集号与 TMDB 集号两套编号（分段 vs 整集）：season_totals 已按文件口径修正或清空，勿再合并 TMDB 元数据总数。 */
  season_totals_mismatch?: boolean;
  /** 当前展示维度的总集数（仅剧集/动漫）。 */
  total_episodes?: number | null;
  /** 电影所属 TMDB 系列合集 ID 与名称。 */
  collection_id?: number | null;
  collection_name?: string | null;
  tasks: number;
  bytes: number;
  /** 典型清晰度，如 2160p。 */
  resolution: string | null;
  /** 版本标签，如「简体中字」「杜比视界」。 */
  release: string[];
  /** Jellyfin/FastSTRM 实测字幕状态（后台同步、读时按文件合并）；未匹配为 null，不猜。 */
  subtitle_status?: {
    status: string; label: string; langs?: string[]; codecs?: string[];
    external_count?: number; matched_files?: number; counts?: Record<string, number>;
    source?: string; updated_at?: number;
  } | null;
  origin_country: string[];
  genre_ids: number[];
  /** 影片类型中文标签（如 剧情、悬疑、科幻）。 */
  genres?: string[];
  poster_path: string | null;
  /** TMDB 剧照（详情顶部的横幅）。 */
  backdrop_path: string | null;
  /** 评分（TMDB 或本地 NFO 刮削）。 */
  rating: number | null;
  /** 评分来源：tmdb 或 nfo。 */
  rating_source?: 'tmdb' | 'nfo' | null;
  overview: string | null;
  save_dir_alias: string | null;
  files: string[];
  updated_at: number;
  /** 来源：reelay（仅 NestFlix 入库）、local（仅本地影视库）、both（两边都有）。 */
  source?: 'reelay' | 'local' | 'both';
  /** 存储形式：cloud（网盘）/ strm / video / mixed。 */
  storage_kind?: 'cloud' | 'strm' | 'video' | 'mixed';
  /** 剧集订阅状态（由后端按 TMDB ID 或片名实时计算）。 */
  subscribed?: boolean;
  subscription_finished?: boolean;
  subscription_id?: number | null;
  subscription_season?: number | null;
  subscribed_seasons?: number[];
}

export interface IMovieCollectionPart {
  tmdbid: number;
  title: string;
  original_title: string;
  release_date: string;
  year: number | null;
  poster_path: string | null;
  backdrop_path?: string | null;
  rating: number | null;
  overview: string;
  in_library: boolean;
  is_current: boolean;
  subscribed: boolean;
  subscription_id: number | null;
  upcoming: boolean;
}

export interface IMovieCollection {
  id: number;
  name: string;
  owned_count: number;
  total_count: number;
  parts: IMovieCollectionPart[];
}

export interface ILibraryWorkMeta {
  tmdbid: number;
  media_type: 'tv' | 'movie';
  genre_ids: number[];
  genres: string[];
  season_totals?: Record<string, number>;
  total_episodes?: number | null;
  status?: string | null;
  collection?: IMovieCollection | null;
  subscribed?: boolean;
  subscription_finished?: boolean;
  subscription_id?: number | null;
  subscription_season?: number | null;
  subscribed_seasons?: number[];
}

export type LibrarySourceFilter = 'all' | 'reelay' | 'local';

export interface ILibraryResp {
  /** 本次返回的作品（分页时只是一部分）。 */
  groups: ITitleGroup[];
  /** 全部匹配的作品数，不随分页变化。 */
  total_groups: number;
  total_done: number;
  estimated_gb: number;
  /** 是否存在合并展示的本地影视库作品。 */
  has_local?: boolean;
  source_counts?: { all: number; reelay: number; local: number };
}

export interface ILibraryParams {
  q?: string;
  mediaType?: string;
  /** recent（最近入库，默认）或 size（体积从大到小）；按片名排序要读全部后在浏览器里做（中文拼音排序）。 */
  sort?: 'recent' | 'size';
  /** 来源筛选：all（全部，默认）/ reelay / local。 */
  source?: LibrarySourceFilter;
  /** 不传则返回全部匹配的作品。 */
  limit?: number;
  offset?: number;
}

export interface ILibraryDeleteReq {
  title: string;
  year?: number | null;
  tmdbid?: number | null;
  media_type?: string | null;
  tmdb_kind?: 'movie' | 'tv' | null;
  season?: number | null;
  delete_cloud_files?: boolean;
}

export interface ILibraryDeleteResp {
  ok: boolean;
  deleted_tasks: number;
  updated_tasks: number;
  trashed_files: number;
  missing_files: number;
  pruned_dirs?: number;
  cloud_deleted: boolean;
}

export interface ILibraryReconcileResp {
  ok: boolean;
  checked_files: number;
  removed_files: number;
  remaining_files: number;
  deleted_tasks: number;
  updated_tasks: number;
}

export const libraryApi = {
  list: ({ q, mediaType, sort, source, limit, offset }: ILibraryParams = {}) =>
    get<ILibraryResp>(`library${query({ q, media_type: mediaType, sort, source: source && source !== 'all' ? source : undefined, limit, offset })}`),
  meta: (tmdbid: number, mediaType: 'tv' | 'movie') =>
    get<ILibraryWorkMeta>(`library/meta${query({ tmdbid: String(tmdbid), media_type: mediaType })}`),
  deleteWork: (body: ILibraryDeleteReq) => post<ILibraryDeleteResp>('library/delete', body, 60_000),
  reconcileWork: (body: Omit<ILibraryDeleteReq, 'delete_cloud_files'>) =>
    post<ILibraryReconcileResp>('library/reconcile', body, 60_000),
};
