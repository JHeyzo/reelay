import type { ITaskDetail } from '@/lib/types';
import { del, get, post, query, request } from './request';

export type MediaSearchSource = string;
export type ConcreteMediaSource = string;

export interface IMediaSearchSourceOption {
  id: string;
  label: string;
  custom?: boolean;
  enabled?: boolean;
}

export interface IMediaSearchItem {
  source: ConcreteMediaSource;
  id: string;
  title: string;
  original_title: string;
  year: number | null;
  media_type: 'movie' | 'tv' | string;
  category: string;
  poster: string;
  subtitle: string;
  overview: string;
}

export interface IMediaSourceStatus {
  ok: boolean;
  count: number;
  note: string;
}

export interface IMediaSearchResp {
  items: IMediaSearchItem[];
  sources: Record<string, IMediaSourceStatus>;
}

export interface IMediaResourceItem {
  item_id: string;
  name: string;
  resolution: string;
  raw_format: string;
  season: number | null;
  episode: number | null;
  episodes?: number[];
  size: string;
  has_magnet: boolean;
  has_ed2k: boolean;
  has_watermark?: boolean;
}

export interface IMediaResource {
  source: ConcreteMediaSource;
  id: string;
  title: string;
  original_title: string;
  year: number | null;
  media_type: 'movie' | 'tv' | string;
  status_text: string;
  seasons: number[];
  resolutions: string[];
  items: IMediaResourceItem[];
}

export interface IMediaProbeItem {
  seeders: number;
  leechers: number;
  status: 'hot' | 'warm' | 'cold' | 'unknown';
}

export interface IMediaProbeResp {
  results: Record<string, IMediaProbeItem>;
  trackers_ok: number;
}

export interface ISourceImportResp {
  ok: boolean;
  sites_imported: Array<{ site_id: string; label: string; file: string }>;
  plugins_imported: Array<{ name: string; kind: string; path: string }>;
  errors: string[];
  download_url?: string;
}

export interface IExternalPluginItem {
  name: string;
  kind: 'package' | 'file' | string;
  path: string;
}

export const mediaSearchApi = {
  sources: () =>
    get<{ sources: IMediaSearchSourceOption[] }>('search/sources'),
  search: (q: string, source: MediaSearchSource = 'all') =>
    get<IMediaSearchResp>(`search${query({ q, source })}`),
  resource: (source: ConcreteMediaSource, id: string) =>
    get<IMediaResource>(`search/resource/${encodeURIComponent(source)}/${encodeURIComponent(id)}`),
  probe: (source: ConcreteMediaSource, id: string, itemIds: string[]) =>
    post<IMediaProbeResp>('search/probe', { source, id, item_ids: itemIds }, 25_000),
  submit: (
    source: ConcreteMediaSource,
    id: string,
    itemIds: string[],
    options?: {
      saveDirAlias?: string;
      season?: number | null;
      replaceTaskId?: string;
      /** 多集包展开选集时只要的集号；不传/空 = 整包转存。 */
      wantedEpisodes?: number[];
      /** 只要的 (季, 集) 对（可跨季），后端优先于 wantedEpisodes 并持久化到 selection_hints。 */
      wantedPairs?: Array<[number, number]>;
    },
  ) =>
    post<ITaskDetail>('search/submit', {
      source,
      id,
      item_ids: itemIds,
      save_dir_alias: options?.saveDirAlias || null,
      season: options?.season ?? null,
      replace_task_id: options?.replaceTaskId || null,
      wanted_episodes: options?.wantedEpisodes?.length ? options.wantedEpisodes : null,
      wanted_pairs: options?.wantedPairs?.length ? options.wantedPairs : null,
    }, 60_000),
};

export const sourcesImportApi = {
  importUrl: (payload: { url: string; token?: string; use_proxy?: boolean; remember?: boolean }) =>
    post<ISourceImportResp>('sources/import-url', payload, 45_000),
  uploadBundle: (file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return request<ISourceImportResp>('sources/upload', { method: 'POST', body: fd }, 45_000);
  },
  listPlugins: () => get<{ plugins: IExternalPluginItem[] }>('sources/plugins'),
  deletePlugin: (name: string) => del<{ ok: boolean; name: string; removed: boolean }>(`sources/plugins/${encodeURIComponent(name)}`),
};
